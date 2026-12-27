"""自建的离屏矢量作品。QML 负责图形联动，独立核验器用导出的 SVG 重绘作品。"""

from contextlib import contextmanager
import os
from xml.etree import ElementTree as ET

from PySide6.QtCore import QEvent, QRectF, QThread, Qt, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QUndoStack
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtSvg import QSvgRenderer


_BOARDS = {
    "curve": (((92, 354), (238, 104), (472, 88), (638, 352)),
              ((95, 108), (270, 360), (445, 386), (615, 96))),
    "polygon": (((114, 100), (602, 86), (620, 374), (130, 352)),
                ((154, 200), (365, 84), (612, 220), (384, 383))),
}
_COLORS = ("#c04728", "#ce8424", "#8759ac", "#208470")
_STROKE = "#2468b4"
_SVG = "http://www.w3.org/2000/svg"


def _body(kind, variant, *, primary=None):
    """只描述原生图元及其关系。手柄的按下、捕获和位移交给空配置的 DragHandler。"""
    tiles = []
    edge = (24, 32)[variant]
    for i, (x, y) in enumerate(_BOARDS[kind][variant]):
        tiles.append(f"""Rectangle {{
            id: p{i}; x: {x}; y: {y}; width: {edge}; height: {edge}; color: "{_COLORS[i]}"
            {"DragHandler {}" if primary is None or primary == i else ""}
        }}""")
    pairs = [f'(p{i}.x + p{i}.width/2) + " " + (p{i}.y + p{i}.height/2)' for i in range(4)]
    if kind == "curve":
        route = '"M " + ' + pairs[0] + ' + " C " + ' + ' + " " + '.join(pairs[1:])
    else:
        route = '"M " + ' + ' + " L " + '.join(pairs) + ' + " Z"'
    return f"""
            Shape {{
                anchors.fill: parent; antialiasing: true
                ShapePath {{
                    strokeColor: "{_STROKE}"; strokeWidth: 6
                    capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                    fillColor: "{'transparent' if kind == 'curve' else '#e5f1fb'}"
                    PathSvg {{ path: {route} }}
                }}
            }}
            {' '.join(tiles)}
    """


def _qml(kind, variant):
    """单作品夹具与嵌套夹具使用同样的画布主体。"""
    return f"""
        import QtQuick
        import QtQuick.Shapes
        Window {{
            width: 768; height: 512; color: "white"
            {_body(kind, variant)}
        }}
    """.encode()


def _require(ok, why):
    """图形、原文档或重绘中任一项不可核实时，不把操作认作已完成。"""
    if not ok:
        raise RuntimeError(why)


