"""离屏实验用单滑块交互上下文。只向原控件查询样式，将虚拟端手势状态保留在控件外。"""

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QThread, Qt
from PySide6.QtWidgets import QApplication, QCommonStyle, QSlider, QStyle, QStyleOptionSlider
from shiboken6 import isValid


def _point(point):
    """仅接受本控件坐标系中的整点。"""
    if type(point) is QPoint:
        return QPoint(point)
    if type(point) in (list, tuple) and len(point) == 2 and all(
            type(n) is int and -(2**31) <= n < 2**31 for n in point):
        return QPoint(*point)
    return None


@dataclass
class _Track:
    """原样式的手柄与行程。变化检测不包含主端正在改变的数值和按下状态。"""

    option: QStyleOptionSlider
    handle: QRect
    window: QRect
    origin: int
    span: int
    absolute: bool
    signature: tuple

    def axis(self, point):
        """沿滑块真实朝向读数。"""
        return point.x() if self.option.orientation == Qt.Horizontal else point.y()

    def mapped(self, point, offset):
        """由 Qt 处理方向、取整和边界，offset 为按下点相对手柄起点的偏移。"""
        o = self.option
        return QStyle.sliderValueFromPosition(o.minimum, o.maximum, self.axis(point) - offset - self.origin,
                                              self.span, o.upsideDown)


def _read(w, value):
    """只读原控件与原样式。仅放行自建软件离屏窗口内的标准连续跟踪滑块。"""
    app = QApplication.instance()
    if (type(w) is not QSlider or not isValid(w) or type(value) is not int or not app
            or app.thread() != QThread.currentThread() or app.platformName() != "offscreen"
            or not w.isEnabled() or not w.isVisible() or not w.hasTracking()
            or not w.minimum() <= value <= w.maximum() or w.minimum() == w.maximum()):
        return None
    root = w.window()
    style = w.style()
    if (type(style) is not QCommonStyle or app.focusWindow() is not root.windowHandle()
            or sum(win.isVisible() for win in app.topLevelWindows()) != 1):
        return None
    opt = QStyleOptionSlider()
    w.initStyleOption(opt)
    opt.sliderPosition = opt.sliderValue = value
    opt.activeSubControls = QStyle.SC_None
    opt.state &= ~(QStyle.State_Sunken | QStyle.State_MouseOver)
    handle = style.subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, w)
    groove = style.subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, w)
    absolute = bool(style.styleHint(QStyle.SH_Slider_AbsoluteSetButtons, opt, w) & Qt.LeftButton.value)
    if not absolute and not style.styleHint(QStyle.SH_Slider_PageSetButtons, opt, w) & Qt.LeftButton.value:
        return None
    if opt.orientation == Qt.Horizontal:
        origin, span = groove.x(), groove.width() - handle.width()
    else:
        origin, span = groove.y(), groove.height() - handle.height()
    if groove.isEmpty() or handle.isEmpty() or span <= 0:
        return None
    window = root.rect().translated(-w.mapTo(root, QPoint()))
    signature = (root, w.parentWidget(), window, w.rect(), style, w.devicePixelRatioF(),
                 w.layoutDirection(), opt.orientation, opt.upsideDown, opt.minimum, opt.maximum,
                 opt.singleStep, opt.pageStep, opt.tickPosition, opt.tickInterval,
                 handle.size(), groove, absolute)
    return _Track(opt, handle, window, origin, span, absolute, signature)


class HandleContext:
    """单次手柄手势。无第二个编辑器，任何帧都不写主端，不产生主端事件。"""

    def __init__(self, slider, start_value):
        self._slider = slider
        self.value = start_value
        self.held = self.closed = False
        self.reason = ""
        self._offset = None
        track = _read(slider, start_value)
        self._signature = track.signature if track else None
        if not track:
            self._stop("unsupported")

    def _track(self, value):
        """每次重新核对绑定和行程，拒用布局或范围变化前的手势。"""
        if self.closed:
            return None
        track = _read(self._slider, value)
        return track if track and track.signature == self._signature else None

    def handle_rect(self):
        """发现阶段只读当前虚拟值对应的本地手柄矩形，失效时返回空矩形。"""
        track = self._track(self.value)
        return QRect(track.handle) if track else QRect()

    def _hit(self, track, p):
        """先核实命中本控件，再由原样式判定具体子控件，拒绝轨道点击。"""
        w = self._slider
        if not track or p is None or not w.rect().contains(p) or not track.handle.contains(p):
            return False
        root = w.window()
        target = root.childAt(w.mapTo(root, p))
        if (target if target is not None else root) is not w:
            return False
        return w.style().hitTestComplexControl(QStyle.CC_Slider, track.option, p, w) == QStyle.SC_SliderHandle

    def hit_test(self, point):
        """只读命中查询，不建立或转移抓取。"""
        return self._hit(self._track(self.value), _point(point))

    def _stop(self, reason):
        """该手势不再接收事件。"""
        self.closed, self.held, self.reason = True, False, reason

    def cancel(self):
        """只结束本路，调用方负责丢弃自己的草稿。"""
        if not self.closed:
            self._stop("cancelled")

    def post(self, phase, point):
        """每次只接收一个事件。松手不补移动，成功返回本路值，拒绝时返回 None。"""
        if self.closed:
            return None
        p = _point(point)
        track = self._track(self.value)
        if not track:
            return self._stop("stale")
        if type(phase) is not str or phase not in (("move", "up") if self.held else ("down",)):
            return self._stop("phase")
        if p is None or not track.window.contains(p):
            return self._stop("point")
        if phase == "down":
            if not self._hit(track, p):
                return self._stop("miss")
            if track.absolute:
                # 左键绝对定位的样式在按下时先对齐手柄中心，再记新的按下偏移。
                center = track.handle.center() - track.handle.topLeft()
                measured = track.mapped(p, track.axis(center))
                track = self._track(measured)
                if not track:
                    return self._stop("stale")
                self.value = measured
            self._offset = track.axis(p - track.handle.topLeft())
            self.held = True
        elif phase == "move":
            self.value = track.mapped(p, self._offset)
        else:
            self._stop("released")
        return self.value
