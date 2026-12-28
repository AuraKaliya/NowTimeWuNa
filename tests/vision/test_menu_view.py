"""受限的菜单寻找。只使用合成笔画和内存识字替身，无桌面、GPU 或网络调用。"""

from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import menu_view as menu, visual_labels as labels
from nowtime.adapters.vision.ocr.coverage import Labels
from nowtime.adapters.vision.visual_regions import Target, center
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import DesktopError, Takeover


class MenuView(TestCase):
    """查找不能触发导出，单个文件入口需要独立的几何和标签证据。"""

    def setUp(self):
        """每次测试都替换 GPU 访问，授权可以在第二次识字时撤销。"""
        self.goal = Goal("find", "导出入口", "located")
        self.grant = Mock()
        self.grant.options.visual_explore = self.grant.options.source.vision = True
        self.available = self.enterContext(patch.object(labels.gpu_ocr, "available", return_value=True))
        self.read = self.enterContext(patch.object(labels.visual_text, "read"))
        self.image = Image.new("RGB", (620, 360), "#20242c")
        self.file = (190, 10, 244, 32)
        self.entry = (197, 58, 249, 80)
        self.header = ("文件ν", self.file, .82)
        self.export = ("导出...", self.entry, .95)
        self.quick = ("立即导出", (197, 104, 267, 126), 1.)
        self.clean = ("文件", (193, 12, 227, 30), .99)

    def draw(self, box, suffix):
        """构造双字符笔画及不同的尾部标志，不使用实际字体或菜单内容。"""
        draw = ImageDraw.Draw(self.image)
        x, y = box[:2]
        for a in (x+4, x+20):
            draw.rectangle((a, y+3, a+14, y+18), outline="white", width=2)
        if suffix == "down":
            draw.line((x+43, y+8, x+47, y+13, x+51, y+8), "white")
        if suffix == "up":
            draw.line((x+43, y+13, x+47, y+8, x+51, y+13), "white")
        if suffix == "dots":
            for a in (x+38, x+43, x+48):
                draw.rectangle((a, y+15, a+1, y+16), fill="white")

    def propose(self, *reads):
        """分别提供菜单区和裁掉下拉标记的标签识字结果。"""
        self.read.side_effect = reads
        return menu.proposal(self.image, self.goal, self.grant)

    def test_single_file_needs_independent_label(self):
        """合并识别的尾字不能直接授权。缩小区域不含下拉符号，真正提交前仍须重验。"""
        self.draw(self.file, "down")
        target = self.propose([self.header], [self.clean])
        self.assertEqual((target.role, target.key), ("menu", "file"))
        self.assertTrue(194 <= center(target.box)[0] < 225)
        detail = self.read.call_args.args[1]
        self.assertLess(detail[2], self.file[0]+43)
        self.read.side_effect = [[self.header], [self.clean]]
        labels.check(self.image, target, self.goal, self.grant)
        for wrong in (("文件", self.clean[1], .85), ("导出", self.clean[1], 1.), ("文件", self.entry, 1.)):
            self.assertIsNone(self.propose([self.header], [wrong]))
            self.read.side_effect = [[self.header], [wrong]]
            with self.assertRaises(DesktopError):
                labels.check(self.image, target, self.goal, self.grant)

    def test_no_arrow_or_ambiguous_header(self):
        """没有下拉标志、方向相反、同名、非顶栏或多菜单低分时均不能误提名。"""
        self.draw(self.file, "")
        self.assertIsNone(self.propose([self.header]))
        self.draw(self.file, "up")
        self.assertIsNone(self.propose([self.header]))
        self.image.paste("#20242c", self.file)
        self.draw(self.file, "down")
        for lines in ([self.header, ("文件", (300, 10, 340, 32), .98)],
                      [self.header, ("编辑", (300, 10, 340, 32), .98)],
                      [("文件", (200, 100, 244, 124), .99)], [("文件夹", self.file, 1.)],
                      [("文件ν", self.file, .72)], [self.header, ("确定", (191, 10, 225, 32), .98)]):
            with self.subTest(lines=lines):
                self.assertIsNone(self.propose(lines))
        self.assertEqual(self.propose([("文件", self.file, .99), ("编辑", (300, 10, 340, 32), .98)]).key, "file")

    def test_only_export_with_ellipsis_is_located(self):
        """打开后优先标注普通导出，立即导出、分拆的快速指令和低分候选均不返回。"""
        self.draw(self.entry, "dots")
        for text in ("导出…", "导出...", "导出"):
            self.assertEqual(self.propose([self.header, (text, self.entry, .98), self.quick]),
                             Target("find", "goal", self.entry))
        for lines in ([self.header, self.quick], [self.export, ("立即", (157, 58, 195, 80), 1.)],
                      [self.export, ("立即导出", self.entry, 1.)],
                      [self.export, ("导出…", self.quick[1], .98)], [("确认导出", self.entry, 1.)],
                      [("导出...", self.entry, .82)], [("导出设置", self.entry, .99)]):
            with self.subTest(lines=lines):
                self.assertIsNone(self.propose(lines))
        self.image.paste("#20242c", self.entry)
        self.draw(self.entry, "")
        self.assertIsNone(self.propose([self.export]))

    def test_mixed_dots_need_clean_label(self):
        """低分混合标点只可通过独立正文复读补足，必须保留三点笔画。"""
        self.draw(self.entry, "dots")
        lines = [self.header, ("导出.…", self.entry, .82), self.quick]
        self.assertEqual(self.propose(lines, [("导出", self.entry, .99)]).role, "find")
        for second in ([], [("导出", self.entry, .82)], [("立即导出", self.entry, 1.)]):
            self.assertIsNone(self.propose(lines, second))
        partial = Labels([("导出", self.entry, .99)], [self.entry], self.entry)
        with self.assertRaisesRegex(DesktopError, "无法辨认"):
            self.propose(lines, partial)

    def test_long_menu_reaches_bottom(self):
        """对长下拉菜单检查完整窗口，图标位置和颜色主题不固定。"""
        box = (335, 282, 387, 304)
        self.draw(box, "dots")
        self.image = self.image.point(lambda v: 255-v)
        self.assertEqual(self.propose([self.header, ("Export…", box, .96)]), Target("find", "goal", box))
        self.assertEqual(self.read.call_args.args[1], (0, 0, *self.image.size))
        self.assertIsNone(self.propose([self.export, ("Export…", box, .96)]))

    def test_scope_and_takeover(self):
        """仅在定稿查找导出并持有当前图像授权时读标签。补看发生接管须向上传递。"""
        for goal in (Goal("find", "立即导出", "located"), Goal("find", "颜色", "located"),
                     Goal("tool", "导出", "selected")):
            self.assertIsNone(menu.proposal(self.image, goal, self.grant))
        self.available.return_value = False
        self.assertIsNone(self.propose())
        self.available.return_value = True
        self.grant.options.source.vision = False
        with self.assertRaises(DesktopError):
            self.propose()
        self.read.assert_not_called()
        self.grant.options.source.vision = True
        self.draw(self.file, "down")
        with self.assertRaises(Takeover):
            self.propose([self.header], Takeover("用户已接管"))
