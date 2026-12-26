"""固定单窗的纯视觉后台输入。只接受本轮已核实的像素区域，不解释模型回复。"""

import os
from dataclasses import replace

import win32con as wc
import win32gui as gui
import win32process
from PIL import Image

from nowtime.adapters.apps.browser import controls as browser, session
from nowtime.adapters.apps.explorer import controls as explorer
from nowtime.adapters.windows import background, canvas, controls, foreground as d, input_focus, window_tree, workspace_input
from nowtime.application.actions import pointer
from nowtime.core.observation import DesktopError, Snapshot, Takeover, contained, intersects


_TREE, _CELL, _PANE, _LIST_ITEM = 50023, 50024, 50032, 50007


def _same_nodes(before, after):
    """树单元格可能每次采样都重建。只忽略这一类非接收对象的编号变化，连焦点也须一致。"""
    if len(before) != len(after):
        return False
    for old, new in zip(before, after):
        if old.focused != new.focused:
            return False
        if old != new and not (old.role == _CELL and old.runtime_id and new.runtime_id
                               and replace(old, runtime_id=new.runtime_id) == new):
            return False
    return True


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
    if workspace_input.channel(stop) is None:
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
    nodes = d._scan(api, snap.hwnd, snap.rect, True, complete=True, stop=stop)
    if _guard(snap, stop).title != bound.title:
        raise DesktopError("窗口标题正在变化，请重新观察。")
    image = d._client_pixels(snap.hwnd, snap.rect)
    latest = d._scan(api, snap.hwnd, snap.rect, True, complete=True, stop=stop)
    if _guard(snap, stop).title != bound.title or not _same_nodes(nodes, latest):
        raise DesktopError("取景期间控件发生变化，请重新观察。")
    return image, nodes, bound


def read(snap, stop, satisfied=None):
    """只读取获准客户区。准备报告已满足时，用包围本次取景的完整控件读数检查反证。"""
    _scope(snap, stop)
    with d._session() as api:
        image, nodes, bound = _capture(api, snap, stop)
        if satisfied is not None:
            goal = getattr(stop, "visual_goal", None)
            if not goal or satisfied.role not in ("item", "toggle") or goal.kind != satisfied.role:
                raise DesktopError("视觉目标与授权不一致。")
            box = _region(bound, satisfied.box)
            _named_row(goal, box, _overlaps(box, nodes), nodes, satisfied=True)
        return image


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


def _icon_cell(box, cell):
    """只接受完整落在一个紧凑单元格中部的视觉图标，拒绝整行、边缘及片段。"""
    l, t, r, b = cell.box
    w, h = r-l, b-t
    x, y = _center(box)
    return (contained(box, cell.box) and min(w, h) >= 12 and max(w, h) <= 80
            and .65 <= w/h <= 1.5 and box[2]-box[0] >= w/3 and box[3]-box[1] >= h/3
            and abs(x-cell.center[0]) <= w/4 and abs(y-cell.center[1]) <= h/4)


def _tool_strip(panel, button):
    """工具箱应是足以容纳一列或一排同类按钮的窄条。"""
    a, b, c, e = panel.box
    l, t, r, bottom = button.box
    width, length = sorted((c-a, e-b))
    return (contained(button.box, panel.box) and length >= 2*width
            and length >= 3*max(r-l, bottom-t) and width <= 4*min(r-l, bottom-t))


def _icon_control(goal, box, overlaps, nodes):
    """仅否决视觉候选，控件几何不参与产生或调整坐标。"""
    panels = [n for n in nodes if n.role == _PANE and contained(box, n.box)]
    if goal.kind == "tool" and goal.result == "selected":
        buttons = [n for n in overlaps if n.role == controls.TOGGLE]
        if len(buttons) != 1:
            return None
        button = buttons[0]
        if button.name or button.checked is not False or not _icon_cell(box, button):
            return None
        l, t, r, b = button.box
        # 工具栏必须呈条状。列表项偶尔会虚报横跨整个边栏的范围，实际命中仍必须是工具。
        bars = [p for p in panels if _tool_strip(p, button)]
        if not bars:
            return None
        for item in overlaps:
            if item is button:
                continue
            a, y, c, end = item.box
            if (item.role != _LIST_ITEM or c-a < 5*(r-l) or end-y > 2*(b-t)
                    or any(contained(item.box, panel.box) for panel in bars)):
                return None
        return button
    elif goal.kind == "layer" and goal.result in ("hidden", "visible") and len(overlaps) == 2:
        tree, cell = sorted(overlaps, key=lambda node: node.role)
        if (tree.role == _TREE and not tree.name and cell.role == _CELL and cell.name == goal.target
                and _icon_cell(box, cell) and contained(cell.box, tree.box)
                and cell.box[0]-tree.box[0] <= (cell.box[2]-cell.box[0])/2
                and tree.box[2]-tree.box[0] >= 3*(cell.box[2]-cell.box[0])
                and any(contained(tree.box, p.box) for p in panels)):
            # 同一行的多个单元格可共享名称，另一行出现同名则无法唯一核实。
            if any(n.role == _CELL and n.name == cell.name and intersects(n.box, tree.box)
                   and not n.box[1] <= cell.center[1] < n.box[3] for n in nodes):
                return None
            return tree
    return None


