"""离屏共享画布的应用内拖动工具。原流保留 Qt 原生行为，第二设备有自己的拖动状态。

仅用公开 API 给应用明确接纳的连续可移动图元安装场景事件过滤器。
只处理第二设备的 QMouseEvent，原生 QGraphicsSceneMouseEvent 仍由 Qt 处理。
不承诺支持嵌入控件、分组编辑、自定义模态工具或撤销记录。
"""

from math import isfinite
import os
from dataclasses import dataclass
from threading import get_ident

from PySide6.QtCore import QEvent, QPointF, QThread, Qt
from PySide6.QtGui import QMouseEvent, QPointingDevice
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsRectItem
from shiboken6 import isValid


_DOWN, _MOVE, _UP = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease
_NATIVE_PRESS = (QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseDoubleClick)


@dataclass
class _Drag:
    """记录按下时的坐标系和实际图元身份。动作编号只在当前代次有效。"""

    token: object
    view: object
    target: QGraphicsItem
    parent: object
    projection: object
    anchor: QPointF
    origin: QPointF
    transform: object
    bounds: object
    parent_transform: object
    seq: int = 0


def _related(a, b):
    """父项移动会改变整个子树，不能把父子视作两个独立对象。"""
    return not isValid(b) or a is b or a.isAncestorOf(b) or b.isAncestorOf(a)


def _available(scene, item):
    """选区及原生捕获优先。无法解释的坐标系一律拒绝。"""
    if not isValid(item) or item.scene() is not scene or not item.isVisible() or not item.isEnabled():
        return False
    if (not item.flags() & QGraphicsItem.ItemIsMovable or item.group() is not None or item.childItems()
            or not item.acceptedMouseButtons() & Qt.LeftButton or scene.activePanel() is not None):
        return False
    node = item
    while node is not None:
        if (node.flags() & QGraphicsItem.ItemIgnoresTransformations
                or not node.sceneTransform().isAffine() or not node.sceneTransform().isInvertible()):
            return False
        node = node.parentItem()
    human = scene.mouseGrabberItem()
    return (not (human and _related(human, item))
            and not any(_related(sel, item) for sel in scene.selectedItems()))


