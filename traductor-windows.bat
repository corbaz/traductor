@echo off
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    uv sync --python 3.12
)
start "" "%~dp0.venv\Scripts\pythonw.exe" -m traductor
exit
