"""离屏 Quick 实验的对象争用复验。两路都从应用入口投递，控件仍用原生 DragHandler。

范围仅限夹具中的同级可拖动项。使用对象身份与手势代次，不解释作品名称、布局或内容。
"""

from dataclasses import dataclass
from itertools import combinations, product
from unittest.mock import patch
import json
import os
import sys

from shiboken6 import isValid
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QUrl, qVersion
from PySide6.QtTest import QTest
from PySide6.QtGui import QEventPoint, QGuiApplication, QInputDevice, QPointingDevice
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem

from .quick_probe import _SCENE, _deliver, _painted, _scene


@dataclass(eq=False)
class _Gesture:
    """以本进程创建的对象身份区分旧手势和重新授权的手势。"""

    device: QPointingDevice
    target: QQuickItem
    last: tuple
    denied: bool
    handler: QObject
    captured: bool = False
    next_seq: int = 0


class _Receiver:
    """单一 UI 线程的实验接收端。每个设备持有一个手势，不阻塞无关对象。"""

    def __init__(self, window, primary, virtual):
        self.window = window
        self.primary, self.virtual = primary, virtual
        self.active, self.pending = {}, {}
        self.stamp = 1000
        self.releases = 0
        self.claimed = None
        self.busy = False
        self.frozen = False

    def _hit(self, point):
        """以按下瞬间最上层可见项为准。捕获后交叉移动保留原对象。"""
        item = self.window.contentItem().childAt(*point)
        return item if item is not None and item.isEnabled() and item.isVisible() else None

    def prepare(self, device, point):
        """只允许夹具登记的设备订立新手势，此时还没有发送事件。"""
        if self.frozen or self.busy:
            self.frozen = True
            raise RuntimeError("交互冻结或调用重入")
        if (device is not self.primary and device is not self.virtual) or id(device) in self.active:
            raise ValueError("未登记的来源或前一手势未结束")
        target = self._hit(point)
        if target is None:
            raise ValueError("按下点没有可操作项")
        owner = self.active.get(id(self.primary))
        denied = device is self.virtual and (self.claimed is target or owner is not None and owner.target == target)
        handlers = [child for child in target.children() if child.inherits("QQuickDragHandler")]
        _require(len(handlers) == 1, "无法唯一核实目标拖动处理器")
        token = _Gesture(device, target, point, denied, handlers[0])
        self.pending[id(device)] = token
        return token

    def _binding(self, token):
        """每次投递前后核实原对象及其唯一处理器，不能由同位置的新项接手。"""
        item, handler = token.target, token.handler
        _require(not self.frozen and isValid(item) and isValid(handler) and self.window.isVisible()
                 and item.window() is self.window and item.parentItem() is self.window.contentItem()
                 and item.isVisible() and item.isEnabled() and handler.parent() is item
                 and handler.property("target") is item and handler.property("enabled")
                 and [c for c in item.children() if c.inherits("QQuickDragHandler")] == [handler],
                 "拖动目标或处理器变化")

    def _ownership(self, token, held):
        """核实已按下或实际交还，不把事件投递完成当成状态变化。"""
        handler = token.handler
        _require(handler.property("active") == (held and token.captured), "拖动状态异常")
        buttons = handler.property("held")
        grab = handler.property("lastGrab")
        transition = QPointingDevice.GrabTransition
        if held:
            expected = transition.GrabExclusive if token.captured else transition.GrabPassive
            _require(grab == expected.value and buttons == Qt.LeftButton.value
                     and handler.property("sourceDevice") is token.device, "处理器归属异常")
        elif token.next_seq or buttons:
            # 仅被动按下、未达拖动阈值时，Qt 6.12 会保留上一次 centroid.pressedButtons。
            # 此时要求处理器实际收到 Released 并退出被动捕获，已开始的拖动还必须清空按键。
            _require(grab == transition.UngrabPassive.value
                     and handler.property("lastPointState") == QEventPoint.State.Released.value
                     and (buttons == 0 or not token.captured and buttons == Qt.LeftButton.value),
                     "未确认原处理器交还")

    def _send(self, token, op, point):
        """投递到自有窗口。已获捕以后，移动时不能丢失或移交捕获。"""
        self._binding(token)
        self._ownership(token, op != "down")
        self.stamp += 30
        keys = Qt.ShiftModifier if token.device is self.primary else Qt.ControlModifier
        grab = _deliver(self.window, token.device, Qt.LeftButton, keys, op, point, self.stamp)
        self._binding(token)
        if op == "up":
            _require(grab is None, "释放后仍有捕获")
        elif token.captured or grab is not None:
            _require(grab is token.handler, "原拖动捕获已丢失")
            token.captured = True
        self._ownership(token, op != "up")
        token.last = point
        token.next_seq += 1

    def _yield_virtual(self, token):
        """互斥派发期间仅对虚拟设备原地释放，核实成功才交还。"""
        self._send(token, "up", token.last)
        del self.active[id(self.virtual)]
        self.releases += 1

    def claim(self, target):
        """原流按下时撤销该对象的待发和在途动作。"""
        self.claimed = target
        queued = self.pending.get(id(self.virtual))
        if queued and queued.target == target:
            del self.pending[id(self.virtual)]
        peer = self.active.get(id(self.virtual))
        if peer and peer.target == target:
            self._yield_virtual(peer)

    def submit(self, token, seq, op, point):
        """整个让出与接管过程互斥。Qt 回调重入或投递结果未知时冻结并保留现场。"""
        if self.busy or self.frozen:
            self.frozen = True
            return "frozen"
        self.busy = True
        try:
            return self._submit(token, seq, op, point)
        except RuntimeError:
            self.frozen = True
            return "frozen"
        finally:
            self.busy = False

    def _submit(self, token, seq, op, point):
        """过期、重复、乱序均不转发。真人按下时无条件撤销同一对象的虚拟计划。"""
        device = token.device
        if op == "down":
            if self.pending.get(id(device)) is not token or seq != 0 or token.next_seq:
                return "stale"
            del self.pending[id(device)]
            if token.denied:
                return "occupied"
            target = self._hit(point)
            if target != token.target or point != token.last:
                return "changed"
            if device is self.primary:
                self.claim(target)
                if self._hit(point) != target:
                    return "changed"
            else:
                owner = self.active.get(id(self.primary))
                if self.claimed is target or owner and owner.target == target:
                    return "occupied"
            self.active[id(device)] = token
        elif self.active.get(id(device)) is not token or seq != token.next_seq or op not in ("move", "up"):
            return "stale"
        self._send(token, op, point)
        if op == "up":
            del self.active[id(device)]
            if device is self.primary:
                self.claimed = None
        return "sent"


