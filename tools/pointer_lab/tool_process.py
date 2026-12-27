"""专用离屏工作进程。在隔离 Qt 事件循环里运行原生手势，只交换有界的工具参数与数值。"""

from enum import Enum
from math import isfinite
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QThread, Qt, Signal, Slot, qVersion
from PySide6.QtGui import QPointingDevice
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from .native_slot import _mouse
from .repeat_context import _TOOLS, settings


_ROOT = Path(__file__).resolve().parents[2]
_ENV = dict(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QSG_RHI_BACKEND="software",
            QML_DISABLE_DISK_CACHE="1")
_CLASSES = {c.__name__: c for c in _TOOLS}
_STYLES = ("fusion", "windows", "windowsvista", "windows11")
_LIMIT = 2048


def _fields(tool):
    """序列化标准工具声明的可复制参数。类名和属性集合都由本地框架确定。"""
    return {name: v.value if isinstance(v, Enum) else v for name, v in settings(tool)}


def fits(tool):
    """启动前核实受试控件尺寸、步长和配置；拒绝超限工具不影响进程下一次使用。"""
    return (min(tool.width(), tool.height()) >= 6 and max(tool.width(), tool.height()) <= 2048
            and -(2**30) <= tool.minimum() < tool.maximum() < 2**30
            and all(isfinite(v) for v in _fields(tool).values()))


def _describe(tool):
    """不传业务字段、应用路径、宿主对象名、指针设备、窗口图像或真实桌面坐标。"""
    return [type(tool).__name__, tool.width(), tool.height(), tool.layoutDirection().value,
            tool.value(), _fields(tool)]


def _read_output(pipe, answers):
    """独立读线程只接收本任务子进程的逐行答复。"""
    for line in iter(pipe.readline, b""):
        answers.put(line)
    answers.put(b"")


class ToolProcess:
    """每个离屏实验按需创建一个工作进程。一次借给一笔手势，退出后无常驻服务。"""

    def __init__(self):
        self._proc = self._reader = self._active = None
        self._serial = 0
        self._answers = queue.Queue()

    def __enter__(self):
        """在工作开始前握手，仅允许相同 Qt、样式和像素比例。"""
        app = QApplication.instance()
        if (self._reader or type(app) is not QApplication or app.thread() != QThread.currentThread()
                or app.platformName() != "offscreen" or any(os.environ.get(k) != v for k, v in _ENV.items())):
            raise RuntimeError("只能从独立的离屏主线程启动")
        self._style, self._scale = app.style().name(), app.primaryScreen().devicePixelRatio()
        if self._style not in _STYLES or not .5 <= self._scale <= 4:
            raise ValueError("未验证的样式或比例")
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH", "COMSPEC") if key in os.environ}
        env.update(_ENV, TEMP=str(_ROOT/"build"/"tmp"), TMP=str(_ROOT/"build"/"tmp"),
                   QT_SCALE_FACTOR=str(self._scale))
        self._proc = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", __name__],
                                      cwd=_ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._reader = threading.Thread(target=_read_output, args=(self._proc.stdout, self._answers), daemon=True)
        self._reader.start()
        if self._send("hello", self._style, timeout=6) != [qVersion(), self._style, self._scale]:
            self.close()
            raise RuntimeError("工具进程校验失败")
        return self

    def _send(self, method, payload=None, *, timeout=1):
        """严格配对一问一答。超时、退出、结果异常一律丢弃本次进程，绝不重发。"""
        if not self._proc:
            return None
        self._serial += 1
        try:
            packet = json.dumps([self._serial, method, payload], allow_nan=False).encode("ascii")+b"\n"
            if len(packet) > _LIMIT:
                raise ValueError("请求过长")
            self._proc.stdin.write(packet)
            self._proc.stdin.flush()
            n, data = json.loads(self._answers.get(timeout=timeout))
            if n == self._serial and data is not None:
                return data
        except (OSError, ValueError, TypeError, queue.Empty):
            pass
        self.close()
        return None

    def close(self):
        """只关闭本次创建的子进程和匿名管道。"""
        p, self._proc, self._active = self._proc, None, None
        if p:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            self._reader.join()
            p.stdout.close()

    def __exit__(self, *_):
        self.close()

    def start(self, w, point):
        """同一时刻只允许一笔私有手势，后来的请求不能接管。"""
        if (not self._proc or self._active or type(w) not in _TOOLS or not isValid(w) or not fits(w)
                or w.devicePixelRatioF() != self._scale or w.style().name() != self._style):
            return None
        stamp = object()
        self._active = stamp
        value = self._send("down", [_describe(w), list(point.toTuple())])
        if type(value) is not int:
            self._active = None
            return None
        return stamp

    def advance(self, stamp, phase, point=None):
        """旧手势不能读取或改变回收之后的新工具。"""
        if stamp is None or stamp is not self._active or phase not in ("move", "up", "sample", "cancel"):
            return None
        value = self._send(phase, list(point.toTuple()) if point is not None else None)
        if phase in ("up", "cancel") or type(value) is not int:
            self._active = None
        return value if type(value) is int else None


