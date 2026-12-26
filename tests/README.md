# 工程测试

开发期间按需测试，先选择直接涉及的类别、场景或方法，再根据公共契约和相邻调用方的影响扩大范围。正式验收另以冻结的安装原件执行。

从项目根目录运行。默认使用 `build/venv`，可用 `-Python` 指向另一套符合项目要求的解释器。正式候选请在对应的隔离副本运行，并额外验证实际交付入口。执行本页的工程检查不产生正式发布结论。

```powershell
.\tests\run\RunAll.ps1 -PlanOnly
.\tests\run\RunAll.ps1
.\tests\run\RunApps.ps1 -Case MOVE-001
.\tests\run\RunApps.ps1 -Scope RealApps -Case FILE-001 -PlanOnly
.\tests\run\RunVision.ps1 -Scope Device -Case VISION-001 -PlanOnly
.\tests\run\ReviewRun.ps1 -Run <运行编号>
```

预览静态读取目标、用例说明、所需条件与阻塞项，不导入产品或执行用例。首次正式执行时核对环境和授权。运行器保存独立的 `build/test-runs/<运行编号>/plan.json`、`result.json` 与摘要，`-OutputDirectory` 可指定另一份工程结果根目录。审查使用相同输出根，校验原记录并返回原退出码。只有计划而无结果表示尚无可用结论。

## 桌面实际任务

