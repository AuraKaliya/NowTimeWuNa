"""在线入口的出站校验。只用内存夹具，不调用服务、不打开窗口。"""

from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import workspace
from nowtime.application.session import Options, Session
from nowtime.core.observation import DesktopError, Region, Screen, Source
from tests.actions.benchmark import library
from tests.desktop.fixtures import online_guard as live
from tests.support.session_frames import frame, NODE, RECT


def snapshot(src):
    """只使用合成身份及虚构控制项。"""
    return replace(frame(1).snapshot, hwnd=src.hwnd, pid=src.pid, title=src.title)


def host(case, hwnd=11):
    """模拟已经完成管道握手的专用子进程。"""
    a = live.Host(case)
    a.hwnd, a.pid, a.validate = hwnd, 100 + hwnd, Mock()
    return a


class OutboundTests(TestCase):
    def setUp(self):
        self.tasks = {t["id"]: t for t in library()["tasks"]}
        self.target = self.enterContext(patch.object(live.foreground, "_target"))
        self.browser = self.enterContext(patch.object(live.browsers, "find"))
        self.belongs = self.enterContext(patch.object(live.blender, "_belongs", return_value=True))

    def prepare(self, case, a, src, b=None, snap=None):
        """保留产品会话对单窗、窗口组和模拟显示器的实际来源校验。"""
        feed = Mock()
        session = Session(Options(src, operate=True, autonomous=True), Mock(), lambda *_: feed)
        self.addCleanup(session.close)
        session.last_user = self.tasks[case]["instruction"]
        f = replace(frame(1), snapshot=snap or snapshot(src), autonomous=True)
        feed.latest.return_value = f
        guard = live.OnlineGuard(self.tasks[case], a, b, session)
        guard.check(f)
        return guard, f

    def test_change_or_stale(self):
        """旧帧仍在手中不能替代当前有效授权，错误不泄漏原始文字。"""
        a = host("WIN-01")
        guard, f = self.prepare(a.case, a, a.source())
        self.assertTrue(guard.allow(NODE))
        self.assertFalse(guard.allow(replace(NODE, name="地址和搜索栏")))
        for invalid in (None, replace(f, snapshot=replace(f.snapshot, pid=0)), replace(f, version=0)):
            guard.session.feed.latest.return_value = invalid
            with self.assertRaises(DesktopError):
                guard.check(f)
        guard.session.feed.latest.return_value = f
        guard.session.last_user = "秘密"
        with self.assertRaises(DesktopError) as exc:
            guard.check(f)
        self.assertNotIn("秘密", str(exc.exception))
        guard.session.last_user = guard.words
        a.validate.side_effect = RuntimeError("已被关闭")
        with self.assertRaises(DesktopError):
            guard.check(f)
        with self.assertRaises(DesktopError):
            live.OnlineGuard(dict(self.tasks[a.case], instruction="其他请求"), a, None, guard.session)

    def test_stale_coordinate_placeholder(self):
        a = host("WIN-09")
        guard, _ = self.prepare(a.case, a, a.source())
        for role in (50002, 50020):
            self.assertTrue(guard.allow(replace(NODE, role=role, name="显示行号")))
        self.assertFalse(guard.allow(replace(NODE, role=50020, name="私人文字")))

    def test_review_after_dialogue_cleared(self):
        """完成后复核仍仅允许该轮原话，不接受其它用例、空白或历史拼接。"""
        a = host("WIN-01")
        guard, f = self.prepare(a.case, a, a.source())
        original = self.tasks[a.case]["instruction"]
        guard.session.complete("已核实目标状态。")
        self.assertEqual(guard.session.last_user, "")
        guard.check(f)
        guard.check_words(original)
        for words in ("", None, self.tasks["WIN-03"]["instruction"], original + "\n其它内容"):
            with self.subTest(words=words), self.assertRaises(DesktopError):
                guard.check_words(words)

    def test_group_and_display(self):
        """拒绝带其它窗口内容的同一组和同一个模拟显示器编号。"""
        a, b = host("COOP-02"), host("wrap", 12)
        src = replace(a.source(), peers=(b.source(),))
        first, second = snapshot(a.source()), snapshot(b.source())
        group = workspace.combine(src, (first, second), first.created)
        guard, f = self.prepare(a.case, a, src, b, group)
        with self.assertRaises(DesktopError):
            guard.check(replace(f, snapshot=replace(group, clients=(second, first))))
        a = host("COOP-04")
        client = snapshot(a.source())
        src = Source(monitor=313, interactive=True)
        screen = Screen(0, "测试专用显示器", 0, RECT, client.controls, None, client.created,
                        313, (Region(RECT, client),), ((0, 0),), b"")
        guard, f = self.prepare(a.case, a, src, snap=screen)
        with self.assertRaises(DesktopError):
            guard.check(replace(f, snapshot=replace(screen, regions=(Region(RECT, first),))))

    def test_dedicated_page(self):
        """只发布独立页面上已知的控件标签，排除工具栏及替换的实例。"""
        token = "0123456789abcdef"
        title = f"NowTime WEB {token} - Google Chrome"
        browser = object.__new__(live.web._Observed)
        browser.hwnd, browser.pid, browser.closed = 11, 29, Event()
        browser.fixture = live.web._PAGE.replace("TOKEN", token)
        self.target.return_value = (29, title)
        for case, (role, label) in live._WEB.items():
            a = object.__new__(live.web.WebTask)
            a.hwnd, a.pid, a.title, a.case, a.done, a.read = 11, 29, title, case, Event(), browser.measure
            self.browser.return_value = None if case == "WEB-04" else browser
            browser.navigated_at = 0
            guard, f = self.prepare(case, a, Source(11, title, 29, case in ("WEB-02", "WEB-03")))
            self.assertTrue(guard.allow(replace(NODE, role=role, name=label)))
            self.assertFalse(guard.allow(replace(NODE, role=role, name="收藏夹")))
            if case != "WEB-04":
                browser.navigated_at = guard.session.started
                with self.assertRaises(DesktopError):
                    guard.check(f)
                browser.navigated_at = 0
            self.browser.return_value = browser if case == "WEB-04" else None
            with self.assertRaises(DesktopError):
                guard.check(f)

    def test_file_view_and_blender(self):
        """文件只出站固定列表项。Blender 无控件文字，也不调用实例控制管道。"""
        a = live.files.FileTask("FILE-01")
        a.created, a.hwnd, a.pid, a.title, a._check = True, 11, 29, "专用列表", Mock()
        guard, f = self.prepare(a.case_id, a, a.source())
        self.assertTrue(guard.allow(replace(NODE, role=50007, name="样本.txt")))
        self.assertFalse(guard.allow(replace(NODE, role=50007, name="同名文档.txt")))
        a.path = live.TMP / "private"
        with self.assertRaises(DesktopError):
            guard.check(f)
        proc = Mock(pid=21)
        proc.poll.return_value = None
        a = live.blender.BlenderTask(proc, live.TMP / "blend-task-0123456789abcdef")
        a.hwnd, a.case, a._send = 7, "BLEND-01", Mock(side_effect=AssertionError("不应调用管道"))
        self.target.return_value = (21, "* Blender")
        guard, f = self.prepare(a.case, a, Source(7, "Blender", 21, False))
        self.assertFalse(guard.allow(NODE))
        self.target.return_value = (21, "个人工程")
        with self.assertRaises(DesktopError):
            guard.check(f)
        a._send.assert_not_called()
