"""用两个内存端点验证虚拟机任务协议。不会访问虚拟机、网络、桌面或用户数据。"""

from concurrent.futures import ThreadPoolExecutor
import secrets
from threading import Event, Lock
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import workspace_stream as channel
from nowtime.adapters.windows.workspace_host import serve_parent
from nowtime.application.workspace import Dispatch, Outbox, Scope, Worker
from nowtime.core.observation import DesktopError


class Endpoint:
    """双向字节缓冲区，模拟任意短包、背压、对端失联及留存数据。"""

    def __init__(self, lock, limit, capacity):
        self.lock, self.limit, self.capacity = lock, limit, capacity
        self.buffer, self.sent = bytearray(), bytearray()
        self.closed = self.busy = False
        self.writing = Event()

    def check(self):
        """已失联时即使缓冲区中还有字节也必须拒绝。"""
        if self.closed or self.other.closed:
            raise ConnectionError

    def send(self, data):
        """缓冲不足或传输暂停返回暂不可写。"""
        with self.lock:
            self.writing.set()
            size = min(len(data), self.limit, self.capacity - len(self.other.buffer))
            if self.busy or size <= 0:
                raise BlockingIOError
            self.other.buffer.extend(data[:size])
            self.sent.extend(data[:size])
            return size

    def recv(self, maximum):
        """每次不超过调用方的读取上限。"""
        with self.lock:
            if not self.buffer:
                raise BlockingIOError
            part = self.buffer[:min(self.limit, maximum)]
            del self.buffer[:len(part)]
            return bytes(part)

    def close(self):
        self.closed = True


