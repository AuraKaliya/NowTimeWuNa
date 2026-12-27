"""只观察现有 Qt 窗口。普通控件本身保存完整值时，才允许单属性发布。"""

import os
from dataclasses import dataclass

from PySide6.QtCore import (QAbstractEventDispatcher, QAbstractItemModel, QEvent, QMetaMethod, QObject, QPoint, QThread, Qt,
                            SIGNAL)
from PySide6.QtWidgets import (QAbstractSlider, QApplication, QCommonStyle, QDataWidgetMapper, QDial,
                               QScrollBar, QSlider, QWidget)
from shiboken6 import isValid

from .binding_inventory import inventory
from .repeat_context import settings
from .tool_process import ToolProcess, fits


_TOOLS = (QDial, QSlider, QScrollBar)
_INTERRUPT = (QEvent.Hide, QEvent.ParentChange, QEvent.Move, QEvent.Resize, QEvent.EnabledChange,
              QEvent.LayoutDirectionChange, QEvent.StyleChange, QEvent.WindowDeactivate)
_INPUT = (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.Wheel, QEvent.KeyPress, QEvent.FocusIn,
          QEvent.TouchBegin, QEvent.TabletPress, QEvent.ContextMenu, QEvent.DragEnter)
_UNSET = object()
_VALUE = "valueChanged(int)"


def _root():
    """不接收窗口句柄。只允许进程内唯一可见的软件离屏窗口。"""
    app = QApplication.instance()
    if (type(app) is not QApplication or app.thread() != QThread.currentThread()
            or app.platformName() != "offscreen" or os.environ.get("QT_QPA_PLATFORM") != "offscreen"):
        return None
    root = app.activeWindow()
    if (not root or root.windowHandle() is not app.focusWindow() or app.allWindows() != [root.windowHandle()]
            or not root.isVisible() or not root.isEnabled() or app.activeModalWidget() or app.activePopupWidget()):
        return None
    return root


def _signature(w):
    """记录实际层级、行程和配置。只读取框架的标准值类型，不读取业务文本。"""
    props = settings(w)
    return (w.parentWidget(), w.mapTo(w.window(), QPoint()), w.size(), w.style(), w.devicePixelRatioF(),
            w.layoutDirection(), props)


def _trigger_signals(w):
    """列举本类及基类的工具信号，使用元对象实际签名。"""
    meta = w.metaObject()
    for i in range(QAbstractSlider.staticMetaObject.methodOffset(), meta.methodCount()):
        method = meta.method(i)
        if method.methodType() == QMetaMethod.Signal:
            yield bytes(method.methodSignature()).decode("ascii")


def _tool_status(w, links=None):
    """发现额外连接即拒绝。只容许能逐一验证仍然有效的自有订阅，不能推测未知回调安全。"""
    root = _root()
    if not root or not isValid(w) or w.window() is not root or type(w) not in _TOOLS:
        return "scope"
    if (not w.isVisible() or not w.isEnabled() or w.signalsBlocked() or not w.hasTracking()
            or w.minimum() >= w.maximum() or w.isSliderDown() or w.sliderPosition() != w.value()
            or w.repeatAction() != QAbstractSlider.SliderNoAction
            or QAbstractEventDispatcher.instance().registeredTimers(w)
            or w.hasFocus() or QWidget.mouseGrabber() is w):
        return "active"
    prop = w.metaObject().userProperty()
    if (not fits(w) or not prop.isReadable() or not prop.isWritable() or prop.name() != "value"
            or prop.typeName() != "int" or prop.isBindable() or w.findChildren(QWidget)
            or w.style() is not QApplication.style() or type(w.style()) is not QCommonStyle
            or QApplication.instance().styleSheet() or w.styleSheet()):
        return "unsupported"
    if links is not None and not all(links.values()):
        return "detached"
    for signature in _trigger_signals(w):
        expected = int(links is not None and signature in links)
        if w.receivers(SIGNAL(signature)) != expected:
            return "listener"
    return "ready"


def _admissible(w, links=None):
    """属性写入不能代替真实数据源。树外可见映射也必须排除。"""
    status = _tool_status(w, links)
    if status != "ready":
        return status
    try:
        scan = inventory()
    except RuntimeError:
        return "unknown"
    if scan.incomplete:
        return "unknown"
    if any(m.mappedSection(w) >= 0 for m in scan.mappers):
        return "mapped"
    # 映射器可能只单向刷新控件。即使控件本身无监听也不能视作底层模型。
    app = QApplication.instance()
    roots = (app, *app.topLevelWidgets(), *app.allWindows())
    if any(m.mappedSection(w) >= 0 for node in roots for m in node.findChildren(QDataWidgetMapper)):
        return "mapped"
    # 原生模型与编辑器的关系并非都能逆向枚举，只有控件自持值的表单在本路径内。
    if any(node.findChildren(QAbstractItemModel) for node in roots):
        return "model"
    return "ready"


