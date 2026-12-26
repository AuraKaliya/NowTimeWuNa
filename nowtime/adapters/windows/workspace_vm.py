"""开发版的本机 Hyper-V 传输。只连接明确指定的 Windows 来宾和直属宿主。"""
import ctypes as c
import os
import select
import socket
import struct
import sys
import winreg
from threading import Lock
from time import monotonic
from uuid import UUID

import pywintypes
import win32ts

from nowtime.adapters.windows.workspace_stream import pair as _pair
from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS

SERVICE = UUID("1f0d859c-44fc-4b4c-bc16-6ee4087a7a14")
PARENT = UUID("a42e7cda-d03f-480c-9cc2-a4de20abb878")
CHILDREN = UUID("90db8b89-0d35-4f79-8ce9-49ea0ac8b7cd")
RESERVED = (SERVICE, PARENT, CHILDREN, UUID(int=0), UUID(int=2**128-1),
            UUID("e0e16197-dd56-4a10-9195-5ee7a155a838"),
            UUID("36bd0c5c-7276-4223-88ba-7d03b654c568"),
            UUID("00000000-facb-11e6-bd58-64006a7986d3"))
_SERVICE = rf"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Virtualization\GuestCommunicationServices\{SERVICE}"
_GUEST = r"SOFTWARE\Microsoft\Virtual Machine\Guest\Parameters"
_INVALID = "请填写 Hyper-V 中目标虚拟机的完整 VMId。"
_CHANGED = "虚拟机环境或配对已改变，请检查连接并重新授权。"
_TIMEOUT = "虚拟机配对超时或已取消。请核对基本会话、VMId 和服务注册。"
_AF, _RAW = 34, 1  # Windows SDK ws2def.h、hvsocket.h
_ADDR = struct.Struct("<HH16s16s")
_live = None
_lock = Lock()


def target_id(value):
    """拒绝通配符、父分区、回环和映射端口，只接受完整的来宾 GUID。"""
    try:
        if isinstance(value, str) and len(value) == 36:
            addr = UUID(value)
            if (str(addr) == value.lower() and addr not in RESERVED
                    and addr.bytes[4:] != RESERVED[-1].bytes[4:]):
                return addr
    except ValueError:
        pass
    raise DesktopError(_INVALID)


def _console():
    """本进程必须仍在活动的基本控制台。切换用户或改用增强会话后停止。"""
    try:
        current = win32ts.ProcessIdToSessionId(os.getpid())
        if (0 < current < 0xFFFFFFFF and current == win32ts.WTSGetActiveConsoleSessionId()
                and win32ts.WTSQuerySessionInformation(win32ts.WTS_CURRENT_SERVER_HANDLE, current,
                                                       win32ts.WTSConnectState) == win32ts.WTSActive):
            return current
    except (OSError, pywintypes.error):
        pass
    raise DesktopError(_CHANGED)


def _read(key, name):
    """只读系统报告的身份信息。"""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
        value, kind = winreg.QueryValueEx(k, name)
        if kind != winreg.REG_SZ:
            raise OSError
        return value


def host_ready():
    """主控不能嵌套，不自动安装或更改宿主的服务注册。"""
    if PATHS.installed or PATHS.work_session is not None or PATHS.guest:
        raise DesktopError(_CHANGED)
    _console()
    try:
        if _read(_SERVICE, "ElementName") == "NowTime Workspace":
            return
    except OSError:
        pass
    raise DesktopError("请先在已有 Hyper-V 宿主检查 NowTime 工作服务注册，详见双工作环境说明。")


def guest_console(child):
    """来宾目录和命令行只作一致性检查，另查系统 KVP 和实时连接。"""
    if (not PATHS.guest or PATHS.installed or sys.argv[1:] != ["--vm-agent"]
            or type(child) is not int or child != PATHS.work_session or child != _console()):
        raise DesktopError(_CHANGED)
    try:
        return target_id(str(UUID(_read(_GUEST, "VirtualMachineId"))))
    except (ValueError, OSError, DesktopError):
        raise DesktopError("请在 Hyper-V 来宾的基本会话内运行，并检查数据交换集成服务。") from None


def _address(vm):
    """按 SOCKADDR_HV 内存布局生成固定服务的 Windows GUID 地址。"""
    return _ADDR.pack(_AF, 0, vm.bytes_le, SERVICE.bytes_le)


def _verify_remote(raw, expected):
    """服务由监听端绑定，来宾的源端口可变，VMId 必须精确一致。"""
    if len(raw) != _ADDR.size or raw[:20] != _address(expected)[:20]:
        raise DesktopError(_CHANGED)


def _native(name, sock, buffer, length):
    """仅补足 Python 在 Windows 上缺少的 Hyper-V 地址编解码。"""
    ws = c.WinDLL("ws2_32")
    call = getattr(ws, name)
    accepting = name == "accept"
    call.argtypes = (c.c_size_t, c.c_void_p, c.POINTER(c.c_int) if accepting else c.c_int)
    call.restype = c.c_size_t if accepting else c.c_int
    result = call(sock.fileno(), buffer, length)
    if result == (c.c_size_t(-1).value if accepting else -1):
        raise c.WinError(ws.WSAGetLastError())
    return result


