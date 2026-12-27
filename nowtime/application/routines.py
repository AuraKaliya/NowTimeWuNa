"""用户主动保留的已核实专业操作。不保存对话、路径、画面、目标身份或历史授权。"""

from dataclasses import dataclass
from math import isfinite
import re

from nowtime.application.ports import settings
from nowtime.application.ports.registry import resolve
from nowtime.core.actions import Plan
from nowtime.core.observation import DesktopError


@dataclass(frozen=True)
class Routine:
    """同一专业指令保存一份常用参数，后一次明确保存会更新它。"""

    command: str
    version: tuple[int, int]
    edition: str
    scale: float | None
    values: tuple

    @property
    def action(self):
        """只从经验证的数字重建动作。"""
        return {"type": self.command, **dict(self.values)}

    def export(self):
        """不序列化对象、界面标签或用户原话。"""
        return [self.command, list(self.version), self.edition, self.scale, dict(self.values)]

    def plugin(self):
        """使用当前安装的插件校验版本、字段与参数上限。"""
        plugin = resolve("actions").objects.commands.get(self.command)
        if (not plugin or self.command not in getattr(plugin, "reusable", ())
                or self.edition != plugin.knowledge.edition or self.version[0] not in plugin.knowledge.majors):
            raise DesktopError("当前软件知识已更新，请重新核实并保存流程。")
        if self.command in getattr(plugin, "local_commands", ()):
            plugin.describe_local(self.action)
        elif self.values:
            raise DesktopError("固定流程不接受额外参数。")
        return plugin

    def describe(self):
        """显示可复用名称以及已经保存的精确参数。"""
        plugin = self.plugin()
        label = (plugin.describe_local(self.action) if self.values else plugin.commands[self.command])
        return f"{plugin.name} {self.version[0]}.{self.version[1]} · {label}"

    def matches(self, cap):
        """同一软件协议、主次版本和场景比例才能复用。"""
        return (cap.provider == self.plugin().name and cap.version == self.version
                and cap.unit_scale == self.scale and self.command in cap.commands)


def restore(records):
    """只加载已登记的固定项目。未知版本、无效数据不会进入模型或执行器。"""
    if not isinstance(records, list):
        return ()
    result = {}
    for item in records[:16]:
        if not isinstance(item, list) or len(item) != 5:
            continue
        key, version, edition, scale, values = item
        if (not isinstance(key, str) or not isinstance(version, list) or len(version) != 2
                or any(type(v) is not int or not 0 <= v <= 99 for v in version)
                or (scale is not None and (type(scale) not in (float, int) or not 1e-9 <= scale <= 1e9))
                or not isinstance(values, dict) or "type" in values or len(values) > 4
                or any(type(v) not in (float, int) or not -1e6 <= v <= 1e6 or not isfinite(v)
                       for v in values.values())):
            continue
        entry = Routine(key, tuple(version), edition, scale, tuple(values.items()))
        try:
            entry.plugin()
        except (DesktopError, KeyError, TypeError, ValueError):
            continue
        result[key] = entry
    return tuple(result.values())


def verified(plan, result):
    """仅在同一动作已经核实成功且插件明确支持时成为可保存候选。"""
    if (not plan.object_action or result.action_id != plan.action_id or result.error
            or result.effect != "已满足"):
        return None
    key = plan.action["type"]
    if sum(key in c.commands for c in plan.snapshot.capabilities) != 1:
        return None
    for cap in plan.snapshot.capabilities:
        if key in cap.commands:
            plugin = resolve("actions").objects.commands.get(key)
            if (key in getattr(plugin, "reusable", ()) and cap.provider == plugin.name
                    and (key not in cap.writes or result.submission == "已受理")):
                values = {k: v for k, v in plan.action.items() if k != "type"}
                valid = restore([[key, list(cap.version), plugin.knowledge.edition, cap.unit_scale, values]])
                return valid[0] if valid else None
    return None


def reuse(snap, text, entries):
    """只对完整的本机口令生成新计划，随后仍经现场绑定、接管和提交检查。"""
    match = re.fullmatch(r"使用常用流程\s*([1-9][0-9]?)", text.strip().rstrip("。！!"))
    if not match:
        return None
    index = int(match[1]) - 1
    if index >= len(entries):
        raise DesktopError("没有这条常用流程，请先查看常用流程。")
    item = entries[index]
    caps = [cap for cap in snap.capabilities if item.matches(cap)]
    if len(caps) != 1 or item.command not in caps[0].available(snap.activity):
        raise DesktopError("软件版本、场景单位、授权或输入状态不匹配，未执行常用流程。")
    return Plan(snap, item.action, resolve("actions").describe(snap, item.action), direct=True, object_action=True)


def manage(owner, text):
    """由主线程管理常用流程。保存失败时磁盘和本轮继续使用旧列表。"""
    command = text.strip().rstrip("。！!")
    delete = re.fullmatch(r"忘记常用流程\s*([1-9][0-9]?)", command)
    if not delete and command not in ("记住这次流程", "查看常用流程", "清除常用流程"):
        return None
    session = owner.session
    entries = list(session.routines)
    if command == "查看常用流程":
        return "\n".join(f"{i}. {item.describe()}" for i, item in enumerate(entries, 1)) or "没有已保存的常用流程。"
    if command == "记住这次流程":
        candidate = session.candidate
        if owner.working or owner.pending or not candidate:
            return "需要刚刚核实完成且支持复用的专业操作。"
        entries = [item for item in entries if item.command != candidate.command]
        entries.append(candidate)
        answer = f"已保存常用流程 {len(entries)} · {candidate.describe()}"
    elif delete:
        index = int(delete[1]) - 1
        if index >= len(entries):
            return "没有这条常用流程。"
        entries.pop(index)
        answer = "已忘记指定流程。"
    else:
        entries.clear()
        answer = "已清除常用流程。"
    from dataclasses import replace

    updated = [item.export() for item in entries]
    try:
        settings.save(replace(owner.cfg, routines=updated), owner.prefs_path)
    except OSError:
        return "无法保存常用流程，仍使用原设置。"
    session.routines = tuple(entries)
    owner.cfg.routines = updated
    if command != "记住这次流程":
        session.candidate = None
    return answer
