"""用户原话到 UIA 回读的离线回放。只替换桌面、模型及界面事件循环。"""

from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.browser import controls as web
from nowtime.adapters.windows import background as bg, input_focus
from nowtime.application import coordination
from nowtime.application.actions import dispatch
from nowtime.application.actions.execution import ActionFence
from nowtime.application.conversation import turns
from nowtime.application.modes.standard import LiveLink
from nowtime.application.session import Options, Session
from tests.support.session_frames import SRC, frame


class AutomationFocus(TestCase):
    """采样和执行客户端一律显式禁用自动聚焦，不能只在写入时关闭。"""

    def test_disable_auto_focus_for_each_client(self):
        """模拟两个独立的 UIA 客户端。"""
        with (patch.object(bg.d, "_user"), patch.object(bg.d, "comtypes") as com,
              patch.object(bg.d, "_UI")):
            com.client.CreateObject.side_effect = [Mock(AutoSetFocus=1), Mock(AutoSetFocus=1)]
            with bg.d._session() as reader, bg.d._session() as writer:
                self.assertEqual(reader.AutoSetFocus, 0)
                self.assertEqual(writer.AutoSetFocus, 0)

    def test_reject_client_that_keeps_focus_policy(self):
        """无法禁用自动聚焦时禁止进入控件访问。"""
        from unittest.mock import PropertyMock
        client = Mock()
        type(client).AutoSetFocus = PropertyMock(return_value=1)
        with (patch.object(bg.d, "_user"), patch.object(bg.d, "comtypes") as com,
              patch.object(bg.d, "_UI")):
            com.client.CreateObject.return_value = client
            with self.assertRaisesRegex(bg.d.DesktopError, "自动聚焦"), bg.d._session():
                self.fail("不应取得控件")


