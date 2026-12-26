"""固定单窗的纯视觉后台输入。只接受本轮已核实的像素区域，不解释模型回复。"""

import os
from dataclasses import replace

import win32con as wc
import win32gui as gui
import win32process
from PIL import Image

from nowtime.adapters.apps.browser import controls as browser, session
from nowtime.adapters.apps.explorer import controls as explorer
from nowtime.adapters.windows import background, canvas, controls, foreground as d, input_focus, window_tree
from nowtime.application.actions import pointer
from nowtime.core.observation import DesktopError, Snapshot, Takeover, contained, intersects


def _scope(snap, stop):
    """只接纳原授权画面。新开启的专业对象权限也不能通过坐标使用。"""
    options, frame = stop.options, stop.frame
    source = options.source
    if (not getattr(options, "visual_explore", False) or not options.progressive
            or not options.autonomous or not options.operate or not source or not source.vision
            or source.follow or source.peers or source.monitor or not isinstance(snap, Snapshot)
            or snap is not frame.snapshot or not snap.image or not frame.autonomous
            or (source.hwnd, source.pid) != (snap.hwnd, snap.pid)
            or not d.same_title(source.title, snap.title) or snap.capabilities):
        raise DesktopError("视觉探索需要单独授权的固定窗口和当前画面。")
    stop.check(frame)
    latest = stop.session.feed.latest(max_age=1.5)
    current = latest.snapshot if latest else None
    if (not isinstance(current, Snapshot) or current.capabilities or not current.image
            or (current.hwnd, current.pid, current.rect) != (snap.hwnd, snap.pid, snap.rect)
            or not d.same_title(current.title, snap.title)):
        raise DesktopError("窗口、位置或可用操作已经变化，请重新观察。")


def _unobstructed(snap):
    """原窗口及其授权范围外的独立弹窗不能同时接收探索动作。"""
    root = d.foreground_root(snap.hwnd)
    popup = gui.GetWindow(root, wc.GW_ENABLEDPOPUP)
    if popup and popup != root and gui.IsWindowVisible(popup):
        raise DesktopError("应用已弹出独立窗口，已停止原窗口的视觉操作。")


def _guard(snap, stop):
    """复核原窗口的来源、后台归属、敏感标题和专门操作通道。"""
    _scope(snap, stop)
    pid, title = d._target(snap.hwnd)
    if (pid != snap.pid or not d.same_title(title, snap.title)
            or not d.same_title(title, stop.options.source.title) or d._rect(snap.hwnd) != snap.rect):
        raise DesktopError("视觉操作的目标窗口或位置已改变。")
    _unobstructed(snap)
    root = d.foreground_root(snap.hwnd)
    input_focus.require_background(root)
    if (d._SECRET.search(title) or d._RISK.search(title)
            or controls.HIGH_IMPACT.search(title) or browser.is_browser(snap)
            or session.find(snap.hwnd) or explorer.explorer(snap)
            or gui.GetClassName(root).lower() in ("#32770", "mozillawindowclass", "wordpadclass")):
        raise DesktopError("此窗口无法使用通用视觉操作，请使用原有操作入口。")
    d._checkpoint(stop)
    return snap if title == snap.title else replace(snap, title=title)


def _capture(api, snap, stop):
    """仅取选中客户区的物理像素，截图前后均检查敏感字段和可见控件。"""
    bound = _guard(snap, stop)
    process = window_tree.process(snap.pid)
    if getattr(stop.session, "visual_owner", None) not in (None, process):
        raise DesktopError("软件实例已变化，请重新授权。")
    if process[1].casefold() in {"firefox", "iexplore", "chrome", "msedge", "explorer"}:
        raise DesktopError("浏览器和文件窗口请使用专用操作入口。")
    nodes = d._scan(api, snap.hwnd, snap.rect, True)
    if len(nodes) >= 128:
        raise DesktopError("窗口可见控件过多，无法完整核实视觉操作区域。")
    if _guard(snap, stop).title != bound.title:
        raise DesktopError("窗口标题正在变化，请重新观察。")
    image = d._client_pixels(snap.hwnd, snap.rect)
    latest = d._scan(api, snap.hwnd, snap.rect, True)
    if _guard(snap, stop).title != bound.title or nodes != latest:
        raise DesktopError("取景期间控件发生变化，请重新观察。")
    return image, nodes, bound


