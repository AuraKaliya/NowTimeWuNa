"""只连接获得明确授权的 Blender 视口。模型不能传递窗口、工程路径或脚本。"""

from __future__ import annotations

import re
from contextlib import closing
from time import perf_counter

import pywintypes

from nowtime.adapters.apps.blender.nowtime_blender import Channel
from nowtime.adapters.apps.blender.knowledge import PACK
from nowtime.adapters.windows import foreground, input_focus, window_tree
from nowtime.core.observation import Capability, DesktopError

READ = "app_blender_inspect"
CHECK = "app_blender_render_check"
ON = "app_blender_stats_on"
OFF = "app_blender_stats_off"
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
    return Capability("Blender", data["identity"], data["revision"],
                      f"当前模式为{mode}，场景有 {data['count']} 个物体，视口统计{state}。", commands, writes,
                      version=tuple(version))


def _verify(snap):
    """本机核对同一进程和主窗口，不能仅凭窗口标题连接。"""
    if (foreground.foreground_root(snap.hwnd) != snap.hwnd
            or foreground._target(snap.hwnd) != (snap.pid, snap.title)
            or window_tree.process(snap.pid)[1].casefold() != "blender"):
        raise DesktopError(_CHANGED)


class Blender:
    """读取模式和物体数，可选设置当前视口的统计开关。"""

    name = "Blender"
    knowledge = PACK
    commands = {READ: "检查 Blender 视口", CHECK: "检查 Blender 渲染设置",
                ON: "开启 Blender 视口统计", OFF: "关闭 Blender 视口统计"}

    def command(self, text):
        """只解析独立的、肯定式的完整指令。"""
        clean = re.sub(r" +", "", text.strip().rstrip("。！!")).casefold()
        return next((key for key, label in self.commands.items()
                     if clean == label.replace(" ", "").casefold()), None)

    def inspect(self, snapshot):
        """未开启插件的普通应用没有对应共享区，不尝试激活目标程序。"""
        try:
            with closing(Channel(snapshot.pid, snapshot.hwnd)) as channel:
                _verify(snapshot)
                with channel.locked(5):
                    cap = _decode(channel.read())
                return cap
        except (OSError, DesktopError, pywintypes.error):
            return None

    def apply(self, snapshot, capability, command, context):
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
                    if command == CHECK:
                        return context.accepted(_render_summary(data["render"]), verified=True)
                    input_focus.require_background(snapshot.hwnd)
                    before = input_focus.current()
                    until = perf_counter() + 0.8
                    data["request"] = dict(id=context.action_id, identity=capability.identity, stats=command == ON,
                                           revision=capability.revision, until=until)
                    context.before_write()
                    channel.write(data)
                result = self._wait(channel, capability, context, until, command == ON)
                input_focus.verify(before, input_focus.current(), snapshot.hwnd)
                return result
        except (OSError, pywintypes.error, ValueError) as exc:
            raise DesktopError("Blender 协作连接不可用，请检查视口。") from exc

    def _wait(self, channel, capability, context, until, wanted):
        """只读等待原请求的回执。取消尚未受理的请求，不重发或恢复旧命令。"""
        while perf_counter() < until + 0.2:
            canceled = context.wait(0.02)
            try:
                with channel.locked(30) as opened:
                    data = opened.read()
                    if data.get("identity") != capability.identity:
                        break
                    if data.get("ack") == [context.action_id, True]:
                        current = _decode(data)
                        if data["stats"] is wanted and current.revision > capability.revision:
                            return context.accepted(current.state, verified=True)
                        break
                    if data.get("ack") == [context.action_id, False]:
                        raise DesktopError(_CHANGED)
                    if canceled or perf_counter() >= until:
                        request = data.get("request")
                        if isinstance(request, dict) and request.get("id") == context.action_id:
                            data.pop("request")
                            opened.write(data)
                        break
            except TimeoutError:
                continue
        raise DesktopError("视口统计的实际状态未确认，请重新检查。")
