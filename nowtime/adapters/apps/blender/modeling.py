"""仅接受用户正式输入的参数。模型、网页和工程不能传入脚本或任意属性。"""

import re

from nowtime.adapters.apps.blender.nowtime_blender import geometry
from nowtime.core.observation import DesktopError

CYLINDER = "app_blender_cylinder"
CUBE = "app_blender_cube"
SPHERE = "app_blender_sphere"
NAMES = {CYLINDER: "圆柱体", CUBE: "立方体", SPHERE: "球体"}
_SHAPES = {CYLINDER: "cylinder", CUBE: "cube", SPHERE: "sphere"}
_ADD = re.compile(r"(?:请)?(?:帮我)?(?:在Blender里?)?(?:新建|创建|添加|建|做)(?:一个|个|1个)?"
                  r"(圆柱体?|立方体|正方体|球体?|UV球)(.*)", re.I)
_PARAMETER = re.compile(r"(半径|直径|高(?:度)?|顶点数?|边长)(?:为|是|=)?"
                        r"([0-9]{1,6}(?:\.[0-9]{1,6})?)(毫米|厘米|米|mm|cm|m)?", re.I)
_UNIT = {"毫米": 0.001, "厘米": 0.01, "米": 1, "mm": 0.001, "cm": 0.01, "m": 1}


def spec(action):
    """校验封闭参数并生成插件两侧共享的几何描述。"""
    shape = _SHAPES[action["type"]]
    values = {k: v for k, v in action.items() if k != "type"}
    if "shape" in values:
        raise DesktopError("不能指定额外的形体参数。")
    result = dict(shape=shape, **values)
    try:
        geometry(result)
    except ValueError as exc:
        raise DesktopError(str(exc)) from exc
    return result


def label(action):
    """汇报已校验的参数，默认单位为 Blender 内部单位。"""
    spec(action)
    name = NAMES[action["type"]]
    if "size" in action:
        return f"{name}，边长 {action['size']:g}"
    text = f"{name}，半径 {action['radius']:g}"
    if "height" in action:
        text += f"，高 {action['height']:g}，{action['segments']} 边"
    return text


def parse(text, capability):
    """仅处理独立的肯定式创建要求，未指定尺寸时使用常规默认值。"""
    words = re.sub(r"\s+", "", text.strip().rstrip("。！!"))
    match = _ADD.fullmatch(words)
    if not match or re.search(r"不要|取消|别|[?？]|吗$|怎么|如何|演示", words):
        return None
    name, tail = match.groups()
    key = CYLINDER if name.startswith("圆柱") else CUBE if name in ("立方体", "正方体") else SPHERE
    if capability and capability.paused:
        raise DesktopError("Blender 的新增基础物体权限已开启。请先结束编辑或局部视图等操作，本次没有新增物体。")
    if not capability or key not in capability.commands:
        raise DesktopError("请在 Blender 5.x 的 3D 视口按 N，进入 NowTime，选择“共享并允许新增基础物体”。"
                           "请保持物体模式，退出局部视图和正在进行的操作，再共享该主窗口。")
    values = {CYLINDER: dict(radius=1, height=2, segments=32), CUBE: dict(size=2), SPHERE: dict(radius=1)}[key]
    seen = set()
    while tail:
        item = _PARAMETER.match(tail.lstrip("，,、"))
        if not item:
            raise DesktopError("请单独说明形体和尺寸，例如“建一个圆柱体，半径2，高4，顶点数32”。")
        tail = item.string[item.end():]
        param, raw, unit = item.groups()
        field = {"半径": "radius", "直径": "radius", "边长": "size", "高": "height",
                 "高度": "height", "顶点": "segments", "顶点数": "segments"}[param]
        if field not in values or field in seen:
            raise DesktopError("形体参数不适用或重复，请核对尺寸。")
        seen.add(field)
        value = float(raw)
        if field == "segments":
            if unit or not raw.isdecimal():
                raise DesktopError("顶点数需要整数。")
            value = int(raw)
        if unit:
            if not capability.unit_scale:
                raise DesktopError("场景尚未启用公制单位，请确认场景单位或使用无单位数值。")
            value *= _UNIT[unit.casefold()] / capability.unit_scale
        values[field] = value / 2 if param == "直径" else value
    action = {"type": key, **values}
    spec(action)
    return action
