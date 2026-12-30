"""Local frame selection and per-share memory. No model runs on the capture thread."""

from __future__ import annotations

import re
from uuid import uuid4
from dataclasses import dataclass, field, replace
from threading import Event, Lock
from nowtime.application.actions.execution import ActionFence
from nowtime.application.collaboration import Collaboration
from nowtime.application.ports.registry import resolve
from nowtime.application.ports.actions import ActionRequest
from time import monotonic, time_ns
from typing import TYPE_CHECKING

from nowtime.core import observation as watch
from nowtime.application.ports.observation import open_feed

if TYPE_CHECKING:
    from typing import Any as Engine
    from nowtime.core.profiles import Provider
    from nowtime.core.actions import Plan


def command(text, *, task=False):
    # Only whole utterances are local commands. “停一下，改成蓝色” is a correction.
    key = re.sub(r"[\s，,！!。\.？?]", "", text.casefold())
    if key in {"取消", "取消操作", "停止", "停止操作", "不要继续了", "停下后面的都取消",
               "结束任务", "取消任务", "结束本次任务", "stop", "cancel"}:
        return "end" if task else "hold"
    if key in {
        "结束共享",
        "停止共享",
        "结束实时协作",
        "停止观察",
        "关闭共享",
        "结束会话",
        "stopsharing",
    }:
        return "end"
    if key in {
        "停",
        "停下",
        "停一下",
        "等一下",
        "先停",
        "别说了",
        "先别说了",
        "请停一下",
        "先别动",
        "暂停",
        "暂暂停",
        "停停",
        "停停停",
        "别动",
        "暂停操作",
        "先别动这个我来改",
        "我来接管",
        "pause",
    }:
        return "hold"
    return "direct"


@dataclass(frozen=True)
class Options:
    source: watch.Source | None
    operate: bool = False
    auto: bool = False
    mic: bool = False
    alerts: bool = False
    topic: str = field(default="", repr=False)
    native: Engine | None = None
    local_only: bool = False
    early: bool = False
    autonomous: bool = False
    # 本轮模型与是否开麦各自独立。未指定时沿用当前配置，仅本机则禁止模型请求。
    provider: Provider | None = None
    ocr: bool = False
    progressive: bool = False
    canvas: bool = False
    visual_explore: bool = False
    visual_memory: bool = False
    visual_gestures: tuple[str, ...] = ()
    once: bool = False
    # 只有本次明确选择「控制」才可让前台助手使用系统输入。
    foreground_control: bool = False

    @property
    def duplex(self):
        """按所需能力装配语音与工具通道，无额外的会话模式开关。"""
        from nowtime.core.profiles import LOCAL_VISION

        return not self.once and bool(self.local_only or self.provider == LOCAL_VISION or self.early or self.ocr
                    or self.mic and self.provider and not (self.canvas or self.visual_explore))

    @property
    def mode(self):
        if self.autonomous:
            return "自主操作"
        if self.auto:
            return "连续导航"
        return "逐步确认" if self.operate else "只读"

    def __post_init__(self):
        from nowtime.core.profiles import LOCAL_VISION

        if type(self.foreground_control) is not bool or self.foreground_control and not self.operate:
            raise ValueError("前台控制需要明确授权操作。")
        if type(self.once) is not bool:
            raise ValueError("请明确共享期限。")
        if self.once and (not self.source or self.source.follow or self.source.peers
                          or self.native or self.alerts or self.early or self.ocr
                          or self.local_only or self.provider == LOCAL_VISION or self.progressive):
            raise ValueError("任务到期自动结束需要固定范围和按需请求的对话模型。")
        if (type(self.visual_gestures) is not tuple or any(g not in ("click", "scroll", "drag")
                                                             for g in self.visual_gestures)
                or self.visual_gestures and not self.visual_explore):
            raise ValueError("请单独确认此窗口的定向手势。")
        if self.visual_memory and not self.visual_explore:
            raise ValueError("软件经验需要本轮明确启用视觉探索。")
        if self.visual_explore and (not self.progressive or not self.operate or not self.autonomous
                                    or not self.source or not self.source.vision or not self.source.hwnd
                                    or self.source.follow or self.source.peers or self.canvas or self.duplex or self.native):
            raise ValueError("视觉探索需要单个固定窗口、共享画面和自主逐步规划。")
        if self.canvas and (not self.progressive or not self.operate or not self.source or self.source.peers
                            or self.source.vision or self.duplex):
            raise ValueError("本机画布操作需要单个固定窗口、文字规划和独立授权。")
        if self.progressive:
            if (not self.autonomous or not self.source or not self.source.hwnd or self.source.follow
                    or self.native or self.local_only or self.provider == LOCAL_VISION):
                raise ValueError("逐步规划需要使用对话模型、固定窗口和自主操作权限。")
        if type(self.local_only) is not bool or self.local_only and self.provider is not None:
            raise ValueError("仅本机不能同时指定模型。")
        if self.native and (self.duplex or self.provider is not None):
            raise ValueError("此协作方式不能附加其它模型或输入通道。")
        if self.source is None and (not self.mic or self.operate or self.alerts or self.native
                                    or not (self.local_only or self.provider)):
            raise ValueError("请选择共享范围，或只开启麦克风。")
        if self.alerts and (self.local_only or self.provider == LOCAL_VISION):
            raise ValueError("本机处理暂不支持自动提醒。")
        if self.early and (not self.mic or not self.provider or self.operate):
            raise ValueError("提前分析需要只读、麦克风和可用的模型。")
        if self.ocr and not (self.source and self.source.vision and (self.provider or self.local_only)):
            raise ValueError("本机识字需要授权画面。")
        if self.provider and self.source and self.source.vision and not self.provider.vision:
            raise ValueError("请切换为控件文字共享或选择视觉模型。")
        if self.native and (not self.source.vision or not self.mic or self.alerts):
            raise ValueError("原生音视频需要同时共享画面和麦克风。")
        if self.source and self.source.monitor and self.operate != self.source.interactive:
            raise ValueError("请在选择屏幕时明确开启操作权限。")
        if self.source and self.source.peers and not self.autonomous:
            raise ValueError("请仅在自主操作模式选择协作窗口。")
        if self.autonomous and (not self.operate or self.auto):
            raise ValueError("请只选择一种操作模式。")
        if self.auto and not self.operate:
            raise ValueError("连续导航需要选择一个操作窗口。")


