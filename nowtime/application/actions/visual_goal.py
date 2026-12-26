"""只校验模型提出的目标与原话、会话授权之间的关系。对象名不参与能力准入。"""

from dataclasses import dataclass
import re

from nowtime.application.actions.daily_values import QUOTE
from nowtime.application.actions.intent_policy import check_effect, literal, restricted
from nowtime.core.observation import DesktopError


# 只用于绑定能力和本机经验分类。应用中的具体位置、语言和布局由当次观察决定。
_TOOLS = {
    "crop": ("裁剪", "裁切", "剪裁"), "brush": ("画笔", "笔刷"), "eraser": ("橡皮", "橡皮擦"),
    "move": ("移动",), "zoom": ("缩放", "放大镜"), "hand": ("抓手", "平移"),
    "eyedropper": ("吸管", "取色", "拾色器"), "pencil": ("铅笔",), "rectangle": ("矩形",),
    "ellipse": ("椭圆",), "line": ("直线",), "select": ("选择", "选区", "框选", "套索"),
}
_TOOL = {name: key for key, names in _TOOLS.items() for name in names}
_AREA = ("top_left", "top", "top_right", "left", "center", "right", "bottom_left", "bottom", "bottom_right")
AREAS = dict(zip(_AREA, ("左上方", "上方", "右上方", "左侧", "中间", "右侧", "左下方", "下方", "右下方")))
NAVIGATION = {"menu": ("file", "edit", "view", "image", "window", "tools", "help", "filter", "color", "peer"),
              "tab": ("layers", "toolbar", "sidebar", "panel", "tools", "color", "view", "peer"),
              "scroll_down": ("list",), "scroll_up": ("list",)}
CLEAR = "清除当前软件的探索经验"


@dataclass(frozen=True)
class Goal:
    """分类用于筛选经验，终态由用户指定，名称在本轮使用。"""

    kind: str
    target: str
    result: str
    other: str = ""
    navigation: bool = False
    constraints: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()

    @property
    def category(self):
        """已知工具单独积累路径，其他任务按业务类型隔离。"""
        if self.kind in ("tool", "find"):
            return _TOOL.get(re.sub(r"(?:工具|图标)$", "", self.target), self.kind)
        return self.kind


RESULTS = {"find": ("located",), "tool": ("selected",), "item": ("selected",),
           "toggle": ("checked", "unchecked"), "panel": ("visible",),
           "layer": ("visible", "hidden"), "connect": ("connected",)}

# 模糊指代只能要求补充信息，不生成操作目标。
_AMBIGUOUS = re.compile(r"它|这个|那个|这|那|(?:这|那)一(?:个|层|行)|前一个|上一个|(?:这|那|上次那)个(?:工具|图标|图层|按钮|对象)|"
                        r"(?:第|倒数第)[零一二三四五六七八九十两\d]+(?:个|层|行)?|全部|所有|其它|其他|当前")


def clearing(words):
    """清除持久经验只接受明确的本机管理口令，永不由模型发起。"""
    return bool(re.fullmatch(r"(?:请|帮我|请帮我)?" + CLEAR + r"[。！!]?", words.strip()))