class _Artwork:
    """验证数据只由宿主持有。接入层不需要获知图形种类、节点名称或预期路径。"""

    def __init__(self, window, kind):
        self.window = window
        self.kind = kind
        self.shape, *self.handles = window.contentItem().childItems()
        _require(self.shape.inherits("QQuickShape") and self.shape.acceptedMouseButtons() == Qt.NoButton
                 and len(self.handles) == 4, "场景的原生结构不符")
        self.sizes = [item.size() for item in self.handles]
        self.style, = [obj for obj in self.shape.children() if obj.inherits("QQuickShapePath")]
        self.path, = [obj for obj in self.style.children() if obj.inherits("QQuickPathSvg")]

    def export(self) -> bytes:
        """读取作品中真实 PathSvg 和笔刷属性，不从手柄坐标或预期结果重建路径。"""
        width, height = self.window.width(), self.window.height()
        svg = ET.Element("svg", xmlns=_SVG, width=str(width), height=str(height), viewBox=f"0 0 {width} {height}")
        style = self.style
        fill = style.property("fillColor")
        ET.SubElement(svg, "path", {
            "d": self.path.property("path"),
            "fill": fill.name() if fill.alpha() else "none",
            "stroke": style.property("strokeColor").name(),
            "stroke-width": str(style.property("strokeWidth")),
            "stroke-linecap": "round", "stroke-linejoin": "round",
        })
        return ET.tostring(svg, encoding="utf-8")

    def _compare(self, svg, expected):
        """使用第二套 SVG 渲染器检查实际作品像素。先核对每个手柄，再从两帧排除其覆盖区。"""
        renderer = QSvgRenderer(svg)
        _require(renderer.isValid(), "导出的 SVG 无法独立加载")
        frame = self.window.grabWindow().convertToFormat(QImage.Format_RGB32)
        _require(not frame.isNull(), "没有取得离屏软件画面")
        frame.setDevicePixelRatio(1)
        reference = QImage(frame.size(), QImage.Format_RGB32)
        reference.fill(Qt.white)
        painter = QPainter(reference)
        try:
            renderer.render(painter, QRectF(reference.rect()))
        finally:
            painter.end()
        sx, sy = frame.width() / self.window.width(), frame.height() / self.window.height()
        regions = []
        for (x, y), size, color in zip(expected, self.sizes, _COLORS, strict=True):
            rect = QRectF(x, y, size.width(), size.height())
            cx, cy = rect.center().toTuple()
            _require(frame.pixelColor(round(cx*sx), round(cy*sy)) == QColor(color), "手柄像素位置不符")
            regions.append(rect.adjusted(-2, -2, 2, 2))
        for image in (frame, reference):
            painter = QPainter(image)
            try:
                painter.scale(sx, sy)
                for region in regions:
                    painter.fillRect(region, Qt.white)
            finally:
                painter.end()
        _require(not reference.allGray() and frame == reference,
                 "手柄之外的实际图形不符合序列化的 SVG 路径")

    def check(self, expected, *, pixels=True) -> str:
        """由验收轨迹独立计算节点中心，与原生坐标、导出路径和实际画面逐帧比对。"""
        expected = [tuple(pair) for pair in expected]
        _require(len(expected) == 4, "需要四个预期控制点")
        points = []
        for item, size, pos in zip(self.handles, self.sizes, expected, strict=True):
            _require(item.parentItem() is self.window.contentItem() and item.size() == size
                     and item.position().toTuple() == pos, "原生控制点或位置偏离轨迹")
            points.extend((pos[0] + size.width()/2, pos[1] + size.height()/2))
        svg = self.export()
        path = ET.fromstring(svg).find(f"{{{_SVG}}}path")
        _require(path is not None and path.get("stroke") == _STROKE
                 and float(path.get("stroke-width")) == 6
                 and path.get("fill") == ("none" if self.kind == "curve" else "#e5f1fb"),
                 "控制点拖动不应改变作品笔刷")
        d = path.attrib["d"]
        tokens = d.split()
        commands = "MnnCnnnnnn" if self.kind == "curve" else "MnnLnnLnnLnnZ"
        _require(len(tokens) == len(commands) and all(v == c for v, c in zip(tokens, commands) if c != "n")
                 and [float(v) for v, c in zip(tokens, commands) if c == "n"] == points,
                 "SVG 作品未跟随控制点变化")
        if pixels:
            self._compare(svg, expected)
        return d


@contextmanager
def artwork(kind, variant=0, *, with_stack=False):
    """只在已存在的独立软件离屏应用中构建合成作品。不启用任何桌面输入。"""
    app = QGuiApplication.instance()
    required = {"QT_QPA_PLATFORM": "offscreen", "QSG_RHI_BACKEND": "software",
                "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"}
    if (not app or app.platformName() != "offscreen" or app.thread() != QThread.currentThread()
            or any(os.environ.get(k) != v for k, v in required.items())):
        raise RuntimeError("需要禁用 QML 磁盘缓存的专用离屏软件进程")
    if kind not in _BOARDS or variant not in (0, 1):
        raise ValueError("未知图形或布局")
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    component.setData(_qml(kind, variant), QUrl())
    _require(component.isReady(), component.errorString())
    window = component.create()
    _require(isinstance(window, QQuickWindow), "原生作品窗口未建立")
    if with_stack:
        # 是否提供宿主历史与是否加载实验接入层是两个相互独立的条件。
        stack = QUndoStack(window)
    try:
        window.show()
        app.processEvents()
        yield _Artwork(window, kind)
    finally:
        window.close()
        window.deleteLater()
        app.sendPostedEvents(window, QEvent.DeferredDelete)
