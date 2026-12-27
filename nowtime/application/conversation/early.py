"""收音期间的只读事实和独立的单次导航。临时标注没有执行能力。"""

from dataclasses import dataclass, field
from threading import Event
from uuid import uuid4

from nowtime.application.actions.evidence import advice_only
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError, Takeover


def scope(session, frame, after):
    """只认领当前授权、已采样的单窗对象。组合、跟随和音画工具另有执行协议。"""
    src = session.source
    if (not session.options.autonomous or not src or src.monitor or src.follow or src.peers
            or session.closed.is_set() or session.stale or not frame or frame.version != session.latest_version
            or not frame.snapshot or frame.created <= after or not session.owns(frame.snapshot) or frame.snapshot.created <= after):
        return None
    return session.collaboration.scoped(frame.snapshot)


def source(session, frame, after):
    """提前导航只可使用已连接、未让出的专业接口。"""
    return professional(scope(session, frame, after))


def professional(snap):
    """从单一来源绑定实际适配器。"""
    if not snap or len(snap.capabilities) != 1:
        return None
    cap, = snap.capabilities
    if cap.paused or cap.yielded:
        return None
    for plugin in resolve("actions").objects.plugins:
        if cap.provider == plugin.name:
            return snap, cap, plugin


def observation(session, frame, words, after, *, cfg=None):
    """从已授权的只读观察返回本轮事实，不把临时语音写入历史或发送给模型。"""
    snap = scope(session, frame, after)
    info = professional(snap)
    if (snap and (info or not snap.capabilities) and not session.planner and not session.options.native
            and not session.options.visual_explore and isinstance(getattr(cfg, "skills", None), list) and cfg.skills):
        from nowtime.application.skills.library import mentioned
        if clue := mentioned(cfg, snap, words):
            return clue
    if info:
        snap, cap, plugin = info
        lookup = getattr(plugin, "live_summary", None)
        if lookup:
            return lookup(cap, words)


@dataclass
class Attempt:
    """一个语音轮次只可占用一次，迟到回执只能更新原记录。"""

    prefix: str
    matches: object
    stop: Event = field(default_factory=Event)
    action_id: str = field(default_factory=lambda: uuid4().hex)
    result: object = None
    final: str = ""


