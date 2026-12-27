"""从同一软件的可读状态提炼目标。运行前重绑，运行中保护同窗其它已知状态。"""

from dataclasses import asdict, dataclass, field, replace
import re

from nowtime.application.actions import worklist
from nowtime.core.observation import DesktopError, Software

FIELDS = {50002: "checked", 50003: "expanded", 50011: "expanded", 50024: "expanded",
          50015: "range_value", 50016: "range_value"}


def public(value):
    """持久化短标签，拒绝路径、凭据与格式化控制符。"""
    return (type(value) is str and 1 <= len(value) <= 60 and value.strip() == value and value.isprintable()
            and not re.search(r"[/\\<>]|密码|密钥|password|api[\s_-]*key|token|sk-[\w-]{12}", value, re.I))


@dataclass(frozen=True)
class Setting:
    """版本摘要仅用于比较，不含可执行路径。"""

    provider: str
    version: tuple
    build: str
    label: str
    role: int
    value: float | bool
    scale = None

    @property
    def source(self):
        return self.provider, self.version, self.build

    @property
    def values(self):
        return (("value", self.value),) if FIELDS[self.role] == "range_value" else ()

    def adjust(self, text):
        """使用控件原始单位，禁止布尔和表达式隐式变成数字。"""
        if not self.values or not re.fullmatch(r"[+-]?\d{1,13}(?:\.\d{1,10})?", text.strip()):
            raise DesktopError("请按控件的原始单位填写一个数字。")
        return restore(replace(self, value=float(text)).export())

    def describe(self):
        """清晰区分已有状态和本次目标。"""
        if self.values:
            return f"将「{self.label}」设为 {self.value}"
        verb = ("勾选", "取消勾选") if self.role == 50002 else ("展开", "折叠")
        return verb[0 if self.value else 1] + "「" + self.label + "」"

    def export(self):
        return dict(asdict(self), kind="控件", version=list(self.version))

    def intent(self):
        """仅生成受既有执行器支持的状态操作。"""
        if self.values:
            return dict(type="set_range", target=self.label, value=self.value)
        if self.role == 50002:
            return dict(type="set_checked", target=self.label, checked=self.value)
        return dict(type="expand" if self.value else "collapse", target=self.label)


def restore(row):
    """拒绝未知字段、不受支持的角色和非有限值。"""
    if (set(row) != {"kind", "provider", "version", "build", "label", "role", "value"}
            or row["kind"] != "控件" or not public(row["provider"]) or not public(row["label"])
            or type(row["build"]) is not str or not re.fullmatch("[0-9a-f]{64}", row["build"])
            or type(row["version"]) is not list or len(row["version"]) not in (0, 2)
            or any(type(v) is not int or not 0 <= v <= 65535 for v in row["version"])
            or type(row["role"]) is not int or row["role"] not in FIELDS):
        raise DesktopError("控件来源或名称不符合示范要求。")
    role, value = row["role"], row["value"]
    if FIELDS[role] == "range_value":
        if type(value) not in (float, int) or not -1e12 <= value <= 1e12:
            raise DesktopError("无效的数值目标。")
    elif type(value) is not bool:
        raise DesktopError("无效的状态目标。")
    return Setting(row["provider"], tuple(row["version"]), row["build"], row["label"], role, value)


def available(snap):
    """收集唯一、未受限且有稳定运行身份的候选。其余可读状态仅作保护条件。"""
    found = {}
    for n in snap.controls:
        field = FIELDS.get(n.role)
        if not field or getattr(n, field) is None or not public(n.name):
            continue
        try:
            worklist.StateGoal.locate(snap, n.name)
            if n.role == 50002:
                worklist.Checkbox.locate(snap, n.name)
        except DesktopError:
            continue
        found[n.name] = getattr(n, field)
    return found


@dataclass(frozen=True)
class Scope:
    """本轮软件、目标身份和受保护状态随会话释放。"""

    software: Software
    title: str
    fixed: tuple
    values: tuple
    since: float = field(compare=False, repr=False)


