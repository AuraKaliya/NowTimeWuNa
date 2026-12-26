"""主桌面的两条控制通道。查看器只管理显示，工作进程只接受任务协议。"""

from collections import deque
import msvcrt
import re
import subprocess
from queue import Empty
from time import monotonic, sleep

import pywintypes
import win32pipe
import winerror

from nowtime.application.workspace import HEARTBEAT, TIMEOUT, require
from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS, ROOT


_DISPLAY = {"show": "visible", "watch": "visible", "hide": "hidden", "setup": "setup"}
_VIEWER_ERROR = "无法确认工作桌面查看器状态，请核对本机子会话及连接。"
_LINK_ERROR = "工作桌面联系中断，请先查看现场，核对后再配对。"


def _viewer_path():
    """开发入口仅运行本工程构建的查看器。安装版不得从用户缓存寻找程序。"""
    path = ROOT / "build" / "NowTimeWorkspace.exe"
    if (PATHS.installed or PATHS.work_session is not None or not path.is_file()
            or path.resolve(strict=True) != path):
        raise DesktopError("当前环境没有可用的工作桌面查看器，请核对开发构建。")
    return path


def _read(process):
    """只读匿名管道中已有的字节。查看器无响应时仍可请求关闭并检查期限。"""
    handle = msvcrt.get_osfhandle(process.stdout.fileno())
    try:
        _, size, _ = win32pipe.PeekNamedPipe(handle, 0)
    except pywintypes.error as exc:
        if exc.winerror == winerror.ERROR_BROKEN_PIPE:
            return b""
        raise
    return process.stdout.read(min(size, 64)) if size else None


def _command(commands):
    """单次只消费一项，避免积压命令饿死停止和心跳。"""
    try:
        return commands.get_nowait()
    except Empty:
        return None


def disconnect_reason(state):
    """仅接收查看器的规范十进制断开码。异常文字和其他字段不得进入界面。"""
    match = re.fullmatch(r"disconnected ([1-9][0-9]{0,4})", state)
    if match and (reason := int(match[1])) <= 65535:
        return reason


def _control(process, commands, stop, emit):
    """界面复核心跳、命令回执和半条状态各自限时，三者不能互相续期。"""
    from ctypes import WinDLL, c_ulonglong

    ticks = WinDLL("kernel32").GetTickCount64
    ticks.restype = c_ulonglong
    closing = False
    sequence = 0
    hello = last = expected = partial = None
    deadline = monotonic() + 35  # 控件自身登录时限 30 秒，另留进程启动时间。
    buffer = b""

    def check():
        """同一电脑共用开机时钟。暂停后先判定原租约，积压的回执不能复活查看器。"""
        now = monotonic()
        stamp = ticks()
        if (deadline is not None and now >= deadline or partial is not None and now >= partial
                or last is not None and not last <= stamp < last + TIMEOUT * 1000):
            raise DesktopError("工作桌面查看器未及时响应，无法核实当前状态。")
        return stamp

    while True:
        check()
        if not closing:
            command = "close" if stop.is_set() else None
            if command is None and not expected:
                command = _command(commands)
            if command is not None:
                if command == "close":
                    closing = True
                    deadline = monotonic() + 4
                elif sequence and type(command) is str and command in _DISPLAY:
                    expected = _DISPLAY[command]
                    deadline = monotonic() + TIMEOUT
                else:
                    raise DesktopError(_VIEWER_ERROR)
                line = (command + "\n").encode("ascii")
                if process.stdin.write(line) != len(line):
                    raise DesktopError(_VIEWER_ERROR)

        block = _read(process)
        check()
        if block is None:
            if process.poll() is not None and not closing:
                raise DesktopError(_VIEWER_ERROR)
            sleep(.04)
            continue
        if not block:
            raise DesktopError(_VIEWER_ERROR)
        buffer += block
        while b"\n" in buffer:
            now = check()
            partial = None
            line, _, buffer = buffer.partition(b"\n")
            state = line.removesuffix(b"\r").decode("ascii")
            if (hello is None and not closing
                    and (state == "disabled" or disconnect_reason(state) is not None)):
                if buffer or process.wait(timeout=2) != 1 or _read(process) != b"" or stop.is_set():
                    raise DesktopError(_VIEWER_ERROR)
                return state
            if state == "closed":
                # 控件确认断开、进程退出成功和管道排空缺一不可。
                if not closing or buffer or process.wait(timeout=2) != 0 or _read(process) != b"":
                    raise DesktopError(_VIEWER_ERROR)
                return
            if hello is None and re.fullmatch(r"ready [1-9][0-9]{0,9}", state) and int(state[6:]) < 0xFFFFFFFF:
                # 首次核实后才通知界面，避免唤醒时先发布排队的旧 ready。
                hello = state
                deadline = min(deadline, monotonic() + TIMEOUT)
                continue
            pulse = re.fullmatch(r"pulse ([1-9][0-9]{0,9}) (0|[1-9][0-9]{0,19})", state)
            if pulse:
                number, sampled = map(int, pulse.groups())
                if (hello is None or number != sequence + 1 or number > 0xFFFFFFFF
                        or last is not None and sampled <= last or not 0 <= now - sampled < TIMEOUT * 1000):
                    raise DesktopError(_VIEWER_ERROR)
                sequence, last = number, sampled
                if sequence > 1:
                    continue
                state = hello
            elif sequence and (state == expected or state == "busy" and expected == "setup"):
                expected = None
            elif not sequence or state != "hidden":
                raise DesktopError(_VIEWER_ERROR)
            if not closing and not stop.is_set():
                if expected is None:
                    deadline = None
                emit(state)
        if len(buffer) > (38 if buffer.startswith(b"pulse ") else 32):
            raise DesktopError(_VIEWER_ERROR)
        if buffer and partial is None:
            partial = monotonic() + TIMEOUT


