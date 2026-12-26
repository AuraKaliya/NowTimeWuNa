"""主桌面与本机工作桌面的专用双向管道。只传有限 JSON，不传句柄、代码或凭据。"""

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import hmac
import json
import math
import os
import re
import secrets
import struct
from threading import Lock
from time import monotonic

import pywintypes
import win32api
import win32con as wc
import win32event
import win32file
import win32pipe
import win32security
import win32ts
import winerror

from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS


_MAX = 1 << 20
_HEADER = struct.Struct("!16sQ")
_WIRE_MAX = _MAX + _HEADER.size
_LOST = "工作桌面连接已中断，请核对两侧状态后重新配对。"
_SESSION = "无法确认本机主桌面与工作桌面的会话归属，已停止。"
_BAD = "工作桌面消息格式或大小不符合约定。"
_AUTH = "未能确认工作桌面配对，请重新取得配对码。"
_ERRORS = (OSError, pywintypes.error, AttributeError, OverflowError)


def pairing_code():
    """仅供本次等待期间显示，码值不出现在管道名称、命令行和文件中。"""
    return secrets.token_hex(6).upper()


def _key(code):
    """只接受面板显示的分组码或连续输入。"""
    if type(code) is not str or len(code) > 32:
        raise DesktopError(_AUTH)
    text = code.replace("-", "").replace(" ", "")
    if not re.fullmatch("[0-9A-Fa-f]{12}", text):
        raise DesktopError(_AUTH)
    return bytes.fromhex(text)


