"""Synthetic two-window display with a negative origin. No external input or capture."""

from nowtime.adapters.windows import monitors
import json
import unittest
from dataclasses import replace
from threading import Event
from time import monotonic
from unittest.mock import Mock, patch

from PIL import Image

from nowtime.adapters.models import tool_calls as deep_model
from nowtime.adapters.windows import displays, watch
from nowtime.application.modes import native_tools
from nowtime.application.actions import dispatch as operations
from nowtime.application import session as realtime
from nowtime.adapters.windows import foreground as d

RECT = (-500, -100, 500, 400)
SOURCE = watch.Source(monitor=19, interactive=True)
LEFT = watch._Layer(1, (0, 0, 500, 500), (101, "前窗"), True)
RIGHT = watch._Layer(2, (400, 0, 1000, 500), (102, "后窗"), True)
LAYERS = [LEFT, RIGHT]
BOX = {1: (-500, -100, 0, 400), 2: (-100, -100, 500, 400)}
NODES = {
    1: [d.Control(50000, "按钮", "预览", (-140, 100, -90, 140), (6,), True, False)],
    2: [
        d.Control(50000, "按钮", "被盖住的内容", (-70, -30, -10, 30), (7,), True, False),
        d.Control(50002, "复选框", "显示行号", (180, 110, 250, 180), (8,), True, False, False),
    ],
}


def screen(mask=None):
    mask = mask if mask is not None else Image.new("L", (1000, 500))
    with (
        patch.object(d, "_rect", side_effect=BOX.get),
        patch.object(d, "_target", side_effect=lambda h: LAYERS[h - 1].identity),
        patch.object(d, "_scan", side_effect=lambda _, h, *a: NODES[h]),
    ):
        snap = displays.catalog(object(), 19, RECT, "测试屏幕", monotonic(), LAYERS, mask, Event())
        return displays.present(snap, Image.new("RGB", mask.size, "white"))


