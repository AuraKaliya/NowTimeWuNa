"""独立工作会话从日常授权进入正式视觉执行器。窗口、桌面、像素和硬件输入全部由替身提供。"""

from dataclasses import replace
import sys
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

import win32con as wc

from nowtime.adapters.windows import visual_input as vi, workspace_input as wi, workspace_pipe as pipe, workspace_vm as vm
from nowtime.application.actions.daily import Grant
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.workspace import Permit
from nowtime.core.observation import Activity, DesktopError, Takeover
from tests.actions import test_visual_input as visual


class ViewerPrivacy(TestCase):
    """主桌面整屏模型和可选目标中都不暴露外部查看器。"""

    def test_protect_viewer(self):
        """真实进程名由查询替身填入，窗口与图像全部合成。"""
        from nowtime.adapters.windows import watch, window_tree

        def query(handle, flags, buf, size):
            buf.value = "D:\\Synthetic\\" + viewer
            return True

        rect = (0,0,90,60)
        proc = Mock()
        proc.__int__ = lambda _: 101
        self.enterContext(patch.object(window_tree.win32api, "OpenProcess", return_value=proc))
        self.enterContext(patch.object(window_tree.d, "_query_path", side_effect=query))
        self.enterContext(patch.object(window_tree, "_chain", side_effect=lambda h: [h]))
        self.enterContext(patch.object(watch.d._user, "IsHungAppWindow", return_value=False))
        self.enterContext(patch.object(watch.d._dwm, "DwmGetWindowAttribute", return_value=0))
        self.enterContext(patch.object(watch.virtual_pointer, "is_overlay", return_value=False))
        self.enterContext(patch.object(watch.win32process, "GetWindowThreadProcessId", return_value=(11, 800001)))
        self.enterContext(patch.object(watch.gui, "EnumWindows", side_effect=lambda cb, ctx: cb(9, ctx)))
        self.enterContext(patch.object(window_tree._kernel, "GetProcessTimes", side_effect=AssertionError("受限进程")))
        for name, value in (("IsIconic",False), ("IsWindowEnabled",True), ("IsWindowVisible",True),
                            ("IsWindow",True), ("GetClassName","Viewer"), ("GetWindowRect",rect), ("GetWindowLong",0)):
            self.enterContext(patch.object(watch.gui, name, return_value=value))
        for viewer in ("NowTimeWorkspace.EXE", "VMConnect.EXE"):
            with self.subTest(viewer=viewer):
                with self.assertRaises(DesktopError):
                    window_tree.process(800001)
                with self.assertRaises(DesktopError):
                    window_tree.identify(9)
                layers = watch._layers(rect)
                self.assertIsNone(layers[0].identity)
                mask = watch._privacy_mask(Mock(), layers, rect[2:], Event())
                self.assertEqual(mask.getextrema(), (255,255))


class FocusWatchTests(TestCase):
    """只驱动本地回调替身，不注册真实系统钩子。"""

    def setUp(self):
        """固定工作窗口的进程及前台。"""
        self.listen = self.enterContext(patch.object(wi.startup, "_listen", return_value=77))
        self.release = self.enterContext(patch.object(wi.startup, "_release"))
        self.pump = self.enterContext(patch.object(wi.gui, "PumpWaitingMessages", return_value=0))
        self.front = self.enterContext(patch.object(wi.gui, "GetForegroundWindow", return_value=41))
        self.watch = wi.FocusWatch(SimpleNamespace(pid=85, hwnd=41))

    def test_reactivated_window(self):
        """等待模型期间切走又恢复，下一次检查仍触发接管。"""
        with self.assertRaises(Takeover), self.watch:
            first, last, _, callback, pid, thread, _ = self.listen.call_args.args
            self.assertEqual((first, last, pid, thread), (wc.EVENT_SYSTEM_FOREGROUND,) * 2 + (85, 0))
            callback(77, first, 41, 0, 0, 2, 20)
            self.watch.verify()
        self.release.assert_called_once_with(77)

    def test_wrong_thread_cannot_pump(self):
        """注册线程之外不可代收消息或凭一次当前前台判断恢复执行。"""
        with self.assertRaises(Takeover), self.watch, patch.object(wi, "get_ident", return_value=-1):
            self.watch.verify()
        self.pump.assert_called_once()
        self.release.assert_called_once_with(77)

    def test_lost_on_exit(self):
        """进入时与交还前都要核实前台，失效也必须退订。"""
        with self.assertRaises(Takeover), self.watch:
            self.front.return_value = 0
        self.release.assert_called_once_with(77)

    def test_no_listener(self):
        """注册失败时不允许无监视降级。"""
        self.listen.return_value = 0
        with self.assertRaises(DesktopError), self.watch:
            self.fail("不应取得监视权")
        self.release.assert_not_called()


