"""陌生应用仅用合成视图与 DOM 替身，绝不打开浏览器或调用模型。"""

import json
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.browser.explore import LocalPage, Surface
from nowtime.adapters.apps.browser import explore
from nowtime.core.observation import DesktopError
from tests.apps.fixtures import atlas


def task(kind="orders", target=0):
    """专用页面替身。模型动作只到命令边界，独立读数由测试单独改变。"""
    data = atlas.Dataset(kind, target)
    host = Mock(hwnd=18, title=data.title, fixture=data.html, launched_active=False)
    host.measure.return_value = dict(clicks=0, inputs=0, opens=0, lines=[], unexpected=False)
    return atlas.Atlas(data, host)


class ProjectTests(TestCase):
    """验证可见范围、查询授权和终态所需的交叉证据。"""

    def test_browser_accessibility_warmup(self):
        """初始 UIA 可能只有工具栏。仅补采缺项，取消须阻止下一次补采。"""
        first = Mock(controls=())
        button = Mock(role=50000)
        button.name = "工单中心"
        ready = Mock(controls=(button,))
        stop, wait = Event(), Mock()
        with (patch.object(explore.d, "_observe", side_effect=[first, ready, first]) as scan,
              patch.object(explore.uia, "guard") as check):
            current = explore._ready_snapshot(Mock(), 8, "button", "工单中心", stop, wait)
            self.assertIs(current, ready)
            wait.assert_called_once_with(80)
            wait.side_effect = lambda _: stop.set()
            with self.assertRaisesRegex(DesktopError, "已取消"):
                explore._ready_snapshot(Mock(), 8, "button", "工单中心", stop, wait)
            self.assertEqual(scan.call_count, 3)
            self.assertEqual(check.call_count, 3)

    def test_routes_without_oracle(self):
        """所有视图均可达，初始界面不能提前暴露详情或真值。"""
        for kind in ("orders", "catalog"):
            for target in (0, 1):
                data = atlas.Dataset(kind, target)
                pages = json.loads(data.html.split("const screens = ", 1)[1].split(";\n", 1)[0])
                self.assertNotIn("https://", data.html)
                self.assertIn("default-src 'none'", data.html)
                self.assertRegex(data.code, "^QX-[0-9]{4}$")
                self.assertIn(data.file, atlas.FILES)
                for name, screen in pages.items():
                    buttons = []
                    for label, next_page in screen["nav"]:
                        self.assertTrue(next_page in pages or next_page == "search")
                        buttons.append(("button", label, ""))
                    fields = (screen["trail"], screen["title"], *screen["lines"])
                    page = Mock()
                    page.evaluate.return_value = fields, buttons
                    current = Surface.read(page)
                    out, _ = data.project(current, 3)
                    serialized = json.dumps(out, ensure_ascii=False)
                    self.assertNotIn(data.title, serialized)
                    if name == data.goal:
                        self.assertIn(data.code, serialized)
                        self.assertIn(data.file, serialized)
                    else:
                        self.assertNotIn(data.code, serialized)
                        if not screen.get("detail"):
                            self.assertNotIn(data.file, serialized)

    def test_unapproved_content(self):
        """真实标题、未登记文字、控件或未获许可的输入不得转交。"""
        t = task()
        for view in (Surface((t.data.title,), ()), Surface(("松屿工单",), (("button", "外部控件", ""),)),
                     Surface(("松屿工单",), (("textbox", "工单号", "SY-5268"),))):
            t.browser.capture.return_value = view
            with self.assertRaises(DesktopError):
                t.observe()

    def test_current_frame_and_query(self):
        """没有观察或输入身份错误时不能提交，同一观察不能提交两次。"""
        t = task()
        t.browser.capture.return_value = Surface(("松屿工单",), (("textbox", "工单号", ""),))
        with self.assertRaises(DesktopError):
            t.perform("query", "SY-4312", Event())
        self.assertEqual(t.observe()["actions"][0]["id"], "query")
        for value in ("", "SY-5268", "SY-4312\n", "SY-4312;", None):
            with self.assertRaises(DesktopError):
                t.perform("query", value, Event())
        t.perform("query", "SY-4312", Event())
        with self.assertRaises(DesktopError):
            t.perform("query", "SY-4312", Event())
        t.browser.perform.assert_called_once()
        t.browser.capture.return_value = Surface(("松屿工单",), (("button", "查询", ""),))
        button = t.observe()["actions"][0]["id"]
        t.browser.capture.return_value = Surface(("松屿工单",), (("button", "团队公告", ""),))
        self.assertNotEqual(button, t.observe()["actions"][0]["id"])
        with self.assertRaises(DesktopError):
            t.perform(button, "", Event())
        t.browser.perform.assert_called_once()

    def test_independent_evidence(self):
        """重复遍历、错误明细、缺少输入事件或伪造事件，即使读到正确答案也不能通过。"""
        t = task()
        t.steps = 5
        sample = dict(clicks=4, inputs=1, opens=1, lines=t.data.expected, unexpected=False)
        t.browser.measure.return_value = sample
        self.assertTrue(t.verify()["found"])
        for change in (dict(opens=2), dict(lines=t.data.expected[:-1]), dict(unexpected=True),
                       dict(inputs=0, clicks=5), dict(clicks=5)):
            t.browser.measure.return_value = dict(sample, **change)
            self.assertFalse(t.verify()["found"])

    def test_bindings_and_cancellation(self):
        """重复名称、受限按钮、换页、取消、已填写和不可见控件均不得产生输入。"""
        t = task()
        page = Mock()
        for labels in (["查询", "查询"], ["上传"], ["提交"], [""]):
            page.evaluate.return_value = [["文字"], [["button", label, ""] for label in labels]]
            with self.assertRaises(DesktopError):
                Surface.read(page)
        t.browser.fixture = "另一窗口"
        with self.assertRaises(DesktopError):
            t.validate()
        view = Surface(("松屿工单",), (("button", "查询", ""), ("textbox", "工单号", "原稿")))
        host = LocalPage("chrome", t.data.html, t.data.title)
        stop = Event()
        with patch.object(host, "validate"), patch.object(host.requests, "put_nowait") as put:
            for role, name, value in (("button", "查询", "正文"), ("textbox", "工单号", "新"),
                                      ("button", "清空", "")):
                with self.assertRaises(DesktopError):
                    host.perform(view, role, name, value, stop)
            stop.set()
            with self.assertRaises(DesktopError):
                host.perform(view, "button", "查询", "", stop)
            put.assert_not_called()
