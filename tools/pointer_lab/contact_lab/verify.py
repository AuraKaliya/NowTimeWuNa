"""独立复核 Qt 测试触点的完整性、静止状态、非法帧拒绝和窗口重建。"""

import json
import os

from PySide6.QtCore import QEvent, QObject, QUrl, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from shiboken6 import isValid

from . import _REQUIRED, load


_SCENE = b"""
import QtQuick
Window {
    width: 400; height: 300; color: "white"
    Rectangle { x: 50; y: 60; width: 42; height: 42; color: "red"; DragHandler {} }
    Rectangle { x: 250; y: 60; width: 42; height: 42; color: "blue"; DragHandler {} }
}
"""
_START = ((1, "down", 70, 80),)
_INVALID_IDLE = {
    "empty": (),
    "boolean_id": ((True, "down", 70, 80),),
    "foreign_id": ((3, "down", 70, 80),),
    "unknown_phase": ((1, "bad", 70, 80),),
    "negative": ((1, "down", -1, 80),),
    "outside": ((1, "down", 400, 299),),
    "fractional_type": ((1, "down", 70.0, 80),),
    "unpressed_move": ((1, "move", 70, 80),),
    "unpressed_still": ((1, "still", 70, 80),),
    "unpressed_up": ((1, "up", 70, 80),),
    "duplicate": _START + _START,
}
_INVALID_HELD = {
    "shifted_still": ((1, "still", 71, 80),),
    "missing_contact": ((2, "down", 270, 80),),
    "second_press": _START,
}
# 输入、控制点和工具是否激活分开记录。预期来自两个图形独自移动相应距离的结果。
_FRAMES = (
    (_START, ((50, 60), (250, 60)), (False, False)),
    (((1, "move", 100, 120),), ((80, 100), (250, 60)), (True, False)),
    (((1, "still", 100, 120), (2, "down", 270, 80)), ((80, 100), (250, 60)), (True, False)),
    (((1, "still", 100, 120), (2, "move", 280, 110)), ((80, 100), (260, 90)), (True, True)),
    (((1, "move", 95, 100), (2, "still", 280, 110)), ((75, 80), (260, 90)), (True, True)),
    (((1, "up", 95, 100), (2, "still", 280, 110)), ((75, 80), (260, 90)), (False, True)),
    (((2, "move", 300, 110),), ((75, 80), (280, 90)), (False, True)),
    (((2, "up", 300, 110),), ((75, 80), (280, 90)), (False, False)),
)
_NAMES = {"down": "Pressed", "move": "Updated", "still": "Stationary", "up": "Released"}


def _check(ok, message):
    """不依赖调试开关。"""
    if not ok:
        raise RuntimeError(message)


class _Receiver(QObject):
    """在窗口真实事件入口采样。只存不可变坐标与状态值，不持有事件或触点。"""

    def __init__(self, window):
        super().__init__(window)
        self.frames = []
        window.installEventFilter(self)

    def eventFilter(self, obj, event):
        """观察不能拦截原生工具的正常处理。"""
        if event.type() in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel):
            points = [(p.id(), p.state().name, *p.position().toTuple()) for p in event.points()]
            self.frames.append((event.type().name, points))
        return False


def _rebuild(component, send):
    """新建一个窗口，用同一测试设备重新核实每项拒绝和完整双路手势。"""
    window = component.create()
    try:
        window.show()
        QGuiApplication.processEvents()
        receiver = _Receiver(window)
        items = window.contentItem().childItems()
        tools = [next(c for c in item.children() if c.inherits("QQuickDragHandler")) for item in items]
        rejected, trace = [], []

        def state():
            """同时核对两件作品和两个原生处理器。"""
            return (tuple(item.position().toTuple() for item in items),
                    tuple(tool.property("active") for tool in tools))

        def reject(cases):
            """拒绝后必须无新收件和无几何或捕获变化。下一合法帧继续核实阶段未被消费。"""
            before = len(receiver.frames), state()
            for name, samples in cases.items():
                try:
                    send(window, samples)
                except ValueError:
                    rejected.append(name)
                else:
                    raise RuntimeError("非法帧未拒绝 " + name)
                QGuiApplication.processEvents()
                _check(before == (len(receiver.frames), state()), "拒绝引发输入或工具变化 " + name)

        reject(_INVALID_IDLE)
        for index, (samples, expected, active) in enumerate(_FRAMES):
            if index == 1:
                reject(_INVALID_HELD)
            previous, _ = state()
            accepted = send(window, samples)
            QGuiApplication.processEvents()
            _check(len(receiver.frames) == index + 1, "窗口没有精确收到一次完整触点帧")
            event, points = receiver.frames[-1]
            event_name = "TouchBegin" if index == 0 else "TouchEnd" if index == len(_FRAMES)-1 else "TouchUpdate"
            _check(event == event_name and len(points) == len(samples), "触点事件类型或点数不符")
            for (uid, phase, x, y), (actual, name, px, py) in zip(samples, points, strict=True):
                _check(uid == actual and _NAMES[phase] == name
                       and abs(px-x) + abs(py-y) < 1e-7, "原生触点身份、状态或坐标不符")
            positions, held = state()
            _check(held == active, "原生工具激活状态不符")
            moving = {uid for uid, phase, _, _ in samples if phase == "move"}
            for uid, (old, pos, goal) in enumerate(zip(previous, positions, expected, strict=True), 1):
                # 非整数设备比例会在逻辑坐标映射时留下约 1e-14 舍入误差。非移动端仍须逐值不变。
                _check(all(abs(a-b) < 1e-7 for a, b in zip(pos, goal, strict=True))
                       and (uid in moving or pos == old), "几何位置错误或另一端被带动")
            trace.append(dict(accepted=accepted, event=event, points=points, positions=positions, active=held))
        _check(len(rejected) == 14, "拒绝对照缺少样本")
        return dict(rejected=rejected, frames=trace, scale=window.devicePixelRatio())
    finally:
        window.close()
        window.deleteLater()
        QGuiApplication.sendPostedEvents(window, QEvent.DeferredDelete)
        _check(not isValid(window) and not QGuiApplication.allWindows(), "上一个窗口未释放")


def main():
    """从空白专用离屏进程启动，构建和销毁两次，原始收件应逐项相同。"""
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in _REQUIRED.items()):
        raise RuntimeError("需要独立离屏软件进程且禁用触点合并")
    app = QGuiApplication([])
    send = load()
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_SCENE, QUrl())
    _check(component.isReady(), component.errorString())
    windows = [_rebuild(component, send) for _ in range(2)]
    _check(windows[0] == windows[1], "窗口重建前后收件不一致")
    print(json.dumps(dict(platform=app.platformName(), qt=qVersion(), windows=windows)))


if __name__ == "__main__":
    main()
