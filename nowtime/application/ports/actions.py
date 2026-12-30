"""动作识别、计划绑定、提交与核验的公开契约。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from nowtime.core.actions import Plan
from nowtime.core.guidance import Knowledge
from nowtime.core.observation import Capability, Snapshot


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
    foreground_control: bool = False


@dataclass(frozen=True)
class ActionResult:
    action_id: str
    submission: str
    effect: str
    message: str = ""
    error: str = ""
    recovery: str = ""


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


class ObjectPlugin(Protocol):
    """可信内置插件。只注册固定语义，禁止将外部参数解释为代码或路径。"""

    name: str
    commands: dict[str, str]
    knowledge: Knowledge
    reusable: tuple[str, ...]

    # 只读检查这个窗口是否已启用协作。
    def inspect(self, snapshot: Snapshot) -> Capability | None: ...

    # 只解析正式用户命令。
    def command(self, text: str) -> str | None: ...

    # 在本机再次验证软件对象及版本，退出前回读结果。
    def apply(self, snapshot: Snapshot, capability: Capability, command: str, context) -> ActionResult: ...


class LocalObjectPlugin(ObjectPlugin, Protocol):
    """参数必须来自本机校验过的原话、常用流程或单独授权的类型化目标。"""

    local_commands: tuple[str, ...]

    def parse_local(self, snap: Snapshot, text: str) -> dict | None: ...
    def describe_local(self, action) -> str: ...
    def apply_local(self, snapshot: Snapshot, capability: Capability, action, context) -> ActionResult: ...


class ObjectTarget(Protocol):
    """插件用可核对的目标状态决定是否需要一个新的有界动作。"""

    label: str

    def assess(self, cap: Capability) -> tuple[bool, dict | None]: ...


class ObjectPlanner(Protocol):
    """可选软件目标目录。业务参数、局部编辑和独立验收由相应适配器解释。"""

    COMMAND: str

    def guide(self, cap: Capability) -> tuple[str, list]: ...
    def compile_targets(self, cap: Capability, items: list) -> tuple[ObjectTarget, ...]: ...
    def summary(self, cap: Capability) -> str: ...
