"""One action at a time, bound to the session's selected input path."""

import re
from threading import Event
from contextlib import nullcontext
from time import monotonic
from nowtime.core.observation import DesktopError, Takeover
from nowtime.application.ports.registry import resolve
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.actions import handover, pointer as virtual_pointer


def autonomous(c):
    return bool(c.session and c.session.options.autonomous)


def controlled(c):
    """只有当前会话的明确控制授权可切换系统键鼠。"""
    return bool(c.session and getattr(c.session.options, "foreground_control", False) is True)


class ForegroundStep:
    """逐步规划的单次前台申请。UI 线程激活，资源线程复核并执行。"""

    def __init__(self, session, target, stop):
        """只持有已绑定的一扇窗口、会话及可撤销许可。"""
        self.session, self.target, self.stop = session, target, stop
        self.ready = Event()
        self.window = self.error = None

    def activate(self, c):
        """代次已由 UI 消息入口核实，再确认本次授权及活跃目标。"""
        try:
            if (self.ready.is_set() or self.stop.is_set() or self.session is not c.session
                    or not controlled(c) or handover.paused(c)):
                return
            frame = self.session.feed.latest(max_age=1.5)
            if not frame or not frame.snapshot or not self.session.owns(frame.snapshot):
                raise DesktopError("协作窗口已改变，请重新观察。")
            for win in getattr(frame.snapshot, "clients", (frame.snapshot,)):
                if (win.hwnd, win.pid) == self.target:
                    resolve("observation").activate(win, self.stop)
                    c.control_monitor.activated(win.hwnd)
                    self.window = win
                    return
            raise DesktopError("当前画面没有对应的协作窗口。")
        except (DesktopError, OSError) as exc:
            self.error = exc
        finally:
            self.ready.set()

    def prepare(self, post):
        """超时撤销请求。激活完成后由各业务重新读取原对象再提交。"""
        post("control_focus", self)
        until = monotonic() + 2
        while not self.ready.wait(0.025):
            if self.stop.is_set() or monotonic() >= until:
                self.ready.set()
                raise DesktopError("前台请求已取消，请核对目标。")
        if self.error:
            raise self.error
        if not self.window or self.stop.is_set():
            raise DesktopError("本次前台授权已失效。")
        self.session.feed.refresh()
        return resolve("actions").control_scope(self.window)


def pause_before_step(c):
    # Cover the local detector's opening frames while microphone capture is active.
    if autonomous(c):
        return 330 if c.listening else 160
    return 600


def receipt(summary):
    """Keep the technical details in the plan, never echo entered text to the activity log."""
    lines = summary.split("\n")
    if len(lines) < 2:
        return "已执行一步"
    step = lines[1]
    if match := re.match(r"点击 #\d+ (.*?)「(.*)」", step):
        kind, name = match.groups()
        target = f"「{name[:32]}」" if name else kind
        return ("已填写" if len(lines) > 2 else "已点击") + target
    if step.startswith("从 "):
        return "已拖动到目标位置"
    if step.startswith("点击屏幕"):
        return "已点击目标位置"
    if "滚动" in step:
        return "已" + step.split(") ")[-1]
    return "已执行  " + step


def automatic_navigation(c):
    """由当前提议和会话权限判定能否直接导航，接管检测与界面共用此结果。"""
    return bool(c.pending and c.session and c.session.options.auto
                and resolve("observation").auto_allowed(c.pending.snapshot, c.pending.action))


def queue(c, plan, step):
    if handover.paused(c):
        return False
    c.pending = plan
    w = c.panel
    if autonomous(c):
        w.close_plan()
        s, a = plan.snapshot, plan.action
        pos, location = resolve("actions").preview(plan)
        verb = {"click": "点击", "scroll": "滚动", "type": "填写", "drag": "拖动",
                "key": "按键", "open": "打开", "copy": "复制", "rename": "重命名",
                "hover": "悬停", "expand": "展开", "collapse": "折叠", "move": "拖放" if plan.demonstrate else "移动"}.get(
            a["type"], "操作"
        )
        w.virtual_cursor(pos, f"第 {step} 步 · {plan.summary}" if plan.object_action
                         else f"{location}第 {step} 步 · {verb}")
        w.show_pointer(virtual_pointer.route(plan)[0])
        return True
    w.show_plan(plan, step)
    if automatic_navigation(c):
        w.step.setText("即将导航")
        return True
    return False


