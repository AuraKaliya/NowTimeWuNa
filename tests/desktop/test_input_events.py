"""仅使用合成窗口和通知检查后台输入归属，不注册真实桌面事件。"""

from dataclasses import replace
from itertools import count
from threading import Event, get_ident
from unittest import TestCase
from unittest.mock import Mock, call, patch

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

    def _click_host(self):
        """为目标 5 的子窗 50 提供独立线程和真实输入的合成读数。"""
        self.listener = self.active()
        # 每次尝试按独立时间区分，避免前一条接管和下一轮开始落在系统时钟的同一刻。
        self.now = self.enterContext(patch.object(self.events, "monotonic",
                                                 side_effect=count(self.original.created+1).__next__))
        self.tick = self.enterContext(patch.object(focus.win32api, "GetTickCount", return_value=1000))
        self.stamp = self.enterContext(patch.object(focus.win32api, "GetLastInputInfo", return_value=432))
        self.buttons = self.enterContext(patch.object(focus.win32api, "GetAsyncKeyState", return_value=0))
        self.cursor = self.enterContext(patch.object(focus.gui, "GetCursorPos", return_value=(77, 33)))
        self.identity = self.enterContext(patch.object(focus.win32process, "GetWindowThreadProcessId",
                                                      return_value=(714, SRC.pid)))
        self.capture = 0

        def info(thread, ptr):
            """后台线程的捕获与前台的键盘、焦点、捕获归属分开返回。"""
            self.assertEqual(thread, 714)
            ptr._obj.capture = self.capture
            return True
        self.info = self.enterContext(patch.object(focus, "_info", side_effect=info))
        self.start = self.events.wc.EVENT_SYSTEM_CAPTURESTART
        self.end = self.events.wc.EVENT_SYSTEM_CAPTUREEND

    def _notify(self, event, stamp, hwnd=50, thread=714, obj=0):
        """模拟目标进程系统事件，传入事件原始发生时刻而非回调派发时刻。"""
        self.listener._receive(1, event, hwnd, obj, 0, thread, stamp)

    def _gate(self, click, permit):
        """沿用视觉输入的实际检查顺序，底层写入许可和系统输入仍使用替身。"""
        from nowtime.adapters.windows.visual_input import _Permit
        permit.ctx.submission = "未发出"
        permit.is_set.return_value = False
        return click.wrap(_Permit(permit, lambda: None))

    def _click(self, *, begin=1000, start=1001, end=1004, interfere=None, delayed=False, release=True,
               held_after_up=False):
        """顺序与定向单击一致。真实许可、按下/抬起和 WinEvent 相互独立。"""
        self.tick.return_value = begin
        permit, post = Mock(), Mock()
        with focus.directed_click(50) as click:
            gate, progress = self._gate(click, permit), click.progress(post)
            self.assertIs(gate.is_set, permit.is_set)
            self.assertIs(gate.wait, permit.wait)
            gate.before_write()
            permit.before_write.assert_called_once_with()
            self.capture = 50
            if start is not None and not delayed:
                self._notify(self.start, start)
            if interfere:
                interfere()
            self.tick.return_value = (begin+2) & 0xffffffff
            progress(0, True)
            if release:
                if not held_after_up:
                    self.capture = 0
                self.tick.return_value = (begin+5) & 0xffffffff
                progress(0, False)
            if delayed and start is not None:
                self._notify(self.start, start)
            if end is not None:
                self._notify(self.end, end)
        self.assertEqual(post.mock_calls, [call(0, True)] + ([call(0, False)] if release else []))

    def test_capture_from_synchronous_click_only(self):
        """归因完成前不能沿用旧帧；收到同一接收者的一对通知且释放后允许回读。"""
        self._click_host()

        def pending():
            """尚未收到释放通知时，当前归属不可用于其它操作。"""
            with patch.object(self.listener._capture.resolved, "wait", return_value=False) as delay:
                self.assertFalse(self.watcher.latest().snapshot.activity.known)
                delay.assert_not_called()
                self.assertFalse(self.listener.merge(self.original.snapshot, Activity(True)).known)
                delay.assert_called_once_with(.06)

        self._click(interfere=pending)
        self.assertIs(self.watcher.latest(), self.original)
        self._click(delayed=True)
        self.assertIs(self.watcher.latest(), self.original)
        self.stamp.return_value = 0xffffff00
        self._click(begin=0xfffffffc, start=0xfffffffd, end=1)
        self.assertIs(self.watcher.latest(), self.original)
        # 同一时间戳的下一次通知也不能使用已结束的归因。
        self._notify(self.start, 1)
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, self.original.created))

    def test_click_cannot_hide_unrelated_or_earlier_input(self):
        """归因只覆盖该同步点击，复核期间和用户切回的历史不能被清除。"""
        self._click_host()
        for hwnd, event in ((5, self.start), (51, self.start), (50, self.events.FOREGROUND),
                            (50, self.events.IME_CHANGE), (50, self.events.wc.EVENT_SYSTEM_MENUSTART)):
            before = self.now()
            self._click(interfere=lambda: self._notify(event, 1001, hwnd))
            self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before))
        previous = self.now()
        with focus.directed_click(50) as click:
            permit = Mock()
            permit.before_write.side_effect = lambda: self._notify(self.start, 1000)
            self._gate(click, permit).before_write()
        self._click()
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, previous))

    def test_capture_sequence_and_timestamps_are_not_inferred(self):
        """开始迟到、抬起早于释放、时间越界、缺少通知或回执时仍算接管。"""
        self._click_host()
        for options in (dict(start=999), dict(start=1003), dict(end=1001), dict(end=1006),
                        dict(start=0), dict(end=None), dict(start=None), dict(end=None, release=False)):
            with self.subTest(options=options):
                before = self.now()
                if options.get("release") is False:
                    with self.assertRaises(Takeover):
                        self._click(**options)
                else:
                    self._click(**options)
                self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before))
                self.capture = 0
        for fields in (dict(thread=29), dict(obj=3), {}):
            before = self.now()
            self._click(interfere=lambda: self._notify(self.start, 1001, **fields))
            self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before))

    def test_physical_input_and_unknown_state_keep_capture(self):
        """输入时间、实际按键、前台、鼠标、焦点、目标线程或捕获状态任一不符都拒绝归因。"""
        self._click_host()
        for item, change in ((self.buttons, 0x8000), (self.stamp, 1001), (self.cursor, (78, 33)),
                             (self.route, focus.Routing(1, 50, 0)), (self.route, focus.Routing(1, 10, 0, False)),
                             (self.route, focus.Routing(3, 30, 0)), (self.route, focus.Routing(1, 10, 50)),
                             (self.identity, (714, 88)), (self, 51), (self, 0)):
            with self.subTest(change=change):
                attr = "capture" if item is self else "return_value"
                original = getattr(item, attr)
                before = self.now()
                def disturb():
                    """在按下送达后、抬起前引入输入变化。"""
                    setattr(item, attr, change)
                if item is self.route and (not change.known or change.keyboard == 50 or change.capture == 50):
                    with self.assertRaises(Takeover):
                        self._click(interfere=disturb)
                else:
                    self._click(interfere=disturb)
                setattr(item, attr, original)
                self.capture = 0
                self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before))
        self.info.side_effect = OSError()
        before = self.now()
        with self.assertRaises(Takeover):
            self._click()
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, before))

    def test_failed_or_cancelled_click_does_not_swallow_events(self):
        """发送、回执或取消抛错时归还捕获通知，不以异常路径授予下一步。"""
        self._click_host()
        with self.assertRaisesRegex(RuntimeError, "回执"), focus.directed_click(50) as click:
            self._gate(click, Mock()).before_write()
            self.capture = 50
            self._notify(self.start, 1001)
            self.tick.return_value = 1002
            click.progress(Mock())(0, True)
            self.capture = 0
            self._notify(self.end, 1002)
            click.progress(Mock())(0, False)
            raise RuntimeError("回执")
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, self.original.created))
        self.assertIsNone(self.listener._capture)

    def test_delayed_release_requires_stable_input(self):
        """抬起后短暂持有只可等待，输入变化、释放过晚或实际未放开一律保留接管。"""
        self._click_host()
        clock = self.enterContext(patch.object(focus, "perf_counter", return_value=1.0))
        for outcome in ("released", "interrupted", "late", "stuck", "different"):
            self.capture = 0
            self.stamp.return_value = 432
            started = self.now()

            def wait(delay):
                """用假时钟驱动检查，不在测试进程实际等待或操作真实鼠标。"""
                clock.return_value += delay if outcome != "late" else .055
                if outcome == "interrupted":
                    self.stamp.return_value = 1008
                if outcome != "stuck":
                    self.capture = 51 if outcome == "different" else 0
                    self.tick.return_value = 1008

            with self.subTest(outcome=outcome), patch.object(focus, "sleep", side_effect=wait) as pause:
                if outcome in ("stuck", "different"):
                    with self.assertRaises(Takeover):
                        self._click(held_after_up=True, end=1008)
                else:
                    self._click(held_after_up=True, end=1008)
                pause.assert_called()
                self.assertLessEqual(sum(c.args[0] for c in pause.call_args_list), .05001)
                self.assertEqual(self.watcher.latest().snapshot.activity.blocks(5, started), outcome != "released")

    def test_multiple_observers_and_existing_capture_never_qualify(self):
        """接收线程本来持有捕获或同时有两项共享时，不能将通知归给某一轮任务。"""
        self._click_host()
        self.capture = 50
        with self.assertRaises(Takeover):
            self._click()
        self.assertIsNone(self.listener._capture)
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, self.original.created))
        self.capture = 0
        started = self.now()
        with focus.track(SRC, True, self.stop):
            self._click()
            self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, started))

    def test_capture_stolen_before_release_and_no_input(self):
        """进度回调期间已被抢走再切回的捕获，不能凭最后一次释放认领。"""
        self._click_host()
        with focus.directed_click(50) as click:
            self._gate(click, Mock()).before_write()
            self.capture = 50
            self._notify(self.start, 1001)
            self.tick.return_value = 1002
            click.progress(lambda *_: setattr(self, "capture", 51))(0, True)
            self.capture = 0
            self._notify(self.end, 1003)
            self.tick.return_value = 1004
            click.progress(Mock())(0, False)
        self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, self.original.created))
        started = self.now()
        permit = Mock()
        permit.before_write.side_effect = Takeover("取消")
        with self.assertRaises(Takeover), focus.directed_click(50) as click:
            self._gate(click, permit).before_write()
        self.assertIsNone(self.listener._capture)
        self.assertFalse(self.watcher.latest().snapshot.activity.blocks(5, started))

    def test_direct_conflict_is_remembered_before_capture_notification(self):
        """直接读到真实路由冲突时，即使没有一条捕获通知且已恢复，也要让出旧计划。"""
        self._click_host()
        original = self.route.return_value
        for active in (replace(original, foreground=50), replace(original, capture=50), replace(original, known=False)):
            started = self.now()
            with self.subTest(active=active), self.assertRaises(Takeover):
                self._click(start=None, end=None, interfere=lambda: setattr(self.route, "return_value", active))
            self.route.return_value = original
            self.capture = 0
            self.assertIsNone(self.listener._capture)
            self.assertTrue(self.watcher.latest().snapshot.activity.blocks(5, started))
