"""在上轮完全相同的 Qt 6 夹具内，只改变事件路由和工具状态作用域。"""
from dataclasses import dataclass
from itertools import combinations, product
import json
import os

from PySide6.QtCore import QEvent, QPointF, Qt, qVersion
from PySide6.QtGui import QMouseEvent, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView
from shiboken6 import isValid

from . import graphics_probe as original
from .native6 import conflicts
from .native6.scope import Tables, load


_SCENE_PHASES = {kind for _, kind in original._TYPES.values()}
_PHASE = {kind: name for name, (kind, _) in original._TYPES.items()}


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


class _Cancelled(RuntimeError):
    """已证实在原生工具执行前撤销。"""


class _CanvasApp(QApplication):
    """只为本进程的实验视口区分来源。主设备事件仍由 Qt 的窗口及场景分发。"""

    router = None

    def notify(self, target, event):
        """原生事件在虚拟回调中重入时也必须读到原场景状态。"""
        router = self.router
        if (router is None or (event.type() not in _PHASE and event.type() != QEvent.MouseButtonDblClick) or not isinstance(event, QMouseEvent)
                or target not in router.ports):
            return super().notify(target, event)
        view = router.ports[target]
        phase = _PHASE.get(event.type(), "down")
        if event.pointingDevice() is router.devices[1]:
            try:
                router.send(view, phase, event)
            except _Cancelled:
                return True
            except Exception as exc:
                router.error = exc
            return True
        if phase == "down":
            router.handoff(view.itemAt(event.position().toPoint()))
        if not router.active:
            return super().notify(target, event)
        answer = []

        def primary():
            """在原表下由 Qt 处理嵌套原流，不能把它当成新一代虚拟输入。"""
            router.primary_depth += 1
            try:
                answer.append(QApplication.notify(self, target, event))
            finally:
                router.primary_depth -= 1

        try:
            router.tables.run(0, primary)
        except Exception as exc:
            router.error = exc
        return bool(answer and answer[0])


@dataclass(eq=False)
class _Gesture:
    """身份按实例区分。代次从准备按下开始，结束后不能复活。"""

    device: int
    view: QGraphicsView
    target: QGraphicsItem
    down: QPointF
    transform: QTransform
    position: QPointF
    index: int = 0


class _Gate(QGraphicsRectItem):
    """先于其他实验过滤器注册，在其回调返回后、原生图元执行前作最后复查。"""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def sceneEventFilter(self, watched, event):
        """重入的主端输入永远放行。只拦截已经失效的本次定向派发。"""
        owner = self.owner
        token = owner.active
        if token is None or owner.primary_depth:
            # 顶层覆盖物可能拒收，必须以主端真正抵达的图元补判接管。
            if event.type() in (QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseDoubleClick):
                owner.handoff(watched)
            return False
        if event.type() not in _SCENE_PHASES:
            return False
        if watched is not token.target or not owner.allowed(token):
            owner.revoke(token)
            return True
        owner.entered = True
        return False


