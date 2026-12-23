# CI only: install next to a fake game, start the coach, then uninstall. Changes the current user's profile.
$ErrorActionPreference = "Stop"
function Check($ok, $what) { if (-not $ok) { throw "FAILED: $what" }; Write-Host "ok: $what" }
function Healthy { try { (Invoke-RestMethod http://127.0.0.1:4693/health -TimeoutSec 2).ok } catch { $false } }
function WaitFor($test, $seconds) {
    foreach ($i in 1..($seconds * 2)) { if (& $test) { return $true }; Start-Sleep -Milliseconds 500 }
    return $false
}
function RunSetup($file) {
    $p = Start-Process $file "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -PassThru
    if (-not $p.WaitForExit(120000)) { throw "$file did not finish" }
    Check ($p.ExitCode -eq 0) "$file exits with 0"
}

$steam = "$env:RUNNER_TEMP\Fake Steam"
$game = "$steam\steamapps\common\UmamusumePrettyDerby"
$settings = "$game\hachimi\config.json"
New-Item -ItemType Directory -Force "$game\hachimi" | Out-Null
Set-Content "$game\UmamusumePrettyDerby.exe" "fake"
Set-Content $settings '{"ui_scale": 1.0, "load_libraries": ["Other.dll"]}'
New-Item -Force HKCU:\Software\Valve\Steam | Out-Null
Set-ItemProperty HKCU:\Software\Valve\Steam SteamPath $steam

$app = "$env:LOCALAPPDATA\Programs\UmaCoach"
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"  # nothing from MSYS2 may be needed
RunSetup "dist\UmaCoachSetup.exe"
Check (Test-Path "$game\uma_coach.dll") "plugin copied"
Check (((Get-Content $settings -Raw | ConvertFrom-Json).load_libraries -join ",") -eq "Other.dll,uma_coach.dll") "plugin registered"

Start-Process "$app\run.cmd" -WorkingDirectory $app -WindowStyle Minimized
Check (WaitFor { Healthy } 60) "daemon answers"
Check (WaitFor { Get-Process python | Where-Object MainWindowTitle -in "Coach Recommendations", "Agent Live Feed", "Goal Plan" } 60) "overlay windows open"
& "$app\runtime\bin\python.exe" "$app\daemon\mock_turn.py"
Check ($LASTEXITCODE -eq 0) "sample turn accepted"
Start-Sleep 3
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$area = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$image = New-Object System.Drawing.Bitmap $area.Width, $area.Height
[System.Drawing.Graphics]::FromImage($image).CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$image.Save("$PWD\build\screenshot.png")

Add-Content "$app\prompts\_goal_plan.md" "my edit"
RunSetup "dist\UmaCoachSetup.exe"
Check (-not (Healthy)) "updating stops the running coach"
Check ((Get-Content "$app\prompts\_goal_plan.md")[-1] -eq "my edit") "edited prompts are kept"

RunSetup "$app\unins000.exe"
Check (WaitFor { -not (Test-Path "$app\runtime") } 30) "program removed"
Check (-not (Test-Path "$game\uma_coach.dll")) "plugin removed"
Check (((Get-Content $settings -Raw | ConvertFrom-Json).load_libraries -join ",") -eq "Other.dll") "plugin unregistered"
exit 0