@dataclass(frozen=True, eq=False)
class Candidate:
    """同一窗口内一次观察的对象，记录不携带写权。"""
    root: QWidget
    tool: QAbstractSlider
    point: QPoint
    initial: int
    signature: tuple
    status: str


def inspect_point(point):
    """按当前几何命中已有控件。无需传入控件名称、模型、派生 Application 或登记表。"""
    return _hit(point, _admissible)


def _hit(point, inspect):
    """复用几何命中。数据源路径直接核对真实映射，避免先按无映射表单重复扫描。"""
    root = _root()
    if not root or type(point) is not QPoint or not root.rect().contains(point):
        return None
    w = root.childAt(point)
    if type(w) not in _TOOLS:
        return None
    return Candidate(root, w, QPoint(point), w.value(), _signature(w), inspect(w))


def _input_state():
    """发布前后分别查原端，避免把主端抓取的变化误认为第二路完成。"""
    app = QApplication.instance()
    return (app.focusWindow(), app.focusWidget(), QWidget.mouseGrabber(), app.mouseButtons(),
            app.keyboardModifiers())


def _others(root, w):
    """只核对同窗其余公开工具状态，不靠事件投递结果确定成功。"""
    return tuple((v, v.value(), v.sliderPosition(), v.isSliderDown(), v.repeatAction())
                 for v in root.findChildren(QAbstractSlider) if v is not w and type(v) in _TOOLS)


class _GestureGuard(QObject):
    """共用原端优先、范围复查和观察生命周期，写入与取消由具体入口提供。"""

    def __init__(self, candidate, cancel):
        super().__init__()
        self.origin, self.tool = candidate, candidate.tool
        self._cancel = cancel
        # 销毁回调只保留本笔票和进程。旧控制器不能取消进程后续接受的其它手势。
        self._lease = lease = [None]
        self.destroyed.connect(lambda *_: cancel(lease[0]) if lease[0] is not None else None)
        self._ticket = self._undo = None
        self._busy = False
        self._closed = False
        self._expected = self._heard = None
        self._owner = None
        self._confirmed = False
        self._current = candidate.initial
        self.status = "ready"
        self._links = {_VALUE: self.tool.valueChanged.connect(self._changed),
                       "rangeChanged(int,int)": self.tool.rangeChanged.connect(self._interrupt),
                       "sliderPressed()": self.tool.sliderPressed.connect(self._interrupt)}
        self._destroy = self.tool.destroyed.connect(self._interrupt)
        self._app = QApplication.instance()
        self._app.installEventFilter(self)

    def _changed(self, value):
        """即使立即改回，只要有可见变更就撤销本路旧资格。"""
        if self._expected is None or self._expected != value or self._heard is not None:
            self._interrupt()
        else:
            self._heard = value

    def _interrupt(self, *_):
        """不能把用户变更或已失效的操作重新当作新授权。"""
        if not self._closed:
            self._stop("uncertain" if self._expected is not None else "interrupted")

    def _stop(self, reason):
        """释放观察和私有手势，不接触用户按键和控件值。"""
        if not self._closed:
            self.status, self._closed = reason, True
            self._app.removeEventFilter(self)
            for link in (*self._links.values(), self._destroy):
                if link:
                    QObject.disconnect(link)
            self._lease[0] = None
            if self._ticket is not None:
                self._cancel(self._ticket)
            self._ticket = self._undo = None

    def close(self):
        """明确放弃预演或撤回资格。已发布的值保持不变。"""
        if self._busy:
            raise RuntimeError("同步调用中不能解绑")
        self._stop("closed")

    def _valid(self, point=_UNSET):
        """每帧和实际写入前核对同一对象、配置、来源及授权状态。"""
        c, w = self.origin, self.tool
        if self._closed or not isValid(self):
            return False
        if (_root() is not c.root or not isValid(w) or _signature(w) != c.signature
                or w.value() != self._current or c.root.childAt(c.point) is not w):
            self._stop("stale")
            return False
        # 过滤器可能在 QWindow 收到按下、控件尚未收件时重入。
        # 未见证另一个原生工具已按住时，不能把全局左键解释成无关输入。
        other = self._owner
        if self._app.mouseButtons():
            if (self._app.mouseButtons() != Qt.LeftButton or other is None or not isValid(other)
                    or other.window() is not c.root or other is w or not other.isVisible() or not other.isEnabled()):
                self._stop("takeover")
                return False
            # 离开单步按钮会暂停重复，但不会结束这次原生按住。只承认已经实际启动的原端。
            if not self._confirmed:
                self._confirmed = (other.isSliderDown() or other.repeatAction() != QAbstractSlider.SliderNoAction)
            if not self._confirmed:
                self._stop("takeover")
                return False
        status = self._eligibility(w)
        if status != "ready":
            self._stop(status)
            return False
        if point is not _UNSET and (type(point) is not QPoint or not c.root.rect().contains(point)
                                  or c.root.childAt(point) not in (None, w)
                                  or not w.rect().adjusted(-63, -63, 63, 63).contains(w.mapFrom(c.root, point))):
            self._stop("miss")
            return False
        return True

    def eventFilter(self, obj, event):
        """只监听离屏应用，绝不拦截主端输入。私有计时器始终处于独立进程。"""
        kind = event.type()
        if self._closed:
            return False
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease):
            if isValid(self.origin.root) and obj is self.origin.root.windowHandle():
                hit = self.origin.root.childAt(event.position().toPoint())
                self._owner = None
                self._confirmed = False
                if kind != QEvent.MouseButtonRelease:
                    if hit is self.tool:
                        self._interrupt()
                    elif type(hit) in _TOOLS:
                        self._owner = hit
        if obj is self.tool and kind in _INPUT:
            self._interrupt()
        elif (obj is self.tool or obj is self.origin.root) and kind in _INTERRUPT:
            self._interrupt()
        return False