def _named_row(goal, box, overlaps, nodes, *, satisfied=False):
    """统一检查条目身份。发出点击前应为相反状态，零输入验收则必须已是所需状态。"""
    item = goal.kind == "item"
    target = goal.target
    if (not target or goal.result not in (("selected",) if item else ("checked", "unchecked"))):
        raise DesktopError("视觉目标与授权不一致。")
    same = [n for n in nodes if n.name.casefold() == target.casefold()]
    if not overlaps and not same:
        return None, None  # 纯像素区域中没有控件可作为反证。
    if len(same) == 1:
        node = same[0]
        x, y = _center(box)
        l, t, r, b = node.box
        h = b - t
        if (node.name == target and node.runtime_id and sum(n.runtime_id == node.runtime_id for n in nodes) == 1
                and contained(box, node.box)
                and node in overlaps and abs(y - node.center[1]) <= h/4):
            if item and node.role == _LIST_ITEM and node.selected is satisfied:
                rest = [other for other in overlaps if other is not node]
                if not rest or (len(rest) == 1 and rest[0].role == 50008 and contained(node.box, rest[0].box)):
                    return node, replace(node, selected=True)
            wanted = goal.result == "checked"
            if (not item and node.role == controls.TOGGLE and len(overlaps) == 1
                    and node.checked is (wanted if satisfied else not wanted) and min(x-l, r-x) <= h):
                return node, replace(node, checked=wanted)
    raise DesktopError("视觉提名与可见控件身份、位置或状态不符，已停止操作。")


def _check_icon(api, snap, hwnd, point, expected):
    """实时命中必须就是同进程的稳定接收对象，禁止向上寻找可接受的祖先。"""
    if not expected.runtime_id:
        raise DesktopError("无法确认图标所在控件的身份。")
    hit = d._check_hit(api, point, expected, exact=True)
    controls.safe(hit)
    if expected.role == _LIST_ITEM:
        selected = hit.GetCurrentPropertyValueEx(d._UI.UIA_SelectionItemIsSelectedPropertyId, True)
        if selected is not expected.selected:
            raise DesktopError("项目选择状态已改变，请重新观察。")
    bounds = hit.CurrentBoundingRectangle
    native = controls.native(hit)
    if (hit.CurrentProcessId != snap.pid or native not in (0, hwnd)
            or (bounds.left, bounds.top, bounds.right, bounds.bottom) != expected.box):
        raise DesktopError("图标命中的控件或位置已变化。")
    return native, hit.CurrentClassName


def _overlaps(corridor, nodes):
    """只读和提交共用保护范围。先核对禁用及敏感容器，再提取独立的可见控件。"""
    nearby = [n for n in nodes if intersects(corridor, n.box)]
    if any(not n.enabled or n.blocked or controls.HIGH_IMPACT.search(n.name)
           or d._RISK.search(n.name) or d._SECRET.search(n.name) for n in nearby):
        raise DesktopError("此处存在独立控件或受限区域，已停止视觉操作。")
    return [n for n in nearby if n.role not in d._CONTAINERS]


def _receiver(api, snap, stop, nodes, first, last, purpose=None):
    """结构化控件和保护区域优先。起终点及拖动路径只接受同一自绘宿主。"""
    corridor = (min(first[0], last[0]), min(first[1], last[1]),
                max(first[2], last[2]), max(first[3], last[3]))
    overlaps = _overlaps(corridor, nodes)
    expected = outcome = None
    goal = getattr(stop, "visual_goal", None)
    if purpose in ("item", "toggle"):
        if not goal or purpose != goal.kind:
            raise DesktopError("视觉目标与授权不一致。")
        expected, outcome = _named_row(goal, first, overlaps, nodes)
    elif overlaps:
        if goal and purpose == goal.kind and purpose in ("tool", "layer"):
            expected = _icon_control(goal, first, overlaps, nodes)
        if not expected:
            raise DesktopError("此处存在独立控件或受限区域，已停止视觉操作。")
    start, end = _center(first), _center(last)
    binding = workspace_input.channel(stop)
    checks = {"verify": binding.component} if binding else {}
    hwnd = controls.recipient(snap, start, stop, **checks)
    if (controls.recipient(snap, end, stop, **checks) != hwnd
            or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid):
        raise DesktopError("视觉目标不属于同一授权窗口。")
    host = api.ElementFromHandle(hwnd)
    controls.safe(host)
    if host.CurrentControlType not in d._CONTAINERS or controls.native(host) not in (0, hwnd):
        raise DesktopError("此区域无法核实为自绘界面。")
    _visible(hwnd, start, end)
    checked = _check_icon(api, snap, hwnd, start, expected) if expected else None
    return hwnd, d._rect(hwnd), (tuple(host.GetRuntimeId() or ()), checked), outcome


