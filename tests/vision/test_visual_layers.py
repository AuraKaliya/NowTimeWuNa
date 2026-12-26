"""以合成图像核对图层开关提名及识字冲突，不启动软件、识字进程或模型。"""

from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import visual_labels, visual_layers, visual_regions as pixels
from nowtime.adapters.vision.ocr.coverage import Labels
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import DesktopError, Takeover


def _symbol(draw, x, y, kind):
    """生成普通、斜线、扁宽眼睛及容易混淆的重复列图标。"""
    c = "#eff4fa"
    if kind in ("eye", "off", "wide"):
        w, h = (11, 6) if kind == "wide" else (10, 7)
        draw.ellipse((x-w, y-h, x+w, y+h), outline=c, width=2)
        draw.ellipse((x-3, y-3, x+3, y+3), fill=c)
        if kind == "off":
            draw.line((x-10, y-9, x+10, y+9), c, width=3)
    elif kind == "close":
        draw.line((x-7, y-7, x+7, y+7), c, width=2)
        draw.line((x-7, y+7, x+7, y-7), c, width=2)
    elif kind == "plus":
        draw.line((x-9, y, x+9, y), c, width=3)
        draw.line((x, y-9, x, y+9), c, width=3)
    elif kind == "lock":
        draw.arc((x-6, y-8, x+6, y+6), 180, 360, fill=c, width=2)
        draw.rectangle((x-9, y-2, x+9, y+8), fill=c)
    elif kind == "thumbnail":
        draw.rectangle((x-14, y-10, x+14, y+10), fill=c)
    elif kind == "camera":
        draw.rectangle((x-10, y-7, x+10, y+7), outline=c, width=2)
        draw.ellipse((x-3, y-3, x+3, y+3), fill=c)
    elif kind == "checked":
        draw.rectangle((x-9, y-9, x+9, y+9), outline=c, width=2)
        draw.line((x-6, y, x-2, y+4, x+5, y-5), c, width=2)


