"""只否决可证实的原文冲突，不由规则生成目标、动作或授权。"""

import re

from nowtime.application.actions.daily_values import PRIVATE, QUOTE
from nowtime.application.actions.evidence import advice_only


_HIGH_IMPACT = re.compile(
    r"删除|清空|授权|支付|付款|转账|发送|提交|运行|脚本|保存|安装|上传|下载|重置|覆盖|购买|注销|"
    r"\b(delete|approve|submit|pay|send|execute|install|overwrite|purchase|upload)\b", re.I)
_RESTRICT = re.compile(
    r"如果|除非|假如|先别动手|不得操作|不要操作|不要点击|别点击|禁止|请勿|不准|不许|"
    r"(?:仅|只)(?:标|看|查|找|定位)|不要点|别点|先别动|暂停|停止|取消操作|能否|是否|请问|怎么|如何|"
    r"上次位置|原坐标|上次坐标|[?？]|吗[。！!]?$|\b(?:do not|don't|never|unless|without clicking|if)\b", re.I)
_NEGATED = re.compile(r"不要|别(?!名)|不能|无需|不必|不再|暂不|先不|勿|拒绝|不许|不准|不可|不需要|不想")
_TOKEN = re.compile(r"[A-Za-z0-9_]")
_INPUT = re.compile(r"输入(?!框|法|栏)|写入|填写|键入|填入|录入|\b(?:type|enter|fill)\b", re.I)
_OFF = re.compile(r"(?:取消|未|不|去掉|移除|清除)(?:已)?(?:勾选|勾|选中|选定|打钩|选)|关闭|关掉|禁用|\b(?:uncheck(?:ed)?|off|disable)\b", re.I)
_ON = re.compile(r"勾选|选中|选定|打钩|开启|启用|\b(?:check(?:ed)?|on|enable)\b", re.I)
_HIDE = re.compile(r"隐藏|藏起来|不可见|不显示|\b(?:hide|hidden|invisible)\b", re.I)
_SHOW = re.compile(r"显示|可见|\b(?:show|visible)\b", re.I)


def literal(value, words):
    """必须是完整的原文片段，不可从英文词或编号内部截取前后缀。"""
    if (type(value) is not str or not 0 < len(value) <= 120 or value.strip() != value
            or not value.isprintable() or PRIVATE.search(value)):
        return False
    return any(not (i and _TOKEN.fullmatch(words[i-1]) and _TOKEN.fullmatch(value[0]))
               and not (j < len(words) and _TOKEN.fullmatch(words[j]) and _TOKEN.fullmatch(value[-1]))
               and not (value[-1].isalnum() and re.match(r"[ \t]+\d", words[j:]))
               for i, j in (m.span() for m in re.finditer(re.escape(value), words)))


def restricted(words, *, invariant=False):
    """包括限制条款在内，绝不能抹去禁止点击、条件未满足或高风险要求。"""
    text = QUOTE.sub("", words)
    return bool(advice_only(words) or _HIGH_IMPACT.search(words) or _RESTRICT.search(text)
                or not invariant and _NEGATED.search(text))


def check_effect(words, name, result):
    """拒绝与明确方向相反的状态，避免名称本身或用户要填写的数据被当成动作。"""
    masked = QUOTE.sub(lambda m: "·"*len(m[0]), words)
    start = words.index(name)
    left = list(re.finditer(r"[，,。；;！!\n]", masked[:start]))
    right = re.search(r"[，,。；;！!\n]", masked[start+len(name):])
    text = masked[left[-1].end() if left else 0:start] + " " + masked[start+len(name):][:right.start() if right else None]
    if result not in ("edit", "connected") and _INPUT.search(text):
        raise ValueError("不能把输入内容当成独立操作对象")
    # 撤销词与状态词可被对象名及所属关系隔开。限于同一分句、同一对象，不能跨越另一个动作。
    prefix = words[left[-1].end() if left else 0:start].rstrip("「“\" ")
    suffix = words[start+len(name):][:right.start() if right else None].lstrip("」”\" ")
    if re.search(r"(?:取消|去掉|移除|清除)$", prefix) and result in ("checked", "unchecked", "selected"):
        relation, _, attribute = suffix.rpartition("的")
        if (re.search(r"再|并|随后|然后|同时|或|以及|[「」“”\"]", relation)
                or _ON.search(relation) or _OFF.search(relation)
                or not re.fullmatch(r"(?:勾选|勾|选中|选定|打钩)(?:状态)?", attribute)):
            raise ValueError("撤销对象和状态无法唯一绑定")
        text = prefix + attribute
    off, hide = _OFF.search(text), _HIDE.search(text)
    on, show = _ON.search(_OFF.sub("", text)), _SHOW.search(_HIDE.sub("", text))
    if ((result in ("checked", "selected") and off) or (result == "unchecked" and on)
            or (result == "hidden" and show) or (result == "visible" and hide)
            or result in ("selected", "checked", "unchecked") and hide):
        raise ValueError("操作方向与原话相冲突")
