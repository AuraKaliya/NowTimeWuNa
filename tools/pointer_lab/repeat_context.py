"""离屏原生数值工具手势。隐藏的同型子控件独自接收本地事件并保有 Qt 自己的重复计时器。"""

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QThread, Qt
from PySide6.QtGui import QInputDevice, QPointingDevice
from PySide6.QtWidgets import (QAbstractSlider, QApplication, QCommonStyle, QDial, QScrollBar, QSlider,
                               QStyle, QStyleOptionSlider, QWidget)
from shiboken6 import isValid

from .handle_context import _point
from .native_slot import _mouse


_PARTS = (QStyle.SC_ScrollBarAddLine, QStyle.SC_ScrollBarSubLine, QStyle.SC_ScrollBarAddPage,
          QStyle.SC_ScrollBarSubPage, QStyle.SC_ScrollBarSlider)
_NO_REPEAT = QScrollBar.SliderAction.SliderNoAction
_INTERRUPTS = (QEvent.Hide, QEvent.Resize, QEvent.Move, QEvent.ParentChange, QEvent.EnabledChange,
               QEvent.WindowDeactivate, QEvent.StyleChange, QEvent.LayoutDirectionChange, QEvent.Wheel,
               QEvent.KeyPress, QEvent.MouseButtonDblClick)


_TOOLS = (QDial, QSlider, QScrollBar)


def settings(tool):
    """只复制原生工具可读写的设置。当前值、临时位置和按住状态属于不同手势。"""
    meta = tool.metaObject()
    props = (meta.property(i) for i in range(QAbstractSlider.staticMetaObject.propertyOffset(),
                                            meta.propertyCount()))
    return tuple((prop.name(), prop.read(tool)) for prop in props
                 if prop.name() not in ("sliderPosition", "sliderDown", "value")
                 and prop.isReadable() and prop.isWritable())


def _configuration(bar):
    """记录授权控件的上下文，不把主端目前的取值、抓取、键盘焦点归属当作配置。"""
    app = QApplication.instance()
    if (not isinstance(app, QApplication) or app.platformName() != "offscreen"
            or app.thread() != QThread.currentThread() or type(bar) not in _TOOLS or not isValid(bar)
            or not bar.isVisible() or not bar.isEnabled() or bar.isWindow()
            or not bar.hasTracking() or bar.minimum() >= bar.maximum()
            or type(bar.style()) is not QCommonStyle or bar.style() is not app.style()
            or app.styleSheet() or bar.styleSheet()):
        return None
    root = bar.window()
    if (root.windowHandle() is not app.focusWindow() or app.allWindows() != [root.windowHandle()]):
        return None
    return (root, bar.parentWidget(), bar.mapTo(root, QPoint()), bar.geometry(), bar.style(),
            bar.layoutDirection(), settings(bar), bar.devicePixelRatioF())


def _copy(bar, initial):
    """创建普通隐藏子控件，不显示、不获取窗口句柄、不接入主端模型和焦点链。"""
    holder = QWidget()
    holder.hide()
    holder.setAttribute(Qt.WA_DontShowOnScreen)
    holder.resize(bar.parentWidget().size())
    editor = type(bar)(holder)
    editor.hide()
    editor.setFocusPolicy(Qt.NoFocus)
    editor.setAttribute(Qt.WA_NoMousePropagation)
    editor.setAttribute(Qt.WA_DontShowOnScreen)
    editor.setGeometry(bar.geometry())
    editor.setLayoutDirection(bar.layoutDirection())
    # 仅实例化上方列出的 Qt 标准类。用原生属性复制配置，不复制 QObject 连接或活动手势。
    for name, value in settings(bar):
        if not editor.setProperty(name, value):
            holder.deleteLater()
            raise ValueError("不能完整复用工具设置")
    editor.setValue(initial)
    editor.ensurePolished()
    if settings(editor) != settings(bar) or editor.value() != initial:
        holder.deleteLater()
        raise ValueError("私有原生工具配置不一致")
    return holder, editor