def run_viewer(commands, stop, emit, *, recover=False):
    """仅拥有本次启动的查看器。异常时回收它，绝不注销会话或关闭工作应用。"""
    if stop.is_set():
        emit("closed")
        return
    try:
        mode = "--recover" if recover else "--managed"
        process = subprocess.Popen([str(_viewer_path()), mode], cwd=str(ROOT), bufsize=0,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            final = _control(process, commands, stop, emit)
        except BaseException:
            # 先令后续续租失效，回收子进程可能还需要数秒。
            stop.set()
            raise
        finally:
            try:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
            finally:
                process.stdin.close()
                process.stdout.close()
    except (OSError, ValueError, subprocess.SubprocessError, pywintypes.error):
        raise DesktopError(_VIEWER_ERROR) from None
    emit(final or "closed")


def serve_parent(link, stop, commands, emit, alive):
    """主控和查看器均存活才续约。业务回执交给 Dispatch，不代替对心跳的应答。"""
    pending = deque()
    pulse = 0
    next_ping = monotonic()
    until = next_ping + TIMEOUT
    releasing = False

    def check():
        """挂起后禁止补发过期心跳，迟到的应答也不能恢复租约。"""
        active = alive()
        now = monotonic()
        if stop.is_set() or not active or now >= until or (pending and now >= pending[0][1]):
            raise DesktopError(_LINK_ERROR)
        return now

    try:
        while not stop.is_set():
            now = check()
            if not releasing and now >= next_ping:
                pulse += 1
                pending.append((pulse, now + TIMEOUT))
                next_ping = now + HEARTBEAT
                until = now + TIMEOUT
                link.send({"op": "ping", "n": pulse})
            if not releasing and not stop.is_set():
                command = _command(commands)
                if command is not None:
                    require(type(command) is dict and command.get("op") in ("arm", "run", "start", "stop", "release"))
                    check()
                    if command["op"] == "start":
                        def valid(number=command["id"]):
                            """取出队列后可能仍在等待 WTS 或管道容量。每次写入前以当前许可为准。"""
                            check()
                            return number > getattr(commands, "cancelled", 0)
                        if not valid() or not link.send(command, valid=valid):
                            continue
                    else:
                        link.send(command)
                    releasing = command["op"] == "release"
            data = link.receive(.05)
            if stop.is_set():
                return
            check()
            if data is None:
                continue
            require(type(data) is dict)
            if data.get("op") == "alive":
                require(set(data) == {"op", "n"} and type(data["n"]) is int
                        and pending and data["n"] == pending[0][0])
                pending.popleft()
            else:
                if data.get("op") == "released":
                    require(releasing and data == {"op": "released"} and not pending)
                    emit(data)
                    return
                emit(data)
    except (DesktopError, OSError):
        if not stop.is_set():
            raise
