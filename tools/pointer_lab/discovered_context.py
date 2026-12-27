"""从自建 Qt 窗口的公开映射关系发现编辑上下文。仅向已授权的单记录或单格模型发布。"""

from dataclasses import dataclass

from PySide6.QtCore import QAbstractListModel, QAbstractProxyModel, QEvent, QModelIndex, QObject, QPoint, QThread, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDataWidgetMapper, QStyledItemDelegate, QWidget)
from shiboken6 import isValid

from .existing_rows import ExistingRows
from .handle_context import HandleContext
from .native_slot import _Slot, _state
from .profile_trials import calibrate, describe
from .value_publication import ValuePort, read_model


_ISSUER = object()


def _source(rows):
    """区分单记录投影和原有整数模型，两个入口必须绑定到完全相同的已授权来源。"""
    return rows.source if type(rows) is RecordRows else rows


class Dispatch(QApplication):
    """受控宿主在最外层保留鼠标事件边界，原鼠标始终由框架原样分发。"""

    depth = 0

    def notify(self, target, event):
        """在鼠标回调中不得嵌套借用工具。"""
        if not isinstance(event, QMouseEvent):
            return super().notify(target, event)
        self.depth += 1
        try:
            return super().notify(target, event)
        finally:
            self.depth -= 1


class RecordRows(QAbstractListModel):
    """单记录作品的只读分行投影。只向原生映射器通知真正改变的行。"""

    def __init__(self, model, parent):
        super().__init__(parent)
        self.source = model
        self._values = read_model(model)[0]
        model.dataChanged.connect(self._update)

    def _update(self, *_):
        """先切换完整快照，再通知视图。不同对象的提交不刷新当前编辑行。"""
        values, old = read_model(self.source)[0], self._values
        self._values = values
        for i, (v, u) in enumerate(zip(values, old, strict=True)):
            if v != u:
                self.dataChanged.emit(self.index(i), self.index(i), [Qt.EditRole, Qt.DisplayRole])

    def rowCount(self, parent=QModelIndex()):
        """只有一层稳定的对象序号。"""
        return 0 if parent.isValid() else len(self._values)

    def data(self, index, role=Qt.DisplayRole):
        """不向视图发布第二路草稿。"""
        if (index.isValid() and index.model() is self and index.column() == 0
                and 0 <= index.row() < len(self._values) and role in (Qt.EditRole, Qt.DisplayRole)):
            # itemChanged 可能早于 dataChanged，缓存仅用于生成差异通知。
            return read_model(self.source)[0][index.row()]
        return None


@dataclass(frozen=True)
class Finding:
    """候选工具、外部关系和许可分开。返回的发现记录不是可执行凭证。"""

    route: str
    reason: str
    checks: tuple = ()


@dataclass(frozen=True)
class Relation:
    """候选对象只是借用的引用。行号与模型来自映射器，观察结果不能作为写资格。"""

    editor: QWidget
    mapper: QDataWidgetMapper
    column: int
    row: int
    property_name: bytes
    attached: bool


def inventory(root):
    """只读列出标准映射器已有的控件关系。未知控件、从未选择的行也保留在清单中。"""
    if not _host(root):
        return ()
    widgets = root.findChildren(QWidget)
    result = []
    for mapper in root.findChildren(QDataWidgetMapper):
        if type(mapper) is not QDataWidgetMapper:
            continue
        for widget in widgets:
            column = mapper.mappedSection(widget)
            if column >= 0:
                result.append(Relation(widget, mapper, column, mapper.currentIndex(),
                                       bytes(mapper.mappedPropertyName(widget)), type(mapper.model()) is RecordRows))
    return tuple(result)


def _independent(mapper, source):
    """追溯代理图层。相同底层记录或来源不可核实时不能证明另一视图独立。"""
    model = mapper.model()
    seen = set()
    while isinstance(model, QAbstractProxyModel):
        if model in seen:
            return False
        seen.add(model)
        model = model.sourceModel()
    if type(model) is RecordRows:
        model = model.source
    return type(model) is QStandardItemModel and model is not source


