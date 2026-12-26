"""Deterministic Chromium isolation checks. No real windows or input."""


from __future__ import annotations

from nowtime.adapters.windows import controls as uia
import json
from pathlib import Path
import subprocess
import unittest
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nowtime.adapters.windows import background as bg
from nowtime.adapters.apps.browser import controls as browser
from nowtime.adapters.apps.browser.handler import BrowserChecklist, BrowserHandler
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.actions import Plan
from nowtime.core.observation import Takeover
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows.input_focus import Routing
from tests.apps.flows import live_web_tasks


class WebTaskPreflight(unittest.TestCase):
    """用合成读数检查实测判据，不创建浏览器或调用桌面。"""

    def setUp(self):
        """替换窗口查询、页面进程和观察线程，保留读数与提议生成。"""
        self.state = dict.fromkeys(
            ("down", "up", "moves", "clicks", "keys", "inputs", "selected", "scrolls", "x", "y", "focus"), 0
        )
        self.state.update(slider=10, pressed=False, value="ABCD", start=0, end=0, outside=False,
                          drag="", inputValue=None)
        items = tuple(d.Control(role, "", name, (110, 210, 510, 226), (i,), True, False)
                      for i, (role, name) in enumerate(((50015, "音量"), (50004, "备注"), (50000, "预览按钮"))))
        self.snap = d.Snapshot(111, "测试网页", 8, (50, 70, 890, 780), items, None, 1.0)
        self.enterContext(patch.object(live_web_tasks, "_browser", return_value=nullcontext((111, 8, self.state.copy, False))))
        self.enterContext(patch.object(live_web_tasks, "token_hex", return_value="测试网页"))
        self.enterContext(patch.object(live_web_tasks, "Thread"))
        self.enterContext(patch.object(live_web_tasks, "sleep"))
        self.enterContext(patch.object(d, "_target", return_value=(8, "测试网页")))
        self.enterContext(patch.object(d, "observe", return_value=self.snap))
        self.active = self.enterContext(patch.object(live_web_tasks.gui, "GetForegroundWindow", return_value=123))

    def test_drag_requires_press_move_and_release_even_at_correct_value(self):
        """滑块值命中但没有拖动过程也不能通过。"""
        with live_web_tasks.fixture("WEB-03") as task:
            self.assertTrue(task.source().vision)
            action = task.proposal(self.snap)
            x, y = d._point(self.snap, action)
            self.assertAlmostEqual(x, 156.4, delta=1)
            self.assertEqual(y, 218)
            self.assertEqual(d._point(self.snap, action, "to_"), (310, 218))
            self.state.update(slider=50)
            self.assertFalse(task.verify()["发生拖动"])
            self.state.update(down=1, moves=12, inputs=12, up=1, inputValue=50)
            self.assertFalse(task.verify()["发生拖动"])
            self.state.update(drag="D" + "MI" * 12 + "U")
            self.assertEqual(task.verify(), {"滑块值": 50, "发生拖动": True, "仍按下": False})
            self.assertEqual(task.audit(), {"重复提交": False, "范围外写入": False})

    def test_slider_events_must_reach_same_target_in_order(self):
        """文档事件总数和终值相同，其他控件、松开后写值及伪造事件都不算拖动。"""
        script = live_web_tasks._PAGE.split("<script>")[1].split("</script>")[0]
        source = """
        function drive(events) {
            const handlers = {}, target = {valueAsNumber:10};
            const document = {getElementById:id=>id==='slider'?target:null,
                addEventListener:(name,fn)=>handlers[name]=fn};
            const window = {scrollX:0, scrollY:0, addEventListener:()=>{}};
        """ + script + """
            for (const code of events) {
                const key=code.toUpperCase();
                if (key==='I') target.valueAsNumber=50;
                const name={D:'mousedown', M:'mousemove', I:'input', U:'mouseup'}[key];
                handlers[name]({target:code===key ? target : {}, button:0, buttons:key==='U'?0:1,
                    clientX:key==='D'?10:50, isTrusted:events!=='DMIIU'});
            }
            target.valueAsNumber=50;
            return window.measure();
        }
        const samples=['DMIU','DMI','dMIU','DmIU','DMiU','DMIu','DMU','DMUI','DIMU','DMIIU'];
        console.log(JSON.stringify(Object.fromEntries(samples.map(k=>[k,drive(k)]))));
        """
        # 复用项目已安装的 Playwright 运行时，不启动浏览器，也不要求全局 Node.js。
        import playwright
        node = Path(playwright.__file__).parent / "driver" / "node.exe"
        samples = json.loads(subprocess.run(
            [str(node), "-"], input=source, text=True, encoding="utf8", capture_output=True,
            check=True, timeout=6,
        ).stdout)
        with live_web_tasks.fixture("WEB-03") as task:
            task.source()
            for name, state in samples.items():
                with self.subTest(name=name):
                    self.state.update(state)
                    result = task.verify()
                    self.assertEqual(result["滑块值"], 50)
                    self.assertEqual(result["发生拖动"], name == "DMIU")
                    self.assertEqual(task.audit()["范围外写入"], name != name.upper())

    def test_unmanaged_focus_switch_and_target_change_are_failures(self):
        """拒绝用例同时观察点击次数和中途切到前台的情况。"""
        with live_web_tasks.fixture("WEB-04") as task:
            self.assertFalse(task.source().vision)
            self.assertEqual(task.proposal(self.snap)["target"], "预览按钮")
            with self.assertRaises(RuntimeError):
                task.proposal(replace(self.snap, pid=9))
            self.assertEqual(task.verify(), {"网页点击次数": 0, "切换前台": False})
            task.claimed.set()
            self.assertTrue(task.verify()["切换前台"])
            self.state.update(clicks=1)
            self.assertTrue(task.verify()["网页点击次数"])
            self.assertTrue(task.audit()["范围外写入"])

    def test_refuse_active_target_and_detect_repeated_scroll(self):
        """前台未分离不进入任务，偏移正确也要独立检查重复滚动。"""
        with live_web_tasks.fixture("WEB-02") as task:
            self.active.return_value = self.snap.hwnd
            with self.assertRaises(RuntimeError):
                task.source()
            self.active.return_value = 123
            task.source()
            self.state.update(y=192, scrolls=2)
            self.assertEqual(task.verify(), {"纵向增加": True, "水平偏移": 0})
            self.assertTrue(task.audit()["重复提交"])

    def test_selection_counts_only_changes_after_initial_read(self):
        """只计算进入任务后的选择事件。"""
        self.state.update(selected=1)
        with live_web_tasks.fixture("WEB-01") as task:
            task.source()
            self.state.update(end=4, selected=2)
            self.assertEqual(task.verify(), {"选区起": 0, "选区止": 4, "备注": "ABCD"})
            self.assertEqual(task.audit(), {"重复提交": False, "范围外写入": False})
            self.state.update(value="非样本文本", start=1, end=5)
            self.assertEqual(task.verify(), {"选区起": -1, "选区止": -1, "备注": ""})
            self.assertNotIn("非样本文本", str(task.final))
            self.state.update(value="ABCD", end="非样本文本")
            with self.assertRaises(RuntimeError):
                task.verify()


