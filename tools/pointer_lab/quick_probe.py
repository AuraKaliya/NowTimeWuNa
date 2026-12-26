"""同一 Qt Quick 离屏场景，两路 QMouseEvent 交错拖动原生 DragHandler。

独立进程运行，不连接 Windows 输入，不借用用户鼠标。两边都是应用内合成事件。
用相同事件序列切换设备身份做对照。验收依据为 Qt 自己维护的捕获、修饰键、
两项的实时坐标和场景渲染结果。窗口与画面仅含本文件生成的色块。
"""

from collections import Counter
from contextlib import contextmanager
from itertools import product
import json
import os
import sys

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QUrl, qVersion
from PySide6.QtGui import QGuiApplication, QInputDevice, QMouseEvent, QPointingDevice
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest


_SCENE = b"""
import QtQuick
Window {
    width: 640; height: 440; color: "white"
    component Tile: Rectangle {
        width: 80; height: 68
        DragHandler {
            objectName: "drag"
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            readonly property int keys: centroid.modifiers
            readonly property int held: centroid.pressedButtons
            readonly property var sourceDevice: centroid.device
            property int lastGrab: 0
            property int lastPointState: 0
            onGrabChanged: (transition, point) => {
                lastGrab = transition
                lastPointState = point.state
            }
        }
    }
    Tile { objectName: "a"; color: "red"; x: 80; y: 64 }
    Tile { objectName: "b"; color: "blue"; x: 480; y: 304 }
}
"""

# 以两块的内部点为轨迹起点。交叉组中两指针会到达相同坐标，再分别离开。
_ORIGIN = ((80, 64), (480, 304))
_OFFSET = (40, 34)
_ROUTES = {
    "separate": ((40, 20), (64, -12), (98, 30), (142, 52)),
    "cross": ((40, 24), (200, 120), (328, 188), (376, 222)),
}


def _sequence(route, first, release):
    """两次获捕后交替移动。先松开的一端须停止变化，另一端继续移动至末点。"""
    for role in (first, 1 - first):
        yield role, "down", (0, 0)
        yield role, "move", route[0]
    for offset in route[1:3]:
        for role in (1 - first, first):
            yield role, "move", offset
    yield release, "up", route[2]
    yield 1 - release, "move", route[3]
    yield 1 - release, "up", route[3]


def _deliver(window, device, button, modifier, operation, position, stamp):
    """仅交给自建窗口，由 Qt 命中、分发和移动。事件不携带控件或处理器引用。"""
    kind = {"down": QEvent.MouseButtonPress, "move": QEvent.MouseMove, "up": QEvent.MouseButtonRelease}
    point = QPointF(*position)
    event = QMouseEvent(kind[operation], point, point, window.mapToGlobal(point.toPoint()),
                        Qt.NoButton if operation == "move" else button,
                        Qt.NoButton if operation == "up" else button, modifier, device)
    event.setTimestamp(stamp)
    # 应用内同步提交期间不额外泵送事件，避免穿插其它待处理的交互。
    QGuiApplication.sendEvent(window, event)
    grab = event.exclusiveGrabber(event.point(0))
    return grab


def _painted(window, expected):
    """读取该离屏 QQuickWindow 的软件渲染结果。重叠区域应显示后声明的蓝色块。"""
    frame = window.grabWindow()
    if frame.isNull():
        raise RuntimeError("离屏合成画面不可用")
    for i, (x, y) in enumerate(expected):
        cx, cy = x + _OFFSET[0], y + _OFFSET[1]
        bx, by = expected[1]
        blue = i == 1 or bx <= cx < bx + 80 and by <= cy < by + 68
        # 软件后端返回的 QImage 可能只有物理尺寸，不依赖其 DPR 元数据。
        px, py = round(cx * frame.width() / window.width()), round(cy * frame.height() / window.height())
        if frame.pixelColor(px, py).name() != ("#0000ff" if blue else "#ff0000"):
            return False
    return True