def _require(condition, reason):
    """任何条件或实际画面不符都中止本组合，不尝试补发。"""
    if not condition:
        raise RuntimeError(reason)


def _trial(window, primary, virtual, obj, mode, side):
    """按实际场景计算交互落点，以事件之外的项属性和渲染帧独立验收。"""
    window.show()
    QGuiApplication.processEvents()
    items = [window.findChild(QQuickItem, name) for name in "ab"]
    handlers = [item.findChild(QObject, "drag") for item in items]
    receiver = _Receiver(window, primary, virtual)
    initial = [(item.x(), item.y()) for item in items]
    expected, trace = initial[:], []
    dx = 1 if obj == 0 else -1

    def center(index):
        """只在夹具中挑选有变化的按下位置。"""
        item = items[index]
        return (int(item.x() + item.width() / 2) + side, int(item.y() + item.height() / 2) - side)

    def step(token, seq, op, point, status="sent", delta=None):
        """逐帧检查双方移动和未获授权时的静止，另记录 Qt 当前拖动状态。"""
        observed = receiver.submit(token, seq, op, point)
        _require(observed == status, "接收结果不符")
        if delta:
            index, x, y = delta
            expected[index] = initial[index][0] + x, initial[index][1] + y
        positions = [(item.x(), item.y()) for item in items]
        _require(positions == expected and _painted(window, expected), "对象位置或渲染结果不符")
        trace.append({"device": "user" if token.device is primary else "virtual",
                      "op": op, "result": observed, "xy": positions,
                      "active": [h.property("active") for h in handlers]})

    x, y = center(obj)
    old = None
    if mode in ("pending", "interrupt", "held"):
        old = receiver.prepare(virtual, (x, y))
        if mode != "pending":
            step(old, 0, "down", (x, y))
        if mode == "interrupt":
            step(old, 1, "move", (x + 42 * dx, y + 20), delta=(obj, 42 * dx, 20))
            _require(handlers[obj].property("active"), "未进入原生拖动")
    # 用户在当前对象上按下，包含虚拟操作刚刚改变位置的情况。
    a, b = center(obj)
    user = receiver.prepare(primary, (a, b))
    step(user, 0, "down", (a, b))
    _require(not handlers[obj].property("active"), "旧拖动没有交还")
    step(user, 1, "move", (a + 46 * dx, b - 20), delta=(obj, a - x + 46 * dx, b - y - 20))
    if mode in ("busy", "delayed"):
        old = receiver.prepare(virtual, center(obj))
    if mode == "busy":
        step(old, 0, "down", old.last, "occupied")
    if mode == "parallel":
        index = 1 - obj
        v, w = center(index)
        old = receiver.prepare(virtual, (v, w))
        step(old, 0, "down", (v, w))
        step(old, 1, "move", (v - 54 * dx, w + 25), delta=(index, -54 * dx, 25))
        _require(all(h.property("active") for h in handlers), "无关对象遭到阻塞")
        step(old, 2, "up", old.last)
    # 同一事件编号也不能跨代次生效。延迟组则保留整条指令到用户交还后再尝试。
    if mode != "delayed":
        stale = "down" if mode == "pending" else "move"
        step(old, 0 if stale == "down" else old.next_seq, stale, (x, y), "stale")
        step(old, old.next_seq, "up", (x, y), "stale")
    _require(handlers[obj].property("active"), "旧动作干扰了用户持键")
    step(user, 2, "move", (a + 88 * dx, b + 12), delta=(obj, a - x + 88 * dx, b - y + 12))
    if mode == "delayed":
        # 用户又将对象拖回排队时位置，单靠坐标和对象相同不能重放旧计划。
        step(user, 3, "move", (a + 46 * dx, b - 20), delta=(obj, a - x + 46 * dx, b - y - 20))
        step(user, 4, "up", user.last)
        step(old, 0, "down", old.last, "occupied")
    else:
        step(user, 3, "up", user.last)
    p, q = center(obj)
    fresh = receiver.prepare(virtual, (p, q))
    step(fresh, 0, "down", (p, q))
    step(old, 1, "move", (p - 24, q), "stale")
    step(fresh, 1, "move", (p + 40 * dx, q + 12), delta=(obj, p - x + 40 * dx, q - y + 12))
    step(fresh, 2, "up", fresh.last)
    _require(not receiver.active and not receiver.pending and not any(h.property("active") for h in handlers),
             "交还后仍有残余手势")
    _require(receiver.releases == int(mode in ("interrupt", "held")), "虚拟按键释放次数异常")
    return trace


