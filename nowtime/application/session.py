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


def command(text):
    # Only whole utterances are local commands. “停一下，改成蓝色” is a correction.
    key = re.sub(r"[\s，,！!。\.？?]", "", text.casefold())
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
        "不要继续了",
        "先别动",
        "停止",
        "暂停",
        "暂暂停",
        "停停",
        "停停停",
        "取消",
        "别动",
        "暂停操作",
        "停止操作",
        "取消操作",
        "停下后面的都取消",
        "先别动这个我来改",
        "我来接管",
        "stop",
        "cancel",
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
    deep: bool = False
    early: bool = False
    autonomous: bool = False
    # Text rooms deliberately allow a fully local, no-provider configuration.
    provider: Provider | None = None
    ocr: bool = False
    progressive: bool = False
    canvas: bool = False
    visual_explore: bool = False
    visual_memory: bool = False
    visual_gestures: tuple[str, ...] = ()
    once: bool = False

    @property
    def mode(self):
        if self.once:
            return "仅本次任务 · 逐步确认"
        if self.autonomous:
            return "自主操作"
        if self.auto:
            return "连续导航"
        return "逐步确认" if self.operate else "只读"

    def __post_init__(self):
        if self.once and (not self.operate or not self.source or self.source.follow or self.source.peers
                          or self.autonomous or self.auto or self.deep or self.native or self.alerts):
            raise ValueError("仅本次任务需要固定范围，逐步确认，不持续采集。")
        if (type(self.visual_gestures) is not tuple or any(g not in ("click", "scroll", "drag")
                                                             for g in self.visual_gestures)
                or self.visual_gestures and not self.visual_explore):
            raise ValueError("请单独确认此窗口的后台手势。")
        if self.visual_memory and not self.visual_explore:
            raise ValueError("软件经验需要本轮明确启用视觉探索。")
        if self.visual_explore and (not self.progressive or not self.operate or not self.autonomous
                                    or not self.source or not self.source.vision or not self.source.hwnd
                                    or self.source.follow or self.source.peers or self.canvas or self.deep or self.native):
            raise ValueError("视觉探索需要单个固定窗口、共享画面和自主逐步规划。")
        if self.canvas and (not self.progressive or not self.operate or not self.source or self.source.peers
                            or self.source.vision or self.deep):
            raise ValueError("本机画布操作需要单个固定窗口、文字规划和独立授权。")
        if self.progressive:
            from nowtime.core.profiles import LOCAL_VISION

            if (not self.autonomous or not self.source or not self.source.hwnd or self.source.follow
                    or self.native or self.deep and self.provider in (None, LOCAL_VISION)):
                raise ValueError("逐步规划需要使用对话模型、固定窗口和自主操作权限。")
        if self.early and not self.deep:
            raise ValueError("提前分析仅适用于本机转写。")
        if self.source is None and (not self.deep or self.operate or self.alerts):
            raise ValueError("请先选择需要共享的窗口。")
        if type(self.deep) is not bool or self.deep and (not self.mic or self.native):
            raise ValueError("本机转写配置无效。")
        if not self.deep and (self.provider is not None or self.ocr):
            raise ValueError("请在本机转写中单独选择模型和本机识字。")
        if self.deep:
            from nowtime.core.profiles import LOCAL_VISION

            if self.provider == LOCAL_VISION and self.alerts:
                raise ValueError("本机小模型暂不支持自动提醒。")
            if (self.provider is None and (self.early or self.alerts)) or (self.early and self.operate):
                raise ValueError("提前分析需要只读会话和可用的模型。")
            if self.ocr and not (self.source and self.source.vision):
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