def _trial(window, devices, path, swap, first, release, different_modifiers, different_buttons, start,
           cache_trial=False):
    """固定事件序列，逐步验收两端。位置和输入真值不会回送给场景。"""
    window.show()
    QGuiApplication.processEvents()
    items = [window.findChild(QQuickItem, name) for name in "ab"]
    drag = [item.findChild(QObject, "drag") for item in items]
    mods = [Qt.ShiftModifier, Qt.ControlModifier if different_modifiers else Qt.ShiftModifier]
    buttons = [Qt.LeftButton, Qt.RightButton if different_buttons else Qt.LeftButton]
    expected = list(_ORIGIN)
    active, pressed = [False, False], [False, False]
    failures, trace = [], []
    during = []
    if cache_trial:
        for item in items:
            item.xChanged.connect(lambda: during.append(_cache()))
    for seq, (role, op, offset) in enumerate(_sequence(_ROUTES[path], first, release)):
        obj = role ^ swap
        xy = tuple(a + (1 - 2 * obj) * b for a, b in zip(_ORIGIN[obj], offset))
        position = tuple(a + b for a, b in zip(xy, _OFFSET))
        before = _cache() if cache_trial else None
        observed = not (cache_trial and role == 0 and op in ("down", "up"))
        if not observed:
            # QTest 只在此离屏窗口模拟主鼠标的按下和释放，显式建立和清空应用全局缓存。
            sender = QTest.mousePress if op == "down" else QTest.mouseRelease
            sender(window, buttons[0], mods[0] if op == "down" else Qt.NoModifier,
                   QPointF(*position).toPoint(), 1)
            QGuiApplication.processEvents()
        else:
            grab = _deliver(window, devices[role], buttons[role], mods[role], op, position, start + 30 * seq)
        expected[obj] = xy
        active[obj], pressed[obj] = op == "move", op != "up"
        seen = [(item.x(), item.y()) for item in items]
        acquired = [handler.property("active") for handler in drag]
        held = [handler.property("held") for handler in drag]
        keys = [handler.property("keys") for handler in drag]
        wanted_buttons = [buttons[k ^ swap].value if pressed[k] else 0 for k in (0, 1)]
        wanted_mods = [mods[k ^ swap].value if pressed[k] else 0 for k in (0, 1)]
        checks = {
            "position": seen == expected,
            "active": acquired == active,
            "device": all(not pressed[k] or handler.property("sourceDevice") is devices[k ^ swap]
                          for k, handler in enumerate(drag)),
            "modifiers": keys == wanted_mods,
            "buttons": held == wanted_buttons,
            "render": _painted(window, expected),
        }
        # QTest 自行创建并提交的按下和抬起不暴露事件对象，不能把未知抓取状态记为通过。
        if observed:
            checks["grab"] = grab == (drag[obj] if active[obj] else None)
        if cache_trial:
            # 比较应用缓存、主鼠标实际应保留的状态和另一设备在接收端读到的值。
            cached = _cache()
            wanted = [buttons[0].value, mods[0].value] if pressed[swap] else [0, 0]
            checks["primary_cache"] = cached == wanted
            checks["cached_while_moving"] = (op != "move" or bool(during)) and all(
                sample == wanted for sample in during)
            checks["virtual_keeps_cache"] = role == 0 or before == cached
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            failures.append((seq, failed))
        trace.append(dict(role=role, op=op, point=position, xy=seen, active=acquired, buttons=held,
                          keys=keys, failed=failed))
        if cache_trial:
            trace[-1].update(cache_before=before, cache_during=during[:], cache_after=cached,
                             grab_observed=observed, pressed_devices_match=checks["device"])
            during.clear()
    return failures, trace


def _cache():
    """仅查本离屏应用的已处理事件缓存，不查询操作系统真实按键。"""
    return [QGuiApplication.mouseButtons().value, QGuiApplication.keyboardModifiers().value]


