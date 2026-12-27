"""离屏实验的原生历史观察器。只读取 Qt 公开状态，不向历史中插入试探命令。"""

from dataclasses import dataclass
import os

from PySide6.QtCore import QEvent, QObject, QThread, Slot
from PySide6.QtGui import QGuiApplication, QUndoGroup, QUndoStack
from shiboken6 import isValid


@dataclass(frozen=True)
class _Ticket:
    """只在同一观察器、同一文档归属和同一段公开历史中有效。"""

    binding: object
    route: int
    revision: int
    state: tuple
    allow_redo: bool


class StackBoundary(QObject):
    """观察明确交付的直属栈和可选的活动文档组。调用方拥有观察器，结束后须 close。"""

    def __init__(self, scope, stack, group=None):
        app = QGuiApplication.instance()
        if (not isinstance(app, QGuiApplication) or app.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or app.thread() != QThread.currentThread()):
            raise ValueError("只允许在专用离屏应用主线程观察")
        if (not isinstance(scope, QObject) or type(stack) is not QUndoStack
                or group is not None and type(group) is not QUndoGroup
                or any(not isValid(obj) or obj.thread() != app.thread()
                       for obj in (scope, stack, group) if obj is not None)
                or stack.parent() is not scope):
            raise ValueError("历史对象或所属线程不符")
        super().__init__()
        self._scope, self._stack, self._group = scope, stack, group
        self._binding = object()
        self.route_revision = self.revision = 0
        self._links = [signal.connect(self._history) for signal in (
            stack.indexChanged, stack.cleanChanged, stack.canUndoChanged,
            stack.canRedoChanged, stack.undoTextChanged, stack.redoTextChanged)]
        self._links += [scope.destroyed.connect(self._route), stack.destroyed.connect(self._route)]
        if group is not None:
            self._links += [group.activeStackChanged.connect(self._route), group.destroyed.connect(self._route)]
        scope.installEventFilter(self)

    @Slot()
    def _history(self):
        """同值通知也计入版本。原生宏开始时索引可能还未移动。"""
        self.revision += 1

    @Slot()
    def _route(self):
        """同一栈切走再切回也终止上一段归属。正常命令入栈不改变此计数。"""
        self.route_revision += 1

    def eventFilter(self, watched, event):
        """记录原栈仍然存活时被移出所属对象的瞬间。销毁另由 destroyed 覆盖。"""
        if (watched is self._scope and event.type() == QEvent.ChildRemoved
                and event.child() is self._stack):
            self._route()
        return False

    def capture(self, *, allow_redo=False):
        """只对结构可解释且归属明确的栈取样。允许观察重做分支不代表获准覆盖它。"""
        if self._binding is None or not isValid(self) or self.thread() != QThread.currentThread():
            return None
        scope, stack, group = self._scope, self._stack, self._group
        if (any(not isValid(obj) or obj.thread() != self.thread() or obj.signalsBlocked()
                for obj in (scope, stack, group) if obj is not None)
                or stack.parent() is not scope or not stack.isActive() or stack.undoLimit()
                or [s for s in scope.children() if isinstance(s, QUndoStack)] != [stack]
                or group is not None and (group.activeStack() is not stack or stack not in group.stacks())):
            return None
        index, count, clean = stack.index(), stack.count(), stack.cleanIndex()
        # 开放的外层宏已占据一格，但 canRedo() 为假。已结束的宏按普通历史处理。
        if (stack.canUndo() != (index > 0) or stack.canRedo() != (index < count)
                or stack.isClean() != (index == clean) or index < count and not allow_redo):
            return None
        return _Ticket(self._binding, self.route_revision, self.revision, (index, count, clean), allow_redo)

    def unchanged(self, ticket):
        """旧凭据仅证明这些公开证据未变。无通知的保存和命令内部回调需另行处理。"""
        return (type(ticket) is _Ticket and ticket.binding is self._binding
                and ticket == self.capture(allow_redo=ticket.allow_redo))

    def close(self):
        """仅移除本观察器，不改变宿主的活动文档、栈和原有监听。"""
        if self._binding is None:
            return
        if self.thread() != QThread.currentThread():
            raise RuntimeError("观察器须在所属线程关闭")
        self._binding = None
        if isValid(self._scope):
            self._scope.removeEventFilter(self)
        for link in self._links:
            QObject.disconnect(link)
        self._links.clear()
        self._scope = self._stack = self._group = None
