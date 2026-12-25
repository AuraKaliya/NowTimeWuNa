---
name: nowtime-voice
description: 在 NowTime 调整本地中英流式识别、连续麦克风会话、全双工插话、AEC3 回声消除、SAPI 朗读或嘴型音量，并在不采集用户语音的情况下复测。模型供应商的文本流与窗口动作另有专门模块。
---

# 实时语音

从项目根目录运行。先检查 `nowtime/adapters/audio/voice.py` 的 `Voice` 事件和调用方。输入、输出各在一个后台线程，界面接收事件后回到 Qt 主线程再更新控件。不要在 PortAudio 回调里推理、抓屏或调用模型。

## 识别与打断

- 按 `NOWTIME_ASR_MODEL`、`assets/<模型名>`、`<model_root>\SherpaOnnx\<模型名>` 的顺序定位完整模型目录。模型根目录由[项目配置](../../../README.md#模型和三方库目录)提供，安装脚本和运行时共用。`tools/install_voice.ps1` 固定上游提交并核验四个文件的 SHA-256。更换版本时同步更新加载参数和校验信息，保留已存在的不同版本。
- 麦克风默认关闭。输入、SAPI 内存流、播放和 Sherpa-ONNX 均使用 16kHz 单声道 int16，回调每 10ms 传递 160 个采样点。输入队列最多保留 60 块以防阻塞。非空 `partial` 可更新字幕，只有 `final` 可提交对话。连续语音可能修订之前的文字，不要把各次 partial 直接拼起来。窗口操作仍走独立的预览和确认。
- 中英混说时，0.55 秒尾静音曾在 “TODAY IS” 中间断句，0.65 秒在 AEC3 清理后又将“昨天是 MONDAY”断成两句。先用 0.85 秒和 modified_beam_search 比较，再考虑缩短尾静音。核对首个 partial 的延迟、漏字和错误分句。调试不记录用户音频或全文。
- 耳机和扬声器都持续接收麦克风，不能以正在播放为由丢帧。首次检测近端语音发送 `onset=True`，据此同时中止上一轮模型流并调用 `Voice.stop()`，保留当前 ASR 流避免漏掉插话开头。近端连续安静 320ms 发 `quiet=True`，该事件只更新听取指示，最终文本可能晚至下一秒。

## 双工路径

- 在 `nowtime/adapters/audio/duplex.py` 检查输入输出时间。不同音频设备的 PortAudio 时钟原点可能不同，分别取 ADC/DAC 时间减 currentTime 后再映射到本机单调时钟。只将输出回调实际提交的 PCM 放入引用队列，不能预先写入整段合成结果。
- 扬声器路径使用 WebRTC AEC3 和降噪，播放参考提前约 30ms，剩余延迟由 AEC3 自行估计。滤波器收敛期间，最近 40ms 采集信号和 340ms 播放参考的归一化互相关可识别高度一致的残余回声。过强的抑制会压掉弱声插话，必须同时复测纯回声和双讲。
- `set_barge_in(True)` 保留原有调用名，表示戴耳机时跳过回声消除。两个模式均在本地做 VAD，耳机最近七帧中的三帧、外放五帧满足语音条件时触发。

## 会话切换与故障

步骤没有旁白时，先核实内存流格式已设置，空白输入应返回空字节，不调用 SAPI 的 `Speak`。部分语音引擎拒绝空字符串。另用模拟引擎核对非空文本的纯文本标志和输出，见 `test_empty_narration_does_not_speak`。

- Qt 排队的事件可能落后于用户操作。收到 listening=False 或麦克风异常时，若 `voice.capturing` 已再次为真，忽略旧通知。输入线程只转发当前 session 的识别结果，并在故障通知前清除 capturing。
- 停止按钮和耳机打断应同时检查 `voice.pending`。它从非空文本入队开始为真，覆盖 SAPI 合成、实际播放和句间等待。分句结束时 speaking=False 并不表示全段结束。正常完成、异常和 stop 都先释放当前状态再通知界面，旧合成结束不得清除新队列。
- COM 在输出线程首轮按需初始化，失败或播放设备断开时清空当轮队列并保留重试机会。模拟第一次 CoInitialize 失败、第二次成功，确认未丢掉后续回复，也不要把临时故障写入用户偏好。

## 朗读与验收

在同一个 COM 线程绑定普通话 804 音色。SAPI 以纯文本模式写入内存，16 kHz 单声道 int16，按实际输出 PCM 的均方根驱动嘴型。取消时清理未读分句并丢弃旧一轮的合成结果。播音异常和打断时也要发送零音量，退出时先 close，事件循环结束后再 wait_closed。

```powershell
.\build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_voice.py -v
.\build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_duplex.py -v
```

集成测试重放素材时使用每帧 160 个样本、每 10 毫秒一次的正常节奏。曾经以约三倍速度从 Qt 主线程投递录音，在渲染负载较高时造成识别回归超时。保留有限长度输入队列，检查两轮文本与会话收尾，不能靠无限缓冲掩盖超时。

以上测试使用模拟录音设备、模拟播放端、SAPI 空内存流和本地 ASR。复测双语断句时，可将[上游口语样本 0.wav](https://huggingface.co/csukuangfj/k2fsa-zipformer-chinese-english-mixed/blob/main/test_wavs/0.wav) 放到 `build/voice-asr-test.wav` 后重跑。检查 “MONDAY” 和 “星期三” 都进入最终结果。样本 SHA-256 为 `7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b`。

双讲测试使用同一预录素材不同时间段，输入中混入 0.40 倍延迟播放和 0.12 倍反射。先对 30、90、150、250ms 纯回声检查衰减和误触发。再在第 3 秒与第 4 秒加入近端语音，记录首个 RMS 高于 100 的帧起到 onset 帧末的时差。模拟播放器在 onset 后 40ms 停止，核对首个 final 保留 MONDAY。禁止用离线数字代替真实房间性能。

涉及真实麦克风和外放的现场验收由用户主动开启，确认连续两轮、朗读时嘴型、耳机及外放插话、关闭后不再转写。区分离线测试与实际声学环境的结果。


## 原生实时模型音频

原生链路由 `nowtime/adapters/audio/pcm.py` 的 `NativeAudio` 管理。创建后只在用户授权、连接就绪时调用 `start()`。关闭一个会话后为下一会话新建对象。所有事件来自音频工作线程，投递到连接队列或 Qt 信号时不要阻塞音频线程。发生设备错误时中止该会话，关闭时先 `close()`，退出前用 `wait_closed()` 等待设备释放。

- 单声道有符号小端 16 位 PCM。麦克风 16 kHz，每帧 160 个样本。经过 AEC 和本地 VAD 后，每 20 ms 把 640 字节交给 `emit("pcm", data)`，间歇和工具等待期间保持节奏。不要经 Sherpa 或 SAPI 中转，禁止以本地 ASR 文本代替麦克风数据。
- 模型音频 24 kHz，交给 `play(pcm24)`，以 240 个样本为一个设备回调块。允许接收任意分片，半个采样点留待下一片。外放回声参考仅采实际交给输出回调的音频，先将时间戳换算为 10 ms 的 16 kHz 等价样本时长，再用保留滤波器状态的重采样器把参考转换为 16 kHz。执行取消后已经输出的尾声仍需要消除。
- 普通实时模型在 `onset` 前清空旧播放，协议层同时丢弃在途旧音频，保留用户已发出的语音。对于 [Gemini Live Duplex 1 的连续音频](https://aistudio.google.com/docs/live-api/duplex) 使用 `overlap=True`。清理超前的前导静音，插话时若队列超过 250 ms，用 10 ms 交叉淡化过渡到最新的 250 ms。短重叠保留自然对话，照常发出 `onset` 取消旧动作。服务端发来的连续静音不能把嘴型或说话指示一直点亮。不要在该模式下用本地 VAD 关闭输出通道。
- `set_muted(True)` 只控制扬声器。`stop_playback()` 清空播放队列并继续收音。物理静音权限和输入停止由会话层处理。超出积压上限、录音溢出或设备停止响应时明确通知错误，避免上送不连续的指令。
- 运行 `.\build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_native_audio.py -v`。测试使用现有双语录音和模拟设备，覆盖真实 AEC3、VAD、重叠语音时序、24 kHz 到 16 kHz 的回声参考与中途取消。测试替身必须同时拦截 `sounddevice.RawInputStream` 和 `RawOutputStream`，按每 10 ms 触发各自的回调。模拟结果不能作为用户设备或云端时延。

## DeepSeek 重叠交谈

- `DeepAudio(..., adaptive=True)` 将起声时的播放决策交给会话层。音频工作线程照常投递 `onset`，不等待 Qt 或识别器。先撤销旧操作的执行权限。能否继续发声单独判断，短促附和不能成为动作授权。
- `duck(True)` 只改变当前会话的输出增益。已在说话时按样本在两块共 20 毫秒内降到 30% 幅度，`duck(False)` 在六块共 60 毫秒内恢复。途中改变方向从当前增益衔接。保留样本顺序和播放队列，首包尚未到达时可直接设为目标增益。静音、`stop_playback()` 和关闭清空增益状态。只凭 VAD 不能判断一句话的语义。
- 默认 `adaptive=False` 保留起声立即停播。Gemini 的 `overlap=True` 允许跳过超前的流式音频，这和需要保留每个音节的本地重叠播放互斥。
- 以实际输出的降音后 PCM 同时驱动嘴型和回声参考。可选本地 `observer(raw, playback)` 在设备工作线程与 AEC 共用一次 `reference.take` 返回的播放块。两路均为单声道 16 kHz 小端 int16，每帧 10 毫秒，前者是消回声之前的麦克风信号。观察器只做有界非阻塞入队，不能在这里做推理、联网或写录音。
- 离线复测运行 `.\build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p "test_*audio.py" -v`。模拟声卡用公开预录样本不同片段做收发重叠，逐样本检查音量、音节连续性、识别定稿和中途反向恢复。模拟外放时依据已降音的实际输出重建延迟回声。分别报告首个有效语音帧至 VAD 的耗时、语义判断和真机停播延迟，不能把检测耗时当成完整打断耗时。

## DeepSeek 流式语音输出

维护 `nowtime/adapters/models/deepseek/speech.py` 时，先核对[官方语音合成指南](https://api-docs.deepseek.com/zh-cn/guides/tts/)。此路径只上传拟朗读的回答文字，不发送麦克风 PCM。工具参数、推理过程与审批详情不能进入 `feed`。

- 每个会话使用一个 `DeepSpeaker`。提前分析时可用 `prepare()` 建立空连接，不能传入文本。定稿时 `begin()` 复用预连接或新建，连续调用 `feed(text)`，最后只调用一次 `finish()`。服务端终态必须是成功的 `finish` 消息。空操作的提前握手不应触发朗读或用户可见的凭证错误。`pending` 不包括未确认的候选。仅当用户开启只读提前合成时，使用 `speculate()`、`feed()` 与 `finish()` 生成封存的 PCM，最终确认后用 `commit_preview()` 释放。最多 1 秒缓冲，满时施加背压。提交返回 True 代表复用了连接，不能当作 PCM 已到达。实际播放状态还需检查设备队列。
- 回包是 24 kHz 单声道有符号 16 位 PCM，直接送入 `DeepAudio.play`。传输时保留被网络拆开的半个采样点，音频领先设备时限制入队速率。`emit` 只做即时入队或发出 Qt 信号，不阻塞。确认需要打断时先 `speaker.stop()` 阻断在途旧语音，再 `io.stop_playback()` 清空已收到的音频。收音保持工作。取消没有 done 回调，正常完成和失败各只发一次 done。
- 停播和释放连接分开处理。用户插话时先停止数据入队，异步等待 WebSocket 关闭握手。退出事件循环前要等所有正在收尾的任务，避免二次取消中断清理。用携带 `-Walways` 的本地回环测试检查资源警告和对端收到的关闭码。
- 密钥仅取 `DEEPSEEK_API_KEY`，请求头只交给 `api.deepseek.com`。禁止跟随重定向。仅 WebSocket 升级阶段明确收到 405、426、501 且尚未发送文字时，允许用同一官方端点的 HTTPS POST 按句接收 PCM。鉴权失败或已开始的流被截断时不可重试，以免重复朗读和计费。
- 在项目根目录运行 `.\build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_deep_speech.py -v`。测试只使用随机本地端口、模拟 HTTP、虚构凭据和静音。覆盖打断、抢先收音、身份错误、半包、故障不重放及关闭。

使用 `tests/voice/fixtures/real_speech.py` 验证播放预录样本时 Voice 与 DeepAudio 的真实解码。弱声可能没有 onset，收到首个有效 partial 或 final 也要让在途操作失效。用 `test_voice_cancel.py` 复现用户已键入新任务后迟到的旧转写。保留事件顺序和时间差，区分音频起点到停止信号与转写耗时。样本的来源、授权说明与完整性校验见 [重放脚本](../../../tests/voice/fixtures/real_speech.py)。
