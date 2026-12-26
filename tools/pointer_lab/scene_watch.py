"""仅限自有离屏视口。用 Qt 提供的场景更新区域补查短暂变更，避免附加作品子项。"""

from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QAbstractEventDispatcher, QCoreApplication, QEvent, QThread, QTimer, Qt, SIGNAL
from shiboken6 import isValid

from .handle_host import HandleHost, _geometry


_CHECK = QEvent.Type(QEvent.registerEventType())


@dataclass
class Release:
    """释放已受理与宿主命令已生效分开报告。结果不确定时不允许重发。"""

    token: object
    state: str = "waiting"


@dataclass
class _Replay:
    """一次回放必须重新观察，不继承上次平移手势的现场。"""

    token: object
    original: object
    redo: bool
    geometry: tuple
    projection: object


class _Check(QEvent):
    """只将本次释放凭据交还接入对象，不向视口或宿主队列补发用户输入。"""

    def __init__(self, request):
        super().__init__(_CHECK)
        self.request = request


class SceneWatchHost(HandleHost):
    """在标准图元的原始场景中观察，沿用已有原生句柄与撤销命令。"""

    def __init__(self, view, stack, root, device):
        super().__init__(view, stack, root, device)
        self.release = None
        self.areas = ()
        self.dispatcher = QAbstractEventDispatcher.instance()
        self.armed = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._expired)
        self.scene.changed.connect(self._updated)

    def eventFilter(self, watched, event):
        """场景在静默期间处理队列时，无法依赖后续区域信号证明无变化。"""
        if watched is self.scene and self.drag and watched.signalsBlocked():
            self._stop("silent")
        return super().eventFilter(watched, event)

    def _expired(self):
        """事件队列一直繁忙时放弃本次提交，不强制刷新用户消息。"""
        if self.release and self.release.state == "waiting":
            self._stop("timeout")

    def prepare(self, event):
        """只追踪本坐标根和每个成员的实际区域。组成员之间的空白不代表作品。"""
        if self.thread() != QThread.currentThread() or (self.release and self.release.state == "waiting"):
            return None
        if not isValid(self.scene) or self.scene.signalsBlocked() or not isValid(self.dispatcher):
            return None
        token = super().prepare(event)
        if token:
            self._areas()
        return token

    def _areas(self):
        """重新取每个参与者当前的世界范围，不把历史位置当今次位置。"""
        parts = self.guard.targets[1:] or self.guard.targets
        self.areas = tuple(item.sceneBoundingRect() for item in parts)

    def prepare_replay(self, original, *, redo=False):
        """请求回放时用原操作凭据指明命令，再发放仅本次可用的令牌。"""
        if (self.drag or (self.release and self.release.state == "waiting")
                or not self._ready() or self.scene.signalsBlocked()):
            return None
        cmd = self._history_command(original, redo)
        if cmd is None:
            return None
        self.drag = _Replay(object(), original, redo, _geometry(self.scene, self.root), self.view.viewportTransform())
        self._areas()
        return self.drag.token

    def replay(self, token, *, redo=False):
        """前一笔手势的令牌不能直接回放，撤销和重做同样先排队查证。"""
        replay = self.drag
        if (not isinstance(replay, _Replay) or replay.token is not token or replay.redo != redo
                or (self.release and self.release.state == "waiting")):
            return False
        if not self._ready() or self.drag is not replay:
            self._stop("revoked")
            return False
        cmd = self._history_command(replay.original, redo)
        if cmd is None:
            self._stop("revoked")
            return False
        return self._queue(replay, (cmd.end if redo else cmd.before[0][1]) - self.root.pos())

    def _updated(self, regions):
        """区域更新只表示有疑点。已有位置凭据失效，不判定是哪一方改了作品。"""
        if self.drag and (not regions or any(not rect.isValid() or rect.intersects(area)
                                             for rect in regions for area in self.areas)):
            self._stop("region")

    def _stop(self, reason):
        """废弃手势及其尚未执行的排队请求，不操作宿主栈或真实图元。"""
        self.drag = None
        if self.release and self.release.state == "waiting":
            self.release.state = reason
            self._disarm()

    def cancel(self, token):
        """等待场景更新期间仍可按原令牌取消。"""
        if not super().cancel(token):
            return False
        self._stop("cancelled")
        return True

    def close(self, *_):
        """停止后到达的检查事件不得执行。"""
        if self._closed:
            return
        self._stop("closed")
        if isValid(self.scene):
            self.scene.changed.disconnect(self._updated)
        super().close()

    def submit(self, token, index, event):
        """松开只入队。重复的释放或旧请求不得替换正在等待的手势。"""
        if isinstance(self.drag, _Replay) or (self.release and self.release.state == "waiting"):
            return False
        return super().submit(token, index, event)

    def _release(self, drag):
        """等排在前面的原生场景通知。禁止手动抽取队列、嵌套消息循环或固定休眠。"""
        return self._queue(drag, drag.handle.pos() - drag.origin)

    def _queue(self, drag, delta):
        """同一时刻只持有一笔待提交操作。"""
        if self.scene.signalsBlocked() or delta.isNull():
            self._stop("unchanged")
            return False
        self.release = Release(drag.token)
        self.deadline = monotonic() + 1.0
        self.origin_index = self.stack.index()
        self.delta = delta
        self.areas += tuple(area.translated(self.delta) for area in self.areas)
        self.timeout.start(1000)
        QCoreApplication.postEvent(self, _Check(self.release), Qt.LowEventPriority.value)
        return True

    def _disarm(self):
        """每次等待只占用一次调度器通知。关闭和取消共用释放路径。"""
        self.timeout.stop()
        if self.armed and isValid(self.dispatcher):
            self.dispatcher.aboutToBlock.disconnect(self._idle)
        self.armed = False

    def _current(self, req):
        """只读现场。最后一次检查不再向其它过滤器投递探测事件。"""
        drag = self.drag
        return (drag and drag.token is req.token and monotonic() <= self.deadline
                and self._bound() and not self.scene.signalsBlocked()
                and self.stack.index() == self.origin_index and isValid(self.guard) and self.guard.scene() is self.scene
                and drag.projection == self.view.viewportTransform()
                and (self._history_command(drag.original, drag.redo) is not None if isinstance(drag, _Replay)
                     else self._at_tip() and drag.handle.pos() - drag.origin == self.delta)
                and _geometry(self.scene, self.root) == drag.geometry)

    def event(self, event):
        """仅处理自己的排队事件。新一代请求、撤销、接管与关闭都优先。"""
        if event.type() != _CHECK:
            return super().event(event)
        req = event.request
        if req is not self.release or req.state != "waiting":
            return True
        if not self._current(req) or not self._ready() or not self._current(req):
            self._stop("revoked")
        elif (not isValid(self.dispatcher) or self.dispatcher.signalsBlocked()
              or self.dispatcher.receivers(SIGNAL("aboutToBlock()"))):
            # 更早的空闲回调也可能先修改再复原，且通知来不及到达。不能抢占其顺序。
            self._stop("dispatcher")
        else:
            self.dispatcher.aboutToBlock.connect(self._idle)
            self.armed = True
        return True

    def _idle(self):
        """由测试环境的 Qt 事件循环自然排空，收到即将阻塞的通知后复查并单次发布。"""
        req = self.release
        if not self.armed or not req or req.state != "waiting":
            return
        self._disarm()
        if self.thread().loopLevel() != 1 or not self._current(req):
            self._stop("revoked")
            return
        req.state = "executing"
        try:
            if isinstance(self.drag, _Replay):
                replay, self.drag = self.drag, None
                cmd = self._history_command(replay.original, replay.redo)
                ok = cmd is not None and self._execute(cmd, replay.original, "redo" if replay.redo else "undo")
            else:
                ok = super()._release(self.drag)
            req.state = "committed" if ok else "unknown"
        except Exception:
            self.frozen = True
            req.state = "unknown"
            raise
