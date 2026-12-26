"""独立工作端的单窗采集授权。普通桌面没有这条额外取景路径。"""

import os
import struct
import subprocess
import sys
from hashlib import file_digest
from threading import Event, Lock
from time import monotonic

from PIL import Image

from nowtime.core.observation import DesktopError, FrameMoved
from nowtime.paths import PATHS, ROOT


_lock = Lock()
_active = None
_INVALID = "独立窗口采集许可已变化，已停止取景。"
_BAD = "工作窗口采集程序异常，未使用其它来源。请检查开发构建。"
_RETRY = "工作窗口画面正在更新，请重新取景。"
_REQUEST = struct.Struct("<4sIIIQQ4iII16s")
_PRINT, _GRAPHICS = 0, 1
_LIMIT = 1.35


def _agent():
    """来源由工作端入口和实际环境共同确定，单独使用命令行参数不构成授权。"""
    args = sys.argv[1:]
    guest = getattr(PATHS, "guest", False)
    if not guest and "--workspace-agent" not in args and "--vm-agent" not in args:
        return False
    if args != (["--vm-agent"] if guest else ["--workspace-agent"]):
        raise DesktopError(_INVALID)
    return True


def _helper():
    """仅运行当前工作树上编译、自测后登记的程序。构建中断、文件变化均须重新验证。"""
    path = ROOT / "build" / "NowTimeCapture.exe"
    mark = path.with_suffix(".sha256")
    source = ROOT / "tools" / "capture" / "Capture.cpp"
    files = (path, source, source.with_suffix(".ps1"))
    try:
        if PATHS.installed or any(not p.is_file() or p.resolve(strict=True) != p for p in (*files, mark)):
            return None
        if mark.stat().st_size != 194:
            return None
        digests = []
        for file in files:
            with file.open("rb") as stream:
                digests.append(file_digest(stream, "sha256").hexdigest())
        if mark.read_bytes() == " ".join(digests).encode("ascii"):
            return path
    except (OSError, RuntimeError):
        return None
    return None


def available():
    """仅检查构建文件及自测标记，不启动进程、查询桌面或获取取景权。"""
    return _helper() is not None


def _read(path, request, deadline, valid):
    """短时等待单次取景，保留取消能力。回收辅助进程后才可重试另一种单窗来源。"""
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    valid()
    if path != _helper():
        raise DesktopError(_BAD)
    with subprocess.Popen([str(path)], cwd=path.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                valid()
                left = deadline - monotonic()
                if left <= 0:
                    return None
                try:
                    raw, _ = proc.communicate(request, timeout=min(left, .04))
                    break
                except subprocess.TimeoutExpired:
                    # 输入在第一次调用已关闭。后续只等同一进程的同一帧。
                    request = None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=.25)
        if monotonic() >= deadline:
            return None
        if proc.returncode == 3 and not raw:
            return None
        if proc.returncode == 4 and not raw:
            raise FrameMoved(_RETRY)
        if proc.returncode:
            raise DesktopError(_BAD)
        return raw


