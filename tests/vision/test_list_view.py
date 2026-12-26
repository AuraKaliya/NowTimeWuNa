"""合成滚动列表。仅替换本机识字，不接触窗口或在线模型。"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import list_view, visual_labels, visual_regions as pixels
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import DesktopError, Takeover


def _panel(image, x, y, *, scale=1, offset=0, dark=False, bar="normal"):
    """生成有标题、等距文本行、独立竖向滑槽和独立滑块的面板。"""
    base, ink, track, thumb = ("#242936", "#ebf2f9", "#3b404d", "#9097a4") if dark else (
        "white", "#263345", "#d6dce3", "#717888")
    draw = ImageDraw.Draw(image)

    def rect(l, t, r, b):
        """把局部测试坐标平移缩放为本轮客户区物理像素。"""
        return x+l*scale, y+t*scale, x+r*scale, y+b*scale

    draw.rectangle(rect(0, 0, 220, 184), fill=base)
    lines = [("工具列表", rect(12, 8, 76, 28), .99)]
    names = ["线条", "涂抹笔", "喷枪", "铅笔", "填色", "柔光笔刷"]
    for i, name in enumerate(names[offset:offset+4]):
        top = 39+i*36
        lines.append((name, rect(13, top, 15+16*len(name), top+18), .98))
        draw.text(rect(13, top, 0, 0)[:2], "Tool"+str(i+offset), fill=ink, font_size=15*scale)
    if bar != "missing":
        draw.rounded_rectangle(rect(204, 32, 209, 171), radius=2*scale, fill=track)
    if bar == "normal":
        draw.rounded_rectangle(rect(204, 32+offset*24, 209, 123+offset*24), radius=2*scale, fill=thumb)
    elif bar == "split":
        for top in (45, 100):
            draw.rectangle(rect(204, top, 209, top+30), fill=thumb)
    return lines


class ListView(TestCase):
    """每次候选都使用同帧证据，滚动许可仍需由调用方独立核对。"""

    def setUp(self):
        """限制用例只读合成画面。"""
        self.image = Image.new("RGB", (920, 520), "gray")
        self.goal = Goal("find", "柔光笔刷工具", "located")
        self.grant = Mock()
        self.grant.options = SimpleNamespace(visual_explore=True, source=SimpleNamespace(vision=True))
        self.read = self.enterContext(patch.object(visual_labels.visual_text, "read"))

    def propose(self, lines, *, direction="auto"):
        """只用本次返回的识字行，不复用上一轮位置。"""
        self.read.return_value = lines
        return list_view.proposal(self.image, self.goal, self.grant, direction=direction)

    def test_two_down_then_find(self):
        """同一列表连续两步向下，目标出现后即使滑块到底也应只提名文字。"""
        for x, y, scale, dark in ((615, 64, 1, False), (20, 76, 2, True)):
            self.image = Image.new("RGB", self.image.size, "gray")
            for offset in range(3):
                lines = _panel(self.image, x, y, scale=scale, offset=offset, dark=dark)
                target = self.propose(lines)
                if offset == 2:
                    self.assertEqual(target, pixels.Target("find", "goal", lines[-1][1]))
                    continue
                self.assertEqual((target.role, target.key), ("scroll_down", "list"))
                l, t, r, b = target.box
                self.assertTrue(x <= l < x+13*scale and x+209*scale < r < x+220*scale)
                self.assertTrue(y+28*scale <= t <= y+32*scale and y+171*scale < b < y+184*scale)
                self.assertTrue(list_view.matches(self.image, target, lines[1:]))
                # 顶部不能向上。中段两侧有空间时，方向由当前导航任务锁定。
                self.assertEqual(list_view.matches(self.image, pixels.Target("scroll_up", "list", target.box),
                                                   lines[1:]), offset > 0)

    def test_insufficient_or_ambiguous_evidence(self):
        """无滑块、分段装饰线、多个列表及数字或危险文本都不能推断滚动区。"""
        for bar in ("missing", "track", "split"):
            lines = _panel(self.image, 52, 27, bar=bar)
            self.assertIsNone(self.propose(lines))
        lines = _panel(self.image, 52, 27)
        for text, score in (("25%", .97), ("删除", .96), ("喷枪", .48)):
            self.assertIsNone(self.propose([*lines[:2], (text, lines[2][1], score), *lines[3:]]))
        self.assertIsNone(self.propose(lines+[("危险操作", (44, 91, 100, 118), .99)]))
        self.assertIsNone(self.propose(lines[:3]))
        self.assertIsNone(self.propose(lines + _panel(self.image, 470, 27)))

    def test_bottom_exact_and_duplicates(self):
        """到底后不能反向试探，严格匹配目标名，重复和低置信识别不作唯一定位。"""
        lines = _panel(self.image, 52, 27, offset=2)
        for text, score in (("柔光笔刷一", .99), ("柔光笔刷", .45), ("彩色笔", .98)):
            self.assertIsNone(self.propose([*lines[:-1], (text, lines[-1][1], score)], direction="down"))
        self.assertIsNone(self.propose(lines + [("柔光笔刷", (502, 200, 604, 222), .96)]))
        self.goal = Goal("find", "喷枪工具", "located")
        self.assertEqual(self.propose(lines), pixels.Target("find", "goal", lines[1][1]))

    def test_unknown_or_absent_heading_and_upward_route(self):
        """列表标题、对象名字未见过或列表无标题时，用结构定位，按初始滑块选择方向。"""
        self.goal = Goal("find", "夜行船", "located")
        rows = _panel(self.image, 52, 27, offset=2)
        rows[0] = ("藏品分类", rows[0][1], .98)
        up = self.propose(rows)
        self.assertEqual(up.role, "scroll_up")
        self.assertTrue(list_view.has_track(self.image, up, rows[1:]))
        self.assertEqual(up, self.propose(rows[1:]))
        self.assertTrue(list_view.matches(self.image, up, rows[1:]))
        self.assertIsNone(self.propose(rows, direction="down"))
        rows = _panel(self.image, 52, 27, offset=1)
        self.assertEqual(self.propose(rows, direction="up").role, "scroll_up")
        rows = _panel(self.image, 52, 27)
        self.assertFalse(list_view.matches(self.image, up, rows[1:]))
        self.assertIsNone(self.propose(rows, direction="up"))
        rows[2] = ("夜行船", rows[2][1], .98)
        self.assertEqual(self.propose(rows).role, "find")
        # 终态要求选择时，禁止拿查找定位冒充已选择。
        self.goal = Goal("item", "夜行船", "selected")
        self.assertIsNone(self.propose(rows))

    def test_list_unread_and_bad_direction(self):
        """截断或未辨识的区域与滚动区交叠时，不能把首批行当作完整列表。"""
        from nowtime.adapters.vision.ocr.coverage import Labels
        rows = _panel(self.image, 52, 27)
        self.assertIsNone(self.propose(rows, direction="other"))
        with self.assertRaises(DesktopError):
            self.propose(Labels(rows, [rows[2][1]], (0, 0, *self.image.size)))

    def test_wrong_region_and_false_direction(self):
        """拒绝跨面板、包含整页、缺失滑槽的候选；重新检查滑块是否已到底。"""
        rows = _panel(self.image, 81, 63)
        target = self.propose(rows)
        l, t, r, b = target.box
        for box in ((0, 0, *self.image.size), (l, t, r-34, b), (l-70, t, r, b)):
            self.assertFalse(list_view.matches(self.image, pixels.Target("scroll_down", "list", box), rows[1:]))
        changed = _panel(self.image, 81, 63, offset=2)
        self.assertFalse(list_view.matches(self.image, target, changed[1:]))

    def test_local_review_reads_the_proposed_strip_again(self):
        """完整列表中心是空白，局部复核仍须重新看到同帧滑槽和可信行。"""
        rows = _panel(self.image, 81, 63)
        target = self.propose(rows)
        self.read.return_value = rows[1:]
        visual_labels.check(self.image, target, self.goal, self.grant)
        self.read.assert_called_with(self.image, target.box, self.grant)
        self.read.return_value = [*rows[1:4], ("确认", rows[4][1], .99)]
        with self.assertRaises(DesktopError):
            visual_labels.check(self.image, target, self.goal, self.grant)

    def test_task_and_authorization_boundary(self):
        """普通查找、选择工具、撤销视觉及用户接管均不应自动读图或产生动作。"""
        for goal in (Goal("find", "文件入口", "located"), Goal("tool", "裁切", "selected")):
            self.assertIsNone(list_view.proposal(self.image, goal, self.grant))
        self.grant.options.source.vision = False
        self.assertIsNone(list_view.proposal(self.image, self.goal, self.grant))
        self.read.assert_not_called()
        self.grant.options.source.vision = True
        self.grant.check.side_effect = [None, Takeover("接管")]
        with self.assertRaises(Takeover):
            self.propose(_panel(self.image, 22, 42))
