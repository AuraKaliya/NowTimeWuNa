@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONPATH="
set "PYTHONHOME="
if not exist "build\venv\Scripts\pythonw.exe" (
  echo Run Setup.ps1 first.
  pause
  exit /b 1
)
start "" "build\venv\Scripts\pythonw.exe" -B -X utf8 -m nowtime --workspace-agent
