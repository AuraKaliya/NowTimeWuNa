"""公开 API 共享画布对照。主端始终交给原生图元，虚拟端运行接纳的独立拖动工具。"""

import json
from contextlib import contextmanager
from itertools import product

from PySide6.QtCore import QPointF, Qt, qVersion
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPointingDevice, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QGraphicsEllipseItem, QGraphicsItem, QGraphicsPolygonItem, QGraphicsRectItem,
    QGraphicsScene, QGraphicsView,
)

from . import graphics_probe as base
from .public_canvas import CanvasTool


def _require(ok, why):
    """即使启用优化也核对实际结果。"""
    if not ok:
        raise RuntimeError(why)


class _Watch(QGraphicsRectItem):
    """独立于路由的收件记录。Qt 后装的过滤器先收到真实目标事件。"""

    def __init__(self, scene, items):
        super().__init__()
        self.events = []
        self.reenter = None
        self.setVisible(False)
        scene.addItem(self)
        for item in items:
            item.installSceneEventFilter(self)

    def sceneEventFilter(self, watched, event):
        """原生事件只记录公开可见字段，不臆测已丢失的来源信息。"""
        if any(event.type() in pair for pair in base._TYPES.values()):
            if self.reenter:
                self.reenter()
            device = event.pointingDevice() if isinstance(event, QMouseEvent) else None
            self.events.append((watched, event.type(), event.modifiers(), event.button(), event.buttons(), device))
        return False


class _Grid(QGraphicsRectItem):
    """测试宿主自身的网格约束在两条路径中都应生效。"""

    def itemChange(self, kind, value):
        """量化控件移动，验证原地反向时不会积累误差。"""
        if kind == QGraphicsItem.ItemPositionChange:
            return QPointF(10 * round(value.x() / 10), 10 * round(value.y() / 10))
        return super().itemChange(kind, value)


@contextmanager
def _fixture(app, layout="original", count=1, swap=False, *, install=True):
    """两个设备共用一个场景。不同视口各有自己的坐标变换。"""
    scene = QGraphicsScene(0, 0, 510, 300)
    views = [QGraphicsView(scene) for _ in range(count)]
    devices = QPointingDevice.primaryPointingDevice(), base._device(1)
    items = [QGraphicsRectItem(0, 0, 60, 60), QGraphicsRectItem(0, 0, 60, 60)]
    parents = []
    if layout == "transform":
        items = [QGraphicsEllipseItem(-10, -5, 60, 50), QGraphicsPolygonItem(
            QPolygonF([QPointF(-15, 20), QPointF(20, -10), QPointF(55, 20), QPointF(20, 50)]))]
    if layout == "grid":
        items[1] = _Grid(0, 0, 60, 60)
        items[1].setFlag(QGraphicsItem.ItemSendsGeometryChanges)
    try:
        for i, item in enumerate(items):
            if layout == "transform":
                parent = QGraphicsRectItem()
                scene.addItem(parent)
                parents.append(parent)
                parent.setRotation((17, -33)[i])
                parent.setScale((1.3, .8)[i])
                scene.addItem(item)
                item.setParentItem(parent)
                item.setPos(parent.mapFromScene(QPointF(52 + i * 240, 103 + i * 51)))
            else:
                scene.addItem(item)
                item.setPos(*base._ORIGINS[i])
            item.setBrush((QColor("red"), QColor("blue"))[i])
            item.setFlag(QGraphicsItem.ItemIsMovable)
        if swap:
            items.reverse()
        for i, view in enumerate(views):
            view.resize(800, 520)
            if i:
                view.scale(1.25, 1.25)
            view.show()
        app.processEvents()
        tool = CanvasTool(scene, devices[1], [items[1]]) if install else None
        watch = _Watch(scene, items)
        yield scene, views, devices, items, tool, watch
    finally:
        for view in views:
            view.close()
            view.setScene(None)
        for item in items:
            if item.parentItem():
                item.setParentItem(None)
        for parent in parents:
            if parent.parentItem():
                parent.setParentItem(None)
        scene.clear()


