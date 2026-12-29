"""只连接获得明确授权的 Blender 视口。模型不能传递窗口、工程路径或脚本。"""

from __future__ import annotations

import re
from math import degrees
from dataclasses import replace
from contextlib import closing
from time import perf_counter

import pywintypes

from nowtime.adapters.apps.blender.nowtime_blender import Channel, transform_target, transformed, validate_pose
from nowtime.adapters.apps.blender.knowledge import PACK
from nowtime.adapters.apps.blender import examples, features, modeling, transforms
from nowtime.adapters.windows import foreground, input_focus, window_tree
from nowtime.core.observation import Capability, DesktopError

READ = "app_blender_inspect"
CHECK = "app_blender_render_check"
ON = "app_blender_stats_on"
OFF = "app_blender_stats_off"
VERIFY = "app_blender_mesh_check"
_CHANGED = "Blender 视口、操作权限或编辑状态已改变，已保留现状。"
_MODES = {"OBJECT": "物体", "EDIT": "编辑", "SCULPT": "雕刻", "POSE": "姿态",
          "WEIGHT_PAINT": "权重绘制", "TEXTURE_PAINT": "纹理绘制", "VERTEX_PAINT": "顶点绘制",
          "NONE": "没有活动物体"}


def _render_summary(info):
    """从只读授权的固定属性核对相机、尺寸和预计动画帧数，不执行渲染。"""
    bounds = {"x": (4, 65536), "y": (4, 65536), "percent": (1, 32767),
              "start": (0, 1048574), "end": (0, 1048574), "step": (1, 1048574)}
    if (not isinstance(info, dict) or type(info.get("camera")) is not bool
            or any(type(info.get(k)) is not int or not lo <= info[k] <= hi for k, (lo, hi) in bounds.items())
            or info["end"] < info["start"]):
        raise DesktopError(_CHANGED)
    camera = "已指定场景相机。" if info["camera"] else "未指定场景相机，若要从相机渲染，请先指定。"
    count = (info["end"] - info["start"]) // info["step"] + 1
    return (f"{camera}分辨率设置为 {info['x']} × {info['y']}，缩放 {info['percent']}%。"
            f"动画范围为 {info['start']} 至 {info['end']}，步长 {info['step']}，共 {count} 帧。")


def _selection_summary(pose):
    """仅在请求读取时报告已授权的固定数值，不泄露原物体名称。"""
    if not pose:
        raise DesktopError("原物体已不再单独选中或正在编辑，未读取新选区。")

    def triple(values):
        """按 X、Y、Z 顺序显示三轴数值。"""
        return "、".join(f"{v:.7g}" for v in values)

    return (f"选中物体的位置为 {triple(pose['location'])}（场景内部单位），"
            f"XYZ 欧拉角为 {triple(map(degrees, pose['angles']))} 度，比例为 {triple(pose['scale'])}。")


def _project(data, version):
    """计数不接受布尔、任意属性、场景名称或项目原文。兼容旧插件。"""
    facts = data.get("project")
    if facts is None:
        return ()
    fields = ("users", "linked", "modifiers", "arrays", "fixed")
    if (version[0] != 5 or not isinstance(facts, dict) or set(facts) != set(fields)
            or data["mode"] != "OBJECT" or not data["count"]):
        raise DesktopError(_CHANGED)
    users, linked, mods, arrays, fixed = (facts[field] for field in fields)
    if (type(users) is not int or not 1 <= users <= 10000000
            or type(mods) is not int or type(arrays) is not int or not 0 <= arrays <= mods <= 128
            or (linked is None) != (data["count"] > 4096)
            or linked is not None and (type(linked) is not int or not 1 <= linked <= min(data["count"], users))
            or fixed is not None and (type(fixed) is not int or arrays != 1 or not 1 <= fixed <= 10000000)):
        raise DesktopError(_CHANGED)
    return users, linked, mods, arrays, fixed


