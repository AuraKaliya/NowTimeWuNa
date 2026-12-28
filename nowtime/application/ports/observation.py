"""单帧和共享观察的独立生命周期。"""

from typing import Protocol
from nowtime.core.observation import Frame, Source
from nowtime.application.ports.registry import resolve


class Feed(Protocol):
    @property
    def wait_reason(self) -> str:
        """等待同一授权来源恢复的原因。正常采样时为空。"""
        ...

    # 启动前按需启用已登记的业务观察。
    def inspect_objects(self, inspect): ...
    # 启动已授权的采集。
    def start(self): ...
    # 返回仍有效的最新帧。
    def latest(self, max_age: float) -> Frame | None: ...
    # 读取同一范围的有限变化帧。
    def history(self): ...
    # 请求下一帧。
    def refresh(self): ...
    # 请求关闭。
    def close(self): ...
    # 核对工作线程实际退出。
    def wait_closed(self, timeout: float) -> bool: ...


def open_feed(source: Source, notify) -> Feed:
    """只为用户启动的共享创建采集对象。"""
    return resolve("feed")(source, notify)


def observe(target, stop):
    """单次采样，窗口身份保持与选择时一致。"""
    return resolve("snapshot")(target, stop)


def list_sources():
    """枚举可选来源，不启动采集。"""
    return resolve("observation").list_windows()


def open_browser(channel):
    """创建独立协作来源，是否就绪由请求句柄报告。"""
    return resolve("browser")(channel).start()