def _other_editors(root, editor, mappers, source):
    """未提交的在编值也属于用户。根外映射器留下的控件不作为空闲对象处理。"""
    for w in root.findChildren(QWidget):
        if w is editor:
            continue
        if isinstance(w, QAbstractItemView) and not _independent(w, source):
            return False
        if w.metaObject().userProperty().isValid():
            owners = [m for m in mappers if m.mappedSection(w) >= 0]
            if len(owners) != 1 or not _independent(owners[0], source):
                return False
    return True


def _mapping(root, editor):
    """以当前窗口对象树和真实映射关系定位模型，禁止按标题、布局或当前数值选行。"""
    candidates = root.findChildren(QDataWidgetMapper)
    matches = [m for m in candidates if m.mappedSection(editor) >= 0]
    if len(matches) != 1:
        return None
    mapper = matches[0]
    rows = mapper.model()
    if (type(mapper) is not QDataWidgetMapper or mapper.mappedSection(editor) != 0
            or mapper.mappedWidgetAt(0) is not editor or mapper.rootIndex().isValid()
            or mapper.orientation() != Qt.Horizontal or mapper.submitPolicy() != QDataWidgetMapper.ManualSubmit
            or bytes(mapper.mappedPropertyName(editor)) != b"value" or type(rows) not in (RecordRows, QStandardItemModel)
            or not 0 <= mapper.currentIndex() < rows.rowCount()
            or mapper.signalsBlocked() or rows.signalsBlocked()
            or type(mapper.itemDelegate()) is not QStyledItemDelegate
            or any(m is not mapper and not _independent(m, _source(rows)) for m in candidates)
            or not _other_editors(root, editor, candidates, _source(rows))):
        return None
    return mapper, rows, mapper.currentIndex(), mapper.itemDelegate()


def _host(root):
    """只允许专用 GUI 主线程唯一可见离屏窗口。"""
    app = QApplication.instance()
    return (isinstance(app, Dispatch) and app.platformName() == "offscreen"
            and not app.depth and app.thread() == QThread.currentThread()
            and isinstance(root, QWidget) and isValid(root) and root.isWindow() and root.isVisible()
            and app.allWindows() == [root.windowHandle()] and app.focusWindow() is root.windowHandle())


def _identify(root, point, peer, index, borrow):
    """授权根和目标行来自调用方。框架关系与行为证据只能缩小它们的范围。"""
    if (not _host(root) or QApplication.mouseButtons() or type(point) is not QPoint
            or type(index) is not int or root.findChildren(Discovered)):
        return Finding("none", "scope")
    editor = root.childAt(point)
    if editor is None or not editor.isEnabled() or not editor.hasFocus() or editor.signalsBlocked():
        return Finding("none", "hit")
    config = describe(editor)
    if not config or editor.isSliderDown():
        return Finding("none", "unsupported")
    matches = [m for m in inventory(root) if m.editor is editor]
    mapping = _mapping(root, editor)
    if len(matches) != 1 or not mapping:
        return Finding("none", "mapping")
    mapper, rows, current, delegate = mapping
    if (type(peer) is not (ValuePort if type(rows) is RecordRows else ExistingRows)
            or peer.model is not _source(rows) or not isValid(peer.model)
            or not 0 <= index < rows.rowCount() or current == index):
        return Finding("none", "scope")
    try:
        values = peer.snapshot()
    except (ValueError, RuntimeError):
        return Finding("none", "stale")
    if (editor.value() != values[current] or editor.sliderPosition() != editor.value()
            or not config.low <= values[index] <= config.high):
        return Finding("none", "stale")
    checks = calibrate(config)
    if not checks:
        return Finding("none", "untested")
    total, borrowed, external = checks
    if external == total:
        route = "style"
    elif borrowed == total and borrow is True:
        route = "borrow"
    else:
        return Finding("none", "permission" if borrowed == total else "diverged", checks)
    return Finding(route, "candidate", checks), editor, mapping, config