def _event(view, device, actor, phase, where):
    """构造视口输入点，两个设备均使用普通左键并保留各自修饰键。"""
    p = view.mapFromScene(where)
    return QMouseEvent(base._TYPES[phase][0], p, view.viewport().mapToGlobal(p),
                       Qt.NoButton if phase == "move" else Qt.LeftButton,
                       Qt.NoButton if phase == "up" else Qt.LeftButton, base._MODS[actor], device)


def _anchor(item):
    """夹具在图元内选择一个偏离中心的点，使用真实图元映射。"""
    return item.mapToScene(QPointF(20, 20))


def _frame(scene, items):
    """独立渲染唯一的测试场景。重叠时只采样实际可见的最上层颜色。"""
    frame = QImage(510, 300, QImage.Format_RGB32)
    frame.fill(Qt.white)
    painter = QPainter(frame)
    try:
        scene.render(painter)
    finally:
        painter.end()
    for item in items:
        point = _anchor(item).toPoint()
        top = scene.items(QPointF(point))[0]
        _require(top in items and frame.pixelColor(point) == top.brush().color(), "画面采样异常")


def _owner(scene):
    """记录离屏应用保留的主流状态，避免由事件送达推断原输入未变。"""
    return (scene.mouseGrabberItem(), scene.focusItem(), frozenset(scene.selectedItems()),
            QApplication.focusWidget(), QApplication.mouseButtons(), QApplication.keyboardModifiers())


def _dual(app, layout, count, swap, first, release):
    """交错按下、原生与虚拟移动、先后松开。原始条件沿用旧反例的起点和每次事件。"""
    with _fixture(app, layout, count, swap) as (scene, views, devices, items, tool, watch):
        origins = [_anchor(item) for item in items]
        wanted = origins[:]
        offsets = [None, None]
        held, seq, trace = [False, False], 0, []
        for actor, phase, step in base._schedule(first, release):
            view = views[actor % count]
            origin = origins[actor]
            if layout == "cross":
                # 以同一点为中继，完全重叠后分离。
                delta = (origins[1-actor] - origin) * (0, .5, .83, 1)[step]
            else:
                delta = QPointF(*base._STEP[actor]) * step
            event = _event(view, devices[actor], actor, phase, origin + delta)
            actual = view.mapToScene(event.position().toPoint())
            if phase == "down":
                offsets[actor] = actual - origin
            held[actor] = phase != "up"
            wanted[actor] = actual - offsets[actor]
            watch.events.clear()
            if actor:
                before = _owner(scene)
                if phase == "down":
                    token = tool.prepare(view, items[actor], event)
                _require(tool.submit(token, seq, event) == "received", "虚拟端未接收")
                seq += 1
            else:
                app.sendEvent(view.viewport(), event)
            app.processEvents()
            if actor:
                _require(before == _owner(scene), "虚拟移动改写了原流状态")
            expected = (items[actor], base._TYPES[phase][1-actor], base._MODS[actor], event.button(),
                        event.buttons(), devices[actor] if actor else None)
            _require(watch.events == [expected], "按键、目标或来源不符")
            _require(scene.mouseGrabberItem() is (items[0] if held[0] else None)
                     and tool.capture is (items[1] if held[1] else None), "两路捕获串扰")
            _require(all((_anchor(it) - pos).manhattanLength() < 1e-6
                         for it, pos in zip(items, wanted)), "中途位置错误")
            _frame(scene, items)
            trace.append(dict(actor=actor, phase=phase, actual=[it.pos().toTuple() for it in items],
                              held=held[:], scene_point=actual.toTuple()))
        return trace


