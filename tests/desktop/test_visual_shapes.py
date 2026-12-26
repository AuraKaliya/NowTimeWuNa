"""只用内存中的自绘图像验证视觉定位，不打开桌面、不使用应用控件。"""

import unittest

from PIL import Image, ImageDraw

from nowtime.adapters.vision import shapes


def _scene():
    """在不同位置绘制实心图形，背景不含控件或文字提示。"""
    image = Image.new("RGB", (414, 220), "#262a30")
    draw = ImageDraw.Draw(image)
    draw.ellipse((34, 42, 97, 105), fill="#ed423a")
    draw.rectangle((134, 32, 208, 106), fill="#29b65c")
    draw.polygon(((284, 50), (253, 111), (317, 111)), fill="#2465ed")
    draw.rectangle((256, 154, 362, 191), fill="#f98022")
    return image


def _mark(image, target, ink="white", width=3, padding=6):
    """将一圈对比色画在图形四周，保留图形内部像素。"""
    selected = image.copy()
    left, top, right, bottom = target.box
    frame = (left-padding, top-padding, right+padding-1, bottom+padding-1)
    ImageDraw.Draw(selected).rectangle(frame, outline=ink, width=width)
    return selected


class ShapeTests(unittest.TestCase):
    """检测结果只依赖当前位图，歧义和无法确定的状态不能作为动作成功的证明。"""

    def test_shapes(self):
        """方形、矩形、三角形和圆形的外接框使用半开像素范围，中心点在色块内。"""
        image = _scene()
        found = shapes.detect(image)
        self.assertEqual(len(found), 4)
        for color, kind, box in (
            ("红", "圆形", (34, 42, 98, 106)),
            ("绿", "正方形", (134, 32, 209, 107)),
            ("蓝", "三角形", (253, 50, 318, 112)),
            ("橙", "矩形", (256, 154, 363, 192)),
        ):
            item = shapes.unique(found, color, kind)
            self.assertEqual(item.box, box)
            self.assertEqual(item.label, color + "色" + kind)
            self.assertNotEqual(image.getpixel(item.center), image.getpixel((0, 0)))
        self.assertEqual(shapes.unique(found, "红", "圆形").center, (66, 74))

    def test_palette_and_blended_edges(self):
        """图形经过下采样且边缘抗锯齿时仍能按内部颜色归类。"""
        colors = ["#e53935", "#f98022", "#ffc400", "#29b65c",
                  "#00ced1", "#2465ed", "#8b3de9", "#ed419d"]
        image = Image.new("RGB", (1300, 190), "#fafafa")
        for i, ink in enumerate(colors):
            x = 30 + i * 160
            ImageDraw.Draw(image).ellipse((x, 40, x+103, 143), fill=ink)
        found = shapes.detect(image.resize((650, 95), Image.Resampling.LANCZOS))
        ordered = sorted(found, key=lambda s: s.center)
        self.assertEqual([item.color for item in ordered], list("红橙黄绿青蓝紫粉"))
        self.assertTrue(all(item.kind == "圆形" for item in found))

    def test_triangle_interior(self):
        """直角三角形的外接框中心在斜边上，点击位置应在内部。"""
        image = Image.new("RGB", (160, 160))
        ImageDraw.Draw(image).polygon(((21, 21), (135, 21), (135, 106)), fill="red")
        x, y = shapes.unique(shapes.detect(image), "红", "三角形").center
        self.assertEqual(image.crop((x-5, y-5, x+6, y+6)).getcolors(), [(121, (255, 0, 0))])

    def test_missing_duplicate(self):
        """两个同名目标并排、缺失目标及无效标签都不能从首个候选推断。"""
        image = _scene()
        ImageDraw.Draw(image).ellipse((32, 141, 97, 206), fill="red")
        found = shapes.detect(image)
        self.assertEqual(len(found), 5)
        for color, kind in (("红", "圆形"), ("红", "矩形"), ("", ""), ("灰", "文本")):
            with self.assertRaises(ValueError):
                shapes.unique(found, color, kind)

    def test_fragmented_or_invalid(self):
        """不能截去后半幅中的重复候选，也不能猜测透明像素的实际合成颜色。"""
        image = Image.new("RGB", (512, 512))
        draw = ImageDraw.Draw(image)
        for x in range(0, image.width, 2):
            draw.line((x, 0, x, image.height-1), fill="red")
        for frame in (image, image.convert("RGBA"), Image.new("RGB", (0, 0))):
            with self.assertRaises(ValueError):
                shapes.detect(frame)

    def test_suppress_other_regions(self):
        """文字、装饰边框、细条、渐变、色彩噪声、截断、凹图形不能误认为实心目标。"""
        image = Image.new("RGB", (600, 180), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 40, 52, 92), fill="red")
        draw.ellipse((66, 50, 130, 114), outline="blue", width=7)
        draw.rectangle((138, 45, 210, 126), fill="red")
        draw.rectangle((146, 53, 214, 118), fill="white")
        draw.rectangle((240, 55, 420, 58), fill="#15dece")
        draw.rectangle((250, 83, 263, 96), fill="green")
        draw.rectangle((260, 121, 341, 166), fill="#545658")
        draw.text((285, 70), "click here", fill="red", font_size=32)
        for x in range(465, 545):
            draw.line((x, 41, x, 120), fill=(96+(x-465)*2, 0, 0))
        self.assertEqual(shapes.detect(image), ())

    def test_blank(self):
        """拖动前必须核对整个落点，越界、零面积和被其它内容占据都拒绝。"""
        image = _scene()
        self.assertTrue(shapes.is_blank(image, (110, 154, 211, 218)))
        for box in ((-1, 155, 81, 212), (3, 44, 3, 48), (37, 44, 115, 115), (210, 102, 620, 200)):
            self.assertFalse(shapes.is_blank(image, box))
        ImageDraw.Draw(image).point((146, 163), fill="yellow")
        self.assertFalse(shapes.is_blank(image, (110, 154, 211, 218)))

    def test_selected(self):
        """深浅背景下完整选框可核实，原有选框消失时仍能核对新目标。"""
        for bg, ink in (("white", "black"), ("#242424", "white")):
            image = Image.new("RGB", (245, 154), bg)
            draw = ImageDraw.Draw(image)
            draw.ellipse((29, 34, 99, 104), fill="red")
            draw.rectangle((149, 40, 194, 111), fill="blue")
            circle, rect = sorted(shapes.detect(image), key=lambda s: s.center)
            for width, padding in ((2, 4), (3, 6), (4, 9)):
                first = _mark(image, circle, ink, width, padding)
                second = _mark(image, rect, ink, width, padding)
                self.assertFalse(shapes.has_outline(image, circle))
                self.assertTrue(shapes.has_outline(first, circle))
                self.assertTrue(shapes.selected(image, first, circle))
                self.assertTrue(shapes.selected(first, second, rect))
                self.assertFalse(shapes.selected(first, first, circle))
                self.assertFalse(shapes.selected(first, second, circle))

    def test_unrelated_change(self):
        """新选框出现却伴随其他修改、伪造选框、过期身份或分辨率变化时不能通过。"""
        image = _scene()
        target = shapes.unique(shapes.detect(image), "蓝", "三角形")
        marked = _mark(image, target)
        self.assertTrue(shapes.selected(image, marked, target))
        self.assertFalse(shapes.selected(image, marked.resize((420, 219)), target))
        for x, y in ((145, 45), target.center, (285, 44), (249, 81)):
            altered = marked.copy()
            ImageDraw.Draw(altered).point((x, y), fill="red")
            self.assertFalse(shapes.selected(image, altered, target))
        blank = Image.new("RGB", image.size)
        self.assertFalse(shapes.selected(blank, _mark(blank, target), target))

    def test_old_outline_repainted(self):
        """旧框须恢复为原邻域底色，把它涂成别的色彩不能算取消选择。"""
        image = _scene()
        found = shapes.detect(image)
        first = shapes.unique(found, "绿", "正方形")
        second = shapes.unique(found, "红", "圆形")
        before = _mark(image, first)
        after = _mark(image, second)
        self.assertTrue(shapes.selected(before, after, second))
        self.assertFalse(shapes.selected(before, _mark(after, first, "grey"), second))
