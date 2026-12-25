"""装配入口绑定的默认工厂。仅在对应业务真正启动时解析设备和服务。"""

from collections.abc import Callable
from functools import lru_cache

_factories: dict[str, Callable] = {}


def configure(**factories):
    """在启动前一次登记工厂，避免覆盖运行中的服务和线程。"""
    if _factories.keys() & factories.keys():
        raise RuntimeError("已有服务工厂，不能在运行中切换。")
    _factories.update(factories)


@lru_cache(None)
def resolve(name):
    """解析共享的无状态接口，带生命周期的实例由调用方通过接口逐个创建。"""
    return _factories[name]()
