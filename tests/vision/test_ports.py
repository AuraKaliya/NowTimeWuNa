"""单窗原图中的小型端口。只用合成像素，不读屏、不向软件发送输入。"""

from unittest import TestCase

import numpy as np
from PIL import Image, ImageDraw

from nowtime.adapters.vision import ports, visual_regions as regions


def _point(image, x, y, radius=4, color="#dfcb39"):
    """画实色插口，坐标以整数像素中心为准。"""
    ImageDraw.Draw(image).ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)


class Ports(TestCase):
    """原图轮廓只帮助定位，不授予拖动权限。"""

    def test_propose_only_one_unambiguous_pair(self):
        """提名仅凭原图，第三个可能端口出现时不能按方向猜选。"""
        frame = Image.new("RGB", (450, 210), "#303030")
        for x in (75, 340):
            _point(frame, x, 120)
        self.assertEqual(tuple(map(regions.center, ports.pair(frame))), ((75,120), (340,120)))
        _point(frame, 210, 120)
        self.assertIsNone(ports.pair(frame))

    def test_node_borders(self):
        """端口跨在深浅面板的分隔线上，模型框偏向节点外侧并包含邻近灰色文字。"""
        frame = Image.new("RGB", (1080, 760), "#202020")
        draw = ImageDraw.Draw(frame)
        draw.rectangle((42, 210, 214, 495), fill="#515151")
        draw.rectangle((550, 210, 623, 495), fill="#222222")
        draw.rectangle((624, 210, 820, 495), fill="#303030")
        draw.text((633, 330), "Base", fill="#eeeeee")
        for x, raw in ((215, (209, 328, 236, 348)), (624, (611, 326, 638, 345))):
            _point(frame, x, 338)
            before = frame.tobytes()
            found = ports.refine(frame, raw)
            self.assertEqual(found, (x-4, 334, x+5, 343))
            self.assertEqual(regions.center(found), (x, 338))
            self.assertTrue(regions._port(frame, found))
            self.assertEqual(frame.tobytes(), before)

    def test_antialias_and_scale(self):
        """浅色和深色背景、多种色相与抗锯齿。小框可以补回边缘，不能外推中心。"""
        for diameter, color, base in ((9, "#e4ce43", "#323232"), (14, "#64b9e8", "#eeeeee"),
                                      (18, "#cc6fc2", "#181818"), (30, "#4eae75", "#ffffff")):
            with self.subTest(diameter=diameter):
                frame = Image.new("RGB", (400, 400), base)
                radius = 2*diameter
                ImageDraw.Draw(frame).ellipse((200-radius, 200-radius, 199+radius, 199+radius), fill=color)
                frame = frame.resize((100, 100), Image.Resampling.LANCZOS)
                margin = diameter//2
                raw = (50-margin+1, 50-margin-4, 50+margin+6, 50+margin+7)
                found = ports.refine(frame, raw)
                self.assertNotEqual(found, raw)
                self.assertTrue(regions._port(frame, found))
                self.assertEqual(regions.center(found), (50, 50))
                self.assertLessEqual(abs(found[2]-found[0]-diameter), 1)

    def test_subpixel_center(self):
        """半径只有 4.5 像素时，混合色边缘属于轮廓，不能要求外缘和核心完全同色。"""
        yy, xx = np.ogrid[:50, :50]
        for dx, dy in ((.1, .3), (.4, .9), (.45, .55), (.9, .9), (.9, .5)):
            distance = np.hypot(xx-24-dx, yy-24-dy)
            fill = np.clip(5-distance, 0, 1)
            rim = np.clip(6-distance, 0, 1)
            base = np.where(xx < 24, 81, 32)
            data = (fill[:, :, None]*[198, 195, 49] + (rim-fill)[:, :, None]*18
                    + ((1-rim)*base)[:, :, None])
            frame = Image.fromarray(np.round(data).astype(np.uint8))
            found = ports.refine(frame, (18, 14, 45, 34))
            x, y = regions.center(found)
            self.assertTrue(regions._port(frame, found))
            self.assertLessEqual(max(abs(x-24-dx), abs(y-24-dy)), 1)

    def test_unreliable_shapes_remain_unchanged(self):
        """拒绝中空、方块、长条、零散色点、同框异色双端口和偏离中心的装饰。"""
        raw = (25, 25, 56, 50)
        for kind in ("blank", "square", "line", "ring", "oval", "gray", "dots", "double", "offset",
                     "cross", "extended", "hole"):
            frame = Image.new("RGB", (80, 70), "#303030")
            pen = ImageDraw.Draw(frame)
            if kind == "square":
                pen.rectangle((35, 32, 45, 42), fill="gold")
            if kind == "line":
                pen.line((30, 27, 50, 47), "orange", width=5)
            if kind == "ring":
                pen.ellipse((34, 31, 46, 43), outline="orange", width=3)
            if kind == "oval":
                pen.ellipse((29, 32, 51, 42), fill="orange")
            if kind == "gray":
                _point(frame, 40, 37, color="white")
            if kind == "dots":
                for x in range(29, 52, 6):
                    _point(frame, x, 37, radius=2)
            if kind == "double":
                _point(frame, 41, 37)
                _point(frame, 30, 37, color="cyan")
            if kind == "offset":
                _point(frame, 30, 37)
            if kind == "cross":
                pen.line((32, 37, 48, 37), "orange", width=7)
                pen.line((40, 29, 40, 45), "orange", width=7)
            if kind == "extended":
                _point(frame, 40, 37)
                pen.line((40, 37, 70, 37), "#dfcb39", width=2)
            if kind == "hole":
                _point(frame, 40, 37)
                pen.point((40, 35), fill="black")
            with self.subTest(kind=kind):
                self.assertEqual(ports.refine(frame, raw), raw)

    def test_bounds(self):
        """越界、过大、过小或真实轮廓被截断时都不生成替代目标。"""
        frame = Image.new("RGB", (96, 96), "#383838")
        _point(frame, 48, 48, radius=8)
        _point(frame, 2, 18)
        for raw in ((-1, 30, 60, 61), (40, 36, 98, 60), (0, 0, 96, 96), (46, 45, 50, 54),
                    (44, 44, 53, 53), (0, 10, 11, 28), (61, 62, 45, 49)):
            self.assertEqual(ports.refine(frame, raw), raw)

    def test_connection_guard_still_blocks(self):
        """即使端口已定位，第三个端口、原有接线和遮挡仍由提交前独立核验拦截。"""
        for problem in ("none", "third", "occupied", "obscured"):
            frame = Image.new("RGB", (520, 240), "#202020")
            draw = ImageDraw.Draw(frame)
            if problem == "third":
                _point(frame, 260, 120)
            if problem == "occupied":
                draw.line((385, 30, 440, 120), "white", width=2)
            if problem == "obscured":
                draw.rectangle((236, 89, 291, 157), fill="#999999")
            for x in (80, 440):
                _point(frame, x, 120)
            start = ports.refine(frame, (73, 112, 94, 129))
            end = ports.refine(frame, (430, 110, 451, 130))
            self.assertEqual((regions.center(start), regions.center(end)), ((80, 120), (440, 120)))
            target = regions.Target("connect", "goal", start, end)
            if problem == "none":
                regions.confirm_shape(frame, target)
            else:
                with self.subTest(problem=problem), self.assertRaises(ValueError):
                    regions.confirm_shape(frame, target)
