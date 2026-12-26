"""在离屏 Qt Widgets 中测量同场景双指针。仅用 Qt 自带的 ItemIsMovable 拖动。"""
import json
import os

from PySide6.QtCore import QEvent, QPointF, Qt, qVersion
from PySide6.QtGui import QImage, QInputDevice, QMouseEvent, QPainter, QPointingDevice
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsSceneMouseEvent, QGraphicsView,
)


_TYPES = {
    "down": (QEvent.MouseButtonPress, QEvent.GraphicsSceneMousePress),
    "move": (QEvent.MouseMove, QEvent.GraphicsSceneMouseMove),
    "up": (QEvent.MouseButtonRelease, QEvent.GraphicsSceneMouseRelease),
}
_LEFT = Qt.LeftButton
_MODS = (Qt.ShiftModifier, Qt.AltModifier)
_ORIGINS = ((50, 70), (230, 70))
_STEP = ((20, 0), (0, 20))
_CHECKS = ("delivery_ok", "anchor_ok", "buttons_ok", "scene_grab_ok",
           "local_grab_ok", "grab_ok", "positions_ok", "pixels_ok")


def _offscreen():
    """只允许固定离屏平台，禁止从命令行传入其它图形后端。"""
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("仅限 QT_QPA_PLATFORM=offscreen")
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication) or app.platformName() != "offscreen":
        raise RuntimeError("需要专用离屏 QApplication")
    return app


class DirectedScene:
    """单场景实验路由。按指针设备保存按下命中对象和轨迹，不修改图元坐标。"""

    def __init__(self):
        """仅适用于本夹具的固定、无重叠且始终存在的可移动图元。"""
        self.held = {}

    def send(self, view, phase, event):
        """用公开场景事件接口投递，重建前一位置和按下位置，不干预 Qt 内部状态。"""
        device = event.pointingDevice().systemId()
        pixel = event.position().toPoint()
        scene_pos = view.mapToScene(pixel)
        screen_pos = event.globalPosition().toPoint()
        if phase == "down":
            item = view.itemAt(pixel)
            if item is None or device in self.held:
                raise RuntimeError("离屏按下命中或生命周期异常")
            anchor = (item.mapFromScene(scene_pos), scene_pos, screen_pos)
            self.held[device] = (item, anchor, scene_pos, screen_pos)
        item, anchor, previous, previous_screen = self.held[device]
        message = QGraphicsSceneMouseEvent(_TYPES[phase][1])
        message.setButton(event.button())
        message.setButtons(event.buttons())
        message.setModifiers(event.modifiers())
        message.setPos(item.mapFromScene(scene_pos))
        message.setScenePos(scene_pos)
        message.setScreenPos(screen_pos)
        message.setButtonDownPos(_LEFT, anchor[0])
        message.setButtonDownScenePos(_LEFT, anchor[1])
        message.setButtonDownScreenPos(_LEFT, anchor[2])
        message.setLastPos(item.mapFromScene(previous))
        message.setLastScenePos(previous)
        message.setLastScreenPos(previous_screen)
        accepted = view.scene().sendEvent(item, message)
        if phase == "up":
            del self.held[device]
        else:
            self.held[device] = (item, anchor, scene_pos, screen_pos)
        return accepted


def _schedule(first, release_first):
    """两个按住期必须重叠，先释放后再验证另一方仍能移动。"""
    other, last = 1 - first, 1 - release_first
    return [(first, "down", 0), (first, "move", 1), (other, "down", 0), (other, "move", 1),
            (first, "move", 2), (other, "move", 2), (release_first, "up", 2),
            (last, "move", 3), (last, "up", 3)]


def _point(origin, step, count):
    """生成独立的物体位移及输入轨迹。两条路径没有空间交叉。"""
    return QPointF(origin[0] + count * step[0], origin[1] + count * step[1])


def _device(index):
    """只在测试进程构造设备描述，不注册系统设备。"""
    return QPointingDevice(f"test-{index}", 410 + index, QInputDevice.DeviceType.Mouse,
                           QPointingDevice.PointerType.Generic, QInputDevice.Capability.Position,
                           1, 3, f"seat-{index}")


def _render_matches(scene, expected, rect):
    """把场景实际渲染结果与按输入计划独立绘制的整幅参照图比较，不读取桌面。"""
    frame = QImage(scene.sceneRect().size().toSize(), QImage.Format_RGB32)
    frame.fill(Qt.white)
    reference = frame.copy()
    with QPainter(frame) as painter:
        scene.render(painter)
    with QPainter(reference) as painter:
        for position in expected:
            painter.drawRect(rect.translated(*position))
    return frame == reference


