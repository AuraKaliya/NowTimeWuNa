---
name: nowtime-background
description: 在 NowTime 中维护无需逐步批准的后台操作、整屏到窗口映射、虚拟指针及自主模式打断。用于处理“屏幕点不动”“抢了鼠标”和多窗口误点，普通前台确认及截图问题另见 nowtime-desktop。
---

## 从界面追到真实动作

1. 先看 `dialogs.SharedPicker`、`watch.Source` 和 `realtime.Options`。权限只在本次共享有效。改变来源重置只读和跟随。整屏需要图像能力与 `interactive`，后台需要 `operate` 和 `autonomous`，与仅限白名单的 `auto` 互斥。只读会话、提醒和暂定转写都不能发起操作。
2. 控件编号仅对一帧有效。跟随窗口时从 `window_tree.Family` 取得已核验的子进程或弹窗。整屏时在 `displays.catalog` 按 Z 序记录可见控件和客户区，先做隐私遮罩，再用 `present` 在本机保留原尺寸参考图。模型只接收缩略图和过滤后的描述。禁止记录真实截图、控件、用户对话和密钥。
3. 普通协作、DeepSeek 和原生工具共用 `operations.queue` 和 `execute`。虚拟鼠标由 virtual_pointer 维护物理和预览位置。默认在桌面显示，允许改为监控预览或隐藏。只有排除采集成功且鼠标穿透的自有指针可以跳过图层枚举。切换显示不重发动作。操作需复核本代请求、当前帧和停止信号。整屏由 `bind` 将全局编号或坐标转换为局部目标，`materialize` 在工作线程复核遮挡、身份和保护字段。不要依照模型提供的句柄查找目标。
4. 普通控件和画布由 `background.execute` 执行，真实资源管理器的打开与移动由 `explorer_files.execute` 核对两端并执行。先检查控件身份及状态，再使用控件模式或发往特定 HWND 的消息。拒绝高风险目标、未核验的盲点、全局按键、覆盖已有文本和跨窗画布拖动。严禁激活窗口、移动系统指针、借剪贴板粘贴或退回前台输入。第三方应用可以忽略指令或自行抢焦点，发生异常就停下。
5. 取消要覆盖预告、执行、拖动释放和回调。用 `ActionFence` 等待旧线程退出并请求新观察。已经提交的输入不可假设撤销成功。结束或改口时清空指针、放大图及排队动作。每轮上限 12 步。

## 验证

在普通单步和依赖任务中都模拟预告复核之后、资源线程首次提交之前的接管。让菜单、窗口拖动或插入符归属单独变化，按受影响的窗口检查未发出、停止重试、无关目标继续。虚拟焦点只能按仍唯一的原控件重定位，按下状态不早于提交。回归入口为 `COOP-001`。

- 运行项目根目录的 `CheckDesktop.cmd --ci`。只用自建 Win32 测试窗和内存屏幕。保留真实控件和进程边界，对系统输入及激活 API 设置失败断言。
- 复现高分辨率误判时，对比 2560 × 1440 遮罩后的原始画面和实际客户区。不要放宽统一像素阈值。覆盖负坐标、遮挡、同名控件、保护区域动态变化及拖动中止。
- 复测 `tests/actions/test_virtual_pointer.py` 与 `tests/apps/flows/virtual_mouse_flow.py`，验证显示切换、指针穿透、合成显示器恢复及实际文件落点。复核 `build/auto-operation.png`、`build/auto-complete.png`。移动中的外部鼠标会干扰绝对位置对比，分开报告 API 调用、前台变化和静止指针测试。
- `build\venv\Scripts\python.exe tools\diagnostics\verify_desktop_model.py` 默认离线。仅在获得联网授权后加 `--live`，仅发送两帧合成数据。另用 `python -B -X utf8 -m tests.desktop.flows.background_flow --live-fixture` 在明确授权下以三次真实请求检查专用 Win32 控件和 Qt 连续调度。线上测试不使用真实屏幕，禁止直接执行未核对目标的模型回复。

后台入口统一用 `input_focus` 检查前台、键盘和鼠标捕获，检查失败不切换焦点。网页和资源管理器有专用操作路径，普通浏览器后台 Invoke 和资源管理器 SelectionItem.Select 曾实测激活目标，不可作为回退。真实应用验收按 [多应用技能](../nowtime-apps/SKILL.md) 复测。
