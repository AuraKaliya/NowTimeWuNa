"""双作品合成夹具。用独立的三角函数与声明布局核对实际路径，接入层不读取这里的期望。"""

from contextlib import contextmanager
from math import cos, radians, sin
import os

from PySide6.QtCore import QEvent, QThread, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QUndoGroup, QUndoStack
from PySide6.QtQml import QQmlComponent, QQmlEngine
from shiboken6 import isValid

from .vector_fixture import _BOARDS, _body, _COLORS, _require


_VIEWS = ((0, 0, 1), (13, 19, 0.95), (105, -15, 0.90), (-30, 6, 1.08))


def _window(kind, variant, layout, duplicate):
    """同一窗口内两幅作品各有剪裁区、外层变换和内层变换。无需宿主声明接入属性。"""
    panels = []
    for side in (0, 1):
        first, second, zoom = _VIEWS[(layout + side * int(not duplicate)) % len(_VIEWS)]
        panels.append(f"""
            component Page{side} : Item {{
                width: 468; height: 428; clip: true
                Item {{
                    x: -150; y: -42; width: 768; height: 512; scale: 0.5; rotation: {first}
                    Item {{
                        width: 768; height: 512; rotation: {second}; scale: {zoom}
                        {_body(kind, variant)}
                    }}
                }}
            }}
            Page{side} {{ x: {468*side} }}
        """)
    return f"""
        import QtQuick
        import QtQuick.Shapes
        Window {{
            width: 936; height: 428; color: "white"
            {' '.join(panels)}
        }}
    """.encode()


class Sheet:
    """一份真实可编辑的矢量图。仅供验收方和模拟的原宿主使用。"""

    def __init__(self, frame, side, kind, variant, view):
        self.frame, self.side = frame, side
        self.outer, = frame.childItems()
        self.plane, = self.outer.childItems()
        shape, *self.nodes = self.plane.childItems()
        self.path, = [o for o in shape.children()[0].children() if o.inherits("QQuickPathSvg")]
        self.stack = QUndoStack(frame)
        self.kind = kind
        self.half = (12, 16)[variant]
        self.original = [(x+self.half, y+self.half) for x, y in _BOARDS[kind][variant]]
        self.angle = view[0]+view[1]
        self.zoom = 0.5*view[2]
        self.center = (234+468*side, 214)

    def project(self, pos):
        """独立地从作品平面映射为预期窗口坐标，不调用被测映射。"""
        angle = radians(self.angle)
        dx, dy = pos[0]-384, pos[1]-256
        return (self.center[0]+self.zoom*(dx*cos(angle)-dy*sin(angle)),
                self.center[1]+self.zoom*(dy*cos(angle)+dx*sin(angle)))

    def translate(self, pos, delta):
        """以手势原点为基准反算期望位置，保留非整点误差。"""
        angle = radians(self.angle)
        dx, dy = delta
        return (pos[0]+(dx*cos(angle)+dy*sin(angle))/self.zoom,
                pos[1]+(dy*cos(angle)-dx*sin(angle))/self.zoom)

    def check(self, expected, image=None):
        """核对真实 SVG 指令、每个节点的局部位置以及软件渲染的独立中心像素。"""
        path = self.path.property("path")
        fields = path.split()
        pattern = "MnnCnnnnnn" if self.kind == "curve" else "MnnLnnLnnLnnZ"
        _require(len(fields) == len(pattern) and all(t == key for t, key in zip(fields, pattern) if key != "n"),
                 "作品类型或路径被替换")
        coords = [float(t) for t, key in zip(fields, pattern) if key == "n"]
        for i, (node, pos) in enumerate(zip(self.nodes, expected, strict=True)):
            for axis, value in enumerate(node.position().toTuple()):
                _require(abs(value+self.half-pos[axis]) < 1e-7 and abs(coords[2*i+axis]-pos[axis]) < 1e-7,
                         "工具或作品没有达到独立预测位置")
            if image is not None:
                # grabWindow 返回的位图标记可能为 1，实际像素尺寸跟随窗口设备比例。
                window = self.frame.window()
                x, y = self.project(pos)
                px = round(x*image.width()/window.width())
                py = round(y*image.height()/window.height())
                _require(image.pixelColor(px, py) == QColor(_COLORS[i]), "嵌套画布的控制点像素不符")
        return path


@contextmanager
def spread(kind="curve", variant=0, layout=1, active=0, *, duplicate=False):
    """自有离屏进程中的两个同类型文档，由原宿主创建并管理其原生历史。"""
    app = QGuiApplication.instance()
    if (not app or app.platformName() != "offscreen" or app.thread() != QThread.currentThread()
            or os.environ.get("QT_QUICK_BACKEND") != "software" or os.environ.get("QML_DISABLE_DISK_CACHE") != "1"):
        raise RuntimeError("仅允许专用离屏软件进程")
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_window(kind, variant, layout, duplicate), QUrl())
    _require(component.isReady(), component.errorString())
    w = component.create()
    group = QUndoGroup(w)
    docs = [Sheet(frame, i, kind, variant, _VIEWS[(layout+i*int(not duplicate))%4])
            for i, frame in enumerate(w.contentItem().childItems())]
    for doc in docs:
        group.addStack(doc.stack)
    group.setActiveStack(docs[active].stack)
    try:
        w.show()
        app.processEvents()
        yield w, group, docs
    finally:
        if isValid(w):
            w.close()
            w.deleteLater()
            app.sendPostedEvents(w, QEvent.DeferredDelete)
