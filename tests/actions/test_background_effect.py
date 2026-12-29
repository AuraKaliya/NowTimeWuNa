"""合成 UIA 按钮、文本、选择和窗口消息。全程禁止系统输入。"""

from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as wc

from nowtime.adapters.windows import background as bg, controls as uia, input_focus
from nowtime.application.actions.execution import ExecutionContext
from nowtime.core import observation as obs


class BackgroundEvidence(TestCase):
    def setUp(self):
        """复用同一个模拟控件，独立标记写入与回读。"""
        self.item = obs.Control(50002, "复选框", "显示网格", (10, 10, 61, 61), (5, 26), True, False, checked=False)
        self.snap = obs.Snapshot(11, "示例", 18, (0, 0, 100, 100), (self.item,), "frame", monotonic())
        self.context = ExecutionContext("example", Event(), None)
        self.api = Mock()
        self.ui = Mock(CurrentControlType=50002, CurrentNativeWindowHandle=0, CurrentIsEnabled=True,
                       CurrentIsPassword=False, CurrentIsOffscreen=False, CurrentName=self.item.name, CurrentClassName="")
        self.ui.GetRuntimeId.return_value = self.item.runtime_id
        self.state = 0
        self.ui.GetCurrentPropertyValueEx.side_effect = lambda *_: self.state
        self.provider = Mock(CurrentIsSelected=False, CurrentIsReadOnly=False, CurrentValue="")
        self.route = input_focus.Routing(88, 89, 0)
        self.api.ElementFromHandle.return_value = self.ui
        traps = (bg.d, "_send"), (bg.d, "activate"), (bg.gui, "SetForegroundWindow"), (bg.d.win32api, "SetCursorPos")
        for owner, name in traps:
            self.enterContext(patch.object(owner, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(bg.d, "_UI"))
        self.enterContext(patch.object(bg.d, "_session", side_effect=lambda: nullcontext(self.api)))
        self.enterContext(patch.object(bg.d, "_compare_points"))
        self.scan = self.enterContext(patch.object(bg.d, "_scan", return_value=(self.item,)))
        self.enterContext(patch.object(bg.d, "foreground_root", side_effect=lambda h: h))
        self.enterContext(patch.object(bg.d, "within", side_effect=lambda h, n: n == h))
        self.route_now = self.enterContext(patch.object(input_focus, "current", return_value=self.route))
        self.enterContext(patch("nowtime.adapters.windows.foreground.is_browser", return_value=False))
        self.enterContext(patch.object(bg.explorer_controls, "explorer", return_value=False))
        self.enterContext(patch.object(uia, "find", return_value=self.ui))
        self.enterContext(patch.object(uia, "recipient", return_value=11))
        self.enterContext(patch.object(uia, "pattern", return_value=self.provider))
        self.guard = self.enterContext(patch.object(uia, "guard"))
        self.message = self.enterContext(patch.object(bg, "_message", side_effect=AssertionError("不允许原生消息")))

    def run_action(self, action, **changes):
        """通过公开后台入口，保留动作校验与真实提交许可。"""
        item = replace(self.item, **changes)
        self.ui.CurrentControlType = item.role
        return bg.execute(replace(self.snap, controls=(item,)), action, self.context)

    def test_restricted_window_rejected_before_background_input(self):
        """受限窗口既不能按编号执行，也不能通过坐标命中绕过。"""
        with patch.object(bg.d, "is_browser", return_value=True):
            for action in [dict(type="click", id=1), dict(type="click", x=300, y=300)]:
                with self.assertRaisesRegex(obs.DesktopError, "逐步确认"):
                    self.run_action(action)
        self.guard.assert_not_called()
        self.provider.Toggle.assert_not_called()
        self.message.assert_not_called()
        self.assertEqual(self.context.submission, "未发出")

    def test_coordinate_only_reports_controllable_failures(self):
        """空白、重叠、更换重新观察，保护字段一律停止。"""
        other = replace(self.item, runtime_id=(5, 27))
        for controls, reason in (((), "missing_control"), ((self.item, other), "ambiguous_control"),
                                 ((other,), "changed_control")):
            self.scan.return_value = controls
            with self.assertRaises(obs.DesktopError) as raised:
                self.run_action(dict(type="click", x=300, y=300))
            self.assertEqual(getattr(raised.exception, "reason", None), reason)
        self.scan.return_value = (self.item, replace(other, blocked=True))
        with self.assertRaises(obs.DesktopError) as raised:
            self.run_action(dict(type="click", x=300, y=300))
        self.assertFalse(hasattr(raised.exception, "reason"))
        self.assertEqual(self.context.submission, "未发出")

    def test_coordinate_reads_back_the_same_toggle(self):
        """坐标命中必须走同一个语义接口并读取最终状态。"""
        self.provider.Toggle.side_effect = lambda: setattr(self, "state", 1)
        self.assertIs(self.run_action(dict(type="click", x=300, y=300)), True)
        self.provider.Toggle.assert_called_once_with()

    def test_selection_confirms_only_stable_identity(self):
        """目标变更时不把新对象的状态记成执行成功。"""
        def select():
            """模拟列表重排并复用界面节点。"""
            self.provider.CurrentIsSelected = True
            self.ui.GetRuntimeId.return_value = (5, 44)
        self.provider.Select.side_effect = select
        self.assertIsNot(self.run_action(dict(type="click", id=1), role=50007, selected=False), True)
        self.assertEqual(self.context.submission, "可能已发出")
        self.provider.Select.assert_called_once_with()

    def test_state_requests_are_idempotent(self):
        """已勾、已选不提交动作，仅核实已有状态。"""
        self.state = 1
        self.assertTrue(self.run_action(dict(type="set_checked", id=1, checked=True), checked=True))
        self.provider.CurrentIsSelected = True
        self.assertTrue(self.run_action(dict(type="select", id=1), role=50019, selected=True))
        self.assertEqual(self.context.submission, "未发出")
        self.provider.Toggle.assert_not_called()
        self.provider.Select.assert_not_called()

    def test_unchanged_toggle_cannot_imply_success(self):
        """提供者无响应仅留下已提交事实，不自动再点。"""
        self.assertIsNot(self.run_action(dict(type="click", id=1)), True)
        self.provider.Toggle.assert_called_once_with()
        self.assertEqual(self.context.submission, "可能已发出")

    def test_fill_reads_back_without_overwriting(self):
        """已有内容拒绝覆盖，首次填入时读回与原文逐字比对。"""
        self.provider.SetValue.side_effect = lambda text: setattr(self.provider, "CurrentValue", text)
        action = dict(type="type", id=1, text="测试")
        self.assertTrue(self.run_action(action, role=50004))
        with self.assertRaisesRegex(obs.DesktopError, "已有内容"):
            self.run_action(action, role=50004)
        self.provider.SetValue.assert_called_once_with("测试")

    def test_user_activity_wins_even_when_effect_unknown(self):
        """点击提供者报错的同时前台转向目标时，优先处理用户接管。"""
        self.provider.Toggle.side_effect = obs.DesktopError("结果不明")
        self.route_now.side_effect = [self.route, replace(self.route, foreground=self.snap.hwnd)]
        with self.assertRaises(obs.Takeover):
            self.run_action(dict(type="click", id=1))
        self.assertEqual(self.context.submission, "可能已发出")

    def test_lease_requires_stable_background(self):
        """最初检查结束后，目标窗口已拿到键盘时不能继续提交。"""
        self.route_now.return_value = replace(self.route, keyboard=self.snap.hwnd)
        with self.assertRaises(obs.Takeover):
            self.run_action(dict(type="click", id=1))
        self.provider.Toggle.assert_not_called()

    def test_text_only_scroll_checks_each_step_on_requested_axis(self):
        """纯文字观察按编号滚动同一列表，不借鼠标、不移动另一方向。"""
        self.snap = replace(self.snap, image=None)
        for direction, axis in (("scroll", "Vertical"), ("hscroll", "Horizontal")):
            previous = "Current" + axis + "ScrollPercent"
            setattr(self.provider, "Current" + axis + "lyScrollable", True)
            setattr(self.provider, previous, 64.0)
            self.provider.Scroll.side_effect = lambda *_: setattr(self.provider, previous,
                                                                  getattr(self.provider, previous) - 2.0)
            steps = -2 if axis == "Horizontal" else 2
            self.context = ExecutionContext(axis, Event(), None)
            self.assertTrue(self.run_action(dict(type=direction, id=1, steps=steps), role=50008))
            self.assertEqual(getattr(self.provider, previous), 60.0)
            self.assertEqual(self.context.submission, "可能已发出")
        self.assertEqual(self.provider.Scroll.call_count, 4)
        self.scan.assert_not_called()

    def test_partial_scroll(self):
        """第一格到达底部，只能确认一格且不得补发后两格。"""
        self.provider.CurrentVerticallyScrollable = True
        self.provider.CurrentVerticalScrollPercent = 99
        self.provider.Scroll.side_effect = lambda *_: setattr(self.provider, "CurrentVerticalScrollPercent", 100)
        confirmed = self.run_action(dict(type="scroll", id=1, steps=-3), role=50008)
        receipt = self.context.accepted(verified=confirmed is True)
        self.provider.Scroll.assert_called_once()
        self.assertEqual(receipt.effect, "部分生效")
        self.assertIn("1/3", receipt.message)

    def test_no_retry_after_noop_scroll(self):
        """不支持、无效果、接管都不能向其余窗口补发滚轮。"""
        self.provider.CurrentVerticallyScrollable = False
        action = dict(type="scroll", id=1, steps=3)
        with self.assertRaises(obs.DesktopError):
            self.run_action(action, role=50008)
        self.assertEqual(self.context.submission, "未发出")
        self.provider.CurrentVerticallyScrollable = True
        self.provider.CurrentVerticalScrollPercent = 32.0
        self.assertIsNot(self.run_action(action, role=50008), True)
        self.provider.Scroll.assert_called_once()
        self.assertEqual(self.context.submission, "可能已发出")

    def test_stop_between_scroll_increments(self):
        """首个滚动增量已写入，随后中断不再追加。"""
        self.provider.CurrentVerticallyScrollable = True
        self.provider.CurrentVerticalScrollPercent = 32.0

        def stop(*_):
            """首次提交后立即模拟用户打断。"""
            self.provider.CurrentVerticalScrollPercent = 34.0
            self.context.stop.set()

        self.provider.Scroll.side_effect = stop
        with self.assertRaises(obs.DesktopError):
            self.run_action(dict(type="scroll", id=1, steps=-3), role=50008)
        self.provider.Scroll.assert_called_once()

    def test_selection_and_toggle_read_back_changes(self):
        """状态动作必须对本次绑定对象生效。"""
        self.provider.Select.side_effect = lambda: setattr(self.provider, "CurrentIsSelected", True)
        self.assertTrue(self.run_action(dict(type="select", id=1), role=50019, selected=False))
        self.context = ExecutionContext("toggle", Event(), None)
        self.provider.Toggle.side_effect = lambda: setattr(self, "state", 1)
        self.assertTrue(self.run_action(dict(type="set_checked", id=1, checked=True)))

    def test_virtual_hover_requires_unique_child_and_preserves_unverified_receipt(self):
        """虚拟节点只能在已核验的接收窗口内悬停，消息返回并不证明出现提示。"""
        self.message.side_effect = None
        self.enterContext(patch.object(bg.gui, "ScreenToClient", return_value=(25, 25)))
        self.scan.return_value = (self.item, replace(self.item, runtime_id=(1, 2)))
        with self.assertRaises(obs.DesktopError):
            self.run_action(dict(type="hover", id=1))
        self.message.assert_not_called()
        self.scan.return_value = (self.item,)
        self.assertIsNot(self.run_action(dict(type="hover", id=1)), True)
        self.message.assert_called_once_with(11, wc.WM_MOUSEMOVE, 0, (25 << 16) + 25)
        self.assertEqual(self.context.submission, "可能已发出")

    def setup_edit(self):
        """模拟原生单行框，记录选区，不提供内容查询或按键消息。"""
        self.ui.CurrentNativeWindowHandle = 35
        self.enterContext(patch.object(bg.gui, "GetClassName", return_value="Edit"))
        self.style = self.enterContext(patch.object(bg.gui, "GetWindowLong", return_value=0))
        self.selection = (2, 2)
        self.writes = []

        def edit(handle, kind, wp, lp):
            """只允许查询长度、读选区和设置选区。"""
            self.assertEqual(handle, 35)
            if kind == wc.WM_GETTEXTLENGTH:
                return 14
            if kind == wc.EM_GETSEL:
                return self.selection[0] | self.selection[1] << 16
            self.assertEqual(kind, wc.EM_SETSEL)
            self.writes.append((wp, lp))
            self.selection = tuple(sorted((wp, lp)))
            return 0
        self.message.side_effect = edit

    def test_selection_uses_control_messages_only(self):
        """后台全选和首尾导航不能调用系统键盘或读取文字。"""
        self.setup_edit()
        for key, expected in (("ctrl+a", (0, 14)), ("home", (0, 0)), ("end", (14, 14)), ("end", (14, 14))):
            self.context = ExecutionContext(key, Event(), None)
            self.assertTrue(self.run_action(dict(type="key", id=1, key=key), role=50004))
            self.assertEqual(self.selection, expected)
        self.assertEqual(self.writes, [(0, 14), (0, 0), (14, 14)])
        self.assertEqual(self.context.submission, "未发出")

    def test_extend_only_with_unambiguous_anchor(self):
        """有选区时读不到锚点方向，拒绝猜测再次扩选。"""
        self.setup_edit()
        self.assertTrue(self.run_action(dict(type="key", id=1, key="shift+home"), role=50004))
        self.assertEqual(self.writes, [(2, 0)])
        self.context = ExecutionContext("second", Event(), None)
        with self.assertRaises(obs.DesktopError):
            self.run_action(dict(type="key", id=1, key="shift+end"), role=50004)
        self.assertEqual(self.context.submission, "未发出")
        self.selection = (6, 6)
        self.assertTrue(self.run_action(dict(type="key", id=1, key="shift+end"), role=50004))
        self.assertEqual(self.selection, (6, 14))

    def test_reject_unverified_editing(self):
        """不向多行、密码和只读框发送操作，禁止普通编辑器上的任意键。"""
        self.setup_edit()
        action = dict(type="key", id=1, key="home")
        for flag in (wc.ES_MULTILINE, wc.ES_PASSWORD, wc.ES_READONLY):
            self.style.return_value = flag
            with self.assertRaises(obs.DesktopError):
                self.run_action(action, role=50004)
        self.style.return_value = 0
        with self.assertRaises(obs.DesktopError):
            self.run_action(dict(action, key="r"), role=50004)
        self.route_now.return_value = replace(self.route, keyboard=0)
        with self.assertRaises(obs.Takeover):
            self.run_action(action, role=50004)
        self.route_now.return_value = self.route
        self.context.stop.set()
        with self.assertRaises(obs.DesktopError):
            self.run_action(action, role=50004)
        self.assertFalse(self.writes)