class RepeatContext(QObject):
    """一笔独立手势。调用者只在正常释放后使用结果，取消或失效时丢弃自己的预览。"""

    def __init__(self, bar, initial_value):
        super().__init__()
        self._bar = bar
        self._config = _configuration(bar)
        self._value = initial_value
        self._holder = self.editor = None
        self.closed = self.held = self._busy = False
        self.reason = ""
        if (not self._config or type(initial_value) is not int
                or not bar.minimum() <= initial_value <= bar.maximum()):
            self.closed, self.reason = True, "unsupported"
            return
        self._device = QPointingDevice("preview", 29001, QInputDevice.Mouse, QPointingDevice.Generic,
                                       QInputDevice.Position, 1, 3, "private", parent=self)
        self._holder, self.editor = _copy(bar, initial_value)
        self.editor.installEventFilter(self)
        self.editor.valueChanged.connect(self._sample)
        self.destroyed.connect(self._holder.deleteLater)
        self._links = [bar.rangeChanged.connect(self._lost)]
        self._root = bar.window()
        for watched in (self._root, bar):
            watched.installEventFilter(self)
            self._links.append(watched.destroyed.connect(self._lost))

    def _sample(self, value):
        """定时器产生的原生变化和即时变化走同一只读出口。"""
        if not self.closed:
            self._value = value

    @property
    def value(self):
        """返回最后观察到的本路值，释放后仍可查阅。"""
        return self._value

    @property
    def live(self):
        """确认原控件、样式、归属和隐藏实例仍然匹配。"""
        e = self.editor
        return (not self.closed and all(self._links) and self._config == _configuration(self._bar)
                and isValid(e) and settings(e) == self._config[-2]
                and e.isHidden() and not e.isVisible() and e.isEnabled()
                and isValid(self._holder) and self._holder.isHidden() and self._holder.windowHandle() is None
                and e.parentWidget() is self._holder and e.windowHandle() is None and not e.signalsBlocked()
                and e.geometry() == self._bar.geometry() and e.value() == self.value)

    def _lost(self, *_):
        """宿主上下文有变化时立即停止旧手势。"""
        self._stop("stale")

    def _stop(self, reason):
        """停止隐藏实例的原生重复并排队销毁。不得向主端补发任何鼠标事件。"""
        if self.closed:
            return
        self.held, self.closed, self.reason = False, True, reason
        for watched in (self._bar, self._root):
            if isValid(watched):
                watched.removeEventFilter(self)
        for link in self._links:
            if link:
                QObject.disconnect(link)
        self._links.clear()
        if isValid(self.editor):
            self.editor.setRepeatAction(_NO_REPEAT)
            self.editor.deleteLater()
        if isValid(self._holder):
            self._holder.deleteLater()

    def cancel(self):
        """不发布本路值，停止计时，不触动主窗口的按钮缓存。"""
        self._stop("cancelled")

    def eventFilter(self, obj, event):
        """只在本路计时器送达前核实资格。绝不吞掉主端事件。"""
        kind = event.type()
        if obj is self.editor:
            if kind == QEvent.Timer and not self.live:
                self._lost()
                return True
            if kind == QEvent.Show:
                self._lost()
        elif not self.closed and kind in _INTERRUPTS:
            self._lost()
        return False

    def _option(self):
        """只在私有控件上初始化样式选项。"""
        opt = QStyleOptionSlider()
        self.editor.initStyleOption(opt)
        return opt

    def part_rect(self, part):
        """返回第二路当前值对应的原生子部件矩形。"""
        if not self.live or type(self.editor) is not QScrollBar or part not in _PARTS:
            return QRect()
        return self.editor.style().subControlRect(QStyle.CC_ScrollBar, self._option(), part, self.editor)

    def hit_test(self, point):
        """按下前同时检查真实窗口命中与虚拟值对应的样式子部件。"""
        p = _point(point)
        if not self.live or p is None or not self._bar.rect().contains(p):
            return False
        if self._root.childAt(self._bar.mapTo(self._root, p)) is not self._bar:
            return False
        if type(self.editor) is QDial:
            return True
        if type(self.editor) is QSlider:
            hit = self.editor.style().hitTestComplexControl(QStyle.CC_Slider, self._option(), p, self.editor)
            return hit in (QStyle.SC_SliderHandle, QStyle.SC_SliderGroove)
        part = self.editor.style().hitTestComplexControl(QStyle.CC_ScrollBar, self._option(), p, self.editor)
        return part in _PARTS and self.part_rect(part).contains(p)

    def post(self, phase, point):
        """接收本控件局部整点。每次仅送达一个事件，长按交由真实 Qt 事件循环推进。"""
        if self.closed or self._busy:
            return None
        if not self.live:
            return self._stop("stale")
        if type(phase) is not str or phase not in (("move", "up") if self.held else ("down",)):
            return self._stop("phase")
        p = _point(point)
        if p is None or not self._root.rect().translated(-self._config[2]).contains(p):
            return self._stop("point")
        if phase == "down" and not self.hit_test(p):
            return self._stop("miss")
        app = QApplication.instance()
        before = (app.focusWindow(), app.focusWidget(), app.mouseButtons(), QWidget.mouseGrabber())
        self._busy = True
        try:
            event = _mouse(self.editor, self._device, phase, p.toTuple())
            app.sendEvent(self.editor, event)
            if (not self.live or not event.isAccepted()
                    or before != (app.focusWindow(), app.focusWidget(), app.mouseButtons(), QWidget.mouseGrabber())):
                return self._stop("unverified")
            if phase == "up":
                if self.editor.repeatAction() != _NO_REPEAT or self.editor.isSliderDown():
                    return self._stop("unverified")
                self._stop("released")
            else:
                self.held = True
            return self.value
        except Exception:
            self._stop("error")
            raise
        finally:
            self._busy = False
