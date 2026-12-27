"""原生表格与树的离屏输入端。两套控件共享同一批项，选择与按住状态由各自的 Qt 工具维护。"""

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPersistentModelIndex, QPoint, QPointF, QThread, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QApplication, QTableView, QTreeView
from shiboken6 import isValid

from .graphics_probe import _offscreen


_PHASES = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}
_VIEWS = {"table": QTableView, "tree": QTreeView}


class _Activity(QObject):
    """记录视口真正收到的帧和 Qt 主动发出的选择变动。重新绑定不重置计数。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.revision = 0
        self.counts = dict.fromkeys(_PHASES.values(), 0)

    def observe(self, view):
        """每个实例只观察自己的视口和选择模型。"""
        view.installEventFilter(self)
        view.viewport().installEventFilter(self)
        view.selectionModel().selectionChanged.connect(self._changed)
        view.selectionModel().currentChanged.connect(self._changed)

    def _changed(self, *_):
        """即使随后恢复了原值，也保留曾发生过变动的证据。"""
        self.revision += 1

    def eventFilter(self, watched, event):
        """被按住的项可能恰好就是当前项，不能仅依靠选择信号。"""
        phase = event.type()
        if isinstance(watched, QAbstractItemView):
            if phase in (QEvent.FocusOut, QEvent.Hide, QEvent.EnabledChange, QEvent.KeyPress):
                self.revision += 1
        elif phase in self.counts:
            self.counts[phase] += 1
            if phase == QEvent.MouseButtonPress:
                self.revision += 1
        return False


def _index(item):
    """只在同一根下报告行列。无当前项与第一项分开。"""
    return (item.row(), item.column()) if item.isValid() else None


def _dispose(view):
    """销毁本次自建控件，不推进其它对象的事件队列。"""
    view.deleteLater()
    QApplication.sendPostedEvents(view, QEvent.DeferredDelete)
    if isValid(view):
        raise RuntimeError("未能释放专用视图")


def _setup(view, model, root):
    """只配置本模块创建的工具或测试控件，不调整借用的视图。"""
    view.setDragDropMode(QAbstractItemView.NoDragDrop)
    view.setDragEnabled(False)
    view.setAcceptDrops(False)
    view.viewport().setAcceptDrops(False)
    view.setAutoScroll(False)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setSelectionBehavior(QAbstractItemView.SelectItems)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection)
    view.setModel(model)
    view.setRootIndex(root)


class RangeBinding(QObject):
    """借用现有离屏视图。只观察主端，所有输入仅交给本端创建的无窗口工具。"""

    def __init__(self, existing_view):
        app = _offscreen()
        if (type(existing_view) not in _VIEWS.values() or not isValid(existing_view)
                or QThread.currentThread() != app.thread() or existing_view.thread() != app.thread()
                or type(existing_view.model()) is not QStandardItemModel):
            raise ValueError("需要同一离屏界面线程的标准视图和标准项模型")
        super().__init__()
        self.owner = existing_view
        self.kind = type(existing_view)
        self.model = existing_view.model()
        self.selection = existing_view.selectionModel()
        self.viewport = existing_view.viewport()
        self._root = QPersistentModelIndex(existing_view.rootIndex())
        self._branch = self._root.isValid()
        self.peer = None
        self.generation = self.revision = 0
        if not self._clean() or not self._rects():
            raise ValueError("当前视图不支持独立矩形选择")
        # 只有核实过的视图才登记观察器。主端先销毁时 Qt 同步释放本端对象。
        self.setParent(existing_view)
        self.device = QPointingDevice("range", 8102, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "offscreen", parent=self)
        self.primary, self.secondary = _Activity(self), _Activity(self)
        self.primary.observe(self.owner)
        self.model.destroyed.connect(self._model_lost)
        for signal in (self.model.dataChanged, self.model.headerDataChanged, self.model.layoutChanged,
                       self.model.modelReset, self.model.rowsInserted, self.model.rowsRemoved, self.model.rowsMoved,
                       self.model.columnsInserted, self.model.columnsRemoved, self.model.columnsMoved):
            signal.connect(self._changed)

    @property
    def root(self):
        """从持久索引重新取根。已移除的分支不允许退化为另一个顶层列表。"""
        return QModelIndex(self._root)

    def _model_lost(self, *_):
        """模型可能独立销毁。等 Qt 完成本轮通知后再释放私有工具。"""
        if self.peer is not None and isValid(self.peer):
            self.peer.deleteLater()

    def _changed(self, *_):
        """模型变化与视图选择分别计数。"""
        self.revision += 1

    def _attach(self):
        """隐藏工具是主端的子对象，永不显示，也不借用主端选择模型。"""
        if self.peer is not None:
            return
        if not self._clean() or not self._rects():
            raise RuntimeError("原绑定已失效")
        self.generation += 1
        self.peer = self.kind(self.owner)
        self.peer.setAttribute(Qt.WA_DontShowOnScreen)
        self.peer.setAttribute(Qt.WA_NoMousePropagation)
        self.peer.setFocusPolicy(Qt.NoFocus)
        self.peer.resize(self.owner.size())
        _setup(self.peer, self.model, self.root)
        self.secondary.observe(self.peer)
        for column in range(self.model.columnCount(self.root)):
            self.peer.setColumnWidth(column, self.owner.columnWidth(column))
        if self.kind is QTableView:
            for row in range(self.model.rowCount(self.root)):
                self.peer.setRowHeight(row, self.owner.rowHeight(row))
        self.peer.viewport().resize(self.viewport.size())
        self.peer.doItemsLayout()

    def _detach(self):
        """即使原生工具仍在按住，也只释放私有实例，不向任何控件补发释放。"""
        if self.peer is None:
            return
        view, self.peer = self.peer, None
        if not isValid(view):
            return
        selection = view.selectionModel()
        if isValid(self.model):
            view.setModel(None)
        _dispose(view)
        if selection is not None and isValid(selection):
            raise RuntimeError("私有选择模型仍在使用")

    def _mouse(self, side, phase, point):
        """以主视口原生命中为准，隐藏工具按同一模型索引找位置，再反查实际命中。"""
        view = self.owner if side == "user" else self.peer
        if (view is None or not self._clean() or not self.viewport.rect().contains(point)
                or not self._rects()):
            raise ValueError("输入超出已绑定视口")
        item = self.owner.indexAt(point)
        if (not item.isValid() or item.parent() != self.root
                or not self.owner.visualRect(item).contains(point)):
            raise ValueError("当前视口或原始索引不再有效")
        port = view.viewport()
        if side == "peer":
            point = view.visualRect(item).center()
        if not port.rect().contains(point) or view.indexAt(point) != item:
            raise ValueError("两端未命中同一模型项")
        event = QMouseEvent(phase, QPointF(point), QPointF(port.mapTo(view.window(), point)),
                            QPointF(port.mapToGlobal(point)), Qt.NoButton if phase == QEvent.MouseMove else Qt.LeftButton,
                            Qt.NoButton if phase == QEvent.MouseButtonRelease else Qt.LeftButton,
                            Qt.NoModifier, *([self.device] if side == "peer" else []))
        if not QApplication.sendEvent(port, event) or not event.isAccepted():
            raise RuntimeError("原生控件未接收局部鼠标帧")

    def _clean(self):
        """核对真实焦点、文档、根索引和选择模型身份，私有视图不能创建原生窗口。"""
        owner = self.owner
        return (isValid(owner) and isValid(self.model) and isValid(self.selection) and isValid(self.viewport)
                and QApplication.focusWidget() is owner and owner.isVisible() and owner.isEnabled()
                and not QApplication.activeModalWidget() and not QApplication.activePopupWidget()
                and owner.model() is self.model and owner.viewport() is self.viewport and self.viewport.isVisible()
                and self._root.isValid() == self._branch and owner.rootIndex() == self.root
                and owner.selectionModel() is self.selection and self.selection.model() is self.model
                and not any(obj.signalsBlocked() for obj in (owner, self.model, self.selection, self.viewport))
                and owner.selectionMode() == QAbstractItemView.ExtendedSelection
                and owner.selectionBehavior() == QAbstractItemView.SelectItems
                and owner.dragDropMode() == QAbstractItemView.NoDragDrop
                and owner.state() in (QAbstractItemView.NoState, QAbstractItemView.DragSelectingState)
                and (self.peer is None or
                     (isValid(self.peer) and not self.peer.isVisible() and self.peer.windowHandle() is None
                      and self.peer.model() is self.model and self.peer.rootIndex() == self.root
                      and self.peer.selectionModel() is not self.selection
                      and self.peer.selectionModel().model() is self.model)))

    def _rects(self):
        """只处理同根、完整可见且逻辑顺序一致的矩形。排除树展开区、隐藏项和跨格内容。"""
        owner, root = self.owner, self.root
        horizontal = owner.horizontalHeader() if self.kind is QTableView else owner.header()
        headers = (horizontal, owner.verticalHeader()) if self.kind is QTableView else (horizontal,)
        if (any(h.sectionsMoved() or h.hiddenSectionCount() for h in headers)
                or owner.horizontalScrollBar().maximum() or owner.verticalScrollBar().maximum()):
            return []
        if any(i.isValid() and i.parent() != root for i in [owner.currentIndex(), *self.selection.selectedIndexes()]):
            return []
        rects = []
        for row in range(self.model.rowCount(root)):
            for col in range(self.model.columnCount(root)):
                item = self.model.index(row, col, root)
                area = owner.visualRect(item)
                flags = item.flags()
                if (not area.isValid() or not self.viewport.rect().contains(area)
                        or not flags & Qt.ItemIsEnabled or not flags & Qt.ItemIsSelectable
                        or flags & Qt.ItemIsUserCheckable or owner.indexWidget(item) is not None
                        or (self.kind is QTreeView and self.model.hasChildren(item))
                        or any(owner.indexAt(p) != item for p in
                               (area.center(), area.topLeft(), area.topRight(), area.bottomLeft(), area.bottomRight()))):
                    return []
                rects.append((row, col, *area.getRect()))
        return rects

    def _read(self):
        """原生视图读回每个可用位置、实际选择及当前项，不按鼠标路径推导结果。"""
        rects = self._rects() if self._clean() else []
        cells = [(r, c, x + (w-1)//2, y + (h-1)//2) for r, c, x, y, w, h in rects]
        data = dict(root=id(self.owner), generation=self.generation, cells=cells, rects=rects,
                    bound=self.peer is not None and isValid(self.peer), clean=bool(cells), revision=self.revision)
        for label, view, activity in (("owner", self.owner, self.primary), ("peer", self.peer, self.secondary)):
            available = view is not None and isValid(view) and view.model() is self.model and isValid(self.model)
            data[label] = sorted(_index(i) for i in view.selectionModel().selectedIndexes()) if available else []
            data[label + "_current"] = _index(view.currentIndex()) if available else None
            data[label + "_revision"] = activity.revision
            data[label + "_events"] = tuple(activity.counts.values())
        return data

    def call(self, command: str) -> dict:
        """借用的视图只允许查询和挂接操作，鼠标事件只能送到私有视口。"""
        if not isValid(self) or QThread.currentThread() != self.thread():
            raise RuntimeError("离屏端已经关闭或调用线程不符")
        fields = command.split()
        if fields == ["attach"]:
            self._attach()
        elif fields == ["detach"]:
            self._detach()
        elif len(fields) == 4 and fields[0] == "peer" and fields[1] in _PHASES:
            self._mouse(fields[0], _PHASES[fields[1]], QPoint(int(fields[2]), int(fields[3])))
        elif fields != ["read"]:
            raise ValueError("无效的离屏控件命令")
        return self._read()

    def close(self):
        """结束借用。只卸下观察器、私有工具与设备，不关闭主视图或修改其模型。"""
        if isValid(self):
            if self.thread() != QThread.currentThread():
                raise RuntimeError("必须在原界面线程解绑")
            try:
                self._detach()
            finally:
                _dispose(self)


class RangePort(RangeBinding):
    """只在合成夹具里创建表格或树、模拟主端输入以及修改模型。"""

    def __init__(self, kind):
        app = _offscreen()
        owner = _VIEWS[kind]()
        try:
            owner.setAttribute(Qt.WA_QuitOnClose, False)
            owner.resize(700, 390)
            model = QStandardItemModel(owner)
            branch = model.invisibleRootItem()
            if type(owner) is QTreeView:
                branch.appendRow(QStandardItem("分支"))
                branch = branch.child(0)
            for row in range(9):
                items = [QStandardItem(f"{row % 3} · {col}") for col in range(5)]
                for item in items:
                    item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                branch.appendRow(items)
            _setup(owner, model, branch.index())
            owner.show()
            owner.setFocus()
            app.processEvents()
            super().__init__(owner)
        except Exception:
            _dispose(owner)
            raise

    def call(self, command: str) -> dict:
        """合成数据的专用入口，其它指令均走与现有视图相同的绑定。"""
        if not isValid(self) or QThread.currentThread() != self.thread():
            raise RuntimeError("离屏端已经关闭或调用线程不符")
        fields = command.split()
        if len(fields) == 4 and fields[0] == "user" and fields[1] in _PHASES:
            self._mouse(fields[0], _PHASES[fields[1]], QPoint(int(fields[2]), int(fields[3])))
        elif len(fields) in (1, 3) and fields[0] == "change":
            row, col = map(int, fields[1:]) if len(fields) == 3 else (0, 0)
            item = self.model.index(row, col, self.root)
            if not item.isValid():
                raise ValueError("无效的模型项")
            value = item.data()
            if not self.model.setData(item, value[:-1] if value.endswith("x") else value + "x"):
                raise ValueError("模型项更新失败")
        else:
            return super().call(command)
        return self._read()

    def close(self):
        """只销毁当前样本及其子对象，检查模型生命周期。"""
        if isValid(self.owner):
            super().close()
            self.owner.close()
            _dispose(self.owner)
            if isValid(self.model) or isValid(self.selection):
                raise RuntimeError("专用模型未释放")