def _conflict(window, devices, first):
    """同一目标争用的负对照。先持有的一方保持按下，后一方尝试拖动该目标。"""
    window.show()
    QGuiApplication.processEvents()
    owner = window.findChild(QQuickItem, "a")
    other = window.findChild(QQuickItem, "b")
    handler = owner.findChild(QObject, "drag")
    second = 1 - first
    actions = [(first, "down", (120, 98)), (first, "move", (160, 122)),
               (second, "down", (160, 122)), (second, "move", (120, 142)),
               (first, "move", (222, 162)), (second, "up", (120, 142)), (first, "up", (222, 162))]
    trace = []
    for i, (role, op, point) in enumerate(actions):
        mask = [Qt.ShiftModifier, Qt.ControlModifier][role]
        _deliver(window, devices[role], Qt.LeftButton, mask, op, point, 200000 + 30 * i)
        trace.append(dict(role=role, op=op, xy=[owner.x(), owner.y()], active=handler.property("active"),
                          keys=handler.property("keys")))
    if not trace[1]["active"] or (other.x(), other.y()) != _ORIGIN[1]:
        raise RuntimeError("同目标对照未正确开始")
    return {"first": first, "second_moved_first_target": trace[1]["xy"] != trace[3]["xy"],
            "trace": trace}


@contextmanager
def _scene(component):
    """每个组合使用同一组件的新实例，释放上次拖动遗留的捕获和回调。"""
    window = component.create()
    if not isinstance(window, QQuickWindow):
        raise RuntimeError("离屏窗口创建失败。")
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        QGuiApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def probe():
    """仅在独立、离屏、软件渲染的进程中运行。调用方不能传入平台参数或已有应用。"""
    required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software",
                "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"}
    if QGuiApplication.instance() is not None or any(os.environ.get(k) != v for k, v in required.items()):
        raise RuntimeError("仅限独立进程，须显式指定离屏平台、软件渲染并关闭 QML 磁盘缓存。")
    app = QGuiApplication([])
    if app.platformName() != "offscreen":
        raise RuntimeError("拒绝在真实桌面上运行。")
    app.setAttribute(Qt.AA_SynthesizeMouseForUnhandledTouchEvents, False)
    app.setAttribute(Qt.AA_SynthesizeTouchForUnhandledMouseEvents, False)
    app.setQuitOnLastWindowClosed(False)
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_SCENE, QUrl())
    if component.isError():
        raise RuntimeError("无法构建离屏场景。")
    primary = QPointingDevice.primaryPointingDevice()
    virtual = QPointingDevice("virtual", 288, QInputDevice.Mouse, QPointingDevice.Generic,
                              QInputDevice.Position, 1, 3, "virtual")
    report = {"qt": qVersion(), "platform": app.platformName(), "scope": "Qt Quick / synthetic mouse events"}
    index = 0
    for mode, devices in (("independent", (primary, virtual)), ("shared", (primary, primary))):
        bad, counts, sample = [], Counter(), None
        trials = list(product(_ROUTES, (0, 1), (0, 1), (0, 1), (False, True), (False, True)))
        for case in trials:
            with _scene(component) as window:
                failures, trace = _trial(window, devices, *case, 1000 + 1000 * index)
                if failures:
                    bad.append((case, failures[0]))
                    counts.update({kind for _, failed in failures for kind in failed})
                if case == ("cross", 0, 0, 1, True, False):
                    sample = trace
            index += 1
        report[mode] = {"cases": len(trials), "passed": len(trials) - len(bad),
                        "failed_by_check": dict(sorted(counts.items())), "first_failure": bad[:1],
                        "crossing_example": sample}
    cache = report["app_cache"] = {"passed": True, "orders": []}
    for i, (first, release) in enumerate(product((0, 1), repeat=2)):
        with _scene(component) as window:
            failures, trace = _trial(window, (primary, virtual), "cross", 0, first, release, True, True,
                                     175000 + i * 1000, cache_trial=True)
        unavailable = [n for n, row in enumerate(trace) if not row["grab_observed"]]
        cache["orders"].append({"first_down": first, "first_up": release, "passed": not failures,
                                "failures": failures, "grab_unobserved": unavailable})
        cache["passed"] &= not failures
        if (first, release) == (0, 1):
            cache.update(trace=trace, grab_unobserved=unavailable)
    report["same_target"] = []
    for first in (0, 1):
        with _scene(component) as window:
            report["same_target"].append(_conflict(window, (primary, virtual), first))
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    # 共享设备为反证对照。若任一案例通过则人工复查，避免掩盖框架行为差异。
    sys.exit(int(not result["app_cache"]["passed"] or not result["independent"]["cases"]
                 or result["independent"]["passed"] != result["independent"]["cases"]
                 or result["shared"]["cases"] != result["independent"]["cases"]
                 or result["shared"]["passed"] != 0))
