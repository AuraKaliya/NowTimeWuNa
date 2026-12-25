"""动作目标、计划及指针位置。"""

from __future__ import annotations

from dataclasses import dataclass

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
    action: dict
    summary: str
    direct: bool = False
    demonstrate: bool = False


@dataclass(frozen=True)
class Position:
    """一次位置更新同时包含物理坐标与共享预览坐标。"""

    physical: tuple[int, int]
    preview: tuple[float, float]
    pressed: bool = False