def _selection(app, mode):
    """用户保持 A 选中，可选 C 参加原生组拖。以不安装工具时的操作作为对照。"""
    traces = []
    for enabled in (False, True):
        with _fixture(app, install=enabled) as (scene, views, devices, items, tool, watch):
            a, b = items
            c = QGraphicsRectItem(0, 0, 51, 44)
            scene.addItem(c)
            c.setPos(362, 180)
            for it in (a, c):
                it.setFlag(QGraphicsItem.ItemIsSelectable)
                it.setFlag(QGraphicsItem.ItemIsMovable)
            a.setSelected(True)
            c.setSelected(mode == "group")
            history, seq = [], 0
            for actor, phase, step in base._schedule(1, 1):
                view = views[0]
                origin = QPointF(*base._ORIGINS[actor]) + QPointF(20, 20)
                pt = origin + QPointF(*base._STEP[actor]) * step
                event = _event(view, devices[actor], actor, phase, pt)
                before = (a.pos(), c.pos(), frozenset(scene.selectedItems()),
                          scene.mouseGrabberItem(), scene.focusItem())
                if actor and enabled:
                    if phase == "down":
                        token = tool.prepare(view, b, event)
                    _require(tool.submit(token, seq, event) == "received", "无关选区阻塞目标")
                    seq += 1
                elif not actor and mode == "group":
                    app.sendEvent(view.viewport(), event)
                app.processEvents()
                after = (a.pos(), c.pos(), frozenset(scene.selectedItems()),
                         scene.mouseGrabberItem(), scene.focusItem())
                if actor:
                    _require(before == after, "虚拟端改变了选区、原生捕获或其他对象")
                history.append((a.pos(), c.pos(), a.isSelected(), c.isSelected()))
            _require(b.pos() == QPointF(230, 110 if enabled else 70), "虚拟对象没有按预期移动")
            if mode == "group":
                _require(a.pos() == QPointF(110, 70) and c.pos() == QPointF(422, 180), "组拖未生效")
            else:
                _require(a.pos() == QPointF(50, 70) and a.isSelected(), "闲置选中图元被改变")
            traces.append(history)
    _require(traces[0] == traces[1], "用户组拖轨迹偏离原版基准")


def _priority(app, mode):
    """同对象接管始终由原生事件继续，旧动作及延迟提交均不能复活。"""
    with _fixture(app) as (scene, views, devices, items, tool, watch):
        a, b = items
        v = views[0]
        def packet(phase, point, source=1):
            """设备身份来自实际事件。"""
            return _event(v, devices[source], source, phase, point)

        start = _anchor(b)
        down = packet("down", start)
        token = tool.prepare(v, b, down)
        _require(token is not None, "未取得合法起点")
        if mode != "queued":
            _require(tool.submit(token, 0, down) == "received", "未按下")
        history = []
        if mode in ("takeover", "queued"):
            if mode == "takeover":
                start += QPointF(0, 20)
                _require(tool.submit(token, 1, packet("move", start)) == "received"
                         and tool.capture is b and _anchor(b) == start, "接管前的虚拟移动未生效")
            late = [(0, down)] if mode == "queued" else [
                (2, packet(phase, start + QPointF(-8, 16))) for phase in ("move", "up")]
            for phase, offset in (("down", QPointF()), ("move", QPointF(55, 36)),
                                  ("move", QPointF()), ("up", QPointF())):
                point = start + offset
                native = packet(phase, point, 0)
                watch.events.clear()
                app.sendEvent(v.viewport(), native)
                expected = (b, base._TYPES[phase][1], base._MODS[0], native.button(), native.buttons(), None)
                _require(watch.events == [expected] and _anchor(b) == point, "用户收件或接管轨迹错误")
                _require(scene.mouseGrabberItem() is (None if phase == "up" else b)
                         and tool.capture is None, "接管时捕获串扰")
                if phase == "down":
                    _require(tool.prepare(v, b, packet("down", start)) is None, "误接管原流")
                before = _owner(scene)
                for seq, event in late:
                    _require(tool.submit(token, seq, event) == "stale" and _owner(scene) == before
                             and watch.events == [expected] and _anchor(b) == point, "旧手势干扰原流")
                history.append(dict(phase=phase, pos=b.pos().toTuple(), held=scene.mouseGrabberItem() is b))
        elif mode == "cancel":
            _require(tool.cancel(token) and tool.capture is None, "未取消")
        elif mode == "selection":
            b.setFlag(QGraphicsItem.ItemIsSelectable)
            b.setSelected(True)
            _require(tool.prepare(v, b, down) is None, "选中目标被再度授权")
            b.setSelected(False)
        elif mode == "wrong_device":
            _require(tool.submit(token, 1, packet("move", start, 0)) == "rejected", "设备串扰")
            _require(tool.submit(token, 2, packet("up", start)) == "stale", "顺序错误未拒绝")
            tool.cancel(token)
        elif mode == "camera":
            v.scale(1.5, 1.5)
        elif mode == "hide":
            b.hide()
        elif mode == "external":
            b.moveBy(13, -9)
        else:
            scene.removeItem(b)
        current = b.pos()
        if mode in ("camera", "hide", "external", "detached"):
            _require(tool.submit(token, 1, packet("move", start)) == "changed", "现场变化后仍未撤销")
        _require(tool.submit(token, 0, down) == "stale" and tool.capture is None, "旧手势复活")
        _require(b.pos() == current and tool.prepare(v, a, packet("down", _anchor(a))) is None,
                 "目标被替换或越权")
        if mode in ("cancel", "takeover", "queued", "wrong_device", "selection"):
            down = packet("down", start)
            next_token = tool.prepare(v, b, down)
            _require(tool.submit(next_token, 0, down) == "received", "不能重新取得手势")
            _require(tool.submit(token, 1, packet("up", start)) == "stale" and tool.capture is b,
                     "旧代次释放了新代次")
            tool.cancel(next_token)
        return history