class LayerCandidates(TestCase):
    """保留完整像素检测流程，只替换本机识字输出。"""

    def setUp(self):
        """初始目标名同时具有更短的前缀同名行。"""
        self.read = self.enterContext(patch.object(visual_labels.visual_text, "read"))
        self.grant = Mock()
        self.grant.options.visual_explore = self.grant.options.source.vision = True
        self.goal = Goal("layer", "草稿一", "hidden")
        self.setup_image()

    def setup_image(self, kind="eye", *, spacing=36):
        """行距和显隐图标可以变化，名称保持一致。"""
        self.image = Image.new("RGB", (680, 400), "#28303b")
        self.lines = []
        for i, name in enumerate(("草稿", "草稿一", "背景")):
            y = 110+i*spacing
            shape = "eye" if kind == "off" and i != 1 else kind
            _symbol(ImageDraw.Draw(self.image), 405, y, shape)
            self.lines.append((name, (467, y-10, 526, y+10), .99))
        self.read.return_value = self.lines

    def propose(self):
        """不经过任何点击或输入端口。"""
        return visual_layers.proposal(self.image, self.goal, self.grant)

    def test_open_closed_and_wide_eye(self):
        """显隐状态由独立复核判断，已隐藏图层仍可核实原处，不能改选邻行。"""
        for kind in ("eye", "off", "wide"):
            for spacing in (36, 44):
                with self.subTest(kind=kind, spacing=spacing):
                    self.setup_image(kind, spacing=spacing)
                    target = self.propose()
                    self.assertIsNotNone(target)
                    self.assertEqual((target.role, target.key), ("layer", "goal"))
                    self.assertEqual(pixels.center(target.box), (405, 110+spacing))

    def test_hollow_eye_is_observation_only(self):
        """仅由邻行推断的空心轮廓禁止作为点击目标，空行也不能当作已隐藏。"""
        self.setup_image(spacing=29)
        draw = ImageDraw.Draw(self.image)
        draw.rectangle((390, 125, 420, 153), fill="#28303b")
        self.assertIsNone(self.propose())
        draw.ellipse((395, 132, 415, 146), outline="#eff4fa", width=2)
        target = self.propose()
        self.assertTrue(target.observation_only)
        self.assertEqual(pixels.center(target.box), (405, 139))
        self.goal = Goal("layer", "草稿一", "visible")
        self.assertIsNone(self.propose())

    def test_lookalike_columns(self):
        """处在正确一排不足以证明叉号、加号、勾选框、锁和缩略图是眼睛。"""
        for kind in ("close", "plus", "checked", "lock", "thumbnail", "camera"):
            with self.subTest(kind=kind):
                self.setup_image(kind)
                self.assertIsNone(self.propose())

    def test_dense_toolbar_does_not_hide_layer_rows(self):
        """工具栏放大图的编号上限不能截断图层面板的本机检查。"""
        draw = ImageDraw.Draw(self.image)
        for y in range(15, 380, 30):
            for x in range(15, 360, 30):
                draw.rectangle((x-9, y-9, x+9, y+9), outline="white", width=2)
        self.assertEqual(pixels.center(self.propose().box), (405, 146))

    def test_switch_can_be_right_of_the_name(self):
        """文字可位于开关左侧，整列均须读到，不能遗漏远端的同名行。"""
        left = [(name, (285, t, 357, b), score) for name, (_, t, _, b), score in self.lines]
        self.read.return_value = left
        self.assertEqual(pixels.center(self.propose().box), (405, 146))
        l, t, r, b = self.read.call_args.args[1]
        self.assertLess(l, 285)
        self.assertEqual((t,b), (0,self.image.height))
        self.assertGreater(r, 416)
        self.read.return_value = [*left, ("草稿一", (285,350,357,370), .96)]
        with self.assertRaisesRegex(DesktopError, "同名"):
            self.propose()

    def test_partial_recovery_keeps_unknown_rows(self):
        """补全后缀不等于排除同名。主读和补读的未决区域都参与判断。"""
        short = self.lines.copy()
        short[1] = ("草稿", *short[1][1:])
        region = (0,0,*self.image.size)
        for index in (0,1):
            reads = [short, [self.lines[1]]]
            reads[index] = Labels(reads[index], [(466,202,528,222)], region)
            self.read.side_effect = reads
            with self.assertRaisesRegex(DesktopError, "同名"):
                self.propose()

    def test_multiple_columns_and_incomplete_label(self):
        """无法区分哪一列是目标时不按远近猜测；也不能仅由名称前缀确定目标。"""
        for _, row, _ in self.lines:
            _symbol(ImageDraw.Draw(self.image), 444, pixels.center(row)[1], "eye")
        with self.assertRaisesRegex(DesktopError, "多个"):
            self.propose()
        self.setup_image()
        self.lines[1] = ("草稿", self.lines[1][1], .99)
        self.assertIsNone(self.propose())
        self.lines[1] = ("草稿一", self.lines[1][1], .72)
        self.assertIsNone(self.propose())

    def test_duplicate_in_first_read_or_retry(self):
        """两次读图的同名歧义都要明确中止，不能退回模型自行选一个。"""
        duplicate = [("草稿一", self.lines[0][1], .62), *self.lines[1:]]
        short = [self.lines[0], ("草稿", self.lines[1][1], .99), self.lines[2]]
        for attempts in ([duplicate], [short, duplicate]):
            self.read.side_effect = attempts
            with self.assertRaisesRegex(DesktopError, "同名"):
                self.propose()

    def test_retry_recovers_suffix_and_keeps_prior_block(self):
        """补读可以补全名称，但不能抹掉第一轮已出现的禁用证据。"""
        short = [self.lines[0], ("草稿", self.lines[1][1], .99), self.lines[2]]
        self.read.side_effect = [short, self.lines]
        self.assertEqual(pixels.center(self.propose().box), (405, 146))
        for label in ("禁用", "锁定", "Disabled", "Locked"):
            hint = (label, (540, 136, 605, 156), .99)
            for attempts in ([self.lines+[hint]], [short+[hint], self.lines]):
                self.read.side_effect = attempts
                with self.assertRaisesRegex(DesktopError, "禁用|锁定"):
                    self.propose()
        self.read.side_effect = [self.lines+[("锁定", (540, 100, 605, 120), .99)]]
        self.assertEqual(pixels.center(self.propose().box), (405, 146))

    def test_retry_cannot_replace_another_name(self):
        """允许同一行补齐短后缀，不允许把首次明确识别为其他名称的一行改作目标。"""
        first = [self.lines[0], ("边框", self.lines[1][1], .99), self.lines[2]]
        self.read.side_effect = [first, self.lines]
        with self.assertRaisesRegex(DesktopError, "不一致"):
            self.propose()

    def test_scope_and_takeover(self):
        """拒绝错误任务、撤销视觉授权以及识字结束时才到达的接管信号。"""
        self.assertIsNone(visual_layers.proposal(self.image, Goal("find", "草稿一", "located"), self.grant))
        self.grant.options.source.vision = False
        self.assertIsNone(self.propose())
        self.read.assert_not_called()
        self.grant.options.source.vision = True
        self.grant.check.side_effect = [None, Takeover("接管")]
        with self.assertRaises(Takeover):
            self.propose()