def discover(root, point, peer, index, *, allow_borrow=False):
    """仅在启动或实验空闲阶段调用。没有匹配证据时返回原因，不进行试写。"""
    info = _identify(root, point, peer, index, allow_borrow)
    if isinstance(info, Finding):
        return info, None
    result, editor, mapping, config = info
    return result, Discovered(root, editor, mapping, config, peer, index, result.route, issuer=_ISSUER)


class Discovered(QObject):
    """一次性绑定一个工具与一个作品对象。绑定变化后不得迁移旧手势。"""

    def __init__(self, root, editor, mapping, config, peer, index, route, *, issuer):
        if issuer is not _ISSUER:
            raise ValueError("必须通过发现入口建立绑定")
        super().__init__(root)
        self._root, self._editor, self._mapping = root, editor, mapping
        self._config, self._peer, self._index, self._route = config, peer, index, route
        self._ticket = self._last = self._handler = self.preview = None
        self._busy = self._closed = self.invalid = False
        self._origin = editor.mapTo(root, QPoint())
        self._model = QStandardItemModel(2, 1, self)
        self._delegate = QStyledItemDelegate(self)
        self._device = QPointingDevice("isolated", 9011, QInputDevice.Mouse, QPointingDevice.Generic,
                                       QInputDevice.Position, 1, 3, "independent", parent=self)
        self._links = [s.connect(self._invalidate) for s in
                       (mapping[0].currentIndexChanged, mapping[1].modelReset, editor.rangeChanged,
                        editor.destroyed, mapping[0].destroyed, mapping[1].destroyed, peer.model.destroyed)]
        self._links.extend(s.connect(self._activity) for s in
                           (editor.sliderMoved, editor.sliderPressed, editor.sliderReleased,
                            editor.valueChanged, editor.actionTriggered))
        self._native = root.windowHandle()
        for item in (editor, root, self._native):
            item.installEventFilter(self)

    def _activity(self, *_):
        """同步发布时即使外来控件变化又还原，也不能报告原端未受影响。"""
        if self._busy:
            self._invalidate()

    def _invalidate(self, *_):
        """可观察的短暂重绑、隐藏或配置变更也撤销旧资格。"""
        self.invalid = True
        if not self._busy:
            self._drop()

    def eventFilter(self, obj, event):
        """只监听范围变化，不消费用户鼠标。"""
        if isinstance(event, QMouseEvent) and self._busy:
            self._invalidate()
        if (obj is self._native and event.type() == QEvent.MouseButtonPress
                and self._root.childAt(event.position().toPoint()) is not self._editor):
            self._invalidate()
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Hide, QEvent.EnabledChange,
                            QEvent.ParentChange, QEvent.StyleChange, QEvent.FocusOut, QEvent.LayoutDirectionChange,
                            QEvent.Wheel, QEvent.KeyPress, QEvent.WindowDeactivate, QEvent.MouseButtonDblClick):
            self._invalidate()
        return False

    def _valid(self):
        """每帧从原生关联和配置重新检查，不复用旧命中结果进行重定位。"""
        w = self._editor
        return (not self._closed and not self.invalid and isValid(self) and _host(self._root) and isValid(w)
                and isValid(self._native) and self._native is self._root.windowHandle()
                and w.isEnabled() and w.isVisible() and w.hasFocus() and not w.signalsBlocked()
                and QApplication.mouseButtons() == (Qt.LeftButton if w.isSliderDown() else Qt.NoButton)
                and w.mapTo(self._root, QPoint()) == self._origin and describe(w) == self._config
                and _mapping(self._root, w) == self._mapping and isValid(self._peer.model)
                and _source(self._mapping[1]) is self._peer.model and not self._peer.model.signalsBlocked())

    def _drop(self):
        """取消不操作原生控件，不反向写入，也不发合成松手。"""
        if self._ticket is not None:
            self._peer.cancel(self._ticket)
        if self._handler and not self._handler.closed:
            self._handler.cancel()
        self._ticket = self._handler = self.preview = None

    def cancel(self, ticket):
        """只接受当前仍然有效的操作票。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return False
        self._drop()
        return True

    def begin(self, point):
        """再次按当前作品的目标值建立独立上下文。无写权限时不会投递输入。"""
        if self._busy or self._ticket is not None or not self._valid():
            return None
        ticket = self._peer.prepare(self._index)
        if ticket is None:
            return None
        self._ticket = ticket
        value = self._peer.snapshot()[self._index]
        if not self._config.low <= value <= self._config.high:
            self._drop()
            return None
        if self._route == "style":
            self._handler = HandleContext(self._editor, value)
        else:
            self._model.setData(self._model.index(1, 0), value)
            self._handler = _Slot(self._editor, self._model, self._delegate, self._device, True)
        return ticket if self._frame(ticket, "down", point) == "ok" else None

    def _primary(self):
        """比较主端可见状态和实际输入环境。"""
        app = QApplication.instance()
        return (_state(self._editor), app.focusWidget(), app.focusWindow(), app.mouseButtons(),
                app.keyboardModifiers(), QWidget.mouseGrabber(), self._mapping[0].currentIndex())

    def _frame(self, ticket, phase, point):
        """除了原生旋钮已验证的值切换，其余候选不借用主端鼠标处理器。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return "blocked"
        eligibility = self._peer.eligibility(ticket)
        if eligibility != "active":
            self._invalidate()
            return eligibility
        if (not self._valid() or type(point) is not QPoint
                or not self._root.rect().contains(point)
                or self._root.childAt(point) is not self._editor):
            self._invalidate()
            return "blocked"
        self._busy = True
        try:
            before = self._primary()
            xy = (point-self._origin).toTuple()
            if self._route == "borrow":
                self._model.setData(self._model.index(0, 0), self._editor.value())
                result = self._handler.post(phase, xy)
                value = result[0] if result is not None and result[2] == (phase != "up") else None
            else:
                value = self._handler.post(phase, xy)
            if (before != self._primary() or not self._valid() or type(value) is not int
                    or not self._peer.preview(ticket, value)):
                self.invalid = True
                return "blocked"
            self.preview = value
            return "ok"
        except Exception:
            self.invalid = True
            raise
        finally:
            self._busy = False
            if self.invalid:
                self._drop()

    def move(self, ticket, point):
        """仅更新本路草稿。"""
        return self._frame(ticket, "move", point) == "ok"

    def finish(self, ticket, point):
        """松手且完整恢复原端后，再尝试一次发布。"""
        status = self._frame(ticket, "up", point)
        if status != "ok":
            return status
        self._handler = self._ticket = self.preview = None
        return self._publish(ticket, False)

    def undo(self):
        """仅撤回本端最后一次实际提交，身份或版本不符时拒绝。"""
        if self._busy or self._last is None or self._ticket is not None or not self._valid():
            return "blocked"
        ticket, self._last = self._last, None
        return self._publish(ticket, True)

    def _publish(self, ticket, reversing):
        """用授权端口核实发布，另查映射视图及主端现场。通知后无法确定时不重试。"""
        before = self._primary()
        self._busy = True
        try:
            status = self._peer.undo_last(expected=ticket) if reversing else self._peer.commit(ticket)
            if status == "blocked":
                self.invalid = True
                return status
            if status == "committed" and not reversing:
                self._last = ticket
            if (status == "unknown" or not self._valid() or self._primary() != before
                    or self._mapping[1].index(self._index, 0).data(Qt.EditRole) != self._peer.snapshot()[self._index]):
                self.invalid = True
                return "uncertain"
            return status
        except (RuntimeError, ValueError, IndexError):
            # 原生通知可能已发出，观察失联不能再倒写或重试。
            self.invalid = True
            return "uncertain"
        finally:
            self._busy = False

    def close(self):
        """解除本次观察。主端焦点、当前行和窗口不随解绑变化。"""
        if self._busy:
            raise RuntimeError("不能在同步发布中拆除")
        if not self._closed:
            self._closed = True
            self._drop()
            for obj in (self._editor, self._root, self._native):
                if isValid(obj):
                    obj.removeEventFilter(self)
            for link in self._links:
                QObject.disconnect(link)
            self._links.clear()
            self.setParent(None)
