"""按业务对象协调一组已授权的目标。调度和输入仍经过原有单步入口。"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from time import monotonic
from typing import Protocol

from nowtime.application.ports.actions import ObjectTarget

from nowtime.application.ports.registry import resolve
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError, Frame, _control


@dataclass(frozen=True)
class Assessment:
    """插件只读回查的结论。满足、可写和受阻是不同状态。"""

    satisfied: bool = False
    plan: Plan | None = None
    reason: str = ""
    waiting: bool = False
    occupied: bool = False


class Goal(Protocol):
    """目标身份留在负责的业务模块，公共层只处理依赖和核对结果。"""

    label: str

    def inspect(self, frame: Frame) -> Assessment: ...


@dataclass(frozen=True)
class Checkbox:
    """使用窗口与控件的稳定身份，绝不把旧帧序号当成目标。"""

    label: str
    identity: tuple
    checked: bool
    since: float
    original: bool | None = None

    @staticmethod
    def locate(snap, label):
        """要求全范围唯一，并在所属的窗口中复查普通显示选项白名单。"""
        ids = [i for i, node in enumerate(snap.controls, 1) if node.role == 50002 and node.name == label]
        if len(ids) != 1:
            raise DesktopError("勾选目标缺失或重名，请明确指出每一个显示选项。")
        action = {"type": "click", "id": ids[0]}
        win, local = resolve("displays").bind(snap, action)
        node = _control(win, local)
        if not resolve("observation").auto_allowed(win, local) or type(node.checked) is not bool:
            raise DesktopError("只能批量操作状态可核实的普通显示选项。")
        return (win.hwnd, win.pid, win.title, node.runtime_id), node.checked, action

    def inspect(self, frame):
        """用户在操作期间暂缓判断，离开后仅查效果，不自动重写。"""
        snap = frame.snapshot
        identity, checked, action = self.locate(snap, self.label)
        if identity != self.identity:
            return Assessment(reason="目标身份改变")
        activity = snap.activity
        if not activity or not activity.known:
            return Assessment(reason="等待输入状态稳定", waiting=True)
        if any(hwnd == identity[0] for hwnd, _ in activity.occupied):
            return Assessment(reason="让出窗口", occupied=True)
        if checked == self.checked:
            return Assessment(satisfied=True)
        if activity.blocks(identity[0], self.since):
            return Assessment(reason="已让出，等待新要求")
        return Assessment(plan=Plan(snap, action, resolve("actions").describe(snap, action)))


@dataclass(frozen=True)
class StateGoal:
    """可从授权观察独立回读的目标。窗口可移动，身份和原始值不能偷偷改变。"""

    label: str
    identity: tuple
    kind: str
    field: str
    original: object
    wanted: object
    since: float
    require_coverage: bool = False

    @staticmethod
    def locate(snapshot, label):
        """每次用新帧重新定位，组合窗口始终核对局部身份。"""
        from nowtime.application.actions.targets import locate

        index = locate(snapshot, label)
        win, local = resolve("displays").bind(snapshot, {"type": "click", "id": index})
        node = _control(win, local)
        return index, (win.hwnd, win.pid, win.title, node.role, node.runtime_id), node

    @classmethod
    def create(cls, frame, intent):
        """先对整组核实可观察属性，拒绝把点击、提交、输入当作可回读状态。"""
        label, kind = intent["target"], intent["type"]
        spec = {"expand": ("expanded", True), "collapse": ("expanded", False),
                "select": ("selected", True), "add_selection": ("selected", True),
                "remove_selection": ("selected", False), "set_range": ("range_value", intent.get("value")),
                "set_checked": ("checked", intent.get("checked"))}
        if kind not in spec:
            raise DesktopError("组合操作只支持可以读回结果的状态设置。")
        field, wanted = spec[kind]
        index, identity, node = cls.locate(frame.snapshot, label)
        if kind == "set_checked":
            Checkbox.locate(frame.snapshot, label)
        goal = cls(label, identity, kind, field, getattr(node, field), wanted, frame.created)
        goal.plan(frame.snapshot, index)
        return goal

    def plan(self, snap, index):
        """只按当前编号构造同一语义动作。"""
        action = {"type": self.kind, "id": index}
        if self.kind == "set_range":
            action["value"] = self.wanted
        elif self.kind == "set_checked":
            action["checked"] = self.wanted
        return Plan(snap, action, resolve("actions").describe(snap, action))

    def inspect(self, frame):
        """检测到用户接管后仅核实目标是否满足，不再改回用户编辑的值。"""
        if self.require_coverage and not _covered(frame.snapshot):
            return Assessment(reason="可见控件摘要不完整", waiting=True)
        index, identity, node = self.locate(frame.snapshot, self.label)
        if identity != self.identity:
            return Assessment(reason="控件身份改变")
        activity = frame.snapshot.activity
        if not activity or not activity.known:
            return Assessment(reason="等待输入状态稳定", waiting=True)
        if any(hwnd == identity[0] for hwnd, _ in activity.occupied):
            return Assessment(reason="让出窗口", occupied=True)
        value = getattr(node, self.field)
        if value == self.wanted:
            return Assessment(satisfied=True)
        if value != self.original or activity.blocks(identity[0], self.since):
            return Assessment(reason="已让出，保留当前状态")
        return Assessment(plan=self.plan(frame.snapshot, index))


def _covered(snap):
    """仅按已检查完整可见树的窗口按名组合，摘要内唯一不能代表整个窗口。"""
    return all(win.coverage == "可见范围" for win in getattr(snap, "clients", (snap,)))


def catalog(frame):
    """模型仅在可核验的自主操作现场使用目标协议。普通状态目标沿用现有读回契约。"""
    if not frame or not frame.autonomous or not frame.snapshot:
        return None
    snap = frame.snapshot
    if snap.capabilities and (found := resolve("actions").objects.planner(snap)):
        return found
    if (not snap.capabilities and snap.activity and snap.activity.known and not snap.activity.occupied
            and _covered(snap)):
        from nowtime.application.actions.targets import observed

        fields = observed(snap)
        names = {snap.controls[index-1].name for key, ids in fields.items()
                 if key in ("set_checked", "expand", "collapse", "select", "set_range") for index in ids}
        names.discard("")
        if len(names) >= 2:
            return "controls", None
    return None


def guidance(frame, combined):
    """目标关系由公共层解释，业务特征及现场参数仅取自匹配的提供者。"""
    found = catalog(frame)
    if not found:
        return "", None
    provider, cap = found
    if provider == "controls":
        description, facts = (
            '仅用于已明确要求的多个状态。feature 用 {"type":"set_checked","target":"完整唯一名称","checked":true}，'
            '也可使用 expand、collapse 或 select 去掉 checked，或 set_range 将 checked 换为数值 value。不可包含点击或输入。', None)
    else:
        description, facts = provider.guide(cap)
        if frame.image:
            description += "当用户需要核对造型或外观时，可在 goals 对象的 items 同级添加 review 布尔值 true，完成后只读检查当前画面一次。"
    where = "仅 relation 为 update 时把下述对象放入 next。" if combined else "直接返回下述单个 JSON 对象。"
    return ("\n一次提议可独立验收的目标清单。" + where +
            '外层格式 {"type":"goals","items":[]}。items 必须填入实际目标，每一项恰有 id 字符串、requires 字符串数组和 feature 对象三个字段。'
            '按实际需要给1到4项，'
            "每个 id 唯一，requires 只引用同批较早目标的 id。禁止脚本、额外字段和预先宣称完成。" + description), facts


@dataclass(frozen=True)
class ObjectGoal:
    """只通过已登记的专用能力求出一个动作，保留原窗口、授权实例及单位。"""

    label: str
    binding: tuple
    since: float
    target: ObjectTarget

    @staticmethod
    def scope(snap, cap):
        """版本号是宿主版本，修订号可随每步更新，由单步绑定再核对。"""
        return snap.hwnd, snap.pid, cap.provider, cap.identity, cap.version, cap.unit_scale

    def inspect(self, frame):
        """当前效果必须来自同一个插件实例。未知状态不发命令。"""
        snap = frame.snapshot
        if not snap.activity or not snap.activity.known:
            return Assessment(reason="等待输入状态稳定", waiting=True)
        if snap.activity.occupied:
            return Assessment(reason="让出窗口", occupied=True)
        found = resolve("actions").objects.planner(snap)
        if not found or self.scope(snap, found[1]) != self.binding:
            return Assessment(reason="原软件授权或部件已变化")
        plugin, cap = found
        satisfied, action = self.target.assess(cap)
        if satisfied:
            return Assessment(satisfied=True)
        if not action:
            return Assessment(reason="等待前置结果", waiting=True)
        if snap.activity.blocks(snap.hwnd, self.since):
            return Assessment(reason="已让出，保留当前状态")
        if action.get("type") != plugin.COMMAND:
            raise DesktopError("目标不属于当前能力。")
        plan = Plan(snap, action, resolve("actions").describe(snap, action), direct=True, object_action=True)
        return Assessment(plan=plan)


def _control_targets(frame, items):
    """模型只能建议有当前身份和可回读值的普通控件，写入范围仍由原处理器检查。"""
    result = []
    for _, _, feature in items:
        kind = feature.get("type")
        extra = {"set_range": "value", "set_checked": "checked", "expand": "", "collapse": "", "select": ""}
        if (not isinstance(kind, str) or kind not in extra or not isinstance(feature.get("target"), str)
                or set(feature) != {"type", "target"} | ({extra[kind]} if extra[kind] else set())
                or kind == "set_checked" and type(feature["checked"]) is not bool
                or kind == "set_range" and (type(feature["value"]) not in (float, int)
                                             or not -1e100 <= feature["value"] <= 1e100)):
            raise DesktopError("只能给出可核对的控件状态。")
        goal = StateGoal.create(frame, feature)
        if (goal.original is None or not goal.identity[-1]
                or any(prev.identity == goal.identity for prev in result)):
            raise DesktopError("目标状态不明或重复。")
        result.append(replace(goal, require_coverage=True))
    return result


def from_model(frame, action):
    """先检查整组字段、数量、前向依赖和可行性，禁止执行可疑清单的有效前缀。"""
    found = catalog(frame)
    values = action.get("items")
    if (not found or set(action)-{"review"} != {"type", "items"} or action["type"] != "goals"
            or "review" in action and (type(action["review"]) is not bool or not frame.image or found[1] is None)
            or not isinstance(values, list) or not 1 <= len(values) <= 4):
        raise DesktopError("未授权目标清单或数量无效。")
    provider, cap = found
    items, indexes, dependencies = [], {}, []
    for entry in values:
        if not isinstance(entry, dict) or set(entry) != {"id", "requires", "feature"}:
            raise DesktopError("目标字段无效。")
        name, refs, feature = entry["id"], entry["requires"], entry["feature"]
        if (not isinstance(name, str) or not name.strip() or len(name) > 32 or name in indexes
                or not isinstance(refs, list) or any(not isinstance(r, str) or r not in indexes for r in refs)
                or len(set(refs)) != len(refs) or not isinstance(feature, dict)):
            raise DesktopError("目标重复、依赖无效或特征不完整。")
        dependencies.append(tuple(indexes[r] for r in refs))
        indexes[name] = len(items)
        items.append((name, tuple(refs), feature))
    if provider == "controls":
        if len(items) < 2:
            raise DesktopError("单项控件请走原有单步提议。")
        goals = _control_targets(frame, items)
    else:
        scope = ObjectGoal.scope(frame.snapshot, cap)
        goals = [ObjectGoal(target.label, scope, frame.created, target)
                 for target in provider.compile_targets(cap, items)]
    if len(goals) != len(items):
        raise DesktopError("目标清单不完整。")
    task = Worklist(Step(g, refs) for g, refs in zip(goals, dependencies))
    task.check_appearance = action.get("review", False)
    return task


@dataclass
class Step:
    """一次任务中的单个目标，已让出、已提交与已满足都不能再次提交。"""

    goal: Goal
    requires: tuple[int, ...] = ()
    issued: bool = False
    verified_once: bool = False
    retired: bool = False
    satisfied: bool = False
    reason: str = ""
    changed_after_verification: bool = False
    taken: bool = False

    def observe(self, result):
        """曾经满足和当前满足分开记录。未知、占用或换对象不能当作已确认的状态变化。"""
        self.satisfied = result.satisfied
        self.changed_after_verification = self.verified_once and not result.satisfied and result.plan is not None
        self.verified_once |= self.satisfied


class Worklist:
    """只在会话主线程推进，每个目标最多发出一次。"""

    def __init__(self, steps):
        """预先验证依赖，不接受向后的引用和循环。"""
        self.steps = tuple(steps)
        if not 1 <= len(self.steps) <= 12 or any(
            any(type(j) is not int or not 0 <= j < i for j in step.requires) for i, step in enumerate(self.steps)
        ):
            raise DesktopError("任务数量或依赖无效。")
        for step in self.steps:
            # 前置目标本身已满足也不能遮住更早的依赖失效。
            step.requires = tuple(sorted(set(step.requires).union(*(self.steps[i].requires for i in step.requires))))
        self.current = None
        self.plan = None
        self.after = 0.0
        self.version = -1
        self.waiting_for_user = False
        self.detail = ""
        self.check_appearance = False

    @property
    def complete(self):
        """按最后一次现场核对判断整组目标。"""
        return all(step.satisfied for step in self.steps)

    def submitted(self, *, verified=False):
        """有可能已发出就只能查结果。"""
        self.current.issued = True
        self.current.verified_once = verified
        self.current.reason = "待核对"
        self.current = self.plan = None

    def yield_current(self):
        """本步在预告之后失去条件，只保留查询权。"""
        self.current.retired = True
        self.current.reason = "让出目标"
        self.current = self.plan = None

    def validate(self, session, item):
        """预告后和提交前分别确认原对象及所有前置结果，不在工作线程改动任务。"""
        frame = session.feed.latest(max_age=1.5)
        step = self.current
        if (session.worklist is not self or not step or not self.plan or item.action_id != self.plan.action_id
                or not frame or frame.version < self.version or not frame.snapshot
                or session.closed.is_set() or not session.owns(frame.snapshot)):
            raise DesktopError("当前任务或授权现场已改变。")
        frame = replace(frame, autonomous=True)
        for index in step.requires:
            if not self.steps[index].goal.inspect(frame).satisfied:
                raise DesktopError("前置结果已改变，后续操作已暂停。")
        current = step.goal.inspect(frame)
        if current.plan is None or current.plan.action != item.action:
            raise DesktopError("目标已被接管、满足或改变，请重新核对。")

    def choose(self, frame):
        """操作后核实所有依赖。已交还的目标只允许只读更新。"""
        if (self.current is not None or not frame.autonomous or not frame.snapshot
                or frame.version <= self.version or frame.created <= self.after):
            return None
        self.version = frame.version
        self.current = self.plan = None
        self.waiting_for_user = False
        resolved = set()
        for index, step in enumerate(self.steps):
            # 只在同一帧重新核实的用户前置成果上继续。保留每个后续目标原身份及原值。
            goal = step.goal
            deps = [self.steps[i] for i in step.requires]
            if (isinstance(goal, (Checkbox, StateGoal)) and not step.issued and not step.retired
                    and all(s.satisfied for s in deps) and any(
                        i in resolved and isinstance(self.steps[i].goal, (Checkbox, StateGoal))
                        and self.steps[i].goal.identity[:2] == goal.identity[:2] for i in step.requires)):
                step.goal = replace(goal, since=frame.created)
            try:
                result = step.goal.inspect(frame)
            except DesktopError:
                result = Assessment(reason="待重新定位")
            if step.satisfied:
                step.retired = True
            previously_verified = step.verified_once
            step.observe(result)
            step.reason = result.reason
            if result.satisfied:
                # 接管和完成也可能同时落在两次观察之间。仅同一授权窗口中原本未满足的前置项可解锁。
                was_missing = ((isinstance(goal, StateGoal) and goal.original != goal.wanted)
                               or (isinstance(goal, Checkbox) and goal.original is not None
                                   and goal.original != goal.checked))
                if (was_missing and not previously_verified and not step.issued and
                        (step.taken or frame.snapshot.activity.blocks(goal.identity[0], goal.since))):
                    resolved.add(index)
                step.taken = False
                continue
            if result.occupied:
                if any(s.taken and not s.satisfied for s in deps) and not step.issued and not step.retired:
                    step.reason = "等待前置结果"
                    continue
                step.taken = True
                if not step.issued and any(index in later.requires and not later.retired and not later.issued
                                           for later in self.steps):
                    self.waiting_for_user = True
            if result.reason:
                if not result.waiting:
                    step.retired = True
            elif step.changed_after_verification:
                # 回执或同一目标的新帧曾确认达成。后来变回可操作状态时保留现场。
                step.retired = True
                step.reason = "核实后状态改变，已让出"
            elif step.issued:
                step.reason = "已提交，效果待核对"
            elif step.retired:
                step.reason = "已让出，等待新要求"
            elif any(not self.steps[j].satisfied for j in step.requires):
                step.reason = "等待前置结果"
            elif self.current is None and result.plan is not None:
                self.current, self.plan = step, result.plan
        if self.complete and isinstance(self.steps[-1].goal, ObjectGoal):
            planner, cap = resolve("actions").objects.planner(frame.snapshot)
            self.detail = planner.summary(cap)
        return self.plan

    def status(self):
        """用户可见进度只使用已经核实的结果。"""
        count = sum(s.satisfied for s in self.steps)
        left = "，".join(f"「{s.goal.label}」{s.reason}" for s in self.steps if not s.satisfied and s.reason)
        return f"已核实 {count}/{len(self.steps)} 项" + ("。" + left if left else "。") + self.detail

    def review(self, frame):
        """等待较久时归还交互权，此后只能更新结果，不能恢复旧动作。"""
        if frame.version > self.version and frame.created > self.after:
            self.version = frame.version
            for step in self.steps:
                try:
                    result = step.goal.inspect(frame)
                except DesktopError:
                    result = Assessment(reason="目标已改变")
                step.observe(result)
                step.reason = "" if result.satisfied else (result.reason or "保留当前状态")
        return self.status()


def checklist(frame, text):
    """仅对定稿中明确区分独立、顺序的显示选项命令建立目标。"""
    if not frame or not frame.autonomous or not frame.snapshot or len(text) > 320:
        return None
    hit = re.fullmatch(r"(?:请)?(?:帮我)?(分别|依次)(取消勾选|勾选)([^？?。！!，,\n]+)[。！!]?", text.strip())
    if not hit or "、" not in hit[3] or any(
            re.match(r"(?:展开|折叠|选中|追加选择|取消选择|勾选|取消勾选|把|将)", part.strip())
            for part in hit[3].split("、")[1:]):
        return mixed(frame, text)
    labels = [name.strip() for name in hit[3].split("、")]
    if not all(labels) or len(set(labels)) != len(labels) or len(labels) > 12:
        raise DesktopError("请列出不重复的显示选项，一轮最多十二项。")
    steps = []
    for i, name in enumerate(labels):
        identity, original, _ = Checkbox.locate(frame.snapshot, name)
        goal = Checkbox(name, identity, hit[2] == "勾选", frame.created, original)
        steps.append(Step(goal, tuple(range(i)) if hit[1] == "依次" else ()))
    return Worklist(steps)


def mixed(frame, text):
    """只有明确列出各项目标及关系的请求才形成多步计划。"""
    from nowtime.application.actions.targets import instruction

    match = re.fullmatch(r"(?:请)?(?:帮我)?(依次|分别)(.+?)[。！!]?", text.strip())
    if not match or re.search(r"不要|别|如何|怎么|是否|[?？]|吗[。！!]?$", match[2]):
        return None
    parts = re.split(r"、|，|,|然后", match[2])
    if len(parts) < 2:
        return None
    items = [instruction(part) for part in parts]
    if not any(items):
        return None
    if not all(items) or len(parts) > 12 or len({item["target"] for item in items}) != len(parts):
        raise DesktopError("请为每个不同控件单独列出目标状态，最多十二项。")
    goals = [StateGoal.create(frame, item) for item in items]
    return Worklist(Step(goal, tuple(range(i)) if match[1] == "依次" else ()) for i, goal in enumerate(goals))


def advance(owner, frame, now):
    """只由会话主线程推进，从预告到读回始终共用原代次和停止标志。"""
    session = owner.session
    task = session.worklist if session else None
    if not task or not frame or not frame.snapshot or owner.stop.is_set() or owner.near or owner.modal:
        return
    if (owner.pending or owner.working or not owner.action_fence.released.is_set()
            or session.closed.is_set() or not session.owns(frame.snapshot)):
        return
    if frame.created <= max(task.after, owner.action_fence.finished_at, session.after):
        return
    if task.version >= frame.version:
        return
    session.collaboration.observe(frame.snapshot)
    item = task.choose(replace(frame, autonomous=True))
    status = task.status()
    session.collaboration.note(status)
    if item:
        owner.on_message(owner.generation, "proposal", item)
        return
    if task.complete or (task.after and now - task.after > 3.5 and not task.waiting_for_user):
        session.worklist = None
        if task.complete and task.check_appearance:
            if frame.image:
                owner.on_message(owner.generation, "review_appearance", (frame, status))
                return
            status += "缺少可用画面，外观未核实。"
        owner.on_message(owner.generation, "result", status)
        if not task.complete and owner.session is session and not session.closed.is_set():
            session.review = task
        return
    if not task.after:
        task.after = now
    owner.activity = "核对中…"
    owner.panel.virtual_cursor(None, status)


def after_step(owner, *, submitted, verified=False):
    """停止重复提交，留给下一次新采样核对。"""
    task = owner.session.worklist
    if submitted:
        task.submitted(verified=verified)
    else:
        task.yield_current()
    task.after = monotonic()
    owner.session.after = task.after
    owner.session.collaboration.note(task.status())
    owner.panel.virtual_cursor(None, task.status())
    owner.panel.show_pointer(None)
    owner.session.feed.refresh()
    owner.refresh()