def _reparent(app, mode):
    """位置不变时改变父项或祖先，检查安装时未监听的层级不能继续接收动作。"""
    with _fixture(app, "transform") as (scene, views, devices, items, tool, watch):
        b, view = items[1], views[0]
        start = _anchor(b)
        press = _event(view, devices[1], 1, "down", start)
        if mode == "active":
            token = tool.prepare(view, b, press)
            _require(tool.submit(token, 0, press) == "received", "变更父链前未按下")
        parent = QGraphicsRectItem(120, 130, 40, 40)
        scene.addItem(parent)
        parent.setFlag(QGraphicsItem.ItemIsMovable)
        if mode == "before":
            b.setParentItem(parent)
            b.setPos(start - QPointF(20, 20))
        else:
            b.parentItem().setParentItem(parent)
        _require(_anchor(b) == start and view.itemAt(view.mapFromScene(start)) is b, "变更父链偏移了命中点")
        if mode == "before":
            _require(tool.prepare(view, b, press) is None, "未监听的新父项获得授权")
            return "rejected"
        for phase in ("down", "up"):
            event = _event(view, devices[0], 0, phase, QPointF(130, 140))
            app.sendEvent(view.viewport(), event)
            _require(scene.mouseGrabberItem() is (parent if phase == "down" else None), "原流未触达新祖先")
        move = _event(view, devices[1], 1, "move", start + QPointF(16, 13))
        status = tool.submit(token, 1, move)
        _require(status == "changed" and tool.capture is None and _anchor(b) == start, "新祖先接管后旧移动生效")
        return status


def _nested_takeover(app):
    """在目标过滤器即将处理虚拟移动时插入原生按下，原流须能独立继续。"""
    with _fixture(app) as (scene, views, devices, items, tool, watch):
        v, b = views[0], items[1]
        point = _anchor(b)
        down = _event(v, devices[1], 1, "down", point)
        token = tool.prepare(v, b, down)
        _require(tool.submit(token, 0, down) == "received", "重入前未按下")

        def takeover():
            """只重入一次，使用原生视口交付主端按下。"""
            watch.reenter = None
            app.sendEvent(v.viewport(), _event(v, devices[0], 0, "down", point))

        watch.reenter = takeover
        old = _event(v, devices[1], 1, "move", point + QPointF(14, 20))
        status = tool.submit(token, 1, old)
        _require(status == "frozen" and not tool.capture and scene.mouseGrabberItem() is b
                 and _anchor(b) == point, "重入接管后虚拟移动仍然生效")
        end = point + QPointF(28, -13)
        for phase in ("move", "up"):
            app.sendEvent(v.viewport(), _event(v, devices[0], 0, phase, end))
            _require(_anchor(b) == end and scene.mouseGrabberItem() is (b if phase == "move" else None),
                     "重入后原流轨迹或捕获异常")
        return status


