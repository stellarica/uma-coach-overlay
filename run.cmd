@echo off
rem Start the daemon and the overlay together; closing this window stops both.
rem Uses the installer's own Python, or the one from MSYS2 (UCRT64). Set UMA_COACH_PYTHON to use another.
setlocal
if "%~1"=="" title Uma Coach - close this window to quit
if not defined UMA_COACH_PYTHON if exist "%~dp0runtime\bin\python.exe" set "UMA_COACH_PYTHON=%~dp0runtime\bin\python.exe"
if not defined UMA_COACH_PYTHON set "UMA_COACH_PYTHON=C:\msys64\ucrt64\bin\python.exe"
if not exist "%UMA_COACH_PYTHON%" (
    echo Python not found: "%UMA_COACH_PYTHON%"
    echo Use the installer, install MSYS2 as described in README.md, or set UMA_COACH_PYTHON.
    if "%~1"=="" pause
    exit /b 1
)
"%UMA_COACH_PYTHON%" "%~dp0run.py" %*
set "code=%errorlevel%"
if "%~1"=="" if not "%code%"=="0" pause
exit /b %code%
