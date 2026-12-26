"""仅使用合成窗口和通知检查后台输入归属，不注册真实桌面事件。"""

from dataclasses import replace
from threading import Event, get_ident
from unittest import TestCase
from unittest.mock import patch

from nowtime.adapters.windows import input_focus as focus
from nowtime.adapters.windows import watch, workspace
from nowtime.core.observation import Activity, DesktopError, Takeover
from tests.support.session_frames import SRC, frame


class InputEventsTests(TestCase):
    """模拟前台参照窗 1，目标 5 与同一进程的另一窗口 6。"""

    def setUp(self):
        """合成物理父子、弹窗归属、目标进程及 WinEvent 消息泵。"""
        from nowtime.adapters.windows import input_events as events

        self.events = events
        self.enterContext(patch.object(focus.d, "foreground_root", side_effect=lambda handle: handle))
        self.enterContext(patch.object(focus.d, "within", side_effect=lambda root, h: h in (root, root * 10)))
        self.enterContext(patch.object(events, "_ancestor", side_effect=lambda h, flag: {51: 5}.get(h, h)))
        self.enterContext(patch.object(events, "_pid", return_value=SRC.pid))
        self.route = self.enterContext(patch.object(focus, "current", return_value=focus.Routing(1, 10, 0)))
        self.listen = self.enterContext(patch.object(events, "_listen", return_value=200))
        self.release = self.enterContext(patch.object(events, "_release", return_value=True))
        self.enterContext(patch.object(events.gui, "PumpWaitingMessages", return_value=0))
        self.stop = Event()
        self.watcher = watch.Watch(SRC, lambda *_: None)
        f = frame(1)
        self.watcher._latest = self.original = replace(f, snapshot=replace(f.snapshot, activity=Activity(True)))

    def active(self, source=SRC):
        """在两帧之间读取最新现场，无需刷新图像。"""
        tracker = self.enterContext(focus.track(source, True, self.stop))
        self.watcher._visits = tracker
        return tracker

    def test_switch_back_before_next_frame(self):
        """事件到达后即时阻止旧计划，禁止篡改图像版本或将旧切入归给下一计划。"""
        tracker = self.active()
        tracker.notice(self.events.FOREGROUND, 5)
        latest = self.watcher.latest()
        self.assertEqual((latest.created, latest.version), (self.original.created, self.original.version))
        act = latest.snapshot.activity
        self.assertFalse(act.occupied)
        self.assertTrue(act.blocks(5, self.original.created))
        self.assertFalse(act.blocks(5, dict(act.entered)[5] + 0.1))
        self.assertFalse(self.original.snapshot.activity.entered)
        self.assertTrue(tracker.merge(latest.snapshot, Activity(True)).blocks(5, self.original.created))

    def test_unrelated_work_does_not_abort(self):
        """同进程兄弟窗口输入法、按键、菜单、移动和拖动均不能冒充接管。"""
        tracker = self.active()
        external = focus.Routing(6, 60, 60, menu=6, move=6, caret=60)
        for event in self.events.STARTS | {self.events.FOCUS, self.events.IME_SHOW, self.events.IME_CHANGE}:
            tracker.notice(event, 60)
        self.route.return_value = external
        self.assertIs(focus.require_background(5), external)
        focus.verify(focus.Routing(1, 10, 0), external, 5)
        self.assertIs(self.watcher.latest(), self.original)
        self.assertFalse(focus.activity(self.original.snapshot).blocks(5, self.original.created))

    def test_popup_is_a_conflict_not_an_action_target(self):
        """弹窗属于被占用的原窗口，不能将其用作点击目标。"""
        self.route.return_value = focus.Routing(51, 51, 0)
        with self.assertRaises(Takeover):
            focus.require_background(5)
        with self.assertRaises(Takeover):
            focus.verify(focus.Routing(1, 10, 0), self.route.return_value, 5)
        self.assertTrue(focus.activity(self.original.snapshot).blocks(5, self.original.created))
        self.assertFalse(focus.d.within(5, 51))

    def test_window_group_and_ime(self):
        """只有发生输入法组合的目标及对应控件让出，结束后旧计划仍不能继续。"""
        src = replace(SRC, vision=False)
        source = replace(src, peers=(replace(src, hwnd=6),))
        tracker = self.active(source)
        snap = self.original.snapshot
        group = workspace.combine(source, (snap, replace(snap, hwnd=6)), snap.created)
        tracker.notice(self.events.IME_SHOW, 51)
        active = tracker.merge(group, Activity(True))
        self.assertEqual(active.occupied, ((5, "输入法"),))
        self.assertEqual(active.controls, (1,))
        self.assertFalse(active.blocks(6, snap.created))
        tracker.notice(self.events.IME_HIDE, 51)
        after = tracker.merge(group, Activity(True))
        self.assertFalse(after.occupied)
        self.assertTrue(after.blocks(5, snap.created))
        self.assertFalse(after.blocks(6, snap.created))
        self.assertEqual(self.listen.call_count, len(self.events.RANGES))

    def test_transient_capture_menu_move_and_drag(self):
        """操作后已释放的临时捕获不得被当作一直未发生。"""
        tracker = self.active()
        for event in self.events.STARTS:
            with self.subTest(event=event):
                before = frame(2)
                tracker.notice(event, 50)
                self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before.created))

    def test_external_drag_only_occupies_its_actual_destination(self):
        """保留外部拖动者的捕获，进入已授权目标时主动让出。"""
        tracker = self.active()
        self.route.return_value = focus.Routing(6, 60, 60)
        tracker.notice(self.events.DRAG_START, 60)
        tracker.notice(self.events.DRAG_ENTER, 10)
        self.assertIs(self.watcher.latest(), self.original)
        tracker.notice(self.events.DRAG_ENTER, 50)
        active = self.watcher.latest().snapshot.activity
        self.assertEqual(active.occupied, ((5, "拖放落点"),))
        self.assertEqual(active.controls, (1,))
        tracker.notice(self.events.DRAG_LEAVE, 50)
        self.assertFalse(self.watcher.latest().snapshot.activity.occupied)
        before = frame(2)
        tracker.notice(self.events.DRAG_DROPPED, 50)
        after = self.watcher.latest().snapshot.activity
        self.assertFalse(after.occupied)
        self.assertTrue(after.blocks(5, before.created))
        self.assertEqual(self.route.return_value.capture, 60)

    def test_lost_monitor_is_not_silent(self):
        """接收通知的线程失效时，不可使用最后一帧授权。"""
        tracker = self.active()
        with patch.object(self.events, "belongs", side_effect=OSError()):
            tracker._receive(0, self.events.FOREGROUND, 5, 0, 0, 22, 0)
        self.assertFalse(self.watcher.latest().snapshot.activity.known)

    def test_logical_focus_is_not_keyboard(self):
        """后台网页仅改变可访问性焦点时，不能误判为用户在目标上输入。"""
        tracker = self.active()
        tracker.notice(self.events.FOCUS, 50)
        self.assertIs(self.watcher.latest(), self.original)
        self.route.return_value = focus.Routing(1, 50, 0)
        tracker.notice(self.events.FOCUS, 50)
        self.route.return_value = focus.Routing(1, 10, 0)
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, self.original.created))

    def test_authorized_process_only_and_cleanup(self):
        """只有获准的固定窗口会注册通知，同一线程按创建顺序逆序释放。"""
        for source, enabled in ((SRC, False), (watch.Source(monitor=1), True), (replace(SRC, follow=True), True)):
            with focus.track(source, enabled, self.stop) as tracker:
                self.assertIsNone(tracker)
        self.listen.assert_not_called()
        threads = []
        self.listen.side_effect = lambda *args: threads.append(get_ident()) or len(threads)
        self.release.side_effect = lambda *_: threads.append(get_ident()) or True
        with self.assertRaises(RuntimeError), focus.track(SRC, True, self.stop):
            raise RuntimeError("取消")
        self.assertEqual([c.args[0] for c in self.release.call_args_list],
                         list(range(self.listen.call_count, 0, -1)))
        self.assertEqual(len(set(threads)), 1)
        self.assertNotIn(get_ident(), threads)
        self.assertTrue(all(c.args[4] == SRC.pid for c in self.listen.call_args_list))

    def test_no_process_wide_fallback(self):
        """进程不匹配、订阅失败都不得放行，更不能改订所有进程。"""
        with patch.object(self.events, "_pid", return_value=776), self.assertRaises(DesktopError):
            self.active()
        self.listen.assert_not_called()
        self.listen.side_effect = [10, 0]
        with self.assertRaises(DesktopError):
            self.active()
        self.release.assert_called_once_with(10)
