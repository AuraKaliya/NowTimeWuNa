---
name: nowtime-realtime
description: 修改 NowTime 的持续观察、画面时序、主动提醒、全双工中途改口、跨轮取消或多步导航时使用。覆盖会话状态、事件竞态和跨模块验收。
---

# 实时协作

## 本机交互与委派

文字回复先经 interaction 和 local_intent。UIA 目标需唯一，OCR 只能定位或显示，禁止作为点击凭据。识别“本机 识字”等拼句后不将结果加入模型上下文。仅本机授权的明确复选框指令可走现有队列，人工批准也用精确 TogglePattern，结束后用 ActionFence 后的新帧核实，未知结果不重试。测试 tests/realtime/test_interaction.py、tests/realtime/test_local_intent.py、tests/voice/test_voice_cancel.py。

delegation.Analysis 只读。前台补充问题不应终止独立分析，替换、取消、超时和关会话必须忽略迟到回复。用 Qt 排队 final 后紧接停止、弱声仅 final 取消后台分析、语音续说和快速切换窗口的序列覆盖。后台自动提醒需要走同一配置的服务。

三种输入方式复用 ListeningPreview。普通协作与[本机转写](../nowtime-deepseek/SKILL.md)共用语音轮次和停顿衔接。[实时音画输入](../nowtime-native/SKILL.md)使用独立的连接和服务端转写。三者共用窗口权限、动作复核与 ActionFence。仅麦克风模式不创建 Watch。

先读 `nowtime/application/session.py` 的 Session、`nowtime/application/modes/standard.py` 的 LiveLink，再沿 `nowtime/ui/controller.py` 中的 receive_audio、hold、execute 追踪一次打断。UIA、声音和协议的修改分别配合 [desktop](../nowtime-desktop/SKILL.md)、[voice](../nowtime-voice/SKILL.md)、[providers](../nowtime-providers/SKILL.md)。

## 保持三件事独立

1. 本机观察只在显式选定范围内运行。Watch 保存最新帧和有限变化帧。Qt 定时拉取最新版本，禁止把高频帧或 base64 逐个放进 Qt 队列。临时缺帧保留原会话，清除旧预览、历史、示范和提醒，等待同一来源的新画面。覆盖两次界面刷新之间的断点，按 `Frame.continuity` 核实旧缓存不会拼入下一段。来源失效或范围改变须重选。整屏默认只读。用户显式选择操作时按 [nowtime-background](../nowtime-background/SKILL.md) 同时校验显示器和每帧的可见窗口。
2. 模型请求使用当前帧、有限的近期变化和会话内对话。只读问答、操作和提醒使用独立协议。只有操作模式允许提议单步动作。提醒不接收先前工具结果，不得生成动作。首次采样只建立基准。有变化时合并事件，空闲且用户已开启时每十秒最多请求一次。两次连续变化不应丢掉前一个尚未被分析的基准。仅在当前请求有效返回后 acknowledge。用取消后的迟到回调测试下一次提醒仍会触发。
3. 操作和收音并行。onset 在设备侧设置当前 stop，Qt 处理 hold。partial 可以查询和预定位。默认在 final 后提交。只有本次明确允许的独立协作浏览器一格滚动可以提前。提醒、审阅、连续导航、后台操作和分批输入期间都要能打断。语音回应不能批准已经失效的提案。

## 收音中的独立步骤

- [首步](../../../nowtime/application/conversation/early.py)仅从任务菜单开启。检查稳定前缀、后半句、新采样、同一页面、输出焦点与用户让出。改口应由音频线程先撤销，不能等 Qt 处理。用户声称只想知道方法时不滚动。
- 用 tests/duplex/test_early_steps.py 和[独立页面](../../../tests/apps/flows/web_early.py)分别对照定稿先到、回执先到、提交前改口、停止后迟到和原生工具隔离。分别检查页面偏移和剩余指令次数。结果未知时不重发，已发生的操作不自动撤销。
- 多步任务用 tests/actions/test_skills.py 检查失效预演、未决回执与后续步骤的绑定。中断中的操作应切断可保存步骤的连续性，不能盲接下一条成功记录。

## 改口时保留事实

长任务回归用 `tests.actions.test_task_memory` 覆盖超过近期对话和详细记录容量的情况。检查未决提交在清除摘要和交还后仍受保护。只读菜单查询不得中断在途工作或把旧菜单作用到下一共享，保存流程只允许明确选中的已核实操作。

- hold 使上一代迟到的文本、提议、提醒和计时器失效。保留已做步骤、未批准候选的名称和必要的回复片段。操作中断只记录可能部分完成，不假定回滚成功。等待 ActionFence.released，帧的采样起点要晚于上一步完成时间。Windows 上相同时间戳的两件事无法判定先后。帧与上一步完成时间相等时必须等下一帧。验证旧线程恰好在新请求进入等待前完成的情况。
- 只有完整的本地短语才能当作停止命令。“停一下，改成另一个”仍是有效新指令。共享继续时不可带入过时控件编号。按 Esc 或结束共享后新任务不得读到旧画面或上下文。单窗、组合和整屏的 Session.deferred 仅用于还没发出的操作。恢复时核对代次、原批准方式与最新目标。已提交的操作只核对结果，不能因缺帧重放。复测 tests/actions/test_monitor_recovery.py。提前滚动缺帧后保留已处理前缀，定稿不能重发同一步。
- 自动导航需要明确授权、白名单和现场复核。用户接管焦点或鼠标时不要强行重试。风险动作保持拦截。只有已通过校验的操作才可进入工作线程。

## 专业技能的连续核验

测试通用示范时，保持窗口、标签、角色和运行编号不变，只让第二个控件从可读变未知，再从未知恢复。示范前后、选取第一步和真正提交前都要核对整组可读目标集合及受保护状态。任何缺口都应停下，不得根据其余项猜测、发出前一步或在恢复后自行重试。另测用户在预演后短暂进入又离开窗口，旧预演必须失效。覆盖见 tests/actions/test_software.py 与 tests/actions/test_skills.py。

## 验收与记录

运行 `build\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -p test_realtime.py -v`。再运行 `build\venv\Scripts\python.exe -X utf8 -m tests.realtime.flows.realtime_flow`。后者只观察自建 Win32 窗口，拦截网络、录放音、鼠标位移和按键注入。模拟前台与命中位置，通过子窗口真实句柄验证 TogglePattern 调用，并检查每次重新采样看到的状态。专用桌面空闲时可另加 `--foreground` 测试真实命中路径。持续观察吞吐、旧任务收到停止信号的时间、离线双讲检测时间与实际交谈响应时间要分别报告。

窗口组必须在动作前后复核来源与客户区，禁止复用旧帧的局部编号。用户改口后撤销所有旧步骤，等最新确认转写和新观察。用 [多应用回归](../nowtime-apps/SKILL.md) 检查音频输入、挂起的网页点击、切回子窗口和资源管理器选中结果。
