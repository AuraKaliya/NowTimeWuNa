"""日常协作中的逐步规划。使用正式指令、固定窗口组和当前服务，一轮一份授权。"""

from contextlib import contextmanager, nullcontext
from uuid import uuid4
from time import monotonic
import re

from nowtime.application.actions.daily_values import (
    NEVER as _NEVER, PRIVATE as _PRIVATE, QUOTE as _QUOTE, attachment, count_lines, document_done,
    document_values, ready, verify_answer, verify_text, verify_window,
)
from nowtime.application.actions.evidence import advice_only
from nowtime.application.actions import visual_goal
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.actions.workflow import Workflow
from nowtime.application.ports.actions import ActionResult
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import DesktopError, Takeover
from nowtime.core.profiles import LOCAL_VISION


_EXCLUDE = re.compile(r"演示|拖动|拖放|拖拽|按键|快捷键|朗读|后台分析|识别窗口文字|(?:打开|启动).{0,6}(?:程序|应用|软件)")


def requested(options, provider, words):
    """仅定稿发起。讲解、已有专用手势、仅本机和原生音视频沿用原入口。"""
    if (not getattr(options, "progressive", False) or provider in (None, LOCAL_VISION)
            or not options.autonomous or not options.operate or options.native
            or not options.source or not options.source.hwnd or options.source.follow):
        return False
    if getattr(options, "visual_explore", False):
        return bool(words.strip())
    intent = _QUOTE.sub("", words)
    if advice_only(words) or (_EXCLUDE.search(intent) and not (getattr(options, "canvas", False) and "画布" in intent)):
        return False
    if getattr(options, "canvas", False) and "画布" in intent:
        return True
    # 已启用逐步规划的普通窗口也可处理未见过的表达。专用单步和停止入口优先。
    return bool(intent.strip()) and intent.strip() not in ("取消", "停止", "暂停")


