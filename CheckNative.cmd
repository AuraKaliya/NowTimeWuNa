@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "TEMP=%CD%\build\tmp"
set "TMP=%TEMP%"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONOPTIMIZE="
set "PYTHONUTF8=1"
set "DEEPSEEK_API_KEY="
set "DASHSCOPE_API_KEY="
set "GEMINI_API_KEY="
set "GOOGLE_API_KEY="
set "NOWTIME_LIVE_DEEPSEEK="
set "NOWTIME_GUI_TEST="
set "runtime=%CD%\build\venv\Scripts\python.exe"
echo NowTime 实时音画输入离线自检
echo 测试使用本机回环、预录语音、模拟模型与专用窗口。
echo 不采集真实声音，不使用外部模型。请等待测试窗口自行关闭。
if not exist "%runtime%" goto setup
if not exist "build\voice-asr-test.wav" goto sample
"%runtime%" -X utf8 -u -m tests.native.flows.native_flow >"build\native-flow.log" 2>&1
if errorlevel 1 goto fail
type "build\native-flow.log"
echo.
echo 自检通过。已验证音画输入与文字回复、打断、改口、窗口操作和模型切换。
echo 真实网络和麦克风仍需在 NowTime 的「实时音画输入」中验收。
if not "%~1"=="--ci" pause
exit /b 0
:setup
echo 未找到运行环境。请先运行 Setup.ps1。
goto failed
:sample
echo 未找到 build\voice-asr-test.wav 预录样本，来源见项目语音技能。
goto failed
:fail
type "build\native-flow.log"
echo 自检未完成。日志保存在 build\native-flow.log。
:failed
if not "%~1"=="--ci" pause
exit /b 1
