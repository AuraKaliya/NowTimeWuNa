"""虚拟机专用字节流。端点归属由传输层复核，配对与每帧完整性使用标准 HMAC。

不提供加密或网络连接。仅接收已经限定到本机指定虚拟机的非阻塞传输。
"""

from contextlib import contextmanager
import hmac
import re
import secrets
import struct
from threading import Lock
from time import monotonic

from nowtime.adapters.windows.workspace_pipe import _AUTH, _BAD, _LOST, _MAX, _decode, _encode
from nowtime.core.observation import DesktopError


_DOMAIN = b"NowTime/VM/1/"
_HEADER = struct.Struct("!IQ")
_DIGEST = 32
_FRAME_TIMEOUT = 2.0
_PAIR_TIMEOUT = 5.0
_POLL = .01


def _push(stream, data):
    """非阻塞短写只消耗已确认的字节，零字节写入视为断线。"""
    try:
        size = stream.send(data)
    except BlockingIOError:
        return 0
    if type(size) is not int or not 0 < size <= len(data):
        raise DesktopError(_LOST)
    return size


def _pull(stream, buffer, target):
    """按当前字段的剩余长度读取，不能把下一条指令当作本条内容。"""
    left = target - len(buffer)
    try:
        data = stream.recv(left)
    except BlockingIOError:
        return False
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= left:
        raise DesktopError(_LOST)
    buffer.extend(data)
    return True


class _Link:
    """通信线程独占收发，输入和取景线程可随时核验连接，等待可读写时不持锁。"""

    def __init__(self, stream, stop):
        """一条连接拥有独立的双向序号、接收缓存和时限。"""
        self._stream, self._stop = stream, stop
        self._lock = Lock()
        self._sent = self._received = 0
        self._outbound = self._inbound = None
        self._partial = bytearray()
        self._expires = None

    def _ready(self):
        """旧连接、已撤销的授权、半帧过期或来宾身份变化都不得继续。"""
        if (self._stream is None or self._stop.is_set()
                or self._expires is not None and monotonic() >= self._expires
                or self._stream.check() is False):
            raise DesktopError(_LOST)

    def _drop(self):
        """先撤销许可和清空会话材料，再关闭已接管的传输。"""
        stream, self._stream = self._stream, None
        self._outbound = self._inbound = self._expires = None
        self._partial.clear()
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    @contextmanager
    def _access(self):
        """失败与撤销在同一临界区，不能继续消费断线后留下的完整帧。"""
        with self._lock:
            try:
                self._ready()
                yield self._stream
                self._ready()
            except DesktopError:
                self._drop()
                raise
            except Exception:
                self._drop()
                raise DesktopError(_LOST) from None

    def close(self):
        """关闭可重复调用，等待中的收发会在下一次轮询退出。"""
        with self._lock:
            self._drop()

    def check(self):
        """供授权边界复查，不能通过检查延长租约或半帧时限。"""
        with self._access():
            pass

    def _exchange(self, data, deadline):
        """配对的两轮分别交换固定长度字段。双向交替推进，窄缓冲区也不互等。"""
        view, reply = memoryview(data), bytearray()
        while view or len(reply) < len(data):
            if monotonic() >= deadline:
                raise DesktopError(_AUTH)
            with self._access() as stream:
                count = _push(stream, view) if view else 0
                view = view[count:]
                read = len(reply) < len(data) and _pull(stream, reply, len(data))
            if not count and not read:
                self._stop.wait(_POLL)
        return bytes(reply)

    def send(self, value, *, valid=None):
        """零字节撤销可继续发送停止。半帧撤销或超时必须断开，禁止补发余下内容。"""
        body = _encode(value)
        deadline = monotonic() + _FRAME_TIMEOUT
        with self._access():
            data = _HEADER.pack(len(body), self._sent + 1) + body
            view = memoryview(data + hmac.digest(self._outbound, data, "sha256"))
        offset = 0
        while True:
            with self._access() as stream:
                if monotonic() >= deadline:
                    raise DesktopError(_LOST)
                if valid is not None and not valid():
                    if offset:
                        raise DesktopError(_LOST)
                    return False
                count = _push(stream, view[offset:])
                offset += count
                if offset == len(view):
                    self._sent += 1
                    return True
            if not count:
                self._stop.wait(_POLL)

    def _read(self, stream):
        """序号与长度在分配正文前检查。双向独立的配对密钥校验通过后才解析 JSON。"""
        frame = self._partial
        if len(frame) < _HEADER.size:
            if not _pull(stream, frame, _HEADER.size):
                return None, False
            if self._expires is None:
                self._expires = monotonic() + _FRAME_TIMEOUT
            if len(frame) < _HEADER.size:
                return None, True
        size, number = _HEADER.unpack_from(frame)
        if not 0 < size <= _MAX or number != self._received + 1:
            raise DesktopError(_BAD)
        target = _HEADER.size + size + _DIGEST
        if not _pull(stream, frame, target):
            return None, False
        if len(frame) != target:
            return None, True
        proof = hmac.digest(self._inbound, frame[:-_DIGEST], "sha256")
        if not hmac.compare_digest(frame[-_DIGEST:], proof):
            raise DesktopError(_BAD)
        packet = _decode(frame[_HEADER.size:-_DIGEST])
        if monotonic() >= self._expires:
            raise DesktopError(_LOST)
        self._received = number
        frame.clear()
        self._expires = None
        return packet, True

    def receive(self, timeout=.1):
        """短轮询允许跨次接收半帧。总时限从首字节起算，零散进度不能续期。"""
        if type(timeout) not in (int, float) or not 0 <= timeout <= 120:
            raise DesktopError(_BAD)
        deadline = monotonic() + timeout
        while True:
            with self._access() as stream:
                value, progress = self._read(stream)
            remaining = deadline - monotonic()
            if value is not None or remaining <= 0:
                return value
            if not progress:
                self._stop.wait(min(_POLL, remaining))


def pair(stream, code, server, stop):
    """接管已连接的传输，配对码只由上层本次生成和输入。失败不保留连接或码值。"""
    link = _Link(stream, stop)
    try:
        if type(server) is not bool or type(code) is not str or not re.fullmatch("[0-9A-F]{32}", code):
            raise DesktopError(_AUTH)
        deadline = monotonic() + _PAIR_TIMEOUT
        role, peer = (b"H", b"W") if server else (b"W", b"H")
        nonce = secrets.token_bytes(32)
        hello = link._exchange(role + nonce, deadline)
        if hello[:1] != peer or hello[1:] == nonce:
            raise DesktopError(_AUTH)
        binding = _DOMAIN + (nonce + hello[1:] if server else hello[1:] + nonce)
        key = bytes.fromhex(code)

        def digest(purpose, direction):
            """配对证明、两端发送与接收使用不同用途和方向标签。"""
            return hmac.digest(key, binding + purpose + direction, "sha256")

        proof = link._exchange(digest(b"proof/", role), deadline)
        if monotonic() >= deadline or not hmac.compare_digest(proof, digest(b"proof/", peer)):
            raise DesktopError(_AUTH)
        link._outbound, link._inbound = digest(b"frames/", role), digest(b"frames/", peer)
        link.check()
        return link
    except BaseException:
        link.close()
        raise
