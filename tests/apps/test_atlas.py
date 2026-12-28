"""陌生应用仅用合成视图与 DOM 替身，绝不打开浏览器或调用模型。"""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.browser import explore
from nowtime.core.observation import DesktopError
from tests.apps.fixtures import atlas
from tests.session.flows.daily_checks import _atlas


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

    def test_independent_evidence(self):
        """重复遍历、错误明细、缺少输入事件或伪造事件，即使读到正确答案也不能通过。"""
        t = task()
        def read():
            """按面板提交的真实事件数及查询值独立核对读数。"""
            rows = [{"回读": {}, "标识": "visit:1", "值": ""} for _ in range(4)]
            rows.append({"回读": {}, "标识": "search:1", "值": t.data.query})
            return _atlas(t, rows)["found"]

        sample = dict(clicks=4, inputs=1, opens=1, lines=t.data.expected, unexpected=False)
        t.browser.measure.return_value = sample
        self.assertTrue(read())
        for change in (dict(opens=2), dict(lines=t.data.expected[:-1]), dict(unexpected=True),
                       dict(inputs=0, clicks=5), dict(clicks=5)):
            t.browser.measure.return_value = dict(sample, **change)
            self.assertFalse(read())
