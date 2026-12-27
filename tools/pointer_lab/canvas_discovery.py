"""专用离屏进程中的窗口、作品与抓取归属。只用 Qt 对象关系和几何证据，不按标题或内容识别。"""

from math import isfinite
import os

from PySide6.QtCore import QEvent, QObject, QPointF, QThread, Qt, Slot
from PySide6.QtGui import QGuiApplication, QUndoGroup, QUndoStack
from PySide6.QtQuick import QQuickItem, QQuickWindow
from shiboken6 import isValid

from .boundary import StackBoundary
from .quick_binding import QuickCanvas, idle_handler


def _path(item, root):
    """使用视觉树。QML 声明对象的 QObject 父级可能与绘制父级不同。"""
    chain = []
    while item is not root:
        if not isinstance(item, QQuickItem) or not isValid(item):
            raise ValueError("工具不属于当前窗口")
        chain.append(item)
        item = item.parentItem()
    return (root, *reversed(chain))


def _routes(window):
    """只有一个可解释的活动组。每个工具必须唯一落在一份作品的后代中。"""
    groups = window.findChildren(QUndoGroup)
    stacks = window.findChildren(QUndoStack)
    if len(groups) != 1 or not stacks or set(groups[0].stacks()) != set(stacks):
        raise ValueError("历史组和所属栈不明确")
    group = groups[0]
    owners = {s.parent(): s for s in stacks}
    if (group.activeStack() is None or len(owners) != len(stacks)
            or any(not isinstance(o, QQuickItem) or o.window() is not window for o in owners)):
        raise ValueError("缺少活动作品或存在歧义")
    routes = []
    for obj in window.findChildren(QObject):
        if not obj.inherits("QQuickPointerHandler"):
            continue
        if not obj.inherits("QQuickDragHandler") or obj.property("target") is not obj.parent():
            raise ValueError("存在未知捕获来源")
        chain = _path(obj.parent(), window.contentItem())
        matched = [owners[o] for o in chain[:-1] if o in owners]
        if len(matched) != 1:
            raise ValueError("工具归属不能唯一确定")
        routes.append((obj, chain, matched[0]))
    if not routes or len({r[1][-1] for r in routes}) != len(routes):
        raise ValueError("没有唯一的原生拖动实例")
    return group, group.activeStack(), tuple(routes)


def _pose(item):
    """三个基点指示父级平移、旋转和比例。投影或不可逆变换不作为拖动依据。"""
    p, x, y, xy = [item.mapToScene(QPointF(a, b)) for a, b in ((0, 0), (1, 0), (0, 1), (1, 1))]
    a, b = x-p, y-p
    if (not all(isfinite(n) for q in (p, x, y, xy) for n in q.toTuple())
            or abs(a.x()*b.y()-a.y()*b.x()) < 1e-8 or (xy-x-b).manhattanLength() > 1e-8):
        raise ValueError("不可逆或非仿射视图")
    return p, x, y


def _only_known_tools(root, tools, pos):
    """未剪裁的子项可在其父项外收件。即使父项不在命中路径上也必须检查视觉子树。"""
    queue = [root]
    while queue:
        item = queue.pop()
        if (item not in tools and item.acceptedMouseButtons() & Qt.LeftButton
                and item.contains(item.mapFromScene(pos))):
            return False
        queue.extend(item.childItems())
    return True