def read(snap, stop):
    """取得本次视觉探索的原图，不触发鼠标事件或整屏回退。"""
    _scope(snap, stop)
    with d._session() as api:
        return _capture(api, snap, stop)[0]


def _region(snap, box):
    """只接受原图内左闭右开的整数候选框，将其平移至物理客户区。"""
    left, top, right, bottom = snap.rect
    if (type(box) is not tuple or len(box) != 4 or any(type(v) is not int for v in box)
            or not contained(box, (0, 0, right-left, bottom-top))
            or min(box[2]-box[0], box[3]-box[1]) < 3):
        raise DesktopError("视觉目标过小或位于共享范围之外。")
    return tuple(v + delta for v, delta in zip(box, (left, top, left, top)))


def _center(box):
    """对左右或上下均为偶数跨度的区域取中线右下方像素。"""
    x, y, r, b = box
    return (x+r)//2, (y+b)//2


def _only_marker(hit, hwnd, point):
    """仅穿过本进程已登记的透明虚拟指针，并核对其下方没有其它窗口遮住落点。"""
    if (not hit or not pointer.is_overlay(hit)
            or win32process.GetWindowThreadProcessId(hit)[1] != os.getpid()
            or not gui.GetWindowLong(hit, wc.GWL_EXSTYLE) & wc.WS_EX_TRANSPARENT):
        return False
    root = d.foreground_root(hwnd)
    for _ in range(128):
        hit = gui.GetWindow(hit, wc.GW_HWNDNEXT)
        if not hit:
            return False
        if hit == root:
            return True
        if gui.IsWindowVisible(hit) and not gui.IsIconic(hit) and controls.inside(gui.GetWindowRect(hit), point):
            return False
    return False


def _visible(hwnd, start, end):
    """系统命中仅用于排除遮挡，不能据此扩展接收窗口。"""
    count = 12
    for i in range(count+1 if start != end else 1):
        point = tuple(round(a + (b-a) * i / count) for a, b in zip(start, end))
        hit = gui.WindowFromPoint(point)
        if hit != hwnd and not _only_marker(hit, hwnd, point):
            raise DesktopError("视觉目标或路径已被遮挡，已暂停。")


def _receiver(api, snap, stop, nodes, first, last):
    """结构化控件和保护区域优先。起终点及拖动路径只接受同一自绘宿主。"""
    corridor = (min(first[0], last[0]), min(first[1], last[1]),
                max(first[2], last[2]), max(first[3], last[3]))
    for node in nodes:
        if intersects(corridor, node.box) and (node.role not in d._CONTAINERS or not node.enabled
                                               or node.blocked or controls.HIGH_IMPACT.search(node.name)):
            raise DesktopError("此处存在独立控件或受限区域，已停止视觉操作。")
    start, end = _center(first), _center(last)
    hwnd = controls.recipient(snap, start, stop)
    if (controls.recipient(snap, end, stop) != hwnd
            or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid):
        raise DesktopError("视觉目标不属于同一授权窗口。")
    host = api.ElementFromHandle(hwnd)
    controls.safe(host)
    if host.CurrentControlType not in d._CONTAINERS or controls.native(host) not in (0, hwnd):
        raise DesktopError("此区域无法核实为自绘界面。")
    _visible(hwnd, start, end)
    return hwnd, d._rect(hwnd), tuple(host.GetRuntimeId() or ())


