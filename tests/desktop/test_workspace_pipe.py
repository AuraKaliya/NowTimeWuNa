"""独立工作桌面的通信边界。只在同一测试进程内使用随机命名管道，不连接任何工作桌面。"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import workspace_pipe as ip
from nowtime.core.observation import DesktopError


class Queries(TestCase):
    """部分系统未创建下级会话时，WTS 用错误和空编号共同表示未找到。"""

    def test_not_found_needs_both_signals(self):
        """只有 1168 和明确写回的空编号组合，才能让工作端继续复核远程协议。"""
        def query(output):
            """模拟系统写回值，不修改 Windows 会话。"""
            if number is not None:
                output._obj.value = number
            ip.c.set_last_error(error)
            return False

        with patch.object(ip, "_api", return_value=query):
            for error, number in ((5, 0xFFFFFFFF), (1168, None), (1168, 0), (1168, 2), (0, 0xFFFFFFFF)):
                with self.subTest(error=error, number=number), self.assertRaises(DesktopError):
                    ip._system_child()
            error, number = 1168, 0xFFFFFFFF
            self.assertEqual(ip._system_child(), number)


class Sessions(TestCase):
    """模拟切换用户、断开子会话及冒用启动参数。"""

    def setUp(self):
        """会话、编号和连接状态一律由测试提供。"""
        self.child = 73
        self.paths = self.enterContext(patch.object(ip, "PATHS", SimpleNamespace(work_session=self.child)))
        self.wts = self.enterContext(patch.object(ip, "win32ts", wraps=ip.win32ts))
        self.wts.WTSGetActiveConsoleSessionId.return_value = 6
        self.wts.ProcessIdToSessionId.return_value = self.child
        self.wts.WTSActive = 0
        self.wts.WTSQuerySessionInformation.return_value = 0
        self.system = self.enterContext(patch.object(ip, "_system_child", return_value=self.child))

    def test_role_and_session(self):
        """核对进程实际环境、控制台及系统认定的亲缘，缺一即停。"""
        ip.assert_child(self.child)
        for invalid in (None, True, "73", -1, 0, 6, 74, 0xFFFFFFFF):
            with self.subTest(invalid=invalid), self.assertRaises(DesktopError):
                ip.assert_child(invalid)
        self.paths.work_session = None
        with self.assertRaises(DesktopError):
            ip.assert_child(self.child)
        with self.assertRaises(DesktopError):
            ip._sessions(self.child, True)
        self.wts.ProcessIdToSessionId.return_value = 6
        self.assertEqual(ip._sessions(self.child, True), (6, self.child))
        self.wts.WTSGetActiveConsoleSessionId.return_value = 8
        with self.assertRaises(DesktopError):
            ip._sessions(self.child, True)

    def test_parent_is_authoritative(self):
        """工作端没有下一级子会话时核对远程协议，控制台仍必须精确匹配系统关联。"""
        self.system.return_value = 0xFFFFFFFF
        self.wts.WTSQuerySessionInformation.side_effect = [2,0,0]
        ip.assert_child(self.child)
        self.wts.WTSQuerySessionInformation.side_effect = [0]
        with self.assertRaises(DesktopError):
            ip.assert_child(self.child)
        self.paths.work_session = None
        self.wts.ProcessIdToSessionId.return_value = 6
        with self.assertRaises(DesktopError):
            ip._sessions(self.child, True)

    def test_disconnected_or_indeterminate(self):
        """仅一个端点断开或查询失败，均不能继续发手势。"""
        for values in ([4], [0, 4], [OSError()]):
            self.wts.WTSQuerySessionInformation.side_effect = values
            with self.subTest(values=values), self.assertRaises(DesktopError):
                ip.assert_child(self.child)
        self.system.return_value = 75
        with self.assertRaises(DesktopError):
            ip.assert_child(self.child)

    def test_foreign_peer(self):
        """拒绝内核报告的真实对端与期望用户或会话不符，失败须释放进程句柄。"""
        handle = Mock()
        with (patch.object(ip, "_peer", return_value=(40, 73)) as peer,
              patch.object(ip, "_sid", side_effect=["userA", "userB"]),
              patch.object(ip.win32api, "OpenProcess", return_value=handle)):
            with self.assertRaises(DesktopError):
                ip.Link(Mock(), 6, 73, True, Event())
            handle.Close.assert_called_once()
            peer.return_value = (40, 6)
            with self.assertRaises(DesktopError):
                ip.Link(Mock(), 6, 73, True, Event())

    def test_cancel_before_pair(self):
        """配对开始前已撤销，不能打开连接或记录配对码。"""
        stop = Event()
        stop.set()
        with patch.object(ip, "_client") as open_client, self.assertRaises(DesktopError):
            ip.connect(ip.pairing_code(), stop)
        open_client.assert_not_called()


class Frames(TestCase):
    """严格校验数据格式，不将模型或对端字段用作可执行对象。"""

    def test_pairing_code(self):
        """分组与大小写不影响同一配对码，额外符号和歧义输入均拒绝。"""
        code = ip.pairing_code()
        self.assertRegex(code, r"^[0-9A-F]{12}$")
        self.assertEqual(ip._key(code), ip._key(code[:4].lower() + "- " + code[4:]))
        for invalid in (None, code[1:], code+"!", "Ｆ"*12, "\n"+code):
            with self.assertRaises(DesktopError):
                ip._key(invalid)

    def test_reject_non_json(self):
        """不截取半帧，不接受非标准值、超长、超深、重复键或坏编码。"""
        for raw in (b'[]', b'null', b'', b'{"n":NaN}', b'{"m":1e400}', b'{"k":0,"k":1}',
                    b'{"k":"\xff"}', b'{"s":"\\ud800"}', b'{"s":1}{"s":2}', b'{"e":',
                    b'{"a":'+b'['*30+b'1'+b']'*30+b'}', b'x'*(ip._MAX+1)):
            with self.assertRaises(DesktopError):
                ip._decode(raw)
        for outbound in (None, [], {"p": b"abc"}, {"n": float("inf")}, {3:4}, {"x": (0,)},
                         {"s": "图" * (ip._MAX//3+1)}):
            with self.assertRaises(DesktopError):
                ip._encode(outbound)
        sample = {"标识": 123, "内容": [{"名称": "层 17", "值": -5.2}, True, False, None]}
        self.assertEqual(ip._decode(ip._encode(sample)), sample)


class LocalPipe(TestCase):
    """内核读写使用唯一随机名称，同一进程模拟已验证的两端，不访问项目真实端点。"""

    def setUp(self):
        """仅替代会话边界和测试管道名称，运行真实 Win32 进程、身份、消息 API。"""
        identity = ip.win32ts.ProcessIdToSessionId(os.getpid())
        self.sessions = self.enterContext(patch.object(ip, "_sessions", return_value=(identity, identity)))
        name = rf"\\.\pipe\NowTime.Test.{secrets.token_hex(16)}"
        server, client = ip._listen, ip._client
        self.enterContext(patch.object(ip, "_listen", side_effect=lambda _: server(name)))
        self.enterContext(patch.object(ip, "_client", side_effect=lambda _: client(name)))
        self.stop = Event()
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=2))
        self.addCleanup(self.stop.set)
        self.code = ip.pairing_code()

    def pair(self):
        """两端各走一次独立挑战，返回之前必须均已复查身份。"""
        listening = self.pool.submit(ip.accept, self.code, 1, self.stop)
        worker = ip.connect(self.code, self.stop)
        self.addCleanup(worker.close)
        host = listening.result(5)
        self.addCleanup(host.close)
        return host, worker

    def test_cancel_during_backpressure(self):
        """首次写入零字节后收到撤销时，启动消息不能再次尝试，停止消息仍可送达。"""
        host, worker = self.pair()
        valid = Event()
        valid.set()

        def blocked(pipe, data):
            valid.clear()
            return 0, 0

        with patch.object(ip.win32file, "WriteFile", side_effect=blocked) as write:
            self.assertFalse(host.send({"op":"start","id":1}, valid=valid.is_set))
            write.assert_called_once()
        host.send({"op":"stop","id":1})
        self.assertEqual(worker.receive(.2), {"op":"stop","id":1})

    def test_frames_and_disconnect(self):
        """空闲与断开必须区分，连续多条读取不粘连，反向回执保持 UTF-8 原值。"""
        host, worker = self.pair()
        self.assertIsNone(worker.receive(0))
        for i in range(4):
            host.send({"id": i})
        for i in range(4):
            self.assertEqual(worker.receive(.2), {"id": i})
        message = {"v": "m" * (ip._MAX - len(ip._encode({"v": ""})))}
        worker.send(message)
        self.assertEqual(host.receive(.2), message)
        worker.send({"说明": "已观察，尚待核实"})
        self.assertEqual(host.receive(.2)["说明"], "已观察，尚待核实")
        worker.close()
        worker.close()
        with self.assertRaises(DesktopError):
            host.check()
        with self.assertRaises(DesktopError):
            host.receive(0)

    def test_discard_queued_after_detach(self):
        """两端进程仍在但管道断开时，内核里尚可读取的旧消息也必须丢弃。"""
        for sent_by_host in (True, False):
            with self.subTest(sent_by_host=sent_by_host):
                host, worker = self.pair()
                sender, receiver = (host, worker) if sent_by_host else (worker, host)
                sender.send({"task": "deferred"})
                sender.close()
                with self.assertRaises(DesktopError):
                    receiver.receive(.1)
                self.assertIsNone(receiver._pipe)

    def wire(self, sender, packet):
        """保留一帧本次离线测试的字节，供真实管道重放反例使用。"""
        with patch.object(ip.win32file, "WriteFile", wraps=ip.win32file.WriteFile) as write:
            self.assertTrue(sender.send(packet))
            return write.call_args.args[1]

    def test_replay_after_repair(self):
        """双方即使复用了测试配对码和动作编号，新连接也不接受旧任务或旧结果。"""
        for from_host in (True, False):
            with self.subTest(from_host=from_host):
                first, second = self.pair()
                sender, receiver = (first,second) if from_host else (second,first)
                packet = {"op":"start" if from_host else "done", "id":1}
                saved = self.wire(sender, packet)
                self.assertEqual(receiver.receive(.2), packet)
                first.close()
                second.close()
                first, second = self.pair()
                sender, receiver = (first,second) if from_host else (second,first)
                ip.win32file.WriteFile(sender._pipe, saved)
                with self.assertRaises(DesktopError):
                    receiver.receive(.2)
                self.assertIsNone(receiver._pipe)
                sender.close()

    def test_duplicate_and_reflected_frame(self):
        """重复帧和投给原发送者的同序号反向帧都不能作为新的输入授权。"""
        for reflected in (False, True):
            with self.subTest(reflected=reflected):
                host, worker = self.pair()
                saved = self.wire(host, {"op":"run", "id":1, "text":"仅一次"})
                self.assertEqual(worker.receive(.2)["text"], "仅一次")
                sender, receiver = (worker,host) if reflected else (host,worker)
                ip.win32file.WriteFile(sender._pipe, saved)
                with self.assertRaises(DesktopError):
                    receiver.receive(.2)
                self.assertIsNone(receiver._pipe)
                sender.close()

    def test_missing_frame_or_header(self):
        """无当前配对前缀的原始 JSON 和跳号的合法帧都不得进入工作端。"""
        for skipped in (False, True):
            with self.subTest(skipped=skipped):
                host, worker = self.pair()
                if skipped:
                    host.send({"op":"stop","id":1})
                    ip.win32file.ReadFile(worker._pipe, 4096)
                    host.send({"op":"start","id":2})
                else:
                    ip.win32file.WriteFile(host._pipe, ip._encode({"op":"start","id":1}))
                with self.assertRaises(DesktopError):
                    worker.receive(.2)
                self.assertIsNone(worker._pipe)
                host.close()

    def test_wrong_code(self):
        """双方只传随机数和带有角色及会话绑定的证明，错误配对时不得取得通信许可。"""
        proof_frames = []
        raw_write = ip.win32file.WriteFile

        def capture(pipe, frame):
            """只保留协议字段名，不留配对信息。"""
            self.assertNotIn(self.code.encode(), frame)
            proof_frames.append(list(json.loads(frame)))
            return raw_write(pipe, frame)

        with patch.object(ip.win32file, "WriteFile", side_effect=capture):
            listening = self.pool.submit(ip.accept, self.code, 1, self.stop)
            wrong = ("0" if self.code[0] != "0" else "1") + self.code[1:]
            with self.assertRaises(DesktopError):
                ip.connect(wrong, self.stop)
            with self.assertRaises(DesktopError):
                listening.result(5)
        self.assertEqual(proof_frames[:2], [["challenge"], ["challenge"]])
        self.assertIn(["proof"], proof_frames)

    def test_cancel_wait_and_check(self):
        """等待远端读数时，执行线程仍能独立复核和撤销本轮。"""
        host, _ = self.pair()
        reader = self.pool.submit(host.receive, 10)
        host.check()
        self.stop.set()
        with self.assertRaises(DesktopError):
            reader.result(1)
        with self.assertRaises(DesktopError):
            host.send({"kind":"late"})

    def test_peer_ends_or_session_changes(self):
        """对端终止、切换控制台即作废，恢复后也不能重放旧请求。"""
        host, worker = self.pair()
        with patch.object(ip.win32event, "WaitForSingleObject", return_value=ip.win32event.WAIT_OBJECT_0):
            with self.assertRaises(DesktopError):
                worker.check()
        self.sessions.return_value = (0, 0)
        with self.assertRaises(DesktopError):
            host.check()
        self.assertIsNone(host._pipe)
        self.assertIsNone(worker._pipe)

    def test_bad_wire_closes_link(self):
        """对端坏帧终止整条连接，后续有效消息也不能恢复本轮。"""
        host, worker = self.pair()
        ip.win32file.WriteFile(worker._pipe, b'{"item":1,"item":2}')
        worker.send({"status": "later"})
        with self.assertRaises(DesktopError):
            host.receive(.2)
        with self.assertRaises(DesktopError):
            host.check()

    def test_backpressure(self):
        """对方不读取时写入受限，等待空间不能阻止其它线程终止连接。"""
        host, _ = self.pair()
        host.send({"msg": "A" * (ip._MAX - 50)})
        write = self.pool.submit(host.send, {"msg": "x" * (ip._MAX // 2)})
        start = monotonic()
        host.close()
        with self.assertRaises(DesktopError):
            write.result(1)
        self.assertLess(monotonic() - start, 1)