class Session:
    """One explicit scope. Closing it invalidates all notices, frames and context."""

    interval = 10.0

    def __init__(self, options, notify, factory=None):
        self.session_id = uuid4().hex
        from nowtime.application.conversation.early import Navigation
        self.navigation = Navigation()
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
        self.once_active = False
        self.feed = (factory or open_feed)(self.source, self.receive) if self.source and not options.once else None
        if options.deep:
            self.interval = 5.0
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
            if self.options.autonomous and hasattr(self.feed, "inspect_objects"):
                self.feed.inspect_objects(resolve("actions").objects.observe)
            self.feed.start()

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
        self._arrival.set()
        self.navigation.reset()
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
        self.dialogue.append({"role": role, "content": content[:1600]})
        self.dialogue = self.dialogue[-12:]

    def review_scene(self):
        """仅提供重新授权后的当前证据。旧帧、断流和被替换的同名窗口不能用于接续。"""
        frame = self.feed.latest(max_age=1.5) if self.feed else None
        if (not self.options.autonomous or self.options.native or self.closed.is_set() or self.stale
                or self.last_user or self.collaboration.revision or self.navigation.attempt or self.lesson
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

    def begin(self, text):
        """只接纳定稿。一次授权只允许启动一轮，轮内每步都要重新观察。"""
        if self.options.once:
            if self.once_active or not text.strip() or self.closed.is_set():
                raise watch.DesktopError("本次授权已结束，请重新选择共享范围。")
            self.once_active = True
        self.silence()
        self.review = None
        self.visual_previous, self.visual_verified = self.visual_verified, None
        self.collaboration.begin(text if self.options.autonomous else "")
        self.last_user = text
        self.interrupted = False

    def pause(self, completed, uncertain=False, candidate=None, partial=""):
        self.silence()
        if uncertain:
            self.skill_history.clear()
            self.candidate = None
        self.collaboration.checkpoint("已中断，撤销旧计划，先核对已发出动作")
        if self.last_user and not self.interrupted:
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
            if self.options.once:
                from nowtime.application.ports.observation import observe
                if not self.once_active:
                    raise watch.DesktopError("尚未提交本次任务。")
                snap = observe(self.source, stop)
                if self.closed.is_set() or stop.is_set():
                    return None
                if not self.owns(snap) or snap.created <= since:
                    raise watch.DesktopError("当前窗口身份或画面已变化，请重新选择。")
                self.latest_version += 1
                return watch.Frame(self.latest_version, snap.created, True, snap.image, snap.text,
                                   snap, snap.rect, snap.title), ()
            # 清标志在取帧之前，避免新画面恰在取帧与等待之间到达而丢失唤醒。
            self._arrival.clear()
            frame = self.feed.latest(max_age=1.5)
            # A matching timestamp can be a pre-action frame on the same Windows clock tick.
            if frame is not None and frame.created > since:
                history = tuple(f for f in self.feed.history()
                                if f.version < frame.version and f.continuity == frame.continuity)
                if not (stop.is_set() or self.closed.is_set()):
                    if self.options.autonomous and frame.snapshot:
                        snap = self.collaboration.scoped(frame.snapshot)
                        frame = replace(frame, snapshot=snap, autonomous=True, collaboration=self.collaboration.encode(snap))
                    return frame, history
            # 已明确暂缺画面时维持可取消的等待，不能借此延长执行栅栏。
            now = monotonic()
            if self.wait_reason or self.stale:
                deadline = now + 3.5
            elif now > deadline and not self.source.monitor:
                raise ValueError("等待最新画面超时。")
            if since != requested and hasattr(self.feed, "refresh"):
                requested = since
                self.feed.refresh()
            self._arrival.wait(0.025)
        return None

    def _forget_view(self):
        """观察空档两侧不可拼接历史、定位标记或主动提醒。保留对话与已发动作的核验记录。"""
        self.stop_notice()
        self.last_change = self.baseline = None
        self.visual_previous = self.visual_verified = self.visual_owner = self.visual_mark = None
        self.navigation.pending = None
        if self.navigation.attempt:
            # 定稿仍需消费已发过的前缀，不能将同一句话当成新任务重放。
            self.navigation.attempt.stop.set()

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
        return (self.options.operate and self.observes(snap)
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
            resolve("actions").bind(ActionRequest(plan, self.options.autonomous), frame.snapshot)
            return True
        except watch.Takeover as exc:
            self.collaboration.yield_window(plan, exc.windows)
            return False
        except watch.DesktopError:
            return False
