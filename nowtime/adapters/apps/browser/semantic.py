"""将模型指定的网页手势在本地绑定至授权帧。只计算提议，不发出输入。"""

import math
import re

from nowtime.adapters.apps.browser import controls
from nowtime.adapters.windows import controls as uia, foreground as d
from nowtime.core.observation import ActionParameterError, DesktopError, Group, Screen, contained, inside


def _viewport(snapshot):
    """即使没有 UIA Document，也只在当前独立窗口的唯一可见渲染区定位。"""
    candidates = []

    def collect(hwnd, _):
        """仅枚举指定窗口的子项，排除工具栏和停放的渲染区。"""
        if (controls.gui.IsWindowVisible(hwnd) and controls.gui.GetClassName(hwnd) == controls._RENDERER
                and d.within(snapshot.hwnd, hwnd)):
            candidates.append(hwnd)
        return True

    controls.gui.EnumChildWindows(snapshot.hwnd, collect, None)
    if len(candidates) != 1:
        raise DesktopError(controls.NOT_VISIBLE)
    renderer = candidates[0]
    rect = d._rect(renderer)
    if not contained(rect, snapshot.rect):
        raise DesktopError(controls.NOT_VISIBLE)
    return renderer, rect


def _drag(snapshot, api, action, renderer, viewport):
    """按当前提供者返回的上下限和滑块高度，求顶层水平滑块的有效行程。"""
    control = d._control(snapshot, action)
    left, top, right, bottom = control.box
    height = bottom - top
    if (control.role != 50015 or not control.name or not control.runtime_id or control.range_value is None
            or right - left < 3 * height or not contained(control.box, viewport)):
        raise DesktopError("请指定网页中可见且可读取数值的水平滑块。")
    node = uia.find(api.ElementFromHandle(snapshot.hwnd), api, snapshot, control, None)
    if controls._renderer(api, node) != renderer:
        raise DesktopError(controls.NOT_VISIBLE)
    provider = uia.pattern(node, "RangeValue")
    if not provider or provider.CurrentIsReadOnly:
        raise DesktopError("无法读取可操作的滑块范围。")
    lo, hi, current = provider.CurrentMinimum, provider.CurrentMaximum, provider.CurrentValue
    if (not all(math.isfinite(value) for value in (lo, hi, current, hi - lo))
            or not lo <= current <= hi or hi <= lo or current != control.range_value):
        raise DesktopError(uia.CHANGED)
    start = left + height / 2
    track = right - left - height
    y = (top + bottom) / 2
    return (start + track * ((current - lo) / (hi - lo)), y), (start + track * action["fraction"], y)


def _matches_words(snapshot, action, words):
    """只接受单条明确指令。模型不能更改方向、默认步长、滑块身份或目标比例。"""
    if not isinstance(words, str) or not words.strip() or len(words) > 240:
        return False
    text = re.sub(r"^(?:请)?(?:帮我)?", "", words.strip()).rstrip("。！!")
    if action["type"] == "page_scroll":
        if set(action) != {"type", "steps"} or type(action["steps"]) is not int:
            return False
        match = re.fullmatch(
            r"(?:(?:往|向)([上下])滚动(?:网页|页面)|(?:把|将)?(?:网页|页面)(?:往|向)([上下])滚动)"
            r"(?:\s*([1-6一二两三四五六])\s*格)?", text)
        if not match:
            return False
        amount = match[3] or "1"
        count = int(amount) if amount.isascii() else "一二三四五六".index(amount.replace("两", "二")) + 1
        return action["steps"] == (count if (match[1] or match[2]) == "上" else -count)
    if (set(action) != {"type", "id", "fraction"} or type(action["id"]) is not int
            or type(action["fraction"]) not in (int, float)):
        return False
    match = re.fullmatch(
        r"(?:拖动(.+?)|(?:把|将)?(.+?)拖动?)(?:到|至)\s*"
        r"(正?中间|中央|一半|(?:100|[1-9]?[0-9])[%％])", text)
    if not match:
        return False
    label, position = match[1] or match[2], match[3]
    fraction = int(position[:-1]) / 100 if position[-1] in "%％" else .5
    hits = [i for i, n in enumerate(snapshot.controls, 1) if n.role == 50015 and n.name
            and label in (n.name, n.name + "滑块")]
    return hits == [action["id"]] and action["fraction"] == fraction


def prepare_semantic(snapshot, action, words=None):
    """保留本地画面供正式执行器重验。模型仅能指定滚动量或滑块编号与目标比例。"""
    kind = action.get("type")
    if (kind not in ("page_scroll", "drag_slider", "click") or isinstance(snapshot, (Screen, Group))
            or not controls.is_browser(snapshot)):
        return None
    if kind == "click":
        if not words or set(action) != {"type", "id"}:
            return None
        target = d._control(snapshot, action)
        if (target.role != 50000 or not target.name or sum(n.name == target.name for n in snapshot.controls) != 1
                or not re.fullmatch(r"(?:请)?(?:点击|单击)(?:网页|页面)(?:中|里|上)?的?" + re.escape(target.name)
                                    + r"[。！!]?", words.strip())):
            return None
        controls._managed(snapshot, None)
        return action
    if words is not None and not _matches_words(snapshot, action, words):
        return None
    if not snapshot.image:
        raise DesktopError("网页手势需要授权窗口的本地画面。")
    if kind == "page_scroll":
        if set(action) != {"type", "steps"} or not d._integer(action, "steps", -6, 6):
            raise ActionParameterError("请指定非零的网页滚动格数。")
    elif (set(action) != {"type", "id", "fraction"} or type(action["fraction"]) not in (int, float)
          or not 0 <= action["fraction"] <= 1):
        raise ActionParameterError("请指定滑块编号和 0 至 1 的目标比例。")
    browser = controls._managed(snapshot, None)
    if ((browser.hwnd, browser.pid) != (snapshot.hwnd, snapshot.pid) or browser.closed.is_set()
            or browser.stalled or not browser.ready.is_set() or browser.navigated_at >= snapshot.created):
        raise DesktopError(controls.NOT_VISIBLE)
    with d._session() as api:
        uia.guard(snapshot, None)
        renderer, viewport = _viewport(snapshot)
        if kind == "page_scroll":
            x, y, r, b = viewport
            points = [((x + r) / 2, (y + b) / 2)]
            result = {"type": "scroll", "steps": action["steps"]}
        else:
            points = _drag(snapshot, api, action, renderer, viewport)
            result = {"type": "drag"}
        left, top, right, bottom = snapshot.rect
        for prefix, (x, y) in zip(("", "to_"), points):
            # 与 _point 使用相同的闭区间长度，量化后不能舍入到相邻控件或工具栏。
            result[prefix + "x"] = round((x - left) * 1000 / (right - left - 1))
            result[prefix + "y"] = round((y - top) * 1000 / (bottom - top - 1))
            point = d._point(snapshot, result, prefix)
            if kind == "drag_slider" and not inside(point, d._control(snapshot, action).box):
                raise DesktopError("滑块位置无法精确换算，请放大页面后重新观察。")
            if not inside(point, viewport) or uia.recipient(snapshot, point, None) != renderer:
                raise DesktopError(controls.NOT_VISIBLE)
        return result
