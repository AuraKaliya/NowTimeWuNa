# 工程测试

开发期间按需测试，先选择直接涉及的类别、场景或方法，再根据公共契约和相邻调用方的影响扩大范围。正式验收另以冻结的安装原件执行。

实时协作的单入口与授权期限由[目标生命周期](session/test_task_scope.py)、[设置授权](session/test_visual_picker.py)和[面板预览](session/flows/panel_preview.py)覆盖。运行 `Test.ps1 -Feature Panel,Realtime,Native` 验证离线范围。核对语音定稿和文字提交后，同一目标补充在一次请求内完成取帧后的归属判断与首步规划。插问和独立目标也可能附带原授权现场，但不能提交操作。明确暂停时只核对文字，恢复前不读屏。核对输入框旧文字、迟到判断、过期审批及结束后的共享释放。用 [语音取消](voice/test_voice_cancel.py) 区分重复定稿和重新开口。离屏面板只使用合成窗口、合成语音事件和本机模拟回复。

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

## 快速响应和任务检查点

- [临时定位](duplex/test_listening.py)和[新帧唤醒](realtime/test_realtime.py)核对信号合并、无画面排队、过期撤销和同帧更新。未定稿时不提交任何界面操作。使用公开录音的复测入口见[语音技能](../.agents/skills/nowtime-voice/SKILL.md)。
- [任务簿](actions/test_task_memory.py)覆盖保存字段、未决回执、重新授权、同名窗口替换和断流。[离屏面板](session/flows/panel_preview.py)以合成数据验证审阅、写入、重开、接续和删除。使用 [日常任务](actions/test_daily.py) 核对授权变化时的实际提交次数和回执归属。

单目标的[回复契约](session/test_task_scope.py)逐个解析正常和暂停状态的提示示例。对照本机控制的 `null`、插问追问的短句、恢复引文和单步对象，拒绝类型错配、附加字段或缺少归属的裸动作。活动与暂停共用示例解析用例。核对最初要求、重复原话、跨插问的待答问题与回执，分别检查模型标签、应用实际接纳、进度答复与换目标后的授权释放。[转写](voice/test_voice.py)、[采集](voice/test_deep_audio.py)与[语音取消](voice/test_voice_cancel.py)分别核对识别段的时间基准、真实起声对应的样本位置和续句。测试时分开记录识别定稿、输入提交、模型归属、单步提交和目标实际响应，不能把提前报错作为耗时改善。

用[模型上下文](realtime/test_awareness.py)、[工具请求](providers/test_deep_model.py)和[实时票据](native/test_native_tools.py)复测持续共享。验证最新有效帧无需重复采集、缺帧或遮罩变化后不拼入旧现场、只读请求不带自主操作说明、定稿前在途预读不能转成操作票据。用离线 HTTP 传输检查接收方、图文数量与分片回复。真实服务时延和识别效果单独验证。

## 分层按需测试