def _fault(window, primary, virtual, mode):
    """制造目标变动、重入和交还故障。冻结后后续事件一律不得到达窗口。"""
    window.show()
    QGuiApplication.processEvents()
    receiver = _Receiver(window, primary, virtual)
    token = receiver.prepare(virtual, (120, 98))
    _require(receiver.submit(token, 0, "down", token.last) == "sent", "未建立虚拟手势")
    if mode != "missing_passive_up":
        _require(receiver.submit(token, 1, "move", (162, 122)) == "sent" and token.captured, "拖动准备失败")

    callback = []
    if mode == "hidden":
        token.target.setVisible(False)
    elif mode == "detached":
        token.target.setParentItem(None)
    elif mode == "reentry":
        nested = receiver.prepare(primary, (520, 338))
        token.target.xChanged.connect(lambda: callback.append(receiver.submit(nested, 0, "down", nested.last)))

    actual = _deliver
    calls = []

    def simulate(*args):
        """仅在指定故障模拟空捕获或未送达的抬起，其他事件交给原生处理器。"""
        op = args[4]
        calls.append(op)
        if mode in ("missing_up", "missing_passive_up") and op == "up":
            return None
        grab = actual(*args)
        return None if mode == "lost_grab" else grab

    with patch.object(sys.modules[__name__], "_deliver", side_effect=simulate):
        if mode in ("missing_up", "missing_passive_up"):
            user = receiver.prepare(primary, token.last)
            status = receiver.submit(user, 0, "down", user.last)
            _require(calls == ["up"] and not receiver.releases, "未核实交还便继续接管")
        else:
            status = receiver.submit(token, 2, "move", (184, 143))
            _require(calls == ([] if mode in ("hidden", "detached") else ["move"]), "错误转发")
        _require(status == "frozen" and receiver.frozen, "异常后未冻结")
        count = len(calls)
        _require(receiver.submit(token, 2, "move", (200, 180)) == "frozen" and count == len(calls),
                 "异常后继续派发")
    if mode == "reentry":
        _require(callback == ["frozen"], "回调未被拒绝")
    return {"frozen": receiver.frozen, "attempted": calls, "releases": receiver.releases}


