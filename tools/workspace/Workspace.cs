// 本机子会话试验入口。只检查既有策略，不启用远程服务或修改系统设置。
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[ComImport, Guid("302D8188-0052-4807-806A-362B628F9AC5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ExtendedSettings
{
    void Set([MarshalAs(UnmanagedType.BStr)] string name, [In, MarshalAs(UnmanagedType.Struct)] ref object value);
    [return: MarshalAs(UnmanagedType.Struct)]
    object Get([MarshalAs(UnmanagedType.BStr)] string name);
}

sealed class LocalClient : AxHost
{
    // 只承载系统的 RDP 9 控件，不接收地址、用户名或口令。
    internal LocalClient() : base("8B918B82-7985-4C24-89DF-C33AD2BBFBCD") { Dock = DockStyle.Fill; }

    // 每一项必须成功配置并核对，再允许调用 Connect。
    internal void StartLocal()
    {
        object client = GetOcx();
        var settings = (ExtendedSettings)client;
        object enabled = true;
        settings.Set("ConnectToChildSession", ref enabled);
        if (!true.Equals(settings.Get("ConnectToChildSession"))) throw new InvalidOperationException();
        dynamic rdp = client;
        rdp.Server = "localhost";
        rdp.DesktopWidth = 1440;
        rdp.DesktopHeight = 900;
        dynamic options = rdp.AdvancedSettings6;
        options.RedirectClipboard = false;
        options.RedirectDrives = false;
        options.RedirectPorts = false;
        options.RedirectPrinters = false;
        options.RedirectSmartCards = false;
        options.RedirectDevices = false;
        options.EnableAutoReconnect = false;
        options.SmartSizing = true;
        if (options.RedirectClipboard || options.RedirectDrives || options.RedirectPorts
            || options.RedirectPrinters || options.RedirectSmartCards || options.RedirectDevices
            || options.EnableAutoReconnect || !true.Equals(settings.Get("ConnectToChildSession")))
            throw new InvalidOperationException();
        Workspace.RequireReady();
        rdp.Connect();
    }

    // 关闭查看器只断连，不注销、结束应用或丢弃未保存内容。
    internal void Detach()
    {
        dynamic rdp = GetOcx();
        if (rdp.Connected != 0) rdp.Disconnect();
    }
}

static class Workspace
{
    [DllImport("wtsapi32.dll")] static extern bool WTSIsChildSessionsEnabled(out bool enabled);
    [DllImport("wtsapi32.dll")] static extern bool WTSGetChildSessionId(out uint id);
    [DllImport("kernel32.dll")] static extern uint WTSGetActiveConsoleSessionId();

    // 宿主只允许从本机控制台发起，已有会话不能静默接管。
    internal static void RequireReady()
    {
        bool enabled;
        uint child;
        if (WTSGetActiveConsoleSessionId() != Process.GetCurrentProcess().SessionId)
            throw new InvalidOperationException("只允许在本机主桌面打开工作桌面。");
        if (!WTSIsChildSessionsEnabled(out enabled) || !enabled)
            throw new InvalidOperationException("系统未开放子会话，保留原设置。");
        if (!WTSGetChildSessionId(out child) || child != UInt32.MaxValue)
            throw new InvalidOperationException("无法确认子会话空闲，请先检查已有会话。");
        using (var key = Microsoft.Win32.Registry.ClassesRoot.OpenSubKey(
            @"CLSID\{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}\InprocServer32")) {
            if (key == null) throw new InvalidOperationException("找不到本机远程桌面控件。");
        }
    }

    // 检查模式无窗口、无连接。打开模式等待系统返回独立会话编号。
    [STAThread]
    static int Main(string[] args)
    {
        try {
            RequireReady();
            if (args.Length == 0) {
                Console.WriteLine("满足子会话初步条件。尚未连接或验证输入隔离。");
                return 0;
            }
            if (args.Length != 1 || args[0] != "--open") return 2;
            Application.EnableVisualStyles();
            using (var form = new Form())
            using (var timer = new Timer()) {
                form.Text = "正在连接本机工作桌面";
                form.Width = 1152;
                form.Height = 756;
                var view = new LocalClient();
                form.Controls.Add(view);
                form.Show();
                try {
                    view.StartLocal();
                    var elapsed = Stopwatch.StartNew();
                    uint bound = UInt32.MaxValue;
                    timer.Interval = 500;
                    timer.Tick += delegate {
                        uint id;
                        if (!WTSGetChildSessionId(out id) || (bound != UInt32.MaxValue && bound != id)
                            || (id == UInt32.MaxValue && elapsed.Elapsed.TotalSeconds > 30)) {
                            Console.Error.WriteLine("无法继续核对原会话，正在断开。");
                            Environment.ExitCode = 1;
                            form.Close();
                        } else if (id != UInt32.MaxValue) {
                            bound = id;
                            form.Text = "本机工作桌面 " + id + "   ·   在此桌面启动时追加 --work-session " + id
                                + "   ·   结束工作请在此桌面注销";
                        }
                    };
                    timer.Start();
                    Application.Run(form);
                } finally {
                    timer.Stop();
                    if (!view.IsDisposed) view.Detach();
                }
            }
            return Environment.ExitCode;
        } catch (InvalidOperationException ex) {
            Console.Error.WriteLine(ex.Message);
        } catch (Exception) {
            Console.Error.WriteLine("无法初始化子会话或核对隔离设置，已停止。");
        }
        return 1;
    }
}
