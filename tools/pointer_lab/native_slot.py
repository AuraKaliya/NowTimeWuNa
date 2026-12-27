"""同一原生控件的受控借用。只依赖 Qt，不包含样例数据或验收判据。"""

from contextlib import nullcontext

from PySide6.QtCore import QEvent, QPoint, QPointF, QSignalBlocker, QThread, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDial, QSlider, QWidget


_EVENT = dict(down=QEvent.MouseButtonPress, move=QEvent.MouseMove, up=QEvent.MouseButtonRelease)


def _check(ok, reason):
    """同步调用前核实前提，返回后检查实际写入。"""
    if not ok:
        raise RuntimeError(reason)


def _state(editor):
    """时间片结束时的真实公开值、手柄位置和按下标志。"""
    return editor.value(), editor.sliderPosition(), editor.isSliderDown()


def _rows(model):
    """两个独立模型单元的真实内容。"""
    return tuple(model.data(model.index(i, 0), Qt.EditRole) for i in (0, 1))


def _mouse(window, device, phase, position):
    """只构建本进程测试事件。窗口坐标来自已授权的离屏控件映射。"""
    p = QPointF(*position)
    scene = window.mapTo(window.window(), p) if isinstance(window, QWidget) else p
    return QMouseEvent(_EVENT[phase], p, scene, window.mapToGlobal(p),
                       Qt.NoButton if phase == "move" else Qt.LeftButton,
                       Qt.NoButton if phase == "up" else Qt.LeftButton, Qt.NoModifier, device)


class _Slot:
    """仅在自建同步分发区借用同一个原生控件。只保存每路公开按住状态和已落下的模型值。"""

    def __init__(self, editor, model, delegate, device, blocked):
        self.editor, self.model, self.delegate = editor, model, delegate
        self.device, self.blocked = device, blocked
        self.held = self.closed = self.busy = False

    def cancel(self):
        """撤销后续调用资格。没有第二份窗口抓取可交还，不向用户伪造松手或回滚模型。"""
        _check(not self.busy, "时间片尚未结束")
        self.held, self.closed = False, True

    def post(self, phase, point):
        """只调原实例的原生处理函数。模型接受原生工具实测值，不计算或回写预期位移。"""
        if self.closed or self.busy:
            return None
        _check((phase == "down") != self.held, "虚拟端手势顺序错误")
        w = self.editor
        app = QApplication.instance()
        _check(app.platformName() == "offscreen" and app.thread() == QThread.currentThread()
               and app.focusWidget() is w and len(app.allWindows()) == 1
               and app.focusWindow() is w.window().windowHandle()
               and type(w) in (QDial, QSlider) and w.hasTracking() and w.isEnabled()
               and w.value() == w.sliderPosition() == _rows(self.model)[0]
               and phase in _EVENT and w.rect().contains(QPoint(*point)), "不是可借用的空闲编辑槽")
        event = _mouse(w, self.device, phase, point)
        calls = dict(down=w.mousePressEvent, move=w.mouseMoveEvent, up=w.mouseReleaseEvent)
        down = w.isSliderDown()
        self.busy = True
        try:
            with QSignalBlocker(w) if self.blocked else nullcontext():
                try:
                    w.setSliderDown(self.held)
                    self.delegate.setEditorData(w, self.model.index(1, 0))
                    calls[phase](event)
                    measured = _state(w)
                    self.held = measured[2]
                finally:
                    w.setSliderDown(down)
                    self.delegate.setEditorData(w, self.model.index(0, 0))
            # 归还原端之后才能发模型变更。此时监听者应当读到原端现场。
            _check(self.model.setData(self.model.index(1, 0), measured[0], Qt.EditRole), "模型没有接纳原生结果")
            if phase == "up":
                self.closed = True
            return measured
        except Exception:
            self.closed = True
            raise
        finally:
            self.busy = False
