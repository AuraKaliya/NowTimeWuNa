---
name: nowtime-deepseek
description: 调整 NowTime 的 DeepSeek 应用层双工、端点检测和提前决策、声音预连接、工具反馈和能力探测时使用。覆盖双声道轮次判断、短附和与取消竞态、延迟计量和安全复测。
---

# DeepSeek 双工

## 实时双工的文字模式

入口默认 deep="text"。使用 DeepAudio(input_only=True)，不建 DeepSpeaker、声卡输出或播放看门狗。provider=None 只能本地处理，不能借用默认 Flash。文字会话的连接池和提前发送独立，问答、变化提醒、委派绑定同一授权服务。内置 Qwen3-VL 使用 Managed 按会话托管，在发送请求体前再次检查服务进程。未启用早期发送时仅允许本机提示。启用后只读回复可在 panel.draft 临时预览，定稿不匹配、改口、输入、结束均撤下。任何操作仍要求定稿和当前授权。

手动停止和拒绝卡片先废弃已排队的语音代次。新 onset 另有序号，排队的旧 final 不能发起后台分析。续说时测试前半句补尾字的 partial/final 及再次 quiet。界面测试用 tests/duplex/flows/deep_flow.py。仅在已安装本机 GPU 组件时跑 tests/vision/flows/text_gpu_flow.py，用公开样本与模拟声卡核对预览实际绘制和定稿复用，不要输出原文。

本机视觉的短问题放在图片后再次强调，保留原始时间线，禁止携带操作工具。启用两个 GPU 组件后用 tests/vision/flows/gpu_pair.py 复测六张合成图。帧序号不得泄露测试答案。必须核对完整回复，输出首段时延、整卡显存采样值和命中次数即可。

从 [README](../../../README.md) 和 [验收记录](../../../ACCEPTANCE.md) 理解对外能力。依次查看 `nowtime/adapters/audio/streaming_asr.py`、`nowtime/application/modes/duplex.py`、`nowtime/adapters/models/tool_calls.py`、`nowtime/adapters/models/deepseek/speech.py`。共享授权和动作衔接在 `nowtime/application/modes/standard.py`、`nowtime/ui/controller.py`。同时参考 [实时协作](../nowtime-realtime/SKILL.md)、[语音](../nowtime-voice/SKILL.md) 与 [桌面操作](../nowtime-desktop/SKILL.md)。

## 分清通道

本机同时录放和识别。Flash 接收文字、选定的关键帧和控件，使用 SSE 流式返回文字或一个函数调用。独立的语音服务接收文本，返回 24 kHz PCM。不要将图文请求记作视频通话，不能在授权范围外改用云端识别。仅语音时禁止创建屏幕观察器。后台操作与整屏授权见 [nowtime-background](../nowtime-background/SKILL.md)。操作模式禁止提前播放或由暂定结果直接执行动作。主动分析只读，节流，不能取得动作授权。

## 避免把停顿当成确认

1. 在动作阶段或强打断模式，音频线程唤醒停止事件并清空播放队列。Qt 收到通知后撤销卡片和迟到消息，记录已做步骤。智能插话仅在有可播放数据、未执行或等待批准且不会继续产生动作时暂时降低音量。打字、关麦与 Esc 始终直接中止。
2. 开启提前分析时，FlashSession 只复用本会话内的 HTTP 连接。首次和空闲后可 GET 官方 models 预热，失败不重发推理。静音 320 毫秒后等待解码器补字，参考最新本地轮次信号动态延迟。每个话语最多一次提前请求。只有明确启用 fast、没有任何工具且朗读开启，才允许 speculate 缓存候选语音。不显示、不授权、不执行，commit_preview 成功后绝不重复投递相同文本。关闭或误判时 stop，失败时正常合成。未开启时仅 prepare 空连接。
3. 最终转写、窗口、变化历史和时间都通过校验才能复用。画面变过又恢复也应重算。采样时间必须严格晚于上一次动作退出和改口。Windows 同一个计时刻度上的事件不能证明先后。下一步只用重新观察的结果。
4. 不朗读流式工具参数。校验完整调用、结束标记、当前会话与窗口后，走已有单步授权。用户插话时作废未执行步骤，已提交的输入可能部分完成。切换会话或音色不能复用旧输出。

## 让话与附和

读 `nowtime/application/modes/floor.py`、`nowtime/adapters/audio/turn_audio.py` 和 `nowtime/application/modes/interruptions.py`。两路 PCM 只进本地队列。每 40 毫秒运行一次，落后 200 毫秒的结果作废，间断后重置状态。模型进程内加载本地校验过的图，加载失败时告知用户回退到时长与转写。语音模型的 BARGE_IN 可能早于普通话“对”的转写，不能单凭该事件取消。先降低音量，配合文字和时长判断。把 VAD 起点、开始降音、真正停播、确认转写分开计时。

短附和仅在桌宠说话时有效。不能把“对了”“嗯但是”“继续点击”当附和。新 onset 允许新指令。同一短声重复定稿时不能重复提交。句中续说时前半句的迟到 final 不能单独触发动作。若不再收到后半句，丢弃悬空内容，提示用户重说。

## 复测

日常先运行 `Test.ps1 -Feature Interruption,VoiceCancel,Duplex`。`CheckDeepSeek.cmd --ci` 仍会打开专窗，只有需要该专项、已获桌面授权且确认空闲时才运行。再按需运行 `build\venv\Scripts\python.exe -X utf8 -m tests.duplex.flows.deep_overlap --sweep`，用同一条“对”录音改变相对时刻。不要把不同偏移当作不同说话人。该入口清空外部凭据，使用模拟设备、公开预录样本、回环服务和自建窗口。专门检查空连接未发文本、旧响应被丢弃、预判期间不操作、改口只执行新要求和采样时间相等的边界。

仅在已获准的情况下运行验收记录中的联网脚本。保留固定测试数据和样本校验，禁止上传真实桌面、私人音频或在日志写入密钥。模型列表与 HTTP 成功均无法证明识别正确。用反转顺序的色块、真实工具参数以及模拟完成后的复核分别判断。区分语音终点、转写定稿、首个语音包、模拟播放和取消信号。真实外放延迟及回声需现场复核。

验证 `VoiceTurns` 在识别线程与界面线程之间隔离旧话轮。弱声缺少 onset 的情况要分别重放 partial 和 final。真实应用试验分开统计本地解码、取消信号、应用执行和 Flash 决策，明确哪几步来自固定脚本。参看 [多应用验收](../nowtime-apps/SKILL.md)。
