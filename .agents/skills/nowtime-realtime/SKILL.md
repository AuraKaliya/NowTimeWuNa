---
name: nowtime-realtime
description: 修改 NowTime 的持续观察、画面时序、主动提醒、全双工中途改口、跨轮取消或多步导航时使用。覆盖会话状态、事件竞态和跨模块验收。
---

# 实时协作

## 本机交互与委派

文字回复先经 interaction 和 local_intent。UIA 目标需唯一，OCR 只能定位或显示，禁止作为点击凭据。识别“本机 识字”等拼句后不将结果加入模型上下文。仅本机授权的明确复选框指令可走现有队列，人工批准也用精确 TogglePattern，结束后用 ActionFence 后的新帧核实，未知结果不重试。测试 tests/realtime/test_interaction.py、test_local_intent.py、test_voice_cancel.py。

delegation.Analysis 只读。前台补充问题不应终止独立分析，替换、取消、超时和关会话必须忽略迟到回复。用 Qt 排队 final 后紧接停止、弱声仅 final 取消后台分析、语音续说和快速切换窗口的序列覆盖。后台自动提醒需要走同一配置的服务。

本技能中的分句识别和模型请求适用于普通实时协作。原生音视频采用独立长连接和服务端工具调用，参照 [nowtime-native](../nowtime-native/SKILL.md)。DeepSeek 双工见 [nowtime-deepseek](../nowtime-deepseek/SKILL.md)。DeepSeek 智能插话期间的只读降音、短附和、句中衔接与提前合成以该技能为准。三种模式共用窗口权限、动作复核与 ActionFence。仅语音模式不创建 Watch。

先读 `nowtime/application/session.py` 的 Session、`nowtime/application/modes/standard.py` 的 LiveLink，再沿 `nowtime/ui/controller.py` 中的 receive_audio、hold、execute 追踪一次打断。UIA、声音和协议的修改分别配合 [desktop](../nowtime-desktop/SKILL.md)、[voice](../nowtime-voice/SKILL.md)、[providers](../nowtime-providers/SKILL.md)。

## 保持三件事独立

1. 本机观察只在显式选定范围内运行。Watch 保存最新帧和有限变化帧。Qt 定时拉取最新版本，禁止把高频帧或 base64 逐个放进 Qt 队列。单窗口来源失效时结束共享。整屏短暂缺帧保留同一会话，清除旧预览和提醒，等待新画面。显示器断开或范围改变须重选。整屏默认只读。用户显式选择操作时按 [nowtime-background](../nowtime-background/SKILL.md) 同时校验显示器和每帧的可见窗口。
2. 模型请求使用当前帧、有限的近期变化和会话内对话。只读问答、操作和提醒使用独立协议。只有操作模式允许提议单步动作。提醒不接收先前工具结果，不得生成动作。首次采样只建立基准。有变化时合并事件，空闲且用户已开启时每十秒最多请求一次。两次连续变化不应丢掉前一个尚未被分析的基准。仅在当前请求有效返回后 acknowledge。用取消后的迟到回调测试下一次提醒仍会触发。
3. 播放和采集并行。onset 设置当前 stop 并切断播放，Qt 处理 hold，partial 只更新字幕，final 才能提交。提醒、合成、审阅、连续导航预告、后台操作预告和分批输入期间均应能打断。不要把语音“继续”解释为批准高风险步骤。

## 改口时保留事实

长任务回归用 `tests.actions.test_task_memory` 覆盖超过近期对话和详细记录容量的情况。检查未决提交在清除摘要和交还后仍受保护。只读菜单查询不得中断在途工作或把旧菜单作用到下一共享，保存流程只允许明确选中的已核实操作。

- hold 使上一代迟到的文本、提议、提醒和计时器失效。保留已做步骤、未批准候选的名称和必要的回复片段。操作中断只记录可能部分完成，不假定回滚成功。等待 ActionFence.released，帧的采样起点要晚于上一步完成时间。Windows 上相同时间戳的两件事无法判定先后。帧与上一步完成时间相等时必须等下一帧。验证旧线程恰好在新请求进入等待前完成的情况。
- 只有完整的本地短语才能当作停止命令。“停一下，改成另一个”仍是有效新指令。共享继续时不可带入过时控件编号。按 Esc 或结束共享后新任务不得读到旧画面或上下文。整屏的 Session.deferred 仅用于还没发出的操作。恢复时核对代次、原批准方式与最新目标。已提交的操作只核对结果，不能因缺帧重放。复测 tests/actions/test_monitor_recovery.py。
- 自动导航需要明确授权、白名单和现场复核。用户接管焦点或鼠标时不要强行重试。风险动作保持拦截。只有已通过校验的操作才可进入工作线程。

## 验收与记录

运行 `build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_realtime.py -v`。再运行 `build\venv\Scripts\python.exe -X utf8 -m tests.realtime.flows.realtime_flow`。后者只观察自建 Win32 窗口，拦截网络、录放音、鼠标位移和按键注入。模拟前台与命中位置，通过子窗口真实句柄验证 TogglePattern 调用，并检查每次重新采样看到的状态。专用桌面空闲时可另加 `--foreground` 测试真实命中路径。持续观察吞吐、旧任务收到停止信号的时间、离线双讲检测时间与实际交谈响应时间要分别报告。

窗口组必须在动作前后复核来源与客户区，禁止复用旧帧的局部编号。用户改口后撤销所有旧步骤，等最新确认转写和新观察。用 [多应用回归](../nowtime-apps/SKILL.md) 检查音频输入、挂起的网页点击、切回子窗口和资源管理器选中结果。