class _Isolated(original.DirectedScene):
    """作用域只适用于自建的无选区、无分组、无自定义操作的平移工具。"""

    def __init__(self, library, views, devices, route, *, isolated=True):
        super().__init__()
        self.app = QApplication.instance()
        self.scene = views[0].scene()
        self.ports = {v.viewport(): v for v in views}
        self.devices, self.isolated = devices, isolated
        self.slots = {d.systemId(): i + 1 for i, d in enumerate(devices)}
        self.targets = tuple(self.scene.items())
        self.active, self.error = None, None
        self.primary_depth = 0
        self.tokens = {}
        self.retired = set()
        self.traces = []
        self.tables = Tables(library, self.scene)
        self.gate = _Gate(self)
        self.scene.addItem(self.gate)
        for item in self.targets:
            item.installSceneEventFilter(self.gate)
        self.scene.selectionChanged.connect(self.changed)
        self.app.router = self

    def changed(self):
        """共享选区瞬间变化后即使又恢复也不能执行旧操作。"""
        for token in tuple(self.tokens.values()):
            self.revoke(token)

    def handoff(self, target):
        """接管包括还在排队的按下，不补发可能改变选择的释放。"""
        for token in tuple(self.tokens.values()):
            if target is token.target:
                self.revoke(token)

    def revoke(self, token):
        """立即作废。处于嵌套回调时必须等原生表还原后再回收。"""
        if self.tokens.get(token.device) is token:
            del self.tokens[token.device]
            self.retired.add(token.device)
            if not self.active:
                self.collect()

    def collect(self):
        """销毁过期局部状态，保留主端与已生效的位置。"""
        for device in self.retired:
            self.held.pop(device, None)
            self.tables.cancel(self.slots[device])
        self.retired.clear()

    def allowed(self, token):
        """限制固定工具语义及共同操作边界，拒绝选区、变换或所有权冲突。"""
        target, view = token.target, token.view
        flags = QGraphicsItem.GraphicsItemFlag
        forbidden = (flags.ItemIsSelectable | flags.ItemIsFocusable | flags.ItemIsPanel
                     | flags.ItemIgnoresTransformations)
        return (not self.error and self.tokens.get(token.device) is token
                and view in self.ports.values() and isValid(view) and view.isVisible()
                and view.scene() is self.scene and token.transform == view.viewportTransform()
                and token.transform.isInvertible() and target in self.targets and isValid(target)
                and target.scene() is self.scene and not target.parentItem() and not target.group()
                and target.isEnabled() and target.isVisible() and target.pos() == token.position
                and not target.flags() & forbidden and target.flags() & flags.ItemIsMovable
                and target.acceptedMouseButtons() & Qt.LeftButton and not self.scene.selectedItems()
                and not self.scene.activePanel() and self.scene.mouseGrabberItem() is not target
                and not any(t is not token and t.target is target for t in self.tokens.values()))

    def prepare(self, view, event):
        """在进入队列前固定来源、视口、目标和按下位置。"""
        device = event.pointingDevice().systemId()
        _require(not self.active and not self.error and event.pointingDevice() in self.devices
                 and device in self.slots and device not in self.tokens
                 and event.type() == QEvent.MouseButtonPress and view in self.ports.values()
                 and isValid(view) and view.scene() is self.scene, "按下来源或代次无效")
        target = view.itemAt(event.position().toPoint())
        _require(target in self.targets and isValid(target), "未命中本次画布对象")
        token = _Gesture(device, view, target, event.position(), view.viewportTransform(), target.pos())
        self.tokens[device] = token
        if not self.allowed(token):
            self.revoke(token)
            raise RuntimeError("无法证明本次手势独立")
        return token

    def send(self, view, phase, event):
        """仅供没有排队的原同步夹具使用。异步输入需要显式携带准备时的代次和序号。"""
        token = (self.prepare(view, event) if phase == "down"
                 else self.tokens.get(event.pointingDevice().systemId()))
        if not token:
            raise _Cancelled("无有效按下")
        _require(view is token.view and _PHASE[event.type()] == phase, "手势或视口不匹配")
        self.submit(token, token.index, event)

    def submit(self, token, index, event):
        """不让旧代次或乱序帧修改新抓取。操作结果未知时禁用后续实验动作。"""
        device = token.device
        phase = _PHASE.get(event.type())
        _require(not self.active and self.tokens.get(device) is token, "已撤销或重入")
        if (not self.allowed(token) or index != token.index or phase is None
                or (phase == "down") != (index == 0)
                or event.pointingDevice() is not self.devices[self.slots[device] - 1]
                or event.button() != (Qt.NoButton if phase == "move" else Qt.LeftButton)
                or event.buttons() != (Qt.NoButton if phase == "up" else Qt.LeftButton)
                or (not index and (event.position() != token.down
                    or token.view.itemAt(event.position().toPoint()) is not token.target))):
            self.revoke(token)
            raise RuntimeError("手势已失效")
        focus = self.scene.focusItem()
        grab = self.scene.mouseGrabberItem()

        def dispatch():
            """使用原图元的鼠标事件处理器，不代写位置。"""
            accepted = original.DirectedScene.send(self, token.view, phase, event)
            if not self.entered and self.tokens.get(device) is not token:
                raise _Cancelled("原生执行前已撤销")
            _require(self.entered and accepted, "图元未处理事件")

        self.active, self.entered = token, False
        try:
            if self.isolated:
                self.tables.run(self.slots[device], dispatch)
            else:
                dispatch()
            token.position = token.target.pos()
            _require(self.allowed(token) and self.scene.focusItem() is focus
                     and self.scene.mouseGrabberItem() is grab, "作用域内原有状态发生变化")
            token.index += 1
            if phase == "up":
                del self.tokens[device]  # 让检查器看到原生释放结果，不替它清表。
        except _Cancelled:
            raise
        except Exception as exc:
            self.error = exc
            self.changed()
            raise
        finally:
            self.active = None
            self.collect()

    def after_event(self):
        """只读出原生状态表，由独立轨迹检查器推导预期。"""
        if self.error:
            raise self.error
        self.traces.append(self.tables.counts())

    def close(self):
        """离屏场景退出前收回实验状态。"""
        self.app.router = None
        self.scene.selectionChanged.disconnect(self.changed)
        self.changed()
        self.gate.owner = None
        self.scene.removeItem(self.gate)
        self.tables.close()


