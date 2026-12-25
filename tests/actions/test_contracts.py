"""离线验证动作、子请求和会话身份。"""

import ast
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock

from nowtime.application.actions.execution import ActionDispatcher, ActionFence, ExecutionContext
from nowtime.application.ports.actions import ActionRequest, Match
from nowtime.application.api import SessionCommands
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError


class ActionTests(TestCase):
    """无需真实桌面和设备的契约检查。"""

    def test_frozen_request(self):
        """调用方和跨帧重绑不得改写已批准的参数与标识。"""
        raw = {"type": "click", "id": 1}
        plan = Plan(None, raw, "")
        raw["id"] = 7
        self.assertEqual(plan.action["id"], 1)
        self.assertEqual(replace(plan, snapshot=object()).action_id, plan.action_id)
        with self.assertRaises(TypeError):
            plan.action["id"] = 7

    def test_stale_commands(self):
        """旧按钮、旧轮次和旧会话均不得操作当前对象。"""
        owner = Mock(session=None, closing=False, busy=True, target=None, working=False,
                     stop=Event(), near=False, action_fence=ActionFence())
        commands = SessionCommands(owner)
        events = []
        unsubscribe = commands.subscribe(events.append)
        commands.pending = Plan(None, {"type": "click"}, "")
        old = commands.publish()
        commands.pending = replace(commands.pending, action_id="new")
        self.assertFalse(commands.approve(old.action_id))
        self.assertFalse(commands.reject(old.action_id))
        self.assertFalse(commands.pause(-1))
        self.assertIsNone(commands.submit("previous", "旧要求"))
        self.assertFalse(commands.end("previous"))
        owner.direct.assert_not_called()
        owner.execute.assert_not_called()
        self.assertTrue(commands.approve("new"))
        self.assertFalse(commands.approve("new"))
        owner.execute.assert_called_once()
        unsubscribe()
        commands.publish()
        self.assertEqual(len(events), 2)

    def test_no_fallback(self):
        """命中专用处理器时的条件不足和复核失败都不得回退。"""
        first, other = Mock(), Mock()
        router = ActionDispatcher([first, other], None, None, None)
        request = ActionRequest(Plan(None, {"type": "click"}, ""), True)
        for match in (Match.BLOCKED, Match.OWNED):
            first.match.return_value = match
            first.capabilities.return_value = ("click",)
            first.bind.side_effect = DesktopError("目标已变")
            with self.assertRaises(DesktopError):
                router.bind(request, None)
            other.match.assert_not_called()

    def test_cancellation_and_submission(self):
        """分开核对提交前取消、提交后未知和实际已满足。"""
        stop = Event()
        context = ExecutionContext("one", stop, None)
        stop.set()
        with self.assertRaises(DesktopError):
            context.commit()
        self.assertEqual(context.failed(ValueError()).submission, "未发出")
        stop.clear()
        context.commit()
        with self.assertRaises(DesktopError):
            context.commit()
        self.assertEqual(context.failed(ValueError()).submission, "可能已发出")
        self.assertEqual(context.accepted().effect, "未核实")
        self.assertEqual(context.accepted(verified=True).effect, "已满足")

    def test_child_blocks_release(self):
        """浏览器线程在取消之后仍持有动作，旧回调不可释放下一步。"""
        context = ExecutionContext("one", Event(), None)
        fence = ActionFence()
        fence.start("one")
        future = Future()
        future.set_running_or_notify_cancel()
        context.follow(future)
        self.assertFalse(future.cancel())
        result = context.failed(ValueError())
        worker = Thread(target=lambda: (context.drain(), fence.finish(result)))
        worker.start()
        try:
            self.assertFalse(fence.released.wait(0.03))
            with self.assertRaises(DesktopError):
                fence.start("two")
        finally:
            future.set_result(True)
            worker.join(2)
        self.assertTrue(fence.released.is_set())
        fence.start("two")
        self.assertFalse(fence.finish(result))
        self.assertFalse(fence.released.is_set())

    def test_application_boundary(self):
        """应用层只引用业务契约，设备与 UI 由装配入口提供。"""
        import nowtime.application as application

        for path in Path(application.__file__).parent.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                names = ([node.module or ""] if isinstance(node, ast.ImportFrom) else
                         [n.name for n in node.names] if isinstance(node, ast.Import) else [])
                for name in names:
                    self.assertFalse(name.startswith(("nowtime.adapters", "nowtime.ui", "PySide6", "win32")), path)
