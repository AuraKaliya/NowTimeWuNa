"""Qt Quick 单工具离屏实验。在独立接收端运行标准 DragHandler，目标仍是原窗口里的真实图元。"""

from math import isclose
import sys
import os

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QThread, Qt, QUrl, Slot
from PySide6.QtGui import QGuiApplication, QInputDevice, QMouseEvent, QPointingDevice, QUndoGroup, QUndoStack
from PySide6.QtQml import QQmlComponent, QQmlContext, QQmlEngine, QQmlExpression, QQmlProperty, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickRenderControl, QQuickWindow
from shiboken6 import isValid

from .canvas_discovery import _only_known_tools, _path, _pose
from .interaction import Interaction, Plan
from .quick_binding import idle_handler


_PHASE = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}


def _discard(obj):
    """仅销毁本端创建的对象，不处理其它窗口的挂起事件。"""
    if obj is not None and isValid(obj):
        obj.deleteLater()
        QGuiApplication.sendPostedEvents(obj, QEvent.DeferredDelete)


def _handler(window):
    """只接受一个归属明确的原生拖动处理器。已声明的原生历史不允许从无历史路径绕过。"""
    tools = [o for o in window.findChildren(QObject) if o.inherits("QQuickPointerHandler")]
    if (len(tools) != 1 or not tools[0].inherits("QQuickDragHandler")
            or not tools[0].property("enabled") or tools[0].signalsBlocked()
            or tools[0].property("target") is not tools[0].parent()
            or window.findChildren(QUndoStack) or window.findChildren(QUndoGroup)):
        raise ValueError("缺少可核实的单一工具，或需使用有原生历史的入口")
    tool = tools[0]
    ctx = qmlContext(tool)
    standard = {"acceptedButtons": Qt.LeftButton, "minimumPointCount": 1, "maximumPointCount": 1,
                "margin": 0., "dragThreshold": QGuiApplication.styleHints().startDragDistance()}
    for axis in ("xAxis", "yAxis"):
        standard.update({axis+".enabled": True, axis+".minimum": -sys.float_info.max,
                         axis+".maximum": sys.float_info.max})
    if any(QQmlProperty(tool, key, ctx).read() != value for key, value in standard.items()):
        raise ValueError("原工具存在独立限制，不能推断新工具也可自由移动")
    return tool


def _pointer(handler):
    """读取原端实际的被动按下、持续抓取和位置，加入前已按下也必须保留。"""
    ctx = qmlContext(handler)
    keys = ("centroid.id", "centroid.pressedButtons", "centroid.scenePosition", "centroid.scenePressPosition")
    return (handler.property("active"), *(QQmlProperty(handler, k, ctx).read() for k in keys))


def _hit(window, point):
    """检查完整可见链与未裁剪的其它输入来源。只接收两个整数窗口坐标。"""
    if (type(point) is not tuple or len(point) != 2
            or any(type(n) is not int or n < 0 or n >= 2**31 for n in point)):
        return None
    pos = QPointF(*point)
    item = window.contentItem()
    while item is not None:
        local = item.mapFromScene(pos)
        if (not item.contains(local) or not item.isVisible() or not item.isEnabled()
                or item.opacity() != 1 or item.filtersChildMouseEvents()):
            return None
        child = item.childAt(*local.toTuple())
        if child is None:
            return item
        item = child
    return None


def _open_area(chain, target, primary, xy):
    """排除越过其它对象、输入接收者及上层遮挡。外接矩形相交时保守停止。"""
    p = chain[-1]
    area = p.mapRectToScene(QRectF(QPointF(*xy), target.size()))
    for parent, chosen in zip(chain, (*chain[1:], target)):
        siblings = parent.childItems()
        order = chosen.z(), siblings.index(chosen)
        for i, other in enumerate(siblings):
            if other is chosen:
                continue
            front = (other.z(), i) > order
            queue = [other]
            while queue:
                item = queue.pop()
                if not item.isVisible() or not item.opacity():
                    continue
                if (front or item is primary or item.acceptedMouseButtons() & Qt.LeftButton
                        or item.metaObject().className() == target.metaObject().className()):
                    if item.mapRectToScene(item.boundingRect()).intersects(area):
                        return False
                queue.extend(item.childItems())
    return True


