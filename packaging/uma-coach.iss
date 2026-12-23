; Windows installer. Build: ISCC /DAppVersion=0.3.0 packaging\uma-coach.iss
; Expects build\runtime (packaging/bundle_runtime.py) and build\uma_coach.dll.
#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z
#endif

[Setup]
AppId={{6E0B4C43-6F0B-4C0D-9C39-0C1E5B6E7A21}
AppName=Uma Coach
AppVersion={#AppVersion}
AppPublisher=stellarica
AppPublisherURL=https://github.com/stellarica/uma-coach-overlay
DefaultDirName={localappdata}\Programs\UmaCoach
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
CloseApplications=force
RestartApplications=no
SetupIconFile=packaging\uma_coach.ico
UninstallDisplayIcon={app}\uma_coach.ico
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
SourceDir=..
OutputDir=dist
OutputBaseFilename=UmaCoachSetup

[Tasks]
Name: desktopicon; Description: "Create a &desktop shortcut"

[InstallDelete]
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\daemon"
Type: filesandordirs; Name: "{app}\overlay"

[Files]
Source: "build\runtime\*"; DestDir: "{app}\runtime"; Flags: recursesubdirs ignoreversion
Source: "build\uma_coach.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "packaging\uma_coach.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "daemon\*.py"; DestDir: "{app}\daemon"; Flags: ignoreversion
Source: "daemon\uma_coach\*.py"; DestDir: "{app}\daemon\uma_coach"; Flags: ignoreversion
Source: "overlay\*.py"; DestDir: "{app}\overlay"; Flags: ignoreversion
Source: "run.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "run.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "ctl.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "config.example.toml"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "docs\*"; DestDir: "{app}\docs"; Flags: ignoreversion
; Prompts belong to the player: never overwritten or removed. Fresh copies go to prompts\defaults.
Source: "prompts\*"; DestDir: "{app}\prompts"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "prompts\*"; DestDir: "{app}\prompts\defaults"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Uma Coach\Uma Coach"; Filename: "{app}\run.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\uma_coach.ico"; Flags: runminimized
Name: "{userprograms}\Uma Coach\Connect Uma Coach to the game"; Filename: "{app}\runtime\bin\python.exe"; Parameters: """{app}\run.py"" setup"; WorkingDir: "{app}"; IconFilename: "{app}\uma_coach.ico"; Flags: runminimized
Name: "{userprograms}\Uma Coach\Quit Uma Coach"; Filename: "{app}\ctl.cmd"; Parameters: "quit"; WorkingDir: "{app}"; IconFilename: "{app}\uma_coach.ico"; Flags: runminimized
Name: "{userprograms}\Uma Coach\Goals and prompts"; Filename: "{app}\prompts"
Name: "{userdesktop}\Uma Coach"; Filename: "{app}\run.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\uma_coach.ico"; Flags: runminimized; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\bin\python.exe"; Parameters: """{app}\run.py"" setup --installer"; StatusMsg: "Connecting to the game..."; Flags: runhidden; Check: not WizardSilent
Filename: "{app}\runtime\bin\python.exe"; Parameters: """{app}\run.py"" setup --quiet"; Flags: runhidden; Check: WizardSilent
Filename: "{app}\run.cmd"; WorkingDir: "{app}"; Description: "Start Uma Coach"; Flags: postinstall nowait skipifsilent shellexec runminimized

[UninstallRun]
Filename: "{app}\runtime\bin\python.exe"; Parameters: """{app}\run.py"" setup --remove --quiet"; Flags: runhidden; RunOnceId: "RemovePlugin"

[UninstallDelete]
; The roster and the uma.moe key.
Type: filesandordirs; Name: "{app}\legacy"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\daemon"
Type: filesandordirs; Name: "{app}\overlay"

[Code]
procedure QuitRunningCoach;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\runtime\bin\python.exe')) then
    if Exec(ExpandConstant('{app}\runtime\bin\python.exe'), '"' + ExpandConstant('{app}\run.py') + '" ctl quit',
            '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
      Sleep(4000);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  QuitRunningCoach;
  Result := '';
end;

function InitializeUninstall: Boolean;
begin
  QuitRunningCoach;
  Result := True;
end;
