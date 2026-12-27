"""自建 Qt 离屏宿主的异步原生工具调度。进程只预演，绝不向原件写入。"""

from collections import Counter, deque
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from time import perf_counter

from PySide6.QtCore import QObject, QPoint, QProcess, QProcessEnvironment, QThread, QTimer, Qt, Signal, qVersion
from PySide6.QtWidgets import QApplication, QCommonStyle, QSlider, QStyle, QStyleOptionSlider
from shiboken6 import isValid

from .handle_context import _point
from .tool_process import _ENV, _LIMIT, _ROOT, _STYLES, _TOOLS, _describe, fits


# Windows 的 venv 转发器会常驻为额外一层。直接使用相同的基础解释器及本项目包路径。
_LIB = ("Lib/site-packages" if os.name == "nt" else
        f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
_BOOT = ("import os,runpy,sys;sys.path[:0]=[os.getcwd(),os.path.abspath('build/venv/" + _LIB + "')];"
         "runpy.run_module('tools.pointer_lab.tool_process',run_name='__main__')")


@dataclass
class _Job:
    """一张票独占一笔手势。模板控件与实际目标数值可分离。"""

    tool: object
    signature: tuple
    callback: object
    own_value: bool
    compact: bool
    ticket: object = field(default_factory=object)
    queue: deque = field(default_factory=deque)
    links: list = field(default_factory=list)
    ending: bool = False


def _signature(w, own):
    """固定入口的精确控件、可见范围和配置。显式给出另一对象值时不锁住主端数值。"""
    app = QApplication.instance()
    if (type(w) not in _TOOLS or not isValid(w) or not w.isVisible() or not w.isEnabled()
            or not w.hasTracking() or not fits(w) or w.style() is not app.style()
            or type(w.style()) is not QCommonStyle or app.styleSheet() or w.styleSheet()):
        return None
    root = w.window()
    if (app.focusWindow() is not root.windowHandle() or app.allWindows() != [root.windowHandle()]
            or w.style().name() not in _STYLES or w.devicePixelRatioF() != app.primaryScreen().devicePixelRatio()):
        return None
    spec = _describe(w)
    if not own:
        spec[4] = None
    return (root, w.parentWidget(), w.mapTo(root, QPoint()), w.style(), w.style().name(),
            w.devicePixelRatioF(), spec)


def _handle(w, start, p):
    """只有调用方主动声明可丢中间点的普通滑块手柄才允许合并。"""
    if type(w) is not QSlider:
        return False
    opt = QStyleOptionSlider()
    w.initStyleOption(opt)
    opt.sliderPosition = opt.sliderValue = start
    return w.style().hitTestComplexControl(QStyle.CC_Slider, opt, p, w) == QStyle.SC_SliderHandle


class AsyncTool(QObject):
    """同一应用在 GUI 线程共享一个调度对象。所有回调均由主线程交付。"""

    stopped = Signal()

    def __init__(self, *, idle_ms=3000, timeout_ms=1500, startup_ms=6000, lease_ms=30000, max_pending=256):
        app = QApplication.instance()
        if (type(app) is not QApplication or app.thread() != QThread.currentThread()
                or app.platformName() != "offscreen" or any(os.environ.get(k) != v for k, v in _ENV.items())):
            raise RuntimeError("只允许专用软件离屏主线程")
        if any(type(v) is not int or not 1 <= v <= 600000 for v in
               (idle_ms, timeout_ms, startup_ms, lease_ms, max_pending)):
            raise ValueError("调度参数超出范围")
        if getattr(app, "_tool_pool", None) is not None:
            raise RuntimeError("当前应用已有调度器，请共享该对象")
        super().__init__(app)
        app._tool_pool = self
        self._app = app
        self._job = self._proc = self._remote = self._wire = None
        self._stage = "offline"
        self._closing = self._done = False
        self._notices = deque()
        self._maximum = max_pending
        self._timeout, self._startup = timeout_ms, startup_ms
        self.stats = Counter()
        self._pump_timer = self._timer(0, self._pump)
        self._clock = self._timer(timeout_ms, self._expired)
        self._idle = self._timer(idle_ms, self._retire)
        self._lease = self._timer(lease_ms, self._abandoned)
        self._quit_link = app.aboutToQuit.connect(self._quit)

    @classmethod
    def shared(cls):
        """向本应用的不同调用方返回同一个池。"""
        return getattr(QApplication.instance(), "_tool_pool", None) or cls()

    def _timer(self, interval, callback):
        """只安排一次主线程回调，不启动嵌套事件循环。"""
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.PreciseTimer)
        timer.setInterval(interval)
        timer.timeout.connect(callback)
        return timer

    @property
    def pid(self):
        """仅用于核实本次工作进程的存续。"""
        return int(self._proc.processId()) if self._proc is not None else 0

    def active(self, ticket):
        """即使释放帧已送出，收到有效结果之前也允许本票取消。"""
        return self.thread() == QThread.currentThread() and self._job is not None and ticket is self._job.ticket

    def start(self, tool, point, on_result, *, initial=None, coalesce=False, preempt=False):
        """仅登记手势。成功返回票据，首个结果另由 on_result(ticket, event, value) 送达。"""
        if (self.thread() != QThread.currentThread() or self._closing or not callable(on_result)
                or type(preempt) is not bool or type(coalesce) is not bool or (self._job and not preempt)
                or len(self._notices) >= self._maximum):
            return None
        signature = _signature(tool, initial is None)
        p = _point(point)
        if not signature or p is None or not tool.rect().contains(p):
            return None
        root = tool.window()
        target = root.childAt(tool.mapTo(root, p))
        if (target or root) is not tool:
            return None
        spec = _describe(tool)
        if initial is not None:
            if type(initial) is not int or not tool.minimum() <= initial <= tool.maximum():
                return None
            spec[4] = initial
        if self._job:
            self._end("preempted")
        self._idle.stop()
        job = _Job(tool, signature, on_result, initial is None, coalesce and _handle(tool, spec[4], p))
        self._job = job
        job.queue.append(("down", [spec, p.toTuple()]))
        signals = [tool.destroyed, tool.rangeChanged]
        if job.own_value:
            signals.append(tool.valueChanged)
        job.links = [s.connect(self._stale) for s in signals]
        self._pump_timer.start()
        return job.ticket

    def _stale(self, *_):
        """接管优先于私有结果。"""
        if self._job:
            self._end("stale")

    def _queue(self, ticket, event, point=None):
        """按票排队。只替换末尾尚未送出的连续移动，不跨采样与松手。"""
        if not self.active(ticket) or self._job.ending:
            return False
        job = self._job
        payload = None
        if event != "sample":
            p = _point(point)
            if (p is None or not isValid(job.tool)
                    or not job.tool.rect().adjusted(-63, -63, 63, 63).contains(p)):
                self._end("stale")
                return False
            payload = p.toTuple()
        if event == "move" and job.compact and job.queue and job.queue[-1][0] == "move":
            job.queue.pop()
            self.stats["merged"] += 1
        if len(job.queue) >= self._maximum:
            self._end("overflow")
            return False
        job.queue.append((event, payload))
        job.ending = event == "up"
        self.stats["peak"] = max(self.stats["peak"], len(job.queue))
        self._lease.stop()
        self._pump_timer.start()
        return True

    def move(self, ticket, point):
        """受理一个局部移动。"""
        return self._queue(ticket, "move", point)

    def sample(self, ticket):
        """读取当前原生工具的值，包括自动重复产生的变化。"""
        return self._queue(ticket, "sample")

    def finish(self, ticket, point):
        """受理释放帧。仅 up 回调中的值可交由宿主进一步核验。"""
        return self._queue(ticket, "up", point)

    def cancel(self, ticket):
        """同步撤销本路资格，异步清退已发出的请求。"""
        if not self.active(ticket):
            return False
        self._end("cancelled")
        return True

    def _end(self, event):
        """当前票立即过期，保留终止通知，丢弃未发帧。"""
        job, self._job = self._job, None
        self._lease.stop()
        for link in job.links:
            if link:
                QObject.disconnect(link)
        if event != "up":
            self._notices.append((job.callback, job.ticket, event))
        self._pump_timer.start()

    def _abandoned(self):
        """调用方长期不再驱动或采样时，不让隐藏按住无限持续。"""
        if self._job:
            self._end("timeout")

    def _notify(self, callback, ticket, event, value):
        """业务回调失败后仅放弃对应的未完成票，不能中断清退或触及其它调用方。"""
        try:
            callback(ticket, event, value)
        except Exception:
            self.stats["callback_errors"] += 1
            if self.active(ticket):
                self._end("lost")

    def _pump(self):
        """始终只有一条在途消息。先结清旧手势，再让出进程。"""
        notices, self._notices = self._notices, deque()
        for callback, ticket, event in notices:
            self._notify(callback, ticket, event, None)
        if self._stage in ("starting", "retiring") or self._wire:
            return
        job = self._job
        if self._remote is not None and (not job or self._remote is not job.ticket):
            self._send(self._remote, "cancel", None)
        elif self._closing:
            if self._proc is not None:
                self._retire()
            elif not self._done:
                self._done = True
                self._app._tool_pool = None
                QObject.disconnect(self._quit_link)
                self.setParent(None)
                self.stopped.emit()
        elif job:
            if _signature(job.tool, job.own_value) != job.signature:
                self._end("stale")
            elif self._proc is None:
                self._spawn()
            elif self._identity != job.signature[4:6]:
                self._retire()
            elif job.queue:
                method, payload = job.queue.popleft()
                if method == "down":
                    self._remote = job.ticket
                self._send(job.ticket, method, payload)
            elif not self._lease.isActive():
                self._lease.start()
        elif self._proc is not None and not self._idle.isActive():
            self._idle.start()

    def _spawn(self):
        """只启动固定模块，使用最小环境、专用匿名管道和无控制台解释器。"""
        program = Path(sys._base_executable)
        if os.name == "nt":
            program = program.with_name("pythonw.exe")
        if not program.is_file():
            self._end("lost")
            return
        self._identity = self._job.signature[4:6]
        self._serial, self._buffer = 0, b""
        self._stage = "starting"
        p = self._proc = QProcess(self)
        env = QProcessEnvironment()
        for k in ("SystemRoot", "WINDIR", "PATH", "COMSPEC"):
            if k in os.environ:
                env.insert(k, os.environ[k])
        for k, v in dict(_ENV, TEMP=str(_ROOT / "build/tmp"), TMP=str(_ROOT / "build/tmp"),
                         QT_SCALE_FACTOR=str(self._identity[1])).items():
            env.insert(k, v)
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(str(_ROOT))
        p.readyReadStandardOutput.connect(self._receive)
        p.readyReadStandardError.connect(p.readAllStandardError)
        p.started.connect(self._hello)
        p.finished.connect(self._exited)
        p.errorOccurred.connect(self._error)
        self._clock.start(self._startup)
        self.stats["starts"] += 1
        p.start(str(program), ["-I", "-S", "-B", "-X", "utf8", "-c", _BOOT])

    def _hello(self):
        """等待进程真正启动后握手。"""
        if self.sender() is self._proc and self._stage == "starting":
            self._send(None, "hello", self._identity[0])

    def _send(self, ticket, method, payload):
        """QProcess 仅排队写入，不在 GUI 线程等待管道或启动完成。"""
        self._serial += 1
        packet = json.dumps([self._serial, method, payload], allow_nan=False).encode("ascii") + b"\n"
        limit = self._startup if method == "hello" else self._timeout
        self._wire = (ticket, method, perf_counter() + limit / 1000)
        self._clock.start(limit)
        self.stats[method] += 1
        if len(packet) > _LIMIT or self._proc.write(packet) != len(packet):
            self._fail("lost")

    def _receive(self):
        """先核实进程、请求序号、期限和操作票，随后复核当前控件。"""
        if self.sender() is not self._proc or self._stage == "retiring":
            return
        self._buffer += bytes(self._proc.readAllStandardOutput())
        if not self._wire or len(self._buffer) > _LIMIT:
            return self._fail("lost")
        if not self._buffer.endswith(b"\n"):
            return
        ticket, method, deadline = self._wire
        if perf_counter() >= deadline:
            return self._fail("timeout")
        try:
            serial, value = json.loads(self._buffer)
        except (ValueError, TypeError):
            return self._fail("lost")
        if type(serial) is not int or serial != self._serial:
            return self._fail("lost")
        if method == "hello":
            if value != [qVersion(), *self._identity]:
                return self._fail("lost")
            self._stage = "ready"
        elif type(value) is not int:
            return self._fail("lost")
        self._clock.stop()
        self._wire, self._buffer = None, b""
        if method in ("cancel", "up"):
            self._remote = None
        self._pump_timer.start()
        if method in ("hello", "cancel"):
            return
        if not self.active(ticket):
            self.stats["late"] += 1
            return
        job = self._job
        if (_signature(job.tool, job.own_value) != job.signature
                or not job.tool.minimum() <= value <= job.tool.maximum()):
            return self._end("stale")
        if method == "up":
            self._end("up")
        self._notify(job.callback, ticket, method, value)

    def _expired(self):
        """未在期限内获得可核验答复，结束本次进程，不重发。"""
        if self._stage == "retiring":
            if self._proc:
                self._proc.kill()
        else:
            self._fail("timeout")

    def _error(self, error):
        """启动失败可能没有 finished 通知，其余错误按退出事件统一回收。"""
        if self.sender() is not self._proc or self._stage == "retiring":
            return
        self._fail("lost")
        if error == QProcess.FailedToStart:
            self._exited()

    def _fail(self, event):
        """旧请求失联不株连尚未发出的新票，原进程永不复用。"""
        self.stats[event] += 1
        if self._job and (not self._wire or self._wire[0] is None or self.active(self._wire[0])):
            self._end(event)
        self._retire(force=True)

    def _retire(self, force=False):
        """先关写端，必要时只终止本调度器创建的工作进程。"""
        if not self._proc or self._stage == "retiring":
            return
        self._stage = "retiring"
        self._wire = self._remote = None
        self._clock.start(500)
        if force:
            self._proc.kill()
        else:
            self._proc.closeWriteChannel()

    def _exited(self, *_):
        """等待真实退出后才允许再次启动，避免冷重启短暂重叠。"""
        if self.sender() is not self._proc:
            return
        if self._stage != "retiring" and self._job:
            self._end("lost")
        self._clock.stop()
        self.stats["exits"] += 1
        self._proc.deleteLater()
        self._proc = self._wire = self._remote = None
        self._stage = "offline"
        self._pump_timer.start()

    def close(self):
        """不等待地终止调度，stopped 信号表示已实际退出。"""
        if self.thread() != QThread.currentThread() or self._closing:
            return
        self._closing = True
        self._idle.stop()
        if self._job:
            self._end("cancelled")
        self._pump_timer.start()

    def _quit(self):
        """应用退出时不会再有常规计时，主动终止仍属于本应用的工作进程。"""
        if self._proc:
            self._proc.kill()
