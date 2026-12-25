"""桌面面板和弹窗的半透明玻璃表面。仅合成本地插画和 Qt 图层。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QFrame, QGraphicsDropShadowEffect

from nowtime.paths import ROOT


def shadow(widget, blur=28, dy=5, strength=54):
    """让半透明轮廓在浅色和深色桌面上都能辨认。"""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(0, dy)
    effect.setColor(QColor(39, 51, 100, strength))
    widget.setGraphicsEffect(effect)


def _glow(painter, bounds, x, y, radius, rgb, alpha):
    """从光源向面板边缘平滑衰减。"""
    center = QPointF(x * bounds.width(), y * bounds.height())
    gradient = QRadialGradient(center, radius * bounds.width())
    gradient.setColorAt(0, QColor(*rgb, alpha))
    gradient.setColorAt(1, QColor(*rgb, 0))
    painter.fillRect(bounds, gradient)


class Glass(QFrame):
    """按窗口大小、缩放和场景缓存底图，流式回复时不重复缩放原图。"""

    def __init__(self, scene):
        super().__init__()
        self.scene = scene
        self._key = None
        self._surface = QPixmap()
        self.setAutoFillBackground(False)
        shadow(self)

    def set_scene(self, scene):
        """对话开始后降低插画的对比度，让正文成为重点。"""
        if self.scene != scene:
            self.scene = scene
            self.update()

    def paintEvent(self, event):
        """背景限定在圆角以内，外轮廓保留透明度。"""
        ratio = self.devicePixelRatioF()
        key = self.scene, self.width(), self.height(), ratio
        if self._key != key:
            self._surface = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            self._surface.setDevicePixelRatio(ratio)
            self._surface.fill(Qt.transparent)
            with QPainter(self._surface) as p:
                self._paint(p)
            self._key = key
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self._surface)

    def _paint(self, p):
        """依次绘制磨砂底色、云海、边缘高光。不会读取桌面或用户窗口。"""
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        rect = QRectF(0.8, 0.8, w - 1.6, h - 1.6)
        outline = QPainterPath()
        outline.addRoundedRect(rect, 26, 26)
        p.setClipPath(outline)
        base = QLinearGradient(0, 0, w * 0.35, h)
        base.setColorAt(0, QColor(231, 243, 255, 238))
        base.setColorAt(0.54, QColor(236, 238, 255, 227))
        base.setColorAt(1, QColor(230, 240, 255, 232))
        p.fillRect(rect, base)
        _glow(p, rect, 0.12, 0.62, 0.65, (192, 226, 255), 180)
        _glow(p, rect, 1.0, 0.56, 0.68, (224, 200, 255), 160)
        _glow(p, rect, 0.96, 1.0, 0.64, (255, 230, 218), 182)
        _glow(p, rect, -0.1, 1.0, 0.56, (193, 251, 250), 100)
        if self.scene == "dialog":
            _glow(p, rect, 0.2, 0.45, 1.35, (255, 255, 255), 191)
        sky = QPixmap(str(ROOT / "assets" / "sky.png"))
        if not sky.isNull():
            # 单独混合顶部插画，渐隐区透出下方磨砂色，不擦掉玻璃本身。
            top = min(w * 0.76, h * 0.58)
            dpi = self.devicePixelRatioF()
            layer = QPixmap(round(w * dpi), round(top * dpi))
            layer.setDevicePixelRatio(dpi)
            layer.fill(Qt.transparent)
            with QPainter(layer) as art:
                art.setRenderHint(QPainter.SmoothPixmapTransform)
                art.drawPixmap(QRectF(0, 0, w, top), sky, QRectF(sky.rect()))
                fade = QLinearGradient(0, 0, 0, top)
                fade.setColorAt(0, QColor(255, 255, 255, 145))
                fade.setColorAt(0.25, Qt.white)
                fade.setColorAt(0.69, Qt.white)
                fade.setColorAt(1, Qt.transparent)
                art.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                art.fillRect(QRectF(0, 0, w, top), fade)
            p.setOpacity({"home": 1.0, "chat": 0.22, "dialog": 0.16}[self.scene])
            p.drawPixmap(0, 0, layer)
            p.setOpacity(1.0)
        p.setClipping(False)
        edge = QLinearGradient(0, 0, w, h)
        edge.setColorAt(0, QColor(255, 255, 255, 252))
        edge.setColorAt(0.5, QColor(255, 255, 255, 142))
        edge.setColorAt(1, QColor(255, 255, 255, 227))
        p.setPen(QPen(edge, 1.45))
        p.drawPath(outline)
        p.setPen(QPen(QColor(73, 93, 155, 36), 0.8))
        p.drawRoundedRect(rect.adjusted(-0.5, -0.5, 0.5, 0.5), 26.5, 26.5)
