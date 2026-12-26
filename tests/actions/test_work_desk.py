"""独立工作端的撤销、定稿、核验与跨轮隔离。全程替换采集、输入和模型边界。"""

from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import workspace_task as task
from nowtime.application import session
from nowtime.application.workspace import Dispatch, Scope, Worker
from nowtime.core.observation import Activity, DesktopError
from tests.actions import test_agent_transfer as transfer


class Protocol(TestCase):
    """用生产状态机交错推进协议，任何过期或未确认的授权都不能执行业务。"""

    def setUp(self):
        self.link = Mock()
        self.parent = Dispatch()
        self.executor = Mock()
        self.scope = Scope("温室", "测试提供方", "visual", ("click",))
        self.worker = Worker(self.link, Event(), self.scope, self.executor)
        self.parent.update(self.scope.packet())
        self.worker.handle({"op":"ping", "n":1})
        self.worker.handle(self.parent.arm())
        self.deliver()

    def deliver(self):
        """转交工作端实际发出的最后一条回执。"""
        return self.parent.update(self.link.send.call_args.args[0])

    def test_cancel_in_transit(self):
        """提前停止优先于受理，工作端不启动观察和模型。下一轮不复用旧编号。"""
        self.worker.handle(self.parent.run("试着圈出目标"))
        stop = self.parent.stop()
        self.assertIsNone(self.deliver())
        self.worker.handle(stop)
        self.assertIsNone(self.deliver())
        self.assertEqual(self.parent.last["result"], "stopped")
        self.worker.handle(self.parent.run("改为只查看"))
        with self.assertRaises(DesktopError):
            self.worker.handle({"op":"start", "id":1})
        self.executor.run.assert_not_called()

    def test_revoked_before_executor(self):
        """子端刚收到启动便被撤销，未调用执行器时没有未知的写入。"""
        self.worker.handle(self.parent.run("不要重复执行"))
        self.worker.current.cancel.set()
        self.worker.execute("不要重复执行", self.worker.current)
        result, _, steps = self.worker.outcomes.get_nowait()
        self.assertEqual((result,steps), ("stopped",0))
        self.executor.run.assert_not_called()

    def test_lease_and_replay(self):
        """过期后新的心跳也不能激活旧任务。"""
        self.worker.handle(self.parent.run("执行"))
        start = self.deliver()
        self.worker.until = 0
        self.assertTrue(self.worker.current.is_set())
        with self.assertRaises(DesktopError):
            self.worker.handle({"op":"ping", "n":2})
        with self.assertRaises(DesktopError):
            self.worker.handle(start)
        self.executor.run.assert_not_called()

    def test_one_use_and_review(self):
        """待查阻止重放，交还也必须等待子端回执。"""
        self.executor.run.return_value = ("uncertain","待查",1)
        self.worker.handle(self.parent.run("只改所选项"))
        start = self.deliver()
        self.worker.handle(start)
        self.worker.thread.join(1)
        self.worker.collect()
        self.deliver()
        for packet in (start, {"op":"run", "id":2, "text":"重发"}):
            with self.assertRaises(DesktopError):
                self.worker.handle(packet)
        with self.assertRaises(DesktopError):
            self.parent.run("再来一次")
        self.assertFalse(self.worker.handle(self.parent.release()))
        self.assertEqual(self.parent.state, "releasing")
        self.executor.run.assert_called_once()

    def test_readiness_before_arm(self):
        """预检失败时保留配对，允许调整前后台后再授权。"""
        worker = Worker(self.link, Event(), self.scope, self.executor)
        worker.handle({"op":"ping","n":1})
        parent = Dispatch()
        parent.update(self.scope.packet())
        self.executor.ready.return_value = False
        worker.handle(parent.arm())
        parent.update(self.link.send.call_args.args[0])
        self.assertEqual(parent.state, "bound")
        with self.assertRaises(DesktopError):
            parent.run("未取得许可的指令")
        self.executor.ready.return_value = True
        worker.handle(parent.arm())
        parent.update(self.link.send.call_args.args[0])
        self.assertEqual(parent.state, "idle")

    def test_closed_schema(self):
        """新增的输入参数或回执中夹带执行请求都不能渗透协议。"""
        for key, value in (("id",True), ("text","   "), ("hwnd",33), ("gesture","click")):
            with self.subTest(key=key), self.assertRaises(DesktopError):
                self.worker.handle({**{"op":"run","id":1,"text":"🌱"},key:value})
        with self.assertRaises(DesktopError):
            self.parent.update({"op":"released"})
        with self.assertRaises(DesktopError):
            Scope.read(dict(self.scope.packet(), token="bad"))
        self.assertEqual(self.parent.state, "idle")