def _socket(fd=None):
    """全程非阻塞，保留停止入口，不允许退回 IP 套接字。"""
    sock = socket.socket(_AF, socket.SOCK_STREAM, _RAW, fileno=fd)
    try:
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise


def _wait(sock, stop, deadline, writing=False):
    """配对等待有界，用户撤销优先于系统就绪。"""
    while not stop.is_set() and monotonic() < deadline:
        r, w, err = select.select([] if writing else [sock], [sock] if writing else [], [sock], .08)
        if err:
            raise DesktopError(_CHANGED)
        if (r or w) and not stop.is_set() and monotonic() < deadline:
            return
    raise DesktopError(_TIMEOUT)


class _Stream:
    """内核连接建立后不允许更换对端。后续每次读写重查控制台归属。"""

    def __init__(self, sock, check):
        """持有一条连接和固定角色。"""
        self.socket = sock
        self._verify = check
        self._pending = bytearray()
        self.send, self.close = sock.send, sock.close

    def recv(self, count):
        """协议先消费断线检查暂存的字节。"""
        if self._pending:
            data = bytes(self._pending[:count])
            del self._pending[:count]
            return data
        return self.socket.recv(count)

    def check(self):
        """清空当前可读段再判断是否断开，防止末尾残留心跳掩盖 EOF。"""
        self._verify()
        while True:
            try:
                data = self.socket.recv(65536)
            except BlockingIOError:
                return
            if not data or len(self._pending) + len(data) > 2**21:
                raise DesktopError(_CHANGED)
            self._pending.extend(data)


def _accept(expected, stop):
    """只等待一个目标来宾，未获选的来宾取不到配对挑战。"""
    deadline = monotonic() + 120
    with _socket() as listener:
        _native("bind", listener, _address(CHILDREN), _ADDR.size)
        listener.listen(2)
        while True:
            _wait(listener, stop, deadline)
            raw, length = c.create_string_buffer(_ADDR.size), c.c_int(_ADDR.size)
            fd = _native("accept", listener, raw, c.byref(length))
            try:
                _verify_remote(raw.raw if length.value == _ADDR.size else b"", expected)
            except DesktopError:
                socket.close(fd)
                continue
            return _Stream(_socket(fd), host_ready)


def _connect(stop, guest, session):
    """来宾只向直属宿主发起连接，不能选择主机地址或其它服务。"""
    def check():
        """重查来宾身份，防止切换控制台后沿用配对。"""
        if guest_console(session) != guest:
            raise DesktopError(_CHANGED)

    sock = _socket()
    try:
        try:
            _native("connect", sock, _address(PARENT), _ADDR.size)
        except OSError as exc:
            if exc.winerror not in (10035, 10036, 10037):
                raise
            _wait(sock, stop, monotonic() + 10, True)
            if sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                raise DesktopError(_CHANGED)
        return _Stream(sock, check)
    except Exception:
        sock.close()
        raise


def accept(code, vmid, stop):
    """主控只接受已选 VMId，并用一次性配对码证明两端身份。"""
    host_ready()
    if target_id(str(vmid)) != vmid or stop.is_set():
        raise DesktopError(_CHANGED)
    try:
        stream = _accept(vmid, stop)
        try:
            return _pair(stream, code, True, stop)
        except Exception:
            stream.close()
            raise
    except OSError:
        raise DesktopError("无法打开 Hyper-V 本地工作通道，请检查服务注册和虚拟机状态。") from None


class _Guest:
    """成功配对的工作端唯一持有输入许可，停止或断开后立即失效。"""

    def __init__(self, link, vmid, session, stop):
        """禁止同一工作端重叠授权。"""
        global _live
        self.link, self.vmid, self.session, self.stop = link, vmid, session, stop
        self.send, self.receive = link.send, link.receive
        with _lock:
            if _live is not None or stop.is_set():
                raise DesktopError(_CHANGED)
            _live = self

    def check(self):
        """校验活动连接。"""
        with _lock:
            if _live is not self:
                raise DesktopError(_CHANGED)
        assert_guest(self.session)

    def close(self):
        """先撤销授权再释放连接。"""
        global _live
        with _lock:
            if _live is self:
                _live = None
        self.link.close()


def assert_guest(child):
    """工作端每次执行前必须同时满足本机角色、宿主证明和可用的连接。"""
    with _lock:
        bound = _live
    if (bound is None or child != bound.session or bound.stop.is_set()
            or guest_console(child) != bound.vmid):
        raise DesktopError(_CHANGED)
    bound.link.check()
    with _lock:
        if bound is not _live or bound.stop.is_set():
            raise DesktopError(_CHANGED)


def connect(code, stop):
    """来宾启动时不具备操作权限，成功配对才发布连接。"""
    session = PATHS.work_session
    guest = guest_console(session)
    if stop.is_set():
        raise DesktopError(_CHANGED)
    try:
        stream = _connect(stop, guest, session)
        try:
            link = _pair(stream, code, False, stop)
            try:
                return _Guest(link, guest, session, stop)
            except Exception:
                link.close()
                raise
        except Exception:
            stream.close()
            raise
    except OSError:
        raise DesktopError("无法连接直属宿主，请先在主桌面开始配对。") from None