class Stream(TestCase):
    """先以真实协议完成双向挑战，再检查数据面和撤销。"""

    def setUp(self):
        """一次性测试配对码不进入测试名称和断言输出。"""
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=2))
        self.stop = Event()
        self.addCleanup(self.stop.set)
        self.code = secrets.token_hex(16).upper()

    def endpoints(self, limit=2**21, capacity=2**21):
        """在同一内存锁下模拟独立的主端和工作端。"""
        lock = Lock()
        self.a, self.b = (Endpoint(lock, limit, capacity) for _ in range(2))
        self.a.other, self.b.other = self.b, self.a

    def connect(self, **options):
        """并发发起配对，接口和日常任务控制通道一致。"""
        self.endpoints(**options)
        host = self.pool.submit(channel.pair, self.a, self.code, True, self.stop)
        self.worker = channel.pair(self.b, self.code, False, self.stop)
        self.addCleanup(self.worker.close)
        self.host = host.result(2)
        self.addCleanup(self.host.close)

    def test_handshake_and_flow_control(self):
        """双方只有几字节可写时仍能完成挑战，配对码既不明文发送也不混入业务消息。"""
        self.connect(limit=3, capacity=7)
        for data in (self.a.sent, self.b.sent):
            self.assertFalse(self.code.encode() in data or bytes.fromhex(self.code) in data)
        self.assertIsNone(self.worker.receive(0))
        request = {"op":"run", "id":1, "text":"未见窗口 〜 检查图形和边缘"}
        future = self.pool.submit(self.host.send, request)
        self.assertEqual(self.worker.receive(1), request)
        self.assertTrue(future.result(1))
        response = {"op":"accepted", "id":1}
        future = self.pool.submit(self.worker.send, response)
        self.assertEqual(self.host.receive(1), response)
        self.assertTrue(future.result(1))

    def test_contiguous_and_maximum(self):
        """粘连的任务和心跳依次取出，编码上限仍按 UTF-8 正文字节计。"""
        self.connect()
        for n in range(3):
            self.host.send({"op":"ping", "n":n})
        for n in range(3):
            self.assertEqual(self.worker.receive(0), {"op":"ping", "n":n})
        self.assertIsNone(self.worker.receive(0))
        message = {"内容":"z" * (channel._MAX - len(channel._encode({"内容":""})))}
        self.worker.send(message)
        self.assertEqual(self.host.receive(1), message)
        with self.assertRaises(DesktopError):
            self.worker.send({"内容":message["内容"] + "!"})
        self.host.check()

    def test_dispatch_and_release(self):
        """接上主端控制循环和工作端，短包下也要先受理、再启动，接管后只能交还。"""
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.connect(limit=13)
                dispatch, commands, executor = Dispatch(), Outbox(), Mock()
                executor.ready.return_value = True
                executor.run.return_value = ("takeover", "输入已变化", 1)
                worker = Worker(self.worker, self.stop, Scope("窗口", "模型", "visual"), executor)
                received = []

                def emit(packet):
                    """模拟界面定稿和停止，保留真实心跳、收发、工作线程和状态检查。"""
                    received.append(packet["op"])
                    start = dispatch.update(packet)
                    if dispatch.state == "bound":
                        commands.put(dispatch.arm())
                    elif packet["op"] == "armed":
                        commands.put(dispatch.run("执行本次操作"))
                        if cancel:
                            commands.put(dispatch.stop())
                    elif start:
                        commands.put(start)
                    elif packet["op"] == "done":
                        if cancel:
                            self.assertEqual(packet["result"], "stopped")
                        else:
                            self.assertEqual(packet["result"], "takeover")
                            with self.assertRaises(DesktopError):
                                dispatch.run("继续")
                        commands.put(dispatch.release())

                work = self.pool.submit(worker.serve)
                control = self.pool.submit(serve_parent, self.host, self.stop, commands, emit, lambda: True)
                try:
                    control.result(3)
                finally:
                    self.host.close()
                work.result(2)
                self.assertEqual(received, ["scope","armed","accepted","done","released"])
                self.assertEqual(dispatch.state, "released")
                self.assertEqual(executor.run.call_count, int(not cancel))
                executor.close.assert_called_once()

    def test_code_shape_and_cancel(self):
        """严格要求上层的一次性完整码及角色。未取得确认前不发送挑战。"""
        for code, server in ((None, True), ("f"*32, True), ("1"*31, True), ("Ｆ"*32, True),
                             ("A"*32+"\n", True), (self.code, 1)):
            self.endpoints()
            with self.assertRaises(DesktopError):
                channel.pair(self.a, code, server, self.stop)
            self.assertTrue(self.a.closed)
            self.assertFalse(self.a.sent)
        self.endpoints()
        self.stop.set()
        with self.assertRaises(DesktopError):
            channel.pair(self.a, self.code, True, self.stop)
        self.assertTrue(self.a.closed)
        self.assertFalse(self.a.sent)

    def test_wrong_side_or_code(self):
        """同端、错码都不产生可收发的连接。"""
        wrong = ("1" if self.code[0] == "0" else "0") + self.code[1:]
        for server, code in ((True, self.code), (False, wrong)):
            self.endpoints()
            host = self.pool.submit(channel.pair, self.a, self.code, True, self.stop)
            with self.assertRaises(DesktopError):
                channel.pair(self.b, code, server, self.stop)
            with self.assertRaises(DesktopError):
                host.result(1)
            self.assertTrue(self.a.closed and self.b.closed)

    def test_replayed_handshake(self):
        """即使用相同配对码重新建立连接，录制的工作端握手也无法通过新挑战。"""
        self.connect()
        previous = self.b.sent.copy()
        self.endpoints()
        self.a.buffer.extend(previous)
        with self.assertRaises(DesktopError):
            channel.pair(self.a, self.code, True, self.stop)
        self.assertTrue(self.a.closed)

    def test_stalled_handshake(self):
        """无回应的连接不能无限占用配对入口。"""
        self.endpoints()
        with patch.object(channel, "_PAIR_TIMEOUT", .025), self.assertRaises(DesktopError):
            channel.pair(self.a, self.code, True, self.stop)
        self.assertTrue(self.a.closed)

    def test_no_replay_or_reflection(self):
        """拒绝重复、反向及重连后复用旧帧。断开后旧连接不可复活。"""
        for mode in ("duplicate", "reflect", "reconnect", "skip"):
            with self.subTest(mode=mode):
                self.connect()
                self.host.send({"op":"start", "id":1})
                frame = self.b.buffer.copy()
                target, receiver = self.b, self.worker
                if mode == "skip":
                    self.b.buffer.clear()
                    self.host.send({"op":"start", "id":2})
                else:
                    self.assertEqual(self.worker.receive(.1)["id"], 1)
                    if mode == "reflect":
                        target, receiver = self.a, self.host
                    elif mode == "reconnect":
                        self.host.close()
                        self.worker.close()
                        self.connect()
                        target, receiver = self.b, self.worker
                    target.buffer.extend(frame)
                with self.assertRaises(DesktopError):
                    receiver.receive(.1)
                self.assertTrue(target.closed)
                with self.assertRaises(DesktopError):
                    receiver.check()

    def test_reject_corrupt_data_before_decode(self):
        """正文改动、凭证错误及异常长度都在解析业务数据前拒绝。"""
        for mode in ("content", "tag", "oversize", "empty"):
            with self.subTest(mode=mode):
                self.connect()
                self.worker.send({"op":"done", "id":1})
                if mode in ("content", "tag"):
                    self.a.buffer[channel._HEADER.size if mode == "content" else -1] ^= 1
                else:
                    size = channel._MAX + 1 if mode == "oversize" else 0
                    self.a.buffer[:] = channel._HEADER.pack(size, 1)
                with patch.object(channel, "_decode") as decode, self.assertRaises(DesktopError):
                    self.host.receive(.1)
                decode.assert_not_called()
                self.assertTrue(self.a.closed)

    def test_partial_frame_across_polls(self):
        """半个帧头与半个正文都必须保留，只有完整核验后才返回。"""
        self.connect()
        self.host.send({"op":"start", "id":1})
        frame = self.b.buffer.copy()
        self.b.buffer.clear()
        for part in (frame[:3], frame[3:17], frame[17:-1]):
            self.b.buffer.extend(part)
            self.assertIsNone(self.worker.receive(0))
        self.b.buffer.extend(frame[-1:])
        self.assertEqual(self.worker.receive(0), {"op":"start", "id":1})

    def test_partial_frame_expiry(self):
        """即使中途收到新字节，执行临界点的检查也必须按首字节计算超时。"""
        self.connect()
        with patch.object(channel, "monotonic", return_value=monotonic()) as clock:
            self.a.buffer.extend(b"\0")
            self.assertIsNone(self.host.receive(0))
            clock.return_value += channel._FRAME_TIMEOUT * .75
            self.a.buffer.extend(b"\0")
            self.assertIsNone(self.host.receive(0))
            clock.return_value += channel._FRAME_TIMEOUT * .5
            with self.assertRaises(DesktopError):
                self.host.check()
        self.assertTrue(self.a.closed)

    def test_cancel_before_write(self):
        """尚未写入时撤销不占用序号，停止消息随后仍可送达。"""
        self.connect()
        self.a.busy = True
        valid = Mock(side_effect=[True, False])
        self.assertFalse(self.host.send({"op":"start", "id":1}, valid=valid))
        self.assertFalse(self.b.buffer)
        self.a.busy = False
        self.host.send({"op":"stop", "id":1})
        self.assertEqual(self.worker.receive(0), {"op":"stop", "id":1})

    def test_cancel_after_partial_write(self):
        """授权在短写后撤销，不能补齐半条指令或重用该连接。"""
        self.connect()
        self.a.limit = 5
        with self.assertRaises(DesktopError):
            self.host.send({"op":"start", "id":1}, valid=Mock(side_effect=[True, False]))
        self.assertTrue(self.a.closed)
        self.assertEqual(len(self.b.buffer), 5)
        with self.assertRaises(DesktopError):
            self.worker.receive(0)

    def test_check_and_close_during_backpressure(self):
        """等待可写时仍能核对授权并关闭，不等待发送超时。"""
        self.connect()
        self.a.busy = True
        self.a.writing.clear()
        future = self.pool.submit(self.host.send, {"op":"start", "id":1})
        self.assertTrue(self.a.writing.wait(.5))
        self.host.check()
        self.host.close()
        self.host.close()
        with self.assertRaises(DesktopError):
            future.result(.5)

    def test_lost_peer_or_final_check(self):
        """对端失联、环境变化、EOF 或写入零字节均永久终止，不消费缓存消息。"""
        for mode in ("closed", "moved", "eof", "zero"):
            with self.subTest(mode=mode):
                self.connect()
                self.host.send({"op":"run", "id":1, "text":"任务"})
                if mode == "closed":
                    self.host.close()
                elif mode == "moved":
                    self.b.check = Mock(side_effect=[None, False])
                elif mode == "eof":
                    self.b.recv = Mock(return_value=b"")
                else:
                    self.b.send = Mock(return_value=0)
                with self.assertRaises(DesktopError):
                    if mode == "zero":
                        self.worker.send({"op":"alive", "n":1})
                    else:
                        self.worker.receive(0)
                self.assertTrue(self.b.closed)
