"""在内存中绘制普通像素画布。替换系统接口，不打开窗口、不发出桌面输入。"""

import unittest
from contextlib import nullcontext
from dataclasses import replace
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.vision import shapes
from nowtime.adapters.windows import canvas
from nowtime.core.observation import DesktopError, Takeover


def _scene(x=80, y=90, marked="", extra=()):
    """不同颜色与形状使用固定像素尺寸，选框与真实视觉特征独立绘制。"""
    image = Image.new("RGB", (480, 310), "#f0f0f0")
    draw = ImageDraw.Draw(image)
    red = (x-24, y-24, x+23, y+23)
    blue = (342, 53, 403, 114)
    draw.ellipse(red, fill="#da2929")
    draw.rectangle(blue, fill="#2455ed")
    for cx, cy in extra:
        draw.ellipse((cx-24, cy-24, cx+23, cy+23), fill="#da2929")
    if marked:
        l, t, r, b = red if marked == "红" else blue
        draw.rectangle((l-5, t-5, r+5, b+5), outline="black", width=3)
    return image


class CanvasOperations(unittest.TestCase):
    """指令解析与路径判断完全使用用户指定的几何关系。"""

    def test_parse(self):
        """逐条保留先后、位移和方位，形状别名归一化。"""
        self.assertEqual(canvas.parse("在共享的画布上，从左到右告诉我所有图形的颜色。"), ())
        ops = canvas.parse("请帮我在画布上依次选中最左红圆、蓝色方块、绿色长方形，然后把红圆向下移动 120 像素。")
        self.assertEqual([op.label for op in ops], [
            "选中最左红色圆形", "选中蓝色正方形", "选中绿色矩形", "将红色圆形向下拖动120像素"])
        self.assertEqual(ops[-1].delta, (0, 120))
        moves = (("左", 16, (-16, 0)), ("上", 500, (0, -500)), ("右", 80, (80, 0)))
        for direction, distance, expected in moves:
            op, = canvas.parse(f"画布上将紫色三角形向{direction}拖拽{distance}像素")
            self.assertEqual(op.delta, expected)

    def test_reject_other_intents(self):
        """不能把询问、否定、额外操作或不确定距离解释为图形授权。"""
        for words in (
            "不要在画布上选中红圆", "画布上选中红圆吗？", "在画布中点击红圆，然后保存",
            "在画布上选中红色圆形，点击 123,456", "在画布中选中所有形状", "画布上删除蓝色方块",
            "把红圆向左拖动15像素", "把红圆向左拖动501像素", "把红圆向左拖动-25像素",
            "把红圆向右拖动10厘米", "画布上依次选择红圆、蓝圆、青圆、绿圆、紫圆、橙圆、粉圆",
        ):
            with self.subTest(words=words), self.assertRaises(DesktopError):
                canvas.parse(words)

    def test_same_color(self):
        """同色同形必须有唯一的方位极值，不能把相同列的两个项目按扫描顺序消歧。"""
        items = shapes.detect(_scene(extra=[(80, 220), (223, 132)]))
        for side, expected in (("", None), ("最左", None), ("最右", (223, 132)),
                               ("最上", (80, 90)), ("最下", (80, 220))):
            op, = canvas.parse(f"在画布上选中{side}红圆")
            target = op.locate(items)
            self.assertEqual(target.center if target else None, expected)

    def test_corridor(self):
        """移动前检查整块图形经过的区域，不能抹掉紧邻图形或圆角空隙里的障碍。"""
        image = _scene()
        short, = canvas.parse("把红圆向右拖动130像素")
        target = short.locate(shapes.detect(image))
        self.assertTrue(canvas._clear(image, target, short))
        self.assertTrue(canvas._clear(_scene(marked="红"), target, short))
        for direction, pixels in (("左", 48), ("上", 71), ("右", 310), ("下", 200)):
            op, = canvas.parse(f"把红圆向{direction}拖动{pixels}像素")
            self.assertFalse(canvas._clear(image, target, op))
        for at in ((109, 90), (56, 66), (180, 115), (212, 99)):
            obscured = image.copy()
            ImageDraw.Draw(obscured).point(at, fill="black")
            self.assertFalse(canvas._clear(obscured, target, short))
        self.assertEqual(image, _scene())

    def test_exact_motion(self):
        """允许前后位置重叠及旧框消失，拒绝复制、位移不足、邻域残留及图形内部变化。"""
        image = _scene()
        for step in (16, 130):
            op, = canvas.parse(f"把红圆向右拖动{step}像素")
            target = op.locate(shapes.detect(image))
            moved = _scene(x=80+step, marked="红")
            for state in ("", "红", "蓝"):
                self.assertTrue(canvas._moved(_scene(marked=state), moved, target, op))
            self.assertFalse(canvas._moved(image, _scene(x=79+step), target, op))
            for at in ((80+step, 90), (111+step, 90), (368, 80)):
                corrupted = moved.copy()
                ImageDraw.Draw(corrupted).point(at, fill="#bb1234")
                self.assertFalse(canvas._moved(image, corrupted, target, op))
        self.assertFalse(canvas._moved(image, _scene(extra=[(210, 90)]), target, op))

    def test_recipient_window_and_control(self):
        """负坐标屏幕也要按客户区偏移命中，拖动不能跨过其它控件或误入别的进程。"""
        op, = canvas.parse("把红圆向右拖动130像素")
        target = op.locate(shapes.detect(_scene()))
        snap = SimpleNamespace(hwnd=42, pid=85, rect=(-520, 40, -40, 350))
        api, stop = Mock(), Mock()
        api.ElementFromHandle.return_value.CurrentControlType = 50032
        self.enterContext(patch.object(canvas.controls, "recipient", return_value=42))
        self.enterContext(patch.object(canvas.controls, "safe"))
        pid = self.enterContext(patch.object(canvas.win32process, "GetWindowThreadProcessId"))
        pid.return_value = 1, 85
        actual = canvas._recipient(api, snap, [], target, op, stop)
        self.assertEqual(actual, (42, (-440, 130), (-310, 130)))
        node = SimpleNamespace(box=(-370, 112, -352, 144), role=50000, name="按钮", enabled=True, blocked=False)
        outside = [SimpleNamespace(box=(-150, 112, -100, 144))] * 128
        self.assertEqual(canvas._recipient(api, snap, outside, target, op, stop), actual)
        with self.assertRaises(DesktopError):
            canvas._recipient(api, snap, [*outside, node], target, op, stop)
        pid.return_value = 1, 86
        with self.assertRaises(DesktopError):
            canvas._recipient(api, snap, [], target, op, stop)

    def test_capture_checks_full_window_twice(self):
        """原图前后都使用完整检查，焦点不一致时不放行。"""
        snap, stop = SimpleNamespace(hwnd=42, rect=(0, 0, 480, 310)), Mock()
        app = SimpleNamespace(snap=snap, stop=stop)
        row = canvas.d.Control(50000, "按钮", "定位", (20, 25, 40, 45), (1,), True, False)
        with (patch.object(canvas.controls, "guard"),
              patch.object(canvas.d, "_client_pixels", return_value=_scene()),
              patch.object(canvas.d, "_scan", side_effect=[(row,), (replace(row, focused=True),)]) as scan):
            with self.assertRaises(Takeover):
                canvas.Canvas._capture(app, Mock())
            self.assertEqual(scan.call_count, 2)
            self.assertTrue(all(c.kwargs == {"complete": True, "stop": stop} for c in scan.call_args_list))


