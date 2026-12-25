"""Rasterize the project vector icon for Explorer and the window tray."""

from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

folder = Path(__file__).resolve().parents[1] / "assets"
canvas = QImage(256, 256, QImage.Format_RGBA8888)
canvas.fill(Qt.transparent)
paint = QPainter(canvas)
QSvgRenderer(str(folder / "sun.svg")).render(paint)
paint.end()
Image.frombytes("RGBA", (256, 256), bytes(canvas.bits())).save(
    folder / "nowtime.ico", sizes=[(v, v) for v in [16, 20, 24, 32, 40, 48, 64, 128, 256]]
)