class ChromiumControls(unittest.TestCase):
    def setUp(self):
        self.control = d.Control(50000, "按钮", "展开详情", (10, 20, 60, 40), (5, 6), True, False)
        self.snap = d.Snapshot(111, "测试页面", 8, (0, 0, 800, 600), (self.control,), None, 1.0)
        self.node = SimpleNamespace(CurrentNativeWindowHandle=222)
        self.action = {"type": "click", "id": 1}
        self.stop = Event()
        self.route = Routing(101, 102, 0)
        self.session = Mock(hwnd=self.snap.hwnd, pid=self.snap.pid)
        self.session.invoke.return_value = True
        self.lookup = self.enterContext(
            patch.object(browser.web_session, "find", return_value=self.session)
        )
        self.current = self.enterContext(
            patch.object(browser.input_focus, "current", return_value=self.route)
        )
        self.enterContext(patch.object(browser.gui, "IsWindow", return_value=True))
        self.enterContext(
            patch.object(
                browser.gui,
                "GetClassName",
                side_effect=lambda h: (
                    "Chrome_WidgetWin_1" if h == 111 else "Chrome_RenderWidgetHostHWND"
                ),
            )
        )
        self.enterContext(patch.object(browser.gui, "IsWindowVisible", return_value=True))
        self.within = self.enterContext(patch.object(d, "within", return_value=True))
        self.enterContext(patch.object(d, "_session", return_value=nullcontext(Mock())))
        self.scan = self.enterContext(patch.object(d, "_scan", return_value=self.snap.controls))
        self.enterContext(patch.object(uia, "recipient", return_value=222))
        self.enterContext(patch.object(uia, "safe"))
        self.guard = self.enterContext(patch.object(uia, "guard"))
        self.enterContext(patch.object(uia, "pattern", side_effect=AssertionError("activating UIA")))
        self.message = self.enterContext(
            patch.object(bg, "_message", side_effect=AssertionError("system mouse message"))
        )
        self.enterContext(patch.object(d, "_send", side_effect=AssertionError("system input")))

    def dispatch(self):
        return browser.dispatch(self.snap, self.node, self.control, self.action, self.stop)

    def test_unmanaged_rejected_before_any_action(self):
        self.lookup.return_value = None
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.scan.assert_not_called()
        self.session.invoke.assert_not_called()

    def test_bound_background_click_only_reaches_session(self):
        self.assertTrue(self.dispatch())
        self.lookup.assert_called_once_with(self.snap.hwnd)
        self.session.invoke.assert_called_once_with(
            self.snap, 222, self.control, self.action, self.stop
        )
        self.message.assert_not_called()

    def test_foreground_browser_rejected(self):
        self.current.return_value = replace(self.route, foreground=self.snap.hwnd)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_parked_renderer_and_overlapping_control_refused(self):
        self.within.return_value = False
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.within.return_value = True
        self.scan.return_value = self.snap.controls + (replace(self.control, name="其他按钮"),)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_cancel_before_lookup_or_after_guard(self):
        self.stop.set()
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.scan.assert_not_called()
        self.stop.clear()
        self.guard.side_effect = lambda *_: self.stop.set()
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_unsupported_toolbar_links_and_unknown_hosts_refused(self):
        self.node.CurrentNativeWindowHandle = 111
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.node.CurrentNativeWindowHandle = 222
        self.control = replace(self.control, role=50005)
        with self.assertRaises(d.DesktopError):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_text_only_forwarded_to_managed_session(self):
        self.control = replace(self.control, role=50004, name="项目名称")
        self.action = {"type": "type", "id": 1, "text": "春日计划"}
        self.snap = replace(self.snap, controls=(self.control,))
        self.scan.return_value = self.snap.controls
        self.assertTrue(self.dispatch())
        self.session.invoke.assert_called_once_with(
            self.snap, 222, self.control, self.action, self.stop
        )
        self.message.assert_not_called()

    def test_non_browser_does_not_open_managed_session(self):
        with patch.object(browser, "is_browser", return_value=False):
            self.assertIsNone(self.dispatch())
        self.lookup.assert_not_called()

    def test_unverified_browser_button_does_not_signal_verified(self):
        """网页只受理点击不代表按钮业务目标已经满足。"""
        self.session.invoke.return_value = False
        self.assertIs(self.dispatch(), False)
        self.session.invoke.assert_called_once()
        self.message.assert_not_called()

    def test_managed_page_scroll_checks_renderer_and_never_falls_back(self):
        """限原网页渲染区。普通浏览器和遮挡、画面变化都不能发出滚动。"""
        snap = replace(self.snap, image="fixture", created=monotonic())
        action = dict(type="scroll", x=500, y=500, steps=-1)
        api = Mock()
        with patch.object(d, "_compare_points") as compare:
            self.assertTrue(browser.surface(snap, action, api, None, self.stop))
            self.session.invoke.assert_called_once_with(snap, 222, None, action, self.stop)
            self.session.invoke.reset_mock()
            compare.side_effect = d.DesktopError("画面变化")
            with self.assertRaises(d.DesktopError):
                browser.surface(snap, action, api, None, self.stop)
            compare.side_effect = None
            with patch.object(uia, "recipient", return_value=111):
                with self.assertRaises(d.DesktopError):
                    browser.surface(snap, action, api, None, self.stop)
            self.lookup.return_value = None
            with self.assertRaises(d.DesktopError):
                browser.surface(snap, action, api, None, self.stop)
            self.session.invoke.assert_not_called()

    def test_drag_requires_the_same_visible_slider(self):
        """只对同一个原生滑块执行页面拖动，其他控件和旧值一律阻断。"""
        slider = replace(self.control, role=50015, box=(200, 280, 600, 325), range_value=40)
        snap = replace(self.snap, image="fixture", controls=(slider,), created=monotonic())
        action = dict(type="drag", x=450, y=500, to_x=600, to_y=500)
        self.scan.return_value = snap.controls
        with patch.object(d, "_compare_points"), patch.object(uia, "find", return_value=self.node):
            self.assertTrue(browser.surface(snap, action, Mock(), None, self.stop))
            self.session.invoke.assert_called_once_with(snap, 222, slider, action, self.stop)
            self.session.invoke.reset_mock()
            for nodes, request in [((replace(slider, range_value=41),), action),
                                   ((slider, replace(self.control, box=slider.box)), action),
                                   ((slider,), dict(action, to_x=900))]:
                self.scan.return_value = nodes
                with self.assertRaises(d.DesktopError):
                    browser.surface(snap, request, Mock(), None, self.stop)
            self.session.invoke.assert_not_called()

    def test_targeted_key_through_bound_dispatch_and_page_worker(self):
        """从公共分派到页面线程和回执。合成窗口、队列和 DOM，不打开浏览器。"""
        item = replace(self.control, role=50004, name="样本")
        snap = replace(self.snap, controls=(item,), created=monotonic())
        self.scan.return_value = snap.controls
        worker = browser.web_session.Browser()
        worker.hwnd, worker.pid = snap.hwnd, snap.pid
        self.lookup.return_value = worker
        self.within.side_effect = lambda root, handle: handle in (111, 222)
        page, frame, element = Mock(), Mock(parent_frame=None), Mock()
        ctx = SimpleNamespace(pages=[page])
        page.is_closed.return_value = False
        page.frames = [frame]
        page.evaluate.return_value = [800, 600, 1]
        frame.get_by_role.return_value.element_handles.return_value = [element]
        element.bounding_box.return_value = dict(x=10, y=20, width=50, height=20)
        element.evaluate.side_effect = [[10, 20, 50, 20], True, True]
        action = dict(type="key", key="ctrl+a", id=1)
        dispatcher = resolve("actions")
        plan = Plan(snap, action, dispatcher.describe(snap, action))
        with (patch.object(d, "_target", return_value=(snap.pid, snap.title)),
              patch.object(d, "_rect", return_value=snap.rect),
              patch.object(d, "foreground_root", return_value=snap.hwnd),
              patch.object(browser.gui, "GetForegroundWindow", return_value=101),
              patch.object(browser.web_session, "window_for", return_value=snap.hwnd),
              patch.object(uia, "find", return_value=self.node),
              patch.object(bg.explorer_controls, "apartment", side_effect=lambda _: nullcontext()),
              patch.object(bg.explorer_controls, "safe_view", return_value=False),
              patch.object(worker.requests, "put_nowait", side_effect=lambda job: worker._handle(ctx, page, *job))):
            handler, request = dispatcher.bind(ActionRequest(plan, True), snap)
            self.assertIsInstance(handler, BrowserHandler)
            context = ExecutionContext(plan.action_id, self.stop, None)
            result = handler.execute(request, context)
            context.drain()
            self.assertEqual(result.effect, "已满足")
            self.assertEqual(result.submission, "已受理")
            self.assertEqual(element.evaluate.call_args.args[1]["key"], "ctrl+a")
            page.keyboard.press.assert_not_called()
            page.bring_to_front.assert_not_called()
            element.focus.assert_not_called()
            element.evaluate.reset_mock()
            worker._navigated(frame)
            with self.assertRaises(d.DesktopError):
                worker.invoke(snap, 222, item, action, self.stop)
            element.evaluate.assert_not_called()

    def test_takeover_without_foreground_activation(self):
        """独立页也必须在提交前让出用户输入。"""
        self.current.return_value = replace(self.route, foreground=self.snap.hwnd)
        with self.assertRaises(Takeover):
            self.dispatch()
        self.session.invoke.assert_not_called()

    def test_only_managed_sessions_offer_checklist(self):
        check = BrowserChecklist()
        self.session.closed.is_set.return_value = False
        self.session.stalled = False
        self.session.ready.is_set.return_value = True
        boxes = tuple(replace(self.control, role=50002, checked=value, runtime_id=(i,))
                      for i, value in enumerate((True, True, False, None)))
        snap = replace(self.snap, controls=boxes)
        cap = check.inspect(snap)
        self.assertEqual(cap.writes, ())
        cmd = check.command("检查协作窗口勾选状态")
        context = ExecutionContext("read", self.stop, None)
        result = check.apply(snap, cap, cmd, context)
        self.assertEqual(result.submission, "未发出")
        self.assertIn("已勾选 2 个，未勾选 1 个，状态未知 1 个", result.message)
        self.session.invoke.assert_not_called()
        with self.assertRaises(d.DesktopError):
            check.apply(replace(snap, controls=boxes[1:]), cap, cmd, context)
        self.session.closed.is_set.return_value = True
        self.assertIsNone(check.inspect(snap))
        self.lookup.return_value = None
        self.assertIsNone(check.inspect(snap))
