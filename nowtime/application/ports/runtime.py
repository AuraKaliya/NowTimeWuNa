"""主线程的排队通知、延时和控件无事件更新。"""

from nowtime.application.ports.registry import resolve


def mailbox(callback):
    """将来自工作线程的普通参数排入主线程。"""
    return resolve("events").Mailbox(callback)


def QTimer(owner):
    """按会话持有计时器，旧调用名保留给按需注入的测试时钟。"""
    return resolve("events").timer()


def QSignalBlocker(control):
    """更新设备状态时避免反向触发用户命令。"""
    return resolve("events").block(control)


def schedule(milliseconds, callback):
    """安排一次性通知，调用方在触发时复查代次。"""
    return resolve("events").QTimer.singleShot(milliseconds, callback)
