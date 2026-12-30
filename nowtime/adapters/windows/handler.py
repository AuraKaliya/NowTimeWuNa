"""窗口操作适配。目标归属与真实写入分两次核对。"""

from dataclasses import replace

import win32gui

from nowtime.application.ports.actions import Match
from nowtime.core.operations import CONTROLS, REVIEWED
from nowtime.adapters.windows import foreground as desktop, background, displays
from nowtime.core.observation import DesktopError, Group, Takeover
from nowtime.core.actions import Plan


def verify_scene(plan, new):
    """核对单窗、整屏或多窗口中的原控件，不按显示名称替换对象。"""
    old = plan.snapshot
    if (old.hwnd, old.pid, old.title, old.rect) != (new.hwnd, new.pid, new.title, new.rect):
        return False
    if not displays.same_binding(old, new, plan.action):
        return False
    if "id" in plan.action:
        index = plan.action["id"] - 1
        return 0 <= index < len(new.controls) and old.controls[index] == new.controls[index]
    return True


def preview(plan):
    """只读计算指针预览坐标与所在协作窗口。"""
    snap, action = plan.snapshot, plan.action
    pos, location = None, ""
    if point := background.point(snap, action):
        left, top, right, bottom = snap.rect
        pos = ((point[0] - left) / max(1, right-left-1), (point[1] - top) / max(1, bottom-top-1))
    if isinstance(snap, Group) and "id" in action:
        slot, _ = snap.owners[action["id"] - 1]
        location = f"窗口 {slot + 1} · "
    return pos, location


def prepare(request, stop, windows):
    """仅在原有前台授权下激活并返回需要避让的目标。"""
    if request.autonomous and not request.foreground_control:
        return None
    plan = request.plan
    window, action = displays.bind(plan.snapshot, plan.action)
    try:
        if request.automatic and not request.autonomous and not request.foreground_control and win32gui.GetForegroundWindow() not in {
            desktop.foreground_root(window.hwnd), *windows
        }:
            raise DesktopError("焦点已切换，已暂停连续导航。")
        desktop.activate(window, stop)
    except (win32gui.error, OSError) as exc:
        raise DesktopError("无法访问目标窗口。") from exc
    return replace(plan, snapshot=window, action=action)


class WindowHandler:
    """公共控件和明确授权的前台输入。"""

    def parse_final(self, frame, text):
        """按唯一具名控件处理肯定式单步指令。对歧义、否定或复合要求不猜目标。"""
        if not frame or not frame.autonomous or not frame.snapshot:
            return None
        from nowtime.application.actions.targets import bind_target, instruction
        from nowtime.core.observation import ActionParameterError

        action = instruction(text)
        if not action:
            return None
        try:
            bound = bind_target(frame.snapshot, action)
        except ActionParameterError:
            # 名称不在这一帧可能需要先导航或视觉定位，留给授权内的规划。
            return None
        if bound["type"] == "select" and frame.snapshot.controls[bound["id"] - 1].role == 50002:
            bound.update(type="set_checked", checked=True)
        return Plan(frame.snapshot, bound, desktop.describe(frame.snapshot, bound), direct=True)

    def capabilities(self):
        """声明普通窗口可执行的动作。"""
        return ("click", "type", "key", "scroll", "hscroll", "drag", "hover") + CONTROLS + REVIEWED

    def match(self, request, snapshot):
        """通用处理器仅在专用处理器均未认领后使用。"""
        kind = request.plan.action["type"]
        if request.foreground_control:
            # 前台权限独立于是否逐步确认。业务专用处理器已先行认领。
            return Match.OWNED
        if request.autonomous:
            window, _ = displays.bind(snapshot, request.plan.action)
            if desktop.is_browser(window):
                return Match.BLOCKED
        if (request.autonomous and kind in REVIEWED) or (not request.autonomous and kind in CONTROLS):
            return Match.BLOCKED
        if kind in ("scroll", "hscroll") and "id" in request.plan.action and not request.autonomous:
            return Match.BLOCKED
        if kind == "key" and ("id" in request.plan.action) != request.autonomous:
            return Match.BLOCKED
        return Match.OWNED

    def bind(self, request, snapshot):
        """确认原始快照与当前目标一致。"""
        if request.autonomous and snapshot.activity:
            original = request.plan.snapshot
            win, _ = displays.bind(original, request.plan.action)
            if ((original.activity and original.activity.blocks(win.hwnd, original.created))
                    or snapshot.activity.blocks(win.hwnd, original.created)):
                raise Takeover("目标窗口可能正被使用或输入状态不明，已让出操作，请核对当前状态。")
        if not verify_scene(request.plan, snapshot):
            raise DesktopError("画面或控件已改变，已撤销本步。请告诉我新的要求。")
        return request.plan

    def execute(self, request, context):
        """在实际窗口线程复核绑定，并按原授权选择输入方式。"""
        plan = request.plan
        window, action = displays.bind(plan.snapshot, plan.action)
        snap = displays.materialize(plan.snapshot, window, action, context)
        desktop._checkpoint(context)
        if request.foreground_control:
            from nowtime.adapters.windows.control import perform
            verified = perform(snap, action, context, navigation=(
                request.exact_toggle or (request.automatic and not request.autonomous)))
            if plan.direct and verified is not True:
                return context.accepted("本步已发出，尚未核实实际效果。")
            return context.accepted(verified=verified is True)
        if request.autonomous:
            verified = background.execute(snap, action, stop=context)
            if plan.direct:
                message = "已核实目标状态。" if verified is True else "已提交这一步，尚未核实实际效果。"
                return context.accepted(message, verified=verified is True)
            return context.accepted(verified=verified is True)
        else:
            desktop.execute(snap, action, stop=context, require_focus=True,
                            auto=request.automatic or request.exact_toggle)
        return context.accepted()
