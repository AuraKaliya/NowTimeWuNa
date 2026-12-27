"""离屏 Qt 表头的原生工具端口。宿主表格保持原样，端口只依赖标准框架接口。"""

import os

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QThread, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice
from PySide6.QtWidgets import QApplication, QHeaderView, QTableView
from shiboken6 import isValid

from .receiver import _input_state


_PHASES = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}


class HeaderBinding(QObject):
    """给现有表头绑定另一套原生拖动状态，Qt 列宽属于视图，需要逐次核实并转交。"""

    def __init__(self, table):
        if (os.environ.get("QT_QPA_PLATFORM") != "offscreen" or QApplication.platformName() != "offscreen"
                or type(table) is not QTableView or not table.hasFocus()
                or table.thread() != QThread.currentThread()):
            raise RuntimeError("仅限专用离屏表格")
        super().__init__(table)
        self.table, self.main, self.model = table, table.horizontalHeader(), table.model()
        self.peer = None
        self.device = QPointingDevice("peer", 7603, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "offscreen", parent=self)
        self.broken = False
        self.revision = self.owner_revision = self.generation = 0
        self.grab = [-1, -1]
        self.counts = [[0, 0, 0], [0, 0, 0]]
        self.main.viewport().installEventFilter(self)
        self.resizes = [0] * self.main.count()
        self.main.sectionResized.connect(self._resize)
        self.main.sectionMoved.connect(self._changed)
        for signal in (self.model.modelReset, self.model.layoutChanged, self.model.columnsInserted,
                       self.model.columnsRemoved, self.model.columnsMoved, self.model.headerDataChanged):
            signal.connect(self._changed)

    def _resize(self, logical, old, new):
        """保留每个逻辑列的累积变更，不能把改动后还原的目标当成未曾接触。"""
        if 0 <= logical < len(self.resizes):
            self.resizes[logical] += 1
        self._changed()

    def _changed(self, *_):
        """即使后来恢复到相同值，也保留中间变更次数。"""
        self.revision += 1

    def eventFilter(self, where, event):
        """记录实际进入视口的事件。Qt 不公开抓取列，边界归属还要靠后续原生宽度变化复核。"""
        phase = event.type()
        if phase in _PHASES.values():
            side = int(where is not self.main.viewport())
            self.counts[side][tuple(_PHASES.values()).index(phase)] += 1
            if phase != QEvent.MouseMove:
                if not side:
                    self.owner_revision += 1
                grip = -1
                if phase == QEvent.MouseButtonPress:
                    view = self.peer if side else self.main
                    x = event.position().toPoint().x()
                    # 不把列内部的普通选择猜成某条边界。只对可证的内侧像素登记拖动。
                    hits = [i for i in range(view.count())
                            if view.sectionViewportPosition(i) + view.sectionSize(i) == x+1]
                    grip = hits[0] if len(hits) == 1 and event.button() == Qt.LeftButton else -2
                self.grab[side] = grip
        return False

    def _valid(self):
        """只接受左至右、无滚动、无折叠、无自动伸缩的原生表头。"""
        h = self.main
        return (not self.broken and self.table.hasFocus() and self.table.horizontalHeader() is h
                and type(h) is QHeaderView and self.table.model() is self.model and h.model() is self.model
                and h.offset() == 0 and not h.isRightToLeft() and not h.stretchLastSection()
                and not h.cascadingSectionResizes() and h.isEnabled() and h.isVisible()
                and not h.signalsBlocked() and not self.model.signalsBlocked()
                and h.count() > 0 and h.length() <= h.viewport().width()
                and all(not h.isSectionHidden(i) and h.sectionResizeMode(i) == QHeaderView.Interactive
                        for i in range(h.count())))

    def _attach(self):
        """只在绑定时复制布局。后续按住的原生工具使用独立的起点，不能重建原生手势。"""
        if self.peer is not None or not self._valid():
            raise RuntimeError("无法绑定表头")
        self.generation += 1
        peer = self.peer = QHeaderView(Qt.Horizontal, self.table)
        peer.hide()
        peer.setAttribute(Qt.WA_NoMousePropagation)
        peer.setAttribute(Qt.WA_DontShowOnScreen)
        peer.setFocusPolicy(Qt.NoFocus)
        peer.resize(self.main.size())
        peer.viewport().resize(self.main.viewport().size())
        peer.setModel(self.model)
        if not peer.restoreState(self.main.saveState()):
            raise RuntimeError("不能复用表头布局")
        peer.viewport().installEventFilter(self)

    def _detach(self):
        """销毁私有工具即可放弃按住状态。不得向原生主表头补发松手。"""
        if self.peer is not None:
            peer, self.peer = self.peer, None
            peer.viewport().removeEventFilter(self)
            peer.setModel(None)
            peer.deleteLater()
            QApplication.sendPostedEvents(peer, QEvent.DeferredDelete)
            self.broken |= isValid(peer)
            self.grab[1] = -1

    def _snapshot(self):
        """从主表的公开几何反查实际结果。独立工具的状态不能代替主表结果。"""
        h = self.main
        ids = [h.logicalIndex(i) for i in range(h.count())]
        widths = [self.table.columnWidth(i) for i in ids]
        edges = [self.table.columnViewportPosition(i) + self.table.columnWidth(i) for i in ids]
        valid = self._valid() and (self.peer is None or (
            self.peer.model() is self.model and self.peer.selectionModel() is not h.selectionModel()
            and not self.peer.isVisible() and self.peer.windowHandle() is None))
        active = self.table.currentIndex()
        selection = sorted((index.row(), index.column()) for index in self.table.selectedIndexes())
        return dict(owner_context=(active.row(), active.column(), selection), resizes=tuple(self.resizes),
                    generation=self.generation, minimum=h.minimumSectionSize(), maximum=h.maximumSectionSize(),
                    widths=widths, edges=edges, ids=ids, revision=self.revision, clean=valid,
                    owner=self.grab[0], peer=self.grab[1], owner_revision=self.owner_revision,
                    owner_events=tuple(self.counts[0]), peer_events=tuple(self.counts[1]),
                    bound=self.peer is not None, root=id(self.table), area=h.viewport().size().toTuple())

    def _dispatch(self, side, phase, x):
        """原生表头决定调整哪一列及其新宽度。只有单列变化且原目标仍一致才允许同步。"""
        view = self.peer if side else self.main
        port = view.viewport()
        pos = QPoint(x, port.height() // 2)
        kind = _PHASES[phase]
        button = Qt.NoButton if phase == "move" else Qt.LeftButton
        buttons = Qt.NoButton if phase == "up" else Qt.LeftButton
        device = self.device if side else QPointingDevice.primaryPointingDevice()
        event = QMouseEvent(kind, QPointF(pos), QPointF(port.mapTo(view.window(), pos)),
                            QPointF(port.mapToGlobal(pos)), button, buttons, Qt.NoModifier, device)
        before = self._snapshot()
        sizes = [view.sectionSize(i) for i in range(view.count())]
        inputs = _input_state()
        ok = QApplication.sendEvent(port, event)
        if not side:
            return
        if (not ok or not event.isAccepted() or _input_state() != inputs or view is not self.peer
                or not self._valid() or self.revision != before["revision"]
                or self.owner_revision != before["owner_revision"] or self.counts[0] != list(before["owner_events"])):
            self.broken = True
            return
        changed = [i for i, width in enumerate(sizes) if view.sectionSize(i) != width]
        if changed:
            target = self.grab[1]
            if (phase != "move" or changed != [target] or target == self.grab[0]
                    or self.main.sectionSize(target) != sizes[target]):
                self.broken = True
                return
            self.main.resizeSection(target, view.sectionSize(target))

    def call(self, command):
        """既有视图绑定端不接收用户输入指令或直接改列宽的命令。"""
        if not isValid(self) or self.thread() != QThread.currentThread():
            raise RuntimeError("原有端口已关闭或线程不符")
        match command.split():
            case ["read"]:
                pass
            case ["attach"]:
                self._attach()
            case ["detach"]:
                self._detach()
            case ["peer", phase, x]:
                self._dispatch(True, phase, int(x))
            case _:
                raise ValueError("不支持的表头指令")
        return self._snapshot()

    def close(self):
        """移除观察者和私有工具，保留原生表格的模型、选择和布局。"""
        if isValid(self):
            self._detach()
            self.deleteLater()
            QApplication.sendPostedEvents(self, QEvent.DeferredDelete)


class HeaderPort(HeaderBinding):
    """测试夹具独立构造主端输入及外部布局变化。"""

    def call(self, command):
        """故障注入只存在于测试接收端。"""
        match command.split():
            case ["user", phase, x]:
                self._dispatch(False, phase, int(x))
            case ["set", i, width]:
                self.main.resizeSection(self.main.logicalIndex(int(i)), int(width))
            case ["swap", i, j]:
                self.main.moveSection(int(i), int(j))
            case _:
                return super().call(command)
        return self._snapshot()
