"""只用合成位图核对工具栏提名及编号图，不采集窗口。"""

from base64 import b64decode
from io import BytesIO
from unittest import TestCase

from PIL import Image, ImageDraw

from nowtime.adapters.vision import tool_grid, visual_regions


def _icon(draw, x, y, width, color, style):
    """以不同笔画模拟轮廓、斜线、交错裁切线与断开的小笔画。"""
    l, t = x-width//2, y-width//2
    r, b = l+width-1, t+width-1
    if style == 0:
        draw.rectangle((l, t, r, b), outline=color)
    elif style == 1:
        draw.ellipse((l, t, r, b), outline=color, width=2)
    elif style == 2:
        draw.line([(l+3, t), (l+3, b-3), (r, b-3)], fill=color, width=2)
        draw.line([(l, t+3), (r-3, t+3), (r-3, b)], fill=color, width=2)
    elif style == 3:
        draw.line((l, b, r, t), fill=color, width=2)
    else:
        draw.rectangle((l, t, r, y-2), outline=color)
        draw.rectangle((l, y+2, r, b), outline=color)


class ToolGrid(TestCase):
    """模拟不同主题、图标尺寸、工具栏方向以及错误目标。"""

    def test_dark_columns_and_light_row_with_dividers(self):
        """两列交替图标、分组空隙及横向工具栏均按当前像素定位。"""
        for vertical, theme, ink, size, pitch in (
                (True, "#383838", "#ececec", 16, 26),
                (False, "#efefef", "#202020", 14, 32)):
            image = Image.new("RGB", (600, 470), theme)
            draw = ImageDraw.Draw(image)
            expected = []
            for i in range(12):
                pos = 42 + i*pitch + (4 if i >= 4 else 0)
                for col in range(2 if vertical else 1):
                    x, y = (15+pitch*col, pos) if vertical else (pos, 390)
                    expected.append((x, y))
                    _icon(draw, x, y, size, ink, (i+col) % 5)
            if vertical:
                draw.line((58, 0, 58, 470), fill=ink)
            else:
                draw.line((156, 378, 156, 402), fill=ink)
            draw.text((180, 84), "Dock   Window    Settings", fill=ink, font_size=14)
            _icon(draw, 240, 240, size, ink, 2)
            for frame in (image, Image.open(BytesIO(b64decode(visual_regions.jpeg(image)))).convert("RGB")):
                with self.subTest(vertical=vertical, jpeg=frame is not image):
                    boxes = tool_grid.tiles(frame)
                    self.assertEqual(len(boxes), len(expected), boxes)
                    for x, y in expected:
                        self.assertEqual(sum(abs(x-u) <= 2 and abs(y-v) <= 2
                                             for u, v in map(visual_regions.center, boxes)), 1)

    def test_sparse_large_pair_and_no_stray_candidate(self):
        """允许只有两个较大图标的一列，排除异地相同图案。"""
        image = Image.new("RGB", (960, 780), "#171717")
        draw = ImageDraw.Draw(image)
        for x, y in ((880, 146), (880, 226), (340, 472)):
            _icon(draw, x, y, 26, "white", 2)
        boxes = tool_grid.tiles(image)
        self.assertEqual(list(map(visual_regions.center, boxes)), [(880, 146), (880, 226)])

    def test_icons_near_panel_border(self):
        """分隔线与最近的笔画只有四像素间隙，不得把图标并入整条分隔线。"""
        image = Image.new("RGB", (420, 400), "#484848")
        draw = ImageDraw.Draw(image)
        draw.line((71, 0, 71, 400), fill="black")
        for y in range(36, 360, 27):
            _icon(draw, 84, y, 16, "white", 2)
        boxes = tool_grid.tiles(image)
        self.assertEqual(list(map(visual_regions.center, boxes)), [(84, y) for y in range(36, 360, 27)])

    def test_highlight_is_not_a_second_icon(self):
        """高亮底板可以与相邻图标间距很小，编号仍应指向底板内原笔画。"""
        for x, y in ((14, 94), (168, 180)):
            image = Image.new("RGB", (420, 360), "#393939")
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((x-12, y-12, x+11, y+11), radius=3, fill="#1b6db5", outline="#53a8ed")
            for i in range(-2, 4):
                _icon(draw, x, y+26*i, 16, "white", 2)
            for frame in (image, Image.open(BytesIO(b64decode(visual_regions.jpeg(image)))).convert("RGB")):
                boxes = tool_grid.tiles(frame)
                self.assertEqual(len(boxes), 6, boxes)
                self.assertIn((x-8, y-8, x+8, y+8), boxes)

    def test_shape_veto_only(self):
        """同一批候选里区分空心四边框、延伸折线及不匹配的圆和斜线。"""
        for scale in (1, 2, 3):
            image = Image.new("RGB", (240, 100), "#e9f1fa")
            draw = ImageDraw.Draw(image)
            for style in range(4):
                x, y = 26+52*style, 50
                _icon(draw, x, y, 16, "#242424", style)
            image = image.resize((240*scale, 100*scale), Image.Resampling.BICUBIC)
            boxes = tool_grid.tiles(image)
            self.assertEqual(len(boxes), 4)
            for index, box in enumerate(boxes):
                expected = (visual_regions.center(box)[0]//scale)//52
                self.assertEqual(tool_grid.plausible(image, box, "crop"), expected == 2, index)
                self.assertEqual(tool_grid.plausible(image, box, "rectangle"), expected == 0, index)
                self.assertTrue(tool_grid.plausible(image, box, "unclassified"))
            self.assertFalse(tool_grid.plausible(image, (1, 2, 22, 20), "rectangle"))

    def test_crop_rejects_symmetric_outer_strokes(self):
        """粗线圆环与井字格也可以有长投影，但没有两条向异侧伸出的折线。"""
        for symbol in ("ring", "grid", "solid"):
            image = Image.new("RGB", (52, 52), "#414141")
            draw = ImageDraw.Draw(image)
            if symbol == "ring":
                draw.ellipse((16, 16, 35, 35), outline="white", width=3)
            elif symbol == "grid":
                for i in (21, 30):
                    draw.line((16, i, 35, i), "white", width=2)
                    draw.line((i, 16, i, 35), "white", width=2)
            else:
                draw.rectangle((16, 16, 35, 35), fill="white")
            for category in ("crop", "rectangle"):
                self.assertFalse(tool_grid.plausible(image, (16, 16, 36, 36), category), symbol)

    def test_blank_dense_text_and_truncated_icons(self):
        """空白、成行文字、截断图标或密集纹理不能凭预设坐标补出按钮。"""
        image = Image.new("RGB", (470, 260), "white")
        self.assertEqual(tool_grid.tiles(image), [])
        draw = ImageDraw.Draw(image)
        for y in range(20, 240, 26):
            _icon(draw, 2, y, 16, "black", 0)
            draw.text((60, y), "File   Open   Save    Window   Edit", fill="black", font_size=14)
        self.assertEqual(tool_grid.tiles(image), [])
        self.assertEqual(tool_grid.tiles(Image.effect_noise((340, 270), 100).convert("RGB")), [])

    def test_frame_local_number_and_highlight(self):
        """成排图标中只能选择通过轮廓检查的当帧编号，底板应由原图独立作证。"""
        image = Image.new("RGB", (400, 300), "#363636")
        draw = ImageDraw.Draw(image)
        for i, style in enumerate((0,1,2,0,1,3)):
            _icon(draw, 22, 30+36*i, 17, "white", style)
        choices, sheet = visual_regions.icon_choices(image, "crop")
        self.assertTrue(sheet)
        targets = [(n+1, b) for n,b in enumerate(choices) if b]
        self.assertEqual(len(targets), 1)
        n, box = targets[0]
        self.assertEqual(visual_regions.icon_at(choices, n), box)
        self.assertFalse(visual_regions.highlighted(image, box))
        for bad in (True, 0, -1, len(choices)+1, "1", choices.index(None)+1):
            with self.assertRaises(ValueError):
                visual_regions.icon_at(choices, bad)
        draw.rectangle((9,89,35,115), fill="#537597")
        _icon(draw, 22, 102, 17, "white", 2)
        self.assertTrue(visual_regions.highlighted(image, box))

    def test_sheet_is_bounded_and_never_changes_source(self):
        """超过上限只保留有限候选，编号图的每格都取自对应原图。"""
        image = Image.new("RGB", (620, 520), "white")
        draw = ImageDraw.Draw(image)
        for row in range(11):
            for col in range(10):
                _icon(draw, 40+40*col, 40+40*row, 22, "black", col % 5)
        before = image.tobytes()
        boxes = tool_grid.tiles(image)
        self.assertEqual(len(boxes), 80)
        self.assertEqual(boxes, tool_grid.tiles(image))
        with Image.open(BytesIO(b64decode(tool_grid.sheet(image, boxes), validate=True))) as detail:
            self.assertEqual(detail.format, "JPEG")
            self.assertLessEqual(max(detail.size), 1440)
        self.assertEqual(image.tobytes(), before)
        for bad in ([], boxes+[boxes[0]], [(-1, 0, 32, 32)], [(2, 1, 2, 22)], [(0, 0, 100, 521)]):
            with self.assertRaises(ValueError):
                tool_grid.sheet(image, bad)

    def test_sheet_respects_supplied_order(self):
        """模型获得的图标次序要和编号查询一致，不能按原图位置再次排序。"""
        image = Image.new("RGB", (110, 52), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((10, 10, 39, 39), fill="red")
        draw.rectangle((70, 10, 99, 39), fill="blue")
        encoded = tool_grid.sheet(image, [(70, 10, 100, 40), (10, 10, 40, 40)])
        with Image.open(BytesIO(b64decode(encoded, validate=True))) as detail:
            left = detail.getpixel((detail.width//4, detail.height*2//3))
            right = detail.getpixel((detail.width*3//4, detail.height*2//3))
            self.assertGreater(left[2]-left[0], 200)
            self.assertGreater(right[0]-right[2], 200)