class _Permit:
    """复用后台按下和拖动逻辑，在 begin_input 首次提交前追加现场复核。"""

    def __init__(self, stop, recheck):
        """等待和撤销始终沿用原会话信号。"""
        self.is_set, self.wait = stop.is_set, stop.wait
        self.stop, self.recheck = stop, recheck

    def before_write(self, *, check=None):
        """所有前置检查通过后才能将本步标记为可能已发出。"""
        self.recheck()
        if not self.stop.ctx or self.stop.ctx.submission != "未发出":
            raise DesktopError("本次视觉操作许可已失效或已使用。")
        if check is not None:
            # 先完成等待和委托对象复核，再采样点击的实际输入路由。
            # 原许可仍须在采样后核对接管历史、取消信号，最后占用提交权。
            check()
            d._checkpoint(self.stop)
        self.stop.before_write()


def _send(api, snap, stop, image, kind, first, last, purpose):
    """同一授权仅发送一项定向手势，拒绝旧帧、重放和跨控件拖动。"""
    fresh, nodes, bound = _capture(api, snap, stop)
    if not canvas._same(image, fresh):
        raise DesktopError("视觉目标所在画面已变，已停止旧计划。")
    receiver = _receiver(api, bound, stop, nodes, first, last, purpose)
    hwnd, rect, _, outcome = receiver
    start, end = _center(first), _center(last)

    binding = workspace_input.channel(stop)

    def in_progress():
        """移动过程中不复用静态图，逐段检查接管、弹窗和遮挡。"""
        _scope(snap, stop)
        (binding.component if binding else controls.guard)(bound, stop, hwnd)
        _unobstructed(snap)
        if d._rect(hwnd) != rect or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid:
            raise Takeover("视觉输入的接收窗口已改变。")
        _visible(hwnd, start, end)

    def recheck():
        """首次按下或滚动之前，确认等待期间屏幕和接收者均未变化。"""
        d._checkpoint(stop, .04)
        current, latest, live = _capture(api, snap, stop)
        if live.title != bound.title or not canvas._same(image, current) or not _same_nodes(nodes, latest):
            raise DesktopError("视觉目标已改变，未提交本步。")
        if _receiver(api, live, stop, latest, first, last, purpose) != receiver:
            raise Takeover("视觉目标的接收窗口已改变。")
        in_progress()

    permit = _Permit(stop, recheck)
    from nowtime.adapters.apps import inkscape
    inkscape.require_idle(bound)
    if binding:
        workspace_input.gesture(binding, bound, hwnd, permit, start, end, kind, recheck)
        return outcome
    ink = inkscape.owner(bound)
    if ink:
        if kind != "click":
            raise DesktopError("这个 Inkscape 窗口未核实后台滚动或拖动。")
        inkscape.select(bound, hwnd, start, permit, pointer.progress, ink, purpose)
    elif kind == "drag":
        background._drag(bound, hwnd, start, end, nodes, permit, check=in_progress)
    elif kind == "click":
        with input_focus.directed_click(hwnd) as click:
            canvas._select(bound, hwnd, start, click.wrap(permit), progress=click.progress(pointer.progress))
    else:
        # 滚轮可由默认过程向父窗转发，因此只允许完整授权的顶层客户区。
        if d.foreground_root(snap.hwnd) != snap.hwnd:
            raise DesktopError("此子窗口不支持独立后台滚动。")
        packed = background._packed(*start)
        delta = wc.WHEEL_DELTA if kind == "scroll_up" else -wc.WHEEL_DELTA
        d.begin_input(permit)
        background._message(hwnd, wc.WM_MOUSEWHEEL, (delta & 65535) << 16, packed)
    return outcome


def perform(snap, stop, image, kind, box, end_box=None, *, purpose=None):
    """仅返回提交后连续两次读取一致的变化画面。业务结果仍须由上层独立核实。"""
    _scope(snap, stop)
    from nowtime.adapters.apps.blender.input import pointer_limit
    binding = workspace_input.channel(stop)
    if not binding and (reason := pointer_limit(gui.GetClassName(d.foreground_root(snap.hwnd)), kind)):
        raise DesktopError(reason)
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
            before = None if binding else input_focus.require_background(root)
            try:
                expected = _send(api, snap, stop, image, kind, first, last, purpose if kind == "click" else None)
                previous = None
                for _ in range(10):
                    d._checkpoint(stop, .045)
                    current, nodes, _ = _capture(api, snap, stop)
                    if previous is not None and canvas._same(previous, current):
                        if expected and [n for n in nodes if n.runtime_id == expected.runtime_id
                                         or n.name.casefold() == expected.name.casefold()] != [expected]:
                            raise DesktopError("未核实同一控件的目标状态，本步不会重发。")
                        return current
                    previous = None if canvas._same(image, current) else current
                raise DesktopError("未取得稳定的视觉变化，结果待核实，本步不会重发。")
            finally:
                if binding:
                    binding.check(snap)
                else:
                    input_focus.verify(before, input_focus.current(), root)
    finally:
        d._actions.release()
