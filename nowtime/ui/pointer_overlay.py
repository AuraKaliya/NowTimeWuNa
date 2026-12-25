"""桌面指针显示层，使用独立的无焦点、鼠标穿透窗口。"""

import ctypes
from ctypes import wintypes

import win32con as wc
import win32gui as gui
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from nowtime.application.actions import pointer as virtual_pointer

_affinity = ctypes.WinDLL("user32", use_last_error=True).SetWindowDisplayAffinity
_affinity.argtypes = (wintypes.HWND, wintypes.DWORD)
_affinity.restype = wintypes.BOOL


class Overlay(QWidget):
    """仅在有操作位置时显示，在用户输入与设备采集中保持透明。"""

    def __init__(self, parent):
        """建立不参与激活、键盘和鼠标命中的工具窗。"""
        super().__init__(
            parent,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle("NowTime · 虚拟鼠标")
        self.setFixedSize(50, 54)
        self.pressed = False
        self.handle = 0

    def display(self, position):
        """以物理像素对齐指尖。系统无法隔离采集时交由预览显示。"""
        hwnd = int(self.winId())
        if self.handle != hwnd:
            self.clear()
            if not _affinity(hwnd, 0x11):
                return False
            self.handle = hwnd
            virtual_pointer.register(hwnd, True)
        self.pressed = position.pressed
        x, y = position.physical
        flags = wc.SWP_NOACTIVATE | wc.SWP_NOSIZE | wc.SWP_NOOWNERZORDER
        try:
            # 跨越不同缩放的显示器后 Qt 会重新计算设备像素比。
            for _ in range(2):
                scale = self.devicePixelRatioF()
                gui.SetWindowPos(
                    hwnd, wc.HWND_TOPMOST, x - round(12 * scale), y - round(12 * scale), 0, 0, flags
                )
                if not self.isVisible():
                    self.show()
                if scale == self.devicePixelRatioF():
                    break
            self.update()
            return True
        except gui.error:
            self.clear()
            return False

    def clear(self):
        """先隐藏再撤销采集豁免，避免残留指针或误用旧句柄。"""
        self.hide()
        if self.handle:
            virtual_pointer.register(self.handle, False)
            self.handle = 0
        self.pressed = False

    def paintEvent(self, event):
        """绘制与系统鼠标有明显区别的双色指针与按下反馈。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        center = QPointF(12, 12)
        color = QColor("#C25C09" if self.pressed else "#4848C6")
        painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
        painter.setBrush(QColor(252, 172, 52, 205) if self.pressed else QColor(87, 83, 220, 110))
        radius = 11 if self.pressed else 8
        painter.drawEllipse(center, radius, radius)
        path = QPainterPath(center)
        for x, y in ((37, 25), (26, 28), (33, 40), (27, 43), (20, 31), (13, 39)):
            path.lineTo(x, y)
        path.closeSubpath()
        painter.setPen(QPen(QColor("#FFFFFF"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(color)
        painter.drawPath(path)
        painter.end()
