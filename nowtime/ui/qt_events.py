"""将会话通知和时钟适配到 Qt 主线程。"""

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal, Slot


class Mailbox(QObject):
    """仅由主线程创建，工作线程只调用 emit。"""

    ready = Signal(object)

    def __init__(self, callback):
        """固定投递线程并保留对应会话的回调。"""
        super().__init__()
        self.callback = callback
        self.ready.connect(self.deliver, Qt.QueuedConnection)

    def emit(self, *values):
        """使用一条消息保持参数和代次的关联。"""
        self.ready.emit(values)

    @Slot(object)
    def deliver(self, values):
        """由会话在主线程检查代次和停止状态。"""
        self.callback(*values)


def timer():
    """创建由调用方持有和停止的高精度计时器。"""
    result = QTimer()
    result.setTimerType(Qt.PreciseTimer)
    return result


def block(control):
    """暂时屏蔽控件的反向通知。"""
    return QSignalBlocker(control)
