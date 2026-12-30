"""合成前台控制场景，任何路径均不接入真实键鼠。"""

from dataclasses import replace
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import control, foreground as desktop, input_focus
from nowtime.adapters.windows.handler import WindowHandler
from nowtime.application.actions.execution import ActionFence, ExecutionContext
from nowtime.application.conversation.turns import proposal
from nowtime.application.ports.actions import ActionRequest, Match
from nowtime.application.session import Options, Session
from nowtime.application.actions import dispatch
from nowtime.core.observation import Takeover
from tests.support.session_frames import frame, SRC


class ControlRouteTests(TestCase):
    def setUp(self):
        """所有外部窗口调用均替换为有确定结果的本机替身。"""
        self.snap = frame(1).snapshot
        self.action = {"type": "click", "id": 1}
        self.ctx = ExecutionContext("one", threading.Event(), Mock())
        self.enterContext(patch.object(desktop, "_session"))
        self.enterContext(patch.object(desktop, "_guard"))
        self.enterContext(patch.object(control.background.explorer_controls, "explorer", return_value=False))
        self.enterContext(patch.object(control.controls, "verify_toggle"))
        self.enterContext(patch.object(control, "_target", return_value=(Mock(), self.snap.controls[0], self.action)))
        self.system = self.enterContext(patch.object(desktop, "execute"))
        self.virtual = self.enterContext(patch.object(control.background, "_apply", return_value=True))

    def test_one_task_approval_waits_for_foreground(self):
        """按需共享在定稿后才开始观察，逐步确认也要在激活后重新核对再写入。"""
        feed = Mock()
        feed.latest.side_effect = lambda **_: frame(2)
        opts = Options(SRC, operate=True, foreground_control=True, once=True)
        session = Session(opts, Mock(), factory=lambda *_: feed)
        session.start()
        feed.start.assert_not_called()
        session.begin("请切换自动换行")
        self.assertIs(session.feed, feed)
        feed.enable_control.assert_called_once()
        feed.start.assert_called_once()
        plan = proposal(self.snap, self.action, foreground_control=True)
        post = Mock()
        c = SimpleNamespace(session=session, pending=plan, working=False, stop=self.ctx.stop, near=False,
                            deep=None, action_fence=ActionFence(), panel=Mock(), pet=Mock(),
                            refresh=Mock(), avoid_overlap=Mock(), control_monitor=Mock(),
                            work=lambda fn, **_: fn(self.ctx.stop, post))
        c.panel.winId.return_value, c.pet.winId.return_value = 33, 34

        def write(snap, action, context, **kwargs):
            """模拟可独立核对的控件回读，并检查激活后已经请求新帧。"""
            feed.refresh.assert_called_once()
            context.before_write()
            return True

        self.enterContext(patch.object(input_focus, "current", return_value=input_focus.Routing(5, 5, 0)))
        with patch.object(desktop, "activate") as activate, patch.object(
                desktop, "foreground_root", return_value=5), patch.object(control, "perform", side_effect=write):
            dispatch.execute(c, False)
        activate.assert_called_once()
        self.assertTrue(c.action_fence.released.is_set())
        self.assertEqual(c.action_fence.last.effect, "已满足")
        post.assert_called_once_with("action_result", (plan, c.action_fence.last))
        session.pause([], False)
        feed.close.assert_called_once()
        self.assertIsNone(session.feed)

    def test_planning_focus_only_applies_to_current_window(self):
        """逐步规划只在当前轮切换授权目标，迟到、暂停或错误的目标均不能被激活。"""
        feed = Mock()
        feed.latest.return_value = frame(1)
        opts = Options(SRC, operate=True, autonomous=True, foreground_control=True, progressive=True)
        session = Session(opts, Mock(), factory=lambda *_: feed)
        c = SimpleNamespace(session=session, control_monitor=Mock())
        stop = threading.Event()

        def post(kind, step):
            """在同一测试线程模拟 UI 受理。"""
            self.assertEqual(kind, "control_focus")
            step.activate(c)

        with patch.object(desktop, "activate") as activate, patch.object(
                desktop, "foreground_root", return_value=5), patch.object(
                input_focus, "current", return_value=input_focus.Routing(5, 5, 0)):
            request = dispatch.ForegroundStep(session, (SRC.hwnd, SRC.pid), stop)
            with request.prepare(post):
                input_focus.require_background(5)
            request.activate(c)
            for target in ((42, SRC.pid), (SRC.hwnd, 42)):
                with self.assertRaises(desktop.DesktopError):
                    dispatch.ForegroundStep(session, target, stop).prepare(post)
            session.control_paused = True
            with self.assertRaises(desktop.DesktopError):
                dispatch.ForegroundStep(session, (SRC.hwnd, SRC.pid), stop).prepare(post)
            session.control_paused = False
            stop.set()
            with self.assertRaises(desktop.DesktopError):
                dispatch.ForegroundStep(session, (SRC.hwnd, SRC.pid), stop).prepare(post)
            activate.assert_called_once()
            c.control_monitor.activated.assert_called_once_with(SRC.hwnd)
            feed.refresh.assert_called_once()

    def test_planning_rechecks_foreground_on_commit(self):
        """普通控件逐步授权在目标窗口提交一次，释放后观察权限不能用于写入。"""
        from nowtime.application.actions.daily import Grant
        from nowtime.core.observation import Activity

        feed = Mock()
        scene = frame(1)
        scene = replace(scene, snapshot=replace(scene.snapshot, activity=Activity(True)),
                        autonomous=True, foreground_control=True)
        feed.latest.return_value = scene
        opts = Options(SRC, operate=True, autonomous=True, foreground_control=True, progressive=True)
        session = Session(opts, Mock(), factory=lambda *_: feed)
        session.begin("勾选自动换行")
        grant = Grant(session, scene, session.last_user, threading.Event())
        grant.ports = {"窗口": SimpleNamespace(hwnd=SRC.hwnd)}
        c = SimpleNamespace(session=session, control_monitor=Mock())
        grant.post = lambda _, request: request.activate(c)
        fence, submitted = ActionFence(), Mock()
        with patch.object(desktop, "activate"), patch.object(desktop, "foreground_root", return_value=5), patch.object(
                input_focus, "current", return_value=input_focus.Routing(5, 5, 0)):
            input_focus.observe_route(5, grant)
            with self.assertRaises(Takeover):
                input_focus.require_background(5)
            with grant.execution(fence, SimpleNamespace(app="窗口"), submitted) as permit:
                input_focus.require_background(5)
                permit.before_write()
                self.assertEqual(permit.submission, "可能已发出")
            with self.assertRaises(Takeover):
                input_focus.require_background(5)
        submitted.assert_called_once()
        self.assertTrue(fence.released.is_set())

    def test_browser_needs_new_control_grant(self):
        """同一浏览器窗口只有新授权才能进入自主前台执行。"""
        with self.assertRaises(ValueError):
            Options(SRC, foreground_control=True)
        plan = proposal(self.snap, self.action, autonomous=True)
        old = ActionRequest(plan, True)
        with patch.object(desktop, "is_browser", return_value=True):
            self.assertEqual(WindowHandler().match(old, self.snap), Match.BLOCKED)
            self.assertEqual(WindowHandler().match(replace(old, foreground_control=True), self.snap), Match.OWNED)

    def test_virtual_first(self):
        """具有切换能力时只提交一次定向操作。"""
        with patch.object(control, "_supports", return_value=True):
            self.assertIs(control.perform(self.snap, self.action, self.ctx, navigation=False), True)
        self.virtual.assert_called_once()
        self.system.assert_not_called()

    def test_directed_hover_scroll_and_focus_selection(self):
        """虚拟悬停、滚动和当前编辑框的全选不使用系统键鼠。"""
        node = Mock(CurrentNativeWindowHandle=9)
        box = self.snap.controls[0]
        field = replace(box, role=desktop._EDIT)
        with patch.object(desktop.gui, "GetClassName", return_value="Edit"), patch.object(
                desktop.gui, "GetWindowLong", return_value=0):
            self.assertTrue(control._directed(node, box, {"type": "hover"}))
            self.assertTrue(control._directed(node, field, {"type": "key", "key": "ctrl+a"}))
        snap = replace(self.snap, controls=(field,))
        node.GetRuntimeId.return_value = field.runtime_id
        with patch.object(desktop, "_focus", return_value=node), patch.object(
                control, "_target", return_value=(node, field, {"type": "key", "key": "ctrl+a", "id": 1})) as target, patch.object(
                control, "_directed", return_value=True):
            control.perform(snap, {"type": "key", "key": "ctrl+a"}, self.ctx, navigation=False)
            self.assertEqual(target.call_args.args[2]["id"], 1)
        with patch.object(control.background, "_scroll_provider", return_value=Mock()), patch.object(
                control.background, "_scroll", return_value=True):
            self.assertEqual(control._coordinates(Mock(), self.snap, {"type":"scroll", "x":400, "y":300, "steps":1},
                                                  node, self.ctx, False), (True, True))
        self.system.assert_not_called()

    def test_missing_pattern_uses_system_before_submission(self):
        """只有确认控件能力缺失且未发出时，才能切到系统键鼠。"""
        with patch.object(control, "_supports", return_value=False):
            control.perform(self.snap, self.action, self.ctx, navigation=False)
        self.virtual.assert_not_called()
        self.system.assert_called_once_with(self.snap, self.action, stop=self.ctx,
                                            require_focus=True, auto=False, controlled=True)

    def test_no_replay_ambiguous_or_uncertain(self):
        """已发送、回执未知、能力不明、未经批准的导航均不补点。"""
        with patch.object(control, "_supports", side_effect=OSError()):
            with self.assertRaises(OSError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        with patch.object(desktop, "auto_allowed", return_value=False):
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=True)
        with patch.object(control, "_supports", return_value=True):
            self.virtual.return_value = None
            self.assertIsNone(control.perform(self.snap, self.action, self.ctx, navigation=False))
            self.ctx.before_write()
            self.virtual.side_effect = desktop.DesktopError("提交后超时")
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        with patch.object(control, "_supports", return_value=False):
            with self.assertRaises(desktop.DesktopError):
                control.perform(self.snap, self.action, self.ctx, navigation=False)
        self.system.assert_not_called()

    def test_partial_batch_only_releases_held_inputs(self):
        """系统只接受部分组合键或半次点击时，不补发按键或额外点击。"""
        import ctypes
        batches = []

        def send(count, data, size):
            """模拟只接受第一个按键，同时核对清理输入的内容。"""
            event = ctypes.cast(data, ctypes.POINTER(desktop._Input))[0]
            key = event.body.keyboard
            batches.append((count, key.vk, key.flags) if event.type else (count, event.body.mouse.flags))
            return 1

        with patch.object(desktop._user, "SendInput", side_effect=send):
            with self.assertRaises(desktop.DesktopError):
                desktop._send(desktop._key(16), desktop._key(9), desktop._key(9, 2), desktop._key(16, 2))
            with self.assertRaises(desktop.DesktopError):
                desktop._send(desktop._mouse(2), desktop._mouse(4))
            self.assertEqual(batches, [(4, 16, 0), (1, 16, 2), (2, 2), (1, 4)])

    def test_no_fallback_when_menu_or_capture_active(self):
        """菜单与已有鼠标捕获不能按普通前台授权穿透。"""
        for state in (input_focus.Routing(5, 5, 5), input_focus.Routing(5, 5, 0, menu=5)):
            with patch.object(desktop, "foreground_root", return_value=5), patch.object(
                    input_focus, "current", return_value=state), self.assertRaises(Takeover):
                with input_focus.control_scope(self.snap):
                    self.fail("不应进入写入")
        self.virtual.assert_not_called()
        self.system.assert_not_called()

    def test_scoped_foreground(self):
        """只有当前执行线程获准使用目标前台，焦点变化和退出后恢复原有保护。"""
        route = input_focus.Routing(5, 5, 0)
        with patch.object(desktop, "foreground_root", return_value=5), patch.object(
                input_focus, "current", return_value=route) as current:
            with input_focus.control_scope(self.snap):
                self.assertEqual(input_focus.require_background(5), route)
                current.return_value = replace(route, foreground=9)
                with self.assertRaises(Takeover):
                    input_focus.require_background(5)
            current.return_value = route
            with self.assertRaises(Takeover):
                input_focus.require_background(5)

    def test_key_and_reviewed_only_with_grant(self):
        """原自主任务不可请求系统按键，新授权仍不接受任意组合键或提交。"""
        for action in ({"type": "key", "key": "tab"}, {"type": "right_click", "id": 1}):
            with self.assertRaises(desktop.DesktopError):
                proposal(self.snap, action, autonomous=True)
            self.assertEqual(proposal(self.snap, action, autonomous=True, foreground_control=True).action, action)
        for key in ("enter", "win+r"):
            with self.assertRaises(desktop.DesktopError):
                proposal(self.snap, {"type": "key", "key": key}, autonomous=True, foreground_control=True)
