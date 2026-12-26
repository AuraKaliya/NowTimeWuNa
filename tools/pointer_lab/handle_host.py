"""无视口的 Qt 原生拖动句柄。目标、文档撤销栈和第二设备由实验宿主显式绑定。"""

import os

from PySide6.QtCore import QEvent, QObject, QThread, Qt
from PySide6.QtGui import QMouseEvent, QPointingDevice, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QApplication, QGraphicsEllipseItem, QGraphicsItem, QGraphicsItemGroup, QGraphicsRectItem,
    QGraphicsScene, QGraphicsSceneMouseEvent, QGraphicsView, QGraphicsWidget,
)
from shiboken6 import isValid


_DOWN, _MOVE, _UP = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease
_NATIVE = {_DOWN: QEvent.GraphicsSceneMousePress, _MOVE: QEvent.GraphicsSceneMouseMove,
           _UP: QEvent.GraphicsSceneMouseRelease}
_SHAPES = (QGraphicsRectItem, QGraphicsEllipseItem)
_PING = QEvent.Type(QEvent.registerEventType())


def _geometry(scene, root):
    """只绑定一个坐标根。组必须已经存在，禁止临时重组和逐项冒充原子提交。"""
    if (type(root) not in (*_SHAPES, QGraphicsItemGroup, QGraphicsWidget) or not isValid(root) or root.scene() is not scene
            or root.parentItem() or not root.flags() & QGraphicsItem.ItemIsMovable):
        return None
    children = root.childItems()
    if bool(children) != (type(root) is QGraphicsItemGroup):
        return None
    result = []
    for item in [root, *children]:
        if ((item is not root and (type(item) not in _SHAPES or item.childItems()))
                or not item.isVisible() or not item.isEnabled()
                or item.flags() & QGraphicsItem.ItemIgnoresTransformations
                or not item.sceneTransform().isInvertible() or not item.sceneTransform().isAffine()):
            return None
        result.append((item, item.pos(), item.sceneTransform(), item.boundingRect(), item.flags()))
    return tuple(result)


class _Drag:
    """唯一的代理图元不保存作品内容，抓取、起点和位移都由 Qt 原生工具处理。"""

    def __init__(self, origin, geometry, projection):
        self.token, self.seq = object(), 0
        self.geometry, self.projection = geometry, projection
        self.origin, self.previous = origin, origin
        self.scene = QGraphicsScene()
        self.handle = self.scene.addRect(-1, -1, 2, 2)
        self.handle.setFlag(QGraphicsItem.ItemIsMovable)
        self.handle.setPos(origin)

    def dispatch(self, event, point):
        """通过场景入口分发普通左键，要求句柄实际获得并正常释放抓取。"""
        msg = QGraphicsSceneMouseEvent(_NATIVE[event.type()])
        msg.setScenePos(point)
        msg.setLastScenePos(self.previous)
        msg.setScreenPos(event.globalPosition().toPoint())
        msg.setButton(event.button())
        msg.setButtons(event.buttons())
        msg.setModifiers(event.modifiers())
        self.seq += 1
        self.previous = point
        expected = None if event.type() == _UP else self.handle
        return (QApplication.sendEvent(self.scene, msg) and msg.isAccepted()
                and self.scene.mouseGrabberItem() is expected)


class _Epoch:
    """公开信号或宿主变更通知递增版本。仅本命令正在写入的期望位置可以豁免。"""

    serial = 0
    writing = None

    def position(self, root, value):
        """单次设置同时适用于原生撤销和重做。"""
        self.writing = value
        try:
            root.setPos(value)
        finally:
            self.writing = None