def execute(c, automatic):
    item = c.pending
    if not item or c.working or c.stop.is_set() or c.near or handover.paused(c):
        return
    autonomy = autonomous(c)
    # 专业对象命令通过宿主接口操作，不获取窗口键鼠许可，也不改变插件的焦点条件。
    control = controlled(c) and not item.object_action
    if autonomy and not automatic:
        return
    if not c.action_fence.released.is_set():
        c.hold()
        c.panel.add("前一步尚未结束，请稍后重试。", "hint")
        return
    session = c.session
    if session and session.feed and not session.feed.latest(max_age=1.5):
        # 只保留尚未交给执行线程的提议。恢复时仍走原有身份、画面与取消检查。
        session.deferred = (c.generation, item, automatic)
        session.feed.refresh()
        return
    c.pending = None
    exact_toggle = bool(
        c.deep and c.deep.active and c.deep.active.local
        and c.deep.active.local.plan is item
    )
    dispatcher = resolve("actions")
    task = session.worklist if autonomy else None
    from nowtime.application.skills.run import Run
    run = getattr(session, "skill_run", None)
    skill = run if autonomy and isinstance(run, Run) else None
    try:
        dispatcher.describe(item.snapshot, item.action)
        snapshot = item.snapshot
        limited = session and getattr(session.options, "once", False) is True
        if limited and (not session.goal.active or not session.owns(snapshot)
                        or session.goal.attempts >= (12 if autonomy else 6)):
            raise DesktopError("本次任务的授权已结束。")
        if session and (not limited or autonomy or control):
            frame = session.feed.latest(max_age=1.5) if session.feed else None
            if not frame or not frame.snapshot or not session.owns(frame.snapshot):
                raise DesktopError("未取得当前授权画面，请重新观察。")
            snapshot = frame.snapshot
        if autonomy:
            session.collaboration.guard(item)
            if skill:
                skill.validate(session, snapshot)
            if task:
                task.validate(session, item)
        request = ActionRequest(item, autonomy, automatic, exact_toggle, foreground_control=control)
        handler, request = dispatcher.bind(request, snapshot)
        item = request.plan
        windows = () if autonomy and not control else (int(c.panel.winId()), int(c.pet.winId()))
        if control and (not session.options.operate or not session.owns(snapshot) or not dispatcher.control_scope):
            raise DesktopError("未取得当前目标的前台控制许可。")
        target = dispatcher.prepare(request, c.stop, windows)
        if control:
            c.control_monitor.activated(target.snapshot.hwnd)
    except (DesktopError, OSError) as exc:
        if controlled(c) and isinstance(exc, Takeover):
            handover.take_over(c)
            return
        if autonomy and session.worklist:
            from nowtime.application.actions.worklist import after_step

            after_step(c, submitted=False)
            return
        if autonomy and isinstance(exc, Takeover):
            session.collaboration.yield_window(item, exc.windows)
            if not control and not c.native.call and not item.direct and not exact_toggle and (
                    not c.deep or c.deep.channel is not None):
                c.panel.virtual_cursor(None, "")
                c.panel.add(str(exc), "hint")
                c.on_message(c.generation, "check_activity", None)
                return
        if autonomy and isinstance(exc, DesktopError):
            session.collaboration.note("未发出，需核对用户活动和当前目标")
        if session and getattr(session.options, "once", False) is True:
            c.disarm()
        else:
            c.hold()
        c.panel.add(str(exc) if isinstance(exc, DesktopError) else "无法访问目标窗口。", "alert")
        return
    if limited:
        session.goal.attempts += 1
    c.working = True
    c.activity = ("正在核对前台目标…" if control else "正在核对软件对象…" if item.object_action
                  else "正在后台操作…" if autonomy else "正在操作…")
    c.panel.close_plan()
    c.refresh()
    if target:
        c.avoid_overlap(target)
    activated = monotonic()
    if control:
        session.feed.refresh()
    fence = c.action_fence
    fence.start(item.action_id)
    facts = session.collaboration if autonomy else None
    if facts:
        session.candidate = None
        facts.preparing(item)

    def revalidate():
        """资源线程即将提交时再核对同一授权、目标及用户接管。不得改选处理器。"""
        frame = session.feed.latest(max_age=1.5) if session.feed else None
        if (not frame or not frame.snapshot or not session.owns(frame.snapshot)
                or frame.snapshot.created < item.snapshot.created):
            raise DesktopError("共享已结束或缺少可核对的新画面。")
        if facts:
            facts.guard(item)
        handler.bind(request, frame.snapshot)
        if skill:
            skill.validate(session, frame.snapshot)
        if task:
            task.validate(session, item)

    def confirmed(stop, post):
        """仅执行已批准的实例，处理器退出后交付实际结果。"""
        context = ExecutionContext(item.action_id, stop, post, collaboration=facts,
                                   validate=revalidate if facts or control else None)
        yielded = False
        try:
            if not autonomy and stop.wait(0.10):
                raise DesktopError("本步已取消。")
            if control:
                # 激活或避让会改变现场。等待同一来源的新帧，不沿用切窗前的像素执行。
                while True:
                    frame = session.feed.latest(max_age=1.5) if session.feed else None
                    if frame and frame.created > activated:
                        break
                    if stop.wait(0.025) or monotonic() - activated > 2:
                        raise DesktopError("未取得切换后的前台画面，本步已暂停。")
                revalidate()
            scope = dispatcher.control_scope(target.snapshot) if control else nullcontext()
            with scope:
                if autonomy and not item.object_action:
                    with virtual_pointer.tracking(item, post) as mouse:
                        if item.action["type"] == "click":
                            context.on_commit = lambda: mouse.at(0, True)
                        result = handler.execute(request, context)
                        mouse.at(1, False)
                else:
                    result = handler.execute(request, context)
            # 已有同一步的独立回读时直接交付。其余动作保留界面稳定时间。
            if not exact_toggle and result.effect != "已满足":
                stop.wait(0.18)
        except Exception as exc:
            result = context.failed(exc)
            yielded = bool(session and getattr(session.options, "foreground_control", False) is True
                           and isinstance(exc, Takeover))
            if facts and isinstance(exc, Takeover):
                facts.yield_window(item, exc.windows)
        finally:
            if facts:
                facts.finished(result)
            fence.finish(result)
        post("control_yielded" if yielded else "action_result", (item, result))

    try:
        c.work(confirmed, always_run=True)
    except Exception as exc:
        result = ExecutionContext(item.action_id, c.stop, None).failed(exc)
        if facts:
            facts.finished(result)
        fence.finish(result)
        c.on_message(c.generation, "error", result.error)