class Navigation:
    """会话内单独开启。确认前半句后只允许独立页面上下滚动一格。"""

    def __init__(self):
        self.enabled = False
        self.attempt = None
        self.pending = None
        self.since = 0.

    def reset(self):
        """键盘、停止、关麦和换源均废弃后续，已发动作由执行栅栏等待。"""
        if self.attempt:
            self.attempt.stop.set()
        self.attempt = self.pending = None

    def toggle(self, s):
        """通过会话菜单授权，绝不由转写、模型或资料打开。"""
        if self.enabled:
            self.enabled = False
            self.reset()
            return "已关闭提前滚动。"
        info = source(s, s.feed.latest(max_age=1), s.after)
        if (not info or s.options.native or s.planner or not s.source.vision or not hasattr(info[2], "early_scroll")
                or s.options.visual_explore):
            return "请在实时协作或本机转写中单独共享独立协作浏览器，开启画面与自主操作。"
        self.enabled = True
        return "仅本次共享允许提前滚动。说“页面向下滚动，然后检查勾选状态”，前一步可先滚一格。"

    def listen(self, owner, words, now):
        """有稳定边界且已开始下一步才申请一次滚动。语句未识别时保留完整正常入口。"""
        s = owner.session
        if not self.enabled or self.attempt or not words or not s:
            return
        fence = owner.action_fence
        if (s.lesson or s.reviewing or s.planner or advice_only(words)
                or owner.busy or owner.working or owner.pending or owner.modal or not owner.listening
                or not fence.released.is_set() or s.options.native or s.options.visual_explore):
            self.pending = None
            return
        info = source(s, s.feed.latest(max_age=.8), max(s.after, fence.finished_at))
        if not info or not hasattr(info[2], "early_scroll"):
            self.pending = None
            return
        snap, cap, plugin = info
        part = plugin.early_scroll(words)
        if not part or not snap.image or not snap.activity or snap.activity.blocks(snap.hwnd, snap.created):
            self.pending = None
            return
        prefix, steps = part
        key = prefix, steps, cap.identity, cap.revision, snap.hwnd, snap.pid
        if key != self.pending:
            self.since, self.pending = now, key
            return
        if now - self.since < .28 or snap.created <= self.since or snap.activity.blocks(snap.hwnd, self.since):
            return
        turns = owner.deep.voice_turns if owner.deep else owner.voice_turns
        job = Attempt(prefix, lambda text: not advice_only(text) and plugin.early_scroll(text) == part)
        if not turns.arm(words, job):
            return
        self.attempt = job
        fence.start(job.action_id)
        s.skill_history.clear()
        s.candidate = None
        owner.refresh()
        owner.panel.add("已听清第一步，正在核对独立页面的滚动位置。", "hint")

        def run():
            """先在资源线程内定位，绑定到已有浏览器处理器，再于实际输入前二次核对。"""
            facts = s.collaboration
            context = ExecutionContext(job.action_id, job.stop, None, collaboration=facts)
            item = None
            try:
                if job.stop.is_set():
                    raise DesktopError("已取消提前滚动。")
                action = plugin.prepare_scroll(snap, steps)
                if not action or action.get("type") != "scroll" or action.get("steps") != steps:
                    raise DesktopError("没有可核实的页面滚动区。")
                router = resolve("actions")
                item = Plan(snap, action, router.describe(snap, action), direct=True, action_id=job.action_id)
                request = ActionRequest(item, True, True)
                handler = router.select(request)
                if getattr(handler, "supports_early_scroll", False) is not True:
                    raise DesktopError("当前窗口不支持提前滚动。")

                def check():
                    """绑定同一个网站窗口和控件状态；不能退回普通鼠标输入。"""
                    current = source(s, s.feed.latest(max_age=.8), max(s.after, fence.finished_at))
                    if (not current or current[1] != cap or plugin.inspect(current[0]) != cap
                            or not current[0].activity or current[0].activity.blocks(snap.hwnd, started)
                            or s.lesson or s.reviewing or not self.enabled or self.attempt is not job or job.stop.is_set()):
                        raise DesktopError("页面或要求已改变，提前滚动已暂停。")
                    facts.guard(item)
                    facts.guard_windows({(snap.hwnd, snap.pid)}, current=job.action_id)
                    handler.bind(request, current[0])

                context = ExecutionContext(job.action_id, job.stop, None, collaboration=facts, validate=check)
                check()
                router.prepare(request, job.stop, ())
                facts.preparing(item)
                result = handler.execute(request, context)
            except Exception as exc:
                if item and isinstance(exc, Takeover):
                    facts.yield_window(item, exc.windows)
                result = context.failed(exc)
            finally:
                context.drain()
                facts.finished(result)
                fence.finish(result)
            if not s.closed.is_set():
                s.notify(s, "navigation", (job, result))

        started = self.since
        try:
            owner.launch(run)
        except RuntimeError:
            job.stop.set()
            fence.finish(ExecutionContext(job.action_id, job.stop, None).failed(DesktopError("无法启动滚动。")))
            owner.panel.add("滚动线程未启动，请重新发令。", "alert")
            self.reset()
            owner.refresh()

    def finish(self, owner, words):
        """定稿只消费已完成的第一步。改口、未决或异常不能重新发出原操作。"""
        self.pending = None
        job = self.attempt
        if not job:
            return words
        if job.stop.is_set() or not job.matches(words):
            self.reset()
            owner.panel.add("要求有变化，未继续原计划。请核对网页当前位置。", "hint")
            return ""
        if job.result is None:
            job.final = words
            return ""
        self.reset()
        if job.result.error or job.result.effect != "已满足" or job.result.submission != "已受理":
            return ""
        return words[len(job.prefix):].strip(" ，,。")

    def deliver(self, owner, job, result):
        """结果仅交给发起者。画面更新必须晚于浏览器线程退出。"""
        if job.action_id != result.action_id or job.result is not None:
            return
        job.result = result
        ok = result.effect == "已满足" and result.submission == "已受理" and not result.error
        owner.panel.add("已核实页面滚动了一次。" if ok else result.error or "滚动未核实，已暂停。", "hint")
        if self.attempt is not job:
            return
        owner.session.feed.refresh()
        tail = self.finish(owner, job.final) if job.final else ""
        owner.refresh()
        if tail:
            owner.direct(tail)
