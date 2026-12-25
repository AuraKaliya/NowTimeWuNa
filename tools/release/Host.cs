// 桌面入口和安装入口共用启动、参数转义与错误处理。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class Host {
    static readonly string Here = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);

    // 通过 Windows 命令行传递一个参数，保留引号和路径末尾的反斜线。
    static string Quote(string value) {
        var output = new StringBuilder("\"");
        int count = 0;
        foreach (char ch in value) {
            if (ch == '\\') { count++; continue; }
            output.Append('\\', ch == '"' ? 2 * count + 1 : count);
            output.Append(ch);
            count = 0;
        }
        return output.Append('\\', 2 * count).Append('"').ToString();
    }

    // 仅从本次选中的私有解释器运行，等待真实进程退出。
    static int Run(string python, string script, string[] options) {
        string args = "-I -B -X utf8 " + Quote(script) + " " + String.Join(" ", options.Select(Quote));
        var start = new ProcessStartInfo(python, args) {
            UseShellExecute = false, CreateNoWindow = true,
            WorkingDirectory = Path.GetDirectoryName(script)
        };
        start.EnvironmentVariables.Remove("PYTHONHOME");
        start.EnvironmentVariables.Remove("PYTHONPATH");
        start.EnvironmentVariables.Remove("QT_PLUGIN_PATH");
        start.EnvironmentVariables.Remove("QML2_IMPORT_PATH");
        start.EnvironmentVariables["PATH"] = Path.GetDirectoryName(python) + ";" +
            Environment.SystemDirectory + ";" + Environment.GetEnvironmentVariable("SystemRoot");
        using (var process = Process.Start(start)) {
            process.WaitForExit();
            return process.ExitCode;
        }
    }

    // 读取原子切换的安装组合，不搜索工作区或其他 Python。
    static Dictionary<string, object> Read(string root) {
        var json = new JavaScriptSerializer();
        return json.Deserialize<Dictionary<string, object>>(File.ReadAllText(Path.Combine(root, "active.json")));
    }

    // 在独立临时目录释放维护环境，确保退出后即使主运行库损坏仍能修复。
    static int Setup(string[] args) {
        string temp = Path.Combine(Path.GetTempPath(), "NowTime-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);
        try {
            var me = Assembly.GetExecutingAssembly();
            using (var stream = me.GetManifestResourceStream("kit.zip"))
            using (var kit = new ZipArchive(stream, ZipArchiveMode.Read))
                kit.ExtractToDirectory(temp);
            foreach (string name in new [] { "installer.py", "catalog.json" }) {
                using (var source = me.GetManifestResourceStream(name))
                using (var dest = File.Create(Path.Combine(temp, name))) source.CopyTo(dest);
            }
            return Run(Path.Combine(temp, "python.exe"), Path.Combine(temp, "installer.py"),
                       new [] { me.Location }.Concat(args).ToArray());
        } finally {
            try { Directory.Delete(temp, true); } catch (IOException) { }
        }
    }

    // 让用户选择当前安装、组件与维护操作。命令行和界面使用同一份维护引擎。
    static int Wizard() {
        Application.EnableVisualStyles();
        using (var form = new Form()) {
            form.Text = "NowTime  " + Application.ProductVersion + "  ·  本机验收";
            form.Width = 650; form.Height = 505; form.StartPosition = FormStartPosition.CenterScreen;
            form.FormBorderStyle = FormBorderStyle.FixedDialog; form.MaximizeBox = false;
            var paths = new List<TextBox>();
            var defaults = new [] { Path.Combine(Local, "Programs", "NowTime"), Path.Combine(Local, "NowTime", "Models"),
                                    Path.Combine(Local, "NowTime", "Libraries"), Path.Combine(Local, "NowTime", "User") };
            string[] labels = { "程序目录", "模型目录", "运行库目录", "用户数据" };
            for (int i = 0; i < 4; i++) {
                int y = 24 + 51*i;
                var box = new TextBox { Left=110, Top=y, Width=412, Text=defaults[i] };
                var pick = new Button { Left=530, Top=y-2, Width=78, Text="浏览…" };
                pick.Click += delegate {
                    using (var d = new FolderBrowserDialog()) {
                        d.SelectedPath=box.Text;
                        if (d.ShowDialog()==DialogResult.OK) box.Text=d.SelectedPath;
                    }
                };
                form.Controls.Add(new Label { Left=20, Top=y+4, Width=88, Text=labels[i] });
                form.Controls.Add(box); form.Controls.Add(pick); paths.Add(box);
            }
            var ocr = new CheckBox { Left=112, Top=228, Width=160, Text="本机识字（GPU）" };
            var vision = new CheckBox { Left=300, Top=228, Width=180, Text="本机视觉（GPU）" };
            form.Controls.Add(ocr); form.Controls.Add(vision);
            Action load = delegate {
                try {
                    if (!File.Exists(Path.Combine(paths[0].Text,"active.json"))) return;
                    var state = Read(paths[0].Text);
                    paths[1].Text=(string)state["models"]; paths[2].Text=(string)state["libraries"];
                    paths[3].Text=(string)state["data"];
                    var features = ((System.Collections.IEnumerable)((Dictionary<string,object>)state["current"])["features"]).Cast<object>();
                    ocr.Checked=features.Contains("ocr"); vision.Checked=features.Contains("vision");
                    paths[1].ReadOnly=paths[2].ReadOnly=paths[3].ReadOnly=true;
                } catch (Exception) { MessageBox.Show("安装记录不可读，请检查所选程序目录。"); }
            };
            paths[0].TextChanged += delegate { load(); }; load();
            var mode = new ComboBox { Left=110, Top=272, Width=290, DropDownStyle=ComboBoxStyle.DropDownList };
            mode.Items.AddRange(new [] {"安装、升级或更改组件", "检查已安装文件", "修复", "回退上一组合", "卸载并保留个人数据"});
            mode.SelectedIndex=0; form.Controls.Add(mode);
            form.Controls.Add(new Label { Left=20, Top=320, Width=586, Height=52,
                Text="基础语音随安装包提供。可选组件从相邻的 components 文件夹读取。更改选择后请先退出 NowTime，卸载保留个人设置与外部文件。" });
            form.Controls.Add(new Button { Left=432, Top=386, Width=85, Text="继续", DialogResult=DialogResult.OK });
            form.Controls.Add(new Button { Left=524, Top=386, Width=85, Text="取消", DialogResult=DialogResult.Cancel });
            if (form.ShowDialog()!=DialogResult.OK) return 0;
            string action = new [] {"install","verify","repair","rollback","uninstall"}[mode.SelectedIndex];
            if (action=="uninstall" && MessageBox.Show("卸载此处的 NowTime？个人设置将保留。","NowTime",
                MessageBoxButtons.YesNo)!=DialogResult.Yes) return 0;
            string report = Path.Combine(Path.GetTempPath(),"NowTime-" + Guid.NewGuid().ToString("N") + ".json");
            int rc = Maintain(new [] {action, "--root", paths[0].Text, "--models", paths[1].Text, "--libraries",
                paths[2].Text, "--data", paths[3].Text, "--features", "base"+(ocr.Checked?",ocr":"")+
                (vision.Checked?",vision":""), "--report", report});
            string note = "维护失败，请检查目录、运行中的实例和组件介质。";
            if (File.Exists(report)) {
                note=(string)new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(report))["message"];
                File.Delete(report);
            }
            MessageBox.Show(note,"NowTime"); return rc;
        }
    }

    // 在等待安装进程实际退出期间保持向导可响应，避免重复提交。
    static int Maintain(string[] args) {
        using (var progress = new Form()) {
            progress.Text = "NowTime";
            progress.Width=448; progress.Height=165; progress.StartPosition=FormStartPosition.CenterScreen;
            progress.ControlBox=false; progress.FormBorderStyle=FormBorderStyle.FixedDialog;
            progress.Controls.Add(new Label { Left=26, Top=20, Width=380, Height=40,
                Text="正在核对文件和运行环境，请保留安装介质。完成后将显示结果。" });
            progress.Controls.Add(new ProgressBar { Left=26, Top=72, Width=370,
                Height=12, Style=ProgressBarStyle.Marquee });
            int code=20;
            progress.Shown += delegate {
                var job = new System.ComponentModel.BackgroundWorker();
                job.DoWork += delegate { code=Setup(args); };
                job.RunWorkerCompleted += delegate { progress.Close(); job.Dispose(); };
                job.RunWorkerAsync();
            };
            progress.ShowDialog();
            return code;
        }
    }

    // 程序持有共享读锁直至退出，安装程序要求独占访问该文件。
    [STAThread]
    static int Main(string[] args) {
        try {
#if SETUP
            return args.Length == 0 ? Wizard() : Setup(args);
#else
            using (var lease = File.Open(Path.Combine(Here, "running.lock"), FileMode.Open, FileAccess.Read, FileShare.Read)) {
                var state = (Dictionary<string,object>)Read(Here)["current"];
                return Run(Path.Combine((string)state["main"], "pythonw.exe"),
                           Path.Combine((string)state["app"], "entry.py"), args);
            }
#endif
        } catch (Exception ex) {
            if (args.Length==0) MessageBox.Show("请退出正在运行的版本并检查或修复安装。 " + ex.GetType().Name, "NowTime");
            return 20;
        }
    }
}
