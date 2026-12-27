"""仅接受用户正式输入的参数。模型、网页和工程不能传入脚本或任意属性。"""

import re

from nowtime.adapters.apps.blender.nowtime_blender import geometry
from nowtime.core.observation import DesktopError

CYLINDER = "app_blender_cylinder"
CUBE = "app_blender_cube"
SPHERE = "app_blender_sphere"
SELECTION = "app_blender_selection"
NOT_CONNECTED = "当前未取得 Blender 插件连接。请在视口按 N 检查 NowTime 侧栏，单独共享该主窗口并关闭弹窗跟随。"
NAMES = {CYLINDER: "圆柱体", CUBE: "立方体", SPHERE: "球体"}
_SHAPES = {CYLINDER: "cylinder", CUBE: "cube", SPHERE: "sphere"}
_BEGIN = r"(?:请|麻烦)?(?:帮我|给我|为我)?(?:在Blender(?:里|中)?)?"
_DEFAULT = r"(?:默认|常规|标准)(?:的)?"
_CREATE = rf"(?:(?:按|使用|用|采用){_DEFAULT}(?:参数|设置|尺寸))?(?:新建|创建|添加|建立|建|做|生成|加|画)(?:一个|个|1个)?"
_ADD = re.compile(_CREATE + rf"(?:{_DEFAULT})?(圆柱体?|立方体|正方体|球体?|UV球)(.*)", re.I)
_DEFAULT_TAIL = re.compile(rf"[,，、]?(?:按|使用|用|采用)?{_DEFAULT}(?:参数|设置|尺寸)")
_OTHER = re.compile(_CREATE + r".*(?:圆柱|立方|正方体|球|圆锥|圆环|平面|网格|几何体|模型)", re.I)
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


def internal_units(value, unit, capability):
    """创建和变换共用场景长度比例。公制关闭时不推测单位。"""
    if not unit:
        return value
    if not capability.unit_scale:
        raise DesktopError("场景尚未启用公制单位，请确认场景单位或使用无单位数值。")
    return value * _UNIT[unit.casefold()] / capability.unit_scale


def instruction(text):
    """识别完整的肯定式用户指令。问题、指导、否定及取消不能触发建模。"""
    words = re.sub(r"\s+", "", text.strip().rstrip("。！!"))
    if re.search(r"不要|取消|别|停止|[?？]|吗$|怎么|如何|演示|能否|可否|教我", words):
        return ""
    return re.sub("^" + _BEGIN, "", words, count=1, flags=re.I)


def parse(text, capability):
    """仅处理独立的肯定式创建要求，未指定尺寸时使用常规默认值。"""
    words = instruction(text)
    match = _ADD.fullmatch(words)
    if not match:
        if _OTHER.match(words):
            raise DesktopError("目前可单独创建圆柱体、立方体或球体。请明确形体和尺寸，未执行其它修改。")
        return None
    name, tail = match.groups()
    if _DEFAULT_TAIL.fullmatch(tail):
        tail = ""
    key = CYLINDER if name.startswith("圆柱") else CUBE if name in ("立方体", "正方体") else SPHERE
    if capability and capability.paused and SELECTION not in capability.commands:
        raise DesktopError("Blender 的新增基础物体权限已开启。请先结束编辑或局部视图等操作，本次没有新增物体。")
    if not capability:
        raise DesktopError(NOT_CONNECTED)
    if key not in capability.commands:
        raise DesktopError("请在 Blender 5.x 的 3D 视口按 N，进入 NowTime，选择“共享并允许新增基础物体”。"
                           "请保持物体模式，退出局部视图和正在进行的操作，再共享该主窗口。")
    values = {CYLINDER: dict(radius=1, height=2, segments=32), CUBE: dict(size=2), SPHERE: dict(radius=1)}[key]
    action = {"type": key, **parameters(values, tail, capability)}
    spec(action)
    return action


def parameters(values, tail, capability):
    """参数求值与复用共享同一尺寸、类型和重复检查。"""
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
        value = internal_units(value, unit, capability)
        values[field] = value / 2 if param == "直径" else value
    return values


_SPOKEN = re.compile(r"[零〇一二两三四五六七八九十百千万点]+")
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")


def _spoken_number(match):
    """只为待审阅的尺寸建议转换常见口述数字，不猜测省略的量级。"""
    whole, dot, fraction = match[0].translate(_DIGITS).partition("点")
    if dot and not fraction.isdecimal():
        return match[0]
    if re.fullmatch("[1-9]?十[1-9]?", whole):
        a, b = whole.split("十")
        whole = (a or "1") + (b or "0")
    if not whole.isdecimal() or len(whole) > 6:
        return match[0]
    return whole + ("." + fraction if dot else "")


def suggest_parameters(text):
    """为可审阅草案抽取带字段的参数，改口仅更新同一项，不能直接授权执行。"""
    words = _SPOKEN.sub(_spoken_number, re.sub(r"\s+", "", text))
    words = re.sub(r"(换成|改为|改成|调整为|设为|变成)", "为", words)
    words = re.sub(r"(\d+(?:\.\d+)?)(毫米|厘米|米|mm|cm|m)?[,，]?(?:(?:不对|不)[,，]?为?|为)(?=\d)", "", words)
    return "，".join(match[0] for match in _PARAMETER.finditer(words)
                    if not re.match(r"[\d.]|千米|英寸|英尺|分米|码|km|in\b", words[match.end():], re.I))


def revise(action, capability, changes):
    """编辑时可指定一部分数值，剩余值沿用经校验的原参数。"""
    tail = re.sub(r"\s+", "", changes.strip().rstrip("。！!"))
    tail = re.sub(r"(换成|改为|改成|调整为|设为|变成)", "为", tail)
    changed = parameters({k: v for k, v in action.items() if k != "type"}, tail, capability)
    spec({"type": action["type"], **changed})
    return changed


def relevance(steps, text):
    """检索时只比较明确给出的尺寸，直径、半径和单位按同一参数契约换算。"""
    from math import isclose
    from types import SimpleNamespace

    shapes = [step for step in steps if step.command in NAMES]
    if not shapes:
        return 0
    if re.search(r"(?:别|不再|无需|不必|不要|不用|禁止)(?:新建|创建|建|新增|再做)|(?:修改|改动|改|调整)(?:一下)?(?:原来|原有|已有|选中|刚才)", text):
        return None
    mentioned = {cmd for cmd, words in ((CYLINDER, "圆柱"), (CUBE, "立方体|正方体"), (SPHERE, "球体|UV球"))
                 if re.search(words, text, re.I)}
    changes = suggest_parameters(text)
    best = 0
    for step in shapes:
        if mentioned and step.command not in mentioned:
            continue
        if mentioned:
            best = max(best, .15)
        if not changes:
            continue
        try:
            expected = revise(step.action, SimpleNamespace(unit_scale=step.scale), changes)
        except DesktopError:
            continue
        if all(isclose(value, step.action[key], rel_tol=1e-6) for key, value in expected.items()):
            best = max(best, 1)
    return best
