"""应用接纳的同画布双工具。用户保留场景原选区，第二设备用 Qt 独立选择模型。"""
from dataclasses import dataclass, replace
from math import isfinite
import os

from PySide6.QtCore import QEvent, QItemSelectionModel, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainterPath, QPen, QStandardItemModel
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsScene, QGraphicsView

from shiboken6 import isValid

from .journal import Journal


USER, PEER = "primary", "secondary"
_DOWN, _MOVE, _UP = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease


@dataclass(frozen=True)
class Sheet:
    """应用文档里的一个局部绘图面。位置与笔画一起参加版本比较。"""

    x: float
    y: float
    lines: tuple = ()


@dataclass(frozen=True)
class Move:
    """平移整组选区。每次从手势起点重算，避免网格取整误差累积。"""

    grid: int = 1

    def sample(self, gesture, point):
        """量化输入位移，不量化对象本来的坐标。"""
        dx, dy = (point - gesture.start).toTuple()
        dx, dy = (round(d / self.grid) * self.grid for d in (dx, dy))
        return {k: replace(v, x=v.x + dx, y=v.y + dy) for k, v in gesture.edit.original.items()}


@dataclass(frozen=True)
class Pen:
    """每次落笔绑定一个绘图面、一份笔触参数与独立采样序列。"""

    color: str
    width: int

    def sample(self, gesture, point):
        """笔画保存对象局部坐标，随对象平移。相同坐标的释放不增加采样。"""
        (key, sheet), = gesture.edit.original.items()
        local = (point.x() - sheet.x, point.y() - sheet.y)
        if not gesture.points or gesture.points[-1] != local:
            gesture.points.append(local)
        line = (self.color, self.width, tuple(gesture.points))
        return {key: replace(sheet, lines=sheet.lines + (line,))}


class _Gesture:
    """每个按住期各有一份工作状态。工具实例和镜头均在准备时固定。"""

    def __init__(self, edit, tool, target, start, projection):
        self.edit, self.tool, self.target = edit, tool, target
        self.start, self.projection = start, projection
        self.points, self.seq = [], 0


@dataclass
class _Projection:
    """场景所有成员共用一个发布点。绘制和命中始终读同一版几何。"""

    rows: dict


class _Paper(QGraphicsItem):
    """图元的几何来自共享快照。禁止逐成员 setPos，让回调看到半笔结果。"""

    def __init__(self, key, size, projection):
        super().__init__()
        self.key, self._size, self._projection = key, size, projection
        self.setFlag(QGraphicsItem.ItemIsSelectable)
        self.setFlag(QGraphicsItem.ItemIsFocusable)

    @property
    def state(self):
        """图元没有第二份独立的文档或坐标。"""
        return self._projection.rows[self.key]

    def boundingRect(self):
        """图元原点固定在画布原点，由本版文档提供局部可见矩形。"""
        return QRectF(self.state.x, self.state.y, *self._size)

    def rect(self):
        """笔画和预览采用绘图面内部坐标。"""
        return QRectF(0, 0, *self._size)

    def sceneEvent(self, event):
        """覆盖物可能拒收按下。用实际获得事件或捕获的图元补判接管。"""
        if event.type() in (QEvent.GrabMouse, QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseDoubleClick):
            for view in self.scene().views():
                if isinstance(view, Board):
                    view.take(self.key)
        return super().sceneEvent(event)

    def paint(self, painter, option, widget=None):
        """原生选中位和第二路边框分离。"""
        painter.save()
        painter.translate(self.state.x, self.state.y)
        painter.setBrush(Qt.white)
        painter.setPen(QPen(QColor("#3758d6" if self.isSelected() else "#687086"), 2))
        painter.drawRect(self.rect().adjusted(1, 1, -1, -1))
        self.draw_lines(painter, self.state.lines)
        painter.restore()

    def draw_lines(self, painter, lines):
        """预览与已提交的笔画用同一个局部坐标系绘制。"""
        painter.save()
        painter.setClipRect(self.rect())
        for color, width, points in lines:
            painter.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                path.lineTo(*point)
            if len(points) == 1:
                painter.drawPoint(QPointF(*points[0]))
            else:
                painter.drawPath(path)
        painter.restore()


