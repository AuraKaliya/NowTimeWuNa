"""仅使用内存管道与模拟时钟。不启动查看器，不访问真实会话或桌面。"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, SimpleQueue
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from nowtime.adapters.windows import workspace_host as host
from nowtime.application.workspace import Dispatch, Outbox, Scope, Worker
from nowtime.core.observation import DesktopError


class Clock(TestCase):
    """测试自身推进单调时钟，阻塞及超时测试不等待系统时间。"""

    def setUp(self):
        """准备独立时钟和控制队列。"""
        self.time = 0
        self.stop = Event()
        self.commands = SimpleQueue()
        self.events = []
        self.enterContext(patch.object(host, "monotonic", lambda: self.time))
        self.enterContext(patch.object(host, "sleep", self.advance))

    def advance(self, dt):
        """测试发生死循环时明确失败。"""
        self.time += dt
        self.assertLess(self.time, 45)


class Viewer(Clock):
    """用受控字节流模拟查看器输出，Popen 在所有测试中均被替换。"""

    def setUp(self):
        """命令只写入模拟进程。"""
        super().setUp()
        kernel = self.enterContext(patch("ctypes.WinDLL")).return_value
        kernel.GetTickCount64.side_effect = lambda: round(self.time * 1000)
        self.spawn = self.enterContext(patch.object(host.subprocess, "Popen"))
        self.process = self.spawn.return_value
        self.process.poll.return_value = None
        self.process.wait.side_effect = self.exit
        self.process.stdin.write.side_effect = len
        self.run_path = host.ROOT / "build" / "NowTimeWorkspace.exe"
        self.paths = self.enterContext(patch.object(host, "PATHS", SimpleNamespace(installed=False, work_session=None)))

    def exit(self, timeout):
        """模拟按时退出和退出状态回读。"""
        self.process.poll.return_value = 0
        return 0

    def launch(self, replies, *commands, emit=None):
        """不读取任何本机程序。仅替换检查过的路径。"""
        for command in commands:
            self.commands.put(command)
        with patch.object(host, "_viewer_path", return_value=self.run_path), \
                patch.object(host, "_read", side_effect=replies):
            host.run_viewer(self.commands, self.stop, emit or self.events.append)

    def test_reject_user_cache_and_work_session(self):
        """即使存在同名程序，安装环境、子会话和重定向路径也不能启动它。"""
        with patch.object(host.ROOT.__class__, "is_file", return_value=True), \
                patch.object(host.ROOT.__class__, "resolve", return_value=self.run_path) as resolve:
            self.assertEqual(host._viewer_path(), self.run_path)
            self.paths.installed = True
            with self.assertRaises(DesktopError):
                host.run_viewer(self.commands, self.stop, self.events.append)
            self.paths.installed = False
            self.paths.work_session = 1
            with self.assertRaises(DesktopError):
                host.run_viewer(self.commands, self.stop, self.events.append)
            self.paths.work_session = None
            resolve.return_value = self.run_path.parent.parent / "data" / self.run_path.name
            with self.assertRaises(DesktopError):
                host.run_viewer(self.commands, self.stop, self.events.append)
        self.spawn.assert_not_called()

    def test_control(self):
        """只有完整的状态行才生效。正常断开须等进程退出、流关闭后才发布。"""
        def emit(event):
            if event.startswith("ready"):
                for command in ("setup", "watch", "hide", "show", "close"):
                    self.commands.put(command)
            elif event == "closed":
                self.process.wait.assert_called_once()
                self.process.stdout.close.assert_called_once()
            self.events.append(event)

        self.launch([b"re", None, b"ady 73\r\npul", b"se 1 40\r\n", b"setup\n", b"visible\nhidden\n", b"hidden\n",
                     b"visible\n", b"closed\n", b""], emit=emit)
        self.assertEqual(self.events, ["ready 73", "setup", "visible", "hidden", "hidden", "visible", "closed"])
        self.assertEqual(self.spawn.call_args.args[0], [str(self.run_path), "--managed"])
        self.assertEqual(self.spawn.call_args.kwargs["creationflags"], host.subprocess.CREATE_NO_WINDOW)
        self.assertEqual(self.process.stdin.write.call_args_list, [call(item + b"\n") for item in
                         (b"setup", b"watch", b"hide", b"show", b"close")])
        self.process.kill.assert_not_called()

    def test_stop_preempts_setup(self):
        """停止优先，此前发出的手动设置即使回执到达也不再激活。"""
        def read(_):
            if not self.events:
                self.commands.put("setup")
                return b"ready 1\npulse 1 0\n"
            if not self.stop.is_set():
                self.stop.set()
                return None
            return replies.popleft()

        replies = deque([b"setup\nclosed\n", b""])
        self.launch(read, emit=self.events.append)
        self.assertEqual(self.events, ["ready 1", "closed"])
        self.assertEqual(self.process.stdin.write.call_args_list, [call(b"setup\n"), call(b"close\n")])

    def test_bad_status(self):
        """不允许更换会话、凭空进入设置、意外断开或泄露原始输出。"""
        for data in (b"error\n", b"ready 0\n", b"ready 01\n", b"ready 4294967295\n", b"\xff\n", b"",
                     b"A" * 33, b"ready 5\nready 6\n", b"ready 5\nsetup\n", b"closed\n"):
            with self.subTest(data=data), self.assertRaises(DesktopError):
                self.stop = Event()
                self.launch([data])
        self.assertNotIn("closed", self.events)
        self.process.kill.assert_called()

    def test_stop_after_initial_delay(self):
        """查看器卡住时由主端有界回收，不能声称已正常断开。"""
        with self.assertRaises(DesktopError):
            self.launch(lambda _: None)
        self.assertGreaterEqual(self.time, 35)
        self.process.kill.assert_called_once()
        self.process.wait.assert_called_once()
        self.assertEqual(self.events, [])

    def test_truncated_idle_state(self):
        """空闲期间到达的半条回执不表示查看器仍然正常。"""
        with self.assertRaises(DesktopError):
            self.launch(lambda _: b"ready 1\npulse 1 0\nhi" if not self.events else None)
        self.assertEqual(self.events, ["ready 1"])
        self.assertLess(self.time, 3.1)
        self.process.kill.assert_called_once()

    def test_wait_for_first_proof(self):
        """单独的 ready 可能积压在管道中，不能用它启动工作端。"""
        replies = deque([b"ready 1\n"])
        with self.assertRaises(DesktopError):
            self.launch(lambda _: replies.popleft() if replies else None)
        self.assertEqual(self.events, [])
        self.assertLess(self.time, 3.1)
        self.process.kill.assert_called_once()

    def test_idle_viewer_must_keep_proving_liveness(self):
        """隐藏、无命令且进程仍在时也要检测 UI 假死。"""
        with self.assertRaises(DesktopError):
            self.launch(lambda _: b"ready 1\npulse 1 0\n" if not self.events else None)
        self.assertEqual(self.events, ["ready 1"])
        self.assertGreaterEqual(self.time, 3)
        self.assertLess(self.time, 3.1)
        self.process.kill.assert_called_once()

    def test_idle_proof_is_not_a_display_event(self):
        """界面定期通过检查可长期保持隐藏，心跳不进入 UI。"""
        def read(_):
            if not self.events:
                return b"ready 1\npulse 1 0\n"
            if self.time >= 5:
                return replies.popleft()
            self.advance(.4)
            number = round(self.time / .4) + 1
            if self.time >= 5:
                self.commands.put("close")
            return f"pulse {number} {round(self.time * 1000)}\n".encode()

        replies = deque([b"closed\n", b""])
        self.launch(read)
        self.assertEqual(self.events, ["ready 1", "closed"])
        self.process.kill.assert_not_called()

    def test_proof_does_not_extend_setup_deadline(self):
        """有效心跳不能代替设置模式的回执。"""
        def read(_):
            if not self.events:
                self.commands.put("setup")
                return b"ready 1\npulse 1 0\n"
            self.advance(.4)
            return f"pulse {round(self.time / .4) + 1} {round(self.time * 1000)}\n".encode()

        with self.assertRaises(DesktopError):
            self.launch(read)
        self.assertEqual(self.events, ["ready 1"])
        self.assertGreaterEqual(self.time, 3)
        self.assertLess(self.time, 3.5)
        self.process.stdin.write.assert_called_once_with(b"setup\n")

    def test_proof_must_be_fresh_and_in_order(self):
        """拒绝提前、重复、越号、伪造未来或旧时间戳的心跳。"""
        self.time = 5
        for packet in (b"pulse 1 5000\n", b"ready 1\npulse 1 5001\n", b"ready 1\npulse 1 2000\n",
                       b"ready 1\npulse 01 5000\n", b"ready 1\npulse 1 05000\n",
                       b"ready 1\npulse 1 4000\npulse 1 4500\n", b"ready 1\npulse 1 4000\npulse 3 4500\n",
                       b"ready 1\npulse 1 4000\npulse 2 4000\n", b"ready 1\npulse 1 4000\npulse 2 3900\n"):
            self.events.clear()
            with self.subTest(packet=packet), self.assertRaises(DesktopError):
                self.stop = Event()
                self.launch([packet])
            self.assertEqual(self.events, ["ready 1"] if b"pulse 1 4000\n" in packet else [])

    def test_expiry_uses_sample_time(self):
        """延迟 2 秒才抵达的首个证明只有 1 秒剩余，不能从收到之时重新计算 3 秒。"""
        self.time = 2
        with self.assertRaises(DesktopError):
            self.launch(lambda _: b"ready 1\npulse 1 0\n" if not self.events else None)
        self.assertEqual(self.events, ["ready 1"])
        self.assertLess(self.time, 3.1)

    def test_resume_after_timeout_discards_backlog(self):
        """即使读到了新心跳，暂停超过失效时间后也不能恢复旧授权。"""
        def read(_):
            if not self.events:
                return b"ready 1\npulse 1 0\n"
            self.advance(3)
            return b"pulse 2 3000\nhidden\n"

        with self.assertRaises(DesktopError):
            self.launch(read)
        self.assertEqual(self.events, ["ready 1"])
        self.process.kill.assert_called_once()

    def test_close_requires_exit_success(self):
        """断开回执不能代替退出结果。"""
        self.process.wait.side_effect = lambda timeout: 1
        with self.assertRaises(DesktopError):
            self.launch([b"closed\n"], "close")
        self.assertEqual(self.events, [])

    def test_disabled_never_connects(self):
        """未启用系统支持时，只能报告不可用，不能发送任何控制请求。"""
        self.process.wait.side_effect = None
        self.process.wait.return_value = 1
        self.process.poll.return_value = 1
        self.launch([b"disabled\n", b""])
        self.assertEqual(self.events, ["disabled"])
        self.process.stdin.write.assert_not_called()

    def test_disconnect_before_login(self):
        """未收到就绪且异常退出已核实，才传递单一断开码。"""
        self.process.wait.side_effect = None
        self.process.wait.return_value = 1
        self.process.poll.return_value = 1
        self.launch([b"disconnec", b"ted 516\r\n", b""])
        self.assertEqual(self.events, ["disconnected 516"])
        self.process.stdin.write.assert_not_called()

    def test_stop_during_disconnect(self):
        """查看器退出确认期间的用户停止仍然优先。"""
        def finish(timeout):
            self.stop.set()
            self.process.poll.return_value = 1
            return 1

        self.process.wait.side_effect = finish
        with self.assertRaises(DesktopError):
            self.launch([b"disconnected 516\n", b""])
        self.assertEqual(self.events, [])

    def test_disconnect_rejects_invalid_exit_or_line(self):
        """拒绝超界、非规范、尾随、已就绪或主动关闭后的错误码。"""
        code = b"disconnected 516\n"
        with self.assertRaises(DesktopError):
            self.launch([code, b""])
        self.process.wait.side_effect = None
        self.process.wait.return_value = 1
        self.process.poll.return_value = 1
        packets = [([code, b""], ("close",)), ([code, b"x"], ()), ([code + code], ()),
                   ([b"ready 4\n" + code], ()), ([b"ready 4\npulse 1 0\n" + code], ())]
        packets.extend(([b"disconnected " + n + b"\n", b""], ())
                       for n in (b"", b"0", b"-1", b"65536", b"0516", b"516 ", b"516 info"))
        for replies, commands in packets:
            with self.subTest(replies=replies, commands=commands), self.assertRaises(DesktopError):
                self.stop = Event()
                self.launch(replies, *commands)
            self.assertTrue(self.stop.is_set())
        self.assertEqual(self.events, ["ready 4"])

    def test_busy_never_enters_setup(self):
        """恢复时旧进程仍持有锁，只读显示不能被视为交互许可。"""
        def emit(data):
            self.events.append(data)
            self.commands.put("setup" if data.startswith("ready") else "close")

        self.launch([b"ready 11\npulse 1 0\n", b"busy\n", b"closed\n", b""], emit=emit)
        self.assertEqual(self.events, ["ready 11","busy","closed"])

    def test_revoke_before_kill(self):
        """回收阻塞的查看器进程之前，已禁止工作端续约。"""
        self.process.kill.side_effect = lambda: self.assertTrue(self.stop.is_set())
        with self.assertRaises(DesktopError):
            self.launch([b"error\n"])
        self.process.kill.assert_called_once()

    def test_read_no_block(self):
        """空管道不读，大块数据也只取有限一段。"""
        with patch.object(host.msvcrt, "get_osfhandle", return_value=3), \
                patch.object(host.win32pipe, "PeekNamedPipe", side_effect=[(b"",0,0), (b"",2000,0)]):
            self.assertIsNone(host._read(self.process))
            self.process.stdout.read.assert_not_called()
            self.process.stdout.read.return_value = b"abc"
            self.assertEqual(host._read(self.process), b"abc")
            self.process.stdout.read.assert_called_once_with(64)


class Parent(Clock):
    """模拟主端对心跳与异步任务回执的区分。"""

    def setUp(self):
        """各用例均使用新的任务链接。"""
        super().setUp()
        self.link = Mock()
        self.scope = Scope("窗口", "协作", "controls").packet()

    def serve(self, receive, emit=None, alive=lambda: True):
        """给出可控的应答序列。"""
        self.link.receive.side_effect = receive
        host.serve_parent(self.link, self.stop, self.commands, emit or self.events.append, alive)

    def test_dispatch_and_release(self):
        """真实 Dispatch 接收业务回执，交还后退出，不再续租。"""
        dispatch = Dispatch()

        def handle(data):
            self.events.append(data["op"])
            dispatch.update(data)
            if dispatch.state == "bound":
                self.commands.put(dispatch.arm())
            elif dispatch.state == "idle":
                self.commands.put(dispatch.release())

        self.serve([self.scope, {"op":"alive", "n":1}, {"op":"armed"}, {"op":"released"}], handle)
        self.assertEqual(self.events, ["scope", "armed", "released"])
        self.assertEqual(dispatch.state, "released")
        self.assertEqual(self.link.send.call_args_list, [call({"op":"ping", "n":1}),
                         call({"op":"arm"}), call({"op":"release"})])
        self.link.close.assert_not_called()

    def test_cancel_before_dequeue(self):
        """界面已处理受理回执，但停止先于启动真正送出。"""
        self.commands = Outbox()
        self.commands.put({"op":"start","id":2})
        self.commands.put({"op":"stop","id":2})

        def replied(delay):
            self.stop.set()

        self.serve(replied)
        self.assertEqual(self.link.send.call_args_list, [call({"op":"ping","n":1}), call({"op":"stop","id":2})])

    def test_idle_pulses(self):
        """时间驱动续约，终止事件优先于剩余消息。"""
        def receive(timeout):
            self.advance(timeout)
            if self.time > 1:
                self.stop.set()

        self.serve(receive)
        self.assertEqual(self.link.send.call_args_list, [call({"op":"ping", "n":n}) for n in (1, 2, 3)])

    def test_late_or_wrong_pulse(self):
        """重复、越号、类型不符的心跳，或未经请求的交还均中止联系。"""
        for packet in ({"op":"alive", "n":True}, {"op":"alive", "n":2}, {"op":"alive", "n":1, "x":0},
                       {"op":"released"}):
            with self.subTest(packet=packet), self.assertRaises(DesktopError):
                self.serve([packet])
        with self.assertRaises(DesktopError):
            self.serve([{"op":"alive", "n":1}] * 2)
        self.assertEqual(self.events, [])

    def test_business_does_not_extend_heartbeat(self):
        """迟到的业务回执不能代替心跳。"""
        def receive(timeout):
            self.advance(timeout)
            return {"op":"done"}

        with self.assertRaises(DesktopError):
            self.serve(receive)
        self.assertGreaterEqual(self.time, 3)
        self.assertLess(self.time, 3.1)

    def test_ui_lost_or_suspended(self):
        """主端失联时不续租，不派发积压操作，恢复后旧应答也无效。"""
        self.commands.put({"op":"arm"})
        with self.assertRaises(DesktopError):
            self.serve([], alive=lambda:False)
        self.link.send.assert_not_called()

        def receive(_):
            self.advance(4)
            return {"op":"alive", "n":1}

        with self.assertRaises(DesktopError):
            self.serve(receive)
        self.assertEqual(self.link.send.call_count, 2)


class Conversation(TestCase):
    """使用真实双端任务协议、内存队列和假的执行器核对收发顺序。"""

    def test_cancel_and_release(self):
        """操作中用户打断，执行线程退出且资源回收后方可交还。"""
        stop, started = Event(), Event()
        commands, requests, replies = SimpleQueue(), SimpleQueue(), SimpleQueue()
        dispatch = Dispatch()
        events = []

        def receive(messages, delay):
            """模拟支持超时的链路读取。"""
            try:
                return messages.get(timeout=delay)
            except Empty:
                return None

        def run(words, permit):
            """等待打断，不访问用户设备。"""
            started.set()
            commands.put(dispatch.stop())
            if words == "生成草稿" and permit.wait(1):
                return "stopped", "已停止", 0
            return "uncertain", "未收到停止", 0

        def handle(data):
            """由真实主控状态机提交下一步，不能把受理当成完成。"""
            start = dispatch.update(data)
            events.append(data["op"])
            if data["op"] == "scope":
                commands.put(dispatch.arm())
            elif data["op"] == "armed":
                commands.put(dispatch.run("生成草稿"))
            elif data["op"] == "accepted":
                self.assertFalse(started.is_set())
                commands.put(start)
            elif data["op"] == "done":
                self.assertEqual(data["result"], "stopped")
                commands.put(dispatch.release())
            elif data["op"] == "released":
                executor.close.assert_called_once()

        def submit(packet, *, valid=None):
            """内存通道也要在写入前检查最后一次启动授权。"""
            if valid and not valid():
                return False
            requests.put(packet)
            return True

        parent = SimpleNamespace(send=submit, receive=lambda delay: receive(replies, delay))
        child = SimpleNamespace(send=replies.put, receive=lambda delay: receive(requests, delay), check=lambda: None)
        executor = Mock()
        executor.run.side_effect = run
        worker = Worker(child, stop, Scope("合成目标", "测试", "controls"), executor)
        with ThreadPoolExecutor(max_workers=1) as background:
            task = background.submit(worker.serve)
            try:
                host.serve_parent(parent, stop, commands, handle, lambda: not task.done())
            finally:
                stop.set()
            task.result(2)
        self.assertEqual(events, ["scope", "armed", "accepted", "done", "released"])
        self.assertEqual(dispatch.state, "released")
