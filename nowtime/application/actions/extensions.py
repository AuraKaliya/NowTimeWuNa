"""专用软件对象的只读发现和单次执行，不查询个人插件目录。"""

from __future__ import annotations

from dataclasses import replace
from time import monotonic

from nowtime.application.ports.actions import ObjectPlanner, ObjectPlugin
from nowtime.core.actions import Plan
from nowtime.core.observation import Capability, DesktopError, Group, Screen, Takeover


class Objects:
    """单窗显式授权。提供者负责软件语义，主体约束参数与生命期。"""

    def __init__(self, plugins: tuple[ObjectPlugin, ...]):
        """启动时一次登记，拒绝重名和覆盖现有窗口命令。"""
        self.plugins = tuple(plugins)
        self.commands = {}
        for plugin in self.plugins:
            for key in plugin.commands:
                if key in self.commands or not key.startswith("app_"):
                    raise ValueError("专用命令名称冲突。")
                self.commands[key] = plugin

    def callable_commands(self, cap, activity):
        """只列出可由普通模型独立提出的命令。参数化写入由正式原话重建。"""
        return tuple(key for key in cap.available(activity) if (plugin := self.commands.get(key))
                     and plugin.name == cap.provider and key not in getattr(plugin, "local_commands", ()))

    def planner(self, snap) -> tuple[ObjectPlanner, Capability] | None:
        """只有单窗、显式写入授权、当前可用且唯一的内置目录才能提供组合目标。"""
        if not snap or isinstance(snap, (Screen, Group)):
            return None
        found = []
        for cap in snap.capabilities:
            for key in cap.available(snap.activity):
                plugin = self.commands.get(key)
                planner = getattr(plugin, "planner", None)
                if (planner and planner.COMMAND == key and key in cap.writes and not cap.paused
                        and plugin.name == cap.provider and key in plugin.local_commands):
                    found.append((planner, cap))
        return found[0] if len(found) == 1 else None

    def observe(self, snap):
        """由观察线程只读调用。专业插件不扩大授权到整屏、组合或其它实例。"""
        if isinstance(snap, (Screen, Group)):
            return ()
        caps = []
        for plugin in self.plugins:
            try:
                cap = plugin.inspect(snap)
                if cap and cap.provider == plugin.name and all(key in plugin.commands for key in cap.commands):
                    caps.append(cap)
            except (DesktopError, OSError, ValueError):
                continue
        return tuple(caps)

    def guidance(self, cap, query):
        """知识仅从已装配插件检索。协议未知时仍允许原来已声明的旧命令。"""
        for plugin in self.plugins:
            pack = getattr(plugin, "knowledge", None)
            if plugin.name == cap.provider and pack and (flows := pack.select(cap, query)):
                return {"知识版本": pack.edition, "流程参考": flows}
        return {}

    def recognizes(self, action):
        """预留业务命令命名空间，未知命令也不能落入普通键鼠。"""
        name = action.get("type")
        return isinstance(name, str) and name.startswith("app_")

    def _find(self, snap, action):
        """固定命令不接受额外字段。用户直接给出的参数由对应插件二次校验。"""
        if (not snap or isinstance(snap, (Screen, Group))
                or not self.recognizes(action) or monotonic() - snap.created > 120):
            raise DesktopError("专用操作需要当前单窗观察及完整的固定命令。")
        key = action["type"]
        plugin = self.commands.get(key)
        caps = [cap for cap in snap.capabilities if key in cap.commands]
        if not plugin or len(caps) != 1 or caps[0].provider != plugin.name:
            raise DesktopError("此窗口没有启用该专业能力，请核对软件内的协作设置。")
        if key in getattr(plugin, "local_commands", ()):
            plugin.describe_local(action)
        elif set(action) != {"type"}:
            raise DesktopError("专业操作只接受当前固定命令。")
        return plugin, caps[0]

    def describe(self, snap, action):
        """仅从插件静态目录取得可读说明。"""
        plugin, _ = self._find(snap, action)
        if action["type"] in getattr(plugin, "local_commands", ()):
            return plugin.describe_local(action)
        return plugin.commands[action["type"]]

    def parse(self, frame, text):
        """正式指令可在本机处理，未定稿和被动提醒不能进入这里。"""
        if not frame or not frame.autonomous:
            return None
        return self.parse_final(frame.snapshot, text)

    def parse_final(self, snapshot, text):
        """普通对话和原生工具从同一份正式指令重建专业操作。"""
        for plugin in self.plugins:
            local = getattr(plugin, "parse_local", None)
            if local and (action := local(snapshot, text)):
                return Plan(snapshot, action, self.describe(snapshot, action),
                            direct=True, object_action=True)
            if key := plugin.command(text):
                action = {"type": key}
                summary = self.describe(snapshot, action)
                return Plan(snapshot, action, summary, direct=True, object_action=True)
        return None

    def bind(self, request, snapshot):
        """同一窗口、同一软件实例、同一对象修订，三个条件都需要满足。"""
        plan = request.plan
        old = plan.snapshot
        _, before = self._find(old, plan.action)
        if (plan.action["type"] in before.writes and
                (before.yielded or not old.activity or not snapshot.activity or old.activity.blocks(old.hwnd, old.created)
                 or snapshot.activity.blocks(old.hwnd, old.created))):
            raise Takeover("目标正被使用或输入状态不明，已让出控制。")
        if (request.autonomous and plan.action["type"] in before.writes
                and not isinstance(snapshot, (Screen, Group))
                and (old.hwnd, old.pid, old.title) == (snapshot.hwnd, snapshot.pid, snapshot.title)
                and any(cap.provider == before.provider and cap.identity == before.identity
                        and cap.revision > before.revision and cap.paused
                        and plan.action["type"] not in cap.writes for cap in snapshot.capabilities)):
            raise Takeover("原授权对象的状态已改变，已让出操作。请核对选区和编辑状态。")
        _, after = self._find(snapshot, plan.action)
        if (monotonic() - snapshot.created > 1.5 or (old.hwnd, old.pid, old.title) !=
                (snapshot.hwnd, snapshot.pid, snapshot.title)
                or before != after or not request.autonomous):
            raise DesktopError("软件对象或编辑状态已变，已保留现场。")
        return replace(plan, snapshot=snapshot)

    def execute(self, request, context):
        """保留原有执行许可、取消和结果契约。"""
        plan = request.plan
        plugin, cap = self._find(plan.snapshot, plan.action)
        if not request.autonomous or context.is_set():
            raise DesktopError("专用操作已停止。")
        if plan.action["type"] in getattr(plugin, "local_commands", ()):
            if not plan.direct:
                raise DesktopError("该操作需要用户明确给出参数。")
            return plugin.apply_local(plan.snapshot, cap, plan.action, context)
        return plugin.apply(plan.snapshot, cap, plan.action["type"], context)