class _Worker(QObject):
    """整个进程只持一个原生空白工具，不装载宿主代码、表单或外部文件。"""

    received = Signal(bytes)

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.root = self.tool = None
        self.sequence = 0
        self.received.connect(self._run, Qt.QueuedConnection)

    def read(self):
        """管道关闭时一并退出；读线程不调用任何 GUI 接口。"""
        while True:
            # 禁止退出时仍持有 stdin 的缓冲锁。每次只有一个未答复的请求。
            line = bytearray()
            while not line.endswith(b"\n") and len(line) <= _LIMIT:
                block = os.read(sys.stdin.fileno(), _LIMIT + 1 - len(line))
                if not block:
                    self.received.emit(b"")
                    return
                line.extend(block)
            self.received.emit(bytes(line))
            if len(line) > _LIMIT:
                return

    def _create(self, spec):
        """只允许标准原生数值控件及当前 Qt 自己声明的那组标量属性。"""
        kind, width, height, direction, value, config = spec
        if (kind not in _CLASSES or direction not in (0, 1) or min(width, height) < 6 or max(width, height) > 2048
                or not all(type(x) is int for x in (width, height, direction, value))
                or not all(type(x) in (int, float, bool) for x in config.values())):
            raise ValueError
        parent = QWidget()
        w = _CLASSES[kind](parent)
        parent.resize(width+128, height+128)
        w.setGeometry(64, 64, width, height)
        w.setLayoutDirection(Qt.LayoutDirection(direction))
        if config.keys() != _fields(w).keys():
            raise ValueError
        for key in _fields(w):
            if not w.setProperty(key, config[key]):
                raise ValueError
        w.setValue(value)
        parent.show()
        # 仅刷新此进程的离屏窗口，不在宿主中启动嵌套事件循环。
        self.app.processEvents()
        if (_describe(w) != spec or self.app.allWindows() != [parent.windowHandle()]
                or w.style().name() != self.app.style().name()):
            raise ValueError
        self.root, self.tool = parent, w

    def _event(self, phase, xy):
        """用户基准与第二路都经过窗口分发。Qt 自行处理隐式移动、命中、释放和计时器。"""
        if not self.tool or len(xy) != 2 or any(type(x) is not int for x in xy):
            raise ValueError
        p = self.tool.mapTo(self.root, QPoint(*xy))
        native = self.root.windowHandle()
        if not self.root.rect().contains(p) or p.isNull() or (phase == "down" and self.root.childAt(p) is not self.tool):
            raise ValueError
        if phase == "down":
            QTest.mousePress(native, Qt.LeftButton, Qt.NoModifier, p)
        elif phase == "move":
            QApplication.sendEvent(native, _mouse(native, QPointingDevice.primaryPointingDevice(), phase, p.toTuple()))
        elif phase == "up":
            QTest.mouseRelease(native, Qt.LeftButton, Qt.NoModifier, p)
        else:
            raise ValueError
        if self.app.mouseButtons() != (Qt.NoButton if phase == "up" else Qt.LeftButton):
            raise ValueError

    def _finish(self):
        """取消时私有窗口自行清空按住状态，任何信号与额外移动都留在本进程。"""
        if self.app.mouseButtons():
            QTest.mouseRelease(self.root.windowHandle(), Qt.LeftButton, Qt.NoModifier, self.tool.geometry().center())
        self.root.close()
        self.root.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.root = self.tool = None
        if self.app.allWindows() or self.app.mouseButtons():
            raise RuntimeError

    def _step(self, method, data):
        """只支持握手和单一工具的生命周期。自动重复由这个进程的 Qt 事件循环驱动。"""
        if self.sequence == 1:
            if method != "hello" or data not in _STYLES or not self.app.setStyle(data):
                raise ValueError
            return [qVersion(), self.app.style().name(), self.app.primaryScreen().devicePixelRatio()]
        if method == "down" and self.root is None:
            spec, point = data
            self._create(spec)
            self._event("down", point)
        elif self.tool and method in ("move", "up"):
            self._event(method, data)
        elif not self.tool or method not in ("sample", "cancel"):
            raise ValueError
        value = self.tool.value()
        if method in ("up", "cancel"):
            self._finish()
        return value

    @Slot(bytes)
    def _run(self, line):
        """无法确认的事件序列直接退出，不复用可能残留的计时器。"""
        if not line:
            self.app.quit()
            return
        try:
            seq, method, data = json.loads(line)
            self.sequence += 1
            if seq != self.sequence or len(line) > _LIMIT:
                raise ValueError
            result = self._step(method, data)
            print(json.dumps([seq, result], allow_nan=False), flush=True)
        except (ValueError, RuntimeError, TypeError, KeyError, OverflowError, IndexError):
            print(json.dumps([self.sequence, None]), flush=True)
            self.app.exit(2)


if __name__ == "__main__":
    if QApplication.instance() or any(os.environ.get(k) != v for k, v in _ENV.items()):
        raise RuntimeError("仅限独立离屏环境")
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if app.platformName() != "offscreen":
        raise RuntimeError("平台不符")
    worker = _Worker(app)
    reader = threading.Thread(target=worker.read, daemon=True)
    reader.start()
    sys.exit(app.exec())
