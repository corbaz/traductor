@echo off
rem Traductor for Windows: download this one file and double-click it.
rem It fetches the installer from the repository and runs it; run it again to update.
setlocal
set "TRADUCTOR_INSTALLER=%TEMP%\traductor-install.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = 'Tls12'; $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/corbaz/traductor/main/installer/install.ps1' -OutFile $env:TRADUCTOR_INSTALLER"
if errorlevel 1 (
    echo ERROR: The installer could not be downloaded. Check the Internet connection and try again.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%TRADUCTOR_INSTALLER%"
if errorlevel 1 (
    echo.
    echo Traductor was NOT installed. Read the message above.
    pause
    exit /b 1
)
del "%TRADUCTOR_INSTALLER%" >nul 2>nul
