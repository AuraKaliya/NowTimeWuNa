"""把用户原话限定为可核实的视觉任务。屏幕文字与模型不得增加动作种类。"""

from dataclasses import dataclass
import re

from nowtime.application.actions.daily_values import NEVER
from nowtime.application.actions.evidence import advice_only
from nowtime.core.observation import DesktopError


# 只用于绑定能力和本机经验分类。应用中的具体位置、语言和布局由当次观察决定。
_TOOLS = {
    "crop": ("裁剪", "裁切", "剪裁"), "brush": ("画笔", "笔刷"), "eraser": ("橡皮", "橡皮擦"),
    "move": ("移动",), "zoom": ("缩放", "放大镜"), "hand": ("抓手", "平移"),
    "eyedropper": ("吸管", "取色", "拾色器"), "pencil": ("铅笔",), "rectangle": ("矩形",),
    "ellipse": ("椭圆",), "line": ("直线",), "select": ("选择", "选区", "框选", "套索"),
}
_TOOL = {name: key for key, names in _TOOLS.items() for name in names}
_BAD = re.compile(r"不要|禁止|别|不许|不能|先不|不要动|不需要|不必|请勿|能否|如何|怎么|为何|"
                  r"然后|接着|随后|并且|再把|取消|脚本|命令|支付|授权|同意|密码|运行|发送|提交|删除|清空|覆盖|"
                  r"执行|保存|写入|关闭|下载|上传|确认|安装|重置|购买|转账|登录|退出|启动|新建|粘贴")
_LABEL = r"[\w .·\-]{1,32}"
_AREA = ("top_left", "top", "top_right", "left", "center", "right", "bottom_left", "bottom", "bottom_right")
AREAS = dict(zip(_AREA, ("左上方", "上方", "右上方", "左侧", "中间", "右侧", "左下方", "下方", "右下方")))
NAVIGATION = {"menu": ("file", "edit", "view", "image", "window", "tools", "help", "filter", "color"),
              "tab": ("layers", "toolbar", "sidebar", "panel", "tools", "color", "view"),
              "scroll_down": ("list",), "scroll_up": ("list",)}
CLEAR = "清除当前软件的探索经验"


@dataclass(frozen=True)
class Goal:
    """分类用于筛选经验，终态由用户指定，名称在本轮使用。"""

    kind: str
    target: str
    result: str
    other: str = ""

    @property
    def category(self):
        """已知工具单独积累路径，其他任务按业务类型隔离。"""
        if self.kind in ("tool", "find"):
            return _TOOL.get(re.sub(r"(?:工具|图标)$", "", self.target), self.kind)
        return self.kind


_QUESTION = re.compile(r"什么|哪[里个儿一根些]|多少|为何|区别|对比|不同|变化|不见了|刚刚发生|为什么|怎么看|"
                       r"怎么|如何|怎样|看一看|看看|请问|解释|教我|只读|只看|不要操作|别点|能否|是否|看懂|[?？]|吗$|呢$")
_LIMIT = re.compile(r"无需|勿|禁止|"
                    r"并非|别|假如|如果|只要|除非|暂缓|暂停|停止|暂时|避免|拒绝|不|莫|无须")
_PRONOUN = re.compile(r"(?:上次|之前|刚才|刚刚|前面)?(?:这|那)(?:个|一|个一|一个)?(?:工具|图标|面板|图层|层|按钮|功能)?|它")
_SUFFIX = re.compile(r"(?:这|那)(?:一)?个?$")


def _clean(words):
    """移除礼貌前缀和已由业务本身强制执行的两个约束。"""
    words = re.sub(r"^(?:麻烦|请(?!勿)|先|帮我|给我|替我|用视觉|在(?:这款软件|当前窗口)里)*", "", words.strip())
    words = re.sub(r"[。！!]$", "", words).strip()
    if re.match(r"找|寻找|查找|探索|定位", words):
        words = re.sub(r"[,，]?(?:先别导出|不要导出)$", "", words)
    if "层" in words:
        words = re.sub(r"[,，]?(?:别动其他层|其他图层不要动)$", "", words)
    return words.strip()


def clearing(words):
    """管理命令只在本机处理，不能从图中文字或探索步骤触发。"""
    return bool(re.fullmatch(r"(?:请|帮我|请帮我)?" + CLEAR + r"[。！!]?", words.strip()))


