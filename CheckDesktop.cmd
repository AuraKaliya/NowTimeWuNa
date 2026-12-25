@echo off
setlocal
cd /d "%~dp0"
set "TEMP=%CD%\build\tmp"
set "TMP=%TEMP%"
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "DEEPSEEK_API_KEY="
set "NOWTIME_LIVE_DEEPSEEK="
set "NOWTIME_GUI_TEST="
set "NOWTIME_WATCH_FIXTURE=1"
set "PY=build\venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Run Setup.ps1 first.
  goto fail
)
echo Offline tests. Only test windows are used. No real mouse control.
for %%T in (window_tree family_watch displays background) do (
  "%PY%" -X utf8 -m unittest -v tests.desktop.test_%%T
  if errorlevel 1 goto fail
)
"%PY%" -X utf8 -u -m tests.desktop.flows.background_flow
if errorlevel 1 goto fail
echo Passed. See build\auto-operation.png and build\auto-complete.png.
if /i not "%~1"=="--ci" pause
exit /b 0
:fail
echo Verification failed.
if /i not "%~1"=="--ci" pause
exit /b 1