class Grant:
    """固定原话、共享范围、代次和输入归属。工作线程只能提交本轮在场的端口。"""

    def __init__(self, session, frame, words, stop):
        """只保留本轮的对象，关闭或改口使所有旧菜单立即失效。"""
        self.session, self.frame, self.words, self.stop = session, frame, words, stop
        self.options = session.options
        self.targets = tuple((w.hwnd, w.pid) for w in getattr(frame.snapshot, "clients", (frame.snapshot,)))
        self.ctx = None
        self.post = None
        self.ports = {}
        self.stats = []
        self.reserve_review = None
        self.deadline = None
        self.provider = self.visual_goal = None
        self.revision, self.reserved = None, ()
        collaboration = getattr(session, "collaboration", None)
        if collaboration is not None:
            state = collaboration.intent_state()
            if isinstance(state, tuple):
                self.revision, constraints = state
                self.reserved = tuple(c for c in constraints if c not in words
                                      and re.search(r"保留|保持|维持|不变|别动|不得更改|不要改变", c))

    def check_constraints(self):
        """没有把上轮限制与本轮对象一同绑定时，禁止用新目标默默覆盖旧要求。"""
        if self.reserved:
            raise DesktopError("本任务仍有需保留的条件，请在本条指令中一并说明。开始独立任务时可使用“新任务：”。")

    def interpret_desktop(self):
        """由普通单窗适配器按需请求授权，不向模型发送任何控件或图像。"""
        from nowtime.application.actions.control_intent import Intake

        if self.provider is None or len(self.targets) != 1 or self.visual_goal is not None:
            raise DesktopError("当前模式不支持普通单窗操作。")
        self.deadline = monotonic() + 54
        result = Intake(self).interpret(self.provider)
        if result.navigate or result.writes:
            self.check_constraints()
        self.check(self.frame)
        self.deadline = None
        return result

    def is_set(self):
        """与普通执行器共用取消信号。"""
        s = self.session
        return (self.stop.is_set() or self.deadline is not None and monotonic() >= self.deadline
                or self.revision is not None and self.revision != s.collaboration.revision
                or s.closed.is_set() or s.interrupted or s.last_user != self.words
                or self.options is not s.options or s.source != self.options.source)

    def wait(self, timeout):
        """阻塞期间也响应中断。"""
        return self.stop.wait(timeout) or self.is_set()

    def check_words(self, words):
        """只允许原始定稿。"""
        if self.is_set() or self.words != words or not self.options.progressive:
            raise DesktopError("任务已更改，旧计划停止。")

    def check(self, frame):
        """提交和模型请求前同时检查曾经接管又离开的情况。"""
        self.check_words(self.words)
        s = self.session
        latest = s.feed.latest(max_age=1.5)
        if (frame is not self.frame or not frame.autonomous or not s.owns(frame.snapshot)
                or not latest or not latest.snapshot or not s.owns(latest.snapshot)):
            raise DesktopError("共享窗口或画面已变化，已停止旧计划。")
        active = latest.snapshot.activity
        blocked = [t for t in self.targets if not active or not active.known
                   or active.blocks(t[0], frame.created)]
        if blocked:
            raise Takeover("检测到用户操作或输入归属不明，已让出窗口。", windows=blocked)
        s.collaboration.guard_windows(self.targets, self.ctx.action_id if self.ctx else None)

    def planning_choices(self, states, choices, trace):
        """未取得原话要求的全部来源前，不向模型提供尚未授权的目标写入。"""
        if "窗口" in states and {"写字板", "文件"} & states.keys():
            try:
                self._ready(states, trace)
            except ValueError:
                return [c for c in choices if c.app not in ("写字板", "文件")]
        return choices

    def _local_states(self, states):
        """分页摘要只供模型选步。同名、版本和跨窗口字段须用同次本地全量读数检查。"""
        view = states.get("窗口", {})
        if "覆盖" not in view:
            return states
        port = self.ports.get("窗口")
        if not hasattr(port, "local_evidence"):
            raise ValueError("缺少完整窗口读数")
        return {**states, "窗口": port.local_evidence(view)}

    def authorize(self, choice, value, states, trace):
        """软件层验证菜单，业务层独立核实跨应用来源、顺序和写许可。"""
        states = self._local_states(states)
        port = self.ports[choice.app]
        if choice.app in ("文件", "写字板"):
            self._ready(states, trace)
        if choice.app == "文件":
            port.authorize(choice.key, value, attachment(self.words, states))
        else:
            port.authorize(choice.key, value)
        if choice.app == "窗口" and port.is_write(choice.key):
            verify_window(self.words, states["窗口"])
        if choice.app == "写字板":
            verify_text(self.words, (value, choice.key), states, trace)
            if "文件" in self.ports and re.search(r"(?:复制|移动).+写字板", self.words):
                if self.ports["文件"].check_order(attachment(self.words, states)):
                    raise ValueError("应先完成文件操作")
        if choice.app == "文件" and "写字板" in self.ports and re.search(r"写字板.+(?:然后|接着|再把).*(?:复制|移动)", self.words):
            self._document_done(states, trace)

    def _ready(self, states, trace):
        """写入前按同一来源和指定访问顺序检查读数。"""
        ready(self.words, self._local_states(states), trace)

    def _document_done(self, states, trace):
        """有正文、选区或顺序未核实时禁止继续。"""
        document_done(self.words, states, trace)

    def answer(self, values, states, trace):
        """完成声明需要独立依据，未成功时保留已经执行的事实。"""
        if values is None:
            return
        for name in ("画布", "专业对象"):
            if name in self.ports:
                self.ports[name].verify_answer(values)
                return
        local = self._local_states(states)
        if "写字板" in self.ports:
            self._document_done(local, trace)
        if "文件" in self.ports and self.ports["文件"].check_order(attachment(self.words, local)):
            raise ValueError("文件尚未全部交付")
        if "窗口" in self.ports and not self.ports["窗口"].writes_verified():
            raise ValueError("仍有窗口操作未核实")
        initial = (not trace and set(self.ports) == {"窗口"}
                   and hasattr(self.ports["窗口"], "requested_writes_satisfied")
                   and self.ports["窗口"].requested_writes_satisfied() is True)
        if initial:
            verify_window(self.words, local["窗口"])
        shown = states
        if "覆盖" in states.get("窗口", {}):
            shown = {**states, "窗口": self.ports["窗口"].page_evidence(states["窗口"])}
        verify_answer(self.words, values, shown, trace, local=local, initial=initial)

    def checkpoint(self, index, stop, post):
        """只显示不含窗口内容的进展。"""
        if not self.is_set():
            message = f"已核对 {index} 步，正在检查下一步…"
            self.session.collaboration.note(message)
            post("status", message)

    @property
    def submission(self):
        """虚拟和系统输入共用当前步骤的提交记录。"""
        return self.ctx.submission if self.ctx else None

    def _foreground(self, choice, target):
        """只激活所选步骤对应的授权窗口。专用对象命令沿用宿主许可。"""
        if (getattr(self.options, "foreground_control", False) is not True
                or not getattr(self.ports[choice.app], "window_input", True)):
            return nullcontext()
        from nowtime.application.actions.dispatch import ForegroundStep

        return ForegroundStep(self.session, target, self).prepare(self.post)

    def before_write(self):
        """原生资源线程写入前再核对，丢弃已撤销的许可。"""
        if not self.ctx:
            raise DesktopError("当前没有可用的写入许可。")
        self.check(self.frame)
        if self.reserve_review:
            self.reserve_review()
        self.ctx.before_write()
        if getattr(self.options, "foreground_control", False) is True:
            self.session.control_submitted = True

    @contextmanager
    def execution(self, fence, choice, submitted):
        """实际执行退出后，用同一份回执更新任务与执行栅栏。"""
        session = self.session
        target = next(t for t in self.targets if t[0] == self.ports[choice.app].hwnd)
        uid = uuid4().hex
        ctx = ExecutionContext(uid, self.stop, None, collaboration=session.collaboration,
                               validate=lambda: self.check(self.frame))
        ctx.on_commit = submitted
        fence.start(uid)
        verified = False
        try:
            self.check(self.frame)
            session.collaboration.exploring(uid, target, "逐步操作 · " + choice.app)
            self.ctx = ctx
            with self._foreground(choice, target):
                self.check(self.frame)
                yield self
            if ctx.submission == "未发出":
                raise DesktopError("未取得实际提交依据。")
            verified = True
            self.stats.append(choice.app)
        finally:
            self.ctx = None
            effect = "未满足" if ctx.submission == "未发出" else "待核对"
            result = ctx.accepted(verified=True) if verified else ActionResult(uid, ctx.submission, effect)
            try:
                session.collaboration.finished(result)
            finally:
                fence.finish(result)


