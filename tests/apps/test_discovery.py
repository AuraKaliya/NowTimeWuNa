"""协作浏览器的通用页内探索。只核验合成菜单、页面版本和操作边界，不开真实浏览器。"""

from concurrent.futures import Future
from contextlib import nullcontext
import json
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.browser import discovery as web
from nowtime.adapters.apps.browser.document_view import View
from nowtime.core.observation import DesktopError, Source, Takeover


def candidate(kind, label, number=1, anchor=""):
    """合成浏览器线程返回的可见节点。"""
    return kind, label, anchor, number, [2, 4, 80, 20]


def project(*items, words="查找记录 A-5320", text=("记录检索",), offline=False):
    """给不涉及驱动线程的测试提供页面读数。"""
    return View.project((text, items), words, offline)


class ProjectionTests(TestCase):
    """用未登记业务词表的页面检查陌生菜单与隐私规则。"""

    def test_navigation_and_duplicate(self):
        view = project(candidate("visit", "分类中心"), candidate("visit", "查看", 2),
                       candidate("visit", "查看", 3), candidate("search", "档案号", 4),
                       candidate("visit", "归属甲", 5), candidate("visit", "归属乙", 6),
                       words="在归属乙中查编号 A-5320")
        self.assertEqual([item.name for item in view.items], ["分类中心", "档案号", "归属乙"])
        for words in ("怎么打开分类中心", "告诉我页面的颜色", "不要点击分类中心"):
            self.assertFalse(project(candidate("visit", "分类中心"), words=words).items)

    def test_dangerous_not_exposed_as_navigation(self):
        for name in ("删除全部记录", "确认并查看结果", "发布报告", "下载目录", "导入档案", "SAVE", "退出",
                     "submit", "复制列表", "修改分类", "Pay", "刷新并发送"):
            with self.subTest(name=name):
                self.assertFalse(project(candidate("visit", name), words="点击" + name).items)
        self.assertFalse(project(candidate("search", "通讯录"), text=("新建联系人",)).items)

    def test_private_data_rejected(self):
        for text in (("密", "码"), ("token",), ("https://example.invalid/",), ("xxx@example.invalid",),
                     ("提醒\u200f",), ("路径 D:\\User\\Work",), ("安全码",), ("1" * 12,), ("字" * 3201,)):
            with self.subTest(text=text), self.assertRaises(DesktopError):
                project(text=text)
        with self.assertRaises(DesktopError):
            project(candidate("search", "API key"))
        with self.assertRaises(DesktopError):
            View.project(None, "查找", False)
        cells = ("1.2s", "module-a.feature.js", "1.2s", "module-b.feature.js")
        self.assertEqual(project(text=cells).lines, cells)

    def test_named_details_do_not_use_unlabelled_neighbors(self):
        """上一条或下一条没有标明目标，不能据此推断所选记录的身份。"""
        for name in ("« previous", "next »", "下一条", "上一项"):
            item = candidate("fragment", name, 1, "#?detail=summary")
            self.assertFalse(project(item, words="在报告里查找甲组和乙组两项明细").items)
            self.assertTrue(project(item, words="查看上一条或下一条").items)
        self.assertTrue(project(candidate("fragment", "乙组", 1, "#?detail=b")).items)
        for item in (candidate("visit", "next »"), candidate("fragment", "next »", 1, "#?page=2")):
            self.assertFalse(project(item, words="在报告里查找甲组和乙组两项明细").items)
            self.assertFalse(project(item, words="查看上一页").items)
            self.assertTrue(project(item, words="查看下一页").items)

    def test_only_native_fragments(self):
        for href in ("#?q=s%3Afailed", "#?detail=abc-2", "#section-2"):
            self.assertEqual(len(project(candidate("fragment", "记录", 1, href)).items), 1)
        for href in ("//bad", "https://elsewhere.invalid/", "#https%3A%2F%2Fother", "#?k=secret",
                     "#?q=delete", "#?key=pay", "#path/file", "#%0a", "#"):
            self.assertFalse(project(candidate("fragment", "项目", 1, href)).items)
        node = candidate("fragment", "市场结算", 1, "#?doc=alpha")
        self.assertFalse(project(node, words="查市场结算").items)
        self.assertFalse(project(node, words="查报告", offline=True).items)
        self.assertTrue(project(node, words="查看市场结算", offline=True).items)
        self.assertFalse(project(candidate("visit", "市场结算"), words="查看市场结算", offline=True).items)


