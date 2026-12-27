# JHotDraw 双工具与同一份作品的历史

使用 [openTCS 维护的 JHotDraw 7](https://github.com/openTCS/opentcs-thirdparty-jhotdraw) 发行版，未修改第三方库。只在 JDK 25 的无头 Swing 事件线程里驱动自建图形，未打开操作系统窗口、读取屏幕、使用剪贴板或接入日常助手。两个原生编辑器各自持有视图和 SelectionTool，共享同一个 DefaultDrawing 和同一个 UndoRedoManager。没有两个独立的撤销栈。

## 复验

在工程根目录的 PowerShell 中，将 $jdk 设为 JDK 25 的 bin，将 $library 设为存放核验过的正式 JAR 的目录。使用 [Maven Central 7.6.20190506](https://repo.maven.apache.org/maven2/org/opentcs/thirdparty/jhotdraw/jhotdraw/7.6.20190506/) 的二进制、同版源码和 POM，首次取得时逐一比对仓库提供的 SHA-256 和 SHA-512。以下命令只使用本地文件。结果为单行 JSON，未能重现已知反例也会非零退出。

```powershell
$oldTemp, $oldTmp = $env:TEMP, $env:TMP
try {
    $env:TEMP = $env:TMP = (New-Item -ItemType Directory -Force -Path build/tmp).FullName
    $out = (New-Item -ItemType Directory -Force -Path build/pointer-lab-swing).FullName
    $jar = Join-Path $library 'jhotdraw-7.6.20190506.jar'
    if ((Get-FileHash -LiteralPath $jar -Algorithm SHA256).Hash -ne '3905db2917d97d27ca0a873aa2e7cc724659c6c97ae76565d3bdefd892839427') {
        throw '库文件摘要不符'
    }
    & "$jdk/javac.exe" '-J-Djava.awt.headless=true' "-J-Djava.io.tmpdir=$env:TEMP" '-J-XX:-UsePerfData' -proc:none '-Xlint:all,-path' -Werror -encoding UTF-8 -cp $jar -d $out tools/pointer_lab/swing/DrawingProbe.java
    if ($LASTEXITCODE) { throw '编译失败' }
    & "$jdk/java.exe" '-Djava.awt.headless=true' "-Djava.io.tmpdir=$env:TEMP" "-Duser.home=$env:TEMP" '-XX:-UsePerfData' '-Xmx256m' -cp "$out;$jar" DrawingProbe
    if ($LASTEXITCODE) { throw '验收失败' }
} finally {
    $env:TEMP, $env:TMP = $oldTemp, $oldTmp
}
```

POM 没有声明依赖。发行包清单引用 lib 下的 quaqua.jar、java_30.zip、annotations.jar 和 jsr305.jar。复验目录没有这些旧库，编译仅关闭路径警告。JDK 25 的 jdeps --missing-deps 在两个未用类中报告 javax.annotation.Nullable 缺失。本探针不使用这些类。没有把实验库加入项目运行依赖。

## 读结果

每端有按下、三次位移、松开五个事件。枚举十个事件的全部非串行交错，保持各端内部顺序。每个顺序交换矩形和椭圆的归属，运行主体移动、右下角手柄调整大小以及两种交叉组合。每帧直接读回两个图形及第三个不应变化的矩形，检查选区、位置、尺寸和命令出现时机。卸下工具后由框架原生历史依次撤销和重做。

| 原始工具组合 | 每组原生命令 | 每组额外补记 | 原始结果 |
| --- | ---: | ---: | --- |
| 两端拖主体 | 0 | 2 | 移动生效，不能撤销 |
| 一端拖主体，另一端拖手柄 | 1 | 1 | 仅尺寸可撤销 |
| 两端拖手柄 | 2 | 0 | 两步均能撤销和重做 |

- checked 和 supplementedChecked 各为 2,000 组。examples、supplemented 分别是另行复验的 16 组详细样本，额外比较内存绘制的整图像素。userId 为主端图形序号，0 是矩形，1 是椭圆。order 中 a 为主端，b 为第二路。每帧 boxes 依次记录三个图形的左上角和宽高。replay 从两端结束后的实际几何开始。native 与 added 分开统计。
- 正式源码包中 DefaultDragTracker.java 第 172 行的条件使有效主体拖动跳过第 205 行的历史通知。ResizeHandleKit.java 第 198 行会提交 TransformRestoreEdit。结论仅适用于本次发行包及上述路径。
- 补记组使用同一条框架历史。按下时由原生视图命中目标，保存框架的变换恢复数据。限单个选中对象、两端目标分离、变动均能归属且历史接收与独立监听一致。两路在按下、拖动、松手时均需确认原工具仍唯一地注册到启用的视图。仅在几何已变、未出现原生命令且当前工具和视图恰好发出一次 toolDone 时，才拟补一条框架 TransformRestoreEdit。实验拥有唯一的历史接收端。原生命令直接转交原栈，拟补命令由接收端暂存，等独立监听也确认相同对象后才交付。只读旁观无法提供该保证。工具名称、图形类型和测试期望不参与是否补记的判断。
- guards 分别验证接管、外部写入、原生缩放或移动时丢失独立监听、丢失历史接收端、丢失工具结束回执。失联时不能补记，缩放原有的撤销记录仍须保留。没有验证拦截任意第三方插件、两套监听同时失效、异步历史、同一目标抢写或原生窗口焦点。abandoned 和 noRelease 记录未松开就卸载的反例。此前的位移已经落在作品中，未松开的一路在原始组和补记组都没有撤销记录。

## 在已有历史上继续编辑

series 为两种分工各 24 轮，每轮重新建立两套视图和原生工具，轮换移动与调整大小。只承接同一历史接收端上次完整结束、双路通知均已核对的命令前缀。每次松手独立登记预期版本，不包含另一端尚未松手的临时位移。最后图形回到初始外观，48 笔命令仍须从头到尾逐笔撤销和重做。未覆盖原栈容量耗尽、异步合并或此前来源未知的命令。

## 按住期间停止

safeStop 另做两种图形分工和两种工具，共 24 组。finish 的 4 组只在两端身份、目标命中、视图变换、最后一次已确认的拖动坐标、几何版本和历史均可核实时，向第二路原工具原地松手一次。before 与 after 的几何须完全相同，主端不能收到额外事件。主端随后继续拖动并松手，再按相反顺序撤销两笔并逐笔重做。这里的停止保留当前结果，不能用来放弃全部已发生的移动。

takeover 的 4 组由主端原生点击接管目标。changed 的 4 组通过第三个原生视图改变同一对象，先前两路的输入计数保持不变。另有私有工具从鼠标监听解绑、主端失去移动监听、视图禁用各 4 组。这五类均须在发出松手前拒绝，共 20 组。不确定的停止不能自动修复历史，已有几何变化仍需核对。