class _Capture:
    """限定同一执行期，同一授权窗口；断开、交还和新指令不得复用旧许可。"""

    def __init__(self, binding):
        self.binding = binding
        self.closed = Event()
        self.serial = Lock()
        self.mode = _PRINT
        self.agent = os.getpid()
        self.guest = getattr(PATHS, "guest", False)
        self.vmid = None if self.guest else bytes(16)
        self.helper = _helper()
        if self.helper is None:
            raise DesktopError("工作端视觉采集组件尚未通过自测，请先运行 tools/capture/Capture.ps1。")

    def valid(self):
        """许可随任务结束或配对心跳失效立即回收，采集中的图像不再发布。"""
        if (self.closed.is_set() or self.binding.permit.is_set() or not _agent()
                or self.agent != os.getpid() or self.guest != getattr(PATHS, "guest", False)):
            raise DesktopError(_INVALID)

    def check(self, hwnd, rect):
        """取景前后重新核对已授权窗口、应用实例、真实配对和坐标。"""
        from nowtime.adapters.windows import input_focus, window

        self.valid()
        b = self.binding
        if (hwnd != b.source.hwnd or not b.source.vision or b.source is not b.options.source
                or b.child != PATHS.work_session):
            raise DesktopError(_INVALID)
        # 观察线程也会撞上手势中段。舍弃过渡帧，不替输入线程认领鼠标捕获。
        if input_focus.current().capture:
            raise FrameMoved(_RETRY)
        # 包含宿主连接及本轮租约。来宾标识需与辅助进程独立读取的系统 KVP 完全一致。
        b.check_observation()
        if self.guest:
            from nowtime.adapters.windows import workspace_vm

            vmid = workspace_vm.guest_console(b.child).bytes_le
            if not any(vmid) or self.vmid not in (None, vmid):
                raise DesktopError(_INVALID)
            self.vmid = vmid
        if window._rect(hwnd) != rect:
            raise FrameMoved(_RETRY)
        self.valid()

    def sample(self, hwnd, rect):
        """同一授权内串行取景，必要时从单窗打印转向同窗 WGC，成功后固定到该来源。"""
        self.valid()
        end = monotonic() + _LIMIT
        if not self.serial.acquire(timeout=_LIMIT):
            raise FrameMoved(_RETRY)
        try:
            self.check(hwnd, rect)
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            if not (8 <= width <= 16384 and 8 <= height <= 16384 and width * height <= 32_000_000):
                raise DesktopError("工作窗口尺寸无法安全采集。")
            for mode in range(self.mode, _GRAPHICS + 1):
                if monotonic() >= end:
                    raise FrameMoved(_RETRY)
                b = self.binding
                request = _REQUEST.pack(b"NTW2", b.child, b.source.pid, mode, hwnd, b.owner[0], *rect,
                                        self.agent, self.guest, self.vmid)
                limit = min(end, monotonic() + .45) if mode == _PRINT else end
                raw = _read(self.helper, request, limit, self.valid)
                self.check(hwnd, rect)
                if raw is None:
                    continue
                if len(raw) != width * height * 4:
                    raise DesktopError(_BAD)
                image = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
                del raw
                # 打印失败时可能只有单色底图。另取一帧，允许 WGC 得到合法的纯色画布。
                if mode == _PRINT and all(lo == hi for lo, hi in image.getextrema()):
                    continue
                if mode == _GRAPHICS and not image.getbbox():
                    raise DesktopError("工作窗口仅返回黑帧，无法确认画面是否可用。")
                self.mode = mode
                if monotonic() >= end:
                    raise FrameMoved(_RETRY)
                self.valid()
                return image
            raise DesktopError("未能取得工作窗口的有效画面，已停止操作。")
        finally:
            self.serial.release()

    def close(self):
        """不在控制线程等待采集。取景线程负责回收自己的子进程及管道。"""
        global _active
        self.closed.set()
        with _lock:
            if _active is self:
                _active = None


def authorize(binding):
    """只登记正式工作端的视觉权限。首次读图前另查实际配对、会话和窗口。"""
    global _active
    if not _agent():
        return None
    from nowtime.adapters.windows.workspace_input import Binding

    if (PATHS.installed or PATHS.work_session is None or type(binding) is not Binding
            or not binding.foreground or binding.child != PATHS.work_session):
        raise DesktopError(_INVALID)
    with _lock:
        if _active is not None:
            raise DesktopError(_INVALID)
        _active = _Capture(binding)
        return _active


def pixels(hwnd, rect, legacy):
    """普通窗口沿用原采集。工作端未获许可、断开或失败时不得借用其它窗口或整屏。"""
    with _lock:
        active = _active
    if not _agent() and active is None:
        return legacy(hwnd, rect)
    if active is None:
        raise DesktopError(_INVALID)
    try:
        return active.sample(hwnd, rect)
    except (OSError, OverflowError, struct.error, subprocess.SubprocessError):
        raise DesktopError(_BAD) from None