从[实际任务库与评测规范](actions/实际任务库与评测规范.md)查找初态、用户原话、独立终态判据与实机计分表。运行 `.\tests\run\RunActions.ps1 -Case TASK-001` 只验证关联的离线路径，未连接真实应用。负向用例和正向完成分开计分。[实机执行入口](desktop/flows/live_tasks.py)默认只列计划，启动专用窗口前请先阅读[输入条件和实测边界](actions/实际任务库与评测规范.md#专用窗口实测)。

跨应用长任务见 [TASK-002 逐步探索](actions/实际任务库与评测规范.md#逐步探索和跨应用任务)。`RunActions.ps1 -Case TASK-002` 仅做离线检查。实机必须同时显式选择该库、在线模式及任务。各任务库独立保留版本和报告。

[画布、输入接管与 Blender](actions/实际任务库与评测规范.md#画布与输入接管) 使用 TASK-003。运行 `RunActions.ps1 -Case TASK-003` 只做离线检查。[实测入口](session/flows/visual.py) 默认仅列出 15 条指令。按当次授权执行后通过[证据复核](session/flows/visual_review.py)核对单轮或双轮。

[日常入口面板验收](session/flows/daily.py) 先运行 `python -m tests.session.flows.daily` 列出 24 项。含两项没有专用适配的多层 WPF 任务和 TASK-002 的 22 条原话。测试授权与桌面空闲要求见[实机规范](actions/实际任务库与评测规范.md#日常入口面板验收)。

## 按业务找测试

| 脚本 | 类别和主要责任 |
| --- | --- |
| RunSetup | setup，配置、工程和启动 |
| RunSession | session，桌宠、面板和生命周期 |
| RunRealtime | realtime，观察和普通会话 |
| RunActions | actions，动作、取消与恢复 |
| RunDesktop | desktop，窗口、显示与输入 |
| RunApps | apps，资源管理器、文件和浏览器 |
| RunVoice | voice，录放、设备、识别与音频 |
| RunDuplex | duplex，双工会话和插话 |
| RunProviders | providers，模型商与流式协议 |
| RunNative | native，原生音视频和实时工具 |
| RunVision | vision，识字和视觉推理 |

脚本统一位于 `run/`，扩展名为 `.ps1`。各类 `test_*.py` 保留可发现的 unittest 方法。`fixtures/` 管理本类别对象与恢复，`flows/` 管理集成操作。跨类别的无业务判定辅助放在 `support/`。直接运行独立流程使用包名，例如 `python -B -X utf8 -m tests.voice.fixtures.real_speech --help`。不得在导入阶段开始真实操作。

### 桌面界面离屏检查

`.\tests\run\RunSession.ps1` 会在独立 Qt 离屏进程使用 100%、150%、200% 缩放，检查首页与更多菜单、权限重置、进度和诊断信息、输入草稿、停止、确认目标和对话框按钮。使用合成窗口与默认偏好，不枚举真实桌面、不连接服务、不启动设备。

共享范围用 40 个同名弹窗、超长标题、子窗口和两块模拟屏幕检查真实弹层尺寸。列表宽度不能超过输入框或 448 逻辑像素，最多 6 整行，短屏自动缩减。覆盖分类增减、无结果后恢复、鼠标与键盘选取、取消、刷新和协作窗口排重。普通下拉用额外的长选项验证滚动。

需要对照外观时，在项目根运行 `.\build\venv\Scripts\python.exe -B -X utf8 -m tests.session.flows.panel_preview --save`，查看 `build/界面-*.png`。其中 `界面-选择窗口.png` 和 `界面-筛选弹窗.png` 按实际位置叠放授权框和下拉层。离屏预览显示角色模型尚未就绪时的插画，未加载实际 Live2D、窗口管理器及显示设备。

### 同机协作与软件插件

- [输入归属](actions/test_input_state.py)和[提交时接管](actions/test_worklist.py)检查导向目标的菜单、移动、插入符和迟到占用。[通用操作](actions/test_operations.py)覆盖 UIA 原值、回读、权限和本机具名操作。[文件测试](apps/test_file_tasks.py)使用合成文件检查复制、改名、同名冲突和取消。
- [长程任务](actions/test_task_memory.py)覆盖 151 步记录、受保护原话、未决写入、交还与查询。[流程偏好](actions/test_routines.py)覆盖明确保存、丢弃错误数据、参数复用、单位和版本失效及删除。[工作桌面](session/test_work_session.py)只核对路径与进程编号的分离。
- [知识检索](apps/test_guidance.py)和[合成建模](apps/test_modeling.py)检查解析、授权、几何拓扑、回执、用户后来修改网格、取消与原生工具参数来源。合成接口不启动 Blender，不能证明真实 API、撤销栈和选区行为。下方既有 BLENDER-001 实机用例仅覆盖旧版视口与渲染能力。
- 独立工作桌面与真实建模需另行实测。在专用副本上对比宿主输入、IME、前台与剪贴板，验证断开后不重放。建模核实物体身份、局部尺寸、3D 游标位置、原选择与活动物体、撤销一步和工程未保存。确认用户接管、删除或修改该物体后不会误报成功。

- `.\tests\run\RunActions.ps1 -Case COOP-001` 使用合成窗口检查用户接管、相同画面的不同焦点、独立任务继续、依赖改变、取消和复查。完整类别还验证延迟完成只更新进展、重复动作保护、授权失效与状态隔离。
- `.\tests\run\RunApps.ps1 -Scope RealApps -Case BLENDER-001` 需要 PATH 中有 Blender 5.x。只运行独立后台进程，使用出厂场景，不安装插件。主程序和插件端走实际共享内存、实际视口和操作回执。前台、窗口身份及接管信号由测试提供。通过条件包括状态回读、模式变化、取消、超时、用户先改和只读拒绝。在编辑模式中还要核对单独授权的渲染设置，改变相机和帧范围应使旧结论失效。
- 在专用空闲桌面执行 `CheckDesktop.cmd --ci`，验证真实后台控件、已经满足的一项不重复点击、另一项实际勾选与整组结果。对照系统输入、焦点和指针变化。后台 Blender 测试无法代替交互桌面验收。
- `.\build\venv\Scripts\python.exe -B -X utf8 -m tests.duplex.flows.deep_overlap --sweep` 使用已校验的公开语音样本和模拟设备检查短回应、降音、恢复和改口。样本及前置条件见[验收记录](../ACCEPTANCE.md)。

## 运行条件和结果

默认 `Offline` 使用合成输入、模拟设备、受控回环、本地文件和已准备的公开样本。可能使用本机 SAPI、Node 和语音识别。默认清除交互、在线和 OCR 开关。离线预期跳过的专用方法仍逐项列出。缺少实际需要的输入、解释器或跨卷条件按阻塞核对。用例需额外资源时显式传入对应范围和编号。

- `Desktop / WATCH-001` 在空闲桌面操作专用窗口。`RealApps / FILE-001` 启动专用资源管理器和测试桌宠，使用合成画面与临时文件。
- `Device / VISION-001` 先核对 GPU 算子，再验证识字结果和退出。`Online / LIVE-001` 仅在已有授权和服务配置时发送固定问候。上述用例均不由默认离线运行开启。
- 退出码 0 表示当前规定范围通过，1 表示有实际失败，2 表示条件不足或中断，3 表示清单、加载、发现或结果异常。预览成功只说明计划可读。工程记录只保存身份、状态与必要原因，禁止把凭据或个人输入放进断言和跳过理由。
- 兼容入口仍为根目录 `CheckDesktop.cmd`、`CheckDeepSeek.cmd`、`CheckNative.cmd`、`CheckRealApps.cmd` 与 `TestWindow.cmd`、`TestFamily.cmd`。两个练习窗口不计入测试结果。原命令的测试范围和历史记录见 [ACCEPTANCE.md](../ACCEPTANCE.md)。

## 编写与审查

小检查随业务测试文件，测试类使用显式方法。用 unittest 断言或显式异常说明预期。检查提交前状态、实际生效、退出与资源释放。新故障先给出可复现步骤和失败依据。实现不能依赖其他测试类顺带提供的辅助函数。

复杂场景在所属类别 `cases/<稳定编号>/case.json` 保存修订、目标、范围、执行目标和独立判据。以 [MOVE-001](apps/cases/MOVE-001/case.json) 和 [VISION-001](vision/cases/VISION-001/case.json) 为例。用例专属输入随用例维护，大型及受限资源采用外部版本和摘要。新用例需核对执行类型、隔离、失败恢复与范围，不能让声明扩大默认执行条件。多项结论共用一次执行时按运行编号取证，避免重复累计。发布验收另保存候选、计划修订、测试内容、脚本、输入与脱敏结果。
