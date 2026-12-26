"""Transparent Cubism surface. All GL work is owned by the Qt event thread."""

import gc
import math
from pathlib import Path
from time import monotonic

import live2d
import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QRegion,
    QSurfaceFormat,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QApplication, QWidget

from nowtime.adapters.settings import DEFAULT_MODEL, validate_rig


def clamp(n, lo, hi):
    return max(lo, min(n, hi))


def fit(widget, point):
    screen = QApplication.screenAt(point + widget.rect().center()) or QApplication.screenAt(point)
    area = (screen or QApplication.primaryScreen()).availableGeometry()
    return QPoint(
        clamp(point.x(), area.left(), area.right() + 1 - widget.width()),
        clamp(point.y(), area.top(), area.bottom() + 1 - widget.height()),
    )


class _CubismBuffer(QOpenGLWidget):
    """只在 Qt 主线程绘制离屏帧。这个控件不加入可见窗口树。"""

    def __init__(self, owner):
        """保留原来的 Cubism 上下文和多重采样，不向桌面提交 OpenGL 窗口。"""
        super().__init__()
        self.owner = owner
        fmt = QSurfaceFormat()
        fmt.setAlphaBufferSize(8)
        fmt.setSamples(4)
        self.setFormat(fmt)

    def initializeGL(self):
        self.owner.initializeGL()

    def resizeGL(self, width, height):
        self.owner.resizeGL(width, height)

    def paintGL(self):
        self.owner.paintGL()


