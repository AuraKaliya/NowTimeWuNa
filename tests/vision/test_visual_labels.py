"""局部标签冲突、识字隔离和让出测试。全程使用合成帧与本机识字替身。"""

from base64 import b64decode
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import visual_labels as labels
from nowtime.adapters.vision.visual_regions import Target
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import DesktopError, Takeover


class LocalLabels(TestCase):
    """识字只能否决，不能向真实服务、屏幕或输入执行器传播内容。"""

    def setUp(self):
        """替换 Worker 构造，防止加载 GPU 组件。"""
        self.image = Image.new("RGB", (1000, 800), "#303030")
        self.goal = Goal("find", "导出入口", "located")
        self.grant = Mock()
        self.grant.wait.return_value = False
        self.grant.options.source.vision = self.grant.options.visual_explore = True
        self.available = self.enterContext(patch.object(labels.gpu_ocr, "available", return_value=True))
        self.reader = self.enterContext(patch.object(labels.gpu_ocr, "Worker"))
        self.worker = self.reader.return_value
        self.worker.failed = False
        self.worker.wait_closed.return_value = True
        self.menu = Target("menu", "view", (120, 16, 166, 34))
        self.lines = [("File", (15, 14, 60, 36)), ("View", (119, 12, 167, 38))]

    def run_check(self, target, lines):
        """将合成测试图上的标签转换为局部识字协议。"""
        l, t, r, b = labels._region(self.image, target)
        items = []
        for text, box, *scores in lines:
            coords = tuple(round(1000*(p-start)/(end-start))
                           for p, start, end in zip(box, (l,t,l,t), (r,b,r,b)))
            items.append(labels.gpu_ocr.Line(text, coords, scores[0] if scores else .98))
        self.worker.reading.return_value = labels.gpu_ocr.Reading(tuple(items)) if items else None
        return labels.check(self.image, target, self.goal, self.grant)

    def test_header_and_crop(self):
        """顶栏菜单兼容中英文，识字过程中仅发送裁切图，没有标题或其它窗口内容。"""
        self.assertIsNone(self.run_check(self.menu, self.lines))
        self.worker.close.assert_called_once()
        self.worker.wait_closed.assert_called_once()
        frame = self.worker.submit.call_args.args[0]
        self.assertIsNone(frame.snapshot)
        self.assertEqual((frame.title, frame.text), ("", ""))
        with Image.open(BytesIO(b64decode(frame.image))) as image:
            self.assertEqual(image.size, (466,74))
        self.run_check(self.menu, [self.lines[0], ("视图(&V)", self.lines[1][1])])

    def test_wrong_menu(self):
        """导出按钮即使被模型误当成查看菜单，局部文字也不能通行。"""
        for lines in (self.lines[1:], [self.lines[0], ("Export", self.lines[1][1])],
                      [self.lines[0], (*self.lines[1], .85)], [*self.lines, ("View", (211,15,249,36))]):
            with self.subTest(lines=lines), self.assertRaises(DesktopError):
                self.run_check(self.menu, lines)
        self.reader.reset_mock()
        target = Target("menu", "view", (215, 599, 266, 624))
        with self.assertRaises(DesktopError):
            labels.check(self.image, target, self.goal, self.grant)
        self.reader.assert_not_called()

    def test_tab_and_panel(self):
        """导航页标签和用户明确要求的面板名称分别核对。"""
        box = (650, 190, 726, 218)
        self.goal = Goal("panel", "图层", "visible")
        for target in (Target("panel", "goal", box), Target("tab", "layers", box)):
            self.run_check(target, [("Layers", box)])
            for bad in ("图层设置", "删除图层", "工具"):
                with self.assertRaises(DesktopError):
                    self.run_check(target, [(bad, box)])

    def test_unseen_label(self):
        """陌生名称仍须符合当前导航条的结构，不能把孤立的文字按钮当成面板。"""
        target = Target("menu", "peer", self.menu.box)
        rows = [self.lines[0], ("纹理", self.menu.box), ("Edit", (184,14,220,36))]
        self.run_check(target, rows)
        with self.assertRaises(DesktopError):
            self.run_check(target, rows[1:])
        self.goal = Goal("panel", "雾化曲线", "visible")
        panel = Target("panel", "goal", self.menu.box)
        rows = [("历史", (16,14,55,36)), ("雾化曲线", self.menu.box), ("属性", (190,14,220,36))]
        self.run_check(panel, rows)
        with self.assertRaises(DesktopError):
            self.run_check(panel, rows[1:2])

    def test_layer(self):
        """拒绝错误行、重名、没有同列图标、纯水平分隔线或图标上覆盖文字。"""
        self.goal = Goal("layer", "草稿", "hidden")
        eye = Target("layer", "goal", (740, 370, 760, 384))
        draft = ("草稿", (805,365,860,389))
        background = ("背景", (805,405,860,429))
        draw = ImageDraw.Draw(self.image)
        draw.ellipse((740,370,759,383), outline="white", width=2)
        draw.ellipse((747,374,752,379), fill="white")
        draw.line((738,417,764,417), fill="white")
        with self.assertRaises(DesktopError):
            self.run_check(eye, [draft, background])
        draw.ellipse((740,410,759,423), outline="white", width=2)
        self.run_check(eye, [draft, background])
        for lines in ([draft], [draft, ("草稿", background[1])], [("草稿一", draft[1]), background],
                      [("草稿", (804,390,852,404)), background], [draft, background, ("关闭", eye.box)]):
            with self.subTest(lines=lines), self.assertRaises(DesktopError):
                self.run_check(eye, lines)

        draw.rectangle((739,369,760,384), fill="#303030")
        draw.line((740,370,759,383), fill="white", width=2)
        draw.line((740,383,759,370), fill="white", width=2)
        with self.assertRaises(DesktopError):
            self.run_check(eye, [draft, background])

    def test_scroll(self):
        """滚动前至少三行纵向排列，含危险文字或纯数字控件时放弃。"""
        target = Target("scroll_down", "list", (710,300,880,590))
        rows = [(text, (740,y,816,y+20)) for text, y in (("工具",360), ("预览",440), ("颜色",490))]
        self.run_check(target, rows)
        # 框内左侧有列表不代表框中心的滚轮会到达列表。
        with self.assertRaises(DesktopError):
            self.run_check(Target("scroll_down", "list", (15,200,820,520)),
                           [(text,(38,y,88,y+20)) for text,y in (("工具",280),("预览",340),("颜色",420))])
        for lines in (rows[:2], rows[:2]+[("删除", rows[2][1])], rows[:2]+[("56%", rows[2][1])],
                      rows[:2]+[("颜色", (856,490,912,510))], rows+[("Export", (740,550,820,580))]):
            with self.assertRaises(DesktopError):
                self.run_check(target, lines)

    def test_free_layer_box_cannot_choose_between_two_columns(self):
        """即使自由框选只提交一列，整行另一列的眼睛仍应否决点击。"""
        self.goal = Goal("layer", "草稿一", "hidden")
        draw = ImageDraw.Draw(self.image)
        lines = [("草稿一", (805,365,860,389)), ("背景", (805,405,860,429))]
        for x in (700, 740):
            for y in (370, 410):
                draw.ellipse((x, y, x+19, y+13), outline="white", width=2)
                draw.ellipse((x+7, y+4, x+12, y+9), fill="white")
        for x in (700, 740):
            with self.assertRaises(DesktopError):
                self.run_check(Target("layer", "goal", (x, 370, x+20, 384)), lines)

    def test_free_layer_retry_cannot_replace_full_column(self):
        """局部补读只补足同排后缀，不能推翻整列读到的名称、低分同名或禁用证据。"""
        self.goal = Goal("layer", "草稿一", "hidden")
        draw = ImageDraw.Draw(self.image)
        for y in (370, 410):
            draw.ellipse((740, y, 759, y+13), outline="white", width=2)
            draw.ellipse((747, y+4, 752, y+9), fill="white")
        eye = Target("layer", "goal", (740, 370, 760, 384))
        row = (805, 365, 860, 389)
        peer = ("背景", (805,405,860,429), .99)
        full = [("草稿", row, .99), peer]
        local = [("草稿一", row, .99), peer]
        with patch.object(labels, "_read", side_effect=[full, local]):
            labels.check(self.image, eye, self.goal, self.grant)
        for old in ([("边框", row, .99), peer], [("草稿一二", row, .99), peer],
                    [("草稿一", row, .71), peer], full+[("禁用", (865,365,920,389), .99)],
                    [("草稿一", peer[1], .98), full[0]]):
            with self.subTest(old=old), patch.object(labels, "_read", side_effect=[old, local]):
                with self.assertRaises(DesktopError):
                    labels.check(self.image, eye, self.goal, self.grant)

    def test_stop_and_errors(self):
        """接管、中止、超时、识字器失败或未退出时不留下许可。"""
        self.grant.check.side_effect = [None, None, Takeover("接管")]
        with self.assertRaises(Takeover):
            self.run_check(self.menu, self.lines)
        self.worker.close.assert_called_once()
        self.worker.wait_closed.assert_called_once()
        self.grant.check.side_effect = None
        self.grant.wait.return_value = True
        with self.assertRaises(DesktopError):
            self.run_check(self.menu, [])
        with patch.object(labels.visual_text, "monotonic", side_effect=[1,1,12]), self.assertRaises(DesktopError):
            self.run_check(self.menu, [])
        self.worker.failed = True
        with self.assertRaises(DesktopError):
            self.run_check(self.menu, self.lines)
        self.worker.failed = False
        self.worker.wait_closed.return_value = False
        with self.assertRaises(DesktopError):
            self.run_check(self.menu, self.lines)
        self.assertEqual(self.worker.close.call_count, 5)
        self.assertEqual(self.worker.wait_closed.call_count, 5)

    def test_missing_or_revoked(self):
        """没有授权或没有安装组件时不启动子进程。"""
        self.grant.options.source.vision = False
        with self.assertRaises(DesktopError):
            self.run_check(self.menu, self.lines)
        self.grant.options.source.vision = True
        self.available.return_value = False
        with self.assertRaises(DesktopError):
            self.run_check(self.menu, self.lines)
        self.assertIsNone(labels.check(self.image, Target("find","goal",self.menu.box), self.goal, self.grant))
        self.reader.assert_not_called()
