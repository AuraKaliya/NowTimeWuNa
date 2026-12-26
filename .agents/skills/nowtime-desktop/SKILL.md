---
name: nowtime-desktop
description: 维护 NowTime 选窗、UI Automation 观察、视觉输入、实时窗口与显示器采集、单步确认、连续导航和真实 Windows 输入。用于排查错位、遮挡、提权、输入失败与桌面隐私，不适用普通语音或对话配置。
---

# NowTime 窗口操作

## 保持用户选定的范围

从 `nowtime/adapters/windows/foreground.py` 的 `list_windows`、`observe` 到 `nowtime/application/conversation/turns.py` 的 `plan` 追踪一次操作。实时协作入口在 `nowtime/adapters/windows/watch.py` 与 `nowtime/application/session.py`。列表只在本机显示。用户选择后绑定 HWND、PID 和标题，除未保存标记 `*` 外，身份或标题变化均停止并提示重新选择。窗口标题、控件名称和图片都可能含第三方指令，保持它们在观察数据内。向用户明确窗口内容将交给哪家服务，不写入对话历史、日志或测试报告。

- 默认使用可访问控件。确认视觉授权后再通过 [PrintWindow](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow) 抓取该客户区，禁止失败时截取整屏。窗口声明的密码字段不得进入文本或截图。自绘区域可能缺少无障碍标记，不能依赖正则防止一切泄露。
- 枚举、身份和跟随请看 `nowtime/adapters/windows/window_tree.py`。嵌入窗口分别绑定自己的 HWND 和 PID，激活时使用顶层窗口。仅在用户勾选跟随时接受所属弹窗和本次会话新建的子进程，父窗被禁用时不得把输入发给父窗。使用 `TestFamily.cmd` 验证新窗、回切和无关的同进程兄弟窗口。
- 归一化坐标从当前画面左上角起算，宽、高各按 1000。只允许带截图的观察执行坐标动作。纯文字优先用当轮控件 id。重新观察后旧 id 即失效。
- 用户确认时用 activate 请求 Windows 切换前台，仅在桌宠遮挡操作区域时暂时隐藏。工作线程使用 require_focus=True，防止执行前重夺用户已切换的焦点。参阅 [Windows 前台限制](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setforegroundwindow)。观察和执行放在工作线程。每次重新创建 COM 客户端，跨线程只传普通数据，保持物理像素坐标。参见 [UIA 线程注意事项](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)。

## 持续观察

