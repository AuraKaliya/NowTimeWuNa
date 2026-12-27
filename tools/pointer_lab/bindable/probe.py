"""只在自建离屏进程比较原生位置绑定、布局及拖动。常规 PointerLab 不加载本实验组件。"""

from contextlib import contextmanager
import json
import os

from PySide6.QtCore import QEvent, QPointF, Qt, QUrl, qVersion
from PySide6.QtGui import QGuiApplication, QPointingDevice
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickRenderControl, QQuickWindow
from shiboken6 import isValid

from . import _REQUIRED, load
from ..quick_probe import _deliver


# 以相同的初始窗口位置构建有不同几何控制来源的作品，观察器不能获得声明或类型。
_VARIANTS = {
    "literal": "x: 200; y: 100",
    "expression_x": "x: parent.width / 2; y: 100",
    "expression_y": "x: 200; y: parent.height / 3",
    "expression_xy": "x: parent.width / 2; y: parent.height / 3",
    "anchors": "anchors.right: parent.right; anchors.rightMargin: 176; "
               "anchors.bottom: parent.bottom; anchors.bottomMargin: 176",
    "center": "anchors.centerIn: parent; anchors.horizontalCenterOffset: 12; anchors.verticalCenterOffset: -38",
    "binding": 'y: 100; Binding { target: node; property: "x"; value: w.width / 2 }',
    "row": "y: 100",
}


def _check(value, message):
    """独立核对，不依赖解释器断言开关。"""
    if not value:
        raise RuntimeError(message)


def _drop(obj):
    """只释放当前样本的临时对象。"""
    obj.deleteLater()
    QGuiApplication.sendPostedEvents(obj, QEvent.DeferredDelete)


@contextmanager
def _sample(kind):
    """每次都从新建的未操作画布开始，保留一份完全不查询的同条件对照。"""
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    shape = f"""Rectangle {{
        id: node; width: 24; height: 24; color: "blue"; {_VARIANTS[kind]}
        DragHandler {{}}
    }}"""
    if kind == "row":
        shape = "Row { Rectangle { width: w.width / 2; height: 24 } " + shape + " }"
    source = f"""import QtQuick
        Window {{ id: w; width: 400; height: 300; color: "white"; {shape} }}
    """
    component.setData(source.encode(), QUrl())
    _check(component.isReady(), component.errorString())
    window = component.create()
    try:
        window.show()
        QGuiApplication.processEvents()
        window.grabWindow()
        item, = window.contentItem().childItems()
        if kind == "row":
            item = item.childItems()[-1]
        yield window, item
    finally:
        window.close()
        _drop(window)


def _state(window, item):
    """记录节点坐标、窗口呈现位置和实际中心像素。"""
    QGuiApplication.processEvents()
    image = window.grabWindow()
    pt = item.mapToScene(QPointF(12, 12))
    pixel = image.pixelColor(round(pt.x()*image.devicePixelRatio()), round(pt.y()*image.devicePixelRatio()))
    _check(pixel.name() == "#0000ff", "节点中心未实际呈现")
    return dict(local=item.position().toTuple(), center=pt.toTuple(), pixel=pixel.name())


def _trial(kind, move, read):
    """只读、直接设置位置和原生拖动三条路径均做父项尺寸变化复验。"""
    with _sample(kind) as (w, node):
        signals = []
        node.xChanged.connect(lambda: signals.append("x"))
        node.yChanged.connect(lambda: signals.append("y"))
        flags, states = [], []

        def observe():
            """重复查询的前后再次读回图像、位置和变化计数。"""
            before = _state(w, node)
            changes = tuple(signals)
            if read is not None:
                values = [read(node) for _ in range(3)]
                _check(values[0] is not None and values[0] == values[1] == values[2], "重复观察的绑定状态不一致")
                flags.append(values[0])
            _check(_state(w, node) == before and tuple(signals) == changes, "位置观察发生意外变化")
            states.append(before)

        observe()
        _check(states[0]["local"] == (200, 100) and states[0]["center"] == (212, 112), "初始对照不一致")
        if move == "setPosition":
            node.setPosition(QPointF(238, 78))
        elif move == "drag":
            tool, = [c for c in node.children() if c.inherits("QQuickDragHandler")]
            for stamp, (phase, point) in enumerate((("down", (212, 112)), ("move", (250, 90)), ("up", (250, 90)))):
                _deliver(w, QPointingDevice.primaryPointingDevice(), Qt.LeftButton, Qt.NoModifier,
                         phase, point, 1100 + stamp*31)
                _check(tool.property("active") == (phase == "move"), "原生拖动抓取或释放失败")
        observe()
        w.resize(480, 360)
        observe()
        return dict(states=states, changes=signals), flags


def _verify(kind, action, result, flags):
    """对照单独声明的预期。语义变化要重新研究，不能仅凭前后采样相同通过。"""
    initial = (200, 100)
    literal = (False, False)
    expression = {
        "expression_x": (True, False), "expression_y": (False, True), "expression_xy": (True, True)
    }.get(kind, literal)
    final_binding = literal if action == "drag" else expression
    _check(flags == [expression, final_binding, final_binding], "绑定可观察性发生变化")
    fixed = kind in ("anchors", "center")
    after = initial if action == "observe" or fixed else (238, 78)
    x, y = after
    if fixed:
        final = (280, 160) if kind == "anchors" else (240, 130)
    else:
        final = (240 if final_binding[0] or kind in ("binding", "row") else x,
                 120 if final_binding[1] else y)
    _check([state["local"] for state in result["states"]] == [initial, after, final],
           "调整父项后，实际布局与绑定对照不符")


def _identity(read):
    """拒绝非框架节点、脱离窗口的节点和多个可见窗口。允许同进程未显示的私有接收端。"""
    with _sample("expression_x") as (w, node):
        _check(read(w) is None and read(1) is None and read(None) is None, "错误的对象类型获准")
        control = QQuickRenderControl()
        private = QQuickWindow(control)
        try:
            _check(not private.isVisible() and read(node) == (True, False)
                   and read(private.contentItem()) is None, "私有窗口影响了目标判断")
        finally:
            _drop(private)
            _drop(control)
        with _sample("literal") as (_, other):
            _check(read(other) is None and read(node) is None, "多窗口歧义被接受")
    _check(not isValid(node) and read(node) is None, "已销毁的目标获准")


def main():
    """独立进程只打印合成数据。未具备可用 SDK 和运行时不能伪造零绑定结论。"""
    if QGuiApplication.instance() or any(os.environ.get(k) != v for k, v in _REQUIRED.items()):
        raise RuntimeError("需要专用 Qt Quick 离屏软件进程")
    app = QGuiApplication([])
    read = load()
    _identity(read)
    rows = []
    for kind in _VARIANTS:
        for move in ("observe", "setPosition", "drag"):
            baseline, _ = _trial(kind, move, None)
            result, flags = _trial(kind, move, read)
            _check(result == baseline, "读取影响了原有属性、变更信号或后续布局")
            _verify(kind, move, result, flags)
            rows.append(dict(kind=kind, action=move, flags=flags, same_as_unobserved=True, **result))
    _check(not app.allWindows(), "离屏窗口未全部释放")
    print(json.dumps(dict(qt=qVersion(), platform=app.platformName(), pairs=len(rows),
                          guards=["non_item", "hidden_receiver", "ambiguous_windows", "deleted"], rows=rows)))


if __name__ == "__main__":
    main()