def run(view_count=1, route="default", first=0, release_first=0, *, solo=None, adapter=None, order=None):
    """模拟两路输入。mixed 保持第一台设备使用视口，第二台设备旁路场景分发。"""
    if (view_count not in (1, 2) or route not in ("default", "direct", "mixed")
            or first not in (0, 1) or release_first not in (0, 1) or solo not in (0, 1, None)):
        raise ValueError("无效的实验条件")
    app = _offscreen()
    scene = QGraphicsScene(0, 0, 360, 210)
    views = [QGraphicsView(scene) for _ in range(view_count)]
    devices = [_device(i) for i in range(2)]
    routed = DirectedScene()
    extension = None
    received = []
    buttons = []

    class Observed(QGraphicsRectItem):
        """仅记录真实接收图元、修饰键和按下基准，交由 Qt 默认实现处理所有事件。"""

        def sceneEvent(self, event):
            """在 Qt 将事件交给图元时记录，避免由路由决策推断投递结果。"""
            if event.type() in {pair[1] for pair in _TYPES.values()}:
                received.append((self.data(0), event.type().name, event.modifiers().name,
                                 event.buttonDownScenePos(_LEFT).toTuple()))
                buttons.append((event.button().name, event.buttons().name))
            return super().sceneEvent(event)

    items = [Observed(0, 0, 60, 60) for _ in devices]
    trace = []
    try:
        for index, item in enumerate(items):
            item.setData(0, index)
            item.setFlag(QGraphicsItem.ItemIsMovable)
            item.setPos(*_ORIGINS[index])
            scene.addItem(item)
        for index, view in enumerate(views):
            view.resize(400, 250)
            if index:
                view.scale(1.5, 1.5)
            view.show()
        app.processEvents()
        if adapter is not None:
            routed = extension = adapter(views, devices, route)
        expected = list(_ORIGINS)
        held = set()
        local = {"default": set(), "mixed": {1}, "direct": {0, 1}}[route]
        if extension is not None and route == "default":
            # 两路仍进入同一视口，应用在视口处将第二设备分流给本地捕获。
            local = {1}
        schedule = _schedule(first, release_first) if order is None else order
        for actor, phase, count in schedule:
            if solo is not None and actor != solo:
                continue
            view = views[actor % view_count]
            viewport = view.viewport()
            position = _point(_ORIGINS[actor], _STEP[actor], count)
            point = view.mapFromScene(position + QPointF(20, 20))
            event = QMouseEvent(_TYPES[phase][0], point, viewport.mapToGlobal(point),
                                Qt.NoButton if phase == "move" else _LEFT,
                                Qt.NoButton if phase == "up" else _LEFT, _MODS[actor], devices[actor])
            received.clear()
            buttons.clear()
            if route == "direct" or route == "mixed" and actor == 1:
                routed.send(view, phase, event)
            else:
                app.sendEvent(viewport, event)
            if extension is not None:
                extension.after_event()
            app.processEvents()
            grab = scene.mouseGrabberItem()
            actual = [item.pos().toTuple() for item in items]
            expected[actor] = position.toTuple()
            target = (actor, _TYPES[phase][1].name, _MODS[actor].name)
            anchor = (_ORIGINS[actor][0] + 20, _ORIGINS[actor][1] + 20)
            expected_buttons = {"down": ("LeftButton", "LeftButton"),
                                "move": ("NoButton", "LeftButton"),
                                "up": ("LeftButton", "NoButton")}[phase]
            # 从输入计划独立推导每一帧应保持的抓取。默认路径同时按住时需要两份抓取，
            # 即使 Qt 实际只报告一个场景抓取者，也不能用最终释放来判定整个过程正确。
            if phase == "down":
                held.add(actor)
            elif phase == "up":
                held.remove(actor)
            expected_scene = sorted(held - local)
            actual_scene = [] if grab is None else [grab.data(0)]
            expected_local = sorted((devices[i].systemId(), i) for i in held & local)
            actual_local = sorted((device, state[0].data(0)) for device, state in routed.held.items())
            trace.append({"actor": actor, "phase": phase, "received": list(received),
                          "grab": None if grab is None else grab.data(0),
                          "expected_scene_grabs": expected_scene, "local_grabs": actual_local,
                          "expected_local_grabs": expected_local,
                          "expected_anchor": anchor, "received_buttons": list(buttons),
                          "expected_buttons": expected_buttons,
                          "expected": list(expected), "actual": actual,
                          "delivery_ok": len(received) == 1 and received[0][:3] == target,
                          "anchor_ok": len(received) == 1 and received[0][3] == anchor,
                          "buttons_ok": buttons == [expected_buttons],
                          "scene_grab_ok": actual_scene == expected_scene,
                          "local_grab_ok": actual_local == expected_local,
                          "grab_ok": actual_scene == expected_scene and actual_local == expected_local,
                          "positions_ok": actual == expected,
                          "pixels_ok": _render_matches(scene, expected, items[0].rect())})
        return {"views": view_count, "route": route, "first": first, "release_first": release_first,
                "solo": solo, **{key: all(row[key] for row in trace) for key in _CHECKS},
                "released": not routed.held and scene.mouseGrabberItem() is None, "trace": trace}
    finally:
        if extension is not None:
            extension.close()
        for view in views:
            view.close()
            view.setScene(None)
        scene.clear()


def _success(result):
    """逐帧核实投递、锚点、按键、两种抓取、图元位置，并核实最终释放。"""
    return result["released"] and all(result[key] for key in _CHECKS)


def probe():
    """各路分别做单指针对照，交换按下和抬起顺序，保留每种双指针配置的代表轨迹。"""
    rows = []
    for count in (1, 2):
        for mode in ("default", "direct", "mixed"):
            controls = [run(count, mode, solo=actor) for actor in (0, 1)]
            dual = [run(count, mode, first, release) for first in (0, 1) for release in (0, 1)]
            rows.append({"views": count, "route": mode,
                         "solo_passed": sum(map(_success, controls)), "solo_total": len(controls),
                         "dual_passed": sum(map(_success, dual)), "dual_total": len(dual),
                         **{key.removesuffix("_ok") + "_passed": sum(row[key] for row in dual)
                            for key in _CHECKS},
                         "example": dual[0]})
    return {"qt": qVersion(), "platform": "offscreen", "controls_ok": all(
        row["solo_passed"] == row["solo_total"] for row in rows), "cases": rows}


if __name__ == "__main__":
    report = probe()
    print(json.dumps(report, ensure_ascii=False))
    if not report["controls_ok"]:
        raise SystemExit(1)