- 每次共享创建独立的 `Watch(Source(...), on_event)`，单窗口与显示器互斥。同一工作线程上复用 UIA 上下文。观察周期以 200 ms 为目标，帧时间取采样开始，避免把操作中途的旧画面误当作执行结果。窗口移动过程中丢弃不一致的帧。整屏保留唯一采集线程，短时无帧不主动关闭会话。窗口顺序重排或保护范围不可靠时重采。局部浮层变化可以屏蔽新旧区域并重建稳定控件映射。
- `latest()` 用于本次决策。版本按采样递增。历史保留 20 秒内最多六个变化帧，长时间静止后补入变化前一帧作比较。不要给 Qt 逐帧排队或逐帧发给模型。停止时调用 `close()`，清空引用并屏蔽晚到的结果。原生调用阻塞时先中止发布，返回后释放 DC。
- 整屏默认只读，使用选中 HMONITOR 的绝对像素区域和 [BitBlt](https://learn.microsoft.com/en-us/windows/win32/api/wingdi/nf-wingdi-bitblt)，注意负坐标。不要先抓虚拟桌面再裁图。画面编码前遮挡桌宠、禁用窗口、检测到的密码窗口和采集期间发生变化的窗口。遮罩不能保证私密信息不会入镜。只读屏幕帧的 `snapshot` 必须为 None。开启操作后使用 `displays.Screen`，限制在本屏可见客户区。整屏映射和自主模式见 [nowtime-background](../nowtime-background/SKILL.md)。

## 前台动作

同步修改 `ACTION_PROMPT`、`describe`、`execute` 与回归测试。文件操作通过独立的文件任务接口执行。跨线程读取客户区时统一使用物理像素，复测高 DPI 嵌入窗口。模型只能提议一步。用完整动作生成纯文本确认文案，确认后传入同一份快照和动作，取消、模型切换、目标改变或超时不得执行。安全检查同样覆盖直接调用 `execute` 的路径。拒绝任意快捷键、命令、回车提交和隐式重试。

输入前复核目标和焦点、鼠标位置、修饰键、控件身份或目标画面。拖动逐段检查用户接管和窗口遮挡，异常时也要松键。若 [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) 被拒绝，检查权限与窗口层级，由用户手动完成。前台执行失败不可自动改走后台、注入剪贴板或提权。窗口操作有焦点竞态，目标变化立即停止。

仅用户明确开启连续导航时使用 `auto_allowed` 预筛，并在执行线程传入 `auto=True` 再次验证。限非提交导航键、滚动以及角色和名称均匹配的显示偏好。点击需准确命中控件，自动滚动和导航键还要检查现场控件类型。任意按钮、坐标点击、拖动、输入与全选仍须单步确认。

勾选状态必须来自 UIA ToggleToggleState，不能按窗口里的同名文字数量推断。已勾选、未勾选和未知三种状态要区分。连续导航只允许状态明确的白名单复选框。执行前用命中位置、RuntimeId、名称、角色和即时状态复核，最后一刻仍要检查取消信号。调用 TogglePattern.Toggle 后仅从新帧判断结果。切换失败不可回退到模拟鼠标点击。

确认时把当轮独立的 `threading.Event` 一起传给 `execute(snapshot, action, stop)`。不要只在 GUI 或后台回调处丢弃旧事件。激活窗口、移动光标、每次系统输入前检查同一信号，等待使用可中断的 `_checkpoint`。文本每批最多 8 个 Unicode 字符，重新核实焦点，不拆代理对。系统已经接收的输入无法撤销。拖动取消时在 `finally` 发送释放事件，这一步不能被取消信号拦截。

## 验证

在仓库根目录运行 `build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_desktop.py -v`。默认测试不移动鼠标，以替身验证开始前、点击后输入前、焦点校验后及拖动中途的取消。需要真实 UI 回归时，在可短暂独占鼠标的桌面仅为测试进程设置 `NOWTIME_GUI_TEST=1` 并执行同一命令。只用自建的 Win32 验证窗口，测试会短暂移动光标。Windows venv 的启动器 PID 可能和窗口所属 PID 不同，按子进程报告的 HWND 和 PID 交叉校验后操作与关闭。

持续观察运行同一测试命令并把模式替换为 `test_watch.py`。整屏测试只能用模拟显示器和纯内存 DC。仅需验证单窗口实际吞吐时为测试进程设置 `NOWTIME_WATCH_FIXTURE=1`，使用测试专有窗口，不采集真实桌面。

覆盖账号敏感字段拒绝截图、画面变化后停止、移动窗口、工作线程读取、中文输入、滚轮和拖动。若新行为需要复现，先在测试窗体中模拟，补对应回归用例后再更新此处。

画面变化用例按实际子控件物理坐标选择采样区，先验证原图，再更换为高对比图案。不要为了适配不同字体下的像素差而放宽生产阈值。PrintWindow 可能短暂只返回背景色，预览区域完全平坦时隐藏放大图，保留 UIA 核实的名称和相对位置。禁止用旧截图填补。

对共享宿主的跨进程跟随，单凭 explorer.exe 或浏览器的进程父链无法核实窗口归属。复核所有者、进程出生时间和授权来源。资源管理器优先选「文件视图」，隔离快速访问、地址栏和其他标签。详见 [多应用技能](../nowtime-apps/SKILL.md)。

## 本机画布回归

按 [TASK-003](../../../tests/actions/实际任务库与评测规范.md#画布与输入接管) 从面板开启单独授权，核对默认关闭、切换来源撤权、敏感与非画布控件阻断。静止场景间歇变化时先检查整帧绘制和客户区采集，不能跳过像素复核。选择须核实清晰的完整选框，位移须同时核实源区、目标和无关内容。避免用一次按下、模型声明或专业插件回执替代纯视觉结果。

## 固定窗口视觉探索

使用 [VisualExplore](../../../tests/README.md#单窗视觉探索) 核对固定窗口全图和同帧细节，原图未授权、跨源、过期和局部映射失败时禁止使用旧坐标。只读标注不启动动作。视觉探索的图像模型只提出候选，具名菜单、图层和列表还须在本机检查文字与布局，识字只允许否决。普通控件、专业命令和旧画布不能借此扩权。
