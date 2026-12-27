"""只消费用户选定的技能。每步走原操作调度、接管检查、提交许可与真实回执。"""

from dataclasses import dataclass
from threading import Event
from time import monotonic

from nowtime.application.ports.registry import resolve
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError


def current(owner):
    """仅在本次单窗授权中选择目标。独立工作端、原生工具和视觉专项不得借道。"""
    s = owner.session
    if (not s or not s.options.autonomous or s.options.native or s.options.visual_explore
            or not s.source or s.source.follow or s.source.peers or s.source.monitor or s.planner
            or s.stale or s.closed.is_set() or not owner.action_fence.released.is_set()):
        raise DesktopError("请单独共享已授权的专业窗口，使用实时协作或本机转写的自主操作。")
    frame = s.feed.latest(max_age=1.5)
    if (not frame or not frame.snapshot or not s.owns(frame.snapshot)
            or min(frame.created, frame.snapshot.created) <= max(s.after, owner.action_fence.finished_at)):
        raise DesktopError("请等待当前窗口的新观察。")
    return s.collaboration.scoped(frame.snapshot)


@dataclass
class Run:
    """同一流程保留原授权身份。前一步没有可验证的回执就不得开始下一步。"""

    skill: object
    cap: object
    started: float
    deadline: float
    index: int = 0
    plan: Plan | None = None
    wrote: bool = False
    expected: str = ""

    def validate(self, session, snap):
        """授权对象、用户活动、软件修订及单位变化均会让旧方案失效。"""
        observed = self.skill.match(snap)
        session.collaboration.guard_windows({(snap.hwnd, snap.pid)},
                                             self.plan.action_id if self.plan else None)
        if (observed.identity != self.cap.identity or session.skill_run is not self or session.closed.is_set()
                or (any(step.command in observed.writes for step in self.skill.steps)
                    and (not snap.activity or snap.activity.blocks(snap.hwnd, self.started)))):
            raise DesktopError("目标、控制权或软件授权有变化，已停止。")
        if self.expected and (not observed.output or observed.output[0] != self.expected
                              or observed.output[2] is not True):
            raise DesktopError("上一步的产物已变化或回执不符，后续操作已撤销。")
        if self.wrote:
            if observed.revision != self.cap.revision + 1:
                raise DesktopError("上一步后软件修订不符，请核对现场。")
        elif observed != self.cap:
            raise DesktopError("步骤之间软件对象有变化，未继续。")
        return observed

    def next_plan(self, session, snap):
        """以前一步结束后的采样构建一个新动作，不沿用控件或动作编号。"""
        if self.plan:
            raise DesktopError("已有进行中的步骤。")
        self.cap = self.validate(session, snap)
        self.wrote = False
        action = self.skill.steps[self.index].action
        self.plan = Plan(snap, action, resolve("actions").describe(snap, action),
                         direct=True, object_action=True)
        return self.plan

    def accept(self, item, result):
        """插件独立核实的只读结果可以不产生写入，写入必须另有受理回执。"""
        if (not self.plan or self.plan.action_id != item.action_id or result.action_id != item.action_id
                or item.action != self.plan.action):
            raise DesktopError("技能回执与当前步骤不符。")
        self.wrote = item.action["type"] in self.cap.writes
        if result.error or result.effect != "已满足" or (self.wrote and result.submission != "已受理"):
            raise DesktopError(result.error or "技能步骤尚未核实，已停止，未重发。")
        step = self.skill.steps[self.index]
        if self.wrote and step.command in getattr(step.plugin(), "produces", ()):
            self.expected = item.action_id
        self.index += 1
        self.plan = None
        return self.index == len(self.skill.steps)


def start(owner, skill, original, question):
    """用户审阅过的参数只对该次操作有效，确认前后核对同一软件状态。"""
    s = owner.session
    if owner.closing or owner.working or owner.pending or owner.busy or owner.near or owner.modal:
        raise DesktopError("当前任务尚未结束。")
    snap = current(owner)
    cap = skill.match(snap)
    if cap != original or skill.generic and snap.activity.blocks(snap.hwnd, original.since):
        raise DesktopError("预览后现场或输入状态已改变，请重新预演。")
    checklist = None
    if skill.display or skill.generic:
        from dataclasses import replace
        from nowtime.application.skills import controls, options
        frame = s.feed.latest(max_age=1.5)
        if not frame or not frame.snapshot or not s.owns(frame.snapshot) or frame.snapshot.created != snap.created:
            raise DesktopError("页面已变化，请重新审阅。")
        goals = controls.goals if skill.generic else options.goals
        checklist = goals(skill.steps, replace(frame, snapshot=snap, autonomous=True), cap)
    owner.cancel()
    owner.stop = Event()
    owner.question = question
    owner.busy, owner.text = True, ""
    s.begin(question)
    owner.panel.add("本次执行 · " + (skill.name or "草案") + "\n" + skill.description(), "hint")
    from nowtime.application.skills import review
    if checklist is not None:
        review.begin(owner, skill, checklist)
        owner.on_message(owner.generation, "proposal", checklist)
    else:
        s.skill_run = Run(skill, cap, snap.created, monotonic() + 3.5)
        review.begin(owner, skill, s.skill_run)
        advance(owner, monotonic())


def advance(owner, now):
    """只由主线程驱动，等待新的后置帧，绝不因超时重放步骤。"""
    s = owner.session
    run = s.skill_run
    if not run or run.plan or owner.working or owner.stop.is_set() or owner.modal or owner.near:
        return
    try:
        if now > run.deadline:
            raise DesktopError("未及时取得下一步所需的观察，已暂停。")
        frame = s.feed.latest(max_age=1.5)
        if (not frame or not frame.snapshot or min(frame.created, frame.snapshot.created)
                <= max(s.after, owner.action_fence.finished_at)):
            return
        plan = run.next_plan(s, current(owner))
        owner.on_message(owner.generation, "proposal", plan)
    except DesktopError as exc:
        owner.on_message(owner.generation, "error", str(exc))


def completed(owner, item, result):
    """主线程接收同一动作的回执，必要时请求下一份新观察。"""
    s = owner.session
    run = s.skill_run
    try:
        done = run.accept(item, result)
    except DesktopError as exc:
        owner.on_message(owner.generation, "error", str(exc))
        return
    owner.steps.append(item.summary)
    note = f"第 {run.index} 步 · " + (result.message or "已核实")
    if done:
        owner.on_message(owner.generation, "result", note + f"\n「{run.skill.name or '草案'}」共 {run.index} 步均已核实。")
        return
    owner.panel.add(note, "hint")
    owner.panel.virtual_cursor(None, "")
    s.after = monotonic()
    run.deadline = s.after + 3.5
    s.feed.refresh()
    owner.activity = "正在核对下一步…"
    owner.refresh()
