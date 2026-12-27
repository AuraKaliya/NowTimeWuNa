"""自建离屏窗口的预绑定实验。只转换这个窗口的测试左键，第二路加入同一设备的触点序列。"""

import os

from PySide6.QtCore import QEvent, QObject, QThread, Qt, QPointF, Slot
from PySide6.QtGui import QGuiApplication, QPointingDevice
from PySide6.QtQuick import QQuickWindow
from shiboken6 import isValid


_PHASE = {QEvent.MouseButtonPress: "down", QEvent.MouseButtonRelease: "up", QEvent.MouseMove: "move"}
_TOUCH = (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel)
_STATE = {"down": "Pressed", "move": "Updated", "still": "Stationary", "up": "Released"}


def _match(point, expected):
    """只容许变换引入的浮点误差。"""
    return (point - QPointF(*expected)).manhattanLength() < 1e-7


def _discover(window):
    """只接受唯一、直接覆盖画布的多点接收器。不从布局、目标名称或对象内容推断多点语义。"""
    root = window.contentItem()
    areas = [c for c in window.findChildren(QObject) if c.inherits("QQuickMultiPointTouchArea")]
    if len(areas) != 1:
        return None
    area = areas[0]
    if (area.parentItem() is not root or not area.isVisible() or not area.isEnabled()
            or area.opacity() != 1 or area.childItems() or not area.property("mouseEnabled")
            or area.property("minimumTouchPoints") != 1 or area.property("maximumTouchPoints") < 2
            or any(not _match(area.mapToScene(QPointF(*p)), p)
                   for p in ((0, 0), (window.width(), 0), (0, window.height())))
            or area.size() != root.size()
            or any(o.inherits("QQuickPointerHandler") or o.inherits("QQuickMouseArea")
                   for o in window.findChildren(QObject))):
        return None
    # 只有宿主已保证使用同一原生 childAt 命中规则，才能把槽位和业务对象绑定。
    layers = [item for item in root.childItems() if item is not area]
    if len(layers) != 1 or not layers[0].isVisible() or not layers[0].isEnabled():
        return None
    slots = tuple(c for c in area.children() if c.inherits("QQuickTouchPoint"))
    return (area, slots, layers[0]) if len(slots) >= 2 else None


