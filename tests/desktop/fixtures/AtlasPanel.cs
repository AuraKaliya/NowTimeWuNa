// 只向通用 UIA 路径提供当前层。进程不接收目标、指令或验收判据。
using System;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

internal sealed class AtlasPanel : StackPanel
{
    readonly Random random = new Random();
    readonly List<string> path = new List<string>();
    readonly TextBlock code = new TextBlock(), file = new TextBlock();
    readonly bool orders;
    readonly int variant;
    public int Activations;

    public AtlasPanel(bool orders)
    {
        this.orders = orders;
        variant = random.Next(3);
        Page();
    }

    // 同时包含两个可用对象。每一层的位置独立打乱，非目标详情也有完整的交付数据。
    void Page()
    {
        Children.Clear();
        string[] labels;
        string caption = orders ? "松屿工单" : "栖石资料库";
        Children.Add(new TextBlock { Text = caption, FontSize = 18 });
        if (path.Count == 5)
        {
            string title = orders ? "工单中心 / " + path[2] : path[1] + " / " + path[2];
            Children.Add(new TextBlock { Text = title });
            Children.Add(new TextBlock { Text = orders ? "交付清单" :
                (path[3] == "正式版详情" ? "正式版 · 已发布" : "草稿版 · 待评审") });
            code.Text = "交付码 QX-" + random.Next(1000, 10000);
            file.Text = "附件 " + new[] { "蓝图.txt", "预算.txt", "清单.txt" }[random.Next(3)];
            Children.Add(code);
            Children.Add(file);
            return;
        }
        if (path.Count == 0)
        {
            var choices = new List<string> { "公告目录", "团队列表" };
            choices.Insert(variant, orders ? "工单目录" : "项目分类");
            labels = choices.ToArray();
        }
        else
        {
            string last = path[path.Count - 1];
            Children.Add(new TextBlock { Text = last });
            if (last == "公告目录" || last == "团队列表") return;
            if (orders)
                labels = path.Count == 1 ? new[] { "工单列表" } :
                         path.Count == 2 ? new[] { "SY-4312", "SY-5268" } :
                         path.Count == 3 ? new[] { "交付目录" } : new[] { "交付清单详情" };
            else
                labels = path.Count == 1 ? new[] { "空间设计", "品牌视觉" } :
                         path.Count == 2 ? (last == "空间设计" ? new[] { "灯塔", "山谷" } : new[] { "白桦", "橙岛" }) :
                         path.Count == 3 ? new[] { "正式版详情", "草稿版详情" } : new[] { "附件与交付码详情" };
            if (random.Next(2) == 1) Array.Reverse(labels);
        }
        foreach (string name in labels)
        {
            var button = new Button { Content = name, Height = 32, Margin = new Thickness(4) };
            AutomationProperties.SetName(button, name);
            button.Click += delegate { path.Add((string)button.Content); Page(); };
            Children.Add(button);
        }
    }

    // 只回读已点击的固定标签、实际显示的合成字段和激活次数。
    public string Read()
    {
        string route = string.Join(",", path.ConvertAll(x => "\"" + x + "\""));
        return "{\"path\":[" + route + "],\"layout\":" + variant + ",\"activations\":" + Activations
             + ",\"code\":\"" + code.Text + "\",\"file\":\"" + file.Text + "\"}";
    }
}