同窗输入虚拟化专项用 `.\Test.ps1 -Feature PointerLab -MaxLevel 2`。只使用项目已有的 Qt 离屏平台和自建场景，输入为合成事件，验证双指针、用户接管、交错顺序、合成预编辑及共享拖动状态的反例。专项通过表示观测与对照符合实验预期。[常规专项](../tools/pointer_lab/实验说明.md)还覆盖由应用接纳的第二路拖动工具，以及[独立选区、工具与事务](../tools/pointer_lab/交互上下文.md)中的画笔、整组移动和文稿历史。另用[共享画布原生对照](../tools/pointer_lab/共享画布.md)单独构建并验证 Qt 5 和 Qt 6 的拖动状态隔离。[宿主接入](../tools/pointer_lab/宿主接入.md)的 Qt 6 标准控件纳入常规专项，[持续编辑](../tools/pointer_lab/持续编辑.md)覆盖原生拖选、连续键入和历史回放后的续写，[非文本原生工具](../tools/pointer_lab/非文本工具.md)验证双路连续调整、拖选和独立交互上下文。[共享矢量作品](../tools/pointer_lab/矢量作品.md)逐帧对照曲线和多边形、实际导出和原生撤销重做，含拖动中保存的反例。[复杂画布](../tools/pointer_lab/复杂画布.md)增加多作品绑定、嵌套变换及原生事务边界对照。[单工具宿主](../tools/pointer_lab/单工具上下文.md)覆盖原端持续按住时加入与退出、原生回放和实际重载。[单例工具与触点](../tools/pointer_lab/单例工具与触点.md)增加单处理器串扰、重复更新对照、主端接管和相邻续写的撤销保护。完整静止触点、可选位置绑定需匹配的 QtBase 开发包。[单一活动状态](../tools/pointer_lab/单一活动状态.md)覆盖保留主端鼠标的原生旋钮和滑块对照、值工具切换、临时 SQLite 作品发布前隔离及按原票撤回。[框架能力发现](../tools/pointer_lab/框架能力发现.md)校准标准控件的交互方式，检查主端持续拖动、单元格发布与旧票失效。[独立手势](../tools/pointer_lab/独立手势与写前检查.md)核对普通表单、长按暂停和恢复、写前监听与接管、进程退出。[控件与作品数据源](../tools/pointer_lab/控件与作品数据源.md)覆盖无父级映射、原件与文件回读、跨对象变更和异步调度。[逐格变更核验](../tools/pointer_lab/控件与作品数据源.md#允许继续的并发更改)检查另一格落盘、撤回、连接重开及关闭回滚日志。[作品事务](../tools/pointer_lab/作品事务实验.md)检查两格原子提交、未读游标、同值赋回和离屏工具与事务联测。[存储边界自动发现](../tools/pointer_lab/存储边界自动发现.md)检查命中点、真实驱动、分支隔离和提交期间各层读值，随 PointerLab 运行。[原生隔离预演](../tools/pointer_lab/visibility/隔离预演.md)需另外构建两版 Qt 离屏工具，独立核对主端轨迹、过期与零写入。[原生关系发现](../tools/pointer_lab/native_discovery/原生关系发现.md)单独构建纯 C++ 宿主和观察模块。[Qt 启动插件与原生手势](../tools/pointer_lab/native_plugin/原生独立手势.md)须单独构建运行，对照等量换绑、重绘、同源旁支及主动轮询越界。[跨宿主多笔复验](../tools/pointer_lab/native_plugin/跨宿主复验.md)直接使用已核实的同一手势模块。Swing [自动根发现](../tools/pointer_lab/swing/自动根发现.md)、[跨根关联](../tools/pointer_lab/swing/多根关联.md)与[写前监听及列标识](../tools/pointer_lab/swing/写前监听与列标识.md)对照独立使用无头 JDK，[JHotDraw 绘图历史](../tools/pointer_lab/swing/JHotDraw实验.md)另需指定实验库。Qt 5 启动插件与表单库单用 `Verify.ps1 -HostsOnly`。Blender 后台和 inkex 协议须显式复验。原始反例、合作工具和原生对照分别报告，不能代替真人同窗或第三方应用验收。

从仓库根目录使用 [Test.ps1](../Test.ps1)。开发时由[测试技能](../.agents/skills/nowtime-testing/SKILL.md)根据用户目标和风险选测。统一入口调用现有 unittest、专项流程及原始业务判据。旧的分类、独立流程和整库复核继续保留。

```powershell
.\Test.ps1 -List
.\Test.ps1 -Changed -PlanOnly
.\Test.ps1 -Feature CanvasDrag -Details
.\Test.ps1 -Feature Interruption,VoiceCancel -Quick -PlanOnly
.\Test.ps1 -Task PIX-04,RACE-04
.\Test.ps1 -Feature Transfer -Repeat 3
.\Test.ps1 -Case TASK-003 -Json
.\Test.ps1 -Full -PlanOnly
```

| 目标 | 选择方式 | 核对结果 |
| --- | --- | --- |
| 工作区影响 | 默认或 `-Changed`。指定阶段起点用 `-Base <提交>` | 已提交到当前工作区的差异、暂存、未暂存、新增与改名两端。文档改动核对本地引用 |
| 指定范围 | `-Feature`、`-Task`、`-Case`、`-Method` 可合并，数组支持逗号分隔。方法用 unittest 全名 | 功能、任务关联方法和调用方去重。拖动与中断互补离线判据，实测仅选指定任务 |
| 选择层次 | `-Level N` 只取该层，`-MaxLevel N` 累加到该层，默认到 L2，`-Quick` 到 L1 | L0 始终核对静态清单。L1 规则、L2 受控集成、L3 实际适配、L4 在线面板。层外结果不计入通过。基线无改动时预览显示无计划，实际执行退出 2 |
| 完整范围 | `-Full` 可配层级，默认仍只到 L2 | 可调度范围按层统计。独立交互方法见 `separate`，不会直接启用独占鼠标的旧入口 |
| 预览 | `-PlanOnly` 不写记录，`-Details` 显示逐个命中理由，`-Json` 输出计划及结果 | `reasons` 对应离线方法，`outside` 表示层外候选，`missing` 表示层内未满足条件，`skills` 给出专项指引 |
| 复核与复测 | `-Review <运行编号>`、`-RetryFailed <运行编号> -PlanOnly` | 复测只选原入口和输入条件下的离线失败或受阻项、实测启动前的条件缺失项，默认各一次。扩围、已启动或状态不明的实测须先检查现场，再按任务显式规划。另建编号，重新核对权限和状态，绝不自动重放未确认的写入 |

### 功能与影响分析

[功能索引](runner/功能索引.json)登记源码归属、技能、规则和集成测试模块或类、外部用例与任务。可用 `-List` 查看全部标识。明确功能会合并对应的关联检查。Git 改动还会查找[静态调用方](runner/impact.py)，包括函数内导入和夹具。案例有 `CanvasDrag`、`InputConflict`、`Interruption`、`VoiceCancel`、`Transfer` 和 `Blender`。支持 `-Feature InputConflict -Changed` 取并集。阶段收尾指定本次开发的起点，避免只检查最后一次提交之后的改动。

动态导入、外部软件和运行时协议无法完全靠静态分析确认。公共契约和未知路径保守扩大选测。扩大后的真实实验须重新指定明确的功能、任务或完整范围。新模块未登记时不得自动运行，改动既有模块仍须审查新增方法的外部依赖。测试入口、判据和用例修订变化也要复查选择规则。修改测试体系时以 `-Feature TestSystem` 复测，定期用 `-Full` 对照定向结果，检查是否漏测。

### 外部资源和验收

以下全为预览。仅在授权与环境满足时去掉 `-PlanOnly`。L3 的 TASK-001 使用本机受控规划与真实专窗。L4 的 TASK-002 加[两项面板探索](session/fixtures/面板探索.json)、TASK-003 使用真实在线面板。原 TASK-001 和 TASK-002 的独立在线控制器仍按原[专项规范](actions/实际任务库与评测规范.md)执行。不要用这些入口互相代替。

```powershell
.\Test.ps1 -Case BLENDER-001 -Level 3 -Apps -PlanOnly
.\Test.ps1 -Case LIVE-001 -Level 3 -Online -Budget 1 -PlanOnly
.\Test.ps1 -Task PIX-04,RACE-04 -Level 4 -Pair -Desktop -Apps -Online -Budget 12 -PlanOnly
.\Test.ps1 -Task DISC-01,LOOK-02,FLOW-07 -Level 4 -PlanOnly
```

- `-Desktop` 可见专窗，`-Apps` 真实程序，`-Device` 对应设备，`-Online` 对应联网服务。L4 要求干净工作树。在线须另给正整数 `-Budget`，按请求次数在同次运行中共享，含补发和复核。该值是请求数上限，不能直接推算费用。权限只使已选项具备执行条件。
- 统一入口使用项目内的临时目录。跨卷移动和需独占输入的旧方法在 `separate` 中单列，均未覆盖。在系统临时目录与项目确实位于不同卷且两处均获准使用时，单独执行 `tests/run/RunApps.ps1 -Case MOVE-001`。同卷时保留受阻记录。
- 未指定输入时采用空闲条件。支持的专窗任务使用 `-Typing` 单独验证定向持续输入，或 `-Pair` 先空闲后持续输入。两种条件独立计数，真人另列。运行实测前确认用户没有使用语音或鼠标，核对无用户实例、仅操作专用数据。工作树内的统一实测入口互斥，跨工作树和旧脚本不要并跑。
- `-Repeat N` 在独立进程重建每批条件，稳定性评估建议至少三轮。首次通过和每轮均通过分别按入口、编号、输入方式计数。计划内缺项不得缩小分母。出现中止、意外干扰或未确认的资源状态，先核对真实终态再决定复测。真实任务失败后不自动连续重试。
- `build/regression-runs/<编号>/` 保存计划、各批次记录、结果和摘要。执行时检测文件快照变化。单项通过、受阻、失败和证据异常分列。复核对照计划、尝试顺序和文件摘要，受测工程一致时还会重读关联实测原件。代码变化后只读历史摘要，不作为当前通过证据。不得把真实屏幕、对话或密钥写入测试记录。工程退出码沿用下文约定。预览成功不表示授权充分或实测通过。

## 边听边做与专业技能

用项目解释器运行。下列首项为离线定向回归，后两项按已安装的本机应用单独选择。

~~~powershell
.\Test.ps1 -Feature Duplex,TaskMemory
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.apps.flows.blender_flow
~~~

- Blender 使用出厂场景及真实插件通道，替代无头窗口路由。主动示范后改尺寸重建，核对原网格、选区、数量和新尺寸。组合后一步复查上一步产物。再验证单网格、共享网格、固定数量阵列和取消选择。两个专项均不衡量真人语音延迟、真实指针干扰或多窗口前台切换。
- [普通软件](actions/test_software.py)与[技能流程](actions/test_skills.py)通过合成窗口和受控写入覆盖无插件示范、保存重载、换布局与目标、部分覆盖、接管、受保护对象变化、回执丢失、单位检索、修订、回退和删除。模拟调用不代表实际软件已经兼容。
- [界面预览](session/flows/panel_preview.py)以离屏 Qt 验证技能审阅、追加、历史版本和资料展示。旧版载入后必须重新预演，查看资料不会提交操作。

## 单窗视觉探索

从根目录运行 `.\Test.ps1 -Feature VisualExplore`。L1 核对原话、区域、变化、经验版本和授权。L2 覆盖只读定位、模型分工、局部识字、虚拟指针、离屏授权、实际会话到模拟窗口消息、结果核验与接管让出。合成图和协议替身不会启动真实软件或调用服务。另用 `-Feature Vision,Canvas,InputConflict,Planning` 检查相邻功能。新的实际软件场景与独立验收判据见[视觉探索专项](actions/视觉探索专项.md)。

## 桌面实际任务

从[实际任务库与评测规范](actions/实际任务库与评测规范.md)查找初态、用户原话、独立终态判据与实机计分表。运行 `.\tests\run\RunActions.ps1 -Case TASK-001` 只验证关联的离线路径，未连接真实应用。负向用例和正向完成分开计分。[实机执行入口](desktop/flows/live_tasks.py)默认只列计划，启动专用窗口前请先阅读[输入条件和实测边界](actions/实际任务库与评测规范.md#专用窗口实测)。

跨应用长任务见 [TASK-002 逐步探索](actions/实际任务库与评测规范.md#逐步探索和跨应用任务)。`RunActions.ps1 -Case TASK-002` 仅做离线检查。实机必须同时显式选择该库、在线模式及任务。各任务库独立保留版本和报告。

[画布、输入接管与 Blender](actions/实际任务库与评测规范.md#画布与输入接管) 使用 TASK-003。运行 `RunActions.ps1 -Case TASK-003` 只做离线检查。[实测入口](session/flows/visual.py) 默认仅列出 15 条指令。按当次授权执行后通过[证据复核](session/flows/visual_review.py)核对单轮或双轮。

[日常入口面板验收](session/flows/daily.py) 先运行 `python -m tests.session.flows.daily` 列出 20 项。含两项没有专用适配的多层 WPF 任务和 TASK-002 的 18 条原话。测试授权与桌面空闲要求见[实机规范](actions/实际任务库与评测规范.md#日常入口面板验收)。

## 按业务找测试

| 脚本 | 类别和主要责任 |
| --- | --- |
| RunSetup | setup，配置、工程和启动 |
| RunSession | session，桌宠、面板和生命周期 |
| RunRealtime | realtime，观察和普通会话 |
| RunActions | actions，动作、取消与恢复 |
| RunDesktop | desktop，窗口、显示与输入 |
| RunApps | apps，资源管理器、文件和专业软件 |
| RunVoice | voice，录放、设备、识别与音频 |
| RunDuplex | duplex，持续输入、预定位和改口 |
| RunProviders | providers，模型商与流式协议 |
| RunNative | native，音画输入、文字回复和实时工具 |
| RunVision | vision，识字和视觉推理 |

脚本统一位于 `run/`，扩展名为 `.ps1`。各类 `test_*.py` 保留可发现的 unittest 方法。`fixtures/` 管理本类别对象与恢复，`flows/` 管理集成操作。跨类别的无业务判定辅助放在 `support/`。直接运行独立流程使用包名，例如 `python -B -X utf8 -m tests.voice.fixtures.real_speech --help`。不得在导入阶段开始真实操作。

### 遮挡与恢复

- [合成窗口](desktop/test_privacy.py)对比公开术语和字段值。检查文字、摘要之外的控件、负坐标、原尺寸细节、拼接窗口和显示器的像素。定位不明或两次检测不一致时禁止输出不可靠图像。
- [连续观察](desktop/test_watch.py)和[恢复调度](actions/test_monitor_recovery.py)分别核实同源重采、缓存撤回、迟到帧、超时、改口和终止。恢复只允许重新核对未提交的操作。
- [原生工具](native/test_native_tools.py)和[发送循环](native/test_native_wire.py)核对断点前的票据和编码结果失效。[语音取消](voice/test_voice_cancel.py)核对设备错误先阻止排队语音，文字入口保留，旧流退出后才能重开。

### 桌面界面离屏检查

`.\tests\run\RunSession.ps1` 会在独立 Qt 离屏进程使用 100%、150%、200% 缩放，检查首页与更多菜单、权限重置、进度和诊断信息、输入草稿、停止、确认目标和对话框按钮。使用合成窗口与默认偏好，不枚举真实桌面、不连接服务、不启动设备。

共享范围用 40 个同名弹窗、超长标题、子窗口和两块模拟屏幕检查真实弹层尺寸。列表宽度不能超过输入框或 448 逻辑像素，最多 6 整行，短屏自动缩减。覆盖分类增减、无结果后恢复、鼠标与键盘选取、取消、刷新和协作窗口排重。普通下拉用额外的长选项验证滚动。

需要对照外观时，在项目根运行 `.\build\venv\Scripts\python.exe -B -X utf8 -m tests.session.flows.panel_preview --save`，查看 `build/界面-*.png`。其中 `界面-选择窗口.png` 和 `界面-筛选弹窗.png` 按实际位置叠放授权框和下拉层。离屏预览显示角色模型尚未就绪时的插画，未加载实际 Live2D、窗口管理器及显示设备。

### 同机协作与软件插件

- [输入归属](actions/test_input_state.py)和[提交时接管](actions/test_worklist.py)检查导向目标的菜单、移动、插入符和迟到占用。[通用操作](actions/test_operations.py)覆盖 UIA 原值、回读、权限和本机具名操作。[文件测试](apps/test_file_tasks.py)使用合成文件检查复制、改名、同名冲突和取消。
- [长程任务](actions/test_task_memory.py)覆盖 151 步记录、受保护原话、未决写入、交还与查询。[流程偏好](actions/test_routines.py)覆盖明确保存、丢弃错误数据、参数复用、单位和版本失效及删除。
- [知识检索](apps/test_guidance.py)和[合成建模](apps/test_modeling.py)检查解析、授权、几何拓扑、回执、用户后来修改网格、取消与原生工具参数来源。合成接口不启动 Blender，不能证明真实 API、撤销栈和选区行为。下方既有 BLENDER-001 实机用例仅覆盖旧版视口与渲染能力。
- 真实建模需另行实测。在专用副本上对比宿主输入、IME、前台与剪贴板。建模核实物体身份、局部尺寸、3D 游标位置、原选择与活动物体、撤销一步和工程未保存。确认用户接管、删除或修改该物体后不会误报成功。

- `.\tests\run\RunActions.ps1 -Case COOP-001` 使用合成窗口检查用户接管、相同画面的不同焦点、独立任务继续、依赖改变、取消和复查。完整类别还验证延迟完成只更新进展、重复动作保护、授权失效与状态隔离。
- `.\tests\run\RunApps.ps1 -Scope RealApps -Case BLENDER-001` 需要 PATH 中有 Blender 5.x。只运行独立后台进程，使用出厂场景，不安装插件。主程序和插件端走实际共享内存、实际视口和操作回执。前台、窗口身份及接管信号由测试提供。通过条件包括状态回读、模式变化、取消、超时、用户先改和只读拒绝。在编辑模式中还要核对单独授权的渲染设置，改变相机和帧范围应使旧结论失效。
- 在专用空闲桌面执行 `CheckDesktop.cmd --ci`，验证真实后台控件、已经满足的一项不重复点击、另一项实际勾选与整组结果。对照系统输入、焦点和指针变化。后台 Blender 测试无法代替交互桌面验收。
- `.\build\venv\Scripts\python.exe -B -X utf8 -m tests.duplex.flows.deep_overlap --sweep` 使用公开录音、模拟输入设备、真实识别器与 Qt 队列检查开麦首句、弱声、撤销、预定位和定稿顺序。样本定义与校验见 [real_speech.py](voice/fixtures/real_speech.py)。该专项不操作桌面，不调用模型服务。

## 运行条件和结果

默认 `Offline` 使用合成输入、模拟设备、受控回环、本地文件和已准备的公开样本。可能使用本机 Node 和语音识别。默认清除交互、在线和 OCR 开关。离线预期跳过的专用方法仍逐项列出。缺少实际需要的输入、解释器或跨卷条件按阻塞核对。用例需额外资源时显式传入对应范围和编号。

- `Desktop / WATCH-001` 在空闲桌面操作专用窗口。`RealApps / FILE-001` 启动专用资源管理器和测试桌宠，使用合成画面与临时文件。
- `Device / VISION-001` 先核对 GPU 算子，再验证识字结果和退出。`Online / LIVE-001` 仅在已有授权和服务配置时发送固定问候。上述用例均不由默认离线运行开启。
- 退出码 0 表示当前规定范围通过，1 表示有实际失败，2 表示条件不足或中断，3 表示清单、加载、发现或结果异常。预览成功只说明计划可读。工程记录只保存身份、状态与必要原因，禁止把凭据或个人输入放进断言和跳过理由。
- 兼容入口仍为根目录 `CheckDesktop.cmd`、`CheckDeepSeek.cmd`、`CheckNative.cmd` 与 `TestWindow.cmd`、`TestFamily.cmd`。两个练习窗口不计入测试结果。原命令的测试范围和历史记录见 [ACCEPTANCE.md](../ACCEPTANCE.md)。

## 编写与审查

小检查随业务测试文件，测试类使用显式方法。用 unittest 断言或显式异常说明预期。检查提交前状态、实际生效、退出与资源释放。新故障先给出可复现步骤和失败依据。实现不能依赖其他测试类顺带提供的辅助函数。

复杂场景在所属类别 `cases/<稳定编号>/case.json` 保存修订、目标、范围、执行目标和独立判据。以 [MOVE-001](apps/cases/MOVE-001/case.json) 和 [VISION-001](vision/cases/VISION-001/case.json) 为例。用例专属输入随用例维护，大型及受限资源采用外部版本和摘要。新用例需核对执行类型、隔离、失败恢复与范围，不能让声明扩大默认执行条件。多项结论共用一次执行时按运行编号取证，避免重复累计。发布验收另保存候选、计划修订、测试内容、脚本、输入与脱敏结果。


### 分件规划与 Blender 验收

离线使用 `Test.ps1 -Feature Blender` 和 `tests.actions.test_worklist`，检查新授权、状态目标、依赖、整组预检、接管和未知结果。真实模型需明确授权，单独使用 [分件实测入口](apps/flows/live_blender_features.py)。从仓库根执行，场景选项为 `cup`、`vase`、`jug` 或 `twin`。

```powershell
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.apps.flows.live_blender_features --real-model --case jug
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.apps.flows.live_blender_features --real-model --case jug --desktop
```

第一条使用实际 Blender 后台进程，测试管道代替 Win32 传输。经真实模型和产品协议生成目标，使用插件写入。单独读取网格，检查封闭性、射线量得的腔深和底厚、附着干涉、间隙、修改量及受保护对象。摄影棚只复制本轮新物体，输出侧视、斜俯视及可打开的测试副本。向模型单独提交两图检查可见外观。最后移动一个顶点，验证原写权限暂停。保留失败轮次，区分规划、实际效果、视觉不符和连接异常。

第二条只在桌面空闲时执行，使用真实测试窗、Watch、后台提交、Blender 主线程操作符与共享内存回执。起步前和操作间核对输入，发现接管即停止。只发合成要求和插件摘要，不上传窗口内容。计时从规划前起，到每次回读生效为止。桌面实测和后台测量各自独立，不将两个进程的几何当成同一作品。结果保存在本地发布测试的多目标建模专项中。