def _audit(case, counts, isolated):
    """由输入顺序独立推导逐帧表占用。负对照只接受投递完全正确却发生位置错乱。"""
    _require(case["released"] and all(case[k] for k in original._CHECKS if k not in ("positions_ok", "pixels_ok")),
             "事件或捕获对照失效")
    normal = isolated or case["solo"] is not None
    _require(case["positions_ok"] == normal, "未复现预期的位置差异")
    expected = [0, 0, 0]
    for frame, actual in zip(case["trace"], counts, strict=True):
        _require(frame["pixels_ok"] == frame["positions_ok"], "整幅渲染结果与几何判据不同")
        actor = frame["actor"]
        slot = actor + 1 if isolated and (actor or case["route"] == "direct") else 0
        if frame["phase"] != "down":
            expected[slot] = int(frame["phase"] == "move")
        _require(actual == tuple(expected), "原生表占用与独立输入计划不符")


def _matrix(lib, isolated):
    """不传递期望答案。独立复用原实验的输入生成器、图元与每步检查器。"""
    records = []

    def attach(views, devices, route):
        """记录工具状态，只从真实的两张设备表和场景表取证。"""
        router = _Isolated(lib, views, devices, route, isolated=isolated)
        records.append(router.traces)
        return router

    rows = []
    for count, route in product((1, 2), ("default", "mixed", "direct")):
        controls = [original.run(count, route, solo=k, adapter=attach) for k in (0, 1)]
        trials = [original.run(count, route, f, r, adapter=attach) for f, r in product((0, 1), repeat=2)]
        for case, counts in zip(controls + trials, records[-6:], strict=True):
            _audit(case, counts, isolated)
        summary = {"views": count, "route": route, "solo_passed": len(controls), "dual_total": len(trials),
                   "dual_passed": sum(original._success(t) for t in trials),
                   "event_passed": sum(t["delivery_ok"] for t in trials),
                   "pixels_passed": sum(all(f["pixels_ok"] for f in t["trace"]) for t in trials),
                   "anchors": records[-4], "example": trials[0]["trace"]}
        rows.append(summary)
        _require(all(trace[-1] == (0, 0, 0) for trace in records[-6:]), "原生起点表未释放")
    return rows


def _orders(lib):
    """主端原视口、虚拟端从同一视口分流，穷举两条五事件流按住期重合的全部排列。"""
    passed = together = 0
    trace = []

    def attach(views, devices, route):
        """每次返回隔离的新画布与计数轨迹。"""
        router = _Isolated(lib, views, devices, route)
        trace.clear()
        trace.append(router.traces)
        return router

    for indices in combinations(range(10), 5):
        if indices[-1] == 4 or indices[0] == 5:
            continue
        steps = [iter((("down", 0), ("move", 1), ("move", 2), ("move", 3), ("up", 3)))
                 for _ in range(2)]
        order = []
        for index in range(10):
            actor = int(index not in indices)
            order.append((actor, *next(steps[actor])))
        result = original.run(adapter=attach, order=order)
        _audit(result, trace[0], True)
        together += any(counts == (1, 0, 1) for counts in trace[0])
        passed += 1
    return {"overlap": passed, "both_moving": together}


def probe():
    """不接收真实客户端或已有 Qt 实例。只加载与此离屏解释器匹配的实验构建。"""
    _require(QApplication.instance() is None and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
             "须在专用离屏进程内运行")
    app = _CanvasApp([])
    app.setQuitOnLastWindowClosed(False)
    lib = load()
    report = {"qt": qVersion(), "platform": app.platformName(), "scale": app.devicePixelRatio()}
    for key, isolated in (("routing_only", False), ("isolated", True)):
        rows = _matrix(lib, isolated)
        report[key] = {"cases": rows, "dual_passed": sum(row["dual_passed"] for row in rows),
                       "solo_passed": sum(row["solo_passed"] for row in rows)}
    report["orders"] = _orders(lib)
    _require(report["orders"] == {"overlap": 250, "both_moving": 240}, "交错顺序未覆盖")
    report["conflicts"] = conflicts.run(lib, _Isolated)
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, ensure_ascii=False))
    if result["isolated"]["dual_passed"] != 24 or result["routing_only"]["dual_passed"]:
        raise SystemExit(1)