class ContactMux(QObject):
    """一个窗口、一个多点接收器。必须由受控宿主在第一笔开始前同意转换鼠标语义。"""

    def __init__(self, window, send, *, controlled=False, compare_updates=False):
        super().__init__()
        app = QGuiApplication.instance()
        if (controlled is not True or not isinstance(app, QGuiApplication)
                or app.thread() != QThread.currentThread() or not isinstance(window, QQuickWindow)
                or app.platformName() != "offscreen" or os.environ.get("QT_QPA_PLATFORM") != "offscreen"
                or os.environ.get("QML_NO_TOUCH_COMPRESSION") != "1" or app.mouseButtons()
                or app.keyboardModifiers() or not isValid(window)
                or any(os.environ.get(key) != "software" for key in ("QT_QUICK_BACKEND", "QSG_RHI_BACKEND"))
                or app.testAttribute(Qt.AA_SynthesizeMouseForUnhandledTouchEvents)):
            raise ValueError("只允许空闲的专用软件离屏环境预先接入")
        self._w, self._send = window, send
        self._bound = _discover(window)
        self._current = {}
        self._anchors = {}
        self._targets = {}
        self._watches = []
        self._changed_axes = set()
        self._ticket = self._device = self._expected = None
        self._compare = compare_updates
        self._closed = self.unknown = False
        self.receipts = []
        self._check()
        if any(isinstance(f, ContactMux) for f in window.children()):
            raise ValueError("同一窗口只能预接入一次")
        self.setParent(window)
        area, _, layer = self._bound
        self._signals = (window.activeChanged, window.visibleChanged, window.contentItem().childrenChanged,
                         area.minimumTouchPointsChanged, area.maximumTouchPointsChanged, area.mouseEnabledChanged,
                         area.enabledChanged, area.visibleChanged, area.opacityChanged, area.parentChanged,
                         area.widthChanged, area.heightChanged, area.xChanged, area.yChanged, area.rotationChanged,
                         area.scaleChanged, area.childrenChanged, area.zChanged,
                         layer.childrenChanged, layer.parentChanged, layer.xChanged, layer.yChanged,
                         layer.widthChanged, layer.heightChanged, layer.rotationChanged, layer.scaleChanged,
                         layer.enabledChanged, layer.visibleChanged, layer.opacityChanged)
        for signal in self._signals:
            signal.connect(self._invalidate)
        for child in layer.childItems():
            self._watches.extend((child.xChanged.connect(self._moved_x), child.yChanged.connect(self._moved_y)))
            for signal in (child.parentChanged, child.widthChanged, child.heightChanged, child.zChanged,
                           child.rotationChanged, child.scaleChanged, child.enabledChanged, child.visibleChanged,
                           child.opacityChanged):
                self._watches.append(signal.connect(self._shape))
        area.installEventFilter(self)
        window.installEventFilter(self)

    @Slot()
    def _invalidate(self):
        """即使现场随后恢复原状，旧绑定也不得续用。"""
        self.unknown = True

    def _check(self):
        """发送前后都查接收器、窗口、捕获和已按住的槽位。"""
        w = self._w
        app = QGuiApplication.instance()
        if (self._closed or self.unknown or not self._bound or not isValid(w)
                or app.thread() != QThread.currentThread() or app.allWindows() != [w]
                or app.focusWindow() is not w or not w.isVisible() or w.mouseGrabberItem()
                or _discover(w) != self._bound or any(
                    target is not None and (not isValid(target) or target.parentItem() is not self._bound[2]
                                            or not target.isVisible() or not target.isEnabled())
                    for target in self._targets.values())):
            self._invalidate()
            raise ValueError("接收器或窗口归属已经变化")
        pressed = [p for p in self._bound[1] if p.property("pressed")]
        if (len(pressed) != len(self._current)
                or {p.property("pointId") for p in pressed} != self._current.keys()
                or any(not _match(QPointF(p.property("x"), p.property("y")), self._current[p.property("pointId")])
                       for p in pressed)):
            self._invalidate()
            raise ValueError("原生槽位与预期不符")

    def start(self, x, y):
        """第二路开始，每次返回不可复用的新身份。"""
        self._step(2, "down", (x, y))
        self._ticket = object()
        return self._ticket

    def move(self, ticket, x, y):
        """旧手势不能推进后来者。"""
        if ticket is None or ticket is not self._ticket:
            raise ValueError("已经失效的手势")
        self._step(2, "move", (x, y))

    def finish(self, ticket):
        """只在最后已确认位置松开第二路。保留已发生的改变，不用全设备取消伪装回滚。"""
        if ticket is None or ticket is not self._ticket:
            raise ValueError("已经失效的手势")
        self._step(2, "up", self._current[2])
        self._ticket = None

    def close(self):
        """只在两路均已结清时卸载。收件不明只能结束本次独立实验。"""
        self._check()
        if self._current or self._expected is not None:
            raise ValueError("手势尚未结束")
        self._closed = True
        for signal in self._signals:
            signal.disconnect(self._invalidate)
        for link in self._watches:
            QObject.disconnect(link)
        self._watches.clear()
        self._w.removeEventFilter(self)
        self._bound[0].removeEventFilter(self)
        self.setParent(None)

    @Slot()
    def _shape(self):
        """自由定位过程中不允许同步改变其它图元的尺寸、变换和可见性。"""
        if self._expected or self.sender() in self._targets.values():
            self._invalidate()

    @Slot()
    def _moved_x(self):
        """同一移动帧中横轴只能更新一次。"""
        self._moved(self.sender(), "x")

    @Slot()
    def _moved_y(self):
        """纵轴与横轴分别核对。"""
        self._moved(self.sender(), "y")

    def _moved(self, obj, axis):
        """只允许持有者在自身移动帧改变位置。嵌套写入即使复原也要停下。"""
        if self._expected is None and obj not in self._targets.values():
            return
        if (axis in self._changed_axes or not self._expected
                or not any(phase == "move" and self._targets.get(uid) is obj
                           for uid, phase, *_ in self._expected)):
            self._invalidate()
        self._changed_axes.add(axis)

    def _claim(self, uid, pos):
        """仅在按下时确定对象。拖过另一对象不改绑，主端按中第二路对象则先结清旧笔。"""
        layer = self._bound[2]
        target = layer.childAt(*layer.mapFromScene(QPointF(*pos)).toTuple())
        if uid == 2 and (target is None or not target.isEnabled() or target is self._targets.get(1)):
            raise ValueError("第二路须命中主端未占用的对象")
        if uid == 1 and target is not None and target is self._targets.get(2):
            self._step(2, "up", self._current[2], takeover=True)
            self._ticket = None
            self._check()
            if layer.childAt(*layer.mapFromScene(QPointF(*pos)).toTuple()) is not target:
                raise ValueError("结算期间命中已改变")
        self._targets[uid] = target

    def _geometry(self, moving):
        """冻结同层每个其它图元的几何。即使通知被阻断也要用实际状态复核。"""
        return [(item, item.position(), item.size(), item.rotation(), item.scale(), item.z())
                for item in self._bound[2].childItems() if item is not moving]

    def _step(self, uid, phase, pos, *, takeover=False):
        """一帧带齐所有仍按住的触点。仅在原生收件及活动槽位核验完毕后才能继续。"""
        if self._expected is not None or (phase == "down") == (uid in self._current):
            raise ValueError("重入或阶段不匹配")
        self._check()
        before = QGuiApplication.mouseButtons(), QGuiApplication.keyboardModifiers()
        if uid == 2 and before != (Qt.LeftButton if takeover or 1 in self._current else Qt.NoButton, Qt.NoModifier):
            self._invalidate()
            raise ValueError("主端正在使用未接管的按键")
        x, y = pos
        if (type(x) is not int or type(y) is not int or not 0 <= x < self._w.width()
                or not 0 <= y < self._w.height() or self._w.contentItem().childAt(x, y) is not self._bound[0]):
            raise ValueError("触点不属于约定画布")
        if phase == "down":
            self._claim(uid, pos)
            self._anchors[uid] = pos
        # 只接纳自由定位语义。用图层的逆变换计算本帧应有位移，不读宿主内部目标表。
        target = self._targets[uid]
        goal = None
        if phase == "move" and target is not None:
            layer = self._bound[2]
            delta = layer.mapFromScene(QPointF(*pos)) - layer.mapFromScene(QPointF(*self._current[uid]))
            goal = target.position() + delta
        protected = self._geometry(target if goal is not None else None)
        self._changed_axes.clear()
        entries = [(i, "still", *p) for i, p in self._current.items() if i != uid]
        self._expected = sorted(entries + [(uid, phase, x, y)])
        count = len(self.receipts)
        try:
            self._send(self._w, tuple(self._expected))
            if (self.unknown or len(self.receipts) != count + 1
                    or before != (QGuiApplication.mouseButtons(), QGuiApplication.keyboardModifiers())):
                raise RuntimeError("原生收件不明")
            if self._geometry(target if goal is not None else None) != protected:
                raise RuntimeError("同层其它图元出现非预期联动")
            if goal is not None and (not isValid(target) or not _match(target.position(), goal.toTuple())):
                raise RuntimeError("原生对象位移与已授权的自由拖动不一致")
            if phase == "up":
                del self._current[uid], self._anchors[uid], self._targets[uid]
            else:
                self._current[uid] = pos
            self._check()
        except Exception:
            self.unknown = True
            raise
        finally:
            self._expected = None

    def _received(self, event):
        """从工具侧记录实际触点。除新按下外，原有触点必须仍由同一接收器独占。"""
        items = []
        if self._device is None:
            self._device = event.pointingDevice()
        for p in sorted(event.points(), key=lambda p: p.id()):
            items.append((p.id(), p.state().name, p.position().toTuple(), p.pressPosition().toTuple(),
                          event.exclusiveGrabber(p) is self._bound[0]))
        self.receipts.append((event.type().name, items))
        if (not self._expected or len(items) != len(self._expected)
                or self._device is not event.pointingDevice()):
            return False
        kind = QEvent.TouchUpdate
        if not self._current:
            kind = QEvent.TouchBegin
        elif len(items) == 1 and self._expected[0][1] == "up":
            kind = QEvent.TouchEnd
        if event.type() != kind:
            return False
        for (uid, phase, x, y), (key, state, actual, anchor, held) in zip(self._expected, items):
            # 仅作无 SDK 的负对照，重复 Updated 不具有 Stationary 语义。
            wanted = "Updated" if self._compare and phase == "still" else _STATE[phase]
            if (key != uid or state != wanted or held != (phase != "down")
                    or not _match(QPointF(*actual), (x, y)) or not _match(QPointF(*anchor), self._anchors[uid])):
                return False
        return True

    def eventFilter(self, obj, event):
        """只处理本进程唯一离屏窗口，忽略悬停。未知结果不重投，也不把已转换的半笔交还。"""
        kind = event.type()
        if obj is self._bound[0] and kind in _TOUCH:
            if not self._received(event):
                self.unknown = True
            return False
        if obj is not self._w:
            return False
        if kind in (QEvent.KeyPress, QEvent.KeyRelease, QEvent.Wheel, QEvent.MouseButtonDblClick,
                    QEvent.WindowDeactivate, QEvent.FocusOut) or (kind in _TOUCH and self._expected is None):
            self._invalidate()
            return False
        if kind not in _PHASE or (kind == QEvent.MouseMove and 1 not in self._current and not event.buttons()):
            return False
        if (self.unknown or event.pointingDevice() is not QPointingDevice.primaryPointingDevice()
                or event.source() != Qt.MouseEventNotSynthesized or event.modifiers()
                or event.buttons() != (Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton)
                or (kind != QEvent.MouseMove and event.button() != Qt.LeftButton)):
            self._invalidate()
            # 未曾转换则保留原始输入。半笔转换后只能废弃这一实验窗口。
            return 1 in self._current and event.button() in (Qt.LeftButton, Qt.NoButton)
        try:
            self._step(1, _PHASE[kind], event.position().toPoint().toTuple())
        except Exception:
            # 异常不可穿过 Qt 事件分发边界。宿主在本帧结束时检查 unknown 并废弃专用窗口。
            self.unknown = True
        event.accept()
        return True
