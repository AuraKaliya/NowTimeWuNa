---
name: nowtime-deepseek
description: 调整 NowTime 实时协作的本机识别、DeepSeek 图文流、停顿预分析、工具反馈、预览撤销和输入时延。
---

# 实时协作的语音和工具反馈

从 [实时协作设置](../../../nowtime/ui/dialogs.py) 跟到 [输入状态](../../../nowtime/application/conversation/listening.py)、[语音和工具](../../../nowtime/application/modes/duplex.py)及[模型请求](../../../nowtime/adapters/models/tool_calls.py)。本机识别是输入能力。按本轮选择绑定服务与授权，麦克风默认关闭。仅开麦时不采样屏幕，关麦结束会话。共享窗口时关麦保留范围和键盘。仅本机不发模型请求，不自动回退到线上。

## 停顿、预览与改口

- 开启操作时只允许本机预读。中间转写不进入模型历史，不建立动作票据。预览标注按当前共享对象和输入修订重算。图像、标题、范围、控件、历史变化或执行未退出时，旧候选不能直接转正。
- 只有只读会话显式允许预分析时，才把暂定转写发送给本轮选定的模型。每句话限制一次，微小停顿用本机 DuplexTurn 单路句尾概率辅助调度，检测器不可用时仍可用静音等待。不要用句尾概率替代定稿。
- 文字流、提醒和后台分析绑定选择的服务。主动分析始终只读。提前请求和最终请求分别测量，先核实画面和文本一致再复用。模型只交付文字和结构化提案，按 [后台操作](../nowtime-background/SKILL.md) 复核结果。
- 手动停止和拒绝卡片先废弃已排队的语音代次。新 onset 另有序号，排队的旧 final 不能发起后台分析。续说时测试前半句补尾字的 partial/final 及再次 quiet。界面测试用 tests/duplex/flows/deep_flow.py。仅在已安装本机 GPU 组件时跑 tests/vision/flows/text_gpu_flow.py，用公开样本与模拟声卡核对预览实际绘制和定稿复用，不要输出原文。
- 本机视觉的短问题放在图片后再次强调，保留原始时间线，禁止携带操作工具。启用两个 GPU 组件后用 tests/vision/flows/gpu_pair.py 复测六张合成图。帧序号不得泄露测试答案。必须核对完整回复，输出首段时延、整卡显存采样值和命中次数即可。

## 验证

日常先运行 `.\Test.ps1 -Feature Interruption,VoiceCancel,Duplex,Provider`。另见[语音输入](../nowtime-voice/SKILL.md)的预录样本检查。明确获准使用空闲专用桌面后可运行 `CheckDeepSeek.cmd --ci`。只有用户授权服务与费用后才可运行 `tools/diagnostics/verify_deepseek.py --live`，使用合成双状态窗口，分别报告文字流及动作提案，不把模型提案当成真实操作。
