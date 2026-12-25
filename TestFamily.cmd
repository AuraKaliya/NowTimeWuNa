@echo off
setlocal
cd /d "%~dp0"
set "TEMP=%CD%\build\tmp"
set "TMP=%TEMP%"
set "PYTHONPATH="
set "PYTHONHOME="
if not exist "build\venv\Scripts\pythonw.exe" (
  echo Run Setup.ps1 first.
  pause
  exit /b 1
)
start "" "build\venv\Scripts\pythonw.exe" -X utf8 -m tests.desktop.fixtures.window_family --once
