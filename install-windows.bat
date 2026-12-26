@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo   Traductor — One-Click Windows Installer (100%% Offline AI)
echo ============================================================
echo.

where uv >nul 2>nul
if errorlevel 1 (
    echo [1/4] Installing uv Python package manager...
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
) else (
    echo [1/4] uv is already installed.
)

echo [2/4] Setting up Python 3.12 environment and local AI libraries...
uv sync --python 3.12
if errorlevel 1 (
    echo ERROR: Failed to sync Python dependencies.
    if not defined TRADUCTOR_UPDATE pause
    exit /b 1
)

if exist ".git" (
    git config core.hooksPath .githooks >nul 2>nul
)

echo [3/4] Creating Desktop shortcut (Traductor with YT icon)...
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Traductor.lnk'); $s.TargetPath = '%~dp0.venv\Scripts\pythonw.exe'; $s.Arguments = '-m traductor'; $s.WorkingDirectory = '%~dp0'; $s.IconLocation = '%~dp0assets\traductor.ico,0'; $s.Description = 'Traductor - Local Live Audio Dubbing'; $s.Save()"

echo [4/4] Launching Traductor...
start "" "%~dp0.venv\Scripts\pythonw.exe" -m traductor
echo.
echo Done! A 'Traductor' shortcut has been added to your Desktop.
if not defined TRADUCTOR_UPDATE timeout /t 3 >nul
exit /b 0
