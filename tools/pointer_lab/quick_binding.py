"""纯离屏 Qt Quick 的通用手势绑定。只观察已有原生处理器；不读取作品名称、路径、图形类型或验收真值。"""

from dataclasses import dataclass
from math import isclose
import os
import weakref

from PySide6.QtCore import QEvent, QObject, QPointF, QThread, Qt, Slot
from PySide6.QtGui import (QEventPoint, QGuiApplication, QInputDevice, QMouseEvent,
                           QPointingDevice, QUndoStack)
from PySide6.QtQml import QQmlProperty, qmlContext
from PySide6.QtQuick import QQuickWindow
from shiboken6 import isValid

from .interaction import Interaction, Plan
from .motion_history import MotionHistory


_PHASE = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}
_GRAB = QPointingDevice.GrabTransition


def _xy(item):
    """读取当前原生坐标，不用手势预测值代替。"""
    return item.position().toTuple()


def _same(a, b):
    """只给变换后这一项的浮点逆映射留舍入误差，其它项保持精确比较。"""
    return isclose(a, b, abs_tol=1e-7, rel_tol=0)


def idle_handler(handler):
    """未越过拖动阈值的被动抓取也属于用户。"""
    context = qmlContext(handler)
    return (not handler.property("active")
            and QQmlProperty(handler, "centroid.id", context).read() == -1
            and QQmlProperty(handler, "centroid.pressedButtons", context).read() == Qt.NoButton)


@dataclass
class _Drag:
    """一台设备的一笔可观察的原生手势。"""

    index: int
    start: tuple
    origin: tuple
    last: tuple
    passive: bool = False
    active: bool = False


class _NativeDrag:
    """与上一轮表头、区域工具复用发布、凭据和资源回收协议。"""

    def __init__(self, port):
        self.port = port

    def begin(self, state, point):
        """仅从当前真实命中绑定一个未被占用的原生处理器。"""
        self.index = self.port.hit(point)
        if self.index is None or state["owner"] == self.index:
            return False
        self.origin = state["positions"][self.index]
        self.start = self.last = point
        self.acquired = False
        return True

    def stable(self, old, now, user_event):
        """用户可以持续改动自己的节点。其它节点、历史分支和所有权须保持一致。"""
        if not user_event:
            return old["positions"] == now["positions"] and old["history"] == now["history"]
        index = now["owner"] if user_event == "down" else old["owner"]
        if index is None or index == self.index or now["owner"] == self.index:
            return False
        if user_event in ("move", "burst") and now["owner"] != index:
            return False
        if any(x != y and i != index for i, (x, y) in enumerate(zip(old["positions"], now["positions"]))):
            return False
        return (now["history"] == old["history"] or
                user_event == "up" and now["writes"] == old["writes"]+1)

    def plan(self, state, phase, point):
        """原生捕获后允许越过其它手柄，初始按下和松手须核实。"""
        if len(point) != 2 or not self.port.inside(point) or state["owner"] == self.index:
            return None
        if self.port.scene and not self.port.scene.inside(self.index, point, self.start, self.origin):
            return None
        if phase == "down" and self.port.hit(point) != self.index:
            return None
        if phase == "up" and point != self.last:
            return None
        self.last = point
        return Plan(point, self.port.prediction(self.index, self.origin, self.start, point))

    def confirm(self, before, after, phase, expected):
        """核实只有本节点产生允许的位移，原生工具确实接收、获得和交还抓取。"""
        positions = list(before["positions"])
        if phase == "up":
            positions[self.index] = expected if self.acquired else self.origin
            count = int(positions[self.index] != self.origin)
            if after["peer"] is not None or after["writes"] != before["writes"]+count:
                return False
        else:
            if after["peer"] != self.index or after["history"] != before["history"]:
                return False
            self.acquired |= after["captured"]
            positions[self.index] = expected if self.acquired else self.origin
        actual = after["positions"][self.index]
        if actual is None or not all(_same(a, b) for a, b in zip(actual, positions[self.index], strict=True)):
            return False
        positions[self.index] = actual
        return tuple(positions) == after["positions"]