class ReportScopeTests(TestCase):
    """报告目标只按用户原话，浏览器顺序和初始分类都不能代替已筛选的详情。"""

    def test_repeat_and_order(self):
        """列表颠倒、筛选名称相邻及错误分类都不能扩大候选。"""
        words = "在软件报告里筛选失败项，再查看冬季配送和夏季补货的详情，告诉我两个错误编号。"
        scope = web.ReportScope(words)
        filters = [candidate("fragment", name, i, "#?q="+str(i))
                   for i, name in enumerate(("All4", "Flaky0", "Failed2"), 1)]
        links = [candidate("fragment", "夏季补货", 5, "#?id=a"), candidate("fragment", "冬季配送", 6, "#?id=b")]
        for targets in (links, links[::-1]):
            view = project(*(filters+targets), words=words)
            choice, = scope.items(view)
            self.assertEqual(choice.name, "Failed2")
            scope.applied(choice)
            self.assertFalse(scope.items(project(links[0], words=words)))
            choice, = scope.items(view)
            self.assertEqual(choice.name, "夏季补货" if scope.read else "冬季配送")
            scope.applied(choice)
            if len(scope.read) == 1:
                self.assertEqual(scope.progress(filters)["待查数"], 1)
                self.assertIn("返回列表", scope.progress(filters)["浏览位置"])
        self.assertEqual(scope.items(view), ())
        self.assertEqual(scope.progress(())["待查数"], 0)

    def test_private_fragment_excluded(self):
        """长数字不能靠链接标题绕过隐私检查，缺项不能先查错对象。"""
        words = "在报告里筛选失败项，查看冬季配送和夏季补货，告诉我两个错误编号。"
        scope = web.ReportScope(words)
        first, = scope.items(project(candidate("fragment", "失败2", 1, "#failed"), words=words))
        scope.applied(first)
        view = project(candidate("fragment", "夏季补货", 2, "#?id=a"),
                       candidate("fragment", "冬季配送", 3, "#?id=123456789012"), words=words)
        self.assertFalse(scope.items(view))