def capture(snap):
    """只覆盖当前可见范围。几何位置、焦点和枚举顺序不影响绑定。"""
    app = snap.software
    if (snap.capabilities or not app or not app.generic or app.instance[:2] != (snap.hwnd, snap.pid)
            or not public(app.provider) or snap.coverage != "可见范围"):
        raise DesktopError("需要单独共享可核实软件来源、可见控件未截断的普通窗口。也可用「资料学习」记下判断方法。")
    targets = available(snap)
    if not targets:
        raise DesktopError("没有可读回的普通选项、展开项或数值。可用画面辅助定位，或在「资料学习」整理方法。")
    fixed = []
    for node in snap.controls:
        if node.role in FIELDS or node.selected is not None:
            guard = getattr(node, FIELDS[node.role]) if node.role in FIELDS and node.name not in targets else None
            fixed.append((node.name, node.role, node.runtime_id, node.enabled, node.blocked, node.selected, guard))
    return Scope(app, snap.title, tuple(sorted(fixed, key=repr)), tuple(sorted(targets.items())), snap.created)


def changes(before, after):
    """同时核对未操作项、禁用项和选择状态，拒绝把副作用混为单步。"""
    if replace(after, values=before.values) != before:
        raise DesktopError("窗口、控件身份、可用范围或受保护状态已变化。")
    prior = dict(before.values)
    current = dict(after.values)
    if prior.keys() != current.keys():
        raise DesktopError("控件可读范围已变化，不能核实每项原始状态。")
    return {name: value for name, value in current.items() if prior[name] != value}


def learn(before, snap, items):
    """仅合并连续拖动产生的同一数值轨迹，其它多次变化不能猜先后。"""
    current = capture(snap)
    diff = changes(before, current)
    if not diff:
        return current
    if len(diff) != 1:
        raise DesktopError("同时改变多项，未记录。请逐步示范。")
    (name, value), = diff.items()
    _, _, node = worklist.StateGoal.locate(snap, name)
    app = current.software
    step = restore(Setting(app.provider, app.version, app.build, name, node.role, value).export())
    if items and step.values and items[-1].label == name:
        items[-1] = step
    elif any(item.label == name for item in items):
        raise DesktopError("示范目标被反复改变，请重新示范。")
    else:
        items.append(step)
    return current


def bind(steps, snap):
    """换窗口时从头核实同一安装和版本，运行期再检查本次目标身份。"""
    scope = capture(snap)
    if not snap.activity or snap.activity.blocks(snap.hwnd, snap.created):
        raise DesktopError("请先让出操作窗口，等待新的输入状态。")
    app = scope.software
    for step in steps:
        if (step.source != (app.provider, app.version, app.build) or step.label not in dict(scope.values)
                or worklist.StateGoal.locate(snap, step.label)[2].role != step.role):
            raise DesktopError("软件来源、版本或目标控件不匹配，请重新示范。")
    return scope


@dataclass(frozen=True)
class Bound:
    """只容许计划中的目标变为本轮要求的值，顺序由任务依赖控制。"""

    goal: worklist.StateGoal
    scope: Scope
    allowed: tuple

    @property
    def label(self):
        return self.goal.label

    def inspect(self, frame):
        """包括发出前和结果复查。接管后绝不向其它目标继续发出。"""
        diff = changes(self.scope, capture(frame.snapshot))
        wanted = dict(self.allowed)
        if any(k not in wanted or wanted[k] != v for k, v in diff.items()):
            raise DesktopError("同窗其他状态已变化，停止后续操作。")
        return self.goal.inspect(frame)


def goals(steps, frame, scope):
    """全部预检后才进入现有依赖、接管、单次派发及回读流程。"""
    goals = [worklist.StateGoal.create(frame, step.intent()) for step in steps]
    allowed = tuple((step.label, step.value) for step in steps)
    return worklist.Worklist([worklist.Step(Bound(goal, scope, allowed), tuple(range(i)))
                              for i, goal in enumerate(goals)])