class Transfer(TestCase):
    """合成陌生界面，走实际工作端、日常规划、提交记账与视觉核验。"""

    def setUp(self):
        fixture = self.fixture = transfer.AgentTransferTests()
        self.addCleanup(fixture.doCleanups)
        fixture.open_window("SplineDock")
        fixture.intent(constraints=["旁边保持原样"])
        self.enterContext(patch.object(session, "open_feed", return_value=fixture.feed))
        self.enterContext(patch.object(task, "open_feed", return_value=fixture.feed))
        self.activity = Activity(True, occupied=((fixture.source.hwnd, "前台"),))
        def refresh():
            """模拟新采样，时间戳必须晚于请求而非同一系统时钟刻度。"""
            fixture.fence.finished_at = monotonic()
            fixture.observe(self.activity)

        fixture.feed.refresh.side_effect = refresh
        self.permission = Event()
        self.permission.check = Mock()
        bound = SimpleNamespace(child=73, permit=self.permission, source=fixture.source, foreground=True, check=Mock())
        self.enterContext(patch.object(task, "Binding", return_value=bound))
        self.enterContext(patch.object(transfer.surface.visual_input.workspace_input, "channel", return_value=bound))
        self.work = task.Executor(fixture.session.options, (123,"SplineDock"),
                                  SimpleNamespace(provider=SimpleNamespace(vision=True)))
        self.mutex = self.enterContext(patch.object(task, "win32event", wraps=task.win32event))
        self.mutex.CreateMutex = Mock()
        self.mutex.ReleaseMutex = Mock()
        self.mutex.WaitForSingleObject = Mock(return_value=task.win32event.WAIT_OBJECT_0)
        self.addCleanup(self.work.close)

    def request(self):
        """发送不含坐标的用户原话，结束后不得有持续采集。"""
        self.assertTrue(self.work.ready(Mock()))
        answer = self.work.run("接下来我准备用锚点整形，旁边保持原样", self.permission)
        self.fixture.feed.close.assert_called_once()
        self.fixture.feed.wait_closed.assert_called_once()
        self.assertIsNone(self.work.session.feed)
        return answer

    def test_abandoned_lock(self):
        """旧持有者异常退出不可直接授权。"""
        self.mutex.WaitForSingleObject.return_value = self.mutex.WAIT_ABANDONED
        self.assertFalse(self.work.ready(Mock()))
        self.assertIsNone(self.work._input)
        self.mutex.ReleaseMutex.assert_called_once()
        self.mutex.CreateMutex.return_value.Close.assert_called_once()

    def test_setup_exclusion(self):
        """查看器和工作端不可同时持有输入权。释放一次后不能凭旧指令执行。"""
        self.mutex.WaitForSingleObject.return_value = self.mutex.WAIT_TIMEOUT
        self.assertFalse(self.work.ready(Mock()))
        self.mutex.CreateMutex.assert_called_once_with(None, False, r"Global\NowTime.Workspace.Input.73")
        self.mutex.CreateMutex.return_value.Close.assert_called_once()
        self.assertEqual(self.work.run("旧指令", self.permission)[0], "blocked")
        self.mutex.WaitForSingleObject.return_value = self.mutex.WAIT_OBJECT_0
        self.assertTrue(self.work.ready(Mock()))
        self.work.close()
        self.mutex.ReleaseMutex.assert_called_once()
        self.assertIsNone(self.work._input)

    def test_foreground_owned(self):
        """工作端握有只读独占时接受本窗口占用，目标由设备结果单独检查。"""
        result, message, count = self.request()
        self.assertEqual((result,count), ("complete",1), message)
        self.assertEqual(self.fixture.device.selected, 2)
        self.assertEqual(len(self.fixture.device.writes), 1)

    def test_unknown_input(self):
        """未知活动不可因处在独立桌面而忽略。"""
        self.activity = Activity(False)
        self.assertEqual(self.request()[0], "blocked")
        self.assertFalse(self.fixture.device.writes)

    def test_unrelated_change(self):
        """单纯重绘不满足结果条件，不得重发。"""
        self.fixture.device.mode = "repaint"
        result, message, count = self.request()
        self.assertEqual(result, "uncertain", message)
        self.assertEqual(len(self.fixture.device.writes), 1)
        self.assertEqual(count, 0)

    def test_stop_first(self):
        """采样前撤销不能产生输入。"""
        self.permission.set()
        self.assertEqual(self.request()[0], "stopped")
        self.assertFalse(self.fixture.device.writes)