class _Layout:
    """锚线与默认空项比较，另查显式绑定和布局容器。查询表达式恒定，不执行来自作品的文本。"""

    def __init__(self, session):
        self.window, self.target = session.host, session.target
        self.context = QQmlContext(session.startup.engine.rootContext(), session)
        self.blank = QQuickItem()
        self.context.setContextProperty("subject", self.target)
        self.context.setContextProperty("blank", self.blank)
        fields = ("left", "top", "right", "bottom", "horizontalCenter", "verticalCenter",
                  "baseline", "fill", "centerIn")
        test = " && ".join(f"subject.anchors.{k} === blank.anchors.{k}" for k in fields)
        self.expression = QQmlExpression(self.context, None, test, session)

    def unconstrained(self):
        """没发现绑定也不等于自由位置，仍需启动方对合成场景作出明确保证。"""
        parent = self.target.parentItem()
        if not parent or parent.inherits("QQuickBasePositioner") or parent.inherits("QQuickLayout"):
            return False
        for obj in self.window.findChildren(QObject):
            if obj.inherits("QQmlBind") and obj.property("target") in (None, self.target):
                return False
        return self.expression.evaluate() == (True, False) and not self.expression.hasError()


def _translation_only(item):
    """除普通位置外，不能遗漏独立 transform 列表产生的缩放或投影。"""
    return all(item.mapToItem(item.parentItem(), p) == item.position()+p
               for p in (QPointF(), QPointF(1, 0), QPointF(0, 1), QPointF(1, 1)))


class _Receiver:
    """专用无显示接收端。私有工具拥有独立的引擎、事件目标和指针，借用原作品中的一个节点。"""

    def __init__(self, size, node, engine):
        self.control = QQuickRenderControl()
        self.window = QQuickWindow(self.control)
        self.window.resize(size.toSize())
        # 保留 QML 组件和根项的 Python 引用，避免原生工具随临时包装对象提前销毁。
        self.root = root = self.window.contentItem()
        root.setSize(size)
        self.device = QPointingDevice("peer", 7717, QInputDevice.Mouse, QPointingDevice.Generic,
                                      QInputDevice.Position, 1, 3, "private", parent=self.window)
        self.component = component = QQmlComponent(engine)
        component.setData(b"import QtQuick\nDragHandler {}", QUrl())
        self.tool = component.createWithInitialProperties({"parent": root, "target": node})
        if (not self.tool or self.tool.parent() is not root or self.tool.property("target") is not node
                or self.window.isVisible() or self.window.isActive() or not idle_handler(self.tool)):
            self.close()
            raise RuntimeError("私有工具未建立")
        self.stamp = 3000

    def post(self, phase, point):
        """只向未显示的接收端同步投递。坐标保留在同一逻辑平面。"""
        self.stamp += 30
        p = QPointF(*point)
        e = QMouseEvent(_PHASE[phase], p, p, p, Qt.NoButton if phase == "move" else Qt.LeftButton,
                        Qt.NoButton if phase == "up" else Qt.LeftButton, Qt.NoModifier, self.device)
        e.setTimestamp(self.stamp)
        QGuiApplication.sendEvent(self.window, e)
        return e.pointingDevice() is self.device and e.exclusiveGrabber(e.point(0)) is (
            self.tool if self.tool.property("active") else None)

    def close(self):
        """失效时销毁私有捕获，绝不向原窗口补发一次释放。"""
        _discard(self.tool)
        _discard(self.component)
        _discard(self.window)
        _discard(self.control)


class _Translate:
    """复用通用交互调度。仅接纳原端在自己工具上的活动，第二路每一帧都单独验算。"""

    def __init__(self, session):
        self.s = session

    def begin(self, state, point):
        """旧观察不允许换绑至另一对象。"""
        return point == self.s.start and self.s.hits(point)

    def stable(self, old, now, user_event):
        """原生用户手势可以改变原节点，其它目标和已建立的私有抓取不允许变化。"""
        if old["at"] != now["at"]:
            return False
        if not user_event:
            return old["primary"] == now["primary"]
        if user_event == "down":
            return old["owner"] is None and now["owner"] is not None and old["primary"] == now["primary"]
        if user_event == "up":
            return old["owner"] is not None and now["owner"] is None and old["primary"] == now["primary"]
        return user_event in ("move", "burst") and old["owner"] == now["owner"] is not None

    def plan(self, state, phase, point):
        """移动依据来自授权起点和当前视觉父级，实际写入只由原生工具完成。"""
        if len(point) != 2 or not self.s.inside(point):
            return None
        if phase == "up" and point != self.s.last:
            return None
        if phase == "down" and not self.s.hits(point):
            return None
        return Plan(point, self.s.predicted(point))

    def confirm(self, before, after, phase, expected):
        """按下时核实接收者，移动按阈值判断是否真的抓取，松开时节点不能跳变。"""
        if after["primary"] != before["primary"] or (after["peer"] is None) != (phase == "up"):
            return False
        if phase == "up":
            return not after["held"] and before["at"] == after["at"]
        if phase == "move" and before["held"] and not after["held"]:
            return False
        target = expected if after["held"] else self.s.origin.toTuple()
        return all(isclose(a, b, abs_tol=1e-7, rel_tol=0)
                   for a, b in zip(after["at"], target, strict=True))


