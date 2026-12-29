---
name: nowtime-native
description: 开发或调试 NowTime 千问实时音画输入、纯文字输出、临时鉴权、WebSocket、转写和实时工具时使用。
---

# 实时音画输入

核对[客户端事件](https://help.aliyun.com/zh/model-studio/client-events)和[服务端事件](https://help.aliyun.com/zh/model-studio/server-events)。按 `nowtime/adapters/models/live/` 下的 protocol、qwen、wire 跟到 `nowtime/application/modes/native.py`。

## 数据路径

- 只允许登记的模型、固定地域和匹配的临时凭据，禁止重定向。3.8 的工作空间 ID 必须是单个合法 DNS 标签。在「实时协作」选择支持的模型和地域，单独确认连续发送声音和所选画面。切换接收方清空临时输入和传输许可，结束时释放凭据。旧设置中的千问编号 1 至 4 保持对应关系，其余服务不自动改选。
- 先确认 `session.updated` 明确返回仅文字模态再开麦。检查连接时不上传媒体和工具。麦克风 16 kHz，JPEG 约每秒一帧。检测意外模型音频时终止，不得以本机丢弃替代协议约束。检查输入积压与断流，不能重发旧指令。
- 稳定转写和可修订部分只用于候选，操作必须依据完整的 completed 文本。新输入和停止撤销旧代次、票据、待批提案和未完成的请求。工具完成事件去重，按 call_id 回传一次。核对模型文字增量与用户转写能分别更新。禁用跨会话迟到事件。

## 工具执行

只读模式不声明工具。整屏与子窗必须通过 `Session.owns` 和最新画面校验。操作模式可在说话时预读当前共享窗口，不发票据。用户指令定稿或提交文字后，重新调用 read_window 取得新帧和一次性票据。act_window 消耗票据，过期、重复、窗口状态变化和动作越界都拒绝。画面中断或遮罩改变后，即使内容相同也须重新读窗。用 `tests/native/test_native_wire.py` 验证正在编码的旧帧不会在恢复后发出。逐步确认与连续导航保留各自的审批规则。选择 [自主操作](../nowtime-background/SKILL.md) 时通过 `operations.queue` 直接调度后台动作，仍要校验票据、场景与用户打断。动作后等采样起点晚于上一步结束才返回结果。插话时撤销旧票据，已经交给系统的输入无法回滚。用 `tests/native/test_native_tools.py` 验证这些边界。

## 复测

先运行 `.\Test.ps1 -Feature Native`。仅在有专用空闲桌面且授权后运行 `CheckNative.cmd --ci`。使用 127.0.0.1 随机端口、临时测试凭证、模拟麦克风与专用窗口。复查慢速图像处理不会阻塞输入，错误配置不上传，执行中能改口，关麦退出，键盘接管和预设切换后旧字幕不会重启任务。分开报告回环验证、真实服务握手及真实模型对话。
