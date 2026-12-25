"""动作目标、计划及指针位置。"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping
from uuid import uuid4

from nowtime.core.observation import Snapshot


@dataclass(frozen=True)
class Target:
    hwnd: int
    title: str
    pid: int
    vision: bool
    monitor: int = 0


@dataclass(frozen=True)
class Plan:
    snapshot: Snapshot
    action: Mapping[str, str | int | float]
    summary: str
    direct: bool = False
    demonstrate: bool = False
    action_id: str = field(default_factory=lambda: uuid4().hex, compare=False)
    object_action: bool = field(default=False, kw_only=True)

    def __post_init__(self):
        """冻结已校验的标量参数，隔离模型字典和工作线程。"""
        if any(type(value) not in (str, int, float, bool) for value in self.action.values()):
            raise ValueError("动作参数只允许标量。")
        object.__setattr__(self, "action", MappingProxyType(dict(self.action)))


@dataclass(frozen=True)
class Position:
    """一次位置更新同时包含物理坐标与共享预览坐标。"""

    physical: tuple[int, int]
    preview: tuple[float, float]
    pressed: bool = False