class CanvasTool(QGraphicsRectItem):
    """每个测试场景只安装一个工具。接收授权来自应用，事件不能自选目标。"""

    def __init__(self, scene, device, targets):
        """空图元只承载公开的场景过滤器，既不绘图也不参与命中。"""
        if (os.environ.get("QT_QPA_PLATFORM") != "offscreen" or not QApplication.instance()
                or QApplication.platformName() != "offscreen" or scene.thread() != QThread.currentThread()
                or not isinstance(device, QPointingDevice)
                or device is QPointingDevice.primaryPointingDevice()):
            raise RuntimeError("仅限自有离屏场景的独立设备")
        super().__init__()
        self._thread, self._scene, self._device = get_ident(), scene, device
        self._targets = tuple(targets)
        if (not self._targets or any(t.scene() is not scene for t in self._targets)
                or any(isinstance(t, CanvasTool) for t in scene.items())):
            raise ValueError("授权场景错误或已注册接收端")
        self._drag = self._event = None
        self.frozen = self._received = False
        self.setVisible(False)
        self.setAcceptedMouseButtons(Qt.NoButton)
        scene.addItem(self)
        # 祖先直接被用户按下也要让出，不能等下一次虚拟移动才开始检查。
        self._parents = {}
        for item in self._targets:
            while item is not None and item not in self._parents:
                self._parents[item] = item.parentItem()
                item.installSceneEventFilter(self)
                item = self._parents[item]
        scene.selectionChanged.connect(self._selection)

    @property
    def capture(self):
        """只返回已收到按下且仍有效的捕获对象。"""
        drag = self._drag
        return drag.target if drag and drag.seq and self._valid(drag) else None

    def _selection(self):
        """选中后立即又取消也算接管，避免按旧计划继续。"""
        drag = self._drag
        if drag and (not isValid(drag.target)
                     or any(_related(sel, drag.target) for sel in self._scene.selectedItems())):
            self.cancel(drag.token)

    def _ready(self):
        """只接受 UI 所在线程的一次投递，重入后不再处理未知结果。"""
        if get_ident() != self._thread:
            return False
        if self._event is not None:
            self._drag = None
            self.frozen = True
        return not self.frozen and isValid(self) and isValid(self._scene) and self.scene() is self._scene

    def _bound(self, item):
        """换到未监听的父链会漏掉短暂接管，即使坐标完全未变也须重新安装。"""
        while item is not None:
            if not isValid(item) or item not in self._parents or item.parentItem() is not self._parents[item]:
                return False
            item = self._parents[item]
        return True

    def prepare(self, view, target, event):
        """从真实按下事件取得起点。只登记命中明确授权对象的原始设备。"""
        if (not self._ready() or self._drag or not self._belongs(event) or event.type() != _DOWN
                or not any(t is target for t in self._targets) or not isValid(view)
                or view.scene() is not self._scene or not view.isVisible()
                or not self._bound(target) or not _available(self._scene, target)
                or view.itemAt(event.position().toPoint()) is not target):
            return None
        projection = view.viewportTransform()
        inv, ok = projection.inverted()
        if not ok or not projection.isAffine():
            return None
        token = object()
        parent = target.parentItem()
        self._drag = _Drag(token, view, target, parent, projection, inv.map(event.position()),
                           target.pos(), target.sceneTransform(), target.boundingRect(),
                           parent.sceneTransform() if parent else None)
        return token

    def _belongs(self, event):
        """只消费指定设备的单键拖动。原始修饰键完整保留。"""
        if not isinstance(event, QMouseEvent) or event.pointingDevice() is not self._device:
            return False
        kind = event.type()
        return (kind in (_DOWN, _MOVE, _UP) and all(map(isfinite, event.position().toTuple()))
                and event.button() == (Qt.NoButton if kind == _MOVE else Qt.LeftButton)
                and event.buttons() == (Qt.NoButton if kind == _UP else Qt.LeftButton))

    def _valid(self, drag):
        """镜头、对象、外部位置及父级一旦变化，不能用旧按下点重新定位。"""
        item, view = drag.target, drag.view
        return (isValid(view) and view.isVisible() and view.scene() is self._scene
                and view.viewportTransform() == drag.projection and _available(self._scene, item)
                and self._bound(item) and item.sceneTransform() == drag.transform
                and (not drag.parent or drag.parent.sceneTransform() == drag.parent_transform)
                and item.boundingRect() == drag.bounds and self._drag is drag and not self.frozen)

    def cancel(self, token):
        """只放弃本工具的捕获，不向用户发送释放，不回滚已完成的位移。"""
        if get_ident() == self._thread and self._drag and self._drag.token is token:
            self._drag = None
            return True
        return False

    def submit(self, token, seq, event):
        """发送未经坐标重写的设备事件，要求目标过滤器实际收到后才推进代次。"""
        if not self._ready():
            return "frozen"
        drag = self._drag
        if not drag or token is not drag.token or type(seq) is not int or seq != drag.seq:
            return "stale"
        if not self._belongs(event) or (event.type() == _DOWN) != (seq == 0):
            return "rejected"
        if not self._valid(drag) or not drag.view.viewport().rect().contains(event.position().toPoint()) or (not seq and (
                drag.view.itemAt(event.position().toPoint()) is not drag.target
                or drag.projection.inverted()[0].map(event.position()) != drag.anchor)):
            self.cancel(token)
            return "changed"
        self._event, self._received = event, False
        try:
            # Qt 过滤器消费事件后 sendEvent 可返回 False，另查目标的接收记录。
            self._scene.sendEvent(drag.target, event)
            if (not self._received or self._drag is not drag or not self._valid(drag)):
                self.frozen = True
        except RuntimeError:
            self.frozen = True
        finally:
            self._event = None
        if self.frozen:
            self._drag = None
            return "frozen"
        drag.seq += 1
        if event.type() == _UP:
            self._drag = None
        return "received"

    def sceneEventFilter(self, watched, event):
        """第二设备有独立的抓取和移动基准。用户事件不经过此工具的拖动逻辑。"""
        drag = self._drag
        if event.type() in _NATIVE_PRESS and drag and _related(watched, drag.target):
            self.cancel(drag.token)
        if event is not self._event:
            return False
        if not drag or watched is not drag.target or self._received or not self._valid(drag):
            self.frozen = True
            return True
        self._received = True
        if event.type() == _MOVE:
            # 每个移动事件都从原始按下点换算到父坐标，吸附和限位交给图元自身的 itemChange。
            scene_pos = drag.projection.inverted()[0].map(event.position())
            parent = drag.parent
            travel = (scene_pos - drag.anchor if parent is None else
                      parent.mapFromScene(scene_pos) - parent.mapFromScene(drag.anchor))
            step = travel - (watched.pos() - drag.origin)
            watched.moveBy(step.x(), step.y())
            if isValid(watched):
                before, after = drag.transform, watched.sceneTransform()
                if ((before.m11(), before.m12(), before.m21(), before.m22())
                        != (after.m11(), after.m12(), after.m21(), after.m22())):
                    self.frozen = True
                drag.transform = after
        event.accept()
        return True
