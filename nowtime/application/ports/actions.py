"""动作识别、计划绑定、提交与核验的公开契约。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from nowtime.core.actions import Plan


class Match(Enum):
    MISS = "不适用"
    OWNED = "已认领"
    BLOCKED = "条件不足"


@dataclass(frozen=True)
class ActionRequest:
    plan: Plan
    autonomous: bool
    automatic: bool = False
    exact_toggle: bool = False


@dataclass(frozen=True)
class ActionResult:
    action_id: str
    submission: str
    effect: str
    message: str = ""
    error: str = ""


class ActionHandler(Protocol):
    """识别后由同一处理器绑定和执行，不把失败动作交给下一项。"""

    # 返回该处理器理解的动作种类。
    def capabilities(self) -> tuple[str, ...]: ...

    # 只读判断目标归属。
    def match(self, request: ActionRequest, snapshot) -> Match: ...

    # 复核新画面中的同一对象。
    def bind(self, request: ActionRequest, snapshot) -> Plan: ...

    # 在工作线程内执行一次并返回可核验的业务结果。
    def execute(self, request: ActionRequest, context) -> ActionResult: ...


class ResultProbe(Protocol):
    # 只能读取既有动作的实际效果。
    def verify(self, receipt, observation) -> ActionResult: ...
