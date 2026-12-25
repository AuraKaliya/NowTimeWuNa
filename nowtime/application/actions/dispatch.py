"""One action at a time, bound to the session's selected input path."""

import re
from dataclasses import replace

import win32gui

from nowtime.adapters.windows import background, foreground as desktop, displays
from nowtime.application.conversation import turns
from nowtime.application.actions import pointer as virtual_pointer


def autonomous(c):
    return bool(c.session and c.session.options.autonomous)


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


def queue(c, plan, step):
    c.pending = plan
    w = c.panel
    if autonomous(c):
        w.close_plan()
        s, a = plan.snapshot, plan.action
        pos = None
        if point := background.point(s, a):
            x, y = point
            left, t, r, b = s.rect
            pos = ((x - left) / max(1, r - left - 1), (y - t) / max(1, b - t - 1))
        verb = {"click": "点击", "scroll": "滚动", "type": "填写", "drag": "拖动",
                "key": "按键", "open": "打开", "move": "拖放" if plan.demonstrate else "移动"}.get(
            a["type"], "操作"
        )
        location = ""
        if isinstance(s, displays.Group) and "id" in a:
            slot, _ = s.owners[a["id"] - 1]
            location = f"窗口 {slot + 1} · "
        w.virtual_cursor(pos, f"{location}第 {step} 步 · 后台{verb}")
        w.show_pointer(virtual_pointer.route(plan)[0])
        return True
    w.show_plan(plan, step)
    if c.session and c.session.options.auto and desktop.auto_allowed(plan.snapshot, plan.action):
        w.step.setText("即将导航")
        return True
    return False


def execute(c, automatic):
    item = c.pending
    if not item or c.working or c.stop.is_set() or c.near:
        return
    virtual = autonomous(c)
    if virtual and not automatic:
        return
    if not c.action_fence.released.is_set():
        c.hold()
        c.panel.add("前一步尚未结束，请稍后重试。", "hint")
        return
    session = c.session
    if session and session.source.monitor and not session.feed.latest(max_age=1.5):
        # 只保留尚未交给执行线程的提议。恢复时仍走原有身份、画面与取消检查。
        session.deferred = (c.generation, item, automatic)
        session.feed.refresh()
        return
    c.pending = None
    file_task = item.action["type"] in ("open", "move")
    try:
        desktop.describe(item.snapshot, item.action)
        if file_task:
            from nowtime.adapters.apps.explorer.file_tasks import rebind

            if not virtual:
                raise desktop.DesktopError("文件任务需要启用自主操作。")
            frame = session.feed.latest(max_age=1.5)
            if not frame or not frame.snapshot or not session.owns(frame.snapshot):
                raise desktop.DesktopError("未取得当前文件视图，请重新观察。")
            item = rebind(item, frame.snapshot)
        else:
            window, action = displays.bind(item.snapshot, item.action)
        if c.session and not c.session.same_scene(item):
            raise desktop.DesktopError("画面或控件已改变，已撤销本步。请告诉我新的要求。")
        if not virtual:
            if automatic and win32gui.GetForegroundWindow() not in {
                desktop.foreground_root(window.hwnd),
                int(c.panel.winId()),
                int(c.pet.winId()),
            }:
                raise desktop.DesktopError("焦点已切换，已暂停连续导航。")
            desktop.activate(window, c.stop)
    except (desktop.DesktopError, win32gui.error, OSError) as exc:
        c.hold()
        c.panel.add(
            str(exc) if isinstance(exc, desktop.DesktopError) else "无法访问目标窗口。", "alert"
        )
        return
    c.working = True
    c.activity = "正在后台操作…" if virtual else "正在操作…"
    c.panel.close_plan()
    if c.session and not c.native.call and c.cfg.read_aloud and not c.muted_turn:
        if c.deep:
            if not c.text:
                c.deep.say(turns.narrate(item), end=True)
        else:
            c.voice.say(turns.narrate(item))
    c.refresh()
    if not virtual:
        c.avoid_overlap(replace(item, snapshot=window, action=action))
    # Even after manual approval require the exact UIA checkbox identity and
    # original state for local toggles. Never fall back to moving the pointer.
    exact_toggle = bool(
        c.deep
        and c.deep.text_reply
        and c.deep.active
        and c.deep.active.local
        and c.deep.active.local.plan is item
    )
    fence = c.action_fence
    fence.start()

    def confirmed(stop, post):
        result = None
        try:
            if not virtual and stop.wait(0.10):
                return
            if virtual:
                with virtual_pointer.tracking(item, post) as mouse:
                    if file_task:
                        from nowtime.adapters.apps.explorer.files import execute as execute_file

                        result = execute_file(item, stop)
                        mouse.at(1, False)
                    else:
                        snap = displays.materialize(item.snapshot, window, action, stop)
                        desktop._checkpoint(stop)
                        if action["type"] == "click":
                            mouse.at(0, True)
                        background.execute(snap, action, stop=stop)
            else:
                snap = displays.materialize(item.snapshot, window, action, stop)
                desktop._checkpoint(stop)
                desktop.execute(
                    snap, action, stop=stop, require_focus=True, auto=automatic or exact_toggle
                )
            if not exact_toggle and stop.wait(0.18):
                return
        finally:
            fence.finish()
        if result is not None:
            post("file_result", (item, result))
        else:
            post("executed", item.summary)

    c.work(confirmed, always_run=True)