class _Session(QObject):
    """在一份已获准的无历史合成作品内借用一个可移动节点，不向原端安装任何拖动工具。"""

    def __init__(self, host, startup, point):
        super().__init__()
        self.host, self.startup, self.start = host, startup, point
        self.tool = _handler(host)
        self.primary = self.tool.parent()
        self.target = _hit(host, point)
        if (self.target is None or self.primary is self.target or not isinstance(self.primary, QQuickItem)
                or self.target.parentItem() is not self.primary.parentItem()
                or self.target.metaObject().className() != self.primary.metaObject().className()
                or self.target.acceptedMouseButtons() != Qt.NoButton or self.target.childItems()
                or self.target.scale() != 1 or self.target.rotation() or not _translation_only(self.target)
                or not self.hits(point)):
            raise ValueError("目标未独立命中或不属于获准的同一画布")
        self.parents = _path(self.target, host.contentItem())[:-1]
        self.peers = tuple(self.target.parentItem().childItems())
        self.poses = tuple(_pose(item) for item in self.parents)
        self.layout = _Layout(self)
        self.extent = host.contentItem().size()
        self.origin = self.target.position()
        self.last = point
        self.surface = None
        self.generation = 0
        self.bad = self.dispatching = False
        self.user_events, self.peer_events = [0, 0, 0], [0, 0, 0]
        self.axes = set()
        self.links = []
        self.flow = Interaction(self, _Translate(self))
        for obj in (*self.parents, *self.peers):
            signals = [obj.widthChanged, obj.heightChanged, obj.rotationChanged, obj.scaleChanged,
                       obj.parentChanged, obj.visibleChanged, obj.enabledChanged, obj.zChanged,
                       obj.childrenChanged, obj.opacityChanged, obj.clipChanged, obj.destroyed]
            if obj not in (self.primary, self.target):
                signals.extend([obj.xChanged, obj.yChanged])
            self.links.extend(signal.connect(self.invalidate) for signal in signals)
        self.links.extend([self.target.xChanged.connect(self._x), self.target.yChanged.connect(self._y),
                           self.primary.xChanged.connect(self._user_move), self.primary.yChanged.connect(self._user_move),
                           self.tool.targetChanged.connect(self.invalidate),
                           self.tool.enabledChanged.connect(self.invalidate),
                           host.destroyed.connect(self.invalidate)])
        host.installEventFilter(self)

    def hits(self, point):
        """核对所有同级命中，拒绝把上层用户控件或遮挡层当成可操作图形。"""
        p = QPointF(*point)
        return (_hit(self.host, point) is self.target
                and _only_known_tools(self.host.contentItem(), {self.primary}, p)
                and not self.primary.contains(self.primary.mapFromScene(p)))

    def predicted(self, point):
        """用独立的逆变换预测，绝不直接设置目标位置。"""
        parent = self.parents[-1]
        return (self.origin + (parent.mapFromScene(QPointF(*point))
                               - parent.mapFromScene(QPointF(*self.start)))).toTuple()

    def inside(self, point):
        """禁止拖出作品剪裁区或窗口范围。"""
        parent = self.parents[-1]
        delta = QPointF(*point)-QPointF(*self.start)
        for a in self.parents:
            if a is self.parents[0] or a.clip() or a is parent:
                for dx in (0, self.target.width()):
                    for dy in (0, self.target.height()):
                        p = parent.mapToScene(self.origin+QPointF(dx, dy))+delta
                        if not a.contains(a.mapFromScene(p)):
                            return False
        return _open_area(self.parents, self.target, self.primary, self.predicted(point))

    @Slot()
    def _user_move(self):
        """私有事件内部改变主端，即使随后恢复也属于越界写入。"""
        if self.dispatching or not isValid(self.tool) or not self.tool.property("active"):
            self.bad = True

    @Slot()
    def invalidate(self):
        """即使状态随后复原，旧观察也不再有效。"""
        self.bad = True

    @Slot()
    def _x(self):
        """观察本次水平移动。"""
        self._axis(0)

    @Slot()
    def _y(self):
        """观察本次垂直移动。"""
        self._axis(1)

    def _axis(self, axis):
        """识别外部修改及同轴重复写入，不能仅凭终点相同确认。"""
        if (not self.dispatching or axis in self.axes or not self.surface.tool.property("active")
                or not isclose(self.target.position().toTuple()[axis], self.predicted(self.last)[axis],
                               abs_tol=1e-7, rel_tol=0)):
            self.bad = True
        self.axes.add(axis)

    def _valid(self):
        """检查窗口、工具、原生变换和连接，还要核对另一端没有改绑或变为可见。"""
        if self.bad or not all(map(bool, self.links)):
            return False
        try:
            r = self.surface
            if r and (not isValid(r.window) or r.window.isVisible() or r.window.isActive()
                      or not isValid(r.tool) or r.tool.property("target") is not self.target
                      or r.tool.parent() is not r.window.contentItem() or not r.tool.property("enabled")):
                return False
            if (not isValid(self.host) or QGuiApplication.focusWindow() is not self.host
                    or not self.host.isVisible() or _handler(self.host) is not self.tool
                    or not self.startup.original_input(self.host, self.tool)
                    or self.target.acceptedMouseButtons() != Qt.NoButton or not _translation_only(self.target)
                    or self.tool.parent() is not self.primary or self.primary.parentItem() is not self.parents[-1]
                    or _path(self.target, self.host.contentItem())[:-1] != self.parents
                    or tuple(self.parents[-1].childItems()) != self.peers):
                return False
            if any(not obj.isVisible() or not obj.isEnabled() or obj.signalsBlocked() or obj.opacity() != 1
                   for obj in (*self.parents, self.primary, self.target)):
                return False
            if not self.layout.unconstrained():
                return False
            reader = self.startup.binding_check
            if reader is not None and reader(self.target) != (False, False):
                return False
            return self.poses == tuple(_pose(item) for item in self.parents)
        except (RuntimeError, ValueError):
            return False

    def eventFilter(self, obj, event):
        """只旁观原端。用户输入流向新目标或在私有回调内重入，立即废弃本端资格。"""
        kind = event.type()
        if obj is self.host and kind in (QEvent.Close, QEvent.Hide, QEvent.FocusOut, QEvent.WindowDeactivate,
                                         QEvent.Resize, QEvent.DeferredDelete, QEvent.KeyPress, QEvent.InputMethod,
                                         QEvent.MouseButtonDblClick, QEvent.Wheel):
            self.bad = True
            if self.flow.ticket and not self.flow.busy:
                self.flow.cancel(self.flow.ticket)
        if kind not in _PHASE.values():
            return False
        index = tuple(_PHASE.values()).index(kind)
        if obj is self.host:
            if kind == QEvent.MouseMove and not event.buttons():
                return False
            if (self.dispatching or event.pointingDevice() is not QPointingDevice.primaryPointingDevice()
                    or kind == QEvent.MouseButtonPress
                    and _hit(self.host, event.position().toPoint().toTuple()) is not self.primary):
                self.bad = True
            self.user_events[index] += 1
            if self.bad and self.flow.ticket and not self.flow.busy:
                self.flow.cancel(self.flow.ticket)
        elif self.surface is not None and obj is self.surface.window:
            if not self.dispatching or event.pointingDevice() is not self.surface.device:
                self.bad = True
            self.peer_events[index] += 1
        return False

    def _read(self):
        """把普通几何事实和原端交互现场交给既有调度器，历史能力单列为未提供。"""
        ok = self._valid()
        peer = self.surface.tool if self.surface and isValid(self.surface.tool) else None
        primary = _pointer(self.tool) if isValid(self.tool) else None
        owner = primary[1] if primary and primary[1] != -1 else None
        return dict(root=id(self.host), generation=self.generation, clean=ok, bound=self.surface is not None,
                    owner=owner, owner_events=tuple(self.user_events), owner_revision=sum(self.user_events),
                    owner_context=(primary, QGuiApplication.mouseButtons(), QGuiApplication.keyboardModifiers(),
                                   self.host.activeFocusItem() if isValid(self.host) else None),
                    peer_events=tuple(self.peer_events), held=bool(peer and peer.property("active")),
                    peer=id(peer) if peer and not idle_handler(peer) else None,
                    at=self.target.position().toTuple() if isValid(self.target) else None,
                    primary=self.primary.position().toTuple() if isValid(self.primary) else None)

    def _release(self):
        """单独销毁私有接收端，目标的原生鼠标设置不得因工具退出而变化。"""
        if self.surface is not None:
            r, self.surface = self.surface, None
            if isValid(r.window):
                r.window.removeEventFilter(self)
            r.close()
            if any(isValid(obj) for obj in (r.window, r.tool, r.device, r.control)):
                self.bad = True

    def call(self, command):
        """接口仅在界面线程中接受调度器生成的有限动作。"""
        if not isValid(self) or self.thread() != QThread.currentThread():
            raise RuntimeError("不能跨线程使用临时工具")
        match command.split():
            case ["read"]:
                pass
            case ["attach"] if self.surface is None and not self.generation and self._valid():
                self.surface = _Receiver(self.extent, self.target, self.startup.engine)
                self.generation += 1
                self.surface.window.installEventFilter(self)
            case ["detach"] if not self.dispatching:
                self._release()
            case ["peer", phase, x, y] if self.surface and self._valid() and phase in _PHASE:
                self.last = (int(x), int(y))
                self.axes.clear()
                self.dispatching = True
                try:
                    if not self.surface.post(phase, self.last):
                        self.bad = True
                finally:
                    self.dispatching = False
            case _:
                raise ValueError("工具已过期")
        return self._read()

    def close(self):
        """释放本端监听。销毁工具并不撤销用户作品上已发生的变化。"""
        if not isValid(self):
            return
        if self.flow.busy or self.dispatching or QThread.currentThread() != self.thread():
            raise RuntimeError("等待原生事件返回")
        if self.flow.ticket:
            self.flow.cancel(self.flow.ticket)
        self._release()
        if isValid(self.host):
            self.host.removeEventFilter(self)
        for link in self.links:
            if link:
                QObject.disconnect(link)
        self.links.clear()
        _discard(self)


