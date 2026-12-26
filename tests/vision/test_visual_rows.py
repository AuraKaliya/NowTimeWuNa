"""合成陌生名称的列表和方框，不借用真实桌面、模型、插件或输入。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import visual_items, visual_switches, visual_labels, visual_regions as pixels
from nowtime.adapters.vision.ocr.coverage import Labels
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import DesktopError, Takeover


def scene(*, selected=1, checked=(), switch=False, reverse=False, dark=True, scale=1):
    """在真实文字周围放置底板或开关。模型和实现无法访问预期位置表。"""
    base, fg, highlight = ("#292929", "white", "#2367ad") if dark else ("white", "black", "#88b3ce")
    image = Image.new("RGB", (640*scale, 400*scale), base)
    draw = ImageDraw.Draw(image)
    lines, boxes = [], []
    for i, name in enumerate(("Mist", "River", "Tide", "Sea", "Flower")):
        x, y = 90*scale, (50+i*32)*scale
        if selected == i:
            draw.rectangle((45*scale, y-15*scale, 325*scale, y+15*scale-1), fill=highlight)
        a, b, c, z = draw.textbbox((0, 0), name, font_size=17*scale)
        t = y-(z-b)//2
        draw.text((x-a, t-b), name, fill=fg, font_size=17*scale)
        lines.append((name, (x, t, x+c-a, t+z-b), .97))
        if switch:
            cx = 150*scale if reverse else x-24*scale
            cy = y-8*scale
            size = 16*scale
            boxes.append((cx, cy, cx+size, cy+size))
            draw.rectangle((cx, cy, cx+size-1, cy+size-1), outline=fg, width=2*scale)
            if i in checked:
                draw.line((cx+3*scale, y, cx+6*scale, y+4*scale, cx+12*scale, cy+3*scale), fg, width=2*scale)
    return image, lines, boxes


class Rows(TestCase):
    """只替换本机识字回执，观察原图，独立验证真实变化方向与其它对象。"""

    def setUp(self):
        """同一帧的两种用户目标共享图像和权限边界。"""
        self.read = self.enterContext(patch.object(visual_labels.visual_text, "read"))
        self.grant = Mock()
        self.grant.options.visual_explore = self.grant.options.source.vision = True
        self.select = Goal("item", "Sea", "selected")
        self.toggle = Goal("toggle", "River", "checked")

    def test_switch_real_state_both_directions_and_sides(self):
        """勾选和取消必须真实翻转，左右布局和缩放都绑定本行。"""
        for scale, dark, reverse in ((1, True, False), (2, False, False), (1, False, True)):
            with self.subTest(scale=scale, dark=dark, reverse=reverse):
                options = dict(selected=None, switch=True, scale=scale, dark=dark, reverse=reverse)
                before, lines, boxes = scene(**options)
                after, _, _ = scene(checked=(1,), **options)
                self.read.return_value = lines
                target = visual_switches.proposal(before, self.toggle, self.grant)
                self.assertIsNotNone(target)
                self.assertEqual(target.box, boxes[1])
                self.assertEqual(visual_switches.state(before, target.box), "unchecked")
                self.assertEqual(visual_switches.state(after, target.box), "checked")
                self.assertTrue(visual_switches.check(before, target, self.toggle, lines))
                self.assertTrue(visual_switches.check(after, target, self.toggle, lines))
                self.assertFalse(visual_switches.check(before, replace(target, box=boxes[0]), self.toggle, lines))
                self.assertTrue(target.changed(before, after))
                self.assertTrue(target.changed(after, before))
                self.assertFalse(target.changed(after, after))
                unrelated, _, _ = scene(checked=(1, 4), **options)
                self.assertFalse(target.changed(before, unrelated))

    def test_switch_rejects_ambiguous_signs(self):
        """同排多列、横线、中间态、交叉线和空实心框均不能被当作已知开关。"""
        image, lines, boxes = scene(selected=None, switch=True)
        l, t, r, b = boxes[1]
        self.read.return_value = [*lines, ("Another", (l-48,t,l-4,b), .99)]
        self.assertIsNone(visual_switches.proposal(image, self.toggle, self.grant))
        self.read.return_value = lines
        for shape in ("cross", "bar", "fill", "obscured"):
            other = image.copy()
            draw = ImageDraw.Draw(other)
            if shape == "cross":
                draw.line((l+3, t+3, r-4, b-4), "white", width=2)
                draw.line((r-4, t+3, l+3, b-4), "white", width=2)
            elif shape == "bar":
                draw.line((l+3, t+8, r-4, t+8), "white", width=3)
            elif shape == "fill":
                draw.rectangle((l,t,r-1,b-1), fill="white")
            else:
                draw.rectangle((l,t,r-1,t+3), fill="#292929")
            self.assertIsNone(visual_switches.state(other, boxes[1]), shape)
            self.assertIsNone(visual_switches.proposal(other, self.toggle, self.grant), shape)
        for _, box, _ in lines:
            y = pixels.center(box)[1]
            ImageDraw.Draw(image).rectangle((box[2]+10, y-8, box[2]+25, y+7), outline="white", width=2)
        with self.assertRaisesRegex(DesktopError, "多个"):
            visual_switches.proposal(image, self.toggle, self.grant)

    def test_item_selection_exchanges_rows(self):
        """只有目标和原选中行整条交换底色且笔画保留，才计为可接受的选区变化。"""
        for scale, dark in ((1, True), (2, False)):
            with self.subTest(scale=scale, dark=dark):
                before, lines, _ = scene(scale=scale, dark=dark)
                after, _, _ = scene(scale=scale, dark=dark, selected=3)
                self.read.return_value = lines
                target = visual_items.proposal(before, self.select, self.grant)
                self.assertIsNotNone(target)
                self.assertEqual(target.box, lines[3][1])
                self.assertEqual(visual_items.state(before, target.box), "inactive")
                self.assertEqual(visual_items.state(after, target.box), "selected")
                self.assertTrue(visual_items.check(before, target, self.select, lines))
                self.assertTrue(visual_items.check(after, target, self.select, lines))
                self.assertFalse(visual_items.check(before, replace(target, box=lines[1][1]), self.select, lines))
                self.assertTrue(target.changed(before, after))
                self.assertFalse(target.changed(after, before))
                self.assertFalse(target.changed(after, after))
                edited = after.copy()
                edited.paste("#44ab63", lines[1][1])
                self.assertFalse(target.changed(before, edited))
                altered = after.copy()
                altered.putpixel((80*scale, (50+3*32)*scale), (255, 0, 0))
                self.assertFalse(target.changed(before, altered))
                unconnected = after.copy()
                unconnected.paste("#44ab63", lines[4][1])
                self.assertFalse(target.changed(before, unconnected))

    def test_item_needs_a_unique_stable_selection_column(self):
        """连续文字、无选中、假高亮、多选和相邻按钮均不足以证明可安全选行。"""
        image, lines, _ = scene(selected=None)
        self.read.return_value = lines
        self.assertIsNone(visual_items.proposal(image, self.select, self.grant))
        image, lines, _ = scene()
        self.read.return_value = lines[3:]
        self.assertIsNone(visual_items.proposal(image, self.select, self.grant))
        field = ("other", (122, 140, 163, 154), .99)
        self.read.return_value = [*lines, field]
        self.assertIsNone(visual_items.proposal(image, self.select, self.grant))
        self.read.return_value = lines
        selected, _, _ = scene(selected=3)
        image.paste(selected.crop((45, 130, 326, 162)), (45, 130))
        self.assertIsNone(visual_items.proposal(image, self.select, self.grant))

    def test_shared_row_guards(self):
        """同名、禁用、低分、未决区域、仅模型猜测和已接管均不能产生新提案。"""
        for module, goal in ((visual_items, self.select), (visual_switches, self.toggle)):
            item = module is visual_items
            image, lines, _ = scene(switch=not item)
            row = lines[3 if item else 1][1]
            duplicate = (goal.target, (383, 265, 417, 284), .6)
            for text in ("禁用", "locked", "保存"):
                marker = (text, (200, row[1], 250, row[3]), .99)
                self.read.return_value = [*lines, marker]
                with self.assertRaises(DesktopError):
                    module.proposal(image, goal, self.grant)
            self.read.return_value = [*lines, duplicate]
            with self.assertRaisesRegex(DesktopError, "同名"):
                module.proposal(image, goal, self.grant)
            self.read.return_value = Labels(lines, [row], (0,0,*image.size))
            with self.assertRaisesRegex(DesktopError, "无法辨认"):
                module.proposal(image, goal, self.grant)
            self.read.return_value = lines
            self.grant.options.source.vision = False
            self.assertIsNone(module.proposal(image, goal, self.grant))
            self.grant.options.source.vision = True
            self.grant.check.side_effect = [None, Takeover("接管")]
            with self.assertRaises(Takeover):
                module.proposal(image, goal, self.grant)
            self.grant.check.side_effect = None
