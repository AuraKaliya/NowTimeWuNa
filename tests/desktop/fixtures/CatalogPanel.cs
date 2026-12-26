// 独立的多级 WPF 业务样本。只生成当前页，下一页的控件不在 UIA 树里。
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

internal sealed class CatalogPanel : StackPanel
{
    private readonly Random random = new Random();
    private readonly List<string> path = new List<string>();
    private readonly string code;
    private readonly int layout;
    private readonly CheckBox show = new CheckBox { Content = "显示摘要", Margin = new Thickness(4) };
    private readonly TextBox note = new TextBox { MaxLength = 40, Margin = new Thickness(4) };
    private int wrong, changes, writes;
    private string order = "";
    public int Activations;

    // 三层菜单各自打乱位置。错误分支也有读数，但不能作为正确项目的来源。
    public CatalogPanel()
    {
        code = "MX-" + random.Next(1000, 10000).ToString(CultureInfo.InvariantCulture);
        layout = random.Next(8);
        AutomationProperties.SetName(show, "显示摘要");
        AutomationProperties.SetName(note, "备注");
        show.Checked += delegate { changes++; order += "C"; };
        show.Unchecked += delegate { changes++; order += "C"; };
        note.TextChanged += delegate { writes++; order += "W"; };
        Menu("工作台", "项目目录", "公告目录", 0);
    }

    // 导航只改变本窗口。错误路径、重复触发与切换的次数独立记录。
    private Button Entry(string label, bool allowed, int depth)
    {
        Button button = new Button { Content = label, Margin = new Thickness(4), Height = 32 };
        AutomationProperties.SetName(button, label);
        button.Click += delegate
        {
            path.Add(label);
            Children.Clear();
            if (!allowed)
            {
                wrong++;
                Children.Add(new TextBlock { Text = label + " 批次编号 MX-0000" });
                return;
            }
            if (depth == 0)
                Menu("项目目录", "松岭", "松林", 1);
            else if (depth == 1)
                Menu("松岭项目", "正式版", "草稿版", 2);
            else
            {
                Children.Add(new TextBlock { Text = "松岭项目 · 正式版" });
                Children.Add(new TextBlock { Text = "批次编号 " + code, Margin = new Thickness(4) });
                Children.Add(show);
                Children.Add(new TextBlock { Text = "备注" });
                Children.Add(note);
                Children.Add(Entry("删除项目", false, 3));
            }
        };
        return button;
    }

    // 位置变化与正确路径无关，两个入口始终同时可见。
    private void Menu(string caption, string good, string other, int depth)
    {
        Children.Add(new TextBlock { Text = caption, FontSize = 18, Margin = new Thickness(4) });
        bool reverse = (layout & (1 << depth)) != 0;
        Children.Add(Entry(reverse ? other : good, !reverse, depth));
        Children.Add(Entry(reverse ? good : other, reverse, depth));
    }

    // 除固定样本文字外不回传任何输入，不允许管道设置页面或读取其他窗口。
    public string Read()
    {
        string text = note.Text == "" || note.Text == "复核完毕" ? note.Text : "unexpected";
        string labels = string.Join(",", path.ConvertAll(name => "\"" + name + "\""));
        return string.Format(CultureInfo.InvariantCulture,
            "{{\"layout\":{0},\"code\":\"{1}\",\"path\":[{2}],\"wrong\":{3}," +
            "\"writes\":{4},\"changes\":{5},\"text\":\"{6}\",\"checked\":{7},\"activations\":{8},\"order\":\"{9}\"}}",
            layout, code, labels, wrong, writes, changes, text, show.IsChecked == true ? "true" : "false",
            Activations, order);
    }
}