class _Move(QUndoCommand):
    """显式参与原文档历史。push 自带第一次 redo，不提前修改目标。"""

    def __init__(self, scene, root, before, end, epoch):
        super().__init__("移动对象")
        self.scene, self.root = scene, root
        self.before, self.end = before, end
        self.after = None
        self.epoch, self.version = epoch, epoch.serial

    def redo(self):
        """无关改动不应影响本命令。同一对象发生外部变更时不覆盖。"""
        # 过期的请求不能新写入。原栈后续回放以命令顺序和当前几何为准，
        # 用户的下一笔先被撤销后，本命令仍是合法的历史。
        if ((self.after is None and self.epoch.serial != self.version)
                or _geometry(self.scene, self.root) != self.before):
            self.setObsolete(True)
            return
        self.epoch.position(self.root, self.end)
        self.after = _geometry(self.scene, self.root)

    def undo(self):
        """只撤销自己写过且仍能核实的几何。"""
        if self.after is None or _geometry(self.scene, self.root) != self.after:
            self.setObsolete(True)
            return
        self.epoch.position(self.root, self.before[0][1])


class _Guard(QGraphicsRectItem):
    """只作原生事件过滤器。没有画面、命中、选择或作品数据。"""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setFlag(QGraphicsItem.ItemHasNoContents)
        self.setVisible(False)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setPen(Qt.NoPen)
        host.scene.addItem(self)
        self.targets = (host.root, *host.root.childItems())
        for item in self.targets:
            item.installSceneEventFilter(self)
        self.ping = QEvent(_PING)

    def intact(self):
        """图元移出再放回时 Qt 会丢弃过滤器，用进程内专属事件复核绑定。"""
        if not isValid(self) or self.scene() is not self.host.scene:
            return False
        for item in self.targets:
            if not isValid(item) or item.scene() is not self.scene():
                return False
            self.seen = None
            self.scene().sendEvent(item, self.ping)
            if self.seen is not item:
                return False
        return True

    def sceneEventFilter(self, watched, event):
        """接管按真正收到按下或抓取的对象补判。"""
        if event is self.ping:
            self.seen = watched
            return True
        if event.type() in (QEvent.GrabMouse, QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseDoubleClick):
            self.host.drag = None
        return False