class QuickCanvas(QObject):
    """显式借用自建离屏宿主的通用位置历史。用户输入始终经过原窗口和原生工具。"""

    @classmethod
    def attach_active(cls):
        """只在受控宿主明确允许登记位置命令时调用。只从框架取得当前窗口和唯一直属栈。"""
        app = QGuiApplication.instance()
        if (not app or app.thread() != QThread.currentThread() or app.platformName() != "offscreen"
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or os.environ.get("QT_QUICK_BACKEND") != "software"
                or app.mouseButtons() != Qt.NoButton):
            raise ValueError("只允许专用空闲离屏进程")
        window = app.focusWindow()
        if (not isinstance(window, QQuickWindow) or not window.isVisible()
                or any(isinstance(c, cls) for c in window.children())):
            raise ValueError("没有可借用的空闲窗口")
        stacks = [c for c in window.children() if type(c) is QUndoStack]
        if len(stacks) != 1:
            raise ValueError("缺少唯一的授权历史栈")
        return cls(window, stacks[0])

    def __init__(self, window, stack, *, scene=None):
        super().__init__()
        self.window, self.scene = window, scene
        self.items, self.handlers = [], []
        root = window.contentItem()
        for item in (root.childItems() if scene is None else scene.targets):
            hits = [c for c in item.children() if c.inherits("QQuickDragHandler")]
            if not hits:
                continue
            if len(hits) != 1 or hits[0].property("target") is not item or hits[0].property("active"):
                raise ValueError("拖动归属无法核实")
            if not idle_handler(hits[0]):
                raise ValueError("接入前已有按下或无法证实空闲")
            self.items.append(item)
            self.handlers.append(hits[0])
        # 不接受未登记的后代处理器或只检查到最上层的多重命中。
        all_handlers = [c for c in self.window.findChildren(QObject) if c.inherits("QQuickPointerHandler")]
        if not self.items or (scene is None and set(all_handlers) != set(self.handlers)):
            raise ValueError("存在其它输入处理器或没有可操作工具")
        self.extent = window.size()
        self.sizes = [item.size() for item in self.items]
        previous = [obj for obj in window.children() if isinstance(obj, MotionHistory)]
        if scene is not None:
            previous = [obj for obj in previous if obj.stack is stack]
        if previous and (len(previous) != 1 or previous[0].stack is not stack):
            raise ValueError("原有历史归属已改变")
        self.history = previous[0] if previous else MotionHistory(window, stack)
        self.invalid = self.bound = self.dispatching = self.saving = False
        self.pending = [None, None]
        self.counts = [[0, 0, 0], [0, 0, 0]]
        self.generation = self.stamp = self.takeovers = 0
        self.frame = None
        self.grabbers = set()
        self.flow = Interaction(self, _NativeDrag(self))
        if not self._ready(user=True):
            if not previous:
                self.history.deleteLater()
            raise ValueError("画布或原生历史不支持接入")
        self.history.observer = weakref.ref(self)
        self.setParent(window)
        self.device = QPointingDevice("peer", 7605, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "independent", parent=self)
        self.device.grabChanged.connect(self._device)
        for item, handler in zip(self.items, self.handlers):
            handler.grabChanged.connect(self._grab)
            item.xChanged.connect(self._x)
            item.yChanged.connect(self._y)
            for signal in (item.visibleChanged, item.enabledChanged, item.parentChanged, item.widthChanged,
                           item.heightChanged, item.scaleChanged, item.rotationChanged, item.opacityChanged,
                           handler.enabledChanged, handler.targetChanged):
                signal.connect(self._invalidate)
        window.installEventFilter(self)

    def inside(self, point):
        """输入坐标限于本窗口当前逻辑尺寸。"""
        return len(point) == 2 and 0 <= point[0] < self.extent.width() and 0 <= point[1] < self.extent.height()

    def prediction(self, index, original, press, point):
        """使用父级坐标系的位移作独立预测。投递仍保留窗口坐标。"""
        if self.scene is not None:
            parent = self.items[index].parentItem()
            press = parent.mapFromScene(QPointF(*press)).toTuple()
            point = parent.mapFromScene(QPointF(*point)).toTuple()
        return tuple(a+(b-c) for a, b, c in zip(original, point, press, strict=True))

    def hit(self, point):
        """核对整组可见节点。只检查 childAt 会漏掉下层同时被动捕获。"""
        if not self.inside(point):
            return None
        if self.scene is not None:
            return self.scene.hit(point)
        p = QPointF(*point)
        hits = [i for i, item in enumerate(self.items) if item.contains(item.mapFromScene(p))]
        if len(hits) != 1 or self.window.contentItem().childAt(*point) is not self.items[hits[0]]:
            return None
        return hits[0]

    def _ready(self, *, user=False):
        """默认仅限直属节点。多作品时还要验证视觉路径、活动历史和整组工具。"""
        if (self.invalid or not isValid(self) or not isValid(self.window) or not self.history.writable(user=user)
                or self.window.size() != self.extent or not self.window.isVisible()
                or QGuiApplication.focusWindow() is not self.window):
            return False
        if self.scene is not None:
            return self.scene.valid()
        if [c for c in self.window.children() if type(c) is QUndoStack] != [self.history.stack]:
            return False
        root = self.window.contentItem()
        if set(c for c in self.window.findChildren(QObject) if c.inherits("QQuickPointerHandler")) != set(self.handlers):
            return False
        return all(isValid(item) and isValid(h) and not item.signalsBlocked() and not h.signalsBlocked()
                   and item.parentItem() is root and h.parent() is item and h.property("target") is item
                   and h.property("enabled") and h.property("margin") == 0 and item.isEnabled()
                   and item.isVisible() and item.opacity() == 1 and item.rotation() == 0 and item.scale() == 1
                   and item.size() == size and item.mapToScene(QPointF()) == item.position()
                   for item, h, size in zip(self.items, self.handlers, self.sizes))

    def _invalidate(self, *_):
        """临时关闭、换父和恢复原值同样使旧票失效。"""
        self.invalid = True

    @Slot()
    def _x(self):
        """观察原生横坐标信号。"""
        self._position(self.sender(), 0)

    @Slot()
    def _y(self):
        """观察原生纵坐标信号。"""
        self._position(self.sender(), 1)

    def _position(self, item, axis):
        """同一原生帧内每轴仅允许本项目标值。即使其它节点很快还原也不能放行。"""
        if self.history.playing is not None:
            actor, target, seen = self.history.playing
            if actor is item and axis not in seen and _xy(item)[axis] == target[axis]:
                seen.add(axis)
                return
            self.history.damage()
            self.invalid = True
            return
        if self.frame is not None:
            drag, seen = self.frame
            if (item is self.items[drag.index] and axis not in seen and drag.active
                    and (self.scene is None or self.scene.valid())
                    and _same(_xy(item)[axis],
                              self.prediction(drag.index, drag.origin, drag.start, drag.last)[axis])):
                seen.add(axis)
                return
        self.history.damage()
        self.invalid = True

    @Slot(QObject, QPointingDevice.GrabTransition)
    def _device(self, handler, transition):
        """核实私有设备上所有被动抓取，避免第二个处理器在下层悄然接收输入。"""
        if transition == _GRAB.GrabPassive:
            self.grabbers.add(handler)
            drag = self.pending[1]
            if not drag or handler is not self.handlers[drag.index]:
                self.invalid = True
        elif transition in (_GRAB.UngrabPassive, _GRAB.CancelGrabPassive):
            self.grabbers.discard(handler)

    @Slot(QPointingDevice.GrabTransition, QEventPoint)
    def _grab(self, transition, point):
        """从原生处理器的所有权信号辨别来源，不在用户 QML 中植入测试属性。"""
        side = int(point.device() is self.device)
        drag = self.pending[side]
        if not drag or self.sender() is not self.handlers[drag.index]:
            self.invalid = True
            return
        if transition == _GRAB.GrabPassive:
            drag.passive = True
        elif transition == _GRAB.GrabExclusive:
            drag.active = True
        elif transition == _GRAB.UngrabExclusive:
            drag.active = False
        elif transition == _GRAB.UngrabPassive:
            self.pending[side] = None
            self.frame = None
            item = self.items[drag.index]
            if (not self.invalid and not drag.active and point.state() == QEventPoint.Released
                    and (self.scene is None or self.scene.valid())):
                self.history.commit(item, drag.origin, "peer" if side else "user")
            else:
                self.history.live.discard(item)
                if isValid(item) and _xy(item) != drag.origin:
                    self.history.damage()
                self.invalid = True
        else:
            self.invalid = True

    def eventFilter(self, obj, event):
        """主端按下前先交还争用的私有手势。始终让原事件继续流向宿主。"""
        kind = event.type()
        # 首次显示的尺寸通知可能晚于激活，当前版本尺寸相同且空闲时无坐标需要作废。
        if kind == QEvent.Resize and (event.size() != self.extent or any(self.pending)):
            self.invalid = True
        if kind in (QEvent.FocusOut, QEvent.Hide, QEvent.Close, QEvent.MouseButtonDblClick,
                    QEvent.WindowDeactivate, QEvent.KeyPress, QEvent.InputMethod, QEvent.Wheel):
            self.invalid = True
        if kind not in _PHASE.values():
            return False
        side = int(event.pointingDevice() is self.device)
        phase = tuple(_PHASE.values()).index(kind)
        point = event.position().toTuple()
        if not side and (self.dispatching or self.history.publishing):
            self.invalid = True
        if kind == QEvent.MouseMove and self.pending[side] is None and not event.buttons():
            return False
        self.frame = None
        if kind == QEvent.MouseButtonPress:
            index = self.hit(point)
            peer = self.pending[1]
            if not side and peer and (index is None or index == peer.index):
                self.takeovers += 1
                if self.dispatching:
                    self.invalid = True
                else:
                    # 在原用户事件继续之前，只交还私有设备。已有位移以独立一笔留在宿主栈。
                    self._send("up", peer.last)
                    self.flow.cancel(self.flow.ticket)
            self.counts[side][phase] += 1
            if (index is None or self.pending[side] or event.button() != Qt.LeftButton
                    or not self._ready(user=not side) or self.handlers[index].property("active")):
                self.invalid = True
                return False
            item = self.items[index]
            if not side and self.history.receipt and self.history.receipt[0].item is item:
                self.history.receipt = None
            self.pending[side] = _Drag(index, point, _xy(item), point)
            self.history.live.add(item)
        else:
            self.counts[side][phase] += 1
            drag = self.pending[side]
            if not drag:
                self.invalid = True
            elif kind == QEvent.MouseMove:
                drag.last = point
                self.frame = drag, set()
            elif event.button() != Qt.LeftButton:
                self.invalid = True
        return False

    def _send(self, phase, p):
        """事件只给获准的离屏根窗口，不把目标对象交给原生命中流程。"""
        closing = self.pending[1] if phase == "up" else None
        if closing:
            before, written = self.history.shape(), self.history.writes
        self.stamp += 30
        point = QPointF(*p)
        event = QMouseEvent(_PHASE[phase], point, point, self.window.mapToGlobal(point.toPoint()),
                            Qt.NoButton if phase == "move" else Qt.LeftButton,
                            Qt.NoButton if phase == "up" else Qt.LeftButton, Qt.NoModifier, self.device)
        event.setTimestamp(self.stamp)
        self.dispatching = True
        try:
            QGuiApplication.sendEvent(self.window, event)
        finally:
            self.dispatching = False
            self.frame = None
        if closing and not self._confirmed_release(closing, before, written):
            self.invalid = True
            self.history.damage()
        drag = self.pending[1]
        expected = self.handlers[drag.index] if drag and drag.active else None
        if (event.exclusiveGrabber(event.point(0)) is not expected
                or self.grabbers != ({self.handlers[drag.index]} if drag else set())
                or (phase == "up") != (drag is None)):
            self.invalid = True

    def _confirmed_release(self, drag, before, written):
        """晚于抓取通知的宿主回调可能已经清栈、追加命令或改变保存点。等整次事件返回再核账。"""
        history = self.history
        item = self.items[drag.index]
        if before is None or not isValid(item) or history.failed or self.pending[1]:
            return False
        if _xy(item) == drag.origin:
            return history.writes == written and before == history.shape()
        index, count, clean, _, _, serial = before
        if (index != count or history.writes != written+1 or not history.receipt
                or history.shape() != (index+1, count+1, clean, True, False, serial+1)):
            return False
        cmd, undone = history.receipt
        return (not undone and isValid(cmd) and history.stack.command(index) is cmd and cmd.item is item
                and cmd.before == drag.origin and cmd.after == _xy(item))

    def _snapshot(self):
        """只读取可观察事实。画布位置与文档是否可稳定保存分开报告。"""
        a, b = self.pending
        valid = self._ready()
        if valid:
            for drag in self.pending:
                if drag and (not drag.passive or self.handlers[drag.index].property("active") != drag.active):
                    valid = False
        return dict(root=id(self.window), generation=self.generation, bound=self.bound, clean=valid,
                    owner=a.index if a else None, peer=b.index if b else None,
                    captured=bool(b and b.active), owner_revision=sum(self.counts[0]),
                    owner_context=(bool(a and a.active), QGuiApplication.mouseButtons().value,
                                   QGuiApplication.keyboardModifiers().value, self.window.activeFocusItem()),
                    owner_events=tuple(self.counts[0]), peer_events=tuple(self.counts[1]),
                    positions=tuple(_xy(item) if isValid(item) else None for item in self.items),
                    history=self.history.shape(), writes=self.history.writes)

    def call(self, command):
        """作用域只覆盖私有设备。随访不能替代用户的实际输入。"""
        if not isValid(self) or QThread.currentThread() != self.thread():
            raise RuntimeError("接入已关闭")
        match command.split():
            case ["read"]:
                pass
            case ["attach"] if not self.bound and self._ready():
                self.generation += 1
                self.bound = True
            case ["detach"] if self.bound:
                # 其它工具可以直接销毁，本端使用原有 DragHandler，不能销毁宿主处理器。
                # 结果未知时仅在私有设备仍明确占有该处理器的情况下交还本端捕获。
                drag = self.pending[1]
                if (drag and isValid(self.window) and isValid(self.handlers[drag.index])
                        and self.grabbers == {self.handlers[drag.index]} and not self.dispatching):
                    self._send("up", drag.last)
                self.bound = False
            case ["peer", phase, x, y] if self.bound and self._ready() and phase in _PHASE:
                self._send(phase, (int(x), int(y)))
            case _:
                raise ValueError("未获准的原生工具事件")
        return self._snapshot()

    def stop(self):
        """在最后确认的点结束本路，保留已发生的实际位移及其可撤销记录。"""
        ticket = self.flow.ticket
        if ticket is None:
            return False
        if self.flow.busy or not self.pending[1]:
            return self.flow.cancel(ticket)
        point = tuple(map(int, self.pending[1].last))
        self.flow.advance(ticket, point, release=True)
        return self.flow.status == "complete"

    def checkpoint(self, export, store_and_read):
        """合作宿主在界面线程发起保存。只在整份读回与稳定作品一致时更新原生保存点。"""
        if (not isValid(self) or QThread.currentThread() != self.thread()
                or self.saving or not self.settled()):
            return "blocked"
        self.saving = True
        sent = False
        stack = self.history.stack
        try:
            before = self._snapshot()
            data = export()
            if (type(data) is not bytes or not data or not self.settled()
                    or self._snapshot() != before):
                return "blocked"
            sent = True
            actual = store_and_read(data)
            # 保存期间用户仍可编辑。即使两次导出相同，发生过撤销再重做也要作废旧回执。
            if (type(actual) is bytes and actual == data and self.settled()
                    and export() == data and self.settled() and before == self._snapshot()):
                stack.setClean()
                if (self.settled() and stack.isClean() and export() == data
                        and self.settled() and stack.isClean()
                        and before["history"][-1] == self.history.serial
                        and before["owner_events"] == tuple(self.counts[0])
                        and before["peer_events"] == tuple(self.counts[1])):
                    return "verified"
        except Exception:
            if not sent:
                return "blocked"
        finally:
            self.saving = False
        # 写入已开始，不能假定旧保存点仍然有效，也不重试、回滚或移动历史游标。
        if isValid(stack):
            stack.resetClean()
        return "unknown"

    def settled(self):
        """任何一端仍在操作都不能将部分结果视为完整提交。"""
        return (self._ready(user=True) and not self.flow.busy and not self.history.live and not self.history.publishing
                and not self.bound and not self.grabbers and not any(self.pending))

    def close(self):
        """解绑不销毁作品和原栈，已发布的命令仍由宿主持有。"""
        if not isValid(self):
            return
        if self.thread() != QThread.currentThread() or self.flow.busy or self.dispatching or self.saving:
            raise RuntimeError("原生事件尚未结束")
        self.stop()
        if any(self.pending) or self.grabbers:
            raise RuntimeError("原生手势尚未交还")
        self.history.receipt = self.history.observer = None
        if self.scene is not None:
            self.scene.close()
        self.window.removeEventFilter(self)
        self.deleteLater()
        QGuiApplication.sendPostedEvents(self, QEvent.DeferredDelete)