class DragReleaseTests(unittest.TestCase):
    """停止后的抬起只释放已经按下的消息，不能把图形送往尚未到达的位置。"""

    def test_interrupted_segment(self):
        """分别在第一段和最后一段出现接管，或最后一次移动超时。"""
        b = canvas.background
        gui = self.enterContext(patch.object(b, "gui"))
        gui.ScreenToClient.side_effect = lambda hwnd, point: point
        gui.IsWindow.return_value = True
        self.enterContext(patch.object(b.d, "within", return_value=True))
        self.enterContext(patch.object(b.d, "_checkpoint"))
        self.enterContext(patch.object(b.d, "begin_input"))
        self.enterContext(patch.object(b.uia, "guard"))
        self.enterContext(patch.object(b.uia, "recipient", return_value=82))
        self.enterContext(patch.object(b.win32process, "GetWindowThreadProcessId", return_value=(1, 2)))
        self.enterContext(patch("nowtime.application.actions.pointer.progress"))
        send = self.enterContext(patch.object(b, "_message"))
        for segment, timeout in ((1, False), (12, False), (12, True)):
            with self.subTest(segment=segment, timeout=timeout):
                send.reset_mock()
                if timeout:
                    send.side_effect = [None]*12 + [DesktopError("未受理"), None]
                    check = Mock()
                else:
                    check = Mock(side_effect=[None]*(segment-1) + [Takeover("用户切入")])
                with self.assertRaises(DesktopError):
                    b._drag(SimpleNamespace(hwnd=82), 82, (15, 20), (15, 140), (), None, check=check)
                calls = [c.args for c in send.call_args_list]
                self.assertEqual(calls[0][1], b.wc.WM_LBUTTONDOWN)
                self.assertEqual(calls[-1], (82, b.wc.WM_LBUTTONUP, 0, b._packed(15, 20+10*(segment-1))))
                self.assertEqual(len(calls), segment+1+int(timeout))


