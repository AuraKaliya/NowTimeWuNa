"""文件规划和实际提交共享的来源身份、对象类型及窗口绑定规则。"""

from dataclasses import dataclass, field

from nowtime.adapters.apps.explorer.description import ITEMS, single_name
from nowtime.adapters.windows import displays, foreground as d
from nowtime.core.actions import Plan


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


def _item(snap, index):
    """核对全局编号并找到它在所属窗口中的位置，保持两端独立。"""
    win, action = displays.bind(snap, {"type": "open", "id": index})
    node = d._control(win, action)
    if node.role not in ITEMS or not node.runtime_id or not single_name(node.name):
        raise d.ActionParameterError("请使用资源管理器文件列表中的项目编号。")
    return win, node


def endpoints(snap, action):
    """为文件请求分别绑定来源与目标，跨窗口时不合成跨窗鼠标事件。"""
    return tuple(_item(snap, action[key]) for key in ("id", "to_id") if key in action)