def _orders(component, devices):
    """两段五事件手势所有保持各自顺序的交错，排除两种完全串行。"""
    cases = passed = held_together = 0
    failures = []
    for indices in combinations(range(10), 5):
        if indices[-1] < 5 or indices[0] >= 5:
            continue
        with _scene(component) as window:
            first = cases % 2
            left = 32 + cases % 71
            top = 40 + cases % 113
            base = [(left, top), (436 + cases % 36, 270 - cases % 53)]
            items = [window.findChild(QQuickItem, name) for name in "ab"]
            handlers = [item.findChild(QObject, "drag") for item in items]
            for item, (x, y) in zip(items, base):
                # 仅在事件开始前布置不同的初始画布，接收端既不读取也不写入预期坐标。
                item.setPosition(QPointF(x, y))
            window.show()
            QGuiApplication.processEvents()
            router = _Receiver(window, *devices)
            history, tokens, steps = base[:], {}, [0, 0]
            both = False
            cases += 1
            try:
                for idx in range(10):
                    role = int(idx not in indices)
                    obj = role ^ first
                    step = steps[role]
                    op = ("down", "move", "move", "move", "up")[step]
                    delta = (0, 46, 92, 55, 55)[step] * (1 if obj == 0 else -1)
                    x, y = base[obj]
                    local = 18 + cases % 42, 15 + cases % 30
                    point = x + delta + local[0], y + local[1] + delta // 3
                    if not step:
                        tokens[role] = router.prepare(devices[role], point)
                    result = router.submit(tokens[role], step, op, point)
                    _require(result == "sent", "投递或捕获异常")
                    steps[role] += 1
                    history[obj] = x + delta, y + delta // 3
                    _require([item.position().toTuple() for item in items] == history, "位置串扰")
                    for pos, handler in enumerate(handlers):
                        owner = first ^ pos
                        count = steps[owner]
                        _require(handler.property("active") == (1 < count < 5), "激活串扰")
                        if 0 < count < 5:
                            _require(handler.property("sourceDevice") is devices[owner]
                                     and handler.property("held") == Qt.LeftButton.value, "归属串扰")
                    both |= all(1 < n < 5 for n in steps)
                _require(not router.active and not router.pending and _painted(window, history), "收尾异常")
                passed += 1
                held_together += int(both)
            except RuntimeError as error:
                if len(failures) < 3:
                    failures.append([indices, idx, str(error)])
    return {"cases": cases, "passed": passed, "both_active": held_together, "failures": failures}


class _PrimaryApp(QGuiApplication):
    """自有离屏窗口的原始输入照常交给 Qt。只撤销争用对象上的虚拟流。"""

    router = None

    def notify(self, target, event):
        """本地窗口接收真实 Qt Test 事件，不替主流重构按下、移动和释放。"""
        router = self.router
        if (router is None or target is not router.window or event.type() not in
                (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease)
                or event.pointingDevice() is not router.primary):
            return super().notify(target, event)
        # 原流即使在接管或异常时也必须正常送达。异常只冻结虚拟端。
        if router.busy:
            router.frozen = True
            return super().notify(target, event)
        router.busy = True
        release = event.type() == QEvent.MouseButtonRelease
        try:
            if not release:
                try:
                    router.claim(router._hit(event.position().toTuple()))
                except RuntimeError:
                    router.frozen = True
            return super().notify(target, event)
        finally:
            if release and event.buttons() == Qt.NoButton:
                router.claimed = None
            router.busy = False