def _principal(words, constraints, names, kind):
    """附加条件按整句绑定。具名条件要有独立原文引用，不能删掉主要动作的否定词。"""
    masked = QUOTE.sub(lambda m: "·" * len(m[0]), words)
    parts = [words[m.start():m.end()].strip() for m in re.finditer(r"[^，,。；;！!\n]+", masked)]
    clauses, protected = [], []
    for row in constraints:
        if type(row) is not dict or set(row) != {"clause", "scope", "objects"}:
            raise ValueError("需要明确限制条件的作用对象")
        clause, scope, objects = row["clause"], row["scope"], row["objects"]
        if (not literal(clause, words) or clause not in parts or type(objects) is not list or len(objects) > 8
                or any(not literal(name, clause) for name in objects)
                or any(literal(name, clause) for name in names)):
            raise ValueError("无法隔离需要保持的条件")
        plain = QUOTE.sub("", clause)
        quoted = [next(v for v in m.groups() if v is not None) for m in QUOTE.finditer(clause)]
        if scope == "object":
            if not objects or any(label not in objects for label in quoted):
                raise ValueError("保留对象未完整绑定")
            protected.extend(objects)
        elif scope == "others":
            if objects or quoted or not re.search(r"其[余他它]|别的|其它|旁边|周围|邻近|相邻|无关|剩下|\bothers?\b", plain, re.I):
                raise ValueError("无法核实无关对象的范围")
        elif scope != "no_activation" or kind != "find" or objects or quoted:
            raise ValueError("不能剥离对目标操作的限制")
        parts.remove(clause)
        clauses.append(clause)
    principal = "，".join(parts)
    if any(not literal(name, principal) for name in names):
        raise ValueError("操作对象不在独立指令内")
    if kind != "find" and not QUOTE.sub("", principal).strip():
        raise ValueError("只有引文，缺少操作授权")
    return principal, tuple(clauses), tuple(protected)


def decode(raw, words, previous=None):
    """校验一次独立解释。返回只读、澄清或精确绑定的受限目标。"""
    if raw == {"mode": "read"}:
        return "read"
    if raw == {"mode": "clarify"}:
        return "clarify"
    if raw == {"mode": "previous"}:
        if not previous or previous.kind not in ("tool", "find", "item"):
            raise DesktopError("没有可核实的上轮目标，请说出具体名称。")
        return Goal("find", previous.target, "located")
    if not isinstance(raw, dict) or set(raw) != {"kind","target","other","result","navigation","constraints"}:
        raise ValueError("目标字段不完整")
    kind, target, other = raw["kind"], raw["target"], raw["other"]
    result, navigation, constraints = raw["result"], raw["navigation"], raw["constraints"]
    if (type(kind) is not str or result not in RESULTS.get(kind, ()) or type(navigation) is not bool
            or not literal(target, words) or type(other) is not str
            or (kind == "connect" and (not literal(other, words) or target == other))
            or (kind != "connect" and other)
            or type(constraints) is not list or len(constraints) > 8):
        raise ValueError("目标或限制与用户原话不符")
    # 只有原话明确引用的完整名称才能作为引用对象。禁止从长名称中截取同名前缀。
    names = (target, other) if other else (target,)
    principal, clauses, protected = _principal(words, constraints, names, kind)
    quoted = [next(v for v in m.groups() if v is not None) for m in QUOTE.finditer(principal)]
    if any(name not in names for name in quoted):
        raise ValueError("引用名称与提议不符")
    outside = QUOTE.sub("", words)
    limited = restricted(principal) or restricted(words, invariant=True)
    if kind != "find":
        check_effect(principal, target, result)
        if re.search("保持|保留|维持|不变", QUOTE.sub("", principal)):
            raise ValueError("存在未单独核对的保留条件")
    # 否定的核心谓词不能被模型当作附加条件剥离。拒绝单项协议无法承载的多动作。
    if re.search(r"(?:并|随后|接着|然后|再次?|重新|同时)(?:把|将|点击|启用|使用|选用|打开|展开|隐藏|显示|连接)", outside):
        raise ValueError("同一目标包含附加操作")
    if re.search(r"(?:选中|选择|切换).{1,64}(?:再|并|同时)(?:选中|选择|切换)|(?:找到|定位).+(?:再次|再)选中", outside):
        raise ValueError("多个目标需要分开确认")
    if kind != "find" and (limited
                           or any(_AMBIGUOUS.fullmatch(name) for name in names if name not in quoted)):
        raise ValueError("原话未提供可核实的单项操作授权")
    if kind == "find" and limited:
        navigation = False
    return Goal(kind, target, result, other, navigation, clauses, protected)