def _grid(app):
    """比较同一图元经过原生工具和独立工具时的逐点吸附，含方向反转。"""
    traces = []
    for actor in (0, 1):
        with _fixture(app, "grid", install=bool(actor)) as (_, views, devices, items, tool, watch):
            history, b, v = [], items[1], views[0]
            start = _anchor(b)
            for seq, offset in enumerate((0, 3, 6, 8, 17, 22, 13, 13)):
                phase = "down" if not seq else "up" if seq == 7 else "move"
                event = _event(v, devices[actor], actor, phase, start + QPointF(offset, 0))
                if not actor:
                    app.sendEvent(v.viewport(), event)
                else:
                    if not seq:
                        token = tool.prepare(v, b, event)
                    _require(tool.submit(token, seq, event) == "received", "限位工具未接收")
                history.append(b.pos().toTuple())
            traces.append(history)
    _require(traces[0] == traces[1] and len(set(traces[0])) == 3, "网格移动基准漂移")
    return traces[1]


def _fault(app, fault):
    """父级接管、接收回调重入及传递失败都不能通过旧令牌续拖。"""
    with _fixture(app, "transform") as (scene, views, devices, items, tool, watch):
        view, item = views[0], items[1]
        start, before = _anchor(item), item.pos()
        press = _event(view, devices[1], 1, "down", start)
        token = tool.prepare(view, item, press)
        _require(tool.submit(token, 0, press) == "received", "初始按下未到达")
        move = _event(view, devices[1], 1, "move", start + QPointF(22, 13))
        if fault == "reentry":
            nested = []
            watch.reenter = lambda: nested.append(tool.submit(token, 1, move))
        elif fault == "parent":
            item.parentItem().moveBy(3, 5)
        elif fault == "filter_removed":
            item.removeSceneEventFilter(tool)
        else:
            parent = item.parentItem()
            parent.setRect(70, 52, 48, 48)
            parent.setFlag(QGraphicsItem.ItemIsMovable)
            hit = parent.mapToScene(QPointF(90, 73))
            for phase in ("down", "up"):
                app.sendEvent(view.viewport(), _event(view, devices[0], 0, phase, hit))
            _require(not tool.capture, "短暂祖先接管丢失")
        status = tool.submit(token, 1, move)
        if fault == "reentry":
            _require(nested == ["frozen"], "重入未受阻")
        _require(status == {"parent": "changed", "ancestor": "stale"}.get(fault, "frozen"), "未能阻止继续移动")
        _require(not tool.capture and item.pos() == before, "错误移动目标")
        return status


def probe():
    """本进程全程只使用明确指定的离屏 Qt 平台。"""
    app = base._offscreen()
    app.setQuitOnLastWindowClosed(False)
    summary = {}
    for layout in ("original", "transform", "cross"):
        total = 0
        for count, swap, first, last in product((1, 2), (False, True), (0, 1), (0, 1)):
            trace = _dual(app, layout, count, swap, first, last)
            if (count, swap, first, last) == (1, False, 0, 0):
                summary[layout] = {"example": trace}
            total += 1
        summary[layout]["passed"] = total
    checks = ["takeover", "queued", "cancel", "selection", "wrong_device", "camera", "hide", "external", "detached"]
    takeovers = {}
    for mode in checks:
        history = _priority(app, mode)
        if history:
            takeovers[mode] = history
    for group in ("idle", "group"):
        _selection(app, group)
    return {"qt": qVersion(), "platform": app.platformName(), "scale": app.devicePixelRatio(),
            "layouts": summary,
            "priority": checks, "selection": ["idle", "group"], "grid": _grid(app), "takeovers": takeovers,
            "reparent": {mode: _reparent(app, mode) for mode in ("before", "active")},
            "nested_takeover": _nested_takeover(app),
            "faults": {k: _fault(app, k) for k in ("reentry", "parent", "ancestor", "filter_removed")}}


if __name__ == "__main__":
    print(json.dumps(probe(), ensure_ascii=False))
