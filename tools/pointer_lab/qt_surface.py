"""Qt 离屏实验的根窗口入口。通过当前视口命中选择框架能力，不按窗口标题、类名字符串或应用识别。"""

from PySide6.QtCore import QEvent, QObject, QPoint, QThread, Qt
from PySide6.QtWidgets import QApplication, QTableView, QTreeView
from shiboken6 import isValid

from .graphics_probe import _offscreen
from .header_port import HeaderBinding
from .interaction import Interaction
from .range_port import RangeBinding
from .tool_geometry import Resize, SelectRange


class QtSurface(QObject):
    """空闲时绑定明确授权的离屏根窗口。作用域固定，越界不重定向到下一控件。"""

    def __init__(self, root, point):
        app = _offscreen()
        if (QThread.currentThread() != app.thread() or root.thread() != app.thread()
                or not root.isWindow() or not root.isVisible() or app.mouseButtons() != Qt.NoButton
                or not isinstance(point, QPoint)):
            raise ValueError("需要空闲的专用离屏窗口")
        hit = root.childAt(point)
        view = app.focusWidget()
        if (not hit or type(view) not in (QTableView, QTreeView) or view.window() is not root
                or any(isinstance(c, (HeaderBinding, RangeBinding)) for c in view.children())):
            raise ValueError("没有空闲的原生工具")
        if hit is view.viewport():
            binding, capability = RangeBinding(view), SelectRange()
            self.axis = False
        elif type(view) is QTableView and hit is view.horizontalHeader().viewport():
            binding, capability = HeaderBinding(view), Resize()
            self.axis = True
        else:
            raise ValueError("当前命中不支持独立工具")
        super().__init__(root)
        self.root, self.viewport, self.port = root, hit, binding
        self.origin = hit.mapTo(root, QPoint())
        self.live = True
        self.flow = Interaction(self, capability)
        # 同一原生控件有多个视口。另一视口开始拖动时不能仅依据当前项是否变化判断占用。
        siblings = [view.viewport()]
        if type(view) is QTableView:
            siblings.extend((view.horizontalHeader().viewport(), view.verticalHeader().viewport()))
        else:
            siblings.append(view.header().viewport())
        self.others = tuple(w for w in siblings if w is not hit)
        for widget in (root, view, hit, *self.others):
            widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        """用户临时离开或视口重建也要重新接入。原事件始终继续。"""
        if obj in self.others:
            if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.Wheel):
                self.live = False
            return False
        if event.type() in (QEvent.Hide, QEvent.ParentChange, QEvent.Move, QEvent.Resize,
                            QEvent.EnabledChange, QEvent.FocusOut, QEvent.WindowDeactivate,
                            QEvent.KeyPress, QEvent.InputMethod, QEvent.MouseButtonDblClick, QEvent.Wheel):
            self.live = False
        return False

    def _valid(self):
        """每次采样重新核对已有视口和可见性。"""
        return (isValid(self) and self.live and isValid(self.viewport)
                and self.viewport.window() is self.root and self.viewport.isVisible()
                and self.viewport.mapTo(self.root, QPoint()) == self.origin)

    def call(self, command):
        """旧绑定只能读取和清理，不能继续派发或借用新的视口。"""
        if command not in ("read", "detach") and not self._valid():
            raise RuntimeError("视口已改变")
        state = self.port.call(command)
        state["clean"] &= self._valid()
        return state

    def _local(self, point):
        """在宿主坐标中确认当前可见命中，再换算成原生工具的输入。"""
        if (not isinstance(point, QPoint) or not self._valid()
                or self.root.childAt(point) is not self.viewport):
            return ()
        pos = point-self.origin
        return (pos.x(),) if self.axis else pos.toTuple()

    def press(self, point):
        """开始本端手势，不移动真实光标。"""
        if isValid(self) and self.thread() == QThread.currentThread():
            return self.flow.press(self._local(point))
        return None

    def advance(self, ticket, point, *, release=False):
        """只可在原视口内移动或结束。出现遮挡时不把输入交给上层控件。"""
        if isValid(self) and self.thread() == QThread.currentThread():
            return self.flow.advance(ticket, self._local(point), release=release)
        return None

    def close(self):
        """撤销当前凭据，移除自有观察者。保留宿主窗口、选择、模型和输入状态。"""
        if not isValid(self):
            return
        if self.thread() != QThread.currentThread() or self.flow.busy:
            raise RuntimeError("只能在界面线程的空闲边界清理")
        self.flow.cancel(self.flow.ticket)
        if isValid(self.port):
            self.port.close()
        self.deleteLater()
        QApplication.sendPostedEvents(self, QEvent.DeferredDelete)