def first_step(session, provider, frame, words, stop, post, fence):
    """文字和语音定稿共用起步顺序。先重建本机候选，再按授权进入逐步探索。"""
    if stop.is_set() or session.closed.is_set():
        return True
    if getattr(session, "control_review", False) is True:
        # 接管前已有输入时，沿会话历史和最新现场验收，不把“继续”当成独立的逐步任务。
        return False
    plan = session.resolve_local(frame, words)
    if plan:
        if not stop.is_set() and not session.closed.is_set():
            post("proposal", plan)
        return True
    if frame.snapshot and frame.snapshot.capabilities and resolve("actions").objects.planner(frame.snapshot):
        return False
    if (getattr(session.options, "foreground_control", False) is True and session.options.progressive
            and any(resolve("observation").is_browser(w) for w in getattr(frame.snapshot, "clients", (frame.snapshot,)))):
        # 浏览器按常规前台提议逐步绑定，专用桌面规划器不接管浏览器窗口。
        return False
    return run(session, provider, frame, words, stop, post, fence)


def run(session, provider, frame, words, stop, post, fence, *, explain=None):
    """由标准文字或双工定稿进入，条件不符沿用已有模式。进入后绝不重放或绕行。"""
    if not requested(session.options, provider, words):
        return False
    if not frame.snapshot or not session.owns(frame.snapshot):
        raise DesktopError("无法核对所选窗口。")
    visual = getattr(session.options, "visual_explore", False)
    grant = Grant(session, frame, words, stop)
    if visual and visual_goal.clearing(words):
        if grant.is_set():
            raise DesktopError("本轮已停止。")
        cleared = resolve("clear_visual_experience")(frame.snapshot, lambda: not grant.is_set())
        post("result" if cleared else "error", "已清除当前软件的探索经验。" if cleared else "未能清除，请检查软件身份和经验文件。")
        return True
    if _PRIVATE.search(words) or not visual and _NEVER.search(_QUOTE.sub("", words)):
        raise DesktopError("这条指令包含敏感字段或限制条件，请确认后再分步操作。")
    grant.post = post
    grant.provider = provider
    grant.visual_goal = goal = None
    try:
        grant.check(frame)
        if visual:
            from nowtime.application.actions.visual_budget import ObservationBudget
            from nowtime.application.actions.visual_intent import Intake

            if not getattr(provider, "vision", False) or not frame.image:
                raise DesktopError("视觉探索需要有画面权限的视觉模型。")
            post("status", "正在核对目标和允许的操作…")
            grant.budget = ObservationBudget(grant)
            goal = Intake(grant).interpret(provider)
            if goal == "read" and explain is not None:
                grant.check(frame)
                explain()
                return True
            if not isinstance(goal, visual_goal.Goal):
                post("error", "还不能确定操作范围。请说明具体对象、希望达到的状态和需要保留的内容。没有执行操作。")
                return True
            if goal.navigation or goal.kind != "find":
                grant.check_constraints()
            grant.visual_goal = goal
            grant.check(frame)
        post("status", "正在识别窗口和可用操作…")
        grant.ports = resolve("exploration")(frame.snapshot, words, grant)
        engine_type = Workflow
        if "视觉" in grant.ports:
            from nowtime.application.actions.visual import VisualWorkflow
            if not goal or set(grant.ports) != {"视觉"}:
                raise DesktopError("视觉探索仅适用于本轮单个固定窗口。")
            engine_type = VisualWorkflow
        elif goal:
            raise DesktopError("该窗口有专用操作入口，无法用视觉探索代替。")
        engine = engine_type(grant, grant.ports, fence)
        engine.plan(session, provider, frame, words, stop, post)
    except Takeover as exc:
        if not stop.is_set() and not session.closed.is_set():
            session.collaboration.yield_window(None, exc.windows or grant.targets)
            if getattr(session.options, "foreground_control", False) is True:
                post("planning_takeover", session)
                return True
        raise Takeover("已让出窗口。请先核对现场，说“交还操作”后重新发令。",
                       windows=exc.windows or grant.targets) from exc
    except DesktopError as exc:
        if grant.deadline and monotonic() >= grant.deadline and not stop.is_set():
            raise DesktopError("本轮超时，请先核对已经发出的操作。") from exc
        raise
    finally:
        grant.reserve_review = None
        if "视觉" in grant.ports:
            grant.ports["视觉"].close()
        if not grant.is_set():
            session.collaboration.note(f"已核对 {len(grant.stats)} 步")
    return True
