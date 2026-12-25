"""窗口操作适配。目标归属与真实写入分两次核对。"""

from dataclasses import replace
import re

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
    if request.autonomous:
        return None
    plan = request.plan
    window, action = displays.bind(plan.snapshot, plan.action)
    try:
        if request.automatic and win32gui.GetForegroundWindow() not in {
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
        text = text.strip().rstrip("。！!")
        if re.search(r"取消操作|不要|别|如何|怎么|能否|能不能|是否|[?？,，；;\n]|然后|并且|吗$", text):
            return None
        plain = re.fullmatch(r"(?:请)?(?:帮我)?(展开|折叠|追加选择|取消选择|悬停在)(.{1,80})", text)
        number = re.fullmatch(r"(?:请)?(?:帮我)?(?:把|将)(.{1,80}?)(?:设为|调到|调整为)(-?\d{1,9}(?:\.\d{1,6})?)", text)
        if not (plain or number):
            return None
        name = (plain[2] if plain else number[1]).strip().strip("「」“”")
        nodes = [(i, node) for i, node in enumerate(frame.snapshot.controls, 1)
                 if node.name == name and node.enabled and not node.blocked and node.runtime_id]
        if not nodes:
            return None
        if len(nodes) != 1:
            raise DesktopError("有多个同名控件，请缩小共享范围。")
        index, node = nodes[0]
        if number:
            if node.role not in (50015, 50016):
                return None
            action = {"type": "set_range", "id": index, "value": float(number[2])}
        else:
            kind = {"展开": "expand", "折叠": "collapse", "追加选择": "add_selection",
                    "取消选择": "remove_selection", "悬停在": "hover"}[plain[1]]
            action = {"type": kind, "id": index}
        return Plan(frame.snapshot, action, desktop.describe(frame.snapshot, action), direct=True)

    def capabilities(self):
        """声明普通窗口可执行的动作。"""
        return ("click", "type", "key", "scroll", "hscroll", "drag", "hover") + CONTROLS + REVIEWED

    def match(self, request, snapshot):
        """通用处理器仅在专用处理器均未认领后使用。"""
        kind = request.plan.action["type"]
        if (request.autonomous and kind in REVIEWED) or (not request.autonomous and kind in CONTROLS):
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
        if request.autonomous:
            verified = background.execute(snap, action, stop=context)
            if plan.direct and action["type"] in CONTROLS + ("hover",):
                message = "已核对控件状态。" if verified is True else "已请求悬停，尚未核实提示内容。"
                return context.accepted(message, verified=verified is True)
            return context.accepted(verified=verified is True)
        else:
            desktop.execute(snap, action, stop=context, require_focus=True,
                            auto=request.automatic or request.exact_toggle)
        return context.accepted()