class SingleToolStartup(QObject):
    """只供启动方明确授权的无历史离屏作品。实验不接收窗口、引擎、命令栈或目标对象。"""

    def __init__(self, *, allow_free_positions=False, binding_check=None):
        app = QGuiApplication.instance()
        required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software",
                    "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"}
        if (not app or app.platformName() != "offscreen" or QThread.currentThread() != app.thread()
                or app.allWindows() or any(os.environ.get(k) != v for k, v in required.items())
                or any(isinstance(o, SingleToolStartup) for o in app.children())):
            raise ValueError("需要从空的自建离屏进程显式启动")
        super().__init__(app)
        self.engine = QQmlEngine(self)
        # 只有启动方已知同级节点为自由定位、无原生历史的合成区才允许该实验。
        self.allowed = allow_free_positions is True
        self.binding_check = binding_check
        self.session = self.press = None
        app.installEventFilter(self)

    def eventFilter(self, obj, event):
        """只在自有离屏进程内记录原端按住的归属，拒绝把未跨拖动阈值当成空闲。"""
        if isinstance(obj, QQuickWindow) and obj.isVisible():
            kind = event.type()
            if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
                self.press = (obj, event.button(), event.pointingDevice(), event.position())
            elif kind == QEvent.MouseButtonRelease and not event.buttons():
                self.press = None
            elif kind in (QEvent.Hide, QEvent.Close) and self.press and self.press[0] is obj:
                self.press = None
        return False

    def original_input(self, window, tool):
        """当前按住只能属于原生单工具。未知按键或其它控件按住时拒绝第二路。"""
        if self.press is None:
            return QGuiApplication.mouseButtons() == Qt.NoButton and idle_handler(tool)
        obj, button, device, point = self.press
        _, identity, buttons, _, start = _pointer(tool)
        return (obj is window and button == buttons == Qt.LeftButton and identity != -1 and point == start
                and device is QPointingDevice.primaryPointingDevice()
                and QGuiApplication.mouseButtons() in (Qt.LeftButton, Qt.NoButton))

    def acquire(self, point):
        """只按实际窗口与当前命中建立一次授权。没有授权或不能证明单工具时不发送输入。"""
        if (not isValid(self) or QThread.currentThread() != self.thread() or not self.allowed
                or self.session is not None and isValid(self.session)):
            return None
        host = QGuiApplication.focusWindow()
        if not isinstance(host, QQuickWindow) or QGuiApplication.allWindows() != [host] or not host.isVisible():
            return None
        try:
            self.session = _Session(host, self, point)
            if not self.session._valid() or not self.session.inside(point):
                self.session.close()
                return None
            return self.session
        except (ValueError, RuntimeError):
            if self.session is not None and isValid(self.session):
                self.session.close()
            return None

    def close(self):
        """启动器结束时不遗留私有引擎和观察对象。"""
        if not isValid(self):
            return
        if self.thread() != QThread.currentThread():
            raise RuntimeError("需要界面线程")
        if self.session is not None:
            self.session.close()
        QGuiApplication.instance().removeEventFilter(self)
        _discard(self)
