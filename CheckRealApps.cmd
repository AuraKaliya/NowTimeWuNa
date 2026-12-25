@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "TEMP=%CD%\build\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "DEEPSEEK_API_KEY="
set "NOWTIME_LIVE_DEEPSEEK="
set "NOWTIME_GUI_TEST="
set "QT_SCALE_FACTOR=1.25"
set "PY=build\venv\Scripts\python.exe"
if not exist "%PY%" goto missing
if not exist "%TEMP%" mkdir "%TEMP%"
echo 正在验证真实浏览器、资源管理器和子进程窗口。
echo 冷启动期间窗口可能短暂置前。请勿点击专用测试窗口。
echo 仅使用本地测试页和预录语音，不读取个人标签页或麦克风，不调用云端模型。
for %%S in (voice-command-hold voice-command-weak voice-asr-test) do if not exist "build\%%S.wav" goto clips
call :run chrome text
if errorlevel 1 goto fail
call :run edge live
if errorlevel 1 goto fail
echo 已完成两组实测。查看 build\verify-chrome.log 和 build\verify-edge.log。
if /i not "%~1"=="--ci" pause
exit /b 0

:run
echo 正在验证 %1 ...
set "LOG=build\verify-%1.log"
"%PY%" -B -X utf8 -u -m tests.apps.flows.real_browser --browser %1 >"%LOG%" 2>&1
if errorlevel 1 goto report
"%PY%" -B -X utf8 -u -m tests.apps.flows.real_apps --browser %1 --mode %2 >>"%LOG%" 2>&1
if errorlevel 1 goto report
type "%LOG%"
exit /b 0
:report
type "%LOG%"
exit /b 1
:missing
echo 请先运行 Setup.ps1。
goto fail
:clips
echo 缺少公开测试录音。请联网运行 build\venv\Scripts\python.exe -m tests.voice.fixtures.real_speech --prepare
:fail
echo 验证未通过，请检查上方日志。
if /i not "%~1"=="--ci" pause
exit /b 1