@lru_cache(None)
def _api(library, name, result, *args):
    """延时装入系统调用。缓存函数指针，不缓存任何会话或授权状态。"""
    fn = getattr(c.WinDLL(library, use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


def _system_child():
    """只查询 WTS 的当前子会话，不改变主机策略。"""
    child = w.DWORD()
    get = _api("wtsapi32", "WTSGetChildSessionId", w.BOOL, c.POINTER(w.DWORD))
    c.set_last_error(0)
    if not get(c.byref(child)):
        # 未找到下级会话不能证明配对。主端仍必须读到具体子会话，工作端还需核对协议。
        if c.get_last_error() != 1168 or child.value != 0xFFFFFFFF:
            raise DesktopError(_SESSION)
    return child.value


class _IOStatus(c.Structure):
    """同步文件查询的 IO_STATUS_BLOCK，保留指针宽度。"""

    _fields_ = [("status", c.c_void_p), ("size", c.c_size_t)]


class _PipeInfo(c.Structure):
    """FILE_PIPE_LOCAL_INFORMATION 中的缓冲区配额、实例、连接状态及端点方向。"""

    _fields_ = [("type", w.ULONG), ("configuration", w.ULONG), ("maximum", w.ULONG), ("instances", w.ULONG),
                ("inbound", w.ULONG), ("available", w.ULONG), ("outbound", w.ULONG), ("free", w.ULONG),
                ("state", w.ULONG), ("end", w.ULONG)]


def _connected(pipe, server):
    """对端关闭仍可能有旧消息可读。直接复核内核连接状态，未知布局和正在关闭均拒绝。"""
    query = _api("ntdll", "NtQueryInformationFile", w.LONG, w.HANDLE, c.POINTER(_IOStatus),
                 c.POINTER(_PipeInfo), w.ULONG, w.ULONG)
    status, info = _IOStatus(), _PipeInfo()
    # 24 为 FilePipeLocalInformation，3 为 FILE_PIPE_CONNECTED_STATE。
    result = query(int(pipe), c.byref(status), c.byref(info), c.sizeof(info), 24)
    return (result == 0 and status.size == c.sizeof(info) and info.state == 3
            and info.maximum == info.instances == 1 and info.end == int(server))


def _sessions(child, server):
    """两侧均须是系统当前的控制台和子会话，不能用普通远程会话冒充。"""
    try:
        console = win32ts.WTSGetActiveConsoleSessionId()
        if (type(child) is not int or not 0 < child < 0xFFFFFFFF
                or not 0 < console < 0xFFFFFFFF or console == child
                or PATHS.work_session != (None if server else child)
                or win32ts.ProcessIdToSessionId(os.getpid()) != (console if server else child)):
            raise DesktopError(_SESSION)
        # WTSGetChildSessionId 查的是调用会话的子会话。由控制台端在配对及每次收发时确认亲缘。
        # 工作端可能没有自己的下一级会话，此时还要核对本进程所在会话使用远程桌面协议。
        actual = _system_child()
        if actual != child:
            if (server or actual != 0xFFFFFFFF or win32ts.WTSQuerySessionInformation(
                    win32ts.WTS_CURRENT_SERVER_HANDLE, child, win32ts.WTSClientProtocolType) != 2):
                raise DesktopError(_SESSION)
        for session in (child, console):
            if win32ts.WTSQuerySessionInformation(
                    win32ts.WTS_CURRENT_SERVER_HANDLE, session, win32ts.WTSConnectState) != win32ts.WTSActive:
                raise DesktopError(_SESSION)
        return console, child
    except _ERRORS:
        raise DesktopError(_SESSION) from None


def assert_child(child: int):
    """工作进程每次提交前独立复查，禁止根据启动参数推断实际输入归属。"""
    if getattr(PATHS, "guest", False):
        from .workspace_vm import assert_guest
        return assert_guest(child)
    _sessions(child, False)


def _sid(process):
    """通过内核进程令牌取得用户身份，不比较用户名或窗口标题。"""
    token = win32security.OpenProcessToken(process, win32security.TOKEN_QUERY)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def _listen(name):
    """单实例、仅本机、当前用户专用。消息模式下空间不足返回零，不会写入半帧。"""
    sid = _sid(win32api.GetCurrentProcess())
    attrs = win32security.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    attrs.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;GA;;;{sid})", win32security.SDDL_REVISION_1)
    return win32pipe.CreateNamedPipe(
        name, win32pipe.PIPE_ACCESS_DUPLEX | win32pipe.FILE_FLAG_FIRST_PIPE_INSTANCE,
        win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_NOWAIT
        | win32pipe.PIPE_REJECT_REMOTE_CLIENTS, 1, _WIRE_MAX, _WIRE_MAX, 0, attrs)


def _client(name):
    """只打开已存在的本地管道，服务端只能识别连接者，不能以客户端身份操作。"""
    pipe = win32file.CreateFile(name, wc.GENERIC_READ | wc.GENERIC_WRITE, 0, None, wc.OPEN_EXISTING,
                                wc.SECURITY_SQOS_PRESENT | win32file.SECURITY_IDENTIFICATION, None)
    try:
        win32pipe.SetNamedPipeHandleState(pipe, win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_NOWAIT, None, None)
        return pipe
    except BaseException:
        pipe.Close()
        raise


def _peer(pipe, server):
    """进程与会话号必须来自连接本身，不采信对方消息中的标识。"""
    if server:
        return win32pipe.GetNamedPipeClientProcessId(pipe), win32pipe.GetNamedPipeClientSessionId(pipe)
    return win32pipe.GetNamedPipeServerProcessId(pipe), win32pipe.GetNamedPipeServerSessionId(pipe)


def _unique(items):
    """拒绝重复键覆盖先前值。"""
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _validate(value, depth=0):
    """仅接收有限层级和标准 JSON 类型，禁止隐式转换键或特殊浮点值。"""
    if depth > 24:
        raise ValueError
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise ValueError
            key.encode("utf8")
            _validate(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _validate(child, depth + 1)
    elif type(value) is str:
        value.encode("utf8")
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError
    elif value is not None and type(value) not in (int, bool):
        raise ValueError


def _encode(value):
    """顶层始终是对象。拒绝大帧，不截断、拆包或重放。"""
    try:
        if type(value) is not dict:
            raise ValueError
        _validate(value)
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
        if len(data) <= _MAX:
            return data
    except (TypeError, ValueError, OverflowError, RecursionError):
        pass
    raise DesktopError(_BAD)


def _decode(data):
    """只解析完整的 UTF-8 对象，错误信息不显示通信内容。"""
    try:
        if 0 < len(data) <= _MAX:
            value = json.loads(data.decode("utf8"), object_pairs_hook=_unique)
            if type(value) is dict:
                _validate(value)
                return value
    except (TypeError, ValueError, OverflowError, RecursionError):
        pass
    raise DesktopError(_BAD)


class Link:
    """独占管道和对端进程句柄。锁内只进行即时检查与非阻塞收发，等待期间可并发撤销。"""

    def __init__(self, pipe, parent, child, server, stop):
        """成功构造后接管管道。持有进程句柄直至断连，防止进程号复用。"""
        self._pipe, self._stop, self._lock = pipe, stop, Lock()
        self._parent, self._child, self._server = parent, child, server
        self._outbound = self._inbound = None
        self._sent = self._received = 0
        self._pid, session = _peer(pipe, server)
        if session != (child if server else parent) or win32ts.ProcessIdToSessionId(self._pid) != session:
            raise DesktopError(_SESSION)
        self._process = win32api.OpenProcess(wc.PROCESS_QUERY_LIMITED_INFORMATION | wc.SYNCHRONIZE, False, self._pid)
        try:
            if _sid(self._process) != _sid(win32api.GetCurrentProcess()):
                raise DesktopError(_SESSION)
        except BaseException:
            self._process.Close()
            raise

    def _ready(self):
        """锁内确认本轮仍可用，同时检查断管和首帧长度，不消耗消息。"""
        if self._pipe is None or self._stop.is_set():
            raise DesktopError(_LOST)
        if (_sessions(self._child, self._server) != (self._parent, self._child)
                or win32event.WaitForSingleObject(self._process, 0) != win32event.WAIT_TIMEOUT
                or not _connected(self._pipe, self._server)
                or _peer(self._pipe, self._server) != (self._pid, self._child if self._server else self._parent)):
            raise DesktopError(_SESSION)
        _, available, first = win32pipe.PeekNamedPipe(self._pipe, 0)
        if not 0 <= first <= min(available, _WIRE_MAX) or available and not first:
            raise DesktopError(_BAD)
        return first

    def _unpack(self, frame):
        """已配对的每个方向都需要本连接的收端标记和连续序号。协议异常直接断开。"""
        if self._inbound is None:
            return _decode(frame)
        if len(frame) <= _HEADER.size:
            raise DesktopError(_BAD)
        tag, number = _HEADER.unpack_from(frame)
        if tag != self._inbound or number != self._received + 1:
            raise DesktopError(_BAD)
        value = _decode(frame[_HEADER.size:])
        self._received = number
        return value

    def _transfer(self, mode, deadline, data=None, valid=None):
        """只在未写入任何字节时等待空间。断线、超时或坏帧终止整个连接。"""
        try:
            while True:
                with self._lock:
                    size = self._ready()
                    if mode == "check":
                        return
                    if mode == "send":
                        if monotonic() >= deadline:
                            raise DesktopError(_LOST)
                        if valid is not None and not valid():
                            return False
                        frame = data
                        if self._outbound is not None:
                            frame = _HEADER.pack(self._outbound, self._sent + 1) + data
                        error, sent = win32file.WriteFile(self._pipe, frame)
                        if error or sent not in (0, len(frame)):
                            raise DesktopError(_LOST)
                        if sent:
                            # 写入零字节或被撤销均不占用序号，下条停止指令仍能送达。
                            if self._outbound is not None:
                                self._sent += 1
                            return True
                    elif size:
                        error, frame = win32file.ReadFile(self._pipe, size)
                        if error or len(frame) != size:
                            raise DesktopError(_BAD)
                        decoded = self._unpack(frame)
                        self._ready()
                        return decoded
                left = deadline - monotonic()
                if left <= 0 and mode == "receive":
                    return None
                self._stop.wait(max(0, min(.02, left)))
        except DesktopError:
            self.close()
            raise
        except _ERRORS:
            self.close()
            raise DesktopError(_LOST) from None

    def check(self):
        """可与收发并行执行，发现任何失效即冻结连接。"""
        self._transfer("check", 0)

    def send(self, value, *, valid=None):
        """零字节重试时重新检查启动许可，已发出的整条消息不可撤回。"""
        return self._transfer("send", monotonic() + 2, _encode(value), valid)

    def receive(self, timeout=.1):
        """只在连接仍有效且暂无消息时返回 None。"""
        if type(timeout) not in (int, float) or not 0 <= timeout <= 120:
            raise DesktopError(_BAD)
        return self._transfer("receive", monotonic() + timeout)

    def close(self):
        """不等待远端排空，重复关闭不会触碰复用后的句柄。"""
        with self._lock:
            pipe, self._pipe = self._pipe, None
            if pipe is not None:
                try:
                    pipe.Close()
                finally:
                    self._process.Close()

    def _pair(self, key, deadline):
        """双方各给一次性随机数，核对配对码、两端进程和会话。永不直接发送配对码。"""
        def read():
            """限制配对阶段的等待时长。"""
            reply = self.receive(max(0, deadline - monotonic()))
            if reply is None or monotonic() >= deadline:
                raise DesktopError(_AUTH)
            return reply

        nonce = secrets.token_hex(16)
        self.send({"challenge": nonce})
        reply = read()
        other = reply.get("challenge")
        if (set(reply) != {"challenge"} or type(other) is not str or other == nonce
                or not re.fullmatch("[0-9a-f]{32}", other)):
            raise DesktopError(_AUTH)
        local, remote = f"{os.getpid()}/{nonce}", f"{self._pid}/{other}"
        sides = (local, remote) if self._server else (remote, local)
        binding = f"NowTime/2/{self._parent}/{self._child}/{sides[0]}/{sides[1]}".encode("ascii")
        proofs = [hmac.digest(key, role + binding, "sha256").hex() for role in (b"worker/", b"host/")]
        self.send({"proof": proofs[int(self._server)]})
        reply = read()
        proof = reply.get("proof")
        if (set(reply) != {"proof"} or type(proof) is not str or not proof.isascii()
                or not hmac.compare_digest(proof, proofs[int(not self._server)])):
            raise DesktopError(_AUTH)
        self.check()
        # 公开挑战值仅用来区分连接和方向，不能代替身份、权限及配对证明。
        self._inbound, self._outbound = bytes.fromhex(nonce), bytes.fromhex(other)


def _open(code, child, server, stop):
    """单次等待仅允许一个配对尝试。错码、退出或身份变化时释放所有资源。"""
    if stop.is_set():
        raise DesktopError(_LOST)
    key = _key(code)
    deadline = monotonic() + (120 if server else 8)
    parent, child = _sessions(child, server)
    name = rf"\\.\pipe\NowTime.Workspace.1.{child}"
    pipe = link = None
    try:
        if server:
            pipe = _listen(name)
        while not stop.is_set() and monotonic() < deadline:
            if _sessions(child, server) != (parent, child):
                raise DesktopError(_SESSION)
            try:
                if server:
                    result = win32pipe.ConnectNamedPipe(pipe, None)
                    if result not in (None, 0, winerror.ERROR_PIPE_CONNECTED):
                        raise DesktopError(_LOST)
                else:
                    pipe = _client(name)
                break
            except pywintypes.error as exc:
                if server and exc.winerror == winerror.ERROR_PIPE_CONNECTED:
                    break
                if exc.winerror != (winerror.ERROR_PIPE_LISTENING if server else winerror.ERROR_FILE_NOT_FOUND):
                    raise
                stop.wait(.1)
        else:
            raise DesktopError(_AUTH)
        link = Link(pipe, parent, child, server, stop)
        link._pair(key, min(deadline, monotonic() + 5))
        return link
    except BaseException as error:
        if link is not None:
            link.close()
        elif pipe is not None:
            pipe.Close()
        if isinstance(error, _ERRORS):
            raise DesktopError(_LOST) from None
        raise


def accept(code, child, stop):
    """主桌面只为本次确认的工作桌面等候，最长两分钟。"""
    return _open(code, child, True, stop)


def connect(code, stop):
    """工作桌面只连接本机控制台的对应管道，不接受外部端点。"""
    return _open(code, PATHS.work_session, False, stop)
