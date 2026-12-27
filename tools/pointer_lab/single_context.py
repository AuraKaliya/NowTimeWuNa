"""单活动槽的帧间切换。只对受控离屏宿主声明的无副作用值工具开放。"""

from contextlib import contextmanager
from math import isfinite
import os

from PySide6.QtCore import QEvent, QObject, QPointF, QSignalBlocker, QThread, Slot
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtQuick import QQuickWindow
from shiboken6 import isValid


def _finite(p):
    """只接受有效二维位置，工具输出也要复核。"""
    return isinstance(p, QPointF) and isfinite(p.x()) and isfinite(p.y())


def _properties(tool):
    """仅交换直接声明的公开值，不复制 QObject、信号连接、设备或共享引用。"""
    meta = tool.metaObject()
    # PySide 在创建包装对象时会附上生命周期标记。其它额外属性不在状态协议内。
    if (meta.superClass().className() != "QObject" or tool.children()
            or any(bytes(k) != b"_PySideInvalidatePtr" for k in tool.dynamicPropertyNames())):
        raise ValueError("工具有未声明的父类状态或动态状态")
    fields = tuple(meta.property(i) for i in range(meta.propertyOffset(), meta.propertyCount()))
    if not fields or any(not p.isReadable() or not p.isWritable() or not p.hasNotifySignal()
                         or p.typeName() not in ("QPointF", "bool", "int", "double") for p in fields):
        raise ValueError("状态不能按值独立还原")
    return fields


class MouseDispatch(QGuiApplication):
    """记录原生鼠标派发的外层边界，不替换、不重放窗口收到的事件。"""

    mouse_depth = 0

    def notify(self, receiver, event):
        """禁止在用户鼠标处理函数或其同步回调内借用工具。"""
        if not isinstance(event, QMouseEvent):
            return super().notify(receiver, event)
        self.mouse_depth += 1
        try:
            return super().notify(receiver, event)
        finally:
            self.mouse_depth -= 1


