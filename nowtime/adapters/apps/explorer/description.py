"""文件动作字段与文件夹名称的纯校验和说明。"""

from __future__ import annotations
import re
from pathlib import PureWindowsPath
from nowtime.core import observation as d


ITEMS = (50007, 50029)


def single_name(name):
    """限制本机短指令的相对目标为当前文件视图内的单层目录。"""
    path = PureWindowsPath(name)
    return bool(
        name and name not in (".", "..") and path.name == name and not path.is_reserved()
        and not name.endswith((".", " ")) and not re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
    )


def describe_file(snap, action):
    """检验文件操作的完整字段，生成可供复核的步骤说明。"""
    keys = set(action)
    source = d._control(snap, action)
    if source.role not in ITEMS:
        raise d.ActionParameterError("源项目需要文件列表中的控件编号。")
    if action["type"] == "open" and keys == {"type", "id"}:
        return f"打开「{source.name}」"
    if action["type"] == "rename" and keys == {"type", "id", "name"}:
        name = action["name"]
        if isinstance(name, str) and single_name(name) and len(name) <= 200:
            return f"将「{source.name}」重命名为「{name}」"
    if action["type"] in ("move", "copy"):
        verb = "移动" if action["type"] == "move" else "复制"
        if keys == {"type", "id", "to_id"}:
            index = d._integer(action, "to_id", 1, len(snap.controls))
            dest = d._control(snap, {"type": "open", "id": index})
            if dest.role not in ITEMS or action["id"] == action["to_id"]:
                raise d.ActionParameterError("to_id 需要另一个文件夹的控件编号。")
            return f"{verb}「{source.name}」到「{dest.name}」"
        if keys == {"type", "id", "folder"} and isinstance(action["folder"], str) and single_name(action["folder"]):
            return f"{verb}「{source.name}」到「{action['folder']}」"
    raise d.ActionParameterError("打开需提供 id，移动需提供 id 和文件夹 to_id。")