def project_notes(cap):
    """区分直接引用、修改器配置与可见几何。建议的验收不推断其它依赖不存在。"""
    if not cap.project:
        raise DesktopError("请在 Blender 5.x 的 NowTime 0.6.0 侧栏点「分享选中网格的关联计数」，保持选区。")
    users, linked, mods, arrays, fixed = cap.project
    scope = f"网格数据有 {users} 个用户。"
    if linked is None:
        scope += "场景超过 4096 个物体，未枚举场景内关联。"
    else:
        scope += f"本场景中有 {linked} 个物体直接引用该网格。"
    if arrays:
        scope += f"源物体上有 {mods} 个修改器，其中阵列 {arrays} 个。"
        scope += f"视口阵列设置为固定数量 {fixed}，含原件。" if fixed else "本次未确定有效重复数。"
    steps = ["先区分要改物体变换还是网格数据。"]
    if users > 1:
        steps.append("编辑共享网格可能影响多个使用者。若只改一件，先检查引用并在副本上隔离网格。")
    else:
        steps.append("当前网格只有一个用户，先检查是否有其它对象依赖其变换。")
    if arrays:
        steps.append("阵列由源物体生成。整体调整先核对源物体和偏移，单件调整先核实是否有独立对象。")
    return dict(name="网格关联与编辑影响", category="工程结构", purpose=scope, steps="".join(steps),
                check="分别回读目标、其它引用者和阵列的实际形状、数量及位置。核对受保护对象保持原状。",
                limits="计数不代表独立可见物体数。未检查其它场景、驱动、父子关系或完整求值结果。换选区后重新取证。")