class UserScenarios(TestCase):
    """每个用例拥有独立窗口、控件提供者、前台路由和任务记录。"""

    def setUp(self):
        """拦截底层输入和外部请求。即使执行层捕获异常也核实调用次数。"""
        for obj, method in ((bg.d, "_send"), (bg.d, "activate"), (bg.gui, "SetForegroundWindow"),
                            (bg.d.win32api, "SetCursorPos"), (bg, "_message"), (turns.providers, "stream")):
            trap = self.enterContext(patch.object(obj, method, side_effect=AssertionError(method)))
            self.addCleanup(trap.assert_not_called)
        self.feed = Mock()
        self.feed.history.return_value = ()
        session = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: self.feed)
        self.addCleanup(session.close)
        self.owner = c = Mock(session=session, pending=None, working=False, closing=False, near=False,
                              modal=None, action_fence=ActionFence(), deep=None, stop=Event(), generation=1,
                              target=None, reply=None, steps=[], text="", listening=False)
        c.commands.generation = 0
        c.native.call = None
        c.cfg.read_aloud = False
        c.link = Mock(owner=c, current=session)
        c.link.request.side_effect = lambda: LiveLink.request(c.link)
        c.analyze.side_effect = lambda: coordination.analyze(c)
        c.cancel.side_effect = lambda: coordination.cancel(c)
        c.on_message.side_effect = lambda *args: coordination.on_message(c, *args)
        c.work.side_effect = lambda job, **_: job(c.stop, lambda k, v: c.on_message(1, k, v))
        self.schedule = self.enterContext(patch.object(coordination, "schedule"))
        self.enterContext(patch.object(bg.explorer_controls, "explorer", return_value=False))
        self.enterContext(patch.object(web, "is_browser", return_value=False))
        self.enterContext(patch.object(bg.d, "foreground_root", side_effect=lambda hwnd: hwnd))
        self.enterContext(patch.object(bg.d, "within", side_effect=lambda root, hwnd: root == hwnd))
        self.enterContext(patch.object(bg.d.win32process, "GetWindowThreadProcessId", return_value=(7, SRC.pid)))
        self.enterContext(patch.object(bg.d, "_target", return_value=(SRC.pid, SRC.title)))
        self.route = self.enterContext(patch.object(input_focus, "current",
                                                   return_value=input_focus.Routing(99, 100, 0)))
        self.enterContext(patch.object(bg.d, "_UI"))
        self.api = Mock()
        self.enterContext(patch.object(bg.d, "_session", side_effect=lambda: nullcontext(self.api)))
        self.provider = Mock(CurrentIsReadOnly=False, CurrentMinimum=0, CurrentMaximum=100, CurrentValue=10)
        self.provider.SetValue.side_effect = lambda value: setattr(self.provider, "CurrentValue", value)
        self.checked = False
        self.provider.Toggle.side_effect = lambda: setattr(self, "checked", not self.checked)

    def request(self, words, *, slider=False):
        """挂载唯一控件的原始属性。保留产品中的命名解析、身份核验和提交前检查。"""
        f = frame(1)
        snap = f.snapshot
        item = snap.controls[0]
        if slider:
            item = replace(item, name="缩放", role=50015, kind="滑块", checked=None, range_value=10)
        snap = replace(snap, controls=(item,), activity=input_focus.activity(snap))
        self.feed.latest.return_value = replace(f, snapshot=snap, text=snap.text)
        self.enterContext(patch.object(bg.d, "_rect", return_value=snap.rect))
        node = self.api.ElementFromHandle.return_value
        node.configure_mock(CurrentControlType=item.role, CurrentName=item.name, CurrentClassName="示例",
                            CurrentNativeWindowHandle=SRC.hwnd, CurrentIsOffscreen=False, CurrentIsEnabled=True,
                            CurrentIsPassword=False)
        self.enterContext(patch.object(bg.gui, "GetClassName", return_value="示例"))
        rect = node.CurrentBoundingRectangle
        rect.left, rect.top, rect.right, rect.bottom = item.box
        node.FindFirst.return_value = node
        node.GetRuntimeId.return_value = item.runtime_id
        node.GetCurrentPropertyValueEx.side_effect = lambda *_: int(self.checked)
        node.GetCurrentPattern.return_value.QueryInterface.return_value = self.provider
        coordination.start(self.owner, words)
        self.owner.link.request.assert_called_once()
        self.schedule.assert_called_once()
        self.assertIsNotNone(self.owner.pending)
        return node

    def assert_outcome(self):
        """核对工作退出、业务回执、会话记忆与用户看到的答复。"""
        c = self.owner
        self.assertTrue(c.action_fence.released.is_set())
        self.assertEqual(c.action_fence.last.submission, "已受理")
        self.assertEqual(c.action_fence.last.effect, "已满足")
        self.assertIsNone(c.pending)
        self.assertFalse(c.working)
        self.assertIn("已核实", c.panel.add.call_args.args[0])
        self.assertIn("已满足", c.session.collaboration.local("回查第1步"))
        self.assertEqual(self.route.return_value, input_focus.Routing(99, 100, 0))

    def test_adjust_scale(self):
        """把缩放从 10 调到 20，核对同一提供者的新值及原有用户输入去向。"""
        self.request("把缩放调到20", slider=True)
        dispatch.execute(self.owner, automatic=True)
        self.provider.SetValue.assert_called_once_with(20)
        self.assertEqual(self.provider.CurrentValue, 20)
        self.provider.Toggle.assert_not_called()
        self.assert_outcome()

    def test_enable_wrapping(self):
        """明确勾选状态，读回原控件，旧候选不能再切换一次。"""
        node = self.request("勾选自动换行")
        dispatch.execute(self.owner, automatic=True)
        dispatch.execute(self.owner, automatic=True)
        self.provider.Toggle.assert_called_once_with()
        self.assertTrue(self.checked)
        self.assertGreaterEqual(node.GetCurrentPropertyValueEx.call_count, 2)
        self.assert_outcome()

    def test_provider_ignored_toggle(self):
        """提供者受理后状态未变，保持待核对，不能展示成功或自动再次切换。"""
        self.request("勾选自动换行")
        self.provider.Toggle.side_effect = None
        dispatch.execute(self.owner, automatic=True)
        dispatch.execute(self.owner, automatic=True)
        self.provider.Toggle.assert_called_once_with()
        self.assertFalse(self.checked)
        self.assertEqual(self.owner.action_fence.last.submission, "已受理")
        self.assertEqual(self.owner.action_fence.last.effect, "未核实")
        self.assertIn("未核实", self.owner.session.collaboration.local("回查第1步"))
        self.assertNotIn("已核实", self.owner.panel.add.call_args.args[0])

    def test_takeover_during_validation(self):
        """预告后、提交前用户转到目标窗口，保护现场且绝不抢回焦点。"""
        node = self.request("把缩放调到20", slider=True)
        plan = self.owner.pending

        def takeover(*_):
            """控件重新定位后用户取得键盘，快照仍是旧状态。"""
            self.route.return_value = input_focus.Routing(SRC.hwnd, SRC.hwnd, 0)
            return self.provider

        node.GetCurrentPattern.return_value.QueryInterface.side_effect = takeover
        dispatch.execute(self.owner, automatic=True)
        self.provider.SetValue.assert_not_called()
        self.assertEqual(self.provider.CurrentValue, 10)
        self.assertEqual(self.owner.action_fence.last.submission, "未发出")
        self.assertTrue(self.owner.session.collaboration.yielded(plan))
        self.assertEqual(self.route.return_value.keyboard, SRC.hwnd)

    def test_stop_before_commit(self):
        """收到停止信号后，迟到的提供者和旧回调都不得执行。"""
        node = self.request("勾选自动换行")
        c = self.owner
        old = c.pending

        def interrupt(*_):
            """模拟语音线程先置位，UI 随后取消本轮。"""
            c.stop.set()
            return self.provider

        node.GetCurrentPattern.return_value.QueryInterface.side_effect = interrupt
        dispatch.execute(c, automatic=True)
        self.assertTrue(c.stop.is_set())
        coordination.cancel(c)
        c.on_message(1, "proposal", old)
        dispatch.execute(c, automatic=True)
        self.assertTrue(c.action_fence.released.is_set())
        self.assertEqual(c.action_fence.last.submission, "未发出")
        self.assertIsNone(c.pending)
        self.assertFalse(self.checked)
        self.provider.Toggle.assert_not_called()