@dataclass
class TaskGrant:
    """一个目标的授权期限。原话、步骤和回执仍由会话及任务记录持有。"""

    phase: str = "等待任务"
    attempts: int = 0
    read_only: bool = False
    question: str = field(default="", repr=False)

    @property
    def active(self):
        """已接纳为原目标，可以按原权限提出操作。"""
        return self.phase == "执行中"

    @property
    def deciding(self):
        """正式补充允许读取原来源，尚未取得执行权。"""
        return self.phase == "核对补充"

    @property
    def observing(self):
        """首轮执行与定稿后的联合决策共用一次观察路径。"""
        return self.active or self.deciding

    @property
    def waiting(self):
        """等待期间可接纳正式输入，不能获取新画面。"""
        return self.phase in {"等待补充", "等待改口", "已暂停"}

    @property
    def paused(self):
        """明确要求停下时，补齐信息也不能解除暂停。"""
        return self.phase == "已暂停"


class Session:
    """One explicit scope. Closing it invalidates all notices, frames and context."""

    interval = 10.0

    def __init__(self, options, notify, factory=None):
        self.session_id = uuid4().hex
        self.control_paused = False
        self.control_submitted = self.control_review = False
        self.interrupted_goal = ""
        self.input_pending = False
        from nowtime.application.skills.library import History
        self.skill_history = History()
        self.reviewing = False
        self.lesson = None
        self.skill_run = None
        self.skill_trial = None
        self.collaboration = Collaboration()
        self.routines = ()
        self.candidate = None
        self.worklist = None
        self.review = None
        self.options = options
        self.source = options.source
        self.notify = notify
        self.closed = Event()
        self._arrival = Event()
        self._signal_lock = Lock()
        self._signal_pending = False
        self._notify_frames = False
        self.goal = TaskGrant() if options.once else None
        self._factory = factory or open_feed
        self._retired = None
        self.feed = self._factory(self.source, self.receive) if self.source and not self.goal else None
        self.dialogue = []
        self.visual_previous = self.visual_verified = self.visual_owner = self.visual_mark = None
        self.latest_version = 0
        self.changed_at = 0.0
        self.sent_change = 0
        self.last_change = None
        self.baseline = None
        self.authorized_at = time_ns()
        self.started = monotonic()
        self.earliest = self.started + 1
        self.alerts = options.alerts
        self.notice_stop = None
        self.in_flight = None
        self.last_note = ""
        self.sent = 0
        self.interrupted = False
        self.last_user = ""
        self.after = 0.0
        self.sampled = self.started
        self.stale = False
        self.continuity = 0
        self.deferred = None

    def start(self, *, notify_frames=False):
        """界面订阅就绪信号。无界面的调用方可只等待任务所需的新观察。"""
        self._notify_frames = notify_frames
        if self.feed:
            if self.options.foreground_control and hasattr(self.feed, "enable_control"):
                self.feed.enable_control()
            if self.options.autonomous and hasattr(self.feed, "inspect_objects"):
                self.feed.inspect_objects(resolve("actions").objects.observe)
            self.feed.start()

    @property
    def observer_ready(self):
        """新的自主观察只能在旧设备实际退出后启动。"""
        return not self._retired or self._retired.wait_closed(0)

    @property
    def observer(self):
        """退出时仍需回收等待补充前停用的观察线程。"""
        return self.feed or self._retired

    def _watch_task(self):
        """前台控制需要在切窗后重新取帧，自主操作还需监测接管。仅在用户提交后启动，等待澄清期间不取帧。"""

        def receive(kind, value):
            # 队列中可能仍有上一轮的失败通知，交付时再次核对采集实例。
            if self.feed is feed:
                if kind == "error":
                    self.notify(self, "task_feed_error", (feed, str(value)))
                else:
                    self.receive(kind, value)

        feed = self.feed = self._factory(self.source, receive)
        self.latest_version = 0
        self.sampled = monotonic()
        self.stale = False
        self.start(notify_frames=self._notify_frames)

    def _wait_for_user(self, phase):
        """撤销在途提议和观察，保留目标以及核对过的回执。"""
        if not self.goal or not self.goal.observing:
            return
        self.goal.phase = phase
        self.after = monotonic()
        self.deferred = None
        if self.feed:
            self._retired, self.feed = self.feed, None
            self._retired.close()
            self.stale = False
            self._forget_view()
        self._arrival.set()

    def clarify(self, question, steps):
        """有明确的追问才转入等待，模型无权启动下一轮。"""
        if not self.goal or not self.goal.active or not self.last_user:
            raise watch.DesktopError("没有可继续的目标。")
        self.complete(question, steps)
        self.goal.question = question
        self._wait_for_user("等待补充")

    def receive(self, kind, value):
        """采样线程只唤醒等待者，最多挂一个空通知，图像由接收方按当前授权重取。"""
        if self.closed.is_set():
            return
        if kind == "error":
            self.notify(self, "error", str(value))
        elif kind in ("frame", "gap"):
            self._arrival.set()
            with self._signal_lock:
                if not self._notify_frames or self._signal_pending:
                    return
                self._signal_pending = True
            self.notify(self, "sample", None)

    def consume_signal(self):
        """先解除合并再读取现场，采样线程此后产生的新帧仍能唤醒下一轮。"""
        with self._signal_lock:
            self._signal_pending = False

    def close(self):
        self.closed.set()
        if self.goal:
            self.goal.phase = "已结束"
            self.goal.question = ""
        self._arrival.set()
        self.lesson = None
        self.skill_history.clear()
        self.skill_run = None
        self.skill_trial = None
        self.collaboration.close()
        self.routines = ()
        self.candidate = None
        self.worklist = None
        self.review = None
        self.deferred = None
        self.stop_notice()
        if self.feed:
            self.feed.close()
        self.dialogue.clear()
        self.visual_previous = self.visual_verified = self.visual_owner = self.visual_mark = None
        self.last_change = self.baseline = None
        self.last_user = self.last_note = ""

    def stop_notice(self):
        if self.notice_stop is not None:
            self.notice_stop.set()
            self.notice_stop = None
            self.in_flight = None

    def acknowledge(self, token):
        if self.notice_stop is token and self.in_flight and not token.is_set():
            self.baseline = self.in_flight
            self.sent_change = self.baseline.version
            self.stop_notice()

    def silence(self):
        self.stop_notice()
        self.earliest = max(self.earliest, monotonic() + 2)

    def remember(self, role, content):
        if self.goal:
            # 一个目标中早期补充的限制和指代仍有效，不能按普通对话的最近几轮截断。
            self.dialogue.append({"role": role, "content": content})
        else:
            self.dialogue.append({"role": role, "content": content[:1600]})
            self.dialogue = self.dialogue[-12:]

    def review_scene(self):
        """仅提供重新授权后的当前证据。旧帧、断流和被替换的同名窗口不能用于接续。"""
        frame = self.feed.latest(max_age=1.5) if self.feed else None
        if (not self.options.autonomous or self.options.native or self.closed.is_set() or self.stale
                or self.last_user or self.collaboration.revision or self.lesson
                or not frame or not frame.snapshot or not self.owns(frame.snapshot)
                or min(frame.created, frame.snapshot.created) <= max(self.started, self.after)
                or frame.continuity != self.continuity or frame.version != self.latest_version):
            raise watch.DesktopError("请在新授权的自主协作中，等待首帧就绪后核对现场。")
        return frame

    def resume(self, item, reviewed, *, confirmed):
        """核对审阅前后来源、对象与内容。只接收任务事实，重新发令后才可规划。"""
        from nowtime.application.task_memory import Checkpoint

        if (not isinstance(item, Checkpoint) or item.created >= self.authorized_at
                or confirmed is not True or not reviewed):
            raise watch.DesktopError("请重新选择共享范围，并逐项确认现场和未决结果。")
        fresh = self.review_scene()
        if (reviewed.continuity != fresh.continuity or reviewed.version > fresh.version
                or reviewed.created <= self.started or not self.owns(reviewed.snapshot)
                or reviewed.text != fresh.text or reviewed.protection != fresh.protection
                or reviewed.image != fresh.image or reviewed.rect != fresh.rect
                or reviewed.snapshot.controls != fresh.snapshot.controls
                or reviewed.snapshot.capabilities != fresh.snapshot.capabilities):
            raise watch.DesktopError("核对期间现场有变化，请重新审阅，未恢复执行。")
        self.collaboration.resume(item)
        self.after = monotonic()
        self.feed.refresh()

    def _record_input(self, text):
        """收到正式输入即保存原话。连续补充可以打断推理，不能抹掉上一句的限制。"""
        if self.closed.is_set() or not text.strip() or len(text) > 4000:
            raise watch.DesktopError("当前任务不能接收这次输入。")
        if len(self.dialogue) >= 64 or sum(len(m["content"]) for m in self.dialogue) + len(text) > 24000:
            raise watch.DesktopError("任务上下文已满，请重新选择范围并说明目标和限制。")
        self.remember("user", text)

    def followup(self, text):
        """定稿后仅打开原范围的读权限。明确暂停期间仍只处理文字。"""
        if not self.goal or not self.goal.waiting:
            raise watch.DesktopError("没有正在等待补充的目标。")
        self._record_input(text)
        if not self.goal.paused:
            self.goal.phase = "核对补充"
            self.after = monotonic()

    @property
    def turn_read_only(self):
        """临时插问可以限制本轮取帧和规划，不能替原任务永久改写权限。"""
        from nowtime.application.actions.evidence import advice_only

        if not self.options.operate:
            return True
        if not self.goal:
            return False
        return self.goal.read_only or (self.goal.deciding and advice_only(self.dialogue[-1]["content"]))

    def prepare_observation(self, text):
        """原观察须已退出，且输入未被下一句替换，才可开启本轮观察。"""
        if (self.closed.is_set() or not self.goal or not self.dialogue
                or self.dialogue[-1] != {"role": "user", "content": text}):
            raise watch.DesktopError("这次输入已失效。")
        if not self.observer_ready:
            raise watch.DesktopError("上轮观察尚未退出，未重新读取。")
        self._retired = None
        if (self.options.autonomous or self.options.foreground_control) and not self.turn_read_only:
            self._watch_task()

    def begin(self, text):
        """首次任务和持续共享的正式入口。等待中的单目标只能由已核对的补充唤醒。"""
        if self.goal:
            if self.goal.phase != "等待任务":
                raise watch.DesktopError("本次目标已开始或授权已结束。")
            self._record_input(text)
        self._activate(text)

    def suspend(self):
        """明确暂停独立于待答问题，技术性打断不能解除它。"""
        if self.goal and self.goal.waiting:
            self.goal.phase = "已暂停"

    def apply_followup(self, text, reply):
        """核对当前定稿和等待原因。同一目标才能进入原权限下的执行检查。"""
        from nowtime.application.actions.evidence import advice_only

        goal = self.goal
        if (self.closed.is_set() or not goal or not (goal.deciding or goal.paused) or not self.dialogue
                or self.dialogue[-1] != {"role": "user", "content": text}):
            raise watch.DesktopError("这次补充已失效。")
        if goal.deciding:
            if not reply.continues:
                self._wait_for_user("等待补充" if goal.question else "等待改口")
            elif reply.kind == "resume" or not reply.outcome:
                raise watch.DesktopError("未收到同一轮的下一步。")
        elif reply.outcome:
            raise watch.DesktopError("暂停期间不能提出操作。")
        if reply.kind == "ignore":
            self.dialogue.pop()
            return ""
        if reply.kind == "progress":
            note = self.collaboration.local("查看任务进度") if self.options.autonomous else (
                f"本次已发起 {goal.attempts} 步操作。" if goal.attempts else "本次还没有发起操作。")
            return note + (" 仍需确认：" + goal.question if goal.question else "")
        if reply.kind == "aside":
            return reply.text
        if reply.kind == "clarify":
            goal.question = reply.text
            if not goal.paused:
                goal.phase = "等待补充"
            return reply.text
        if reply.kind == "pause":
            self.suspend()
            return "已暂停并记下补充。明确说可以继续后再操作。"
        if not reply.continues:
            raise watch.DesktopError("无法核对本次补充。")
        # 改口可收窄原授权。仅仅回答追问不能解除暂停，更不能批准旧动作。
        if reply.kind == "resume" and (not goal.paused or not reply.text or reply.text not in text):
            return "没有核对到明确的恢复要求，仍在等待。"
        goal.read_only |= reply.kind == "readonly"
        if goal.paused and reply.kind != "resume":
            goal.read_only |= advice_only(text)
            goal.question = ""
            return "已记下，仍处于暂停状态。"
        self._activate(text)
        return ""

    def _activate(self, text):
        """通过原授权和新现场检查后才可以执行，累计步骤和待核验结果跨轮保留。"""
        if self.goal:
            from nowtime.application.actions.evidence import advice_only
            self.goal.read_only |= not self.options.operate or advice_only(text)
            if not self.goal.deciding:
                self.prepare_observation(text)
            self.goal.phase = "执行中"
            self.goal.question = ""
        self.silence()
        self.review = None
        self.visual_previous, self.visual_verified = self.visual_verified, None
        self.control_review = bool(self.interrupted_goal and self.input_pending)
        self.control_submitted = self.input_pending = False
        self.interrupted_goal = ""
        self.collaboration.begin(text if self.options.autonomous else "")
        self.last_user = text
        self.interrupted = False

    def pause(self, completed, uncertain=False, candidate=None, partial=""):
        """取消联合决策时只保留已提交的原话，禁止把未接纳计划记成实际操作。"""
        if self.goal and self.goal.deciding:
            self._wait_for_user("等待补充" if self.goal.question else "等待改口")
            return
        if self.goal and not self.goal.active:
            return
        self._wait_for_user("等待改口")
        self.silence()
        if uncertain:
            self.skill_history.clear()
            self.candidate = None
        self.collaboration.checkpoint("已中断，撤销旧计划，先核对已发出动作")
        if self.last_user and not self.interrupted:
            if not self.goal:
                self.remember("user", self.last_user)
            note = "上一轮已被用户中断。撤销尚未执行的计划，按最新要求调整。"
            if candidate:
                action = candidate.action
                label = action["type"]
                if "id" in action:
                    label += " " + candidate.snapshot.controls[action["id"] - 1].name[:60]
                note += " 尚未执行、仅供指代的候选：" + label
            if partial:
                note += " 中断前的回复片段：" + partial[-300:]
            if completed:
                note += " 已执行的操作：" + " / ".join(completed[-4:])[-350:]
            if uncertain:
                note += " 中断发生在输入期间，动作可能仅部分完成，先核对最新画面，勿盲目重试。"
            self.remember("assistant", note)
            self.interrupted = True
            self.after = monotonic()

    def complete(self, result, steps=()):
        self.collaboration.checkpoint("本轮结束，完成情况以步骤回读为准")
        if self.last_user:
            if not self.goal:
                self.remember("user", self.last_user)
            done = (" 已执行：" + " / ".join(steps[-4:])[-350:]) if steps else ""
            self.remember("assistant", result + done)
        self.last_user = ""
        self.silence()

    def resolve_local(self, frame, text):
        """按当前授权重建用户指定的常用流程，否则解析正式的本机指令。"""
        from nowtime.application.routines import reuse
        from nowtime.application.actions.object_surface import planned_command
        from nowtime.application.actions.evidence import advice_only

        if advice_only(text):
            return None

        if (self.options.progressive and frame.autonomous and getattr(frame.snapshot, "capabilities", ())
                and planned_command(text) is not None):
            return None
        if text.strip().startswith(("新任务：", "新任务:")):
            text = text.strip()[4:].strip()
        if frame.autonomous and (plan := reuse(frame.snapshot, text, self.routines)):
            return plan
        return resolve("actions").resolve_local(frame, text)

    @property
    def wait_reason(self):
        """旧观察适配器可不提供原因，仍受最新帧时效限制。"""
        reason = getattr(self.feed, "wait_reason", "")
        return reason if isinstance(reason, str) else ""

    def _matches_frame(self, src, frame):
        """首次采集与持续观察按同一来源核对，纯画面显示器没有可操作快照。"""
        if not src.vision and (frame.image or frame.detail or getattr(frame.snapshot, "image", None)):
            return False
        if src.monitor and not src.interactive:
            return frame.snapshot is None and (not src.title or src.title == frame.title)
        return self.observes(frame.snapshot)

    def frame_for_turn(self, stop, since, fence=None):
        """待上一操作实际退出，再获取晚于改口和执行栅栏的同源画面。"""
        deadline = monotonic() + 3.5
        requested = None
        while not stop.is_set() and not self.closed.is_set():
            if fence is not None:
                if not fence.released.wait(0.025):
                    if monotonic() > deadline:
                        raise ValueError("等待前一动作结束超时，未重试。")
                    continue
                # Also handle release just before the replacement worker entered this loop.
                since = max(since, fence.finished_at)
            if self.goal and not self.goal.observing:
                raise watch.DesktopError("等待用户提交或继续本次任务。")
            feed = self.feed
            if self.goal and not feed:
                from nowtime.application.ports.observation import observe
                # Windows 单调时钟可能在上轮退出与立即补充之间没有跳变。
                # 在采集之前等到新时刻，仍然拒绝返回过期或同一时刻的画面。
                now = monotonic()
                if now <= since:
                    if now >= deadline:
                        raise watch.DesktopError("未等到新的观察时刻。")
                    stop.wait(0.005)
                    continue
                src = self.source
                if src.monitor and self.turn_read_only:
                    src = replace(src, interactive=False)
                frame = observe(src, stop)
                if self.closed.is_set() or stop.is_set():
                    return None
                if not self.goal.observing or not self._matches_frame(src, frame) or frame.created <= since:
                    raise watch.DesktopError("当前窗口身份或画面已变化，请重新选择。")
                self.latest_version += 1
                return replace(frame, version=self.latest_version, changed=True), ()
            # 清标志在取帧之前，避免新画面恰在取帧与等待之间到达而丢失唤醒。
            self._arrival.clear()
            frame = feed.latest(max_age=1.5)
            # A matching timestamp can be a pre-action frame on the same Windows clock tick.
            if frame is not None and frame.created > since:
                if stop.is_set() or self.closed.is_set() or feed is not self.feed:
                    return None
                if not self._matches_frame(self.source, frame):
                    raise watch.DesktopError("当前窗口身份或画面已变化，请重新选择。")
                history = tuple(f for f in feed.history() if f.version < frame.version
                                and f.continuity == frame.continuity and f.protection == frame.protection)
                if feed is self.feed and not (stop.is_set() or self.closed.is_set()):
                    if self.options.autonomous and frame.snapshot:
                        snap = self.collaboration.scoped(frame.snapshot)
                        frame = replace(frame, snapshot=snap, autonomous=True, collaboration=self.collaboration.encode(snap))
                    return replace(frame, foreground_control=True) if self.options.foreground_control else frame, history
            # 已明确暂缺画面时维持可取消的等待，不能借此延长执行栅栏。
            now = monotonic()
            if self.wait_reason or self.stale:
                deadline = now + 3.5
            elif now > deadline and not self.source.monitor:
                raise ValueError("等待最新画面超时。")
            # 刚开流时可能已请求过一次，但首帧与定稿仍处于同一时钟刻度。
            # 首次看到旧帧时再唤醒一次，不降低时效要求，也不按轮询频率反复催采。
            if hasattr(feed, "refresh") and (
                    requested is None or requested[0] != since or not requested[1] and frame is not None):
                requested = (since, frame is not None)
                feed.refresh()
            self._arrival.wait(0.025)
        return None

    def _forget_view(self):
        """观察空档两侧不可拼接历史、定位标记或主动提醒。保留对话与已发动作的核验记录。"""
        self.stop_notice()
        self.last_change = self.baseline = None
        self.visual_previous = self.visual_verified = self.visual_owner = self.visual_mark = None

    def sample(self, now):
        """取当前授权的新画面，界面两次轮询之间的短暂停顿同样重建基准。"""
        frame = self.feed.latest(max_age=2.0)
        if frame is None:
            self.stale = self.stale or bool(self.wait_reason) or now - self.sampled > 2.5
            if self.stale:
                self._forget_view()
            return None
        if self.stale or self.continuity != frame.continuity:
            self._forget_view()
            self.continuity = frame.continuity
        self.stale = False
        if frame.version == self.latest_version:
            return None
        self.latest_version = frame.version
        self.sampled = frame.created
        if self.options.autonomous and frame.snapshot and self.owns(frame.snapshot):
            self.collaboration.observe(frame.snapshot)
        if (self.review and self.options.autonomous and frame.snapshot and self.owns(frame.snapshot)
                and frame.created > self.after):
            # 交还后仍能发现用户自行完成的结果。这里只更新进度，不调用任何执行入口。
            status = self.review.review(frame)
            self.collaboration.note(status)
            if self.review.complete:
                self.review = None
        changes = tuple(f for f in self.feed.history() if f.continuity == frame.continuity)
        change = frame if frame.changed else (changes[-1] if changes else None)
        if change is not None and (
            self.last_change is None or self.last_change.version < change.version
        ):
            if self.baseline is None:
                self.sent_change = change.version
                self.baseline = change
            self.last_change = change
            self.changed_at = now
        elif (
            self.last_change
            and self.sent_change == self.last_change.version
            and self.notice_stop is None
            and not frame.changed
        ):
            self.baseline = replace(frame, changed=True)
        return frame

    def notice(self, now):
        # Rate-bound model work. Continuous motion cannot indefinitely starve notices.
        change = self.last_change
        if (
            not self.alerts
            or self.closed.is_set()
            or self.notice_stop
            or self.stale
            or now < self.earliest
            or change is None
            or change.version <= self.sent_change
            or (now - self.changed_at < 0.45 and now - self.earliest < 1.5)
        ):
            return None
        frame = self.feed.latest(max_age=1.25)
        if frame is None or frame.continuity != self.continuity:
            return None
        previous = self.baseline
        self.in_flight = change
        self.earliest = now + self.interval
        self.sent += 1
        self.notice_stop = Event()
        return self.notice_stop, replace(frame, changed=True), (previous,) if previous else ()

    def owns(self, snap):
        """操作必须另有授权，能观察对象不等于获准改变它。"""
        return (self.options.operate and (not self.goal or self.goal.active and not self.goal.read_only)
                and self.observes(snap)
                and (not self.source.monitor or self.source.interactive))

    def observes(self, snap):
        """匹配当前共享来源，在只读状态也能复核本机预览的对象身份。"""
        from nowtime.core.observation import Screen

        src = self.source
        if self.closed.is_set() or not src or not snap:
            return False
        if src.peers:
            from nowtime.core.observation import Group

            return isinstance(snap, Group) and snap.source == src and self.options.autonomous
        if src.monitor:
            return isinstance(snap, Screen) and snap.monitor == src.monitor
        if src.follow:
            # Snapshots only enter this feed through the family's validated sampler.
            latest = self.feed.latest(max_age=1.5)
            return bool(latest and latest.snapshot is snap and snap.hwnd and snap.pid)
        return (snap.hwnd, snap.pid) == (src.hwnd, src.pid) and resolve("observation").same_title(
            snap.title, src.title
        )

    def same_scene(self, plan: Plan):
        """用认领计划的处理器核对同一对象，不能切换为另一种执行方式。"""
        frame = self.feed.latest(max_age=1.5)
        if frame is None or frame.snapshot is None or not self.owns(frame.snapshot):
            return False
        try:
            resolve("actions").bind(ActionRequest(plan, self.options.autonomous, foreground_control=self.options.foreground_control), frame.snapshot)
            return True
        except watch.Takeover as exc:
            self.collaboration.yield_window(plan, exc.windows)
            return False
        except watch.DesktopError:
            return False
