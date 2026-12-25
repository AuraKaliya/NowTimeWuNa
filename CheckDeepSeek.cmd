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
echo NowTime DeepSeek 双工离线自检
echo 测试使用本机回环、预录语音、模拟设备与专用窗口。
echo 不采集真实声音，不使用外部模型。请等待测试窗口自行关闭。
if not exist "%runtime%" goto setup
if not exist "build\voice-asr-test.wav" goto sample
if not exist "build\voice-cue-test.wav" goto sample
"%runtime%" -X utf8 -u -m unittest tests.duplex.test_deep_floor tests.duplex.test_deep_link tests.providers.test_deep_model tests.providers.test_deep_speech tests.voice.test_deep_audio >"build\deep-flow.log" 2>&1
if errorlevel 1 goto fail
"%runtime%" -X utf8 -u -m unittest tests.duplex.test_interruptions >>"build\deep-flow.log" 2>&1
if errorlevel 1 goto fail
"%runtime%" -X utf8 -u -m tests.duplex.flows.deep_overlap >>"build\deep-flow.log" 2>&1
if errorlevel 1 goto fail
"%runtime%" -X utf8 -u -m tests.duplex.flows.deep_flow >>"build\deep-flow.log" 2>&1
if errorlevel 1 goto fail
type "build\deep-flow.log"
echo.
echo 自检通过。已验证语音收发、附和与打断、提前合成、长句衔接和窗口操作。
echo 真实网络和麦克风仍需在 NowTime 的「实时双工」中验收。
if not "%~1"=="--ci" pause
exit /b 0
:setup
echo 未找到运行环境。请先运行 Setup.ps1。
goto failed
:sample
echo 需要 build\voice-asr-test.wav 和 build\voice-cue-test.wav，来源见 ACCEPTANCE.md。
goto failed
:fail
type "build\deep-flow.log"
echo 自检未完成。日志保存在 build\deep-flow.log。
:failed
if not "%~1"=="--ci" pause
exit /b 1
