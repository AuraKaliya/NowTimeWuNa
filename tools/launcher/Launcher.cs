using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("NowTime")]
[assembly: AssemblyDescription("NowTime 桌面伙伴")]
[assembly: AssemblyProduct("NowTime")]
// 版本信息由 build_launcher.ps1 根据 VERSION 生成。

internal static class Launcher
{
    private static int Repair()
    {
        MessageBox.Show(
            "NowTime 未能启动。请在项目文件夹打开 PowerShell，执行下面的命令修复环境，再双击 NowTime.exe。\n\n" +
            "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\\Setup.ps1",
            "NowTime", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        return 1;
    }

    [STAThread]
    private static int Main()
    {
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string venv = Path.Combine(root, @"build\venv");
            string python = Path.Combine(venv, @"Scripts\pythonw.exe");
            string temp = Path.Combine(root, @"build\tmp");
            if (!File.Exists(python) || !File.Exists(Path.Combine(root, @"nowtime\__main__.py")))
                return Repair();

            Directory.CreateDirectory(temp);
            Directory.SetCurrentDirectory(root);
            var start = new ProcessStartInfo(python, "-X utf8 -m nowtime");
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            var environment = start.EnvironmentVariables;
            environment["TEMP"] = environment["TMP"] = temp;
            environment["VIRTUAL_ENV"] = venv;
            environment["PYTHONNOUSERSITE"] = "1";
            environment.Remove("PYTHONHOME");
            environment.Remove("PYTHONPATH");
            environment.Remove("QT_PLUGIN_PATH");
            environment.Remove("QT_QPA_PLATFORM_PLUGIN_PATH");

            using (Process child = Process.Start(start))
            {
                if (child == null || (child.WaitForExit(4000) && child.ExitCode != 0))
                    return Repair();
            }
            return 0;
        }
        catch (Exception)
        {
            // Startup details and inherited environment variables must not leak into dialogs.
            return Repair();
        }
    }
}