class BindingTests(TestCase):
    """窗口归属、提交前再校验和错误退出。"""

    def setUp(self):
        self.host = web.session.Browser(fixture_html="<title>只读页</title>")
        self.host.ready.set()
        self.host.pid, self.host.hwnd = 120, 33
        self.find = self.enterContext(patch.object(web.session, "find", return_value=self.host))
        self.enterContext(patch.object(web.session, "window_for", return_value=33))
        self.enterContext(patch.object(web.d, "_target", return_value=(120, "测试页")))
        self.background = self.enterContext(patch.object(web.input_focus, "require_background"))
        self.stop = Event()
        self.source = Source(33, "测试页", 120, vision=False)
        self.surface = web.WebSurface(self.source, "检索编号 A-5320，写入「分组4」", self.stop)

    def test_no_rebind(self):
        self.find.return_value = None
        with self.assertRaises(DesktopError):
            web.WebSurface(self.source, "查看", self.stop)
        self.find.return_value = Mock()
        with self.assertRaises(DesktopError):
            self.surface.validate()
        self.find.return_value = self.host
        self.host.navigated_at = 1
        with self.assertRaises(DesktopError):
            self.surface.validate()
        with self.assertRaises(DesktopError):
            web.WebSurface(SimpleNamespace(**vars(self.source), created=.5), "查看", self.stop)

    def test_cancel_and_takeover(self):
        self.background.side_effect = Takeover("用户正在处理该页。")
        with self.assertRaises(Takeover):
            self.surface.observe()
        self.background.side_effect = None
        self.stop.set()
        with self.assertRaises(DesktopError):
            self.surface.observe()
        self.assertTrue(self.host.requests.empty())

    def test_search_binding_and_menu_invalidation(self):
        first = project(candidate("search", "档案号"))
        changed = project(candidate("search", "档案号", 2))
        with patch.object(self.surface, "_call", side_effect=[first, first, changed, None]) as call:
            key = self.surface.observe()["actions"][0]["id"]
            self.assertEqual(self.surface.observe()["actions"][0]["id"], key)
            self.surface.authorize(key, "A-5320")
            for wrong in ("", None, "5320", "A-532", "编号", "分组4", "A-5320\n", "A-5320;"):
                with self.assertRaises(ValueError):
                    self.surface.authorize(key, wrong)
            other = self.surface.observe()["actions"][0]["id"]
            self.assertNotEqual(key, other)
            with self.assertRaises(ValueError):
                self.surface.authorize(key, "A-5320")
            with self.assertRaises(DesktopError):
                self.surface.perform(other, "A-5320", Event())
            self.surface.perform(other, "A-5320", self.stop)
            call.assert_called_with(changed, changed.items[0], "A-5320")
            with self.assertRaises(ValueError):
                self.surface.perform(other, "A-5320", self.stop)

    def test_export_does_not_include_fragment_or_window(self):
        view = project(candidate("fragment", "月报", 1, "#?doc=alpha"))
        with patch.object(self.surface, "_call", return_value=view):
            result = self.surface.observe()
            text = json.dumps(result, ensure_ascii=False)
            self.assertIn("月报", text)
            self.assertNotIn("alpha", text)
            self.assertNotIn(self.source.title, text)
            with self.assertRaises(ValueError):
                self.surface.authorize(result["actions"][0]["id"], "#?doc=beta")

    def test_guard_document_and_popup(self):
        page = SimpleNamespace(frames=[1], url="https://invalid.test/", is_closed=lambda: False)
        ctx = SimpleNamespace(pages=[page])
        guard = web._Request(self.surface, web.session._Dispatch(self.stop, self.host.closed), None, None, "")
        guard.check(self.host, ctx, page)
        for attribute, field, invalid in ((page, "frames", [1, 2]), (page, "url", "file:///other"),
                                          (ctx, "pages", [page, page]), (ctx, "pages", [Mock()])):
            with patch.object(attribute, field, invalid), self.assertRaises(DesktopError):
                guard.check(self.host, ctx, page)
        result = Future()
        result.cancel()
        web.handle(self.host, ctx, page, guard, result)
        self.assertTrue(result.cancelled())
        with patch.object(web._Request, "read", side_effect=ValueError("内部页面详情")):
            failed = Future()
            web.handle(self.host, ctx, page, guard, failed)
            self.assertIsInstance(failed.exception(), DesktopError)
            self.assertNotIn("内部页面详情", str(failed.exception()))

    def test_replaced_node_never_submits(self):
        first = project(candidate("visit", "列表"))
        changed = project(candidate("visit", "列表", 2))
        job = web._Request(self.surface, web.session._Dispatch(self.stop, self.host.closed), first, first.items[0], "")
        with (patch.object(web._Request, "read", return_value=changed), patch.object(web.d, "begin_input") as send,
              self.assertRaises(DesktopError)):
            web._apply(self.host, Mock(), Mock(), job)
        send.assert_not_called()

    def _simulate(self, item, value="", text=""):
        """仅替换低层 UIA 和网页驱动，用真实调度器组织核验顺序。"""
        before = project(item)
        after = project(text=("目录摘要",))
        job = web._Request(self.surface, web.session._Dispatch(self.stop, self.host.closed),
                           before, before.items[0], value)
        self.host._discovery_owner = Mock()
        page = Mock(frames=[1], url="https://test.invalid/")
        page.is_closed.return_value = False
        ctx = SimpleNamespace(pages=[page])
        element = self.host._discovery_owner.evaluate_handle.return_value.as_element.return_value
        element.input_value.return_value = text
        self.enterContext(patch.object(web._Request, "read", side_effect=[before, before, after]))
        self.enterContext(patch.object(web.d, "_session", return_value=nullcontext(None)))
        self.enterContext(patch.object(web.uia, "guard"))
        self.enterContext(patch.object(web, "_bind", return_value=(Mock(), 44)))
        return ctx, page, job, element

    def test_fragment_never_clicks(self):
        anchor = "#?category=active"
        ctx, page, job, el = self._simulate(candidate("fragment", "活动记录", 1, anchor))

        def update(script, ref):
            """浏览器只有一次同文档跳转事件。"""
            self.assertEqual(ref, anchor)
            page.url += ref
            self.host.navigated_at = web.monotonic()
            return True

        el.evaluate.side_effect = update
        result = Future()
        web.handle(self.host, ctx, page, job, result)
        self.assertEqual(result.result().lines, ("目录摘要",))
        self.assertEqual(self.surface.navigation, self.host.navigated_at)
        el.click.assert_not_called()
        el.evaluate.assert_called_once()

    def test_navigation_after_click_keeps_unknown(self):
        ctx, page, job, el = self._simulate(candidate("visit", "列表"))
        el.click.side_effect = lambda **kw: setattr(page, "url", "https://other.invalid/")
        result = Future()
        web.handle(self.host, ctx, page, job, result)
        self.assertIsInstance(result.exception(), DesktopError)
        el.click.assert_called_once()

    def test_search_value_changed_after_binding(self):
        ctx, page, job, el = self._simulate(candidate("search", "编号"), "A-5320", "本人正在输入")
        result = Future()
        web.handle(self.host, ctx, page, job, result)
        self.assertIsInstance(result.exception(), DesktopError)
        el.fill.assert_not_called()

    def test_network_block_during_dispatch(self):
        route = Mock()
        route.request.is_navigation_request.return_value = False
        self.host.offline_until = web.monotonic() + 1
        self.host._route(route)
        self.assertTrue(self.host.blocked)
        route.abort.assert_called_once()
        route.continue_.assert_not_called()
