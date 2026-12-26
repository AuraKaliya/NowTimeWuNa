"""独立工作会话从日常授权进入正式视觉执行器。窗口、桌面、像素和硬件输入全部由替身提供。"""

from dataclasses import replace
import sys
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as wc

from nowtime.adapters.windows import visual_input as vi, workspace_input as wi, workspace_pipe as pipe
from nowtime.application.actions.daily import Grant
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.workspace import Permit
from nowtime.core.observation import Activity, DesktopError
from tests.actions import test_visual_input as visual


class ViewerPrivacy(TestCase):
    """主桌面整屏模型和可选目标中都不暴露外部查看器。"""

    def test_protect_viewer(self):
        """真实进程名由查询替身填入，窗口与图像全部合成。"""
        from nowtime.adapters.windows import watch, window_tree

        def query(handle, flags, buf, size):
            buf.value = r"D:\Synthetic\NowTimeWorkspace.EXE"
            return True

        rect = (0,0,90,60)
        proc = Mock()
        proc.__int__ = lambda _: 101
        self.enterContext(patch.object(window_tree.win32api, "OpenProcess", return_value=proc))
        self.enterContext(patch.object(watch.d, "_query_path", side_effect=query))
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
        with self.assertRaises(DesktopError):
            window_tree.identify(9)
        layers = watch._layers(rect)
        self.assertIsNone(layers[0].identity)
        mask = watch._privacy_mask(Mock(), layers, rect[2:], Event())
        self.assertEqual(mask.getextrema(), (255,255))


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
        wi.gui.GetCursorPos.side_effect = lambda: self.moves[-1]
        vi.d._send.side_effect = self.record
        self.worker = SimpleNamespace(stop=Event(), link=Mock(), until=float("inf"))
        self.permit = self.worker.current = Permit(self.worker)
        session = f.grant.session
        binding = wi.Binding(f.options, self.permit, f.process.return_value)
        f.grant = Grant(session, f.frame, session.last_user, self.permit, workspace=binding)
        f.grant.wait = lambda delay: f.grant.is_set()
        f.grant.ctx = ExecutionContext("独立工作", self.permit, None)
        f.pixels.side_effect = lambda *_: f.changed if self.events else f.original

    def activity(self, active):
        """只刷新现场占用情况，保留本轮来源和原始画面。"""
        self.f.feed.latest.return_value = replace(self.f.frame, snapshot=replace(self.f.snap, activity=active))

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
        self.assertIs(self.drag(), self.f.changed)
        self.assertEqual((self.moves[0], self.moves[-1]), ((-70, 60), (30, 120)))
        self.assertGreater(len(self.moves), 2)
        self.assertEqual(self.events, [(wc.MOUSEEVENTF_LEFTDOWN, 0), (wc.MOUSEEVENTF_LEFTUP, 0)])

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

    def test_same_window_capture(self):
        """即使有共同根窗口，捕获转到兄弟组件后也立即配对释放。"""
        with patch.object(wi.gui, "IsChild", return_value=True):
            route = replace(self.f.focus.return_value, capture=76)
            self.interrupted_drag(lambda: setattr(self.f.focus, "return_value", route))

    def test_new_receiver_process(self):
        """同一处命中组件的进程变化后禁止继续拖动。"""
        with patch.object(wi.win32process, "GetWindowThreadProcessId", return_value=(2,85)) as identity:
            self.interrupted_drag(lambda: setattr(identity, "return_value", (2,94)))

    def test_obscured_drag(self):
        """拖动途中被无关窗口遮挡。"""
        self.interrupted_drag(lambda: setattr(self.f.hit, "return_value", 99))

    def test_disconnected_drag(self):
        """拖动途中关联的工作会话消失。"""
        self.interrupted_drag(lambda: setattr(self.child, "return_value", 0xFFFFFFFF))
