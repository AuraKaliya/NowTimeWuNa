"""用于离屏研究的 Qt 控件接收端。只分发指针事件，不直接写业务值或系统输入。"""

from dataclasses import dataclass
from threading import get_ident

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice, QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid


class Revoked(RuntimeError):
    """手势无效或需要重新核对现场。"""


@dataclass(eq=False)
class _Capture:
    """一次按下的代次。按对象身份比较，重配后旧事件不能继续。"""

    target: QWidget
    point: QPoint
    mods: Qt.KeyboardModifier
    origin: QPoint
    size: tuple


def _input_state():
    """仅查看离屏 Qt 程序当前缓存的输入归属，不向操作系统查询物理设备。"""
    return (QApplication.focusWidget(), QApplication.focusWindow(), QWidget.mouseGrabber(),
            QApplication.mouseButtons(), QApplication.keyboardModifiers())


class InputApp(QApplication):
    """自有离屏应用的分发边界。原流释放事件完全返回之前，不重新授权同一目标。"""

    def __init__(self):
        self.releasing = []
        super().__init__([])

    def notify(self, target, event):
        """包括释放槽函数内部、进入下一层事件循环时的重入。"""
        if event.type() != QEvent.MouseButtonRelease or not isinstance(target, QWidget):
            return super().notify(target, event)
        self.releasing.append(target)
        try:
            return super().notify(target, event)
        finally:
            self.releasing.pop()


class Receiver(QObject):
    """同一窗口内另一路指针。原始流照常经过窗口，第二路只送给明确接纳的控件。"""

    def __init__(self, window, targets):
        """仅接受本实验中可安全按原位置释放的控件。禁止调用生产桌面或跨窗投递。"""
        if (not isinstance(QApplication.instance(), InputApp) or QApplication.platformName() != "offscreen"
                or not window.isWindow() or not window.isVisible()):
            raise RuntimeError("仅可在专用离屏应用内构造接收端。")
        super().__init__(window)
        self.root = window
        self.thread_id = get_ident()
        self.targets = tuple(targets)
        if not self.targets or any(t.window() is not window or t is window for t in self.targets):
            raise ValueError("接收者必须属于本窗口。")
        self.device = QPointingDevice("virtual", 7601, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "independent", parent=self)
        self.held = None
        self.human = set()
        self.unsettled = False
        self.busy = False
        for target in self.targets:
            target.installEventFilter(self)

    def eventFilter(self, target, event):
        """原流始终继续。仅当其操作同一目标时，撤销并结束自己持有的手势。"""
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick,
                    QEvent.MouseButtonRelease, QEvent.Wheel):
            if event.pointingDevice() == self.device:
                return False
            if kind == QEvent.MouseButtonRelease:
                if event.buttons() == Qt.NoButton:
                    self.human.discard(target)
            else:
                if kind != QEvent.Wheel:
                    self.human.add(target)
                cap = self.held
                if cap and cap.target is target:
                    if self.busy:
                        self.held, self.unsettled = None, True
                    else:
                        try:
                            self.cancel()
                        except Revoked:
                            self.unsettled = True
        elif kind in (QEvent.ParentAboutToChange, QEvent.Hide, QEvent.Move, QEvent.Resize,
                      QEvent.EnabledChange, QEvent.UngrabMouse):
            cap = self.held
            if cap and cap.target is target:
                # 只向原连续控件补齐自己已按下的释放。发生结构变化后仍冻结，等待外部核验。
                self.held = None
                try:
                    if (not self.busy and target.window() is self.root and target.isEnabled()
                            and target not in self.human):
                        local = cap.point - cap.origin
                        msg = QMouseEvent(QEvent.MouseButtonRelease, QPointF(local),
                                          QPointF(target.mapTo(self.root, local)), QPointF(target.mapToGlobal(local)),
                                          Qt.LeftButton, Qt.NoButton, cap.mods, self.device)
                        self._deliver(target, msg)
                except Revoked:
                    pass
                finally:
                    self.unsettled = True
        return False

    def _ready(self):
        """只允许所属线程提交，不重入已撤销的手势。"""
        if self.thread_id != get_ident() or self.busy or self.unsettled or not isValid(self.root):
            raise Revoked("输入归属待核实。")

    def _hit(self, point):
        """只在开始时命中测试。移动与结束保持原接收者。"""
        self._ready()
        target = self.root.childAt(point)
        if (self.held or target not in self.targets or target in self.human
                or target in QApplication.instance().releasing or not target.isEnabled()
                or not target.isVisible() or target.window() is not self.root):
            raise Revoked("目标不可用或正在由原指针操作。")
        return target

    def _deliver(self, target, event):
        """独立核对全局状态。事件被接收不等于业务成功，效果由独立观察者检查。"""
        before = _input_state()
        self.busy = True
        try:
            delivered = QApplication.sendEvent(target, event)
            if not delivered or not event.isAccepted() or before != _input_state() or self.unsettled:
                raise Revoked("事件未确认或影响了原输入状态。")
        except Exception as exc:
            self.unsettled, self.held = True, None
            raise Revoked("投递结果待核实。") from exc
        finally:
            self.busy = False

    def _mouse(self, cap, point, phase):
        """坐标指向当前窗口，允许拖动越过其它控件，不将它们变成新接收者。"""
        target = cap.target
        if (not isValid(target) or not target.isVisible() or not target.isEnabled()
                or target.window() is not self.root or target.mapTo(self.root, QPoint()) != cap.origin
                or target.size().toTuple() != cap.size):
            self.held, self.unsettled = None, True
            raise Revoked("原目标已经改变。")
        button = Qt.NoButton if phase == QEvent.MouseMove else Qt.LeftButton
        buttons = Qt.NoButton if phase == QEvent.MouseButtonRelease else Qt.LeftButton
        event = QMouseEvent(phase, QPointF(target.mapFrom(self.root, point)), QPointF(point),
                            QPointF(self.root.mapToGlobal(point)), button, buttons, cap.mods, self.device)
        cap.point = QPoint(point)
        self._deliver(target, event)

    def press(self, point, mods=Qt.NoModifier):
        """接收者所有权仅覆盖这一次按下到释放。"""
        target = self._hit(point)
        cap = _Capture(target, QPoint(point), mods, target.mapTo(self.root, QPoint()), target.size().toTuple())
        self.held = cap
        self._mouse(cap, point, QEvent.MouseButtonPress)
        return cap

    def move(self, cap, point):
        """过期代次的移动不得投给后来按下的对象。"""
        self._ready()
        if not cap or self.held is not cap:
            raise Revoked("手势已结束。")
        self._mouse(cap, point, QEvent.MouseMove)

    def release(self, cap):
        """在最后一个已交付位置结束手势，不替用户发送任何按键。"""
        self._ready()
        if not cap or self.held is not cap:
            raise Revoked("手势已结束。")
        self.held = None
        self._mouse(cap, cap.point, QEvent.MouseButtonRelease)

    def cancel(self):
        """限于已声明允许原位释放的连续控件。既有结果不会自动撤销。"""
        self._ready()
        if self.held:
            self.release(self.held)

    def scroll(self, point, delta, mods=Qt.NoModifier):
        """滚轮只投递给当前命中的可用对象。"""
        target = self._hit(point)
        event = QWheelEvent(QPointF(target.mapFrom(self.root, point)), QPointF(self.root.mapToGlobal(point)),
                            QPoint(), QPoint(0, delta), Qt.NoButton, mods, Qt.ScrollUpdate, False,
                            Qt.MouseEventNotSynthesized, self.device)
        self._deliver(target, event)