class _Scene(QObject):
    """一次观察得到的可视路径、活动作品和完整输入处理器集合。切出再切回也失效。"""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.group, self.stack, self.routes = _routes(window)
        self.targets = [chain[-1] for _, chain, s in self.routes if s is self.stack]
        if not self.targets:
            raise ValueError("活动作品没有工具")
        self.tools = {chain[-1] for _, chain, _ in self.routes}
        self.ancestors = {a for _, chain, _ in self.routes for a in chain[:-1]}
        if self.ancestors.intersection(self.tools):
            raise ValueError("可拖项包含另一个工具")
        self.poses = {a: _pose(a) for a in self.ancestors}
        self.dead = self.bound = False
        self.waiting = [signal.connect(self.expire) for node in self.targets
                        for signal in (node.xChanged, node.yChanged)]
        self.boundary = StackBoundary(self.stack.parent(), self.stack, self.group)
        self.sample = self.boundary.capture()
        self.links = []
        self.peers = {}
        for other in self.group.stacks():
            if other is not self.stack:
                self.peers[other] = self._shape(other)
                self.links.extend(s.connect(self.expire) for s in
                                  (other.indexChanged, other.cleanChanged, other.destroyed))
        for node in self.ancestors.union(chain[-1] for _, chain, _ in self.routes):
            signals = [node.parentChanged, node.windowChanged, node.childrenChanged, node.visibleChanged,
                       node.enabledChanged, node.opacityChanged, node.scaleChanged, node.rotationChanged,
                       node.transformOriginChanged, node.widthChanged, node.heightChanged, node.clipChanged,
                       node.zChanged, node.containmentMaskChanged, node.destroyed]
            if node not in self.targets:
                signals.extend([node.xChanged, node.yChanged])
            self.links.extend(signal.connect(self.expire) for signal in signals)

    @Slot()
    def expire(self):
        """发生不可归属的变化时，旧布局不能重新激活。"""
        self.dead = True

    @staticmethod
    def _shape(stack):
        """另一份作品可能通过联动修改自己的命令栈，几何未变时也要能识别。"""
        return stack.index(), stack.count(), stack.cleanIndex(), stack.canUndo(), stack.canRedo()

    def claim(self):
        """按下前保护观察时的节点身份，交接后由输入层检查每个真实位移。"""
        for link in self.waiting:
            QObject.disconnect(link)
        self.waiting.clear()
        self.bound = True

    def inside(self, index, point, press, origin):
        """私有手势不能将目标移出所属作品、窗口或任何剪裁祖先。"""
        node = self.targets[index]
        chain = _path(node, self.window.contentItem())
        if not _only_known_tools(chain[0], self.tools, QPointF(*point)):
            return False
        delta = QPointF(*point)-QPointF(*press)
        parent = node.parentItem()
        bounds = [parent.mapToScene(QPointF(origin[0]+x, origin[1]+y))+delta
                  for x in (0, node.width()) for y in (0, node.height())]
        for item in chain[:-1]:
            if item is chain[0] or item is self.stack.parent() or item.clip():
                if not all(item.contains(item.mapFromScene(p)) for p in bounds):
                    return False
        return True

    def valid(self):
        """复查所有权、父链、几何和输入来源。只允许目标在自己的父坐标系中移动。"""
        if (self.dead or not isValid(self.window) or self.boundary.route_revision
                or self.boundary.capture(allow_redo=True) is None):
            return False
        try:
            if _routes(self.window) != (self.group, self.stack, self.routes):
                return False
            if any(not isValid(s) or s.signalsBlocked() or self._shape(s) != shape for s, shape in self.peers.items()):
                return False
            for item, pose in self.poses.items():
                if (item.signalsBlocked() or not item.isEnabled() or not item.isVisible()
                        or item.opacity() != 1 or _pose(item) != pose or item.filtersChildMouseEvents()
                        or item.acceptedMouseButtons() != Qt.NoButton):
                    return False
            for tool, chain, stack in self.routes:
                target = chain[-1]
                if any(target.mapToItem(chain[-2], p) != target.position()+p
                       for p in (QPointF(), QPointF(1, 0), QPointF(0, 1))):
                    return False
                if (target.signalsBlocked() or tool.signalsBlocked() or not tool.property("enabled")
                        or not target.isVisible() or not target.isEnabled() or target.opacity() != 1
                        or tool.property("margin") != 0 or target.scale() != 1 or target.rotation() != 0
                        or (not self.bound or stack is not self.stack) and not idle_handler(tool)):
                    return False
            return True
        except (ValueError, RuntimeError):
            return False

    def hit(self, point):
        """各级都要命中同一分支。即便能穿透或下层工具会被动抓取，也不向歧义位置投递。"""
        if not self.valid():
            return None
        p = QPointF(*point)
        if not _only_known_tools(self.window.contentItem(), self.tools, p):
            return None
        matches = [route for route in self.routes if route[1][-1].contains(route[1][-1].mapFromScene(p))]
        if len(matches) != 1 or matches[0][2] is not self.stack:
            return None
        chain = matches[0][1]
        for parent, child in zip(chain, chain[1:]):
            local = parent.mapFromScene(p)
            if not parent.contains(local) or parent.childAt(local.x(), local.y()) is not child:
                return None
        target = chain[-1]
        if target.childAt(*target.mapFromScene(p).toTuple()) is not None:
            return None
        return self.targets.index(target)

    def close(self):
        """撤销观察权限，不改宿主、活动作品或历史。"""
        self.dead = True
        self.boundary.close()
        for link in self.waiting:
            QObject.disconnect(link)
        self.waiting.clear()
        for link in self.links:
            QObject.disconnect(link)
        self.links.clear()