class SingleContext(QObject):
    """单个 Qt 值工具和单一原生 MouseArea。宿主须在接收输入前保证状态集完整、同步且无外部写入。"""

    def __init__(self, window, store, refresh, *, value_only=False):
        super().__init__()
        app = QGuiApplication.instance()
        if (value_only is not True or not callable(refresh) or not isinstance(window, QQuickWindow)
                or not isValid(window) or not isinstance(app, MouseDispatch) or app.mouse_depth
                or app.thread() != QThread.currentThread()
                or app.platformName() != "offscreen" or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or any(os.environ.get(k) != "software" for k in ("QSG_RHI_BACKEND", "QT_QUICK_BACKEND"))
                or app.allWindows() != [window] or app.focusWindow() is not window or app.mouseButtons()
                or window.mouseGrabberItem()):
            raise ValueError("只允许在单窗口软件离屏宿主空闲时预先登记")
        objects = window.findChildren(QObject)
        tools = [o for o in objects if o.metaObject().indexOfMethod("step(int,QPointF)") >= 0]
        areas = [o for o in objects if o.inherits("QQuickMouseArea")]
        if len(tools) != 1 or len(areas) != 1 or any(isinstance(o, SingleContext) for o in objects):
            raise ValueError("需要唯一值工具和原鼠标接收端")
        self._window, self._tool, self._area = window, tools[0], areas[0]
        layers = [i for i in window.contentItem().childItems() if i is not self._area]
        if len(layers) != 1 or self._area.property("pressed") or self._tool.signalsBlocked():
            raise ValueError("需要明确的图层与空闲的接收器")
        self._primary = None
        self._layer = layers[0]
        self._items = tuple(self._layer.childItems())
        self._fields = _properties(self._tool)
        self._idle = self._read()
        self._store, self._refresh = store, refresh
        self._refreshing = None
        self._ticket = self._draft = self._index = self._last = self._origin = None
        self._busy = self._closed = self.unknown = False
        self.preview = None
        if self._positions() != store.snapshot() or not self._valid():
            raise ValueError("图元与登记顺序不一致")
        self.setParent(window)
        window.installEventFilter(self)
        self._links = [self._area.pressedChanged.connect(self._pressed)]
        for sig in (window.activeChanged, self._layer.childrenChanged, self._layer.parentChanged,
                    self._layer.xChanged, self._layer.yChanged, self._layer.scaleChanged,
                    self._layer.rotationChanged, self._area.visibleChanged, self._area.enabledChanged,
                    self._area.xChanged, self._area.yChanged, self._area.scaleChanged, self._area.rotationChanged,
                    self._area.parentChanged, self._layer.enabledChanged, self._layer.visibleChanged):
            self._links.append(sig.connect(self._lost))
        for item in self._items:
            for sig in (item.xChanged, item.yChanged, item.visibleChanged, item.enabledChanged,
                        item.widthChanged, item.heightChanged, item.parentChanged, item.rotationChanged,
                        item.scaleChanged, item.zChanged, item.opacityChanged):
                self._links.append(sig.connect(self._changed))

    def _positions(self):
        """核对视图实际位置。"""
        return tuple(p.position().toTuple() for p in self._items)

    def _read(self):
        """按元对象顺序读一帧可还原状态，不靠业务字段名识别手势。"""
        values = tuple(p.read(self._tool) for p in self._fields)
        if not all(type(v) in (bool, int) or type(v) is float and isfinite(v) or _finite(v) for v in values):
            raise RuntimeError("工具状态不是有限值")
        return values

    def _load(self, values):
        """逐项还原并重新读回，拒绝静默钳位或缺失字段。"""
        for field, value in zip(self._fields, values, strict=True):
            if not field.write(self._tool, value):
                raise RuntimeError("状态写入失败")
        if self._read() != values:
            raise RuntimeError("状态还原不一致")

    def _valid(self):
        """窗口、接收者和图元身份必须与初次授权相同。"""
        app, w = QGuiApplication.instance(), self._window
        return (not self._closed and not self.unknown and isValid(self) and app and not app.mouse_depth
                and app.thread() == QThread.currentThread()
                and all(isValid(i) for i in (w, self._tool, self._area, self._layer, *self._items))
                and app.focusWindow() is w and app.allWindows() == [w] and w.isVisible()
                and self._area.isEnabled() and self._area.isVisible()
                and self._layer.isEnabled() and self._layer.isVisible()
                and not self._area.signalsBlocked() and not self._layer.signalsBlocked()
                and not any(i.signalsBlocked() for i in self._items)
                and self._area.parentItem() is w.contentItem() and self._layer.parentItem() is w.contentItem()
                and all(self._layer.mapFromItem(self._area, p) == p for p in
                        (QPointF(), QPointF(w.width(), 0), QPointF(0, w.height())))
                and tuple(self._layer.childItems()) == self._items and not self._tool.signalsBlocked()
                and ((self._primary in self._items) if self._area.property("pressed") else self._primary is None)
                and self._tool in w.findChildren(QObject)
                and w.mouseGrabberItem() is (self._area if self._area.property("pressed") else None))

    def eventFilter(self, watched, event):
        """原始鼠标事件只观察。主端收件期间失去通知能力，不能等恢复后续用旧草稿。"""
        if watched is self._window and isinstance(event, QMouseEvent):
            if self._busy or self._area.signalsBlocked() or self._layer.signalsBlocked():
                self._lost()
            elif event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and self._ticket:
                point = self._layer.mapFromScene(event.position())
                if self._layer.childAt(*point.toTuple()) is self._items[self._index]:
                    self._drop()
        return False

    @Slot()
    def _pressed(self):
        """主端按下即取走对应对象。观察不改变事件、焦点、抓取或信号参数。"""
        if self._busy:
            self._lost()
        if not self._area.property("pressed"):
            self._primary = None
            return
        # 依据原生按下时的命中保留对象，续拖越过其它图元不转移所有权。
        pos = QPointF(self._area.property("mouseX"), self._area.property("mouseY"))
        p = self._layer.mapFromItem(self._area, pos)
        self._primary = self._layer.childAt(p.x(), p.y())
        if self._ticket is not None and self._primary is self._items[self._index]:
            self._drop()

    @Slot()
    def _changed(self):
        """工具帧内任何宿主写入均违反契约。帧间同一对象被改动后旧票立即失效。"""
        if self._busy:
            if self.sender() is not self._refreshing:
                self._lost()
        elif self._ticket is not None and self.sender() is self._items[self._index]:
            self._drop()

    @Slot()
    def _lost(self):
        """不确定就终止第二路，不对宿主补发任何鼠标事件。"""
        self.unknown = True
        self._drop()

    def _drop(self):
        """只放弃未发布的位置和私有值状态。"""
        if self._ticket is not None:
            self._store.cancel(self._ticket)
        self._draft = self._ticket = self._origin = self._index = self.preview = None

    @contextmanager
    def _exchange(self):
        """仅在同步调用期间借用工具的一份状态。不能在此区间处理事件队列。"""
        tool = self._tool
        saved = self._read()
        before = self._environment()
        self._busy = True
        try:
            with QSignalBlocker(tool):
                try:
                    self._load(self._draft)
                    yield
                    self._draft = self._read()
                finally:
                    self._load(saved)
            if before != self._environment() or not self._valid():
                raise RuntimeError("工具帧越过输入或作品边界")
        except Exception:
            self._lost()
            raise
        finally:
            self._busy = False

    def _appearance(self):
        """位置以外的基本视图属性不能被工具或刷新联动改写。不覆盖任意宿主业务数据。"""
        return tuple((item.size(), item.opacity(), item.rotation(), item.scale(), item.z(),
                      item.isVisible(), item.isEnabled(), item.property("color")) for item in self._items)

    def _environment(self):
        """前后核对主端抓取、选择、输入缓存及窗口几何。"""
        return (self._window.mouseGrabberItem(), self._window.activeFocusItem(), self._primary,
                self._area.property("pressed"), QGuiApplication.mouseButtons(),
                QGuiApplication.keyboardModifiers(), self._appearance(), self._positions())

    def begin(self, point):
        """按坐标命中一个未被主端占用的图元。还未落笔，随时可以取消。"""
        if not self._valid() or self._busy or self._ticket is not None or not _finite(point):
            return None
        p = self._layer.mapFromScene(point)
        target = self._layer.childAt(p.x(), p.y())
        if (target not in self._items or target is self._primary or not target.isEnabled()
                or not target.isVisible() or self._window.contentItem().childAt(*point.toTuple()) is not self._area):
            return None
        idx = self._items.index(target)
        ticket = self._store.prepare(idx)
        if ticket is None:
            return None
        self._ticket, self._index = ticket, idx
        self._draft = self._idle
        self._origin = target.position()
        if self._origin.toTuple() != self._store.snapshot()[idx]:
            self._drop()
            return None
        return ticket if self._step(ticket, 0, point) else None

    def _step(self, ticket, phase, point):
        """由同一个原生 Qt 对象执行宿主的值运算。工具只返回平移量，位置先交给本路草稿。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return False
        if (not self._valid() or not _finite(point) or self._primary is self._items[self._index]
                or not self._window.contentItem().contains(point)):
            self._drop()
            return False
        with self._exchange():
            delta = self._tool.step(phase, self._layer.mapFromScene(point))
            if not _finite(delta):
                raise RuntimeError("工具没有返回有限位移")
        pos = self._origin + delta
        if not self._store.preview(ticket, *pos.toTuple()):
            self._drop()
            return False
        self.preview = self._index, pos.toTuple()
        return True

    def move(self, ticket, point):
        """继续本端手势，不改变用户看到的图元。"""
        return self._step(ticket, 1, point)

    def cancel(self, ticket):
        """取消无需把主端拖回原位，也不产生反向历史。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return False
        self._drop()
        return True

    def finish(self, ticket, point):
        """仅发布已核验的本端目标，是否成功由事务层实际确认。"""
        if not self._step(ticket, 2, point):
            return "blocked"
        idx = self._index
        self._draft = self._ticket = self._origin = self._index = self.preview = None
        return self._publish(idx, lambda: self._store.commit(ticket), ticket)

    def _publish(self, idx, submit, remember):
        """存储提交与视图刷新在一次调用内完成。提交后刷新失败不得冒充未执行。"""
        self._busy = True
        status = "unknown"
        try:
            before = self._environment()
            saved = self._read()
            status = submit()
            if status == "committed":
                self._last = (idx, remember) if remember is not None else None
                self._refreshing = self._items[idx]
                self._refresh(idx)
                expected = list(before[-1])
                expected[idx] = self._store.snapshot()[idx]
                if (not self._valid() or self._environment() != (*before[:-1], tuple(expected))
                        or self._read() != saved):
                    raise RuntimeError("视图与存储不一致")
            elif status == "unknown":
                self._lost()
            return status
        except Exception:
            self._lost()
            return "committed_unverified" if status == "committed" else "unknown"
        finally:
            self._refreshing = None
            self._busy = False

    def undo_last(self):
        """只允许本路最近一笔的受版本保护逆操作。用户当前持有该对象时禁止。"""
        if (self._busy or self._ticket or self._last is None or not self._valid()
                or self._items[self._last[0]] is self._primary
                or self._items[self._last[0]].position().toTuple() != self._store.snapshot()[self._last[0]]):
            return "blocked"
        (idx, ticket), self._last = self._last, None
        return self._publish(idx, lambda: self._store.undo_last(expected=ticket), None)

    def close(self):
        """卸载不影响用户仍在进行的手势。"""
        if self._busy or self._closed:
            raise RuntimeError("工具正在调用或已卸载")
        self._drop()
        for connection in self._links:
            QObject.disconnect(connection)
        self._links.clear()
        self._window.removeEventFilter(self)
        self._closed = True
        self.setParent(None)
