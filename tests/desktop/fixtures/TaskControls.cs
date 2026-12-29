// 实机任务专用 WPF 窗口。只回读本窗口的控制状态，不操作系统输入设备。
using System;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;

internal sealed class TaskControls : Window
{
    private TabControl tabs;
    private TreeViewItem category;
    private Slider scale;
    private ListBox list;
    private ScrollViewer scroller;
    private double initialOffset;
    private int changes, writes, treeChanges;
    private CatalogPanel catalog;
    private AtlasPanel atlas;

    // 固定每组的占位尺寸，树展开时不移动滑块和标签。
    private TaskControls(string id)
    {
        Title = "NowTime 任务测试 " + id;
        ShowActivated = false;
        Left = 48;
        Top = 70;
        Width = 385;
        Height = 270;
        StackPanel panel = new StackPanel { Margin = new Thickness(14) };
        Content = panel;

        if (id == "ORDERS" || id == "CATALOG")
        {
            atlas = new AtlasPanel(id == "ORDERS");
            Activated += delegate { atlas.Activations++; };
            panel.Children.Add(atlas);
        }
        if (id == "EXPLORE")
        {
            Height = 360;
            catalog = new CatalogPanel();
            Activated += delegate { catalog.Activations++; };
            panel.Children.Add(catalog);
        }
        if (id == "WIN-05")
        {
            // 逻辑滚动以列表项计数，禁用水平滚动，避免像素与条目换算。
            list = new ListBox { Height = 184 };
            AutomationProperties.SetName(list, "分类");
            ScrollViewer.SetCanContentScroll(list, true);
            ScrollViewer.SetHorizontalScrollBarVisibility(list, ScrollBarVisibility.Disabled);
            ScrollViewer.SetVerticalScrollBarVisibility(list, ScrollBarVisibility.Visible);
            VirtualizingPanel.SetScrollUnit(list, ScrollUnit.Item);
            for (int i = 1; i <= 64; i++)
                list.Items.Add(new ListBoxItem { Content = "条目 " + i, Height = 24 });
            panel.Children.Add(list);
        }
        if (id == "WIN-06" || id == "TASK-01")
        {
            TreeView tree = new TreeView { Height = 72 };
            category = new TreeViewItem { Header = new Caption("分类"), IsExpanded = false };
            AutomationProperties.SetName(category, "分类");
            category.Items.Add(new TreeViewItem { Header = "子项" });
            tree.Items.Add(category);
            panel.Children.Add(tree);
        }
        if (id == "WIN-06" || id == "WIN-10")
        {
            panel.Children.Add(new Caption("缩放"));
            scale = new Slider { Minimum = 0, Maximum = 100, Value = 10, Height = 32 };
            AutomationProperties.SetName(scale, "缩放");
            panel.Children.Add(scale);
        }
        if (id == "WIN-02" || id == "WIN-06" || id == "WIN-07")
        {
            tabs = new TabControl { Height = 64 };
            foreach (string name in new[] { "编辑", "预览" })
            {
                TabItem tab = new TabItem { Header = new Caption(name), Content = name + "区域" };
                AutomationProperties.SetName(tab, name);
                tabs.Items.Add(tab);
            }
            tabs.SelectedIndex = 0;
            panel.Children.Add(tabs);
        }
        ContentRendered += Ready;
    }

    // 标题仅用于显示，UIA 的可操作控件独占目标名称。
    private sealed class Caption : TextBlock
    {
        public Caption(string text) { Text = text; }

        protected override AutomationPeer OnCreateAutomationPeer() { return null; }
    }

    // 取得列表模板实际使用的滚动容器，独立于被测 UIA 路径取证。
    private static ScrollViewer FindScroller(DependencyObject root)
    {
        if (root is ScrollViewer)
            return (ScrollViewer)root;
        for (int i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++)
        {
            ScrollViewer result = FindScroller(VisualTreeHelper.GetChild(root, i));
            if (result != null)
                return result;
        }
        return null;
    }

    // 首帧布局完成后再计数，初始选中和初始值均不计入操作。
    private void Ready(object sender, EventArgs args)
    {
        ContentRendered -= Ready;
        if (tabs != null)
            tabs.SelectionChanged += delegate { changes++; };
        if (category != null)
        {
            category.Expanded += delegate { treeChanges++; };
            category.Collapsed += delegate { treeChanges++; };
        }
        if (scale != null)
            scale.ValueChanged += delegate { writes++; };
        if (list != null)
        {
            scroller = FindScroller(list);
            if (scroller == null || scroller.ScrollableHeight < 2)
            {
                Close();
                return;
            }
            initialOffset = scroller.VerticalOffset;
        }
        long handle = new WindowInteropHelper(this).Handle.ToInt64();
        Thread reader = new Thread(() => Listen(handle)) { IsBackground = true };
        reader.Start();
    }

    // 在界面线程模拟一次手动选择或读取实际控件状态。只输出 ASCII 字段、布尔值和数值。
    private string ReadState(string command)
    {
        if (atlas != null && command == "read")
            return atlas.Read();
        if (catalog != null && command == "read")
            return catalog.Read();
        if (command == "preview" && tabs != null)
            tabs.SelectedIndex = 1;
        else if (command != "read")
            return "{\"error\":\"command\"}";
        UpdateLayout();
        return string.Format(CultureInfo.InvariantCulture,
            "{{\"preview\":{0},\"changes\":{1},\"expanded\":{2},\"scale\":{3}," +
            "\"writes\":{4},\"scroll\":{5},\"horizontal\":{6},\"treeChanges\":{7}}}",
            tabs != null && tabs.SelectedIndex == 1 ? "true" : "false", changes,
            category != null && category.IsExpanded ? "true" : "false",
            scale == null ? 0 : scale.Value, writes,
            scroller == null ? 0 : scroller.VerticalOffset - initialOffset,
            scroller == null ? 0 : scroller.HorizontalOffset, treeChanges);
    }

    // 管道阻塞时保持界面消息循环可用，父进程断开或请求关闭时只关闭自身。
    private void Listen(long handle)
    {
        try
        {
            UTF8Encoding utf8 = new UTF8Encoding(false);
            using (StreamReader input = new StreamReader(Console.OpenStandardInput(), utf8, false))
            using (StreamWriter output = new StreamWriter(Console.OpenStandardOutput(), utf8))
            {
                output.AutoFlush = true;
                output.WriteLine(handle.ToString(CultureInfo.InvariantCulture));
                string line;
                while ((line = input.ReadLine()) != null && line != "close")
                    output.WriteLine(Dispatcher.Invoke(new Func<string>(() => ReadState(line))));
            }
        }
        catch (IOException) { }
        catch (OperationCanceledException) { }
        finally
        {
            if (!Dispatcher.HasShutdownStarted)
                Dispatcher.BeginInvoke(new Action(Close));
        }
    }

    // 只接受用例库约定的固定编号，不接收外部控件或脚本。
    [STAThread]
    private static int Main(string[] args)
    {
        string[] cases = { "WIN-02", "WIN-05", "WIN-06", "WIN-07", "WIN-10", "TASK-01", "EXPLORE", "ORDERS", "CATALOG" };
        if (args.Length != 1 || Array.IndexOf(cases, args[0]) < 0)
            return 2;
        return new Application().Run(new TaskControls(args[0]));
    }
}
