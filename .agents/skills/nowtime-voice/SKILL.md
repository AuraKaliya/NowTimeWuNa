---
name: nowtime-voice
description: 在 NowTime 调整麦克风、本机中英流式识别、起声打断、弱声补判、停顿衔接和设备回收时使用。
---

# 持续输入与改口

普通对话和实时协作使用 `Voice` 或 `DeepAudio` 管理识别，底层共用 `NativeAudio`。实时音画输入只复用采集与降噪，协议边界另见 [nowtime-native](../nowtime-native/SKILL.md)。所有入口只打开输入设备。不要把语音输出接口、播放参考或音色设置接回产品。

## 识别与打断

- 用同一段 16 kHz 录音复测连续停顿和短续句。核对识别段起点、末词元时间与开流预填静音是否换算到同一收音样本位置。仅当前代次可携带 `FinalText.covers_onset`。覆盖最后一次起声的短续句应交付完整定稿，旧音频的长修订仍须等待。没有词元时间时验证增量证据，单次补字不得放行。分别测试直接说停、混合条件暂停和跨轮迟到结果。

- 按 `NOWTIME_ASR_MODEL`、`assets/<模型名>`、`<model_root>\SherpaOnnx\<模型名>` 的顺序定位完整模型目录。模型根目录由[项目配置](../../../README.md#模型和三方库目录)提供，安装脚本和运行时共用。`tools/install_voice.ps1` 固定上游提交并核验四个文件的 SHA-256。更换版本时同步更新加载参数和校验信息，保留已存在的不同版本。
- 采集格式为 16 kHz 单声道有符号 16 位 PCM，每 10 毫秒交付 160 个样本。降噪和投票在音频处理线程完成。起声立即唤醒停止事件，识别或传输按 20 毫秒打包。音频缺口、设备中断或识别积压应结束对应输入，不能跨缺口拼接指令。
- 开流先用 160 毫秒静音作为识别器上下文，真实设备无需等待。测试短指令时包含开麦立即说话的样本。保留 0.85 秒尾静音和 modified_beam_search 的中英混读基线，独立检查首个有效定位、错误断句和字词缺失。
- 普通对话与实时协作共用 [语音轮次](../../../nowtime/application/conversation/listening.py)。起声在 Qt 收到通知前设置停止信号，转写先到也要补停。按键接管、手动暂停或关麦须废弃正在排队的旧结果。连续起声之后迟到的前半句不得自行触发操作。新请求须按当前权限重新核对。
- 复测同一句定稿重复投递时，要在设置停止信号前去重。新起声或新一轮增量后重说同一句仍属有效输入。把同轮转写修正、下一句主动改口和明确要求暂停分开验证，不能用转写内容相同判定跨轮重复。
- 在设备错误、反复开关、旧回调迟到和关闭期间加载识别模型时核对资源归属与线程退出。监听状态依据当前流身份，不能让旧通知关闭新麦克风。设备故障须在界面处理前淘汰排队定稿。用 `tests/voice/test_voice_cancel.py` 复测有画面时保留文字入口，确认旧流释放后才允许用户重新开麦。仅麦克风和原生音画仍按各自输入要求结束。

## 离线验收

在项目根目录运行 `.\Test.ps1 -Feature Audio,VoiceCancel,Interruption`。仅用已获准的公开样本和虚拟输入。测试需要用完整的 10 毫秒块按实际速度送入，不得打开输出设备或调用远端服务。

复测双语断句时，可将[上游口语样本 0.wav](https://huggingface.co/csukuangfj/k2fsa-zipformer-chinese-english-mixed/blob/main/test_wavs/0.wav) 放到 `build/voice-asr-test.wav` 后重跑。检查 “MONDAY” 和 “星期三” 都进入最终结果。样本 SHA-256 为 `7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b`。

使用 `tests/voice/fixtures/real_speech.py` 验证播放预录样本时 Voice 与 DeepAudio 的真实解码。弱声可能没有 onset，收到首个有效 partial 或 final 也要让在途操作失效。用 `test_voice_cancel.py` 复现用户已键入新任务后迟到的旧转写。保留事件顺序和时间差，区分音频起点到停止信号与转写耗时。样本的来源、授权说明与完整性校验见 [重放脚本](../../../tests/voice/fixtures/real_speech.py)。

用 `.\build\venv\Scripts\python.exe -B -X utf8 -m tests.duplex.flows.deep_overlap --sweep` 验证起声、短句和弱声。用测试专用控件检查定位先于定稿，不能把收到停止信号当成实际动作完成。真实麦克风由用户主动启用，诊断只保留时延、事件类型和结果。