class Board(QGraphicsView):
    """单一文档、场景和视口。此实验限定固定成员和受控矩形画布。"""

    published = Signal()

    def __init__(self, sheets, devices, bounds, size):
        if (not QApplication.instance() or QApplication.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen" or devices[0] is devices[1]):
            raise RuntimeError("仅支持自有离屏应用的两个输入源")
        super().__init__()
        self.setScene(QGraphicsScene(QRectF(*bounds), self))
        self.setBackgroundBrush(QColor("#d9dfef"))
        self.devices = tuple(devices)
        self.journal = Journal(sheets, USER, PEER)
        self.tools = {USER: None, PEER: None}
        self.grips = {}
        self._pending = None
        self._ready = True
        self.keys = tuple(sheets)
        self._projection = _Projection(self.journal.snapshot())
        self.papers = {k: _Paper(k, size, self._projection) for k in self.keys}
        for item in self.papers.values():
            self.scene().addItem(item)
        self._index = QStandardItemModel(len(self.keys), 1, self)
        self.selection = QItemSelectionModel(self._index, self)
        self.selection.selectionChanged.connect(self._peer_changed)
        self.selection.currentChanged.connect(self._peer_changed)
        self.selection.modelChanged.connect(self._invalidate)
        self._index.modelAboutToBeReset.connect(self._invalidate)
        self._index.rowsAboutToBeRemoved.connect(self._invalidate)
        self._index.rowsAboutToBeInserted.connect(self._invalidate)
        self._index.layoutAboutToBeChanged.connect(self._invalidate)
        self.scene().selectionChanged.connect(self._user_changed)
        self.refresh()

    def selected(self, owner):
        """原生和虚拟选择只读各自的事实来源，不临时切换图元选中位。"""
        if owner == USER:
            return frozenset(item.key for item in self.scene().selectedItems() if isinstance(item, _Paper))
        if not self._ready:
            return frozenset()
        return frozenset(self.keys[index.row()] for index in self.selection.selectedRows())

    def drawForeground(self, painter, rect):
        """第二路选框只绘制装饰，不作为可命中的新图元。"""
        painter.save()
        painter.setPen(QPen(QColor("#0d9488"), 2, Qt.DashLine))
        for key in self.selected(PEER):
            if not self._bound(key):
                continue
            item = self.papers[key]
            painter.drawRect(item.sceneBoundingRect().adjusted(3, 3, -3, -3))
        painter.restore()
        # 预览是视口装饰，不抢用户命中。真实图元直到整笔提交后才移动。
        projection = self.journal.snapshot(preview=True)
        for owner, grip in self.grips.items():
            if not all(map(self._bound, grip.edit.base)):
                continue
            for key, start in grip.edit.original.items():
                item, sheet = self.papers[key], projection[key]
                painter.save()
                painter.translate(sheet.x, sheet.y)
                if isinstance(grip.tool, Pen):
                    item.draw_lines(painter, sheet.lines[len(start.lines):])
                elif sheet != start:
                    painter.setBrush(Qt.NoBrush)
                    painter.setPen(QPen(QColor("#3758d6" if owner == USER else "#00897b"), 2))
                    painter.drawRect(item.rect())
                painter.restore()

    def hideEvent(self, event):
        """窗口临时隐藏后不得恢复未提交的旧手势。"""
        for owner in tuple(self.grips):
            self.cancel(owner)
        super().hideEvent(event)

    def _invalidate(self, *_):
        """索引结构变化后，原行号不再代表获准对象。必须重建绑定。"""
        self._ready = False
        self.cancel(PEER)

    def _peer_changed(self, *_):
        """只撤销本地工作，不在选择信号里写索引模型。"""
        self.cancel(PEER)

    def take(self, key):
        """用户按下或获得抓取，撤销同组预览。"""
        self.journal.take({key})
        self.refresh()

    def _user_changed(self):
        """原生改选抢占交集，即便用户立即恢复原选区也不能续用旧手势。"""
        self.journal.protect(self.selected(USER))
        self.cancel(USER)

    def refresh(self):
        """渲染所有仍存活的预览，清除被接管手势的本地捕获。"""
        for owner, grip in tuple(self.grips.items()):
            if self.journal.active(owner) is not grip.edit:
                del self.grips[owner]
        rows = self.journal.snapshot()
        changed = [self.papers[k] for k in rows if self._projection.rows[k] != rows[k]]
        if changed:
            # 在旧几何仍完整可读时使索引失效。再以一次引用替换发布新几何。
            for paper in changed:
                paper.prepareGeometryChange()
            if rows != self.journal.snapshot():
                return
            self._projection.rows = rows
            for paper in changed:
                paper.update()
            self.published.emit()
        self.viewport().update()

    def cancel(self, owner):
        """取消未提交的本端手势，另一路已经发布的写入保持不变。"""
        self.journal.cancel(self.journal.active(owner))
        self.refresh()

    def use(self, owner, tool):
        """切换或更改参数时取消本端预览。空工具沿用选择交互。"""
        if owner not in self.tools or (tool is not None and type(tool) not in (Move, Pen)):
            raise ValueError("未知工具或设备")
        if ((isinstance(tool, Move) and (type(tool.grid) is not int or tool.grid < 1))
                or (isinstance(tool, Pen) and (not QColor.isValidColorName(tool.color)
                    or type(tool.width) is not int or not 1 <= tool.width <= 128))):
            raise ValueError("工具参数无效")
        self.cancel(owner)
        self.tools[owner] = tool

    def _bound(self, key):
        """固定画布入口只处理仍在原坐标系、原场景内的注册对象。"""
        item = self.papers.get(key)
        return (item is not None and isValid(item) and item.scene() is self.scene()
                and item.parentItem() is None and item.sceneTransform().isIdentity()
                and item.isVisible() and item.isEnabled())

    def replay(self, owner, *, redo=False):
        """按本端历史重放，拒绝时不跳过受阻的栈顶。"""
        if owner == PEER and not self._ready:
            return False
        grab = self.scene().mouseGrabberItem()
        blocked = {k for k in self.keys if not self._bound(k)}
        if owner == PEER and isinstance(grab, _Paper):
            blocked.add(grab.key)
        ok = self.journal.replay(owner, redo=redo, blocked=blocked)
        self.refresh()
        return ok

    def replace(self, values):
        """宿主外部变更须从同一发布入口进入。"""
        self.journal.replace(values)
        self.refresh()

    def _hit(self, event):
        """在当前镜头中使用框架实际命中，不从目标名称或预期位置推断。"""
        item = self.itemAt(event.position().toPoint())
        return item if isinstance(item, _Paper) and self.papers.get(item.key) is item else None

    def _select(self, event):
        """虚拟单选或切换成员，不改焦点、原生选择、原生捕获。"""
        hit = self._hit(event)
        if hit is None:
            self.selection.clear()
            return
        index = self._index.index(self.keys.index(hit.key), 0)
        flags = QItemSelectionModel.SelectionFlag
        mode = flags.Toggle if event.modifiers() & Qt.ControlModifier else flags.ClearAndSelect
        self.selection.setCurrentIndex(index, mode | flags.Rows)

    def prepare(self, owner, event):
        """异步按下在入队前调用。固定工具、原点、投影和完整对象集合。"""
        if (owner not in self.tools or owner in self.grips or event.type() != _DOWN
                or not self._valid_input(owner, event) or not self.tools[owner]):
            return None
        hit, group = self._hit(event), self.selected(owner)
        tool = self.tools[owner]
        if not hit or hit.key not in group or (isinstance(tool, Pen) and len(group) != 1):
            return None
        if not all(map(self._bound, group)) or self.scene().mouseGrabberItem() in (self.papers[k] for k in group):
            return None
        edit = self.journal.begin(owner, group)
        if not edit:
            return None
        grip = _Gesture(edit, tool, hit, self.mapToScene(event.position().toPoint()), self.viewportTransform())
        self.grips[owner] = grip
        self.refresh()
        return grip

    def _valid_input(self, owner, event):
        """受控实验仅开放可见、可逆、有效单左键设备的本地事件。"""
        return (event.pointingDevice() is self.devices[int(owner == PEER)]
                and (owner == USER or self._ready) and self.isVisible()
                and self.viewportTransform().isInvertible() and event.type() in (_DOWN, _MOVE, _UP)
                and event.button() == (Qt.NoButton if event.type() == _MOVE else Qt.LeftButton)
                and event.buttons() == (Qt.NoButton if event.type() == _UP else Qt.LeftButton)
                and all(map(isfinite, event.position().toTuple()))
                and self.viewport().rect().contains(event.position().toPoint()))

    def _advance(self, owner, grip, seq, event):
        """每次派发重新验证身份。采样期间被撤销时不再写入。"""
        if not grip or self.grips.get(owner) is not grip:
            return False
        if (not self._valid_input(owner, event) or type(seq) is not int or seq != grip.seq
                or (seq == 0) != (event.type() == _DOWN) or self.viewportTransform() != grip.projection
                or self.selected(owner) != grip.edit.base.keys() or self.tools[owner] is not grip.tool
                or self.scene().mouseGrabberItem() in (self.papers[k] for k in grip.edit.base)
                or not all(map(self._bound, grip.edit.base))):
            self.cancel(owner)
            return False
        point = self.mapToScene(event.position().toPoint())
        if not seq and (point != grip.start or self._hit(event) is not grip.target):
            self.cancel(owner)
            return False
        values = grip.tool.sample(grip, point)
        ok = self.journal.preview(grip.edit, values)
        grip.seq += 1
        if ok and event.type() == _UP:
            ok = self.journal.commit(grip.edit)
        self.refresh()
        return ok

    def send_peer(self, event, grip=None, seq=0):
        """第二设备也通过同一视口，不能在派发时凭设备号重新认领旧帧。"""
        if (self._pending is not None or not isinstance(event, QMouseEvent)
                or event.pointingDevice() is not self.devices[1] or event.type() not in (_DOWN, _MOVE, _UP)):
            return False
        receipt = [event, grip, seq, False]
        self._pending = receipt
        try:
            QApplication.sendEvent(self.viewport(), event)
            return receipt[-1]
        finally:
            self._pending = None

    def viewportEvent(self, event):
        """只接收本实验的两路鼠标。用户的选择操作由原生视口及场景处理。"""
        if not isinstance(event, QMouseEvent):
            return super().viewportEvent(event)
        if event.pointingDevice() is self.devices[1]:
            pending = self._pending
            if pending and event is pending[0]:
                if pending[1] is not None:
                    pending[-1] = self._advance(PEER, pending[1], pending[2], event)
                elif self.tools[PEER] is None and self._valid_input(PEER, event):
                    if event.type() == _DOWN:
                        self._select(event)
                    pending[-1] = True
            return True
        if event.pointingDevice() is not self.devices[0] or event.type() not in (_DOWN, _MOVE, _UP):
            return super().viewportEvent(event)
        if event.type() == _DOWN and (hit := self._hit(event)):
            self.take(hit.key)
        if self.tools[USER] is None or self.scene().mouseGrabberItem() is not None:
            return super().viewportEvent(event)
        grip = self.prepare(USER, event) if event.type() == _DOWN else self.grips.get(USER)
        if grip:
            self._advance(USER, grip, grip.seq, event)
        return True