def _decode(data):
    """只接受有时效、类型受限的本机状态。外部原始字符串一律不进模型。"""
    if (not isinstance(data, dict) or type(data.get("at")) is not float
            or not 0 <= perf_counter() - data["at"] < 0.75
            or not isinstance(data.get("identity"), str) or not re.fullmatch("[a-f0-9]{24}", data["identity"])
            or type(data.get("revision")) is not int or data["revision"] < 1
            or type(data.get("count")) is not int or not 0 <= data["count"] <= 10000000
            or not isinstance(data.get("mode"), str)
            or any(type(data.get(key)) is not bool for key in ("stats", "overlays", "writable"))):
        raise DesktopError(_CHANGED)
    mode = _MODES.get(data["mode"], "其他")
    state = "已开启" if data["stats"] else "已关闭"
    if not data["overlays"]:
        state += "，叠加层未显示"
    commands = (READ,)
    if data.get("render") is not None:
        if data["writable"]:
            raise DesktopError(_CHANGED)
        _render_summary(data["render"])
        commands += (CHECK,)
    writes = ()
    if data["writable"] and data["overlays"]:
        writes = (OFF if data["stats"] else ON,)
        commands += writes
    version = data.get("version", [0, 0])
    if not isinstance(version, list) or len(version) != 2 or any(type(i) is not int or not 0 <= i <= 99 for i in version):
        raise DesktopError(_CHANGED)
    scale = None
    paused = False
    selection, transform = data.get("selection", False), data.get("transform", False)
    if (type(selection) is not bool or type(transform) is not bool or type(data.get("modeling", False)) is not bool
            or (selection and data.get("modeling")) or (not selection and (transform or data.get("pose") is not None))):
        raise DesktopError(_CHANGED)
    design = data.get("parts") is not None
    if design and (selection or data.get("modeling") or data.get("result") is not None):
        raise DesktopError(_CHANGED)
    if selection or data.get("modeling") or design:
        scale = data.get("scale")
        if (version[0] != 5 or data["writable"] or data.get("render") is not None
                or type(data.get("ready")) is not bool or (scale is not None and
                (type(scale) not in (float, int) or not 1e-9 <= scale <= 1e9))):
            raise DesktopError(_CHANGED)
    if selection:
        pose = data.get("pose")
        if data.get("result") is not None or (data["ready"] and (not transform or not pose)):
            raise DesktopError(_CHANGED)
        if pose is not None:
            try:
                validate_pose(pose)
            except ValueError as exc:
                raise DesktopError(_CHANGED) from exc
            if data["mode"] != "OBJECT":
                raise DesktopError(_CHANGED)
        commands += (transforms.SELECTION,)
        if data["ready"]:
            writes = tuple(transforms.NAMES)
            commands += writes
            state += "。已允许变换授权时唯一选中的网格物体"
        elif not pose:
            paused = transform
            state += "。原物体未单独选中或正在编辑"
        elif transform:
            paused = True
            state += "。原物体正忙、已锁定或不支持独立变换"
        else:
            state += "。仅可读取选中物体的变换"
    output = ()
    if data.get("modeling"):
        if data["ready"] and data["mode"] in ("OBJECT", "NONE"):
            writes = tuple(modeling.NAMES)
            commands += writes
            state += "。已允许在 3D 游标处新增基础物体"
        else:
            paused = True
            state += "。当前模式或在途操作不允许新增物体"
        if data.get("result") is not None:
            result = data["result"]
            if (not isinstance(result, dict) or type(result.get("current")) is not bool
                    or type(result.get("uid")) is not int or result["uid"] <= 0
                    or not isinstance(result.get("id"), str) or not re.fullmatch("[a-f0-9]{32}", result["id"])):
                raise DesktopError(_CHANGED)
            output = (result["id"], result["uid"], result["current"])
            commands += (VERIFY,)
            state += "。最近新增物体的局部网格和位置" + ("仍吻合" if result["current"] else "待核对")
    if design:
        if data["ready"] and data["mode"] in ("OBJECT", "NONE"):
            output = features.inventory(data["parts"], data["count"])
            writes = (features.COMMAND,)
            commands += writes
            state += f"。允许设计本次新增部件，已核实 {len(output)} 件"
        else:
            paused = True
            state += "。请核对游标、编辑状态及本次新增部件"
    example = ()
    if data.get("example") is not None:
        sample = data["example"]
        shared_at = data.get("example_at", data["at"])
        if (not data.get("modeling") or not isinstance(sample, list) or len(sample) != 2
                or type(sample[0]) is not int or not 0 < sample[0] <= 1000000
                or type(shared_at) is not float or not 0 < shared_at <= data["at"]):
            raise DesktopError(_CHANGED)
        example = (sample[0],)
        if sample[1] is not None:
            if not isinstance(sample[1], dict):
                raise DesktopError(_CHANGED)
            mesh = dict(sample[1])
            shape = mesh.pop("shape", None)
            command = "app_blender_" + shape if type(shape) is str else ""
            if command not in modeling.NAMES or "type" in mesh:
                raise DesktopError(_CHANGED)
            modeling.spec(dict(type=command, **mesh))
            if data["at"] - shared_at <= 2:
                example = (sample[0], command, tuple(mesh.items()), shared_at)
    return Capability("Blender", data["identity"], data["revision"],
                      f"当前模式为{mode}，场景有 {data['count']} 个物体，视口统计{state}。", commands, writes,
                      version=tuple(version), unit_scale=scale, paused=paused, example=example,
                      project=_project(data, version), output=output)


def _verify(snap):
    """本机核对同一进程和主窗口，不能仅凭窗口标题连接。"""
    if (foreground.foreground_root(snap.hwnd) != snap.hwnd
            or foreground._target(snap.hwnd) != (snap.pid, snap.title)
            or window_tree.process(snap.pid)[1].casefold() != "blender"):
        raise DesktopError(_CHANGED)


