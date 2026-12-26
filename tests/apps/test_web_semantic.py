"""仅用合成渲染区和只读提供者检查在线规划的网页手势转换。"""

from contextlib import nullcontext
from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.browser import controls
from nowtime.adapters.apps.browser.handler import BrowserHandler
from nowtime.adapters.windows import controls as uia, foreground as d
from nowtime.adapters.windows.input_focus import Routing
from nowtime.application.conversation.turns import proposal
from nowtime.core.observation import Control, DesktopError, Snapshot


class WebSemanticTests(TestCase):
    """允许访问模拟窗口，不允许转换环节提交任何输入。"""

    def setUp(self):
        self.handler = BrowserHandler()
        self.slider = Control(50015, "滑块", "强度", (-840, 180, -420, 200), (9,),
                              True, False, range_value=0)
        self.snap = Snapshot(10, "测试页", 20, (-1000, -300, 1, 701), (self.slider,), "local", monotonic())
        self.viewport = (-980, -80, -20, 700)
        self.handles = [55]
        self.session = Mock(hwnd=10, pid=20, stalled=False, navigated_at=0)
        self.session.ready.is_set.return_value = True
        self.session.closed.is_set.return_value = False
        self.browser = self.enterContext(patch.object(controls, "is_browser", return_value=True))
        self.lookup = self.enterContext(patch.object(controls.web_session, "find", return_value=self.session))
        self.focus = self.enterContext(patch.object(controls.input_focus, "current", return_value=Routing(6, 7, 0)))
        self.enterContext(patch.object(controls.gui, "EnumChildWindows",
                                       side_effect=lambda _, fn, arg: [fn(h, arg) for h in self.handles]))
        self.enterContext(patch.object(controls.gui, "GetClassName", return_value=controls._RENDERER))
        self.enterContext(patch.object(controls.gui, "IsWindowVisible", return_value=True))
        self.enterContext(patch.object(d, "within", return_value=True))
        self.enterContext(patch.object(d, "_rect", side_effect=lambda _: self.viewport))
        self.enterContext(patch.object(d, "_session", return_value=nullcontext(Mock())))
        self.enterContext(patch.object(uia, "guard"))
        self.hit = self.enterContext(patch.object(uia, "recipient", return_value=55))
        self.find = self.enterContext(patch.object(uia, "find"))
        self.renderer = self.enterContext(patch.object(controls, "_renderer", return_value=55))
        self.provider = Mock(CurrentMinimum=-20, CurrentMaximum=60, CurrentValue=0, CurrentIsReadOnly=False)
        self.enterContext(patch.object(uia, "pattern", return_value=self.provider))
        self.addCleanup(self.session.invoke.assert_not_called)
        self.addCleanup(self.provider.SetValue.assert_not_called)

    def test_scroll_uses_renderer_without_document(self):
        """即使 UIA 未列出 Document 也按真实渲染区定位，禁止使用浏览器工具栏。"""
        target = self.handler.prepare_semantic(self.snap, dict(type="page_scroll", steps=-2))
        self.assertEqual(target, {"type": "scroll", "steps": -2, "x": 500, "y": 610})
        d.describe(self.snap, target)
        self.find.assert_not_called()

    def test_drag_uses_measured_range(self):
        """非零下界及负屏幕坐标。滑块当前在四分之一处，拖至中点。"""
        target = self.handler.prepare_semantic(self.snap, dict(type="drag_slider", id=1, fraction=.5))
        self.assertEqual(target, dict(type="drag", x=270, y=490, to_x=370, to_y=490))
        self.assertEqual(proposal(self.snap, target, autonomous=True).action, target)
        self.find.assert_called_once()

    def test_scroll_matches_original_direction_and_amount(self):
        """页面滚动不能从模型获得原话没有给出的方向、滚动量或其它容器。"""
        for words, steps in (("向下滚动页面", -1), ("请将网页向上滚动2格", 2),
                             ("页面向下滚动三格", -3), ("向上滚动页面。", 1)):
            with self.subTest(words=words):
                action = dict(type="page_scroll", steps=steps)
                self.assertEqual(self.handler.prepare_semantic(self.snap, action, words)["steps"], steps)
        for words, steps in (("向下滚动页面", 1), ("向下滚动页面", -2), ("向下滚动分类", -1),
                             ("页面向上滚动2格", 1), ("不要向下滚动页面", -1), ("滚动页面", -1),
                             ("向上滚动页面", True), ("向下滚动页面并点击按钮", -1), ("", -1)):
            with self.subTest(words=words, steps=steps):
                action = dict(type="page_scroll", steps=steps)
                self.assertIsNone(self.handler.prepare_semantic(self.snap, action, words))

    def test_drag_must_bind_exact_slider_and_position(self):
        """拒绝模型改目标、改比例或在重名控制中任选一个。"""
        action = dict(type="drag_slider", id=1, fraction=.5)
        for words in ("拖动强度滑块到中间", "请把强度滑块拖到50%", "拖动强度至一半。"):
            with self.subTest(words=words):
                self.assertEqual(self.handler.prepare_semantic(self.snap, action, words)["to_x"], 370)
        for words in ("拖动强度滑块到20%", "拖动峰值强度滑块到中间", "拖动强度滑块到50",
                      "不要拖动强度滑块到中间", "拖动强度滑块", "设置强度为50%", "拖动强度滑块到中间再下滚"):
            with self.subTest(words=words):
                self.assertIsNone(self.handler.prepare_semantic(self.snap, action, words))
        words = "拖动强度滑块到中间"
        for invalid in (dict(fraction=.7), dict(id=3), dict(x=200)):
            self.assertIsNone(self.handler.prepare_semantic(self.snap, dict(action, **invalid), words))
        for label in ("强度", "强度滑块"):
            other = replace(self.slider, name=label, runtime_id=(10,), enabled=False)
            snap = replace(self.snap, controls=(self.slider, other))
            self.assertIsNone(self.handler.prepare_semantic(snap, action, words))

    def test_quantized_point_must_stay_on_original_slider(self):
        """超宽客户区上舍入后的端点可能越过小滑块，不得改指旁边的控件。"""
        self.viewport = (0, 40, 8001, 900)
        small = replace(self.slider, box=(2, 101, 222, 105))
        snap = replace(self.snap, rect=(0, 0, 8001, 1001), controls=(small,))
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(snap, dict(type="drag_slider", id=1, fraction=0))

    def test_unrelated_and_unmanaged(self):
        """普通指令交给其他工具。非协作页面、无本地视觉或目标已接管时不能扩大范围。"""
        self.assertIsNone(self.handler.prepare_semantic(self.snap, dict(type="click", id=1)))
        self.lookup.assert_not_called()
        action = dict(type="page_scroll", steps=-1)
        self.browser.return_value = False
        self.assertIsNone(self.handler.prepare_semantic(self.snap, action))
        self.browser.return_value = True
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(replace(self.snap, image=None), action)
        self.focus.return_value = Routing(10, 11, 0)
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(self.snap, action)
        self.lookup.return_value = None
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(self.snap, action)

    def test_closed_schema(self):
        """拒绝额外字段、无效数值、错误编号与模型自选坐标。"""
        for action in (dict(type="page_scroll", steps=1, x=100), dict(type="page_scroll", steps=0),
                       dict(type="page_scroll", steps=True), dict(type="page_scroll", steps=-7),
                       dict(type="drag_slider", id=2, fraction=.5), dict(type="drag_slider", id=1, fraction=2),
                       dict(type="drag_slider", id=1, fraction=float("nan")),
                       dict(type="drag_slider", id=1, fraction=False),
                       dict(type="drag_slider", id=1, fraction=.5, value=8)):
            with self.subTest(action=action), self.assertRaises(DesktopError):
                self.handler.prepare_semantic(self.snap, action)

    def test_changed_renderer_and_state(self):
        """身份、方向、当前值或页面范围变化时拒绝生成拖动。"""
        action = dict(type="drag_slider", id=1, fraction=.5)
        for change in (dict(role=50016), dict(blocked=True), dict(enabled=False),
                       dict(box=(-540, -200, -140, -185)), dict(box=(-900, 100, -880, 280)),
                       dict(range_value=12), dict(range_value=None)):
            snap = replace(self.snap, controls=(replace(self.slider, **change),))
            with self.subTest(change=change), self.assertRaises(DesktopError):
                self.handler.prepare_semantic(snap, action)
        self.renderer.return_value = 22
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(self.snap, action)
        self.renderer.return_value = 55
        self.provider.CurrentMaximum = self.provider.CurrentMinimum
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(self.snap, action)

    def test_missing_or_ambiguous_surface(self):
        """禁止在多个渲染区中猜测或退回整个客户区。"""
        action = dict(type="page_scroll", steps=1)
        for self.handles in ([], [55, 56]):
            with self.assertRaises(DesktopError):
                self.handler.prepare_semantic(self.snap, action)
        self.handles = [55]
        self.hit.return_value = 10
        with self.assertRaises(DesktopError):
            self.handler.prepare_semantic(self.snap, action)