class FormGesture(_GestureGuard):
    """单笔操作，用户可在另一个控件按住、移动、释放。第二路只写获准对象的原生值属性。"""

    def __init__(self, candidate, *, process, authorized=None):
        if (type(process) is not ToolProcess or type(candidate) is not Candidate or candidate.status != "ready" or authorized is not candidate.tool
                or _root() is not candidate.root or not isValid(candidate.tool)
                or candidate.root.childAt(candidate.point) is not candidate.tool
                or _admissible(candidate.tool) != "ready" or candidate.tool.value() != candidate.initial
                or _signature(candidate.tool) != candidate.signature):
            raise ValueError("需要准确授权的同一份空闲控件观察")
        super().__init__(candidate, lambda t: process.advance(t, "cancel"))
        self._process = process

    def _eligibility(self, w):
        """无底层模型的属性路径必须在每次使用前核对。"""
        return _admissible(w, self._links)

    @property
    def preview(self):
        """返回当前仍获授权的私有预演结果。"""
        if not self._ticket or self._busy or not self._valid():
            return None
        value = self._process.advance(self._ticket, "sample")
        if value is None:
            self._stop("lost")
        return value

    def begin(self):
        """只在独立进程的原生窗口中按下。"""
        if self._busy or self._ticket is not None or self._undo is not None or not self._valid():
            return None
        self._busy = True
        try:
            self._ticket = self._process.start(self.tool, self.tool.mapFrom(self.origin.root, self.origin.point))
            self._lease[0] = self._ticket
            if self._ticket is None or not self._valid():
                self._stop("rejected")
                return None
            return self._ticket
        finally:
            self._busy = False

    def _frame(self, ticket, phase, point):
        """只在当前授权几何内移动和释放，拒绝向其它对象重新定位。"""
        if self._busy or ticket is None or ticket is not self._ticket or not self._valid(point):
            return None
        self._busy = True
        try:
            result = self._process.advance(ticket, phase, self.tool.mapFrom(self.origin.root, point))
            if result is None or not self._valid():
                self._stop("lost")
                return None
            return result
        finally:
            self._busy = False

    def move(self, ticket, point):
        """本次移动不发布原件。"""
        return self._frame(ticket, "move", point) is not None

    def cancel(self, ticket):
        """一次性放弃当前手势。"""
        if self._busy or ticket is None or ticket is not self._ticket:
            return False
        self._stop("cancelled")
        return True

    def finish(self, ticket, point):
        """一张有效票最多写入一次，松手后先退出私有原生工具。"""
        value = self._frame(ticket, "up", point)
        if value is None:
            return "blocked"
        self._ticket = self._lease[0] = None
        status = self._publish(value)
        if status == "property_written":
            self._undo = ticket
        return status

    def undo(self, ticket):
        """使用本人最后一笔票据撤回，不能覆盖用户的新值。"""
        if self._busy or ticket is None or ticket is not self._undo or not self._valid():
            return "blocked"
        self._undo = None
        result = self._publish(self.origin.initial)
        self._stop("reversed" if result == "property_written" else result)
        return result

    def _publish(self, value):
        """唯一原件写点。校验自身有效监听及零额外工具订阅，禁止补偿写入。"""
        if not self._valid() or type(value) is not int or not self.tool.minimum() <= value <= self.tool.maximum():
            self._stop("blocked")
            return "blocked"
        if value == self._current:
            self._stop("unchanged")
            return "unchanged"
        self._busy = True
        before = _input_state(), _others(self.origin.root, self.tool)
        self._heard, self._expected = None, value
        try:
            prop = self.tool.metaObject().userProperty()
            if not self._valid():
                return "blocked"
            self._current = value
            ok = prop.write(self.tool, value)
            if (not ok or self._closed or self._heard != value or not self._valid()
                    or self.tool.value() != value or self.tool.sliderPosition() != value
                    or before != (_input_state(), _others(self.origin.root, self.tool))):
                self._stop("uncertain")
                return "uncertain"
            return "property_written"
        except RuntimeError:
            self._stop("uncertain")
            return "uncertain"
        finally:
            self._heard = self._expected = None
            self._busy = False
