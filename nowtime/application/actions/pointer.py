"""会话中的独立虚拟鼠标。位置来自授权目标，按键状态来自实际发送的局部事件。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from nowtime.core import observation as d

from nowtime.core.actions import Position

MODES = {"desktop": "真实桌面", "preview": "监控预览", "hidden": "隐藏"}
_layers: set[int] = set()
_current = ContextVar("nowtime_virtual_pointer", default=None)


def register(hwnd, visible):
    """仅登记已排除采集且允许点击穿透的自有窗口，便于整屏忽略这个图层。"""
    if visible:
        _layers.add(hwnd)
    else:
        _layers.discard(hwnd)


def is_overlay(hwnd):
    """供采样线程判定自有指针，普通桌宠窗口仍按原规则遮罩。"""
    return hwnd in _layers


def position(snapshot, point, pressed=False):
    """将组合视图的拼接坐标还原到各自的物理窗口，保留负坐标。"""
    from nowtime.core.observation import Group

    x, y = point
    a, b, r, t = snapshot.rect
    ratio = ((x - a) / (r - a), (y - b) / (t - b))
    if isinstance(snapshot, Group):
        i = snapshot.owner_at(point)
        left, top = snapshot.clients[i].rect[:2]
        x, y = left + x, top + y - snapshot.offsets[i]
    return Position((x, y), ratio, pressed)


def route(plan):
    """从同一动作提取起点与终点，文件移动和画布拖动共用定位规则。"""
    s, action = plan.snapshot, plan.action
    if plan.object_action or action["type"] == "key":
        return None, None
    if "id" in action:
        start = position(s, d._control(s, action).center)
        if "to_id" in action:
            return start, position(s, d._control(s, {"type": "open", "id": action["to_id"]}).center)
        return start, start
    start = position(s, d._point(s, action))
    end = position(s, d._point(s, action, "to_")) if action["type"] == "drag" else start
    return start, end


class Mouse:
    """一个动作独占的虚拟指针，工作线程只发送普通状态，不访问 Qt。"""

    def __init__(self, plan, post, *, points=None):
        """绑定不可变的起点、终点和本轮接收者。"""
        self.start, self.end = points if points is not None else route(plan)
        self.current = self.start
        self.post = post

    def update(self, pos, pressed):
        """同步指针位置和按键状态，不修改真实鼠标。"""
        if pos is not None:
            self.current = Position(pos.physical, pos.preview, pressed)
            self.post("pointer", self.current)

    def at(self, fraction, pressed):
        """按实际拖动进度投影到桌面和预览。"""
        if self.start is None:
            return
        x, y = self.start.physical
        a, b = self.end.physical
        u, v = self.start.preview
        p, q = self.end.preview
        self.update(Position(
            (round(x + (a - x) * fraction), round(y + (b - y) * fraction)),
            (u + (p - u) * fraction, v + (q - v) * fraction),
        ), pressed)


@contextmanager
def tracking(plan, post):
    """在本次执行范围传递鼠标状态，异常或中断也释放本次按键。"""
    with _track(Mouse(plan, post)) as mouse:
        yield mouse


@contextmanager
def tracking_points(start, end, post):
    """视觉端口提供本机核实的精确像素，不经模型坐标往返。"""
    def publish(kind, position):
        """视觉动作占用逐步任务围栏，不占用前台操作队列。"""
        post("visual_pointer", position)

    try:
        with _track(Mouse(None, publish, points=(start, end))) as mouse:
            yield mouse
    finally:
        post("visual_pointer", None)


@contextmanager
def _track(mouse):
    """即使接管中断也结束本次指针状态。"""
    token = _current.set(mouse)
    try:
        mouse.update(mouse.start, False)
        yield mouse
    finally:
        if mouse.current and mouse.current.pressed:
            mouse.update(mouse.current, False)
        _current.reset(token)


def progress(fraction, pressed):
    """由定向输入与文件拖放模块报告实际经过的步骤。"""
    mouse = _current.get()
    if mouse is not None:
        mouse.at(fraction, pressed)
