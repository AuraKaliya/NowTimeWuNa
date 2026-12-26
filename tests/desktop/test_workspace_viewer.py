"""工作桌面查看器协议。只在内存编译并执行纯状态检查，严禁启动查看器或连接 RDP。"""

import os
from pathlib import Path
import subprocess
import unittest


_ROOT = Path(__file__).resolve().parents[2]
_COMPILE = r"""
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText((Resolve-Path -LiteralPath 'tools/workspace/Workspace.cs').Path)
$probe = [Console]::In.ReadToEnd()
$provider = New-Object Microsoft.CSharp.CSharpCodeProvider
$option = New-Object System.CodeDom.Compiler.CompilerParameters
$option.GenerateInMemory = $true
$option.TreatWarningsAsErrors = $true
$option.ReferencedAssemblies.AddRange([string[]]@(
    'System.dll','System.Core.dll','Microsoft.CSharp.dll','System.Windows.Forms.dll','System.Drawing.dll'
))
try {
    $result = $provider.CompileAssemblyFromSource($option, [string[]]@($source, $probe))
    if ($result.Errors.Count) {
        $result.Errors | ForEach-Object { [Console]::Error.WriteLine($_.ToString()) }
        exit 2
    }
    $result.CompiledAssembly.GetType('Offline').GetMethod('Run').Invoke($null, $null)
} finally { $provider.Dispose() }
"""
_PROBE = r"""
using System;
using System.Collections.Generic;
using System.Dynamic;
using System.Runtime.InteropServices;
using System.IO;

sealed class Settings : DynamicObject
{
    internal string Refuse;
    internal readonly Dictionary<string, object> Flags = new Dictionary<string, object>();
    public override bool TrySetMember(SetMemberBinder key, object value)
    {
        Flags[key.Name] = key.Name == Refuse ? (object)true : value;
        return true;
    }
    public override bool TryGetMember(GetMemberBinder key, out object value)
    {
        return Flags.TryGetValue(key.Name, out value);
    }
}
public static class Offline
{
    static void Check(bool condition)
    {
        if (!condition) throw new Exception("unexpected state");
    }
    static void Deny(Action action)
    {
        try { action(); }
        catch (InvalidOperationException) { return; }
        catch (InvalidDataException) { return; }
        throw new Exception("unexpected acceptance");
    }
    static ViewerLink Connected()
    {
        var v = new ViewerLink();
        Check(!v.Observe(7, 7, ViewerLink.None, 2, false, false, 10));
        Check(!v.Observe(7, 7, 18, 2, false, false, 20));
        Check(!v.Observe(7, 7, 18, 1, false, false, 30));
        Check(v.Observe(7, 7, 18, 1, true, false, 40));
        Check(!v.Observe(7, 7, 18, 1, true, false, 55000));
        return v;
    }

    static void Recovery()
    {
        uint none = ViewerLink.None;
        Func<uint, int> disconnected = id => { Check(id == 18); return 4; };
        Check(ViewerLink.ValidateChild(7, false, none, none, null) == none);
        Deny(() => ViewerLink.ValidateChild(7, false, none, 18, null));
        Deny(() => ViewerLink.ValidateChild(7, false, 18, none, null));
        foreach (uint target in new uint[] {0, 7, none}) {
            Deny(() => ViewerLink.ValidateChild(7, true, none, target, null));
        }
        foreach (int state in new[] {-1,0,1,2,3,5,6,7,8,9,10}) {
            Deny(() => ViewerLink.ValidateChild(7, true, none, 18, id => state));
            Deny(() => ViewerLink.ValidateChild(7, true, 18, 18, id => state));
        }
        uint restored = ViewerLink.ValidateChild(7, true, none, 18, disconnected);
        Check(restored == 18);
        Check(ViewerLink.ValidateChild(7, true, restored, 18, disconnected) == 18);
        Deny(() => ViewerLink.ValidateChild(7, true, restored, 19, null));
        Deny(() => ViewerLink.ValidateChild(7, true, restored, none, null));
        Deny(() => ViewerLink.ValidateChild(7, true, restored, 18,
                                         id => { throw new InvalidOperationException(); }));
        foreach (uint changed in new uint[] {19, none}) {
            Deny(() => new ViewerLink(restored).Observe(7, 7, changed, 2, false, false, 1));
            var v = new ViewerLink(restored);
            Check(!v.Observe(7, 7, 18, 2, false, false, 1));
            Check(v.Observe(7, 7, 18, 1, true, false, 2));
            Deny(() => v.Observe(7, 7, changed, 1, true, false, 3));
            Deny(() => v.Mode("setup"));
        }
    }

    static void SetupGuard()
    {
        var v = Connected();
        int attempts = 0, releases = 0;
        bool busy = true;
        string display = "hidden";
        Func<string, Action> acquire = name => {
            Check(name == @"Global\NowTime.Workspace.Input.18");
            ++attempts;
            if (busy) return null;
            return () => { ++releases; };
        };
        Action<string> apply = state => {
            if (state == "setup" || display == "setup") Check(v.Setting);
            display = state;
        };
        Check(v.Pulse(5, 5) == "pulse 1 5");
        Check(v.Display("setup", acquire, apply) == "busy");
        Check(!v.Setting && display == "hidden" && attempts == 1);
        Check(v.Display("show", acquire, apply) == "visible");
        Check(v.Display("setup", acquire, apply) == "busy");
        Check(!v.Setting && display == "visible" && attempts == 2);
        Check(v.Pulse(405, 405) == "pulse 2 405");
        busy = false;
        Check(v.Display("setup", acquire, apply) == "setup");
        Check(v.Display("setup", acquire, apply) == "setup");
        Check(v.Setting && attempts == 3 && releases == 0);
        Check(v.Display("watch", acquire, apply) == "visible");
        Check(!v.Setting && releases == 1);
        Check(v.Display("setup", acquire, apply) == "setup");
        Check(v.Display("hide", acquire, apply) == "hidden");
        Check(!v.Setting && releases == 2 && attempts == 4);
        Check(v.Display("setup", acquire, apply) == "setup");
        Deny(() => v.Display("watch", acquire, state => { throw new InvalidOperationException(); }));
        Check(v.Setting && releases == 2);
        v.Dispose();
        v.Dispose();
        Check(!v.Setting && releases == 3);
        Deny(() => v.Display("setup", acquire, apply));
    }

    public static void Run()
    {
        Check(Marshal.GetComSlotForMethodInfo(typeof(NoCredentialPrompt).GetMethod("Set")) == 63);
        Check(Marshal.GetComSlotForMethodInfo(typeof(NoCredentialPrompt).GetMethod("Get")) == 64);
        Recovery();
        SetupGuard();
        foreach (int reason in new[] {516, 1, 65535, 0, -1, 65536}) {
            var stopped = new ViewerLink();
            stopped.Mode("close");
            foreach (var v in new[] { new ViewerLink(), Connected(), stopped }) {
                bool report = !v.Ready && !v.Ended && reason > 0 && reason <= 65535;
                try {
                    v.Observe(7, 7, 18, 0, false, true, 100, reason);
                    Check(false);
                } catch (ConnectionFailed failure) {
                    Check(report && failure.Reason == reason);
                } catch (InvalidOperationException) {
                    Check(!report);
                }
                Check(v.Ended);
            }
        }
        var main = new Workspace.Entry { Id = 1, State = 0 };
        var system = new Workspace.Entry { Id = 0, State = 4 };
        Check(Workspace.Alone(1, new[] { system, main }));
        Check(!Workspace.Alone(1, new[] { system }));
        Check(!Workspace.Alone(1, new[] { main, main }));
        foreach (int state in new int[] {0,1,2,3,4,5,7,8,9}) {
            var extra = new Workspace.Entry { Id = 2, State = state };
            Check(!Workspace.Alone(1, new[] { system, main, extra }));
        }
        Check(Workspace.ChildResult(false, uint.MaxValue, 1168, () => true) == uint.MaxValue);
        Deny(() => Workspace.ChildResult(false, uint.MaxValue, 5, () => true));
        Deny(() => Workspace.ChildResult(false, 2, 1168, () => true));
        Deny(() => Workspace.ChildResult(false, uint.MaxValue, 1168, () => false));
        bool enabled = false;
        int changed = 0;
        Func<bool, bool> write = value => { ++changed; enabled = value; return true; };
        Workspace.Configure(false, () => enabled, write, () => true);
        Deny(() => Workspace.Configure(true, () => enabled, write, () => false));
        Check(!enabled && changed == 0);
        Workspace.Configure(true, () => enabled, write, () => true);
        Check(enabled && changed == 1);
        Deny(() => Workspace.Configure(false, () => enabled, value => true, () => true));
        Workspace.Configure(false, () => enabled, write, () => true);
        Check(!enabled && changed == 2);
        Deny(() => new ViewerLink().Pulse(1, 1));
        Deny(() => Connected().Pulse(1, 3001));
        var beats = Connected();
        Check(beats.Pulse(4294967295, 4294967300) == "pulse 1 4294967295");
        Check(beats.Pulse(4294967694, 4294967694) == null);
        Check(beats.Pulse(4294967695, 4294967695) == "pulse 2 4294967695");
        Check(beats.Pulse(4294968695, 4294968695) == "pulse 3 4294968695");
        Deny(() => beats.Pulse(4294971600, 4294971695));
        Deny(() => beats.Pulse(4294971696, 4294971696));
        Deny(() => beats.Mode("setup"));
        var backwards = Connected();
        backwards.Pulse(100, 100);
        Deny(() => backwards.Pulse(99, 99));
        var view = Connected();
        var input = new StringReader("show\nsetup\r\nwatch\nsetup\nhide\nsetup");
        foreach (var expected in new[] {"visible","setup","visible","setup","hidden","closed"})
            Check(view.Mode(ViewerLink.Read(input)) == expected);
        Deny(() => view.Mode("setup"));
        Deny(() => view.Pulse(1, 1));
        Deny(() => new ViewerLink().Mode("setup"));
        foreach (var text in new[] {"\n","setup \n","SETUP\n","show|setup\n","hide\rshow\n","close extra\n"})
            Deny(() => ViewerLink.Read(new StringReader(text)));
        Deny(() => new ViewerLink().Observe(7, 7, 18, 1, true, false, 30000));
        Deny(() => new ViewerLink().Observe(7, 7, 7, 1, true, false, 1));
        Deny(() => new ViewerLink().Observe(7, 7, 0, 1, true, false, 1));
        Deny(() => new ViewerLink().Observe(8, 7, 18, 1, true, false, 1));
        var moved = new ViewerLink();
        moved.Observe(7, 7, 18, 2, false, false, 20);
        Deny(() => moved.Observe(7, 7, 19, 1, true, false, 30));
        foreach (var state in new[] {0,2,3,-1}) {
            var stale = Connected();
            Deny(() => stale.Observe(7, 7, 18, state, true, false, 50));
            Deny(() => stale.Observe(7, 7, 18, 1, true, false, 60));
            Deny(() => stale.Mode("setup"));
            Deny(() => stale.Pulse(1, 1));
        }
        Deny(() => Connected().Observe(7, 7, ViewerLink.None, 1, true, false, 50));
        Deny(() => Connected().Observe(7, 7, 18, 1, true, true, 50));
        Deny(() => Connected().Observe(7, 7, 18, 1, false, false, 50));
        var settings = new Settings();
        var keys = new List<string>();
        ViewerLink.LocalOnly(keys.Add, k => keys.Contains(k));
        Check(String.Join(",", keys) == "IgnoreServerGeneratedMouseMoves,DisableTouchRemoting,ConnectToChildSession");
        foreach (string refused in keys) {
            Deny(() => ViewerLink.LocalOnly(k => {}, k => k != refused));
            Deny(() => ViewerLink.LocalOnly(k => {}, k => k == refused ? (object)1 : true));
        }
        ViewerLink.Isolate(settings, settings);
        foreach (string key in new[] {"GrabFocusOnConnect", "RedirectClipboard", "RedirectDrives", "RedirectPorts",
                 "RedirectPrinters", "RedirectSmartCards", "RedirectDevices", "RedirectPOSDevices",
                 "AudioCaptureRedirectionMode", "EnableAutoReconnect"}) {
            Check(false.Equals(settings.Flags[key]));
            var wrong = new Settings { Refuse = key };
            Deny(() => ViewerLink.Isolate(wrong, wrong));
        }
        Check(true.Equals(settings.Flags["EnableCredSspSupport"]));
        Check(true.Equals(settings.Flags["PublicMode"]));
        Check((int)settings.Flags["allowBackgroundInput"] == 0);
        Check((uint)settings.Flags["AudioRedirectionMode"] == 2);
        Check((int)settings.Flags["KeyboardHookMode"] == 0);
        Console.WriteLine("viewer checks passed");
    }
}
"""


@unittest.skipUnless(os.name == "nt", "仅 Windows 有本机 .NET Framework 查看器")
class ViewerTests(unittest.TestCase):
    """以真实 C# 协议和假的设置接口检查连接、撤销和输入保护。"""

    def test_link_and_redirect_guards(self):
        """主控退出、半条命令、登录未完成、改号和重定向回读不一致都不能进入交互。"""
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        temp = _ROOT / "build/tmp"
        temp.mkdir(parents=True, exist_ok=True)
        task = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _COMPILE],
            cwd=_ROOT, input=_PROBE.encode("ascii"), capture_output=True, timeout=35,
            env=dict(os.environ, TMP=str(temp), TEMP=str(temp)), creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(task.returncode, 0, task.stderr.decode(errors="replace"))
        self.assertEqual(task.stdout.strip(), b"viewer checks passed")
