"""只用内存中的合成画面和窗口替身，检查纯视觉输入的权限和真实提交边界。"""

from contextlib import nullcontext
from dataclasses import replace
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from PIL import Image

from nowtime.adapters.windows import visual_input as vi
from nowtime.application.actions.daily import Grant
from nowtime.application.actions.execution import ExecutionContext
from nowtime.core.observation import Activity, Control, DesktopError, Frame, Snapshot, Source, Takeover


class VisualInputTests(TestCase):
    """使用生产授权、定向消息编码和拖动释放逻辑，系统调用全部由当前测试替代。"""

    def setUp(self):
        """创建负坐标窗口和不占用该窗口的合成输入路由。"""
        self.original = Image.new("RGB", (160, 100), "#205093")
        self.changed = self.original.copy()
        self.changed.putpixel((10, 10), (237, 190, 140))
        self.snap = Snapshot(41, "绘图应用", 85, (-80, 50, 80, 150), (), "图", 1, activity=Activity(True))
        self.frame = Frame(1, 1, True, "图", "", self.snap, self.snap.rect, autonomous=True)
        self.source = Source(41, self.snap.title, 85)
        self.options = SimpleNamespace(source=self.source, autonomous=True, operate=True,
                                       progressive=True, visual_explore=True, visual_gestures=("click", "scroll", "drag"))
        self.feed = Mock()
        self.feed.latest.return_value = self.frame
        session = SimpleNamespace(source=self.source, options=self.options, closed=Event(), interrupted=False,
                                  last_user="选择工具", feed=self.feed, collaboration=Mock(), owns=lambda _: True)
        self.grant = Grant(session, self.frame, session.last_user, Event())
        self.grant.wait = lambda delay: self.grant.is_set()
        self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
        self.host = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentIsPassword=False,
                                    CurrentControlType=50032, CurrentNativeWindowHandle=41, CurrentName="绘图应用",
                                    CurrentClassName="SyntheticWindow", GetRuntimeId=Mock(return_value=(41, 5)))
        api = Mock()
        api.ElementFromHandle.return_value = self.host
        self.enterContext(patch.object(vi.d, "_session", return_value=nullcontext(api)))
        self.enterContext(patch.object(vi.d, "_actions", Lock()))
        self.title = self.enterContext(patch.object(vi.d, "_target", return_value=(85, self.snap.title)))
        self.process = self.enterContext(patch.object(vi.window_tree, "process", return_value=(3, "Drawing")))
        self.enterContext(patch.object(vi.d, "_rect", return_value=self.snap.rect))
        self.root = self.enterContext(patch.object(vi.d, "foreground_root", return_value=41))
        self.recipient = self.enterContext(patch.object(vi.controls, "recipient", return_value=41))
        self.enterContext(patch.object(vi.win32process, "GetWindowThreadProcessId", return_value=(2, 85)))
        self.enterContext(patch.object(vi.d.win32api, "GetSystemMetrics", return_value=4))
        self.enterContext(patch.object(vi.gui, "ScreenToClient", side_effect=lambda h, p: (p[0]+80, p[1]-50)))
        self.enterContext(patch.object(vi.gui, "IsWindow", return_value=True))
        self.enterContext(patch.object(vi.gui, "IsWindowVisible", return_value=True))
        self.kind = self.enterContext(patch.object(vi.gui, "GetClassName", return_value="SyntheticWindow"))
        self.popup = self.enterContext(patch.object(vi.gui, "GetWindow", return_value=41))
        self.hit = self.enterContext(patch.object(vi.gui, "WindowFromPoint", return_value=41))
        route = vi.input_focus.Routing(73, 74, 0)
        self.focus = self.enterContext(patch.object(vi.input_focus, "current", return_value=route))
        self.enterContext(patch.object(vi.input_focus, "belongs", side_effect=lambda root, hwnd: root == hwnd))
        self.pixels = self.enterContext(patch.object(vi.d, "_client_pixels", return_value=self.original))
        self.scan = self.enterContext(patch.object(vi.d, "_scan", return_value=()))
        self.sent = self.enterContext(patch.object(vi.background, "_message"))
        for module, name in ((vi.d, "_send"), (vi.gui, "SetForegroundWindow"), (vi.d.win32api, "SetCursorPos")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("不得使用真人输入通道")))

    def action(self, kind="click", first=(5, 5, 15, 15), end=None):
        """用同一真实许可调用一步。"""
        return vi.perform(self.snap, self.grant, self.original, kind, first, end)

    def test_daily_to_window_messages(self):
        """从真实日常入口走到定向消息，只有消息命中模拟应用中正确工具才改变实际像素。"""
        from time import monotonic
        from nowtime.application.actions import online
        from nowtime.application.actions.execution import ActionFence
        from nowtime.application.modes import standard
        from nowtime.application.session import Session, Options
        from tests.actions.test_visual import scene, candidate, choose, effect
        from PIL import ImageDraw
        import json

        original = scene()
        snap = replace(self.snap, created=monotonic(), rect=(-80,50,920,1050))
        self.feed.latest.return_value = replace(self.frame, snapshot=snap, created=snap.created, rect=snap.rect)
        self.feed.history.return_value = []
        self.enterContext(patch.object(vi.d, "_rect", return_value=snap.rect))
        self.pixels.side_effect = lambda *_: original.copy()

        def response(h, msg, wp, lp):
            """确认软件只在正确图标抬起后才切换。"""
            self.assertEqual(h, 41)
            x, y = lp & 65535, (lp >> 16) & 65535
            self.assertTrue(20 <= x < 50 and 100 <= y < 130)
            if msg == vi.wc.WM_LBUTTONUP:
                ImageDraw.Draw(original).rectangle((20,100,49,129), fill="blue")

        self.sent.side_effect = response
        opts = Options(self.source, operate=True, autonomous=True, progressive=True,
                       visual_explore=True, visual_gestures=("click",))
        s = Session(opts, Mock(), factory=lambda *_: self.feed)
        words = "选中裁切工具"
        s.begin(words)
        stream = self.enterContext(patch.object(online.turns.providers, "stream"))
        stream.side_effect = [[json.dumps(row)] for row in (candidate("tool",[20,100,50,130]),
                                                           choose("tool","inactive"), effect("selected"))]
        post = Mock()
        host = SimpleNamespace(deep=None, question=words, steps=[], action_fence=ActionFence(),
                               cfg=SimpleNamespace(provider=SimpleNamespace(vision=True)),
                               work=lambda f: f(Event(), post))
        standard.LiveLink.request(SimpleNamespace(owner=host, current=s))
        self.assertEqual(self.sent.call_count, 2)
        self.assertEqual(original.getpixel((32,115)), (0,0,255))
        self.assertEqual(host.action_fence.last.effect, "已满足")
        self.assertEqual(post.call_args.args[0], "result")
        self.assertEqual([c.args[1].pressed for c in post.call_args_list
                          if c.args[0] == "visual_pointer" and c.args[1]], [False,True,False])
        self.assertEqual(self.focus.return_value, vi.input_focus.Routing(73,74,0))

    def test_read_private_pixels(self):
        """从原客户区取图。截图前后的敏感检查缺一不可。"""
        self.assertIs(vi.read(self.snap, self.grant), self.original)
        self.pixels.assert_called_once_with(41, self.snap.rect)
        self.assertEqual(self.scan.call_count, 2)
        self.assertTrue(all(c.args[-1] is True for c in self.scan.call_args_list))
        self.scan.side_effect = [(), DesktopError("新密码框")]
        with self.assertRaisesRegex(DesktopError, "新密码框"):
            vi.read(self.snap, self.grant)
        self.sent.assert_not_called()

    def test_invalid_scope(self):
        """未授权、多窗、跟随、专业权限变化、原窗口身份失效和接管均不能读取。"""
        for key in ("visual_explore", "autonomous", "progressive", "operate"):
            with self.subTest(key=key), patch.object(self.options, key, False), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        for change in (dict(vision=False), dict(follow=True), dict(pid=76), dict(hwnd=76),
                       dict(title="另一个文档"), dict(peers=(Source(32, "其他", 94),))):
            source = replace(self.source, **change)
            with self.subTest(change=change), patch.object(self.options, "source", source), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        for change in (dict(capabilities=(object(),)), dict(rect=(0, 0, 160, 100)),
                       dict(activity=Activity(True, entered=((41, 2),))), dict(activity=Activity(False))):
            self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, **change))
            with self.subTest(change=change), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        self.pixels.assert_not_called()

    def test_no_host_fallback(self):
        """专用宿主、独立弹窗和敏感标题在取景前停止。"""
        for name in ("CabinetWClass", "Chrome_WidgetWin_1", "WordPadClass", "#32770", "MozillaWindowClass"):
            self.kind.return_value = name
            with self.subTest(name=name), self.assertRaises(DesktopError):
                self.action()
        self.kind.return_value = "SyntheticWindow"
        self.process.return_value = (3, "Firefox")
        with self.assertRaisesRegex(DesktopError, "浏览器"):
            self.action()
        self.process.return_value = (3, "Drawing")
        self.popup.return_value = 82
        with self.assertRaisesRegex(DesktopError, "弹出"):
            self.action()
        self.popup.return_value = 41
        with patch.object(vi.d, "_target", return_value=(85, "密钥")), self.assertRaises(DesktopError):
            self.action()
        self.pixels.assert_not_called()
        self.sent.assert_not_called()

    def test_unsaved_marker(self):
        """仅在手势结束后允许新出现的未保存标志，其他窗口标题始终拒绝。"""
        def unsaved(hwnd, msg, wp, lp):
            """模拟编辑作品后的新标题。"""
            if msg == vi.wc.WM_LBUTTONUP:
                self.title.return_value = (85, "* 绘图应用")
                self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, title="* 绘图应用"))

        self.sent.side_effect = unsaved
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(), self.changed)
        self.title.return_value = (85, "绘图应用 · 其他作品")
        with self.assertRaises(DesktopError):
            vi.read(self.snap, self.grant)
        self.assertEqual(self.pixels.call_count, 4)

    def test_invalid_geometry_and_operation(self):
        """拒绝非法手势、非物理整数坐标、越界和会退化为点击的拖动。"""
        for args in (("press",), ("click", (0, 0, 30, 20), (0, 0, 10, 12)), ("drag",),
                     ("click", (-1, 0, 10, 10)), ("scroll_down", (3, 5, 83, 101)),
                     ("click", (True, 0, 10, 10)), ("click", (0, 0, 2, 10)),
                     ("drag", (5, 5, 15, 15), (5, 5, 16, 16))):
            with self.subTest(args=args), self.assertRaises(DesktopError):
                self.action(*args)
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_blocked_corridor(self):
        """禁止穿过控件、不可用区域、受保护操作或被外部窗口遮挡的手势。"""
        node = Control(50032, "容器", "容器", (-30, 60, -28, 69), (), True, False)
        for change in (dict(role=50000), dict(blocked=True), dict(enabled=False), dict(name="批准")):
            self.scan.return_value = (replace(node, **change),)
            with self.subTest(change=change), self.assertRaises(DesktopError):
                self.action("drag", end=(125, 5, 135, 15))
        self.scan.return_value = ()
        self.hit.side_effect = lambda point: 77 if point == (-20, 60) else 41
        with self.assertRaisesRegex(DesktopError, "遮挡"):
            self.action("drag", end=(125, 5, 135, 15))
        self.hit.side_effect = None
        self.recipient.side_effect = [41, 99]
        with self.assertRaises(DesktopError):
            self.action("drag", end=(125, 5, 135, 15))
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_recheck_at_first_message(self):
        """首次提交前出现一像素变化、接管、隐藏控件、弹窗或撤权，均为未发出。"""
        self.pixels.side_effect = [self.original, self.changed]
        with self.assertRaisesRegex(DesktopError, "改变") as stopped:
            self.action()
        self.assertNotIsInstance(stopped.exception, Takeover)
        self.pixels.side_effect = None
        self.host.CurrentIsOffscreen = True
        with self.assertRaises(DesktopError):
            self.action()
        self.host.CurrentIsOffscreen = False
        self.grant.wait = lambda delay: setattr(self.popup, "return_value", 90)
        with self.assertRaisesRegex(DesktopError, "弹出"):
            self.action()
        self.popup.return_value = 41
        self.grant.wait = lambda delay: self.grant.stop.set()
        with self.assertRaises(DesktopError):
            self.action()
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()
        self.assertFalse(vi.d._actions.locked())

    def test_click_waits_for_stable_change_and_disallows_replay(self):
        """原帧滞后、短暂闪动后只返回连续相同的新帧，同一步不能再提交。"""
        transient = Image.new("RGB", self.original.size, "#116020")
        self.pixels.side_effect = [self.original]*3 + [transient, self.original, self.changed, self.changed]
        self.assertIs(self.action(), self.changed)
        self.assertEqual(self.pixels.call_count, 7)
        point = vi.background._packed(10, 10)
        self.assertEqual(self.sent.call_args_list,
                         [call(41, vi.wc.WM_LBUTTONDOWN, vi.wc.MK_LBUTTON, point),
                          call(41, vi.wc.WM_LBUTTONUP, 0, point)])
        self.pixels.side_effect = None
        with self.assertRaises(DesktopError):
            self.action()
        self.assertEqual(self.sent.call_count, 2)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")

    def test_single_wheel_step(self):
        """定向滚轮每次一格，使用负坐标所在显示器的物理屏幕坐标。"""
        for kind, delta in (("scroll_up", 120), ("scroll_down", -120)):
            self.sent.reset_mock()
            self.grant.ctx = ExecutionContext("滚动", self.grant.stop, None)
            self.pixels.side_effect = [self.original]*2 + [self.changed]*2
            self.assertIs(self.action(kind), self.changed)
            self.sent.assert_called_once_with(41, vi.wc.WM_MOUSEWHEEL, (delta & 65535) << 16,
                                              vi.background._packed(-70, 60))
        self.pixels.side_effect = None
        self.grant.ctx = ExecutionContext("子窗口", self.grant.stop, None)
        self.root.return_value = 71
        self.popup.return_value = 71
        with self.assertRaisesRegex(DesktopError, "子窗口"):
            self.action("scroll_down")
        self.assertEqual(self.grant.ctx.submission, "未发出")

    def test_marker_and_real_obstruction(self):
        """只有登记、进程、透明样式和下方窗口同时匹配，才允许指针覆盖目标。"""
        self.hit.return_value = 100
        self.enterContext(patch.object(vi.pointer, "is_overlay", return_value=True))
        self.enterContext(patch.object(vi.gui, "GetWindowLong", return_value=vi.wc.WS_EX_TRANSPARENT))
        self.enterContext(patch.object(vi.gui, "GetWindowRect", return_value=self.snap.rect))
        self.enterContext(patch.object(vi.gui, "IsIconic", return_value=False))
        self.enterContext(patch.object(vi.win32process, "GetWindowThreadProcessId",
                                       side_effect=lambda h: (2, vi.os.getpid() if h == 100 else 85)))
        self.popup.side_effect = lambda h, flag: 89 if h == 100 else 41
        with self.assertRaisesRegex(DesktopError, "遮挡"):
            self.action()
        self.sent.assert_not_called()
        self.popup.side_effect = None
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        progress = self.enterContext(patch.object(vi.pointer, "progress"))
        events = Mock()
        events.attach_mock(self.sent, "send")
        events.attach_mock(progress, "progress")
        self.assertIs(self.action(), self.changed)
        point = vi.background._packed(10, 10)
        self.assertEqual(events.mock_calls, [
            call.send(41, vi.wc.WM_LBUTTONDOWN, vi.wc.MK_LBUTTON, point), call.progress(0, True),
            call.send(41, vi.wc.WM_LBUTTONUP, 0, point), call.progress(0, False)])

    def test_unknown_after_submit(self):
        """无响应或点击超时都保留待核对，禁止补发，超时同样抬起。"""
        with self.assertRaisesRegex(DesktopError, "结果待核实"):
            self.action("scroll_down")
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.sent.reset_mock()
        self.grant.ctx = ExecutionContext("点击", self.grant.stop, None)
        self.sent.side_effect = [DesktopError("超时"), None]
        with self.assertRaisesRegex(DesktopError, "超时"):
            self.action()
        self.assertEqual([c.args[1] for c in self.sent.call_args_list], [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertFalse(vi.d._actions.locked())

    def test_channel_binding(self):
        """后台点击授权不能扩展到滚动和拖动。"""
        with patch.object(self.options, "visual_gestures", ("click",)):
            for kind in ("drag", "scroll_down", "scroll_up"):
                with self.assertRaisesRegex(DesktopError, "手势"):
                    self.action(kind)
        self.sent.assert_not_called()

    def test_drag_and_takeover(self):
        """正常拖到终点。用户切入又切走后按最后一处成功移动位置松开，不跳到终点。"""
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        with patch.object(vi.pointer, "progress") as progress:
            self.assertIs(self.action("drag", end=(125, 5, 135, 15)), self.changed)
            progress.assert_called_with(1, False)
        self.assertEqual(self.sent.call_count, 14)
        self.assertEqual(self.sent.call_args.args, (41, vi.wc.WM_LBUTTONUP, 0, vi.background._packed(130, 10)))

        def interrupt(hwnd, msg, wp, lp):
            """记录一度进入目标后恢复其他窗口的事件。"""
            if msg == vi.wc.WM_MOUSEMOVE:
                activity = Activity(True, entered=((41, 2),))
                self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, activity=activity))

        self.sent.reset_mock()
        self.sent.side_effect = interrupt
        self.pixels.side_effect = None
        self.grant.ctx = ExecutionContext("中断", self.grant.stop, None)
        with self.assertRaises(Takeover):
            self.action("drag", end=(125, 5, 135, 15))
        self.assertEqual(self.sent.call_count, 3)
        self.assertEqual(self.sent.call_args.args, (41, vi.wc.WM_LBUTTONUP, 0, vi.background._packed(20, 10)))
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertFalse(vi.d._actions.locked())

    def test_capture_after_submission(self):
        """应用收到消息后夺取真人鼠标捕获时，回读不能报成功。"""
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.sent.side_effect = lambda *_: setattr(self.focus, "return_value", vi.input_focus.Routing(73, 74, 41))
        with self.assertRaises(Takeover):
            self.action("scroll_down")
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
