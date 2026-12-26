"""把共享视图中的文件请求绑定到资源管理器项目。模型只提供当前帧的控件编号。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import PureWindowsPath

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import displays
from nowtime.adapters.apps.explorer import controls as explorer_controls
from nowtime.core.actions import Plan
from nowtime.adapters.apps.explorer.description import ITEMS, single_name

_MOVE = re.compile(
    r"(?:请)?(?:帮我)?(?:演示(?:一下)?)?(?:把|将)?(?P<source>.*?)"
    r"(?P<verb>复制|移动|移|拖动|拖放|拖|挪|放)(?:到|入|进|至)\s*(?P<dest>.+?)"
    r"(?:的?文件夹|目录)?(?:里面|里|中|内)?[。！!]?"
)
_RENAME = re.compile(r"(?:请)?(?:帮我)?(?:把|将)?(?P<source>.*?)重命名为(?P<name>.+?)[。！!]?")
_OPEN = re.compile(r"(?:请)?(?:帮我)?(?:点击|双击)?打开(?P<source>.*?)[。！!]?")
_SELECTED = {"", "它", "这个", "该文件", "这个文件", "选中项", "选中的文件", "选中的项目",
             "当前选中的文件", "这个文件夹", "选中的文件夹", "当前文件"}


@dataclass(frozen=True)
class SourceIdentity:
    """只在本次计划中保留已核实的 Shell 视图、路径和文件身份。"""

    pane: int
    path: str = field(repr=False)
    device: int
    inode: int
    size: int
    modified: int


@dataclass(frozen=True)
class NamedFile(Plan):
    """用户指定完整名称时独立绑定实际源文件，不扩展模型动作。"""

    identity: SourceIdentity = field(kw_only=True, repr=False)


def _name(text):
    """仅去掉口语中的引号与两侧空白，保留文件名内部空格。"""
    return text.strip().strip('「」“”"').strip()


def _item(snap, index):
    """核对全局编号并找到它在所属窗口中的位置，保持两端独立。"""
    win, action = displays.bind(snap, {"type": "open", "id": index})
    node = d._control(win, action)
    if node.role not in ITEMS or not node.runtime_id or not single_name(node.name):
        raise d.ActionParameterError("请使用资源管理器文件列表中的项目编号。")
    return win, node


def _visible(snap):
    """只在真实资源管理器窗口的可见控件内查找，不从截图猜测路径。"""
    owners = {}
    for i, node in enumerate(snap.controls, 1):
        if node.role not in ITEMS or not node.enabled:
            continue
        try:
            win, _ = _item(snap, i)
        except d.DesktopError:
            continue
        if win.hwnd not in owners:
            owners[win.hwnd] = explorer_controls.explorer(win)
        if owners[win.hwnd]:
            yield i, node


def _named_candidates(items, name):
    """优先匹配完整显示名。没有完整显示名时才允许核对少一个后缀的显示项。"""
    hits = [i for i, node in items if node.name.casefold() == name.casefold()]
    if hits:
        return hits
    stem = PureWindowsPath(name).stem.casefold()
    return [i for i, node in items if node.name.casefold() == stem]


def direct_plan(frame, words):
    """仅对已授权且定稿的单一文件请求做本机规划，复合任务留给模型。"""
    if not frame or not frame.snapshot or not frame.autonomous:
        return None
    words = words.strip()
    if re.search(r"不要|别|取消|能否|怎么|如何|[?？,，；;\n]|然后|并且|再把|之后|是否|吗[。！!]?$", words):
        return None
    move = _MOVE.fullmatch(words)
    rename = _RENAME.fullmatch(words)
    match = rename or move or _OPEN.fullmatch(words)
    if not match:
        return None
    source = _name(match["source"])
    if source.startswith(("请", "帮我", "演示", "先", "再")):
        return None
    items = list(_visible(frame.snapshot))
    if not items:
        return None
    named = bool(single_name(source) and PureWindowsPath(source).suffix)
    if source in _SELECTED:
        hits = [i for i, node in items if node.selected is True]
        if not hits:
            raise d.DesktopError("没有找到选中的文件，请选中一个项目或说出完整文件名。")
    else:
        hits = _named_candidates(items, source) if named else [
            i for i, node in items if node.name.casefold() == source.casefold()]
        if not hits:
            return None
    if len(hits) != 1:
        raise d.DesktopError("有多个可能的源项目，请指定文件和所在窗口。")
    action = {"type": "open", "id": hits[0]}
    demo = bool(move and "演示" in words[:match.start("source")])
    if rename:
        action.update(type="rename", name=_name(rename["name"]))
    elif move:
        tail = words[move.start("dest"):]
        raw = _name(tail.rstrip("。！!"))
        # 标点也可能是目录名的一部分。不能默默把「归档!」投递到「归档」。
        literal = _name(tail)
        if literal != raw and any(n.name.casefold() == literal.casefold() for _, n in items):
            raise d.DesktopError("目标名含有句尾标点，请用引号标明完整的目标文件夹名称。")
        dest = raw if any(n.name.casefold() == raw.casefold() for _, n in items) else _name(move["dest"])
        targets = [i for i, n in items if n.name.casefold() == dest.casefold()]
        if len(targets) > 1:
            raise d.DesktopError("有多个同名目标，请指定目标文件夹所在的窗口。")
        action["type"] = "copy" if move["verb"] == "复制" else "move"
        if action["type"] == "copy" and demo:
            raise d.DesktopError("复制可核对文件结果，暂不支持演示复制手势。")
        if targets:
            action["to_id"] = targets[0]
        elif single_name(dest) and not demo:
            # 用户明确给出的目录名可由本机核对，即使目标在列表可视范围外。
            action["folder"] = dest
        else:
            raise d.DesktopError("请让目标文件夹出现在共享的文件列表中。")
    snap = frame.snapshot
    summary = d.describe(snap, action)
    if named:
        from nowtime.adapters.apps.explorer import files

        win, item = _item(snap, hits[0])
        identity = files.confirm_source(win, item, source)
        return NamedFile(snap, action, summary, direct=True, demonstrate=demo, identity=identity)
    return Plan(snap, action, summary, direct=True, demonstrate=demo)


def from_drag(plan):
    """把文件列表两端明确的拖动绑定到 Shell 拖放，其他画布保留原执行路径。"""
    snap, a = plan.snapshot, plan.action
    if a["type"] != "drag":
        return plan
    ids = []
    for prefix in ("", "to_"):
        x, y = d._point(snap, a, prefix)
        hits = [
            i for i, node in enumerate(snap.controls, 1)
            if node.role in ITEMS and displays.inside((x, y), node.hit_box)
        ]
        if len(hits) != 1 or not explorer_controls.explorer(_item(snap, hits[0])[0]):
            return plan
        ids.append(hits[0])
    action = {"type": "move", "id": ids[0], "to_id": ids[1]}
    return replace(plan, action=action, summary=d.describe(snap, action), demonstrate=True)


def endpoints(snap, action):
    """为文件请求分别绑定来源与目标，跨窗口时不合成跨窗鼠标事件。"""
    return tuple(_item(snap, action[key]) for key in ("id", "to_id") if key in action)


def rebind(plan, fresh):
    """根据窗口和运行时身份重新定位，拒绝旧编号误指向其他项目。"""
    old = plan.snapshot
    if type(old) is not type(fresh) or getattr(old, "monitor", None) != getattr(fresh, "monitor", None):
        raise d.DesktopError("文件共享来源已改变。")
    action = plan.action.copy()
    for key, (win, item) in zip(("id", "to_id"), endpoints(old, action)):
        matches = []
        for i, node in enumerate(fresh.controls, 1):
            if node.runtime_id != item.runtime_id or node.name != item.name or node.role != item.role:
                continue
            new, target = _item(fresh, i)
            if (win.hwnd, win.pid, win.title, item.selected) == (new.hwnd, new.pid, new.title, target.selected):
                matches.append(i)
        if len(matches) != 1:
            raise d.DesktopError("文件或选中状态已改变，请核对当前选择。")
        action[key] = matches[0]
    if isinstance(plan, NamedFile):
        original = PureWindowsPath(plan.identity.path)
        candidates = _named_candidates(list(_visible(fresh)), original.name)
        if candidates != [action["id"]]:
            raise d.DesktopError("文件显示名已变化或重名，请确认源文件的完整名称。")
    return replace(plan, snapshot=fresh, action=action, summary=d.describe(fresh, action))