class CanvasRegistry(QObject):
    """只在自有进程启动时启用。观察不授权，必须用当前观察凭据和真实窗口坐标申请绑定。"""

    def __init__(self, *, allow_position_history=False):
        app = QGuiApplication.instance()
        if (not isinstance(app, QGuiApplication) or app.thread() != QThread.currentThread()
                or app.platformName() != "offscreen" or app.allWindows()
                or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or os.environ.get("QT_QUICK_BACKEND") != "software"
                or any(isinstance(obj, CanvasRegistry) for obj in app.children())):
            raise ValueError("只允许在专用离屏进程创建窗口前启用一次")
        super().__init__(app)
        self.allowed = allow_position_history is True
        self.canvas = self.scene = self.ticket = None
        self.shown = set()
        self.endings = []
        app.installEventFilter(self)

    def _drop(self):
        """只清理尚未消费的观察。"""
        if self.scene is not None:
            self.scene.close()
        self.scene = self.ticket = None

    def eventFilter(self, obj, event):
        """按框架事件记录就绪窗口。用户消息照常交付，正常退出前可核实时先释放私有抓取。"""
        if not isinstance(obj, QQuickWindow):
            return False
        kind = event.type()
        if kind == QEvent.Show:
            self.shown.add(obj)
        if kind in (QEvent.Hide, QEvent.Destroy, QEvent.DeferredDelete):
            self.shown.discard(obj)
        if self.scene is not None and kind in (QEvent.Close, QEvent.Hide, QEvent.WindowDeactivate,
                                               QEvent.FocusOut, QEvent.MouseButtonPress, QEvent.KeyPress,
                                               QEvent.DeferredDelete, QEvent.Destroy):
            self.scene.expire()
        c = self.canvas
        if (kind in (QEvent.Close, QEvent.DeferredDelete) and c is not None and isValid(c)
                and c.window is obj and c.flow.ticket and not c.flow.busy and not c.dispatching):
            ok = (not c.pending[0] and c._ready() and c.stop() and c.settled())
            self.endings.append((kind.name, bool(ok)))
        return False

    def inspect(self):
        """按需展开当前焦点窗口。只报告作品数和可用工具数，拒绝绑定后不自动改选。"""
        if not isValid(self) or QThread.currentThread() != self.thread():
            return None
        self._drop()
        w = QGuiApplication.focusWindow()
        if (w is None or w not in self.shown or not w.isVisible() or QGuiApplication.mouseButtons()
                or self.canvas is not None and isValid(self.canvas)
                or any(isinstance(c, QuickCanvas) for c in w.children())):
            return None
        try:
            self.scene = _Scene(w)
            if self.scene.sample is None or not self.scene.valid():
                self._drop()
                return None
        except (ValueError, RuntimeError):
            self._drop()
            return None
        self.ticket = object()
        return self.ticket, len(self.scene.group.stacks()), len(self.scene.targets)

    def bind(self, ticket, point):
        """绑定依据仅来自同一轮观察和坐标。一次使用后不允许恢复旧请求。"""
        if (not isValid(self) or QThread.currentThread() != self.thread()
                or ticket is None or ticket is not self.ticket or self.scene is None):
            return None
        scene, self.scene, self.ticket = self.scene, None, None
        try:
            if (self.allowed and type(point) is tuple and len(point) == 2
                    and all(type(i) is int and 0 <= i < 2**31 for i in point)
                    and scene.boundary.unchanged(scene.sample) and scene.window is QGuiApplication.focusWindow()
                    and scene.hit(point) is not None and QGuiApplication.mouseButtons() == Qt.NoButton
                    and not any(isinstance(c, QuickCanvas) for c in scene.window.children())):
                scene.claim()
                self.canvas = QuickCanvas(scene.window, scene.stack, scene=scene)
                return self.canvas
        except (ValueError, RuntimeError):
            pass
        scene.close()
        return None

    def close(self):
        """结束本次可见范围，后续窗口不再被观察。"""
        if not isValid(self):
            return
        if QThread.currentThread() != self.thread():
            raise RuntimeError("需要在界面线程退出")
        if self.canvas is not None and isValid(self.canvas):
            self.canvas.close()
        self._drop()
        self.shown.clear()
        QGuiApplication.instance().removeEventFilter(self)
        self.deleteLater()
        QGuiApplication.sendPostedEvents(self, QEvent.DeferredDelete)