class Blender:
    """按用户在软件内授予的范围读取视口、操作统计、创建网格或变换指定物体。"""

    name = "Blender"
    knowledge = PACK
    planner = features
    local_commands = tuple(modeling.NAMES) + tuple(transforms.NAMES) + (features.COMMAND,)
    teaching = "geometry"
    project_notes = staticmethod(project_notes)
    references = {".obj": examples.read_obj}
    relevance = staticmethod(modeling.relevance)
    produces = tuple(modeling.NAMES)
    revise = staticmethod(modeling.revise)
    suggest_parameters = staticmethod(modeling.suggest_parameters)
    reusable = tuple(modeling.NAMES) + (READ, CHECK)
    commands = {**{key: "创建" + name for key, name in modeling.NAMES.items()},
                **transforms.NAMES, features.COMMAND: "设计本次新增部件", transforms.SELECTION: "检查选中物体",
                VERIFY: "检查刚才创建的物体", READ: "检查 Blender 视口", CHECK: "检查 Blender 渲染设置",
                ON: "开启 Blender 视口统计", OFF: "关闭 Blender 视口统计"}

    def live_summary(self, cap, words):
        """共享视口摘要来自本轮插件采样，只展示已经读取的部分。"""
        if cap.project and re.search("网格|关联|共享|影响|阵列|独立|一起变", words):
            users, linked, _, arrays, fixed = cap.project
            count = f"场景内引用 {linked} 个" if linked is not None else "场景内引用数未知"
            extra = f" · 阵列设置 {fixed} 份" if fixed else (" · 阵列数值待查" if arrays else "")
            return f"网格用户数 {users} · {count}{extra}"
        if READ in cap.commands and (self.knowledge.select(cap, words) or "视口" in words or "场景" in words):
            return cap.state.split("。")[0]
        return ""

    def parse_local(self, snap, text):
        """只有选中 Blender 单窗或已取得专业能力时才匹配建模指令。"""
        cap = next((c for c in snap.capabilities if c.provider == self.name), None)
        if not cap and "blender" not in snap.title.casefold():
            return None
        if cap and features.COMMAND in cap.writes:
            return None
        return modeling.parse(text, cap) or transforms.parse(text, cap)

    def describe_local(self, action):
        """在预告中明确物体、尺寸和位置。"""
        if action["type"] == features.COMMAND:
            return features.describe(action)
        if action["type"] in transforms.NAMES:
            return transforms.label(transforms.spec(action))
        return "在 3D 游标处创建" + modeling.label(action)

    def apply_local(self, snapshot, capability, action, context):
        """执行限定的本机参数操作或已通过清单校验的单个部件操作。"""
        if action["type"] == features.COMMAND:
            return self._dispatch(snapshot, capability, features.COMMAND, context, part=features.unpack(action))
        if action["type"] in transforms.NAMES:
            return self._dispatch(snapshot, capability, action["type"], context, change=transforms.spec(action))
        return self._dispatch(snapshot, capability, action["type"], context, modeling.spec(action))

    def command(self, text):
        """只解析独立的、肯定式的完整指令。"""
        clean = re.sub(r" +", "", text.strip().rstrip("。！!")).casefold()
        return next((key for key, label in self.commands.items()
                     if key not in self.local_commands and clean == label.replace(" ", "").casefold()), None)

    def inspect(self, snapshot):
        """未开启插件的普通应用没有对应共享区，不尝试激活目标程序。"""
        try:
            # 首次编辑可在标题前增加未保存标记。只读复查仍须匹配原进程、软件和插件身份。
            with closing(Channel(snapshot.pid, snapshot.hwnd)) as channel:
                pid, title = foreground._target(snapshot.hwnd)
                if pid != snapshot.pid or not foreground.same_title(title, snapshot.title):
                    return None
                _verify(replace(snapshot, title=title))
                with channel.locked(5):
                    cap = _decode(channel.read())
                return cap
        except (OSError, DesktopError, pywintypes.error):
            return None

    def apply(self, snapshot, capability, command, context):
        """固定命令不能代替本机解析的用户建模参数。"""
        if command in self.local_commands:
            raise DesktopError("请直接说出建模要求。")
        return self._dispatch(snapshot, capability, command, context)

    def _dispatch(self, snapshot, capability, command, context, mesh=None, *, change=None, part=None):
        """写入时限定同一版本和物理视口，不激活应用，不接管系统键鼠。"""
        try:
            _verify(snapshot)
            with closing(Channel(snapshot.pid, snapshot.hwnd)) as channel:
                with channel.locked(30):
                    data = channel.read()
                    if (context.is_set() or _decode(data) != capability or command not in capability.commands
                            or data.get("request") is not None):
                        raise DesktopError(_CHANGED)
                    if command == READ:
                        return context.accepted(capability.state, verified=True)
                    if command == VERIFY:
                        if data["result"]["current"]:
                            return context.accepted("已核对上次新增物体的身份、局部网格和位置，仍与创建时一致。",
                                                    verified=True)
                        raise DesktopError("上次新增的物体可能已改变、被删除或正在编辑。已保留现场，没有重新创建。")
                    if command == CHECK:
                        return context.accepted(_render_summary(data["render"]), verified=True)
                    if command == transforms.SELECTION:
                        return context.accepted(_selection_summary(data.get("pose")), verified=True)
                    pose = data.get("pose")
                    if change:
                        try:
                            transform_target(pose, change)
                        except ValueError as exc:
                            raise DesktopError(str(exc)) from exc
                    input_focus.require_background(snapshot.hwnd)
                    before = input_focus.current()
                    until = perf_counter() + 0.8
                    data["request"] = dict(id=context.action_id, identity=capability.identity,
                                           revision=capability.revision, until=until)
                    if part is not None:
                        data["request"]["part"] = part
                    elif mesh is not None:
                        data["request"]["mesh"] = mesh
                    elif change is not None:
                        data["request"]["change"] = change
                    else:
                        data["request"]["stats"] = command == ON
                    context.before_write()
                    channel.write(data)
                result = self._wait(channel, capability, context, until, command == ON, mesh=mesh,
                                    pose=pose, change=change, part=part)
                input_focus.verify(before, input_focus.current(), snapshot.hwnd)
                return result
        except (OSError, pywintypes.error, ValueError) as exc:
            raise DesktopError("Blender 协作连接不可用，请检查视口。") from exc

    def _wait(self, channel, capability, context, until, wanted, *, mesh=None, pose=None, change=None, part=None):
        """只读等待原请求的回执。取消尚未受理的请求，不重发或恢复旧命令。"""
        while perf_counter() < until + 0.2:
            canceled = context.wait(0.02)
            try:
                with channel.locked(30) as opened:
                    data = opened.read()
                    if data.get("identity") != capability.identity:
                        break
                    ack = data.get("ack")
                    if ack == [context.action_id, True] and ack[1] is True:
                        current = _decode(data)
                        if part:
                            if not features.confirmed(capability, current, part):
                                break
                            return context.accepted(f"已核对部件「{part['id']}」和原有部件网格。", verified=True)
                        if change:
                            if (current.revision <= capability.revision or current.writes != capability.writes
                                    or current.unit_scale != capability.unit_scale
                                    or not transformed(pose, data.get("pose"), change)):
                                break
                            return context.accepted(f"已{transforms.label(change)}并核对变换。未保存工程。", verified=True)
                        if mesh is not None:
                            result = data.get("result")
                            if (not isinstance(result, dict) or result.get("id") != context.action_id
                                    or type(result.get("uid")) is not int or result["uid"] <= 0
                                    or result.get("current") is not True or result.get("mesh") != mesh
                                    or current.revision <= capability.revision):
                                break
                            key = "app_blender_" + mesh["shape"]
                            action = {k: v for k, v in mesh.items() if k != "shape"}
                            desc = modeling.label({"type": key, **action})
                            return context.accepted(f"已在 3D 游标处创建并核对{desc}（场景内部单位）。未保存工程。",
                                                    verified=True)
                        if data["stats"] is wanted and current.revision > capability.revision:
                            return context.accepted(current.state, verified=True)
                        break
                    if ack == [context.action_id, False] and ack[1] is False:
                        raise DesktopError(_CHANGED)
                    if canceled or perf_counter() >= until:
                        request = data.get("request")
                        if isinstance(request, dict) and request.get("id") == context.action_id:
                            data.pop("request")
                            opened.write(data)
                        break
            except TimeoutError:
                continue
        if part:
            raise DesktopError("部件操作结果未核实，请检查现场，勿重复创建或修改。")
        if change:
            raise DesktopError("物体变换结果未核实，请先检查选中物体，勿重复变换。")
        if mesh is not None:
            raise DesktopError("新增物体的结果未核实，请先检查场景，勿重复创建。")
        raise DesktopError("视口统计的实际状态未确认，请重新检查。")