def read_only(words):
    """明确提问、否定和限制先进入只读路径，语音定稿没有问号也适用。"""
    text = _clean(words)
    return bool(advice_only(words) or _QUESTION.search(text) or _LIMIT.search(text) or NEVER.search(text))


def _layer(raw):
    """先完整剥离后缀再识别指示词，保留名称末尾的一、个和用户明确引用的完整名称。"""
    named = raw.startswith("名为")
    if named:
        raw = raw[2:]
    if raw.endswith("图层"):
        name = raw[:-2]
    elif raw.endswith("层"):
        name = raw[:-1]
    else:
        return None
    if name.startswith(("「", "“")):
        quoted = re.fullmatch(rf"(?:「({_LABEL})」|“({_LABEL})”)(?:的)?", name)
        name = (quoted[1] or quoted[2]) if quoted else ""
    elif not named:
        name = _SUFFIX.sub("", name)
    name = name.strip()
    if (not re.fullmatch(_LABEL, name) or _PRONOUN.fullmatch(name)
            or re.fullmatch(r"(?:第|倒数第)?[零一二三四五六七八九十两\d]+个?|所有|全部|当前|选中|其他|每个", name)):
        return None
    return name


def parse(words):
    """只接受单项明确请求。找入口永远不会触发所找的功能。"""
    if read_only(words):
        return None
    words = _clean(words)
    if _BAD.search(words):
        return None
    # “再次”仅修饰点名选工具，仍需本轮定位并核实选中状态，不接受上次对象或位置。
    if match := re.fullmatch(r"(?:(?:再次|再|重新)?(?:选中|切换到|选择|切换为|选用|找到并选中)|启用|点击|使用|打开)"
                             r"(?:左侧|右侧|上方)?(?:工具栏(?:中|里|上)?的?)?(\w{1,10}?)(?:工具|图标)?", words):
        if match[1] in _TOOL:
            return Goal("tool", match[1], "selected")
    # 避免将另一项动作整体吞入自由填写的查找名称、图层名或端口名。
    if re.search(r"(?:并|再次?|重新|同时)(?:把|将|选中|选择|切换|点击|启用|使用|选用|打开|展开|隐藏|显示|连接|找到)", words):
        return None
    if match := re.fullmatch(r"(?:找一下|找到(?!并选中)|寻找|查找|找找|探索|定位|找(?!到))(?:一下)?(?:这个软件的)?"
                             rf"({_LABEL})", words):
        return Goal("find", match[1].strip(), "located") if match[1].strip() else None
    if match := re.fullmatch(r"(?:打开|展开|切换到|显示)(图层|属性|工具|颜色|历史|导航|预览|画笔|时间轴)(面板|选项卡)", words):
        return Goal("panel", match[1], "visible")
    action = r"(隐藏|显示出|显示|藏起)"
    prefix = re.fullmatch(action + r"(.{1,46}层)", words)
    suffix = re.fullmatch(r"(?:把|将)?(.{1,46}层)" + action + r"(?:来|起来)?", words)
    if prefix or suffix:
        verb, raw = prefix.groups() if prefix else (suffix[2], suffix[1])
        if name := _layer(raw):
            return Goal("layer", name, "hidden" if verb in ("隐藏", "藏起") else "visible")
    if match := re.fullmatch(rf"(?:把|将)?({_LABEL}?输出(?:端口|口|端)?)(?:连接到|连到|接到|拖到)"
                             rf"({_LABEL}?输入(?:端口|口|端)?)", words):
        if not re.search(r"把|将|可以|需要|打算|想要|建议|要是|帮我", match[1]+match[2]):
            return Goal("connect", match[1], "connected", match[2])
    return None


def bind(goal, previous):
    """跨轮指代只允许重新查找；涉及写入时需用户再次给出明确名称。"""
    if not goal or goal.kind != "find":
        return goal
    name = goal.target
    if _PRONOUN.fullmatch(name):
        if previous and previous.kind == "tool" and name.endswith(("工具", "图标")):
            return Goal("find", previous.target + "工具", "located")
        if previous and previous.kind == "find" and name == "它":
            return previous
        raise DesktopError("没有可核实的上轮目标，请说出具体名称。")
    if re.search(r"刚才|刚刚|上次|上一个|之前|那一|那个", name):
        raise DesktopError("请明确要查找的对象名称。")
    return goal