class WorkspaceInputTests(TestCase):
    """保留真实租约、会话检查、命中计算及手势路径，只记录模拟输入。"""

    def setUp(self):
        """模拟控制台 7 和工作桌面 18，绘图窗口占用工作端前台。"""
        recipient = vi.controls.recipient
        f = self.f = visual.VisualInputTests("runTest")
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.recipient.side_effect = recipient
        f.options.native = f.options.mic = f.options.deep = False
        f.focus.return_value = vi.input_focus.Routing(41, 41, 0)
        self.activity(Activity(True, occupied=((41, "前台"),)))
        self.enterContext(patch.object(sys, "argv", ["nowtime", "--workspace-agent"]))
        paths = replace(wi.PATHS, work_session=18)
        for module in (wi, pipe):
            self.enterContext(patch.object(module, "PATHS", paths))
        self.enterContext(patch.object(pipe, "os", SimpleNamespace(getpid=lambda: 86)))
        self.child = self.enterContext(patch.object(pipe, "_system_child", return_value=18))
        self.console = self.enterContext(patch.object(wi.win32ts, "WTSGetActiveConsoleSessionId", return_value=7))
        self.sessions = {85: 18, 86: 18}
        self.enterContext(patch.object(wi.win32ts, "ProcessIdToSessionId", side_effect=self.sessions.__getitem__))
        self.state = self.enterContext(patch.object(wi.win32ts, "WTSQuerySessionInformation",
                                                   return_value=wi.win32ts.WTSActive))
        for name, value in (("IsIconic", False), ("IsWindowEnabled", True), ("IsChild", False),
                            ("GetForegroundWindow", 41), ("GetClientRect", (0, 0, 160, 100)),
                            ("ChildWindowFromPointEx", 41)):
            self.enterContext(patch.object(wi.gui, name, return_value=value))

        # 唯一可达的输入终点是下方内存替身。误入其它通道立即失败。
        for module, name in ((vi.input_focus, "require_background"), (vi.background, "_drag"),
                             (vi.canvas, "_select"), (vi.d, "execute"), (vi.d._user, "SendInput")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("禁止回退到普通输入")))
        self.addCleanup(f.sent.assert_not_called)
        self.addCleanup(wi.gui.SetForegroundWindow.assert_not_called)
        self.moves, self.events = [], []
        wi.win32api.SetCursorPos.side_effect = self.moves.append
        wi.gui.GetCursorPos.side_effect = lambda: self.moves[-1] if self.moves else (410, 311)
        wi.win32api.GetAsyncKeyState.side_effect = self.keys
        vi.d._send.side_effect = self.record
        self.worker = SimpleNamespace(stop=Event(), link=Mock(), until=float("inf"), closed=False)
        self.permit = self.worker.current = Permit(self.worker)
        session = f.grant.session
        binding = wi.Binding(f.options, self.permit, f.process.return_value)
        self.monitor = self.enterContext(patch.object(wi, "FocusWatch"))
        self.watch = self.monitor.return_value.__enter__.return_value
        self.watch.activated = False
        self.enterContext(binding.monitor())
        f.grant = Grant(session, f.frame, session.last_user, self.permit, workspace=binding)
        f.grant.wait = lambda delay: f.grant.is_set()
        f.grant.ctx = ExecutionContext("独立工作", self.permit, None)
        f.pixels.side_effect = lambda *_: f.changed if self.events else f.original

    def activity(self, active):
        """只刷新现场占用情况，保留本轮来源和原始画面。"""
        self.f.feed.latest.return_value = replace(self.f.frame, snapshot=replace(self.f.snap, activity=active))

    def keys(self, vk):
        """只在工作端已收到自身按下且尚未释放时模拟左键按住。"""
        if vk == wc.VK_LBUTTON and self.events and self.events[-1][0] == wc.MOUSEEVENTF_LEFTDOWN:
            return 0x8000
        return 0

    def record(self, event):
        """解码正式鼠标事件，核实提交权与坐标顺序。"""
        self.assertEqual(self.f.grant.ctx.submission, "可能已发出")
        self.assertEqual(event.type, 0)
        self.assertTrue(self.moves)
        self.events.append((event.body.mouse.flags, event.body.mouse.data))

    def deny(self, kind="click"):
        """拒绝时既不能移动工作指针，也不能投递普通后台消息。"""
        with self.assertRaises(DesktopError):
            self.f.action(kind)
        self.assertEqual(self.moves, [])
        self.assertEqual(self.events, [])
        self.assertEqual(self.f.grant.ctx.submission, "未发出")

    def test_click(self):
        """单次按下和释放后须独立读回变化画面。"""
        self.assertIs(self.f.action(), self.f.changed)
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_monitor_required(self):
        """执行与取景都受本次监听的生命周期约束，未开始和已结束均不得写入。"""
        binding = wi.Binding(self.f.options, self.permit, self.f.process.return_value)
        self.f.grant.workspace = binding
        self.deny()
        with self.assertRaises(DesktopError):
            binding.check_observation()
        with binding.monitor():
            self.watch.verify.reset_mock()
            binding.check_observation()
            self.watch.verify.assert_not_called()
            self.watch.activated = True
            with self.assertRaises(Takeover):
                binding.check_observation()
        self.deny()
        with self.assertRaises(DesktopError), binding.monitor():
            self.fail("不能复用已交还的绑定")

    def test_input_during_preflight(self):
        """即使命中、窗口与指针位置都不变，只要准备期间有其它输入就不占用提交权。"""
        self.f.stamp.side_effect = (123, 123, 124)
        self.deny()

    def test_scroll_does_not_target_another_widget(self):
        """系统可能向键盘焦点转发滚动，同一主窗内也不能指向两个不同的接收组件。"""
        self.f.focus.return_value = replace(self.f.focus.return_value, keyboard=42)
        with patch.object(wi.gui, "IsChild", return_value=True):
            self.deny("scroll_up")

    def test_stale_hover(self):
        """移动后长时间阻塞，即便最终画面看似一致也不按下。"""
        with patch.object(wi, "monotonic", side_effect=(0, 2)), self.assertRaises(DesktopError):
            self.f.action()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertFalse(self.events)

    def test_cursor_clipped(self):
        """移动请求受系统限制不能到达目标，不尝试解锁光标或重复移动。"""
        wi.gui.GetCursorPos.side_effect = None
        with self.assertRaises(Takeover):
            self.f.action()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertFalse(self.events)

    def test_down_rejected(self):
        """Windows 拒绝按下后不能发出无主的释放。"""
        vi.d._send.side_effect = DesktopError("未接受按下")
        with self.assertRaises(DesktopError):
            self.f.action()
        vi.d._send.assert_called_once()
        self.assertEqual(vi.d._send.call_args.args[0].body.mouse.flags, wc.MOUSEEVENTF_LEFTDOWN)

    def test_progress_exception(self):
        """按下后进度回调异常也要释放一次。"""
        with patch.object(wi.pointer, "progress", side_effect=(DesktopError("中断"), None)), self.assertRaises(DesktopError):
            self.drag()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_unmanaged_session_does_not_exempt_foreground(self):
        """旧入口无独立授权，普通协作仍须为用户持有的窗口让路。"""
        self.f.grant.workspace = None
        with patch.object(sys, "argv", ["nowtime", "--work-session", "18"]):
            self.assertIsNone(wi.channel(self.f.grant))
            self.deny()

    def test_escape_and_modifiers(self):
        """工作端停止键和用户按住的修饰键均阻止新输入。"""
        for key in (wc.VK_ESCAPE, wc.VK_CONTROL):
            with self.subTest(key=key), patch.object(
                    wi.win32api, "GetAsyncKeyState", side_effect=lambda vk: 0x8000 if key == vk else 0):
                self.deny()

    def test_changed_owner_and_foreign_hit(self):
        """即便窗口编号复用也复核进程出生时间和实际命中组件所属进程。"""
        with patch.object(self.f.process, "return_value", (4, "Drawing")):
            self.deny()
        with patch.object(wi.win32process, "GetWindowThreadProcessId", return_value=(2, 75)):
            self.deny()

    def test_click_once_and_wait_for_pixels(self):
        """子端前台允许一次点击。画面未变化不算成功，禁止重复发送。"""
        self.f.pixels.side_effect = None
        with self.assertRaisesRegex(DesktopError, "未取得稳定"):
            self.f.action()
        with self.assertRaises(DesktopError):
            self.f.action()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_scroll_up(self):
        """上滚只有一个正向滚轮事件。"""
        self.assertIs(self.f.action("scroll_up"), self.f.changed)
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_WHEEL, wc.WHEEL_DELTA)])

    def test_scroll_down(self):
        """下滚的负方向按 Windows 无符号字段封装。"""
        self.assertIs(self.f.action("scroll_down"), self.f.changed)
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_WHEEL, (-wc.WHEEL_DELTA) & 0xFFFFFFFF)])

    def test_child_and_target_must_both_be_isolated(self):
        """授权后随时复查启动进程和接收窗口实际所在的登录会话。"""
        for pid in self.sessions:
            with self.subTest(pid=pid), patch.dict(self.sessions, {pid: 7}):
                self.deny()
        self.console.return_value = 18
        self.deny()
        self.console.return_value = 7
        self.child.return_value = 19
        self.deny()
        self.child.return_value = 18
        self.state.return_value = wi.win32ts.WTSDisconnected
        self.deny()

    def test_agent_without_binding_cannot_fall_back(self):
        """受管工作入口缺失租约即停止，即使最新观察看似无人操作。"""
        self.f.grant.workspace = None
        self.activity(Activity(True))
        self.deny()

    def guest(self):
        """模拟独立来宾。保留正式的授权、登录归属及断开校验，仅用替身提供系统身份和已配对连接。"""
        self.enterContext(patch.object(sys, "argv", ["nowtime", "--vm-agent"]))
        paths = replace(wi.PATHS, guest=True)
        for module in (wi, pipe, vm):
            self.enterContext(patch.object(module, "PATHS", paths))
        self.enterContext(patch.object(wi.win32api, "GetTickCount", side_effect=lambda: self.f.stamp.return_value + 1))
        self.console.return_value = 18
        identity = UUID("17bf4647-18fa-43d5-bd47-f3519b71bcac")
        self.enterContext(patch.object(vm, "os", pipe.os))
        self.enterContext(patch.object(vm, "_live", None))
        self.machine = self.enterContext(patch.object(vm, "_read", return_value=str(identity)))
        self.worker.link = self.paired = vm._Guest(Mock(), identity, 18, Event())
        self.addCleanup(self.paired.close)
        options, owner = self.f.options, self.f.process.return_value
        ready = wi.Binding(options, self.permit, owner)
        self.paired.link.check.assert_called()
        binding = self.f.grant.workspace = wi.Binding(options, self.permit, owner, guest=ready.guest)
        self.enterContext(binding.monitor())
        return binding

    def test_guest_same_window_takeover(self):
        """指令之间来宾中有短暂输入，即使从未换窗，下一条指令也必须让出。"""
        binding = self.guest()
        self.f.stamp.return_value = 121
        with self.assertRaises(Takeover):
            wi.Binding(self.f.options, self.permit, self.f.process.return_value, guest=binding.guest)
        self.f.stamp.return_value = 123
        self.deny()

    def test_capture_during_observation_only_discards_frame(self):
        """同一工作窗口开始持键时，观察线程不能覆盖输入线程的捕获判定。"""
        binding = self.f.grant.workspace
        route = self.f.focus.return_value
        self.f.focus.return_value = replace(route, capture=41)
        with self.assertRaises(wi.FrameMoved):
            binding.check_observation()
        self.f.focus.return_value = route
        binding.check()
        self.assertFalse(binding.taken.is_set())

    def test_observer_takeover_survives_missing_first_frame(self):
        """取景线程发现焦点易主后，首帧等待错误不能冲掉接管。"""
        from nowtime.adapters.windows import workspace_task as task

        worker = task.Executor(self.f.options, self.f.process.return_value, Mock())
        worker._input = object()
        session = worker.session = Mock()
        session.collaboration.book.pending = False
        capture = Mock()

        def observe(*args):
            """模拟取帧失败、焦点切回及首帧超时。"""
            route = self.f.focus.return_value
            self.f.focus.return_value = replace(route, foreground=99)
            with self.assertRaises(Takeover):
                capture.call_args.args[0].check_observation()
            self.f.focus.return_value = route
            raise ValueError("首帧超时")

        session.frame_for_turn.side_effect = observe
        with patch.object(task.window_capture, "authorize", capture):
            result = worker.run("看一下当前窗口", self.permit)
        self.assertEqual(result[0], "takeover")

    def test_guest_observer_discards_frame_after_input(self):
        """模型还在等待期间，取景线程发现同窗输入也应拒绝后续采样。"""
        binding = self.guest()
        self.f.stamp.return_value += 1
        with self.assertRaises(Takeover):
            binding.check_observation()
        self.deny()

    def test_guest_loses_stamp_after_down(self):
        """按下成功后读不回时间，仍须配对释放，后续配对内不再写入。"""
        binding = self.guest()

        def send(event):
            """只在按下回执期间让时间戳读取失败。"""
            self.record(event)
            self.f.stamp.side_effect = OSError("读取失败") if len(self.events) == 1 else None

        vi.d._send.side_effect = send
        with self.assertRaises(Takeover):
            self.drag()
        self.assertTrue(binding.guest.changed)
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_guest_autonomous_drag(self):
        """每一次真实输入都会推进当前会话的输入时间，不得将自身操作误判为外部接管。"""
        binding = self.guest()

        def move(point):
            """模拟系统移动完成后的输入时间。"""
            self.moves.append(point)
            self.f.stamp.return_value += 1

        def send(event):
            """模拟系统接收按下和释放。"""
            self.record(event)
            self.f.stamp.return_value += 1

        wi.win32api.SetCursorPos.side_effect = move
        vi.d._send.side_effect = send
        self.assertIs(self.drag(), self.f.changed)
        self.assertEqual(binding.guest.stamp, 123 + len(self.moves) + len(self.events))
        wi.Binding(self.f.options, self.permit, self.f.process.return_value, guest=binding.guest)

    def test_guest_cancelled_while_checking_stamp(self):
        """最后一次按下前的时间采样期间也要响应停止。"""
        self.guest()

        def cancel_at_press():
            """让用户停止发生在时间检查与移动或按下之间。"""
            if self.moves:
                self.permit.cancel.set()
            return 124

        wi.win32api.GetTickCount.side_effect = cancel_at_press
        with self.assertRaises(DesktopError):
            self.f.action()
        self.assertEqual(len(self.moves), 1)
        self.assertFalse(self.events)

    def test_guest_during_move(self):
        """移入调用返回之前同窗键入，位置仍正确也不能继续按下。"""
        binding = self.guest()

        def move(point):
            """模拟自己移动和其它输入先后生效。"""
            self.moves.append(point)
            self.f.stamp.return_value += 2

        wi.win32api.SetCursorPos.side_effect = move
        with self.assertRaises(Takeover):
            self.f.action()
        self.assertTrue(binding.guest.changed)
        self.assertFalse(self.events)

    def test_guest_during_press(self):
        """按下和回读之间的新输入必须撤销，但仍释放已按下的按钮。"""
        binding = self.guest()

        def send(event):
            """额外推进一次会话输入时间。"""
            self.record(event)
            self.f.stamp.return_value = event.body.mouse.time + int(len(self.events) == 1)

        vi.d._send.side_effect = send
        with self.assertRaises(Takeover):
            self.drag()
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])
        self.assertTrue(binding.guest.changed)
        self.assertEqual(len(self.moves), 1)

    def test_guest_interleaved_input(self):
        """指针仍在原点，按下期间插入了其它输入。即使需要补齐释放，也不能覆盖这次接管。"""
        binding = self.guest()

        def manual(fraction, pressed):
            """在按下回执时模拟其它输入，不改变指针、窗口或焦点。"""
            if pressed:
                self.f.stamp.return_value += 1

        with patch.object(wi.pointer, "progress", side_effect=manual), self.assertRaises(Takeover):
            self.f.action()
        self.assertTrue(binding.guest.changed)
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_guest_requires_live_pairing(self):
        """来宾标记本身不构成许可，失去配对或缺失绑定均不能降级为主机输入。"""
        self.guest()
        self.paired.stop.set()
        self.deny()
        self.f.grant.workspace = None
        self.deny()

    def test_guest_identity_change_during_drag(self):
        """来宾标识或连接变化时，只能配对释放。"""
        self.guest()
        self.interrupted_drag(lambda: setattr(self.machine, "return_value", "37d304f2-9350-4324-8682-07ff01efb668"))

    def test_guest_cli_mismatch(self):
        """不能在运行中借来宾选项切换授权路径。"""
        self.guest()
        with patch.object(sys, "argv", ["nowtime", "--workspace-agent"]):
            self.deny()
        with patch.object(wi, "PATHS", SimpleNamespace(work_session=18, guest=False)):
            self.deny()

    def test_revoked_or_wrong_permit(self):
        """会话与任务的授权不可互换，也不能在租约到期后另走输入通道。"""
        with patch.object(self.f.grant, "stop", Event()):
            self.deny()
        self.worker.until = 0
        self.deny()

    def test_gesture_must_be_authorized_twice(self):
        """快照或最新选项中任一缺失手势即禁止输入。"""
        with patch.object(self.f.grant.workspace, "gestures", ("click",)):
            self.deny("scroll_down")
        with patch.object(self.f.options, "visual_gestures", ("scroll",)):
            self.deny()

    def test_unknown_activity_or_focus_stops_action(self):
        """独立前台只豁免自己的占用。未知历史、外部焦点和异常捕获仍让出。"""
        self.activity(Activity(False))
        self.deny()
        self.activity(Activity(True))
        route = self.f.focus.return_value
        for change in (dict(known=False), dict(foreground=45), dict(caret=45), dict(capture=41), dict(menu=41)):
            with self.subTest(change=change):
                self.f.focus.return_value = replace(route, **change)
                self.deny()

    def test_hover_change_cancels_press(self):
        """移动后出现悬浮层，允许已发生的指针定位，禁止继续按下。"""
        self.f.pixels.side_effect = lambda *_: self.f.changed if self.moves else self.f.original
        with self.assertRaises(DesktopError):
            self.f.action()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertFalse(self.events)

    def drag(self):
        """从负横坐标起拖，跨过坐标原点。"""
        return self.f.action("drag", end=(105, 65, 115, 75))

    def test_drag(self):
        """路径到达终点再释放，稳定观测后返回。"""
        with patch.object(wi.pointer, "progress") as report:
            self.assertIs(self.drag(), self.f.changed)
        self.assertEqual((self.moves[0], self.moves[-1]), ((-70, 60), (30, 120)))
        self.assertGreater(len(self.moves), 2)
        self.assertEqual(len(set(self.moves)), len(self.moves))
        self.assertEqual([c.args for c in report.call_args_list],
                         [(i / (len(self.moves) - 1), True) for i in range(len(self.moves))] + [(1, False)])
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_drag_path(self):
        """极短、反向或长距离都无重复点，最后一段准确落在原坐标。"""
        for end in ((0, -5), (-14, 7), (6400, -1780)):
            with self.subTest(end=end):
                path = wi._path((0, 0), end)
                self.assertEqual(path[-1], end)
                self.assertEqual(len(set(path)), len(path))
                self.assertLessEqual(len(path), 64)
                self.assertNotIn((0, 0), path)

    def interrupted_drag(self, interrupt):
        """已经按下后在第一个中间点触发中断，禁止再移动，必须配对释放。"""
        def move(point):
            self.moves.append(point)
            if len(self.moves) == 2:
                interrupt()

        wi.win32api.SetCursorPos.side_effect = move
        with self.assertRaises(DesktopError):
            self.drag()
        self.assertEqual(len(self.moves), 2)
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

    def test_cancelled_drag(self):
        """主控撤销本轮租约。"""
        self.interrupted_drag(self.permit.cancel.set)

    def test_release_on_capture_loss(self):
        """先由目标取得捕获，再丢失。即使仍是同一窗口也不继续移动。"""
        plain = self.f.focus.return_value
        self.f.focus.side_effect = lambda: replace(plain, capture=41) if len(self.moves) == 1 and self.events else plain
        self.interrupted_drag(lambda: None)

    def test_release_on_new_popup(self):
        """同一应用新增的独立窗口不能继续接收原来的拖动。"""
        self.interrupted_drag(lambda: setattr(self.f.popup, "return_value", 121))

    def test_release_on_overlay_focus(self):
        """短暂切窗事件即使没有被快照采到也立即停止。"""
        self.interrupted_drag(lambda: setattr(self.watch.verify, "side_effect", Takeover("切换了前台")))

    def test_release_on_stale_segment(self):
        """按下时调度中断，不补发过期的后续移动。"""
        with patch.object(wi, "monotonic", return_value=0) as clock:
            self.interrupted_drag(lambda: setattr(clock, "return_value", 1))

    def test_release_on_button_loss(self):
        """系统不再报告左键按住时停止拖动，保留配对收尾。"""
        self.interrupted_drag(lambda: setattr(wi.win32api.GetAsyncKeyState, "side_effect", None))

    def test_drag_marks_current_work_modified(self):
        """按下绘制使当前作品出现未保存标记，作品与窗口身份仍一致，不能误截断拖动。"""
        def move(point):
            """在实际经过首个路径点时模拟作品变脏。"""
            self.moves.append(point)
            if len(self.moves) == 2:
                self.f.title.return_value = (85, "* " + self.f.snap.title)

        wi.win32api.SetCursorPos.side_effect = move
        self.assertIs(self.drag(), self.f.changed)
        self.assertEqual(self.moves[-1], (30, 120))

    def test_same_window_capture(self):
        """即使有共同根窗口，捕获转到兄弟组件后也立即配对释放。"""
        with patch.object(wi.gui, "IsChild", return_value=True):
            route = replace(self.f.focus.return_value, capture=76)
            self.interrupted_drag(lambda: setattr(self.f.focus, "return_value", route))

    def test_drag_sibling_focus(self):
        """拖动时焦点新转到同一主窗的其它控件，不能继续移动。"""
        with patch.object(wi.gui, "IsChild", return_value=True):
            route = replace(self.f.focus.return_value, keyboard=76)
            self.interrupted_drag(lambda: setattr(self.f.focus, "return_value", route))

    def test_receiver_area_changed(self):
        """主窗未动，内部接收控件发生位移，旧位置不再有效。"""
        child = 53
        self.f.hit.return_value = child
        self.f.recipient.side_effect = lambda *_args, **_kwargs: child
        self.f.host.CurrentNativeWindowHandle = child
        area = {41: self.f.snap.rect, child: self.f.snap.rect}
        with patch.object(wi.gui, "IsChild", return_value=True), patch.object(wi.d, "_rect", side_effect=area.__getitem__):
            self.interrupted_drag(lambda: area.update({child: (-79, 50, 81, 150)}))

    def test_new_receiver_process(self):
        """同一处命中组件的进程变化后禁止继续拖动。"""
        with patch.object(wi.win32process, "GetWindowThreadProcessId", return_value=(2,85)) as identity:
            self.interrupted_drag(lambda: setattr(identity, "return_value", (2,94)))

    def test_new_receiver_thread(self):
        """主窗编号和进程相同，窗口所属线程已改变，旧拖动仍须配对释放。"""
        with patch.object(wi.win32process, "GetWindowThreadProcessId", return_value=(2,85)) as identity:
            self.interrupted_drag(lambda: setattr(identity, "return_value", (3,85)))

    def test_drag_not_click(self):
        """未超过系统拖动阈值的动作不得退化成点击。"""
        for box in ((5, 5, 15, 15), (9, 9, 19, 19)):
            with self.subTest(box=box), self.assertRaises(DesktopError):
                self.f.action("drag", end=box)
        self.assertEqual((self.moves, self.events), ([], []))

    def test_hover_focus_change_cancels_press(self):
        """移入后焦点切到同一程序的其它控件，也不得继续按下。"""
        def move(point):
            self.moves.append(point)
            self.f.focus.return_value = replace(self.f.focus.return_value, keyboard=42)

        wi.win32api.SetCursorPos.side_effect = move
        with patch.object(wi.gui, "IsChild", return_value=True), self.assertRaises(DesktopError):
            self.f.action()
        self.assertEqual(self.moves, [(-70, 60)])
        self.assertEqual(self.events, [])

    def test_existing_side_button(self):
        """侧键按住时不与工作端当前操作合成新的组合动作。"""
        for key in (wc.VK_XBUTTON1, wc.VK_XBUTTON2):
            with self.subTest(key=key), patch.object(
                    wi.win32api, "GetAsyncKeyState", side_effect=lambda vk: 0x8000 if key == vk else 0):
                self.deny()

    def test_obscured_drag(self):
        """拖动途中被无关窗口遮挡。"""
        self.interrupted_drag(lambda: setattr(self.f.hit, "return_value", 99))

    def test_disconnected_drag(self):
        """拖动途中关联的工作会话消失。"""
        self.interrupted_drag(lambda: setattr(self.child, "return_value", 0xFFFFFFFF))
