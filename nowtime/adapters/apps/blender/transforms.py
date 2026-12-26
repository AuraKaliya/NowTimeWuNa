"""从用户原话提取单次变换，不能以模型参数覆盖已授权的物体或场景。"""

import re

from nowtime.adapters.apps.blender import modeling
from nowtime.adapters.apps.blender.nowtime_blender import validate_transform
from nowtime.core.observation import DesktopError

SELECTION = modeling.SELECTION
ROTATE = "app_blender_rotate"
TRANSLATE = "app_blender_translate"
SCALE = "app_blender_scale"
NAMES = {ROTATE: "旋转选中物体", TRANSLATE: "移动选中物体", SCALE: "缩放选中物体"}
_KINDS = {ROTATE: "rotate", TRANSLATE: "translate", SCALE: "scale"}
_SHAPE = r"(立方体|正方体|网格物体|网格|物体|对象|模型)"
_TARGET = r"(?:把|将)?(?:当前)?(?:已)?(?:选中|选择)的?" + _SHAPE + r"[,，]?"
_VALUE = r"([+-]?[0-9]{1,6}(?:\.[0-9]{1,6})?)"
_ROTATE = re.compile(r"(?:绕|沿)(?:世界|全局)?([XYZ])轴?(?:旋转|转动|转)" + _VALUE + r"(?:度|°)", re.I)
_MOVE = re.compile(r"沿(?:世界|全局)?([XYZ])轴?(?:平移|移动)" + _VALUE + r"(毫米|厘米|米|mm|cm|m)?", re.I)
_SCALE = re.compile(r"(?:缩放|放大)到(?:原来|当前)?的?" + _VALUE + r"倍")
_CHANGE = re.compile(r"旋转|转向|转个向|转个方向|转一转|换个朝向|换个方向|转一?下|转动|转(?=[+-]?[0-9])|移动|挪动|平移|放大|缩小|缩放|改尺寸|改大小|改成|删除|复制|移除|上色|改材质")
_HINT = "请单独说明选中物体的变换，例如“把选中的物体绕 Z 轴旋转 45 度”“将选中物体沿 X 轴移动 2”或“把选中物体缩放到原来的 2 倍”。"


def spec(action):
    """只允许轴、数量和物体形状要求，插件另一端使用相同的校验器。"""
    if set(action) != {"type", "axis", "value", "cube"}:
        raise DesktopError(_HINT)
    result = dict(kind=_KINDS[action["type"]], axis=action["axis"], value=action["value"], cube=action["cube"])
    try:
        validate_transform(result)
    except ValueError as exc:
        raise DesktopError(str(exc)) from exc
    return result


def label(change):
    """明确相对变换基准和单位。"""
    target = "选中立方体" if change["cube"] else "选中物体"
    axis, value = change["axis"], change["value"]
    if change["kind"] == "rotate":
        return f"将{target}绕过自身原点的世界 {axis} 轴旋转 {value:g} 度"
    if change["kind"] == "translate":
        return f"将{target}沿世界 {axis} 轴平移 {value:g} 个场景内部单位"
    return f"将{target}等比缩放到当前的 {value:g} 倍"


def parse(text, capability):
    """物体必须明确绑定到选中项。模糊指代、未知参数和组合要求都不能降级到坐标点击。"""
    words = modeling.instruction(text)
    if re.fullmatch(r"(?:检查|查看|读取)(?:当前)?选中的?物体(?:的?(?:位置|角度|朝向|比例|缩放|变换|旋转角度))?", words):
        if not capability or SELECTION not in capability.commands:
            raise DesktopError("请在 NowTime 侧栏选择“只读共享选中物体的变换”，再单独共享该主窗口。")
        return {"type": SELECTION}
    if not _CHANGE.search(words):
        return None
    if "视角" in words or "视图" in words or "视口" in words:
        raise DesktopError("暂不支持后台旋转视角。没有修改场景物体。")
    if not re.search(_SHAPE + r"|圆柱|球体|圆锥|几何体", words):
        return None
    target = re.match(_TARGET, words)
    if "转个向" in words or "转向" in words or ("转" in words and not re.search(r"[XYZ]", words, re.I)):
        raise DesktopError("你想转动选中的物体，还是换个视角？转动物体请指定轴和角度，例如“把选中的立方体绕 Z 轴旋转 45 度”。")
    if not target:
        raise DesktopError(_HINT)
    rest = words[target.end():]
    if match := _ROTATE.fullmatch(rest):
        key, axis, value = ROTATE, match[1].upper(), float(match[2])
    elif match := _MOVE.fullmatch(rest):
        key, axis, value = TRANSLATE, match[1].upper(), float(match[2])
        if capability and key in capability.commands:
            value = modeling.internal_units(value, match[3], capability)
    elif match := _SCALE.fullmatch(rest):
        key, axis, value = SCALE, "XYZ", float(match[1])
        if rest.startswith("放大") and value <= 1:
            raise DesktopError("放大时请指定大于 1 的目标倍数。")
    else:
        raise DesktopError(_HINT)
    if capability and capability.paused and SELECTION in capability.commands:
        raise DesktopError("原物体已改变或暂不可编辑，请核对选区、物体模式、锁定和正在进行的操作。未变换物体。")
    if not capability:
        raise DesktopError(modeling.NOT_CONNECTED)
    if key not in capability.commands:
        raise DesktopError("修改已有物体需要单独的变换权限。请使用 Blender 插件 0.4.0 或更新版本，"
                           "只选中一个网格，在 NowTime 侧栏选择“共享并允许变换选中物体”，再单独共享该主窗口。")
    action = dict(type=key, axis=axis, value=value, cube=target[1] in ("立方体", "正方体"))
    spec(action)
    return action
