@echo off
rem Traductor for Windows: download this one file and double-click it.
rem It fetches the installer from the repository and runs it; run it again to update.
rem Anything written after its name is handed to the installer (see installer\install.ps1).
setlocal
set "TRADUCTOR_INSTALLER=%TEMP%\traductor-install-%RANDOM%.ps1"
rem Windows' own PowerShell by its full path: a "powershell.cmd" found first on the PATH would end this file.
set "TRADUCTOR_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not defined TRADUCTOR_INSTALLER_URL set "TRADUCTOR_INSTALLER_URL=https://raw.githubusercontent.com/corbaz/traductor/main/installer/install.ps1"
"%TRADUCTOR_POWERSHELL%" -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = 'Tls12'; $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri $env:TRADUCTOR_INSTALLER_URL -OutFile $env:TRADUCTOR_INSTALLER"
if not "%errorlevel%"=="0" (
    echo ERROR: The installer could not be downloaded. Check the Internet connection and try again.
    pause
    exit /b 1
)
"%TRADUCTOR_POWERSHELL%" -NoProfile -ExecutionPolicy Bypass -File "%TRADUCTOR_INSTALLER%" %*
set "TRADUCTOR_RESULT=%errorlevel%"
del "%TRADUCTOR_INSTALLER%" >nul 2>nul
if not "%TRADUCTOR_RESULT%"=="0" (
    echo.
    echo Traductor was NOT installed. Read the message above.
    pause
    exit /b %TRADUCTOR_RESULT%
)
