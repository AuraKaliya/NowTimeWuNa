"""在当帧授权范围按名称寻址。只产生普通动作，不写入、不扩大权限。"""

import re

from nowtime.application.task_memory import owner
from nowtime.core.observation import ActionParameterError, DesktopError, _control
from nowtime.core.operations import CONTROLS


def observed(snapshot):
    """只公布当前可读的候选状态。真正可操作性还取决于应用提供者和接管检查。"""
    fields = {}
    for index, node in enumerate(snapshot.controls, 1):
        if node.blocked or not node.enabled or not node.runtime_id:
            continue
        if node.role == 50002 and node.checked is not None:
            key = "set_checked"
        elif node.role in (50007, 50013, 50019, 50024, 50029) and node.selected is not None:
            key = "select"
        elif node.role in (50015, 50016) and node.range_value is not None:
            key = "set_range"
        elif node.role == 50004:
            key = "key"
        else:
            key = None
        if key:
            fields.setdefault(key, []).append(index)
        if node.role in (50003, 50011, 50024) and node.expanded is not None:
            fields.setdefault("collapse" if node.expanded else "expand", []).append(index)
    return fields


def locate(snapshot, name, *, editing=False):
    """禁用和被遮挡的同名目标也参与歧义判断，绝不按顺序代选。"""
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ActionParameterError("请给出可见控件的完整名称。")
    hits = [i for i, node in enumerate(snapshot.controls, 1) if node.name == name]
    if editing and len(hits) > 1:
        # UIA 同时暴露编辑框及为它命名的静态文本。仅在同窗且其余项全是文本时消歧。
        window, _ = owner(snapshot, hits[0])
        if window is not None and all(owner(snapshot, i)[0] is window for i in hits):
            candidates = [i for i in hits if snapshot.controls[i - 1].role != 50020]
            if len(candidates) == 1 and snapshot.controls[candidates[0] - 1].role == 50004:
                hits = candidates
    if len(hits) > 1:
        raise DesktopError("有多个同名控件，请缩小共享范围或明确目标。")
    if not hits:
        raise ActionParameterError("未找到同名控件，请按最新画面核对目标。")
    ident = hits[0]
    node = _control(snapshot, {"type": "click", "id": ident})
    if not node.runtime_id:
        raise DesktopError("无法核对目标身份。")
    return ident


def bind_target(snapshot, action):
    """将单一名称引用转换为现有受控 id，继续走相同的身份与风险校验。"""
    if "target" not in action:
        return action
    if action.get("type") not in CONTROLS + ("key", "type", "hover", "click", "scroll", "hscroll") or (
            set(action) & {"id", "x", "y", "to_id", "to_x", "to_y"}):
        raise ActionParameterError("请只用一种定位方式指定普通控件。")
    result = dict(action)
    result["id"] = locate(snapshot, result.pop("target"), editing=action["type"] in ("type", "key"))
    return result


_VERBS = {"展开": "expand", "折叠": "collapse", "追加选择": "add_selection", "取消选择": "remove_selection",
          "悬停在": "hover", "选中": "select", "勾选": "set_checked", "取消勾选": "set_checked", "取消选中": "set_checked",
          "点击": "click", "单击": "click"}
_TEXT = {"全选": "ctrl+a", "移到开头": "home", "移到末尾": "end"}


def instruction(text):
    """按定稿提取目标与期望状态。复合句不得只做前半句。"""
    text = text.strip().rstrip("。！!")
    if re.search(r"取消操作|不要|别|如何|怎么|能否|能不能|是否|[?？,，；;、\n]|然后|并且|吗$", text):
        return None
    text = re.sub(r"^(?:请)?(?:帮我)?", "", text)
    plain = re.fullmatch(r"(" + "|".join(_VERBS) + r")(.{1,80})", text)
    number = re.fullmatch(r"(?:把|将)(.{1,80}?)(?:设为|调到|调整为)(-?\d{1,9}(?:\.\d{1,6})?)", text)
    editing = re.fullmatch(r"在(.{1,80}?)中(全选|移到开头|移到末尾)", text)
    entry = re.fullmatch(r"在(.{1,80}?)中输入“([^”]{1,200})”", text)
    scroll = re.fullmatch(r"(?:把|将)?(.{1,80}?)向([上下左右])滚动([1-6])格", text)
    if scroll:
        direction = scroll[2]
        name, action = scroll[1], {"type": "hscroll" if direction in "左右" else "scroll",
                                  "steps": int(scroll[3]) * (1 if direction in "上右" else -1)}
    elif plain:
        name, action = plain[2], {"type": _VERBS[plain[1]]}
        if action["type"] == "set_checked":
            action["checked"] = plain[1] == "勾选"
    elif number:
        name, action = number[1], {"type": "set_range", "value": float(number[2])}
    elif editing:
        name, action = editing[1], {"type": "key", "key": _TEXT[editing[2]]}
    elif entry:
        name, action = entry[1], {"type": "type", "text": entry[2]}
    else:
        return None
    return dict(action, target=name.strip().strip("「」“”"))
