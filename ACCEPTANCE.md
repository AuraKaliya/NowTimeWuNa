# NowTime 实时协作验收记录

2026 年 12 月 25 日 · Windows x64

当前命令已按[测试工程目录](tests/README.md)更新。下文保留原验收范围和数据。`build/` 文件名仅供定位当时的本机产物，仓库不提供这些个人现场文件。正式复验须另核对实际交付物和当轮输入。

## 2026 年 12 月 26 日 · 实际任务库实机回归

测试提交 `4c37393e6d40`，Windows 11 22631、Chrome 159、Blender 5.2.5。按 [TASK-001 专用窗口流程](tests/actions/实际任务库与评测规范.md#专用窗口实测)，分别执行三次空闲轮和三次参照编辑框持续输入轮。固定版本共 162 次通过。每轮 14 项完成、2 项恢复、5 项拒绝、3 项让出、2 项澄清、1 项停止。

- 首轮诊断发现 UIA 自动聚焦会让 WPF 目标被激活。只在执行线程禁用后树展开仍偶发抢前台。观察及执行客户端统一关闭后，固定版本复测未检测到动作期间前台、焦点、指针、剪贴板或参照文字异常。新建 Chrome 和资源管理器测试窗口时观测到激活，计时从准备完毕后开始。
- 静态标签和编辑框同名时核对同窗唯一编辑目标。已实测输入、全选和拒绝覆盖。资源管理器实测同卷复制、移动和重名保护，隐藏扩展名以合成 Shell 读数另测。Blender 实测创建圆柱体、绕轴变换、歧义澄清、权限不足和中途改选。
- 并发使用参照窗自身的定向字符消息。短暂失焦由事件计数补充，鼠标位置与捕获仍是周期采样。断帧以专用客户区模拟显示器，插件授权由出厂测试场景建立。使用本地规划与固定模型提议，未验收真人键鼠、语音、真实模型规划、整屏物理断连和前端指针显示。

## 虚拟鼠标、整屏恢复和资源管理器文件任务

本轮覆盖真实 Windows 文件移动、Shell 拖放、两个独立资源管理器窗口和一个由合成像素驱动的显示器。整屏试验只接入专用文件列表的可访问控件，未采集个人桌面。文件操作和监控恢复的最新行为以本节为准，后续各历史轮次保留当时的验证范围。

| 场景 | 实测结果 |
| --- | --- |
| 当前选中项、演示拖放 | 从面板收到指令后，文件夹通过 Shell 接受移动，使用同一份数据静默提交。专用窗口中的测试文件实际移入目录。原位置已移出，目标内容正确。 |
| 详细信息视图 | 在实际名称列右侧加入合成遮挡，仍可定位样本。合成控件测试中盖住名称列后，样本从可用控件中移除。 |
| 缺帧与恢复 | 让采集暂时返回画面变化，超过旧中断阈值后仍保留同一会话。在等待期间提交指令，恢复后执行并核对结果。 |
| 指针与输入 | 默认在真实桌面显示，目标命中仍为下方的文件视图。桌面、监控预览、隐藏三种模式可在操作中切换。核对设置保存、任务结束与窗口回收。 |
| 资源管理器 | 普通移动后核对文件列表，打开目录后回读 Shell 视图。另在两个窗口的同名目录间按控件归属选择正确目标，测试前后真实鼠标位置和前台均未改变。 |
| 移动边界 | 实测跨卷普通文件，核对内容和源项移除。重名、取消与未知结果的回归均未重复移动或覆盖。普通文档使用系统调用替身验证受理和失败回执，未启动用户关联的第三方应用。 |

以下命令从仓库根目录执行。最后两项会打开并回收专用资源管理器窗口，请在桌面空闲时串行运行。跨卷测试要求系统临时目录和项目构建目录位于不同卷。

```powershell
.\build\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -t . -p test_file_tasks.py
.\build\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -t . -p test_virtual_pointer.py
.\build\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -t . -p test_monitor_recovery.py
.\build\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -t . -p test_displays.py
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.apps.flows.virtual_mouse_flow
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.apps.flows.explorer_pair_flow
```

执行期监测和系统输入拦截分开判断。初版使用文件夹默认放下动作时测得进度窗短暂激活。改为协商后静默提交，空闲桌面复验期间，虚拟鼠标与进度窗未激活，前台、键盘焦点和系统指针位置均未变化。另有外部输入使目标被遮挡的测试，操作在提交前停止。真实浏览器、线上模型和现场麦克风未用于本轮文件任务测试。

## 实时双工的文字模式

选择器（`build/text-picker.png`） 默认只接收麦克风输入，主模型可选已有 API、本机 Qwen3-VL 或关闭。语音识别仍在 CPU 上连续运行，控制器按话轮废止旧请求，GPU 按需参与只读问答或识字。控件可直接定位时优先使用 UI Automation。目标定位（`build/text-target.png`） 只画在预览里，不移动系统指针。旧的在线测试数据仅供对照，本轮开发未向云端模型发出真实请求。

### 预览与定稿分开计时

[回放脚本](tests/vision/flows/text_gpu_flow.py) 每次新起一个进程，读取同一份经过哈希核验的中英公开录音前 2.6 秒，以 10 ms 为一块模拟输入声卡。使用本机 Zipformer、Qwen3-VL-2B 和真实 Qt 面板。没有共享屏幕、读取麦克风或打开扬声器。下表为首批五次回放，单位为毫秒，以最后一块录音投递完毕为零点。初始化会与录音播放重叠。

| 事件 | 第 1 次 | 第 2 次 | 第 3 次 | 第 4 次 | 第 5 次 | 中位数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 本地检测到停顿 | -31 | -31 | -31 | -31 | -32 | -31 |
| 模型首段文字信号 | 125 | 125 | 109 | 125 | 125 | 125 |
| 非空预览首次收到 Qt 绘制事件 | 125 | 125 | 125 | 141 | 125 | 125 |
| 模型生成结束信号 | 156 | 219 | 172 | 203 | 203 | 203 |
| 语音识别定稿信号 | 1031 | 1047 | 1031 | 1032 | 1031 | 1031 |

五次均只请求一次模型，定稿匹配后复用候选结果。模型结束时文字仍可被撤回。绘制事件进入时间早于显示器实际呈现时间，录音片段末尾也与人工标注的说话终点有差别。此实验没有为首段文字做语义评分，不能由此推算多说话人的有效答案时延、云端速度或误触发率。

### 本机 GPU

RTX 5070 Ti，显存 16,303 MiB。OCR 采用 PP-OCRv6 small 和 ONNX Runtime CUDA，独立于主进程的语音环境。视觉模型由 llama.cpp CUDA 托管，按会话启动和回收。

- [识字回归](tests/vision/test_gpu_ocr_device.py) 使用 11 张 960 × 540 中英文合成 JPEG。一轮独立测量从提交至取得匹配结果，首次 2,156 ms，后十张中位数 16 ms。检查了文字、位置、不同编号、标注、只读边界及退出。详见 [OCR 安装和 CUDA 计算验证](tools/OCR.md)。
- [并发测试](tests/vision/flows/gpu_pair.py) 在同一组图片上同时发起 OCR 和只读问答。六张合成图的帧序号与两位数答案相互独立。首次识字 2,328 ms，模型首段 1,375 ms，含两个进程启动。后五张中位数各为 31 ms 和 93 ms。整卡显存每 100 ms 采样，基线 2,468 MiB，观测峰值 6,390 MiB，差值 3,922 MiB。结果包含系统及其他应用波动，采样可能错过瞬时峰值。
- 对同六张图，原始提示中数字均正确，但只输出两位数字的次数为 0。将短问题在图片后再次明确并将本机视觉采样温度设为 0，六次都满足格式。曾观察到小模型在中文颜色二选一中把左右判断反。样例无法覆盖一般识图准确率。模型输出和 OCR 结果均不能授权操作。

### 隔离评审与回归

| 评审范围 | 处理结果 |
| --- | --- |
| 会话路由 | 文字模式不创建播放设备。固定会话选择的服务，本机专用模式不回退到默认云端。只读提示不含操作提案。 |
| 语音修订与动作 | 手动停止、拒绝卡片、改口使旧代次失效。候选与旧卡片无法提交。仅标注和否定语句不允许触发工具。授权勾选后重新观察，不盲目重试。 |
| GPU 与安装 | 预热后复核观察，发送本机请求体前重新核验监听进程。识字按画面身份匹配，安装自检失败恢复 CUDA 目录设置。 |
| 后台分析 | 旧转写不能越过新起声。后台请求串行，只保留最新替换项，60 秒超时。退出和取消后丢弃迟到结果。 |
| 验收流程 | 跨应用 Chrome 组直接走默认文字模式，拦截播放设备创建。冷启动用独立测试窗作为前台参照，执行期间保留真实焦点检查。 |
| 窗口预览 | 测试窗 8 次采样中有 1 次只捕获到复选框的背景。缺少图像细节时清空放大图，仍显示核验过的控件名称和方位，不复用旧图。 |

已通过双工、普通实时协作、原生音视频、桌面操作、Chrome 和 Edge 选择器及跨应用离线流程。GUI 测试采用指定窗口，远端决策由脚本模拟。两组选择器均验证了浏览器置前时拒绝派发，退至后台后可用，以及刷新后权限清除。

最终在 `NOWTIME_WATCH_FIXTURE=1` 和 `NOWTIME_OCR_TEST=1` 下运行 `python -B -X utf8 -m unittest discover -s tests -t . -p "test_*.py"`，共 374 项，372 项通过。跳过独占鼠标的前台综合测试及真实计费的 DeepSeek 请求。图像变化检测改用实际窗口坐标和高对比度标签，原阈值保持不变，另连续 10 次验证通过。完整回归后的独立语音复测记录到预览 141 ms、转写定稿 1,032 ms，确认复用成功。

并发测试补充了严格比对。六张合成图任意一次 OCR 编号或小模型整条回复不匹配都会使脚本失败。复测 6/6 通过，整卡显存增量峰值 3,941 MiB。

在项目根目录复测可选 GPU 路径。需要先按 [README](README.md) 安装可选组件并准备公开样本。每条命令均单独运行。

~~~powershell
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.vision.flows.text_gpu_flow
.\build\venv\Scripts\python.exe -B -X utf8 -m tests.vision.flows.gpu_pair
.\CheckDeepSeek.cmd --ci
.\CheckNative.cmd --ci
.\CheckDesktop.cmd --ci
.\CheckRealApps.cmd --ci
~~~

## 真实应用与语音改口

本轮使用 Windows 上已安装的 Chrome、Edge、资源管理器和 [多窗口示例](TestFamily.cmd)。双工选择界面（`build/workspace-picker-chrome.png`） 同时授权主窗口及至多两个附加窗口，每轮最多 12 步。跟随弹窗及新子进程由本次授权决定。资源管理器和浏览器等共享宿主启动的无归属窗口不能仅凭父进程关系进入共享。

### 场景和结果

下表前两行是本轮回归，末行保留此前在线验证，每轮执行 6 个动作。计时从预录样本首个有声块到旧任务停止标记。监测范围包括浏览器、资源管理器、多窗口验证主窗和子进程，以及桌宠角色和面板。

| 运行方式 | 焦点采样 | 目标获得焦点 | 空闲指针位移 | 暂停 | 改口 | 弱声暂停 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Chrome · 文字双工，模拟决策（`build/verify-chrome.log`） | 1,964 | 0 | 0 | 141 ms | 94 ms | 688 ms |
| Edge · 实时协作，模拟决策（`build/verify-edge.log`） | 1,962 | 0 | 0 | 125 ms | 109 ms | 672 ms |
| 历史对照 · Chrome · DeepSeek Flash 在线（`build/apps-flash-session.log`） | 3,173 | 0 | 0 | 141 ms | 94 ms | 672 ms |

本轮[一键自检](CheckRealApps.cmd) 两组共采样 3,926 次，执行期间没有检测到外部输入。浏览器和资源管理器冷启动曾置前，执行期内没有观测到目标抢焦点。此前在线一轮有 313 个采样间隔检测到系统输入，第二个动作期间指针位置发生变化，六个动作前后的前台和键盘焦点保持一致。没有主动模拟用户打字。

在线一轮通过产品的 Flash 连接池发出 9 次请求，模型提出 8 个经过白名单校验的控件动作，其中两个在待执行期间被语音中止，最后一次请求复核结果。程序根据当前真实控件编号和状态构造固定测试数据，预先规定允许执行的动作序列，候选不符合计划即失败。判定依据是控件状态。弱声测试用模拟等待，不计入模型请求。早期五次决策（`build/apps-online.log`） 使用脚本处理子进程步骤。另一次独立连接（`build/apps-flash-full.log`） 首次请求遇到连接错误，没有执行动作。

- 浏览器单项测试验证勾选“显示网格”、展开详情、填写“春日计划”和勾选内嵌网页中的“显示标尺”。从桌宠设置打开的 Chrome（`build/picker-chrome.log`） 和 Edge（`build/picker-edge.log`） 欢迎页另外验证自动选窗、默认只读、纯文字、添加协作窗口、后台点击以及刷新后权限清空。
- 跨应用流程先在网页勾选“显示网格”，再在资源管理器选中“星期一”。播入“暂停”，检查待执行的网页“显示标尺”没有勾选。新一轮打开测试程序的独立子进程，在子进程勾选“显示行号”，返回主界面，再播入“星期三”调整任务。最后验证只选中了“星期三”，网页上的“显示标尺”仍未勾选。每一轮的首条完整任务由文字提交，弱声暂停、正常暂停和改口由预录音频触发。
- 语音解码单测（`build/real-speech.log`） 用 10 毫秒音频块按原速输入本机识别器。“暂停”和“星期三”触发语音起点约 93–125 毫秒。弱声“暂停”没有起点事件，首个暂定转写约 672–719 毫秒。程序在识别线程使旧动作失效，迟到转写不能覆盖更新的指令。已提交的动作无法回滚。

### 输入和共享边界

- 使用 [GetGUIThreadInfo](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getguithreadinfo) 配合前台句柄和指针位置，每约 5 毫秒采样一次。对每次动作比较执行前后状态，阻断系统鼠标、激活、键盘注入和屏幕截图路径。采样间隔可能遗漏短暂变化。未记录按键内容。冷启动可能置前，启动后需保持目标位于后台且不要最小化。
- 早期指针记录（`build/verify-motion.log`） 显示焦点未被目标获取，有一次指针变化未能归因。新版把紧邻系统输入更新的位移单列，静止期间出现无对应事件的位移仍判失败。接管记录（`build/verify-takeover.log`） 中浏览器在执行前核对阶段切至前台，保护逻辑拒绝派发首个动作。遇到接管、窗口变化、超时或应用自行抢焦点会停止，不尝试强制抢回。
- 资源管理器只在验证进程、文件视图、当前标签及完整名称后，用 Shell 的 [SVSI_NOTAKEFOCUS](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/ne-shobjidl_core-_svsif) 单选，并回读选中状态。自检只使用两个空测试目录。没有实测打开、改名、删除和拖放文件。
- 协作浏览器由 [Playwright](https://playwright.dev/python/docs/api/class-browsertype) 启动独立临时配置，通过本机管道处理页面控件。个人 Chrome 和 Edge 不使用后台鼠标消息或 UIA Invoke。只测试了本地页面。网页按钮、普通空白文本框及复选框要通过名称、类型、位置、状态、可见性和遮挡校验。拒绝不明控件和页面切换，网页自身脚本仍可能有外部影响。
- 这轮未启用真实麦克风和扬声器，未验证嘈杂环境、个人口音或外放回声。语音触发取消的时间不含新指令定稿、模型决策和执行时间。测试没有访问个人标签页或发送桌面、文件路径及音频。

### 如何复测

双击 [CheckRealApps.cmd](CheckRealApps.cmd)，或在项目根目录执行 `.\CheckRealApps.cmd --ci`。串行启动本机 Chrome 与 Edge，使用本地页面、临时文件夹、测试进程、模拟模型和真实语音解码器。测试期间请勿点击测试窗口。脚本会关闭测试窗口，核对并回收本次临时文件夹。缺少公开录音时，可运行 `build\venv\Scripts\python.exe -m tests.voice.fixtures.real_speech --prepare` 下载并校验固定的[普通话指令](https://huggingface.co/datasets/lugan/Syntts-Commands-Media-Dataset)和[中英样本](https://huggingface.co/csukuangfj/k2fsa-zipformer-chinese-english-mixed)。仅在需要实际计费决策时，使用 `build\venv\Scripts\python.exe -m tests.apps.flows.real_apps --mode deep --browser chrome --live`，上限 9 次请求，只发送预定指令和白名单控件状态。

## 多窗口和后台自主操作

从 首页（`build/panel.png`） 点 **实时协作** 或 **DeepSeek 双工**，选择共享范围。默认只读，在 连续处理（`build/auto-picker.png`） 选择 **自主操作** 后，模型可在本轮指令范围内连续执行，最多 12 步。按 Esc 关闭整个共享。结束后不会记住权限。

| 验收项 | 本机结果 |
| --- | --- |
| 窗口和子进程 | [专用程序](TestFamily.cmd) 提供嵌套区域和独立窗口。勾选跟随后，后台点击“打开子进程”，切到“独立工具”，点击“显示行号”，从新帧确认勾选，点击“返回主界面”。另验证禁用父窗、无标题弹窗、跨进程内嵌窗口、无关同进程窗口和敏感编辑框。 |
| 整屏定位 | [显示器测试](tests/desktop/test_displays.py) 使用负坐标的双窗口合成屏幕，核对全局控件编号、客户区坐标、重叠、遮罩、密码框出现、窗口移动和目标进程变化。另在 2560 × 1440 合成画面上对专用窗口做真实坐标操作。未采集用户的实际显示器内容。 |
| 自主操作 | 离线自检（`build/desktop-check.log`） 的 Qt 面板选择模拟显示器，无需点击批准，依次操作真实 Win32 按钮和复选框。测试检查执行中的指针（`build/auto-operation.png`）、完成回执（`build/auto-complete.png`）、中途打断、拒绝无明确目标的按键和前台输入禁用。 |
| DeepSeek 模型决策 | [两帧探针](tools/diagnostics/verify_desktop_model.py) 用自建控件和空白图。首次选择同名选项中指定窗口的全局编号 3，映射为局部编号 2。重排后的第二帧显示它已勾选，模型终止操作并回答新校验词。两次模型决策耗时约 718、672 毫秒，不含语音和实际操作。 |
| DeepSeek 在线连续操作 | 三次真实请求（`build/desktop-online.log`） 走普通实时协作，先点专用窗口中的“测试按钮”，下一帧出现 clicked，再点“显示行号”，依据新勾选状态结束。结果预览（`build/online-complete.png`） 中的缩略图按设计为空白，仅发送合成图、固定任务和自建验证控件数据。限制模型只能提出两个预定点击。 |
| 界面 | 复核 双工共享设置（`build/DeepPicker-background.png`）、原生连接设置（`build/NativePicker-background.png`） 及不同缩放下的主面板、打断和确认入口。虚拟指针只画在面板内，较矮的屏幕保留缩略图。 |

### 后台操作的适用范围

选择单个窗口可在其被其他窗口遮住时操作。选择显示器则要求目标在本屏可见。第三方程序可能自行激活、忽略后台消息或不提供可验证的控件。最小化、提权或受保护的应用、自绘游戏画面和任意全局快捷键不在这轮验收范围内。遇到不支持的操作会停止，不能自动退回物理输入。

**鼠标与焦点验证**　后台分支的系统输入、移动指针、前台激活和前台执行器均设有失败断言。共享桌面有其他输入时，早期静止比较出现位置变化，另一次并发测试出现前台变化。因此单独执行了逐动作核对（`build/pointer-solo.log`），8 个成功动作中有 2 个伴随系统输入事件，另 6 个的指针与前台均未改变。待输入空闲后单独运行严格复测（`build/background-idle-solo.log`），11 项通过、无跳过。复测命令为设置环境变量 `NOWTIME_IDLE_POINTER=1` 和 `NOWTIME_WATCH_FIXTURE=1` 后运行 `build\venv\Scripts\python.exe -m unittest discover -s tests -t . -p test_background.py -v`。

双击 [CheckDesktop.cmd](CheckDesktop.cmd) 可独立运行离线桌面验收。需要复验在线部分时，运行 `build\venv\Scripts\python.exe tools\diagnostics\verify_desktop_model.py --live` 和 `build\venv\Scripts\python.exe -m tests.desktop.flows.background_flow --live-fixture`。两项合计最多五次 DeepSeek 请求，按量计费，不会读取真实桌面或麦克风。

## DeepSeek 双工

打开[从源码安装](README.md#从源码开始)后生成的 `NowTime.exe`，进入 **DeepSeek 双工**，详见 [开始和改口步骤](README.md)。可在 仅语音（`build/deep-picker.png`） 或 指定窗口（`build/deep-window.png`） 下使用。可预览 双工对话（`build/deep-voice.png`） 和 操作卡片（`build/deep-review.png`），图中内容由离线测试提供。现场验收建议打开 [TestWindow.cmd](TestWindow.cmd)，在朗读中途说新要求，在普通点击的确认卡片出现后再次改口。只应执行新指令允许的动作。结束时确认麦克风、共享条和声音一起关闭。

### 官方接口与实际账户

下列探测使用本机环境变量直连官方服务，使用公开样本、固定短句、合成色块和合成控件。保留状态与计时，不写入密钥、响应文本、图像或语音。

| 项目 | 2026 年 12 月 24 日的结果 |
| --- | --- |
| 模型列表和流式文字 | Flash 记录（`build/deepseek-capabilities.json`） 和 V4 Pro 记录（`build/deepseek-pro.json`） 均能列出两个模型，均收到正确的流式短句。 |
| 图片与工具 | Flash 看绿、蓝两图后正确返回函数参数，703 毫秒完成。V4 Pro 收到图片请求返回 HTTP 200，但没有正确调用该工具。另用紫黄两色互换次序，顺序对照（`build/deepseek-colors.json`） 中 Flash 两次符合预期，Pro 两次未通过严格匹配。依照 [图像理解](https://api-docs.deepseek.com/zh-cn/guides/vision/) 和 [电脑操作](https://api-docs.deepseek.com/zh-cn/guides/computer_use/) 选择 Flash。 |
| 聊天中的直接影音输入 | 两款模型对所测 `input_audio` WAV 和 `video_url` MP4 均返回 HTTP 422。这只代表所测请求形式。公开文档中未找到同一长连接直接收听、看视频和出声的模型接口。 |
| 独立音频服务 | [识别](https://api-docs.deepseek.com/zh-cn/guides/asr/) 对 10.053 秒已知公开样本约 1.31 秒返回完整结果。该接口要求整段上传，桌宠改用本机识别。[合成](https://api-docs.deepseek.com/zh-cn/guides/tts/) 在 WebSocket 逐步收字，实测收到 13 个二进制包，共 59,520 字节。联网测试只接收和计数，未播放或保存音频。 |
| 实际适配器 | 操作与复核（`build/deepseek-integration.log`） 中，合成的「自动换行」未勾选，859 毫秒后 Flash 提议点击正确的控件。模拟勾选并发送更新帧后，模型只回复已开启。从第二次请求到首个语音包为 1,531 毫秒。此项未连接真实桌面。 |

### 并行、打断与性能

参考 [LiveKit 提前生成与自适应插话](https://docs.livekit.io/agents/logic/turns/tuning/) 与 [Pipecat 双声道处理](https://docs.pipecat.ai/api-reference/server/extensions/duplexturn)，在本机部署 [DuplexTurn Nano 2.1](https://github.com/rittim/DuplexTurn) 的两份 INT8 模型。仅在开启智能插话时使用本地双声道推理，每 40 毫秒处理一次。用输出设备实际提交的声音做参考。遇到短附和，声学判断可能先于转写误发打断信号，所以还检查文字、时长、是否有动作正在进行。

#### 响应时间对照

同一台机器、同一公开双语录音的前 2.6 秒、模拟声卡、耳机模式。本机实时运行识别、Qt 事件循环与双工协调器，直接连接真实 Flash 和 DeepSeek 语音服务。用测试替身代替应用控制器。起点为最后一个输入音频块送入模拟声卡，终点为模拟播放回调首次读到非零数据。没有用提示音或预制应答掩盖等待。计时包含识别等待和联网，不包含实际声卡、房间和扬声器的延迟。

| 版本与原始记录 | 同一短句各轮用时（毫秒） | 中位数 |
| --- | --- | --- |
| 旧版复测（`build/duplex-baseline.jsonl`） | 2078、1828、2297 | 2078 |
| 加入提前合成与智能插话（`build/duplex-adaptive.jsonl`） | 1937、1828、1813 | 1828 |
| 复用 HTTP 连接并缩短首句（`build/duplex-warm.jsonl`） | 1375、1594、1438、1453、1454 | 1453 |
| 加上长句衔接与附和保护后复测（`build/duplex-final.jsonl`） | 1860、1297、1782 | 1782 |
| 相同加速，关闭智能插话（`build/duplex-strict.jsonl`） | 1360 | 单次 |

- 开启连接复用和智能插话的两次短句实验共 8 次，范围 1.297–1.860 秒，合并中位数约 1.454 秒。它们属于相邻两次迭代。最终一批的中位数比旧版约低 14%，结果会受网络、模型生成长度与服务负载影响。旧版更早的一次 2 秒测量（`build/deepseek-duplex.log`） 单独保留。
- 含多次停顿的长句（`build/duplex-long.jsonl`） 采用相同公开文件的 3.5 至 10 秒片段。检测到一次前半句迟到定稿，衔接后只发出一个推理请求，模型首字在片段结束后 750 毫秒出现。实际定稿约 968 毫秒，模拟播放用时 1.953 秒。用户继续说时没有播放前半句回复。
- 提前推理及预合成会在新话语或画面改变后丢弃，可能增加费用。工具模式关闭提前合成，操作权限、画面复核与动作退出屏障保持独立。日志中的 `early_audio_hits` 表示预合成通道成功转为正式通道，不代表已有音频。定稿到首字为零意味着缓存文字已可交付。界面「首音」从最终指令到第一个可播放音频包计算，不能用它代替总耗时。

#### 插话、重叠与修正

- 智能插话先降音，随后判断。联网短句复测中，从注入另一段预录声音到整轮取消，中位数为 562 毫秒。最后一批为 562、578、578 毫秒。关闭智能插话后，单次约 109 毫秒取消。操作阶段直接走停止路径，不等内容判断。强打断适合希望一开口就完全安静的场景。
- 离线双声道回放（`build/turn-sweep.log`） 将同一个公开普通话单音节“对”以 0 至 280 毫秒、40 毫秒间隔做了 8 次相对偏移。8 次均出现有声重叠、降至 30% 幅度、恢复音量和同一答复继续，未生成新请求。接着注入另一段中英语音，8 次都取消原答复。这是同一说话人的同一短声，不是多说话人准确率。仅声学模型也会把附和当成打断，最终判断结合了转写。
- 真实语音回复与附和同场测试（`build/duplex-ack.jsonl`） 将固定的彩虹科普问题交给真实 Flash 和 DeepSeek 流式语音服务。模拟声卡在收到声音后送入“对”。本地识别为附和，观察到后续至少 15 个有声块，再注入第二段不同的语音，约 562 毫秒后取消。该场景仅请求了 1 次 Flash，全程没有物理录放。
- 界面重叠状态（`build/deep-overlap.png`） 由固定测试事件驱动。“嗯”扩展为“嗯但是停一下”时，旧回复必须作废。普通点击的待审卡片和已启动的输入在检测到插话时立即取消。嘈杂房间和不同口音仍需现场验证。
- **离线集成**　自动测试和场景记录（`build/deep-flow.log`） 使用模拟模型和声音、回环 WebSocket、真实 Qt 控件与专用 Win32 验证窗。测试了预判结果不得抢先执行、改口丢弃旧结果、停止后迟到响应、打字接管、取消已排队的操作，以及上一步仍在执行时等待线程退出并获取新帧。真实 UI Automation 勾选只作用于验证窗，前台和坐标命中采用子窗口句柄模拟。未使用用户鼠标键盘、真实桌面或物理录放设备。
- **现场仍需确认**　实际普通话、环境噪声、外放回声、结合真实任务的多步准确性与网络抖动。智能模式下会给附和留出判断时间，仍可能误解短应答，或把背景人声当成指令。原生音视频与 DeepSeek 应用层双工的能力分开验收。

### 复测 DeepSeek

离线可双击 [CheckDeepSeek.cmd](CheckDeepSeek.cmd)。以下命令在项目根目录运行，明确带 `--live` 的命令会访问 DeepSeek 并计费。探测视频优先使用[三方库根目录](README.md#模型和三方库目录)下的 `ffmpeg\<版本>\bin\ffmpeg.exe`，也可从 PATH 查找，语音样本见 [语音技能](.agents/skills/nowtime-voice/SKILL.md)。

```powershell
$env:TEMP = $env:TMP = "$PWD\build\tmp"
$python = "$PWD\build\venv\Scripts\python.exe"
& .\CheckDeepSeek.cmd --ci
& $python -X utf8 tools\diagnostics\probe_deepseek.py --live
& $python -X utf8 tools\diagnostics\probe_deepseek.py --live --model deepseek-v4-pro
& $python -X utf8 tools\diagnostics\probe_deepseek.py --live --compare-colors
& $python -X utf8 tools\diagnostics\verify_deepseek.py --live
& $python -X utf8 -m tests.duplex.flows.deep_overlap --sweep
& $python -X utf8 tools\diagnostics\verify_duplex.py --live --repeat 3
& $python -X utf8 tools\diagnostics\verify_duplex.py --live --long
& $python -X utf8 tools\diagnostics\verify_duplex.py --live --ack
& $python -X utf8 tools\diagnostics\verify_duplex.py --live --profile fast
```

离线自检另用 [普通话 dui4 录音](https://github.com/davinfifield/mp3-chinese-pinyin-sound/blob/master/mp3/dui4.mp3)（[Unlicense](https://github.com/davinfifield/mp3-chinese-pinyin-sound/blob/master/LICENSE)），FFmpeg 转为 16 kHz 单声道、16 位小端 PCM，保存为 `build/voice-cue-test.wav`。保留原始前导静音。样本和双语语料均在测试读取时校验 SHA-256。

## 原生端到端音视频

运行[从源码安装](README.md#从源码开始)后生成的 `NowTime.exe`，打开 **原生音视频**。使用 [TestWindow.cmd](TestWindow.cmd) 练习，实际通话会持续传输麦克风声音和选定画面。原生模型独立选择，普通聊天保留原来的设置。[配置说明](README.md) 列出了密钥、地区与工作空间要求。

| 验收项 | 实际结果 |
| --- | --- |
| 本机回环 | 双击 [CheckNative.cmd](CheckNative.cmd) 即可复测。测试在 127.0.0.1 使用真实 WebSocket 和虚构凭据，拦截外部模型、ASR、TTS 和真实音频设备。自检日志（`build/native-flow.log`） |
| 双向媒体 | 用已有录音同时驱动模拟麦克风和模拟播放端。上行 16 kHz PCM、下行 24 kHz PCM、屏幕 JPEG、字幕和异步函数调用共用同一条模型连接。验证了有声数据重叠、无话时继续发送、慢速图像编码不堵塞语音，以及退出后的停止发送。 |
| 打断与调整 | 预录声音触发本地检测后取消未批准的点击，旧票据失效。随后第二条指令使测试窗口的「自动换行」真实状态变为勾选，并从新画面读取执行结果。前台和位置命中通过测试窗子控件句柄模拟，执行中的长动作使用可阻塞替身验证中止信号。 |
| 模型切换 | 在同一程序内从 Gemini Duplex 协议切入千问协议，重新协商媒体、只读模式无操作工具，支持文字改口。旧连接的迟到字幕被忽略。关闭麦克风后共享和连接结束。 |
| 凭证和隐私 | 确认连接前不启动麦克风。测试临时凭证清空、拒绝跨服务使用、禁止携带密钥跟随重定向、服务错误脱敏及检查连接不发媒体。 |
| 界面 | 桌宠主页（`build/panel.png`）、未配置凭证（`build/native-no-key.png`）、原生操作审核（`build/native-review.png`）、操作后的状态（`build/native-flow.png`）。自检中的模型话语和工具指令来自固定测试事件。 |

本机默认输入及输出设备分别通过 16 kHz 与 24 kHz 单声道 int16 格式探测。此次未使用实际麦克风、扬声器或真实显示器内容。只有 DeepSeek 凭证可用，原生服务的公网握手、中文理解、说话重叠质量、工具选择准确度与综合延迟均未实测。普通聊天的联网记录不能证明原生接入成功。

### 现场验收步骤

1. 选 Gemini Live Duplex 1，输入临时密钥或设置 `GEMINI_API_KEY`。按「检查连接」可在传输画面前确认模型可访问。使用千问时选择与密钥对应的地域。3.8 需要业务空间 ID。
2. 选自建验证窗口和「连续导航」，点「连接并共享」。观察顶部连接计时与帧数。直接提问窗口内容，听到回复后开始插话。留意桌宠嘴型、是否发生回声自问自答，以及插话后能否按新要求继续。
3. 要求“点击测试按钮”。确认前改口“别点，改为勾选自动换行”。观察旧审批消失，按钮不应显示 clicked，等待新的实际状态。动作完成以窗口及执行记录为准。语音改口依赖模型理解，已经发出的按键或点击无法撤销。
4. 关闭麦克风或按 Esc，确认共享栏消失。重新选择另一模型，旧的对话内容不应出现在新模型的上下文中。

## 普通实时协作验收

双击[从源码安装](README.md#从源码开始)后生成的 `NowTime.exe` 和 [TestWindow.cmd](TestWindow.cmd)。在桌宠里点 **实时协作**，选择 **NowTime · 操作验证**。先打开双向语音，确认扬声器图标没有静音，再开始协作。操作电脑时优先选择单窗，测试期间不要共享私人内容。实际对话将使用当前配置的模型。

| 场景 | 验收动作 | 应看到的结果 |
| --- | --- | --- |
| 持续观察 | 在只读协作中问“左边是什么按钮”，手动点按钮后问“刚才哪里变了” | 采样编号持续增加，能根据当前画面和变化回答。共享仍在，桌宠不会输入。 |
| 主动提醒 | 重新开测试窗，选「主动提醒」，填写“出现 clicked 时告诉我”。首帧出现后按测试按钮 | 等内容变化，模型判定条件成立后提示。无须发起对话。重复提醒会被抑制。 |
| 外放双讲 | 让乌娜介绍一个较长的话题，她正在说时直接插话“换成一句话” | 旧朗读与生成停止，新要求出现在面板并得到简短答复。切换耳机模式可再测一次。 |
| 审核时改口 | 在操作模式要求“点击测试按钮”，看到确认卡时说“等等，先说有哪些复选框” | 旧卡片消失，原操作没有执行，窗口仍在共享。 |
| 连续操作 | 选「连续导航」，先让她依次勾选两项，再试着在第二步前说“停一下，第二项不要改” | 每步都读取新画面。停下后没有新的旧操作。已经交给 Windows 的输入可能已生效，下一轮要核实实际状态。 |
| 退出 | 说“结束共享”或按 Esc | 顶部共享条消失，麦克风关闭，停止自动分析。 |

## 本机检查与证据

| 范围 | 实测结果 |
| --- | --- |
| 安装和启动 | 安装检查（`build/install.log`） 复用了项目环境和本地语音模型。启动器（`build/launcher.log`） 通过单实例唤回、关闭和释放检查。 |
| Live2D 和界面 | 角色（`build/character.png`）、首页（`build/panel.png`）、协作选择（`build/live-picker.png`）、只读状态（`build/live.png`）、动作审核（`build/live-review.png`）。集成测试使用 125% 缩放。 |
| 语音 | 离线测试（`build/checks.log`） 使用预录中英样本。90 毫秒回声模拟下的两次插话检测分别耗时 70 和 170 毫秒，耳机模拟为 80 毫秒。四组纯回声延迟未触发开始说话事件。这些数字只计声音出现到检测事件的时间。录音重放（`build/ui-check.log`） 验证连续两轮、字幕、取消和迟到结果。 |
| 观察 | 专用 Win32 窗口实测 4.92 帧/秒，取连续 14 帧。实际速率受窗口复杂度、分辨率和负载影响。整屏采集用合成图和内存设备验证，未读取用户显示器。 |
| 中断与连续动作 | 协作集成（`build/realtime.log`） 覆盖变化提醒、只读对话、打断慢回复、取消待确认动作、取消预告、执行中发声、关麦竞态和结束释放。模型和音频事件使用测试替身。执行中的取消使用可阻塞的替身观察停止信号。另用真实 UI Automation 依次切换两项，逐步核对了两项关闭、只开第一项、全部开启。此项用专用窗口句柄模拟前台与命中位置，不接管物理鼠标。 |
| 自动回归 | 329 项（`build/checks.log`） 中 327 项通过。跳过独占物理鼠标的综合用例和可选联网问候。Ruff 检查、格式检查和十个项目技能的校验通过。 |

普通协作的离线测试没有开启真实麦克风、扬声器或发起在线推理。实际房间回声、麦克风增益、网络及模型理解改口的准确度需现场体验。连续导航的前台检查曾在焦点切换时主动停止。本轮未在独占前台的条件下复测完整两步。此前单次操作的 集成记录（`build/integration.log`） 已覆盖测试窗口实际点击、再次观察和结束共享。此前也测试过 DeepSeek 的流式问候和自建窗口图文操作。其他服务采用配置切换和模拟响应测试。

## 复测

退出应用后，在项目根目录运行下列 PowerShell 命令。使用专用窗体，不会移动鼠标或发起在线推理。

```powershell
$env:TEMP = $env:TMP = "$PWD\build\tmp"
$python = "$PWD\build\venv\Scripts\python.exe"
$env:NOWTIME_GUI_TEST = $env:NOWTIME_LIVE_DEEPSEEK = $null
$env:NOWTIME_WATCH_FIXTURE = '1'
& $python -X utf8 -m unittest discover -s tests -t . -v
$env:QT_SCALE_FACTOR = '1.25'
& $python -X utf8 -m tests.session.flows.acceptance --no-input
& $python -X utf8 -m tests.realtime.flows.realtime_flow
& $python -X utf8 -m tests.setup.flows.launcher_smoke
& .\CheckNative.cmd --ci
& .\CheckDeepSeek.cmd --ci
& .\CheckDesktop.cmd --ci
```

仅在空闲专用桌面运行交互复测。`python -m tests.realtime.flows.realtime_flow --foreground` 使用实际前台与命中检查。`tests\session\flows\acceptance.py` 不加 `--no-input` 时会移动鼠标并验证普通确认点击。`NOWTIME_GUI_TEST=1` 会开放 Win32 输入、点击、滚动和拖动综合测试。离线语料放在 `build\voice-asr-test.wav`，缺失时部分用例会跳过。

另行验证真实模型时，`NOWTIME_LIVE_DEEPSEEK=1` 可开启单元测试中的一次问候。`python -m tests.session.flows.acceptance --live` 会发送固定问候和测试窗口控件，另加 `--vision` 会发送测试窗截图。联网测试可能产生费用。

## 早期测试说明

初版开发早期，集成测试的接口替身未覆盖一个直接导入的函数，导致部分原拟离线的测试文字、公开语料转写和测试窗口内容也发送到了 DeepSeek，可能产生少量 API 费用。测试未上传麦克风录音、真实桌面或私人文档。后来修复了调用方式，离线测试还会移除进程密钥并拦截 HTTP 发送，结束时断言底层发送次数为零。