def _native(window, primary, virtual, idx, scenario):
    """原流经 QWindow 的正常 Qt Test 入口，未调用 prepare 或 submit。"""
    app = QGuiApplication.instance()
    window.show()
    app.processEvents()
    items = [window.findChild(QQuickItem, n) for n in "ab"]
    handles = [item.findChild(QObject, "drag") for item in items]
    user = items[idx]
    other = items[1-idx]
    router = app.router = _Receiver(window, primary, virtual)
    start = user.position()
    point = (start + QPointF(27, 27)).toPoint()
    movement = QPoint(44 if not idx else -44, 28)
    down = False

    def original_press():
        """用户当前点按住，原生处理器应记录主设备。"""
        nonlocal down
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, point, 1)
        down = True
        _require(handles[idx].property("sourceDevice") is primary
                 and handles[idx].property("held") == Qt.LeftButton.value, "主输入没有到达")

    try:
        if scenario in ("parallel", "busy"):
            original_press()
        goal = other if scenario == "parallel" else user
        target = (goal.position() + QPointF(27, 27)).toTuple()
        virtual_gesture = router.prepare(virtual, target)
        if scenario == "busy":
            _require(router.submit(virtual_gesture, 0, "down", target) == "occupied", "未保护主操作")
        elif scenario != "queued":
            _require(router.submit(virtual_gesture, 0, "down", target) == "sent", "虚拟按下未送达")
            delta = QPointF(-movement if scenario == "parallel" else movement)
            move = (QPointF(*target) + delta).toTuple()
            _require(router.submit(virtual_gesture, 1, "move", move) == "sent"
                     and goal.position() == QPointF(*move) - QPointF(27, 27), "虚拟移动不符")
            if scenario == "takeover":
                point += movement
        if not down:
            original_press()
        _require(QGuiApplication.mouseButtons() == Qt.LeftButton, "按键状态串扰")
        position = user.position()
        second = other.position()
        QTest.mouseMove(window, point + movement, 1)
        _require(user.position() == position + movement and other.position() == second
                 and handles[idx].property("active"), "原设备拖动被干扰")
        if scenario == "parallel":
            _require(all(h.property("active") for h in handles), "两侧未同时拖动")
            _require(router.submit(virtual_gesture, 2, "up", virtual_gesture.last) == "sent",
                     "虚拟手势未交还")
        else:
            _require(router.submit(virtual_gesture, 0, "down", target) == "stale" and
                     router.submit(virtual_gesture, 2, "up", target) == "stale", "迟到事件未被拒绝")
        _require(QGuiApplication.mouseButtons() == Qt.LeftButton and handles[idx].property("active"),
                 "提前释放用户输入")
        end = point + movement + QPoint(13, 12)
        QTest.mouseMove(window, end, 1)
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, end, 1)
        down = False
        _require(user.position() == position + (end - point) and other.position() == second
                 and not any(h.property("active") for h in handles)
                 and QGuiApplication.mouseButtons() == Qt.NoButton and not router.frozen
                 and not router.active and not router.pending and router.claimed is None
                 and router.releases == int(scenario == "takeover")
                 and _painted(window, [it.position().toTuple() for it in items]), "正常主流收尾异常")
    finally:
        app.router = None
        if down:
            QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, point, 1)


def probe():
    """仅在离屏专用进程运行，自有窗口中双方输入均为合成事件。"""
    required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software",
                "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"}
    if QGuiApplication.instance() is not None or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("仅限独立离屏进程")
    app = _PrimaryApp([])
    if app.platformName() != "offscreen":
        raise RuntimeError("拒绝在真实桌面上运行")
    app.setQuitOnLastWindowClosed(False)
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_SCENE, QUrl())
    primary = QPointingDevice.primaryPointingDevice()
    virtual = QPointingDevice("virtual", 288, QInputDevice.Mouse, QPointingDevice.Generic,
                              QInputDevice.Position, 1, 3, "virtual")
    modes = ("pending", "held", "interrupt", "busy", "parallel", "delayed")
    report = {"qt": qVersion(), "platform": app.platformName(), "cases": 0,
              "passed": 0, "failed": [], "passed_by_mode": dict.fromkeys(modes, 0)}
    for obj, mode, side in product((0, 1), modes, (-11, 7)):
        report["cases"] += 1
        with _scene(component) as window:
            try:
                trace = _trial(window, primary, virtual, obj, mode, side)
            except RuntimeError as exc:
                report["failed"].append([obj, mode, side, str(exc)])
                continue
        report["passed"] += 1
        report["passed_by_mode"][mode] += 1
        if (obj, mode, side) == (0, "interrupt", -11):
            report["interrupt_example"] = trace
    report["orders"] = _orders(component, (primary, virtual))
    report["window_entry"] = []
    for idx, scenario in product((0, 1), ("parallel", "takeover", "busy", "queued")):
        with _scene(component) as window:
            _native(window, primary, virtual, idx, scenario)
        report["window_entry"].append([idx, scenario])
    report["faults"] = {}
    for mode in ("hidden", "detached", "reentry", "lost_grab", "missing_up", "missing_passive_up"):
        with _scene(component) as window:
            report["faults"][mode] = _fault(window, primary, virtual, mode)
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    sys.exit(int(not result["cases"] or result["passed"] != result["cases"]
                 or result["orders"]["passed"] != result["orders"]["cases"]))
