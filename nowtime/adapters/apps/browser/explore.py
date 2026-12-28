"""协作浏览器中可见控件的 UIA 就绪检查与身份绑定。"""

from time import monotonic

from nowtime.adapters.apps.browser import controls
from nowtime.adapters.windows import controls as uia, foreground as d


_CHANGED = "页面、可见控件或输入条件已改变，请重新观察。"
_ROLES = {"button": 50000, "textbox": 50004}


def _ready_snapshot(api, hwnd, role, name, dispatch, wait):
    """浏览器首次启用 UIA 时仅返回工具栏。限时重查同一窗的缺项，不重试任何写入。"""
    until = monotonic() + 1.2
    while True:
        d._checkpoint(dispatch)
        try:
            snap = d._observe(api, hwnd, False, stop=dispatch)
        except d.FrameMoved:
            if monotonic() >= until:
                raise
            wait(80)
            continue
        uia.guard(snap, dispatch)
        if any(node.role == _ROLES[role] and node.name == name for node in snap.controls):
            return snap
        if monotonic() >= until:
            raise d.DesktopError(_CHANGED)
        wait(80)


def _bind(snap, api, role, name, stop):
    """按角色、名称及命中位置找到唯一 UIA 结点，排除浏览器工具栏和遮挡。"""
    matches = [node for node in snap.controls if node.role == _ROLES[role] and node.name == name]
    if len(matches) != 1:
        raise d.DesktopError(_CHANGED)
    control, = matches
    node = uia.find(api.ElementFromHandle(snap.hwnd), api, snap, control, stop)
    renderer = controls._renderer(api, node)
    hits = [n for n in snap.controls if controls._interactive(n) and uia.inside(n.box, control.center)]
    if hits != [control] or uia.recipient(snap, control.center, stop) != renderer:
        raise d.DesktopError(_CHANGED)
    return renderer, control
