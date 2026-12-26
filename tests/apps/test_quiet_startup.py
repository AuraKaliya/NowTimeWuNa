"""控制专用窗口首次显示的权限、会话身份和启动期间激活检查，不启动真实应用。"""

import subprocess
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from nowtime.adapters.apps.browser import session
from nowtime.adapters.windows import startup
from nowtime.core.observation import DesktopError, Takeover
from tests.apps.fixtures import explorer


class StartupTests(unittest.TestCase):
    """采样与通知互补，启动过早、暂时激活或监测失败时都应拒绝。"""

    def setUp(self):
        """只模拟一个专用进程，仅此线程上的事件可以设置激活标志。"""
        self.listen = self.enterContext(patch.object(startup, "_listen", return_value=70))
        self.release = self.enterContext(patch.object(startup, "_release", return_value=True))
        self.pump = self.enterContext(patch.object(startup.gui, "PumpWaitingMessages", return_value=0))
        self.enterContext(patch.object(startup.gui, "GetForegroundWindow", return_value=80))
        self.process = self.enterContext(
            patch.object(startup.win32process, "GetWindowThreadProcessId", return_value=(1, 2)))
        self.switch = self.enterContext(patch.object(startup.gui, "SetForegroundWindow",
                                                     side_effect=AssertionError("不得恢复前台")))

    def test_new_info(self):
        """每个受控启动请求独立指定显示参数，不修改已存窗口的状态。"""
        normal = startup.quiet_startup()
        hidden = startup.quiet_startup(hidden=True)
        self.assertTrue(normal.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(normal.wShowWindow, startup.wc.SW_SHOWNOACTIVATE)
        self.assertEqual(hidden.wShowWindow, startup.wc.SW_HIDE)

    def test_only_new_process(self):
        """禁止空 PID 扩大订阅，拒绝任何没有监测的启动。"""
        for pid in (0, -1, 2**32, False):
            with self.subTest(pid=pid), self.assertRaises(DesktopError):
                startup.StartupWatch(pid)
        self.listen.assert_not_called()
        self.listen.return_value = 0
        with self.assertRaises(DesktopError), startup.StartupWatch(42):
            self.fail("没有监测时不得开窗")
        self.release.assert_not_called()

    def test_transient_change(self):
        """即使下一次采样已恢复原焦点，启动期间的激活仍被记录。"""
        with self.assertRaises(Takeover), startup.StartupWatch(42) as watch:
            first, last, _, signal, pid, thread, flags = self.listen.call_args.args
            self.assertEqual((first, last), (startup.wc.EVENT_SYSTEM_FOREGROUND,) * 2)
            self.assertEqual((pid, thread, flags), (42, 0, startup.wc.WINEVENT_OUTOFCONTEXT))
            signal(70, first, 85, 0, 0, 42, 0)
        self.assertTrue(watch.activated)
        self.release.assert_called_once_with(70)
        self.switch.assert_not_called()

    def test_opened_too_early_or_cancelled(self):
        """订阅之前已经激活或创建途中发生取消都必须回收订阅。"""
        self.process.return_value = 1, 42
        with self.assertRaises(Takeover), startup.StartupWatch(42):
            self.fail("不应继续")
        self.release.assert_called_once_with(70)
        self.process.return_value = 1, 11
        self.release.reset_mock()
        with self.assertRaises(DesktopError), startup.StartupWatch(42):
            raise DesktopError("取消")
        self.release.assert_called_once_with(70)


class BrowserStartupTests(unittest.TestCase):
    """浏览器必须只创立一个无焦点页面，并交叉核对上下文、标签和窗口身份。"""

    def setUp(self):
        """模拟浏览器调度和事件，不连本地或远端调试端口。"""
        self.devtools, self.ctx, self.page = Mock(), Mock(), Mock()
        self.ctx.pages = []
        self.page.is_closed.return_value = False
        self.ctx.expect_page.return_value = nullcontext(SimpleNamespace(value=self.page))
        self.info = {"targetId": "page", "browserContextId": "context"}
        self.ctx.new_cdp_session.return_value.send.return_value = {"targetInfo": self.info}

        def send(name, args=None):
            """独立 BrowserContext 成功创建页面时才送达此页的事件。"""
            if name == "Target.getBrowserContexts":
                return {"browserContextIds": ["context"]}
            self.assertEqual(name, "Target.createTarget")
            self.assertEqual(args, {"browserContextId": "context", "url": "about:blank",
                                    "newWindow": True, "background": True, "focus": False})
            self.ctx.pages = [self.page]
            return {"targetId": "page"}

        self.devtools.send.side_effect = send

    def test_background(self):
        """首次窗只走后台创建目标协议。"""
        self.assertIs(session._background_page(self.devtools, self.ctx), self.page)
        self.ctx.new_page.assert_not_called()
        self.ctx.new_cdp_session.return_value.detach.assert_called_once()

    def test_cancel_pending(self):
        """尚未就绪即退出时撤销启动，不把页面登记为可操作目标。"""
        app = session.Browser()
        with (patch.object(session, "_PENDING", set()), patch.object(session, "_SESSIONS", {}),
              patch.object(app.thread, "start"), patch.object(session, "_background_page") as create):
            app.start()
            self.assertIn(app, session._PENDING)
            self.assertFalse(session._SESSIONS)
            session.close_all()
            self.assertTrue(app.closed.is_set())
            app._main()
            self.assertTrue(app.ready.is_set())
            self.assertFalse(session._PENDING or session._SESSIONS)
            create.assert_not_called()

    def test_ambiguous_context_and_unsupported(self):
        """遇到多上下文或旧协议拒绝时不回退到前台开窗。"""
        self.devtools.send.side_effect = [{"browserContextIds": ["a", "b"]},
                                          {"browserContextIds": ["a"]}, RuntimeError("unsupported")]
        with self.assertRaises(DesktopError):
            session._background_page(self.devtools, self.ctx)
        self.ctx.expect_page.assert_not_called()
        with self.assertRaises(RuntimeError):
            session._background_page(self.devtools, self.ctx)
        self.ctx.new_page.assert_not_called()
        self.assertEqual(self.devtools.send.call_count, 3)

    def test_foreign_target(self):
        """拒绝事件对应的标签与自己创建的目标不一致。"""
        self.info["targetId"] = "other"
        with self.assertRaises(DesktopError):
            session._background_page(self.devtools, self.ctx)
        self.ctx.new_cdp_session.return_value.detach.assert_called_once()

    def test_page_focus_rejected(self):
        """新页面取得前台时不展示、重排或重置焦点来掩盖激活。"""
        app = session.Browser()
        app.pid = 19
        watch = MagicMock(activated=True)
        watch.__enter__.return_value = watch
        watch.verify.side_effect = Takeover("意外激活")
        with (patch.object(session.startup, "StartupWatch", return_value=watch),
              patch.object(session.gui, "ShowWindow") as show,
              patch.object(session.gui, "SetWindowPos") as move,
              self.assertRaises(Takeover)):
            app._prepare(self.devtools, self.ctx)
        self.assertTrue(app.launched_active)
        self.page.set_content.assert_not_called()
        show.assert_not_called()
        move.assert_not_called()

    def test_network_guard(self):
        """探索期拦截非导航，普通窗口保持原有的短时导航拦截。"""
        app, route = session.Browser(fixture_html="sample"), Mock()
        app.fixture = None
        self.assertTrue(app.offline)
        route.request.is_navigation_request.return_value = False
        app.offline_until = 2
        with patch.object(session, "monotonic", side_effect=[1, 3, 4]):
            app._route(route)
            self.assertTrue(app.blocked)
            self.assertEqual(route.abort.call_count, 1)
            app.block_until = 10
            app._route(route)
            route.continue_.assert_called_once()
            route.request.is_navigation_request.return_value = True
            app._route(route)
        self.assertEqual(route.abort.call_count, 2)


class FolderStartupTests(unittest.TestCase):
    """专用 Shell 文件夹只允许非激活显示，既有窗口和接管后的窗口保持原样。"""

    def setUp(self):
        """用已有 HWND 3 和新建 HWND 5 核对不会处理历史窗口。"""
        self.view = explorer.ExplorerFixture()
        self.enterContext(patch.object(explorer.gui, "EnumWindows", side_effect=lambda fn, _: fn(3, None)))
        self.enterContext(patch.object(explorer.gui, "IsWindowVisible", return_value=True))
        self.enterContext(patch.object(explorer.gui, "GetForegroundWindow", return_value=3))
        self.enterContext(patch.object(explorer.win32process, "GetWindowThreadProcessId", return_value=(1, 9)))
        self.last = self.enterContext(patch.object(explorer.win32api, "GetLastInputInfo", return_value=23))
        self.enterContext(patch.object(self.view, "_new_window", return_value=5))
        self.enterContext(patch.object(self.view, "_matches", return_value=True))
        self.enterContext(patch.object(explorer, "_children", side_effect=lambda *a, **kw:
                                     [7] if a[1] == "SHELLDLL_DefView" else []))
        self.enterContext(patch.object(explorer.gui, "IsIconic", return_value=True))
        self.enterContext(patch.object(explorer.d, "_target", return_value=(9, "专用测试文件夹")))
        self.enterContext(patch.object(self.view, "snapshot",
                                     return_value=SimpleNamespace(controls=[
                                         SimpleNamespace(name=s, role=50007) for s in self.view.names])))
        self.launch = self.enterContext(patch.object(explorer, "_open_background"))
        self.show = self.enterContext(patch.object(explorer.gui, "ShowWindow"))

    def test_replaced_preload_host(self):
        """预载窗口已退出时只找同一请求的新宿主，不重复开窗。"""
        self.view._new_window.side_effect = [4, 5]
        self.view._matches.side_effect = lambda: self.view.root == 5
        with patch.object(explorer.gui, "IsWindow", return_value=False), patch.object(explorer, "sleep"):
            self.view._open()
        self.launch.assert_called_once()
        self.assertEqual(self.view.root, 5)
        self.show.assert_called_once_with(5, startup.wc.SW_SHOWNOACTIVATE)

    def test_show_minimized(self):
        """首窗若已最小化，验证专用身份后不切换焦点地显示。"""
        self.view._open()
        self.launch.assert_called_once_with(self.view.path)
        self.view._new_window.assert_called_once_with({3})
        self.show.assert_called_once_with(5, startup.wc.SW_SHOWNOACTIVATE)

    def test_takeover(self):
        """最小化启动期间输入已改变时不再改变窗口状态。"""
        self.last.side_effect = [23, 42]
        with self.assertRaises(RuntimeError):
            self.view._open()
        self.show.assert_not_called()


class FolderServiceTests(unittest.TestCase):
    """只向桌面服务请求新建专用窗口，避免 Shell 的默认激活语义。"""

    def test_folder_command(self):
        """动态 COM 的 HWND 输出需要传入整数，不得自动查找已有个人标签页。"""
        import pythoncom
        from win32com.client import dynamic

        path = explorer.ExplorerFixture().path
        service, desktop = Mock(), Mock()
        windows = service.Windows.return_value
        windows.FindWindowSW.return_value = desktop
        provider = desktop._oleobj_.QueryInterface.return_value
        with (patch.object(dynamic, "Dispatch", return_value=service),
              patch.object(explorer.shell, "SHParseDisplayName", return_value=(b"pidl", 0)) as resolve,
              patch.object(explorer.shell, "ShellExecuteEx") as launch):
            explorer._open_background(path)
        windows.FindWindowSW.assert_called_once_with(pythoncom.Empty, pythoncom.Empty,
                                                    explorer.shellcon.SWC_DESKTOP, 0,
                                                    explorer.shellcon.SWFO_NEEDDISPATCH)
        windows.Item.assert_not_called()
        resolve.assert_called_once_with(str(path), 0)
        provider.QueryService.return_value.BrowseObject.assert_called_once_with(
            b"pidl", explorer.shellcon.SBSP_NEWBROWSER | 0x80000)
        launch.assert_not_called()