class Pet(QWidget):
    """用普通的非激活透明窗口呈现真实 Cubism 帧，避免可见 GL 窗口导致延迟失焦。"""

    clicked = Signal()
    closing = Signal()
    context = Signal(QPoint)
    moved = Signal()
    settled = Signal()
    failed = Signal(str)

    def __init__(self, settings):
        super().__init__()
        self.setWindowTitle("NowTime · Live2D")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._buffer = _CubismBuffer(self)
        self._frame = QImage()
        self.setCursor(Qt.OpenHandCursor)
        self.model = None
        self.path = settings.path
        self.energy = self.level = self.pat = 0.0
        self.ear = False
        self.anchor = None
        self.gaze = [0.0, 0.0]
        self.dragged = False
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._render)
        self._near_shape = False
        self.hit_timer = QTimer(self)
        self.hit_timer.setInterval(205)
        self.hit_timer.timeout.connect(self.refresh_shape)
        self.set_height(settings.size)
        if settings.pos and QApplication.screenAt(QPoint(*settings.pos)):
            self.move(fit(self, QPoint(*settings.pos)))
        else:
            self.home()

    def home(self):
        r = QApplication.primaryScreen().availableGeometry()
        self.move(fit(self, QPoint(r.right() - self.width() - 25, r.bottom() - self.height() - 16)))
        self.moved.emit()
        self.settled.emit()

    def set_height(self, value):
        area = (
            QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        ).availableGeometry()
        h = clamp(value, 200, min(area.height() - 8, 900))
        self.clearMask()
        self.setFixedSize(round(h * 0.77), h)

    def initializeGL(self):
        live2d.glInit()
        try:
            self._install(self.path)
        except Exception:
            if self.path != DEFAULT_MODEL:
                self.failed.emit("该角色加载失败，已恢复乌娜。")
                self._install(DEFAULT_MODEL)
            else:
                self.failed.emit("未能加载内置模型，请检查 assets/Wuna 目录。")
        self.timer.start(33)

    def _install(self, path: Path):
        validate_rig(path)
        model = live2d.Model()
        model.LoadModelJson(str(path))
        if not model.GetDrawableIds():
            raise ValueError("无可绘制的网格。")
        self.ids = set(model.GetParamIds())
        self.is_wuna = path == DEFAULT_MODEL
        self.face = None
        if self.is_wuna and "ArtMeshFace" in model.GetDrawableIds():
            face = model.GetDrawableIds().index("ArtMeshFace")
            if model.GetDrawableVertexCount(face) == 627:
                self.face = face
        model.SetAutoBlink(not self.is_wuna)
        model.SetAutoBreath(not self.is_wuna)
        self.idle = next(
            (name for name, n in model.GetMotionGroups().items() if n and name.lower() == "idle"), None
        )
        self.model, self.path = model, path
        self.last_time = monotonic()
        self.resizeGL(self.width(), self.height())

    def switch(self, path):
        if path == self.path:
            return
        self._buffer.makeCurrent()
        try:
            self._install(path)
        finally:
            self._buffer.doneCurrent()

    def resizeGL(self, w, h):
        if self.model:
            self.model.Resize(w, h)
            if self.is_wuna:
                self.model.SetScale(h / (0.5625 * w))

    def paintGL(self):
        live2d.clearBuffer()
        m = self.model
        if not m:
            return
        now = monotonic()
        dt = clamp(now - self.last_time, 0.001, 0.1)
        self.last_time = now
        if self.idle and m.IsMotionFinished():
            m.StartRandomMotion(self.idle, live2d.MotionPriority.IDLE)
        cursor = self.mapFromGlobal(QCursor.pos())
        for i, v in enumerate(
            (
                (cursor.x() - self.width() * 0.5) / self.width(),
                (0.26 * self.height() - cursor.y()) / self.height(),
            )
        ):
            self.gaze[i] += (clamp(v, -1.0, 1.0) - self.gaze[i]) * (1 - math.exp(-dt * 8))
        x, y = self.gaze
        self.energy += (clamp(self.level, 0.0, 1.0) - self.energy) * (1 - math.exp(-dt * 18))
        pat = max(0.0, self.pat - now)
        hop = math.sin(pat * math.pi)
        m.Update(dt)

        # Override only channels that are present; this avoids creating virtual IDs.
        def overlay(key, value, weight=1.0):
            if key in self.ids:
                m.SetParamById(key, value, weight)

        overlay("ParamEyeBallX", 0.78 * x, 0.8)
        overlay("ParamEyeBallY", 0.66 * y, 0.8)
        overlay("ParamMouthOpenY", self.energy)
        if self.is_wuna:
            overlay("ParamHead", -6 * x + 4 * hop + 2 * self.energy + (4 if self.ear else 0), 0.42)
            if self.energy > 0.01 or pat:
                overlay("ParamLotusHeat", 1.0, min(0.98, self.energy * 0.92 + hop))
                overlay("ParamLPalm", -15.0, min(0.85, hop * 0.82 + self.energy * 0.25))
                overlay("ParamFloatY", 0.88, hop * 0.5)
        else:
            overlay("ParamAngleX", x * 24.0, 0.7)
            overlay("ParamAngleY", y * 18.0, 0.7)
            overlay("ParamAngleZ", 12 * hop - 6 * x, 0.55)
            overlay("ParamBodyAngleX", 7 * x, 0.45)
        m.Draw()
        if self.face is not None and self.energy > 0.055:
            self.speak_wuna()

    def isValid(self):
        """与面板复用同一离屏上下文的可用状态。"""
        return self._buffer.isValid()

    def grabFramebuffer(self):
        """返回上一张已呈现的帧，预览和轮廓检查不再单独推进动画。"""
        return QImage(self._frame)

    def portrait(self):
        """欢迎卡片与实际角色使用相同画面。"""
        return self.grabFramebuffer()

    def _render(self):
        """按当前屏幕的物理像素绘制，仅在主线程把最新一帧交给透明窗口。"""
        if not self.isVisible():
            return
        if self._buffer.screen() != self.screen():
            self._buffer.setScreen(self.screen())
        if self._buffer.size() != self.size():
            self._buffer.setFixedSize(self.size())
        frame = self._buffer.grabFramebuffer()
        if frame.isNull():
            return
        # Cubism additive layers can be brighter than their coverage. Premultiplied
        # Qt raster blending otherwise wraps the excess into green/cyan blocks.
        image = frame.convertToFormat(QImage.Format_RGBA8888_Premultiplied)
        rgba = np.frombuffer(image.bits(), dtype=np.uint8).reshape(image.height(), image.width(), 4)
        rgba[:, :, 3] = rgba.max(axis=2)
        self._frame = image
        # 指针靠近时在当前绘制帧恢复精细轮廓，不等下一次低频定时器。
        if not self._near_shape and self._cursor_near():
            self.refresh_shape()
        self.update()

    def _cursor_near(self):
        """真实指针进入角色周边时收紧命中范围，不改变系统指针位置。"""
        return self.rect().adjusted(-64, -64, 64, 64).contains(self.mapFromGlobal(QCursor.pos()))

    def paintEvent(self, event):
        """只把已绘制的 RGBA 帧合成到桌面，不创建可见 GL 交换链。"""
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.drawImage(self.rect(), self._frame)
        painter.end()

    def refresh_shape(self):
        """只采样角色自身。远离角色时保留能完整容纳当前动画的轮廓，避免扰动其它窗口。"""
        if not self.model or not self.isVisible() or not self.isValid():
            return
        img = self.grabFramebuffer().convertToFormat(QImage.Format_RGBA8888)
        if img.isNull():
            return
        alpha = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(img.height(), img.width(), 4)[
            :, :, 3
        ]
        # Keep a small motion margin so fine hair and soft glow never flicker at cell edges.
        cell = max(4, round(self.height() / 85))
        stride = max(1, round(cell * self.devicePixelRatioF()))
        rows = np.maximum.reduceat(alpha, np.arange(0, img.height(), stride), axis=0)
        coverage = np.maximum.reduceat(rows, np.arange(0, img.width(), stride), axis=1) > 0
        delta = np.diff(np.pad(coverage, ((0, 0), (1, 1))).astype(np.int8), axis=1)
        region, visible, limit = QRegion(), QRegion(), QRegion()
        bounds = self.rect()
        near = self._near_shape = self._cursor_near()
        border = cell * (2 if near else 4)
        margin = cell * 10
        ratio = self.devicePixelRatioF()
        for (y, left), (_, right) in zip(
            np.argwhere(delta == 1), np.argwhere(delta == -1), strict=True
        ):
            x0 = math.floor(int(left) * stride / ratio)
            y0 = math.floor(int(y) * stride / ratio)
            x1 = math.ceil(int(right) * stride / ratio)
            y1 = math.ceil((int(y) + 1) * stride / ratio)
            part = QRect(x0, y0, x1-x0, y1-y0)
            visible |= QRegion(part)
            region |= QRegion(part.adjusted(-border, -border, border, border))
            limit |= QRegion(part.adjusted(-margin, -margin, margin, margin))
        if not region.isEmpty():
            # 最后一格可能越过窗口末尾。越界部分永远不属于原生轮廓。
            visible &= QRegion(bounds)
            shape = region.intersected(QRegion(bounds))
            current = self.mask()
            # Windows 更新窗口区域时会给真实指针下方的窗口附送移动消息。
            # 靠近时保持精确命中。远处仅容许在两侧余量内变化，防止截断新姿态或保留过期轮廓。
            if not near and current.subtracted(limit).isEmpty():
                if visible.subtracted(current).isEmpty():
                    return
                shape |= current
            if shape != current:
                self.setMask(shape)

    def speak_wuna(self):
        """WhiteSun has a painted lip line. Follow its actual deformed face triangle."""
        vertices = self.model.GetDrawableVertices(self.face)
        matrix = self.model.GetMvp()

        def screen(i):
            x, y = vertices[2 * i : 2 * i + 2]
            u = x * matrix[0] + y * matrix[4] + matrix[12]
            v = x * matrix[1] + y * matrix[5] + matrix[13]
            return QPointF((1 + u) * self.width() * 0.5, (1 - v) * self.height() * 0.5)

        # Calibrated in the original mesh, independent of window size or bobbing.
        first = screen(381)
        tangent = screen(382) - first
        normal = screen(414) - first
        center = first + tangent * 0.37 + normal * 0.119
        scale = math.hypot(tangent.x(), tangent.y()) / 11.26
        opening = min(1.0, (self.energy - 0.055) * 1.12)
        painter = QPainter(self._buffer)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(center)
        painter.rotate(math.degrees(math.atan2(tangent.y(), tangent.x())) + 8)
        painter.scale(scale, scale)
        painter.setPen(Qt.NoPen)
        painter.setOpacity(min(1.0, opening * 4))
        h = 1.5 + 5.6 * opening
        half = 5.6 - 0.8 * opening
        lip = QPainterPath(QPointF(-half, 0))
        lip.cubicTo(-3.0, -1.4 - opening, 3.0, -1.5 - opening, half, 0)
        lip.cubicTo(half * 0.55, h, -half * 0.55, h, -half, 0)
        fill = QLinearGradient(0, -1.0, 0, h * 0.8)
        fill.setColorAt(0.0, QColor("#9C4E43"))
        fill.setColorAt(0.46, QColor("#B45E57"))
        fill.setColorAt(0.75, QColor("#E9877A"))
        fill.setColorAt(1.0, QColor("#EFAC8A"))
        painter.setBrush(fill)
        painter.drawPath(lip)
        painter.end()

    def closeEvent(self, event):
        event.accept()
        self.closing.emit()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.anchor = (e.globalPosition().toPoint(), self.pos())
            self.dragged = False
            self.setCursor(Qt.ClosedHandCursor)
        elif e.button() == Qt.RightButton:
            self.context.emit(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        if self.anchor:
            delta = e.globalPosition().toPoint() - self.anchor[0]
            if self.dragged or delta.manhattanLength() >= QApplication.startDragDistance():
                self.dragged = True
                self.move(fit(self, self.anchor[1] + delta))
                self.moved.emit()

    def mouseReleaseEvent(self, e):
        if self.anchor and e.button() == Qt.LeftButton:
            self.anchor = None
            self.setCursor(Qt.OpenHandCursor)
            if self.dragged:
                self.settled.emit()
            else:
                self.pat = monotonic() + 1
                self.clicked.emit()

    def wheelEvent(self, e):
        if not e.angleDelta().y():
            return
        base = self.geometry().bottomRight()
        self.set_height(self.height() + (24 if e.angleDelta().y() > 0 else -24))
        self.move(fit(self, base - self.rect().bottomRight()))
        self.moved.emit()
        self.settled.emit()

    def showEvent(self, event):
        super().showEvent(event)
        self.last_time = monotonic()
        self._render()
        self.timer.start(33)
        self.hit_timer.start()
        QTimer.singleShot(55, self.refresh_shape)

    def hideEvent(self, event):
        self.timer.stop()
        self.hit_timer.stop()
        super().hideEvent(event)

    def release(self):
        self.timer.stop()
        self.hit_timer.stop()
        if self.isValid():
            self._buffer.makeCurrent()
            self.model = None
            gc.collect()
            live2d.glRelease()
            self._buffer.doneCurrent()
        self._frame = QImage()
        self._buffer.owner = None
        self._buffer.deleteLater()
        live2d.dispose()