class _Permit:
    """复用后台按下和拖动逻辑，在 begin_input 首次提交前追加现场复核。"""

    def __init__(self, stop, recheck):
        """等待和撤销始终沿用原会话信号。"""
        self.is_set, self.wait = stop.is_set, stop.wait
        self.stop, self.recheck = stop, recheck

    def before_write(self):
        """所有前置检查通过后才能将本步标记为可能已发出。"""
        self.recheck()
        if not self.stop.ctx or self.stop.ctx.submission != "未发出":
            raise DesktopError("本次视觉操作许可已失效或已使用。")
        self.stop.before_write()


def _send(api, snap, stop, image, kind, first, last):
    """同一授权仅发送一项定向手势，拒绝旧帧、重放和跨控件拖动。"""
    fresh, nodes, bound = _capture(api, snap, stop)
    if not canvas._same(image, fresh):
        raise DesktopError("视觉目标所在画面已变，已停止旧计划。")
    receiver = _receiver(api, bound, stop, nodes, first, last)
    hwnd, rect, _ = receiver
    start, end = _center(first), _center(last)

    def in_progress():
        """移动过程中不复用静态图，逐段检查接管、弹窗和遮挡。"""
        _scope(snap, stop)
        controls.guard(bound, stop, hwnd)
        _unobstructed(snap)
        if d._rect(hwnd) != rect or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid:
            raise Takeover("视觉输入的接收窗口已改变。")
        _visible(hwnd, start, end)

    def recheck():
        """首次按下或滚动之前，确认等待期间屏幕和接收者均未变化。"""
        d._checkpoint(stop, .04)
        current, latest, live = _capture(api, snap, stop)
        if live.title != bound.title or not canvas._same(image, current) or latest != nodes:
            raise DesktopError("视觉目标已改变，未提交本步。")
        if _receiver(api, live, stop, latest, first, last) != receiver:
            raise Takeover("视觉目标的接收窗口已改变。")
        in_progress()

    permit = _Permit(stop, recheck)
    if kind == "drag":
        background._drag(bound, hwnd, start, end, nodes, permit, check=in_progress)
    elif kind == "click":
        canvas._select(bound, hwnd, start, permit, progress=pointer.progress)
    else:
        # 滚轮可由默认过程向父窗转发，因此只允许完整授权的顶层客户区。
        if d.foreground_root(snap.hwnd) != snap.hwnd:
            raise DesktopError("此子窗口不支持独立后台滚动。")
        packed = background._packed(*start)
        delta = wc.WHEEL_DELTA if kind == "scroll_up" else -wc.WHEEL_DELTA
        d.begin_input(permit)
        background._message(hwnd, wc.WM_MOUSEWHEEL, (delta & 65535) << 16, packed)


def perform(snap, stop, image, kind, box, end_box=None):
    """仅返回提交后连续两次读取一致的变化画面。业务结果仍须由上层独立核实。"""
    _scope(snap, stop)
    channel = "scroll" if kind in ("scroll_up", "scroll_down") else kind
    if channel not in stop.options.visual_gestures:
        raise DesktopError("此窗口的该项后台手势尚未确认可用。")
    if (kind not in ("click", "scroll_up", "scroll_down", "drag")
            or (kind == "drag") != (end_box is not None)
            or not isinstance(image, Image.Image) or image.mode != "RGB"):
        raise DesktopError("视觉动作或参考画面无效。")
    first = _region(snap, box)
    last = first if end_box is None else _region(snap, end_box)
    if not d._actions.acquire(blocking=False):
        raise DesktopError("上一动作尚未结束。")
    try:
        with d._session() as api:
            root = d.foreground_root(snap.hwnd)
            before = input_focus.require_background(root)
            try:
                _send(api, snap, stop, image, kind, first, last)
                previous = None
                for _ in range(10):
                    d._checkpoint(stop, .045)
                    current, _, _ = _capture(api, snap, stop)
                    if previous is not None and canvas._same(previous, current):
                        return current
                    previous = None if canvas._same(image, current) else current
                raise DesktopError("未取得稳定的视觉变化，结果待核实，本步不会重发。")
            finally:
                input_focus.verify(before, input_focus.current(), root)
    finally:
        d._actions.release()