class CanvasSurface(unittest.TestCase):
    """覆盖从实际候选、原话授权到重新观察及终态核验的闭环。"""

    def setUp(self):
        """所有系统交互均使用可计数的替身，规划与图像核验仍执行产品代码。"""
        self.snap = SimpleNamespace(hwnd=41, pid=83, rect=(-80, 12, 400, 322))
        source = SimpleNamespace(hwnd=41, pid=83, vision=False, follow=False)
        self.opts = SimpleNamespace(canvas=True, progressive=True, autonomous=True, source=source)
        self.stop = Mock(options=self.opts)
        self.image = _scene()
        self.enterContext(patch.object(canvas.d, "_actions", Lock()))
        self.enterContext(patch.object(canvas.d, "_session", side_effect=nullcontext))
        self.enterContext(patch.object(canvas.d, "_checkpoint"))
        self.enterContext(patch.object(canvas.d, "foreground_root", return_value=41))
        self.enterContext(patch.object(canvas, "input_focus"))
        capture = patch.object(canvas.Canvas, "_capture", return_value=(self.image, []))
        self.capture = self.enterContext(capture)
        self.enterContext(patch.object(canvas, "_recipient", return_value=(41, (0, 102), (130, 102))))
        self.click = self.enterContext(patch.object(canvas, "_select"))
        self.drag = self.enterContext(patch.object(canvas.background, "_drag"))

    def surface(self, words="画布上选中红色圆形"):
        """模拟已授权、仅本地解析的固定单窗口。"""
        return canvas.Canvas(self.snap, words, self.stop)

    def test_refuse_before_capture(self):
        """无授权、绑定身份变化及跟随窗口等不受支持的条件应在采图前被拒绝。"""
        for field, value in (("canvas", False), ("progressive", False), ("autonomous", False),
                             ("vision", True), ("follow", True), ("pid", 81), ("hwnd", 31)):
            obj = self.opts if hasattr(self.opts, field) else self.opts.source
            with self.subTest(field=field), patch.object(obj, field, value):
                with self.assertRaises(DesktopError):
                    self.surface()
        self.capture.assert_not_called()

    def test_read_only(self):
        """只读回传派生标签，禁止携带坐标、位图或额外输入。"""
        words = "在画布上从左到右告诉我图形的颜色"
        port = self.surface(words)
        self.assertEqual(port.observe(), {"从左到右": ["红色圆形", "蓝色正方形"], "选中": [],
                                          "已核实": [], "actions": []})
        port.verify_answer(["红色", "蓝色"])
        with self.assertRaises(ValueError):
            port.verify_answer(["蓝色", "红色"])
        with self.assertRaises(ValueError):
            port.perform("0", "", self.stop)
        self.capture.return_value = (_scene(extra=[(80, 220)]), [])
        with self.assertRaises(ValueError):
            self.surface(words).verify_answer(["红色", "红色", "蓝色"])
        self.click.assert_not_called()
        self.drag.assert_not_called()

    def test_select_and_move(self):
        """禁止重排或替换参数，实际选择后才允许下一次拖动。"""
        port = self.surface("在画布上选中蓝色方块，再将红圆向右拖动130像素")
        port.observe()
        for key, value in (("0", "200"), ("1", ""), ("2", "")):
            with self.assertRaises(ValueError):
                port.perform(key, value, self.stop)
        self.click.assert_not_called()
        self.drag.assert_not_called()
        blue, moved = _scene(marked="蓝"), _scene(x=210, marked="红")
        self.capture.side_effect = [(img, []) for img in (self.image, self.image, self.image, blue, blue, blue, moved)]
        port.perform("0", "", self.stop)
        self.assertEqual(port.observe()["选中"], ["蓝色正方形"])
        with self.assertRaises(ValueError):
            port.verify_answer([])
        port.perform("1", "", self.stop)
        self.assertEqual(port.observe()["选中"], ["红色圆形"])
        self.assertEqual(port.observe()["actions"], [])
        port.verify_answer([])
        self.click.assert_called_once()
        self.drag.assert_called_once()

    def test_change_before_commit(self):
        """选定后发生变化，无论是等待模型期间还是输入前均应让出。"""
        port = self.surface()
        port.observe()
        self.capture.return_value = (_scene(x=82), [])
        with self.assertRaises(Takeover):
            port.validate()
        with self.assertRaises(Takeover):
            port.perform("0", "", self.stop)
        self.click.assert_not_called()
        self.assertEqual(port.done, 0)

    def test_old_compositor_frame(self):
        """第一次返回旧画面，下一帧才出现用户平移时不提交。"""
        port = self.surface()
        port.observe()
        self.capture.side_effect = [(self.image, []), (_scene(x=110), [])]
        with self.assertRaises(Takeover):
            port.perform("0", "", self.stop)
        self.click.assert_not_called()

    def test_no_repeated_click(self):
        """原图已有选框时再点击可能反选，必须保持原有状态。"""
        self.capture.return_value = (_scene(marked="红"), [])
        port = self.surface()
        self.assertEqual(port.observe()["选中"], ["红色圆形"])
        with self.assertRaises((DesktopError, ValueError)):
            port.perform("0", "", self.stop)
        self.click.assert_not_called()

    def test_unverified(self):
        """无回读、选错图形或读数抛错都不能确认已完成，也不能再次点击。"""
        for after in (self.image, _scene(marked="蓝"), DesktopError("读取失败")):
            with self.subTest(failed=isinstance(after, Exception)):
                self.capture.side_effect = None
                port = self.surface()
                port.observe()
                self.click.reset_mock()
                reply = after if isinstance(after, Exception) else (after, [])
                self.capture.side_effect = [(self.image, [])]*2 + [reply]*8
                with self.assertRaises(DesktopError):
                    port.perform("0", "", self.stop)
                self.click.assert_called_once()
                self.assertEqual(port.done, 0)
                with self.assertRaises(ValueError):
                    port.verify_answer([])
                self.assertFalse(canvas.d._actions.locked())
                with self.assertRaises(DesktopError):
                    port.observe()
                with self.assertRaises(ValueError):
                    port.perform("0", "", self.stop)
                self.click.assert_called_once()