class DisplayTests(unittest.TestCase):
    def test_control_visibility_and_remap(self):
        snap = screen()
        data = json.loads(snap.text)
        self.assertEqual([c["窗口"] for c in data["控件"]], ["前窗", "后窗"])
        self.assertNotIn("被盖住", snap.text)
        window, a = displays.bind(snap, dict(type="click", id=2))
        self.assertEqual((window.hwnd, a), (2, dict(type="click", id=1)))
        self.assertTrue(d.auto_allowed(window, a))

    def test_negative_origin_and_local_point(self):
        snap = screen()
        a = dict(type="scroll", x=726, y=513, steps=-2)
        window, local = displays.bind(snap, a)
        self.assertEqual(window.hwnd, 2)
        self.assertEqual(d._point(snap, a), d._point(window, local))
        self.assertNotEqual(local["x"], a["x"])

    def test_file_name_cell(self):
        """右侧日期被面板遮住时仍可按完整名称定位，名称被挡时不提供项目。"""
        row = d.Control(50007, "列表项目", "样本.txt", (-460, 10, -20, 45), (7,), True,
                        False, selected=True, name_cell=(20, 4, 160, 31))
        mask = Image.new("L", (1000, 500))
        mask.paste(255, (220, 100, 480, 160))
        with patch.dict(NODES, {1: [row]}):
            snap = screen(mask)
            target, _ = displays.bind(snap, dict(type="open", id=1))
            self.assertEqual(target.controls[0], row)
            self.assertEqual(row.center, (-370, 27))
            self.assertIn(row, displays.stable_regions(snap, mask, {1, 2}).controls)
            mask.paste(255, (195, 115, 230, 132))
            self.assertNotIn(row, displays.stable_regions(snap, mask, {1, 2}).controls)
            self.assertNotIn(row, screen(mask).controls)

    def test_no_cross_window_drag_or_global_keys(self):
        snap = screen()
        for a in [dict(type="drag", x=200, y=150, to_x=790, to_y=330), dict(type="key", key="down")]:
            with self.assertRaises(d.DesktopError):
                displays.bind(snap, a)

    def test_masked_points_and_paths(self):
        mask = Image.new("L", (1000, 500))
        mask.paste(255, (80, 40, 250, 300))
        snap = screen(mask)
        with self.assertRaises(d.DesktopError):
            snap.at((-395, 20))
        with self.assertRaises(d.DesktopError):
            displays.bind(snap, dict(type="drag", x=35, y=200, to_x=350, to_y=202))
        mask.paste(255, (0, 0, 1000, 500))
        self.assertFalse(screen(mask).controls)

    def test_changed_binding_even_when_pixels_and_control_look_identical(self):
        snap = screen()
        r = snap.regions[1]
        new = replace(snap, regions=(snap.regions[0], replace(r, client=replace(r.client, pid=290))))
        for a in (dict(type="click", id=2), dict(type="click", x=750, y=200)):
            self.assertTrue(displays.same_binding(snap, snap, a))
            self.assertFalse(displays.same_binding(snap, new, a))
            self.assertFalse(displays.same_binding(snap, replace(snap, monitor=3), a))

    def test_monitor_authorization_and_native_tool_ticket(self):
        with self.assertRaises(ValueError):
            realtime.Options(SOURCE)
        with self.assertRaises(ValueError):
            realtime.Options(watch.Source(monitor=19), operate=True)
        with self.assertRaises(ValueError):
            realtime.Options(SOURCE, operate=True, auto=True, autonomous=True)
        feed = Mock()
        snap = screen()
        frame = watch.Frame(1, snap.created, True, snap.image, snap.text, snap, RECT, snap.title)
        feed.latest.return_value = frame
        feed.history.return_value = ()
        s = realtime.Session(
            realtime.Options(SOURCE, operate=True, autonomous=True), Mock(), lambda *_: feed
        )
        self.addCleanup(s.close)
        self.assertFalse(s.owns(replace(snap, monitor=2)))
        self.assertFalse(s.owns(snap.regions[0].client))
        current, history = s.frame_for_turn(Event(), 0)
        payload = deep_model._payload(current, history, "请打开显示行号", [], [], True)
        self.assertIn("后台自主操作", payload["messages"][0]["content"])
        self.assertNotIn("reference", str(payload))
        gate = native_tools.Gate(s)
        gate.arm("请打开显示行号")
        args = dict(type="click", id=2, ticket=gate.observe()["ticket"])
        self.assertEqual(gate.propose(args).snapshot, snap)
        with self.assertRaises(d.DesktopError):
            gate.propose(args)

    def test_task_limited_read_only_screen_has_no_control_catalog(self):
        """定稿后只按所选显示器读取遮罩画面。只读授权不收集可点击对象。"""
        source = replace(SOURCE, interactive=False, title="测试屏幕")
        s = realtime.Session(realtime.Options(source, once=True), Mock())
        self.addCleanup(s.close)
        with (patch.object(monitors, "monitor", return_value=(RECT, source.title)),
              patch.object(d, "_session"),
              patch.object(watch, "_layers", return_value=LAYERS),
              patch.object(monitors, "protected", return_value=False),
              patch.object(watch, "_monitor_pixels", return_value=Image.new("RGB", (1000, 500))) as pixels,
              patch.object(displays, "catalog", side_effect=AssertionError("只读屏幕不能枚举操作对象"))):
            s.start()
            pixels.assert_not_called()
            s.begin("请核对画面")
            current, _ = s.frame_for_turn(Event(), 0)
            self.assertIsNone(current.snapshot)
            self.assertTrue(current.image)
            self.assertNotIn("控件", current.text)
            s.clarify("哪一区域？", ())
            with self.assertRaises(d.DesktopError):
                s.frame_for_turn(Event(), 0)
            pixels.assert_called_once()

    def test_post_capture_mask_and_motion(self):
        layer = watch._Layer(1, (0, 0, 1000, 500), (101, "前窗"), True)
        with (
            patch.object(monitors, "monitor", return_value=(RECT, "测试屏幕")),
            patch.object(watch, "_layers", return_value=[layer]) as layers,
            patch.object(monitors, "protected", side_effect=(False, True)) as protected,
            patch.object(watch, "_monitor_pixels", side_effect=lambda _: Image.new("RGB", (1000, 500))),
            patch.object(d, "_rect", return_value=BOX[1]),
            patch.object(d, "_target", return_value=layer.identity),
            patch.object(d, "_scan", return_value=NODES[1]),
        ):
            with self.assertRaises(d.FrameMoved):
                watch._screen(None, SOURCE, RECT, Event(), 1)
            protected.side_effect = None
            protected.return_value = False
            layers.side_effect = ([layer], [])
            with self.assertRaises(d.FrameMoved):
                watch._screen(None, SOURCE, RECT, Event(), 2)
            layers.side_effect = None
            frame = watch._screen(None, replace(SOURCE, interactive=False), RECT, Event(), 3)
            self.assertIsNone(frame.snapshot)
            self.assertNotIn("前窗", frame.text)

    def test_local_motion_masks_only_changed_regions(self):
        """局部浮层移动时两端均不可点击，其他稳定窗口仍可操作。"""
        cover = watch._Layer(8, (30, 30, 60, 60), None)
        moved = replace(cover, box=(330, 180, 450, 280))
        with (
            patch.object(monitors, "monitor", return_value=(RECT, "合成屏幕")),
            patch.object(watch, "_layers", side_effect=([cover, *LAYERS], [moved, *LAYERS])),
            patch.object(monitors, "protected", return_value=False),
            patch.object(watch, "_monitor_pixels", return_value=Image.new("RGB", (1000, 500))),
            patch.object(d, "_rect", side_effect=BOX.get),
            patch.object(d, "_target", side_effect=lambda h: LAYERS[h - 1].identity),
            patch.object(d, "_scan", side_effect=lambda _, h, *a: NODES[h]),
        ):
            snap = watch._screen(None, SOURCE, RECT, Event(), 2).snapshot
        self.assertEqual([n.name for n in snap.controls], ["显示行号"])
        self.assertEqual(displays.bind(snap, dict(type="click", id=1))[0].hwnd, 2)
        for point in ((-460, -60), (-120, 115)):
            with self.assertRaises(d.DesktopError):
                snap.at(point)

    def test_revalidate_occlusion_before_dispatch(self):
        snap = screen()
        window, a = displays.bind(snap, dict(type="click", x=712, y=261))
        with (
            patch.object(monitors, "monitor", return_value=(RECT, "测试屏幕")),
            patch.object(monitors, "protected", return_value=False),
            patch.object(d, "_rect", return_value=window.rect),
            patch.object(d, "_target", return_value=RIGHT.identity),
            patch.object(d.gui, "WindowFromPoint", return_value=20),
            patch.object(d.gui, "GetAncestor", return_value=1) as ancestor,
        ):
            with self.assertRaises(d.DesktopError):
                displays.materialize(snap, window, a, Event())
            ancestor.return_value = 2
            self.assertIsNotNone(displays.materialize(snap, window, a, Event()).image)
            with self.assertRaises(d.DesktopError):
                displays.materialize(replace(snap, reference=b""), window, a, Event())

    def test_receipt_does_not_echo_typed_text(self):
        text = operations.receipt("窗口「示例」\n点击 #8 编辑「正文」并输入\n不要展示这句话")
        self.assertEqual(text, "已填写「正文」")
