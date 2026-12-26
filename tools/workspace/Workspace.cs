// 本机子会话查看器。不修改策略，不跨用户登录，不接收地址、凭据或输入事件。
using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[ComImport, Guid("302D8188-0052-4807-806A-362B628F9AC5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ExtendedSettings
{
    void Set([MarshalAs(UnmanagedType.BStr)] string name, [In, MarshalAs(UnmanagedType.Struct)] ref object value);
    [return: MarshalAs(UnmanagedType.Struct)] object Get([MarshalAs(UnmanagedType.BStr)] string name);
}

// 只有尚未就绪的本机连接允许报告 ActiveX 的断开码，其他异常沿用失联保护。
sealed class ConnectionFailed : InvalidOperationException
{
    internal readonly int Reason;

    internal ConnectionFailed(int reason)
        : base("未建立 Windows 本机子会话连接，断开码 " + reason + "。") { Reason = reason; }
}

// WTS 编号出现和 ActiveX 已连接均不能单独证明登录成功。断开、改号均使原绑定永久失效。
sealed class ViewerLink : IDisposable
{
    internal const uint None = UInt32.MaxValue;
    const int WTSDisconnected = 4;
    internal uint Child { get; private set; }
    internal bool Ready { get; private set; }
    internal bool Ended { get; private set; }
    uint pulse;
    ulong previous;

    Action release;
    internal bool Setting { get { return release != null; } }

    // 新建时保留首次观察到的编号。恢复时从一开始便绑定系统此前明确关联的编号。
    internal ViewerLink(uint child = None) { Child = child; }

    // 启动与实际 Connect 前分别核对。禁止把恢复降级为新建，禁止接管任何使用中的会话。
    internal static uint ValidateChild(uint parent, bool recover, uint expected, uint current, Func<uint, int> state)
    {
        if (parent == 0 || parent == None) throw new InvalidOperationException();
        if (!recover) {
            if (expected != None || current != None)
                throw new InvalidOperationException("已有工作桌面，请先核对原会话。");
        } else if (current == None || current == 0 || current == parent || (expected != None && current != expected)
                   || state(current) != WTSDisconnected) {
            throw new InvalidOperationException("无法核实原工作桌面已断开，未尝试接管。");
        }
        return current;
    }

    // 只在首次同时取得全部依据时报告就绪。超时后到达的登录事件无效。
    internal bool Observe(uint console, uint session, uint child, int connected, bool loggedIn,
                          bool failed, long elapsedMs, int disconnectReason = 0)
    {
        if (!Ended && !Ready && failed && disconnectReason > 0 && disconnectReason <= UInt16.MaxValue) {
            Ended = true;
            throw new ConnectionFailed(disconnectReason);
        }
        if (Ended || failed || console == 0 || console == None || console != session
            || child == 0 || child == console || (Child != None && child != Child)
            || connected < 0 || connected > 2 || (Ready && (connected != 1 || !loggedIn))
            || (!Ready && elapsedMs >= 30000)) {
            Ended = true;
            throw new InvalidOperationException("无法继续核对原工作桌面，正在断开。");
        }
        Child = child;
        if (Ready || !loggedIn || connected != 1 || child == None) return false;
        Ready = true;
        return true;
    }

    // 只由完成输入门禁和连接复核的 UI 线程调用。休眠或阻塞超过租约后不补发。
    internal string Pulse(ulong sampled, ulong now)
    {
        if (!Ready || Ended) throw new InvalidOperationException();
        if (now < sampled || now - sampled >= 3000
            || (pulse != 0 && (sampled < previous || now - previous >= 3000))) {
            Ended = true;
            throw new InvalidOperationException("工作桌面状态复核已超时。");
        }
        if (pulse != 0 && sampled - previous < 400) return null;
        previous = sampled;
        return "pulse " + checked(++pulse) + " " + sampled;
    }

    // 远端程序移动指针不得影响本机。禁用触摸转发，最后启用子会话并复核三项。
    internal static void LocalOnly(Action<string> enable, Func<string, object> read)
    {
        string[] keys = { "IgnoreServerGeneratedMouseMoves", "DisableTouchRemoting", "ConnectToChildSession" };
        foreach (string key in keys) enable(key);
        foreach (string key in keys)
            if (!true.Equals(read(key))) throw new InvalidOperationException("未能核对本机子会话与输入隔离。");
    }

    // 设置均在连接前回读。设备重定向和音频均关闭，按键钩子留在本机。
    internal static void Isolate(dynamic options, dynamic secure)
    {
        // 本机子会话使用当前 Windows 登录身份，不设置用户、密码或地址参数。
        options.EnableCredSspSupport = true;
        options.allowBackgroundInput = 0;
        options.GrabFocusOnConnect = false;
        options.EnableAutoReconnect = false;
        options.RedirectClipboard = false;
        options.RedirectDrives = false;
        options.RedirectPorts = false;
        options.RedirectPrinters = false;
        options.RedirectSmartCards = false;
        options.RedirectDevices = false;
        options.RedirectPOSDevices = false;
        options.AudioCaptureRedirectionMode = false;
        options.AudioRedirectionMode = 2U;
        options.PublicMode = true;
        options.SmartSizing = true;
        secure.KeyboardHookMode = 0;
        if (!options.EnableCredSspSupport || options.allowBackgroundInput != 0 || options.GrabFocusOnConnect || options.EnableAutoReconnect
            || options.RedirectClipboard || options.RedirectDrives || options.RedirectPorts
            || options.RedirectPrinters || options.RedirectSmartCards || options.RedirectDevices
            || options.RedirectPOSDevices || options.AudioCaptureRedirectionMode
            || options.AudioRedirectionMode != 2 || !options.PublicMode || secure.KeyboardHookMode != 0)
            throw new InvalidOperationException("无法关闭工作桌面重定向或背景输入，未连接。");
    }

    // 完整的一行才是命令。父进程退出、管道中断或截断命令不能激活交互。
    internal static string Read(TextReader input)
    {
        string line = "";
        while (true) {
            int ch = input.Read();
            if (ch == -1) return "close";
            if (ch == '\n' || (ch == '\r' && input.Read() == '\n')) break;
            if (ch < 'a' || ch > 'z' || line.Length >= 5) throw new InvalidDataException();
            line += (char)ch;
        }
        switch (line) {
            case "hide": case "show": case "watch": case "setup": case "close": return line;
            default: throw new InvalidDataException();
        }
    }

    // 仅设置模式可转发人工输入。返回观看或隐藏后必须重新显式进入。
    internal string Mode(string command)
    {
        if (command == "close") { Ended = true; return "closed"; }
        if (!Ready || Ended) throw new InvalidOperationException();
        switch (command) {
            case "hide": return "hidden";
            case "watch": case "show": return "visible";
            case "setup": return "setup";
            default: throw new InvalidDataException();
        }
    }

    // 拿不到独占权时保留原可见性。退出设置必须先由调用方确认界面已切回只读。
    internal string Display(string command, Func<string, Action> acquire, Action<string> apply)
    {
        string state = Mode(command);
        if (state == "closed") throw new InvalidOperationException();
        if (state == "setup" && !Setting) {
            release = acquire(@"Global\NowTime.Workspace.Input." + Child.ToString(System.Globalization.CultureInfo.InvariantCulture));
            if (!Setting) return "busy";
        }
        apply(state);
        if (state != "setup") LeaveSetup();
        return state;
    }

    // 只在原 UI 线程释放。本地输入门禁核对异常时由外层等窗体销毁后再释放。
    void LeaveSetup()
    {
        if (release == null) return;
        Action leave = release;
        release = null;
        leave();
    }

    // 即使未走正常断开路径，也不会在控件销毁前移交输入权。
    public void Dispose() { Ended = true; LeaveSetup(); }
}

// IMsRdpClientNonScriptable5 在 IUnknown 后继承 60 个方法，最后一对属性禁止弹出凭据窗口。
// 由 mstscax 类型库的 AllowPromptingForCredentials 定义，VARIANT_BOOL 按 COM 类型编组。
[ComImport, Guid("4F6996D5-D7B1-412C-B0FF-063718566907"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface NoCredentialPrompt
{
    void _VtblGap1_60();
    void Set([MarshalAs(UnmanagedType.VariantBool)] bool enabled);
    [return: MarshalAs(UnmanagedType.VariantBool)] bool Get();
}

// 本机 RDP 9 控件。脱离连接时不自动重连；连接信息不能从外部输入。
sealed class LocalClient : AxHost
{
    internal const string Id = "8B918B82-7985-4C24-89DF-C33AD2BBFBCD";
    static readonly Guid ClientEvents = new Guid("336D5562-EFA8-482E-8CB3-C5C0FC7A7DB6");
    internal bool LoggedIn { get; private set; }
    internal bool Lost { get; private set; }
    internal int DisconnectReason { get; private set; }
    internal int Connected { get { return (int)((dynamic)GetOcx()).Connected; } }

    // 设置完成前控件被禁用的宿主包围，禁止通过 Tab 取得焦点。
    internal LocalClient() : base(Id) { Dock = DockStyle.Fill; TabStop = false; }

    // 连接前复核未出现另一个子会话。仅接收本控件的登录及失效事件。
    internal void StartLocal(uint original)
    {
        object client = GetOcx();
        var prompts = (NoCredentialPrompt)client;
        prompts.Set(false);
        if (prompts.Get()) throw new InvalidOperationException("无法禁止凭据提示，未连接。");
        var settings = (ExtendedSettings)client;
        dynamic rdp = client;
        rdp.Server = "localhost";
        rdp.DesktopWidth = 1440;
        rdp.DesktopHeight = 900;
        ViewerLink.Isolate(rdp.AdvancedSettings8, rdp.SecuredSettings2);
        ViewerLink.LocalOnly(delegate(string key) {
            object enabled = true;
            settings.Set(key, ref enabled);
        }, settings.Get);
        if (rdp.Server != "localhost" || prompts.Get())
            throw new InvalidOperationException("无法确认本机子会话设置。");
        ComEventsHelper.Combine(client, ClientEvents, 3, new Action(delegate { LoggedIn = true; }));
        // 分开处理 OnDisconnected 和 OnFatalError，保留首次失效事件的含义。
        ComEventsHelper.Combine(client, ClientEvents, 4, new Action<int>(delegate(int reason) {
            if (!Lost) DisconnectReason = reason;
            Lost = true;
        }));
        ComEventsHelper.Combine(client, ClientEvents, 10, new Action<int>(delegate(int reason) { Lost = true; }));
        Workspace.RequireReady(original != ViewerLink.None, original);
        rdp.Connect();
    }

    // 仅断开本控件，保留工作桌面的应用和未保存作品。
    internal void Detach()
    {
        if (!IsDisposed && GetOcx() != null && Connected != 0) ((dynamic)GetOcx()).Disconnect();
    }
}

// 非交互观看时，禁用 ActiveX 的整个原生父窗口并阻止查看器抢占前台。
sealed class Viewer : Form
{
    const int NoActivate = 0x08000000, ExStyle = -20;
    [DllImport("kernel32.dll")] static extern ulong GetTickCount64();
    [DllImport("user32.dll")] static extern bool EnableWindow(IntPtr h, bool enabled);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsChild(IntPtr parent, IntPtr child);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern IntPtr GetFocus();
    [DllImport("user32.dll")] static extern IntPtr GetCapture();
    [DllImport("user32.dll")] static extern int GetWindowLongW(IntPtr h, int index);
    [DllImport("user32.dll")] static extern int SetWindowLongW(IntPtr h, int index, int value);

    readonly bool managed;
    readonly Panel host = new Panel { Dock = DockStyle.Fill };
    readonly LocalClient client = new LocalClient();
    readonly ViewerLink link;
    readonly Stopwatch clock = new Stopwatch();
    readonly BlockingCollection<string> commands = new BlockingCollection<string>(8);
    volatile bool broken, closing, accepting;
    readonly Stopwatch stopping = new Stopwatch();
    bool interactive, updating, disconnected;
    protected override bool ShowWithoutActivation { get { return true; } }

    // 首次创建和窗体样式刷新都保持只读模式，不依赖一次性的窗口样式修改。
    protected override CreateParams CreateParams
    {
        get {
            var style = base.CreateParams;
            if (!interactive) style.ExStyle |= NoActivate;
            return style;
        }
    }

    // 子控件的句柄在隐藏状态创建，连接及等待登录期间不显示空白窗。
    internal Viewer(bool controlled, ViewerLink binding)
    {
        managed = controlled;
        link = binding;
        Width = 1152;
        Height = 756;
        ShowInTaskbar = !managed;
        StartPosition = FormStartPosition.CenterScreen;
        host.Controls.Add(client);
        Controls.Add(host);
    }

    // 原生子控件可能由 ActiveX 自己创建，不能只禁用 WinForms 按钮。
    void Gate(bool allow)
    {
        if (allow && !link.Setting) throw new InvalidOperationException();
        int style = GetWindowLongW(Handle, ExStyle);
        SetWindowLongW(Handle, ExStyle, allow ? style & ~NoActivate : style | NoActivate);
        EnableWindow(host.Handle, allow);
        interactive = allow;
        CheckGate();
    }

    // ActiveX 显示时可能重建子句柄。再次核对禁用、激活、键盘和捕获，不能仅依赖先前的命令。
    void CheckGate()
    {
        if (interactive && !link.Setting
            || ((GetWindowLongW(Handle, ExStyle) & NoActivate) != 0) == interactive
            || IsWindowEnabled(host.Handle) != interactive)
            throw new InvalidOperationException("工作桌面输入归属无法确认。");
        if (interactive) return;
        IntPtr focus = GetFocus(), capture = GetCapture(), active = GetForegroundWindow();
        if (active == Handle || IsChild(Handle, active) || focus == host.Handle || capture == host.Handle
            || IsChild(host.Handle, focus) || IsChild(host.Handle, capture))
            throw new InvalidOperationException("只读查看器意外取得输入，已停止。");
    }

    // 无需前台激活即可移动只读查看器或使用关闭按钮。
    protected override void WndProc(ref Message message)
    {
        if (message.Msg == 0x21 && !interactive) { // WM_MOUSEACTIVATE
            message.Result = new IntPtr(3); // MA_NOACTIVATE
            return;
        }
        base.WndProc(ref message);
    }

    // 仅向管道输出有限状态。不得输出窗口内容、错误堆栈和个人信息。
    void Publish(string state)
    {
        if (managed) { Console.WriteLine(state); Console.Out.Flush(); }
    }

    // 先撤销设置权限。窗口可见性和只读状态均已生效，才向主程序回执。
    void Display(string command)
    {
        string result = link.Display(command, Workspace.AcquireInput, ApplyDisplay);
        if (!managed && result == "busy")
            throw new InvalidOperationException("工作桌面仍在操作，尚不能手动设置。");
        Publish(result);
    }

    // 实际显示状态和控件门禁均通过后，才能释放独占权或发布完成回执。
    void ApplyDisplay(string state)
    {
        if (interactive || state == "hidden" || WindowState == FormWindowState.Minimized) Hide();
        Gate(state == "setup");
        Text = "乌娜工作桌面 " + link.Child + (interactive ? "  ·  手动设置" : "  ·  只读查看");
        if (!managed && interactive) Text += "  ·  此桌面启动参数 --work-session " + link.Child;
        if (state != "hidden") {
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            if (!Visible) Show();
        }
        CheckGate();
        if (Visible == (state == "hidden") || IsWindowVisible(Handle) != Visible
            || interactive != (state == "setup"))
            throw new InvalidOperationException("无法确认工作桌面显示状态。");
    }

    // 托管查看器关闭或最小化只隐藏；真正断开由主程序显式请求。
    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (e.CloseReason == CloseReason.UserClosing && !link.Ended) {
            e.Cancel = true;
            if (managed && link.Ready) Display("hide");
            else closing = true;
            return;
        }
        closing = true;
        base.OnFormClosing(e);
    }

    // 管道阻塞不能占用 UI 线程。非协议数据或队列溢出均终止连接。
    void Receive()
    {
        try {
            while (true) {
                string command = ViewerLink.Read(Console.In);
                if (command == "close") { closing = true; return; }
                if (!accepting || !commands.TryAdd(command)) throw new InvalidDataException();
            }
        } catch (Exception) { broken = true; }
    }

    // 每次命令前重新检查连接；被关停或挂起后不得自动绑定新的会话。
    void Poll()
    {
        if (updating) return;
        updating = true;
        try {
            if (closing) {
                // Disconnect 异步返回。只在控件也确认断开后发出 closed。
                if (!stopping.IsRunning) {
                    link.Mode("close");
                    Hide();
                    stopping.Start();
                    client.Detach();
                }
                if (client.Connected == 0) {
                    disconnected = true;
                    Application.ExitThread();
                } else if (stopping.ElapsedMilliseconds >= 2000) {
                    throw new InvalidOperationException("尚未核实断开结果。");
                }
                return;
            }
            if (broken) throw new InvalidOperationException("工作桌面控制通道已失效。");
            // 使用本次检查开始的时间。不能给阻塞过的 WTS 或控件查询补上新时间戳。
            ulong sampled = managed ? GetTickCount64() : 0;
            CheckGate();
            uint child = Workspace.ReadChild();
            if (link.Observe(Workspace.WTSGetActiveConsoleSessionId(), Workspace.Current, child, client.Connected,
                             client.LoggedIn, client.Lost, clock.ElapsedMilliseconds,
                             closing || broken ? 0 : client.DisconnectReason)) {
                if (managed) {
                    accepting = true;
                    Publish("ready " + child);
                } else Display("setup");
            }
            if (managed && link.Ready && !closing && !broken) {
                string proof = link.Pulse(sampled, GetTickCount64());
                if (proof != null) Publish(proof);
                if (GetTickCount64() - sampled >= 3000)
                    throw new InvalidOperationException("工作桌面状态回执已超时。");
            }
            string command;
            if (managed && commands.TryTake(out command)) {
                if (!closing && !broken) Display(command);
            } else if (managed && Visible && WindowState == FormWindowState.Minimized) {
                Display("hide");
            }
        } finally { updating = false; }
    }

    // 强制创建隐藏控件，等待连接和登录；关闭管道也必须回收连接。
    internal void Run()
    {
        using (var timer = new Timer()) {
            timer.Interval = 100;
            timer.Tick += delegate { Poll(); };
            try {
                Gate(false);
                if (client.Handle == IntPtr.Zero) throw new InvalidOperationException("无法创建工作桌面控件。");
                if (managed) new System.Threading.Thread(Receive) { IsBackground = true }.Start();
                clock.Start();
                client.StartLocal(link.Child);
                timer.Start();
                Application.Run();
            } finally {
                timer.Stop();
                if (!stopping.IsRunning) client.Detach();
            }
        }
        if (!disconnected) throw new InvalidOperationException("工作桌面已退出，断开结果不确定。");
        Publish("closed");
    }
}

static class Workspace
{
    [DllImport("wtsapi32.dll")] static extern bool WTSIsChildSessionsEnabled(out bool enabled);
    [DllImport("wtsapi32.dll")] static extern bool WTSEnableChildSessions(bool enabled);

    // 仅命令行显式变更，无参检查、查看器和安装流程均不走此分支。
    static bool Enabled()
    {
        bool enabled;
        if (!WTSIsChildSessionsEnabled(out enabled))
            throw new InvalidOperationException("无法核对子会话设置。");
        return enabled;
    }

    internal static void Configure(bool requested, Func<bool> read, Func<bool, bool> write,
                                   Func<bool> localAndUnused)
    {
        if (!localAndUnused()) throw new InvalidOperationException("请从本机控制台确认没有工作会话。");
        if (read() == requested) return;
        if (!localAndUnused() || !write(requested) || read() != requested)
            throw new InvalidOperationException("未能核实设置变更，请检查权限和当前状态。");
    }
    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSGetChildSessionId(out uint id);
    [DllImport("wtsapi32.dll", ExactSpelling = true)] static extern bool WTSEnumerateSessionsW(
        IntPtr server, uint reserved, uint version, out IntPtr buffer, out uint count);

    [StructLayout(LayoutKind.Sequential)]
    internal struct Entry
    {
        internal uint Id;
        internal IntPtr Station;
        internal int State;
    }

    // 服务尚未运行时查询可能返回 ERROR_NOT_FOUND。只在另有枚举证据时接纳空状态。
    internal static bool Alone(uint console, Entry[] sessions)
    {
        bool found = false;
        foreach (var item in sessions) {
            if (item.Id == 0 || item.State == 6) continue;
            if (item.Id != console || item.State != 0 || found) return false;
            found = true;
        }
        return found && console != 0 && console != ViewerLink.None;
    }

    static bool ConsoleOnly()
    {
        IntPtr buffer = IntPtr.Zero;
        uint count;
        try {
            if (Current != WTSGetActiveConsoleSessionId()
                    || !WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out buffer, out count)
                    || count == 0 || count > 4096 || buffer == IntPtr.Zero) return false;
            var rows = new Entry[count];
            int size = Marshal.SizeOf(typeof(Entry));
            for (int i = 0; i < rows.Length; ++i)
                rows[i] = (Entry)Marshal.PtrToStructure(IntPtr.Add(buffer, size*i), typeof(Entry));
            return Alone(Current, rows) && Current == WTSGetActiveConsoleSessionId();
        } finally {
            if (buffer != IntPtr.Zero) WTSFreeMemory(buffer);
        }
    }

    internal static uint ChildResult(bool ok, uint id, int error, Func<bool> empty)
    {
        if (ok) return id;
        if (error == 1168 && id == ViewerLink.None && empty()) return ViewerLink.None;
        throw new InvalidOperationException("无法核对当前子会话，系统错误 " + error + "。");
    }
    [DllImport("wtsapi32.dll", ExactSpelling = true)]
    static extern bool WTSQuerySessionInformationW(IntPtr server, uint id, int info, out IntPtr buffer, out uint size);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr buffer);
    [DllImport("kernel32.dll")] internal static extern uint WTSGetActiveConsoleSessionId();
    internal static readonly uint Current = (uint)Process.GetCurrentProcess().SessionId;

    // 读取当前关联的子会话。查询失败和没有子会话是不同结果。
    internal static uint ReadChild()
    {
        uint id;
        bool ok = WTSGetChildSessionId(out id);
        return ChildResult(ok, id, Marshal.GetLastWin32Error(), ConsoleOnly);
    }

    // 只读取当前父会话已关联子会话的连接状态。未知或返回长度不匹配时不尝试恢复。
    static int ConnectionState(uint id)
    {
        const int WTSConnectState = 8;
        IntPtr buffer = IntPtr.Zero;
        uint size;
        try {
            if (!WTSQuerySessionInformationW(IntPtr.Zero, id, WTSConnectState, out buffer, out size)
                || buffer == IntPtr.Zero || size != sizeof(int))
                throw new InvalidOperationException("无法核实工作桌面连接状态。");
            return Marshal.ReadInt32(buffer);
        } finally {
            if (buffer != IntPtr.Zero) WTSFreeMemory(buffer);
        }
    }

    // 与工作端逐会话互斥。只尝试一次，不能阻塞界面心跳。遗弃锁先释放，由用户重新确认。
    internal static Action AcquireInput(string name)
    {
        System.Threading.Mutex gate = null;
        bool held = false;
        try {
            gate = new System.Threading.Mutex(false, name);
            try {
                held = gate.WaitOne(0);
            } catch (System.Threading.AbandonedMutexException) {
                gate.ReleaseMutex();
                return null;
            }
            if (!held) return null;
            return delegate {
                try { gate.ReleaseMutex(); }
                finally { gate.Dispose(); }
            };
        } catch (UnauthorizedAccessException) { return null; }
          catch (System.Threading.WaitHandleCannotBeOpenedException) { return null; }
          catch (IOException) { return null; }
        finally {
            if (!held && gate != null) gate.Dispose();
        }
    }

    // 只能从本机控制台发起。恢复与新建分别核实，各自失败均不会自动切换入口。
    internal static uint RequireReady(bool recover, uint expected = ViewerLink.None)
    {
        bool enabled;
        if (Current == 0 || WTSGetActiveConsoleSessionId() != Current)
            throw new InvalidOperationException("只允许在本机主桌面打开工作桌面。");
        if (!WTSIsChildSessionsEnabled(out enabled))
            throw new InvalidOperationException("无法核对子会话策略，保留原设置。");
        if (!enabled) throw new InvalidOperationException("系统未开放子会话，保留原设置。");
        using (var key = Microsoft.Win32.Registry.ClassesRoot.OpenSubKey(
            @"CLSID\{" + LocalClient.Id + @"}\InprocServer32")) {
            if (key == null) throw new InvalidOperationException("找不到本机远程桌面控件。");
        }
        uint child = ViewerLink.ValidateChild(Current, recover, expected, ReadChild(), ConnectionState);
        if (WTSGetActiveConsoleSessionId() != Current || (recover && ReadChild() != child))
            throw new InvalidOperationException("当前桌面或关联的子会话已改变，未连接。");
        return child;
    }

    // 无参数只检查；人工入口和托管入口须分别显式选择。
    [STAThread]
    static int Main(string[] args)
    {
        bool recover = args.Length == 1 && args[0] == "--recover";
        bool managed = recover || (args.Length == 1 && args[0] == "--managed");
        bool configure = args.Length == 1 && (args[0] == "--enable-child-sessions" || args[0] == "--disable-child-sessions");
        if (args.Length != 0 && !managed && !configure && !(args.Length == 1 && args[0] == "--open")) return 2;
        try {
            if (managed && (!Console.IsInputRedirected || !Console.IsOutputRedirected))
                throw new InvalidOperationException();
            if (configure) {
                bool value = args[0] == "--enable-child-sessions";
                Configure(value, Enabled, WTSEnableChildSessions,
                          () => Current > 0 && Current == WTSGetActiveConsoleSessionId() && ReadChild() == ViewerLink.None);
                Console.WriteLine(value ? "子会话已启用，尚未连接。" : "子会话已停用。");
                return 0;
            }
            if (managed && !Enabled()) { Console.WriteLine("disabled"); return 1; }
            uint child = RequireReady(recover);
            if (args.Length == 0) {
                Console.WriteLine("满足子会话初步条件。尚未连接或验证输入隔离。");
                return 0;
            }
            bool owner;
            using (var lease = new System.Threading.Mutex(true, @"Local\NowTime.Workspace.Viewer", out owner)) {
                if (!owner) throw new InvalidOperationException("已有工作桌面查看器。");
                Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
                Application.EnableVisualStyles();
                using (var link = new ViewerLink(child))
                using (var form = new Viewer(managed, link)) form.Run();
            }
            return 0;
        } catch (Exception ex) {
            if (managed) {
                // 仅提供故障类型和平台状态码。禁止输出异常正文、控制台内容和连接数据。
                try {
                    var error = ex.GetBaseException();
                    Console.Error.WriteLine(error.GetType().Name + " " + error.HResult.ToString("X8"));
                } catch (IOException) { }
                var failure = ex as ConnectionFailed;
                try {
                    Console.WriteLine(failure == null ? "error" :
                        "disconnected " + failure.Reason.ToString(System.Globalization.CultureInfo.InvariantCulture));
                    Console.Out.Flush();
                } catch (IOException) { }
            } else {
                Console.Error.WriteLine(ex is InvalidOperationException ? ex.Message : "无法核对工作桌面，已停止。");
            }
            return 1;
        }
    }
}
