---
name: nowtime-native
description: 开发或调试 NowTime 原生端到端音视频、Gemini Live Interactions、千问 Omni、临时鉴权、双向 PCM 与异步控制工具时使用。覆盖原生音视频会话与普通按需实时协作的隔离、回环验收和改口处理。
---

# 原生音视频

先查 [Gemini Live Interactions](https://aistudio.google.com/docs/live-api/live-interactions)、[Duplex 1](https://aistudio.google.com/docs/live-api/duplex) 和 [Qwen Omni Realtime](https://help.aliyun.com/zh/model-studio/realtime) 的当前协议，再读 `nowtime/adapters/models/live/protocol.py` 与 `nowtime/adapters/models/live/qwen.py`。所有模块位于 `nowtime`。音频处理、回声和窗口输入还遵循 [voice](../nowtime-voice/SKILL.md) 与 [desktop](../nowtime-desktop/SKILL.md)。

## 数据路径

- 原生模式在 `NativePicker` 中逐次明确开启。连接检查只做模型握手，无媒体、工具或真实音频设备。临时凭证只向对应域发送，切换清空。配置文件只保存实时预设索引。禁止把实时密钥传给普通模型商或写入日志。
- `native_wire.Wire` 的网络线程独占协议状态。音频采集与模型回包使用独立方向，不能等待 ASR 最终文本或调用本地合成。保持 16 kHz 的 PCM 输入和 24 kHz 输出。仅回声消除参考做下采样。JPEG 压缩不能阻塞双向音频，只保留一张待处理画面。按 1 FPS 限制发送，即使用户没有说话，画面也要继续更新。
- Gemini Duplex 1 使用 Live Interactions，要求 store=false。不能向它发中途文字或手动 VAD。静音和操作期间持续传 PCM。模型没有按回合中断事件，允许语音重叠，控制输出积压。排空通知后用同一交互编号恢复，不能自动开启新会话。退出后明确请求完成。
- 千问先等 session.created，发设置，确认 session.updated 再传音视频。先追加 PCM 后发图。仅把当前 response_id 的音频和函数调用交给界面。保留已经开始的用户音频，取消输出不清上行音频缓冲。
- `native_hub.Call.receive` 检测到插话立即向桌面线程发停止信号。Qt 处理会话令牌、字幕、审批和工具结果。普通协作路径的字幕不能作为原生请求重新发送。关麦、收起和切换时结束连接，迟到事件不能进入新会话。

## 工具执行

只读模式不声明工具。整屏与子窗必须通过 `Session.owns` 和最新画面校验。操作模式当用户说话或提交文字后，才允许模型通过 read_window 拿到新帧和一次性票据。act_window 消耗票据，过期、重复、窗口状态变化和动作越界都拒绝。逐步确认与连续导航保留各自的审批规则。选择 [自主操作](../nowtime-background/SKILL.md) 时通过 `operations.queue` 直接调度后台动作，仍要校验票据、场景与用户打断。动作后等采样起点晚于上一步结束才返回结果。插话时撤销旧票据，已经交给系统的输入无法回滚。用 `tests/native/test_native_tools.py` 验证这些边界。

## 复测

从项目根目录运行 `build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p "test_native_*.py" -v`、`test_qwen_live.py` 对应的发现命令与 `CheckNative.cmd --ci`。集成脚本固定 127.0.0.1 随机端口，虚构凭证，模拟声卡与模型，仅使用专用 Win32 子窗口。保留独立 HTTP 禁用、指针禁用、外部模型禁用和真实麦克风禁用。测试慢速压图、插话打断审批、执行中取消、关麦和模型切换。对外报告必须区分模拟服务、服务端握手以及真实模型对话。
