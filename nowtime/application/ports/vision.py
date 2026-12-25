"""识字与本机视觉是可分别选用的能力。"""

from nowtime.application.ports.registry import resolve


def reader():
    """新建当前共享专用的识字进程管理器。"""
    return resolve("ocr").Worker()


def server():
    """新建本轮视觉服务管理器，仅回收自身启动的进程。"""
    return resolve("vision").Managed()


def capabilities():
    """读取设备组件声明，不创建工作进程。"""
    return {"ocr": resolve("ocr").available(), "vision": resolve("vision").available()}