class CanvasStartup(QObject):
    """只在明确启用的专用离屏进程内借用首个画布。只尝试一次，不跟随切窗寻找新目标。"""

    def __init__(self):
        app = QGuiApplication.instance()
        if (not app or app.platformName() != "offscreen" or app.thread() != QThread.currentThread()
                or app.allWindows() or os.environ.get("QT_QUICK_BACKEND") != "software"):
            raise ValueError("需要在自用离屏应用创建窗口前显式启用")
        super().__init__(app)
        self.canvas = None
        self.attempted = False
        app.focusWindowChanged.connect(self._focus)

    @Slot()
    def _focus(self):
        """只由 Qt 公开的窗口就绪信号触发，不要求宿主交付处理器、对象名或模型路径。"""
        window = QGuiApplication.focusWindow()
        if self.attempted or window is None:
            return
        self.attempted = True
        if len(QGuiApplication.allWindows()) != 1:
            return
        try:
            self.canvas = QuickCanvas.attach_active()
        except ValueError:
            # 源窗口不具备公开的框架能力，不能为此自动换绑第二个窗口。
            return

    def close(self):
        """停止观察，首个窗口若已销毁则不再访问它。"""
        if not isValid(self):
            return
        if self.canvas is not None and isValid(self.canvas):
            self.canvas.close()
        self.deleteLater()
        QGuiApplication.sendPostedEvents(self, QEvent.DeferredDelete)