class HandleHost(QObject):
    """由已有控件授权接入，仅实现平移。原视口、图元和场景均为原样 Qt 实例。"""

    def __init__(self, view, stack, root, device):
        if (not QApplication.instance() or QApplication.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or type(view) is not QGraphicsView
                or view.thread() != QThread.currentThread() or type(view.scene()) is not QGraphicsScene
                or type(stack) is not QUndoStack or stack.parent() is not view.scene()
                or not isinstance(device, QPointingDevice) or device is QPointingDevice.primaryPointingDevice()
                or not _geometry(view.scene(), root)):
            raise ValueError("需要离屏原生视口、原文档栈和一个有效的原生坐标根")
        super().__init__(view)
        self.view, self.scene, self.stack = view, view.scene(), stack
        self.root, self.device = root, device
        self.drag = self.receipt = None
        self.busy = self.frozen = self._closed = False
        self.epoch = _Epoch()
        self.guard = _Guard(self)
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)
        self.scene.installEventFilter(self)
        self.scene.selectionChanged.connect(self._selected)
        self.stack.indexChanged.connect(self._changed)
        for owner in (self.view, self.scene, self.stack):
            owner.destroyed.connect(self.close)
        self.signals = []
        if isinstance(root, QGraphicsWidget):
            # 标准 QGraphicsWidget 有同步几何和父项信号，裸 QGraphicsItem 无此接口。
            for signal in (root.geometryChanged, root.parentChanged, root.enabledChanged,
                           root.rotationChanged, root.scaleChanged, root.visibleChanged):
                slot = self._geometry_changed if signal == root.geometryChanged else self.invalidate
                signal.connect(slot)
                self.signals.append((signal, slot))

    def _geometry_changed(self, *_):
        """变化后又还原也会使已排队的手势失效。"""
        if self.epoch.writing is None or self.root.pos() != self.epoch.writing:
            self.invalidate()

    def close(self, *_):
        """实验宿主在销毁视图前卸下过滤器，恢复图元集合。"""
        if self._closed:
            return
        self._closed = True
        self._changed()
        self.frozen = True
        for owner in (self.view, self.scene, self.stack):
            if isValid(owner):
                owner.destroyed.disconnect(self.close)
        if isValid(self.scene) and isValid(self.root):
            for signal, slot in self.signals:
                signal.disconnect(slot)
        if isValid(self.scene):
            self.scene.selectionChanged.disconnect(self._selected)
            self.scene.removeEventFilter(self)
        if isValid(self.stack):
            self.stack.indexChanged.disconnect(self._changed)
        if isValid(self.view):
            self.view.removeEventFilter(self)
            self.view.viewport().removeEventFilter(self)
        if isValid(self.scene) and isValid(self.guard):
            for item in self.guard.targets:
                if isValid(item) and item.scene() is self.guard.scene() and item.scene() is not None:
                    item.removeSceneEventFilter(self.guard)
            if self.guard.scene() is self.scene:
                self.scene.removeItem(self.guard)
        self.guard.host = None

    def invalidate(self, *_):
        """宿主登记对象重挂或外部几何写入时调用。位置相同不能证明过程未变。"""
        self.epoch.serial += 1
        self._changed()

    def _changed(self, *_):
        """任何原生栈操作都会作废已排队手势与旧的栈顶凭据。"""
        self.drag = self.receipt = None

    def _related(self, item):
        """组内子项与根使用同一冲突域。"""
        return item is not None and isValid(self.root) and (item is self.root or self.root.isAncestorOf(item))

    def _selected(self):
        """瞬时改选后不能重新使用旧手势。"""
        if not isValid(self.scene) or any(map(self._related, self.scene.selectedItems())):
            self.drag = None

    def eventFilter(self, watched, event):
        """按下时检查包含覆盖层在内的所有命中。原流始终交还给原场景。"""
        # 在 Qt 销毁场景成员之前卸下图元过滤器，不能等到包装对象已经失效。
        if event.type() == QEvent.DeferredDelete and (watched is self.scene or watched is self.view):
            self.close()
            return False
        if event.type() in (QEvent.Hide, QEvent.Close, QEvent.WindowDeactivate):
            self.drag = None
        if (watched is self.scene and self.drag and event.type() in (QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseDoubleClick)
                and any(map(self._related, self.scene.items(event.scenePos())))):
            self.drag = None
        return False

    def _ready(self):
        """跨文档、选区或抓取冲突都不能提交或回放。"""
        if self.busy or self.frozen or not isValid(self) or QThread.currentThread() != self.thread():
            return False
        # 绑定探测也是一次同步派发。其它过滤器可能在这里取消、改选或重新进入。
        if not isValid(self.scene) or not isValid(self.stack):
            return False
        epoch = self.epoch.serial
        self.busy = True
        try:
            bound = self.guard.intact()
        finally:
            self.busy = False
        return bound and epoch == self.epoch.serial and self._bound()

    def _bound(self):
        """不再向作品发送复查事件。排队发布时只重读原生绑定与用户现状。"""
        return (not self.busy and not self.frozen and isValid(self) and isValid(self.view)
                and isValid(self.scene) and isValid(self.stack) and self.view.scene() is self.scene
                and self.stack.parent() is self.scene and self.view.isVisible() and isValid(self.root)
                and not self._related(self.scene.mouseGrabberItem()) and not self.scene.activePanel()
                and not self.root.isSelected() and not any(map(self._related, self.scene.selectedItems())))

    def _at_tip(self):
        """拒绝未闭合宏、待重做分支、历史容量不足及静默的历史栈。"""
        return (not self.stack.signalsBlocked() and self.stack.index() == self.stack.count()
                and not self.stack.canRedo() and (not self.stack.index() or self.stack.canUndo())
                and (not self.stack.undoLimit() or self.stack.count() < self.stack.undoLimit()))

    def _valid(self, event):
        """只接纳第二设备在原视口内的普通左键拖动。保留宿主重做分支。"""
        return (self._ready() and self._at_tip()
                and isinstance(event, QMouseEvent) and event.pointingDevice() is self.device
                and event.type() in _NATIVE and event.modifiers() == Qt.NoModifier
                and event.button() == (Qt.NoButton if event.type() == _MOVE else Qt.LeftButton)
                and event.buttons() == (Qt.NoButton if event.type() == _UP else Qt.LeftButton)
                and self.view.viewport().rect().contains(event.position().toPoint()))

    def prepare(self, event):
        """在排队前固定命中、授权对象、镜头和原文档状态。"""
        if self.drag or not self._valid(event) or event.type() != _DOWN:
            return None
        pixel = event.position().toPoint()
        geometry = _geometry(self.scene, self.root)
        if not geometry or not self._related(self.view.itemAt(pixel)):
            return None
        self.drag = _Drag(self.view.mapToScene(pixel), geometry, self.view.viewportTransform())
        return self.drag.token

    def cancel(self, token):
        """仅销毁本代句柄，不向作品补发可能改变用户选择的释放。"""
        if self.drag and self.drag.token is token and QThread.currentThread() == self.thread():
            self.drag = None
            return True
        return False

    def submit(self, token, index, event):
        """直到原生句柄结束且所有前置条件仍有效，才发布一个宿主命令。"""
        drag = self.drag
        if not drag or drag.token is not token:
            return False
        if (not self._valid(event) or self.drag is not drag or type(index) is not int or index != drag.seq
                or (index == 0) != (event.type() == _DOWN)
                or drag.projection != self.view.viewportTransform() or _geometry(self.scene, self.root) != drag.geometry):
            self.drag = None
            return False
        pixel = event.position().toPoint()
        point = self.view.mapToScene(pixel)
        if not index and (point != drag.origin or not self._related(self.view.itemAt(pixel))):
            self.drag = None
            return False
        self.busy = True
        try:
            ok = drag.dispatch(event, point)
        except Exception:
            self.frozen = True
            self.drag = None
            raise
        finally:
            self.busy = False
        if (not ok or not self._valid(event) or self.drag is not drag
                or drag.projection != self.view.viewportTransform() or _geometry(self.scene, self.root) != drag.geometry):
            self.drag = None
            return False
        if event.type() != _UP:
            return True
        return self._release(drag)

    def _release(self, drag):
        """同步路径用于能提供明确变更通知的宿主，并保留为离屏负对照。"""
        self.drag = None
        delta = drag.handle.pos() - drag.origin
        if delta.isNull():
            return True
        cmd = _Move(self.scene, self.root, drag.geometry, self.root.pos() + delta, self.epoch)
        return self._execute(cmd, drag.token, "push")

    def replay(self, token, *, redo=False):
        """仅对确认仍在栈顶的命令提供回退与恢复，禁止越过用户命令。"""
        if not self._ready() or self.drag or not self.receipt:
            return False
        cmd = self._history_command(token, redo)
        return cmd is not None and self._execute(cmd, token, "redo" if redo else "undo")

    def _history_command(self, token, redo):
        """按凭据定位同一笔命令。栈可能还在，命令已经释放或被替换。"""
        if not self.receipt or self.stack.signalsBlocked():
            return None
        proof, cmd, undone = self.receipt
        if (proof is not token or redo != undone or not isValid(cmd)
                or not (self.stack.canRedo() if redo else self.stack.canUndo())):
            return None
        slot = self.stack.index() - int(not redo)
        if (slot < 0 or slot != self.stack.count() - 1 or self.stack.command(slot) is not cmd
                or _geometry(self.scene, self.root) != (cmd.before if redo else cmd.after)):
            return None
        return cmd

    def _execute(self, cmd, token, action):
        """原生操作后重新检查命令、游标及真实根坐标，结果不明时不重发。"""
        self.busy = True
        stack = self.stack
        expected = stack.index() + (-1 if action == "undo" else 1)
        try:
            if action == "push":
                stack.push(cmd)
            elif action == "undo":
                stack.undo()
            else:
                stack.redo()
            undone = action == "undo"
            if (not isValid(cmd) or self.epoch.serial != cmd.version or stack.index() != expected or stack.count() != expected + int(undone)
                    or stack.command(stack.count()-1) is not cmd or not isValid(self.root)
                    or self.root.pos() != (cmd.before[0][1] if undone else cmd.end)
                    or _geometry(self.scene, self.root) != (cmd.before if undone else cmd.after)):
                self.frozen = True
                return False
            self.receipt = token, cmd, undone
            return True
        except Exception:
            self.frozen = True
            raise
        finally:
            self.busy = False
