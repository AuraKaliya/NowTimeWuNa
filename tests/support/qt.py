"""专用窗口标题及 Qt 事件等待。"""

import time
from PySide6.QtWidgets import QApplication


title = "NowTime · 操作验证"


def until(test, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if test():
            return
        time.sleep(0.015)
    raise AssertionError("timeout")
