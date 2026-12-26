"""把可回读的状态与动作分开，只有同一对象上的新观察能更新证据。"""

from dataclasses import dataclass
import json
import re

from nowtime.application.task_memory import owner
from nowtime.core.observation import _control


@dataclass(frozen=True)
class Expected:
    """只记录原对象、目标属性与预期值，不保存输入框文字或截图。"""

    identity: tuple
    field: str
    value: object

    @staticmethod
    def identity_of(snap, index):
        """使用窗口和提供者身份，控件列表重排不会改变目标。"""
        window, node = owner(snap, index)
        return window.hwnd, window.pid, window.title, node.runtime_id, node.role, node.name

    @classmethod
    def from_plan(cls, plan, toggle):
        """复选框支持原坐标与控件身份统一核验。"""
        if toggle:
            (hwnd, pid, title, runtime, name), checked = toggle
            return cls((hwnd, pid, title, runtime, 50002, name), "checked", checked)
        a = plan.action
        if plan.object_action or "id" not in a:
            return None
        index = a["id"]
        node = _control(plan.snapshot, a)
        if not node.runtime_id:
            return None
        kind = a["type"]
        if kind in ("expand", "collapse"):
            field, value = "expanded", kind == "expand"
        elif kind == "set_range":
            field, value = "range_value", a["value"]
        elif kind in ("select", "add_selection", "remove_selection") or (
                kind == "click" and node.role in (50007, 50013, 50019, 50024, 50029) and node.selected is False):
            field, value = "selected", kind != "remove_selection"
        else:
            return None
        return cls(cls.identity_of(plan.snapshot, index), field, value)

    def read(self, snap):
        """用户占用、身份歧义、禁用或状态缺失时不推定成功。"""
        if snap.activity and (not snap.activity.known or any(
                h == self.identity[0] for h, _ in snap.activity.occupied)):
            return None
        hits = [n for i, n in enumerate(snap.controls, 1)
                if n.runtime_id == self.identity[3] and self.identity_of(snap, i) == self.identity]
        if len(hits) != 1 or hits[0].blocked or not hits[0].enabled:
            return None
        actual = getattr(hits[0], self.field)
        return None if actual is None else actual == self.value


def advice_only(text):
    """显式只读要求即使遭遇错误工具提议也不写入。"""
    words = re.sub(r"^新任务[：:]\s*", "", text.strip())
    return bool(re.search(r"不要操作|不要动手|别动手|(?:仅|只)(?:解释|说明|讲解|查看|回答|告诉我|说步骤)|"
                          r"^(?:请|麻烦)?(?:先)?(?:问|教我|告诉我)?(?:怎么|如何|怎样|为什么)|"
                          r"^(?:请|麻烦)?(?:先)?(?:不要|别|禁止)|[?？]$|吗[。！!]?$", words))


_COMMAND = re.compile(r"^(?:新任务[：:])?(?:请|麻烦)?(?:帮我|给我|替我)?(?:把|将|点击|单击|展开|选中|勾选|取消勾选|"
                      r"创建|建立|新建|建一个|加个|添加|调整|打开|移动|复制|旋转|拖动|填写|输入|依次|分别|执行|操作)")
_CLAIM = re.compile(r"已经|我已|已(?:为你|帮你)?(?:完成|成功|执行|创建|新建|添加|勾选|取消勾选|切换|修改|输入|填写|调整|旋转|移动|复制|打开|点击|选中|设置|处理|更新|建好|移入|开启|关闭)|"
                    r"完成(?:了|[。！!]|$)|搞定|成功[。！!]?$|\b(?:done|completed|successfully)\b", re.I)
_ACTION = (r"展开|折叠|收起|操作|点击|勾选|选中|输入|填写|打开|关闭|创建|添加|设置|"
           r"移动|拖动|复制|旋转|更改|切换|调整|执行|处理|完成|搞定")
_PERFORMED = re.compile(
    rf"已(?:经)?(?:[为帮替][你您]|[被由](?:我|乌娜))?(?:{_ACTION}|成功|把|将)|"
    rf"(?:{_ACTION})(?:了|成功|完毕|完成)|(?:操作|任务)完成|^完成$|搞定|\bdone\b", re.I)


def _claimed_in_advice(answer, question):
    """指导步骤与状态查询可以陈述条件，不能把操作说成由助手完成。"""
    explain = re.search(r"解释|说明|讲解|步骤|怎么|如何|怎样|教我|不要|别动|禁止", question)
    for part in re.split(r"[，,](?!这?说明|表示|表明)|[。！!？?；;\n]|但是|但|不过", answer):
        text = re.sub(r"[\s*#\x60]", "", part)
        if re.search(r"如果|假如|若|当.+时|是否|无法确认|不能确认|未能|没有完成|未完成|尚未|即可|就能|可以完成", text):
            continue
        if (explain or re.search(r"我已|已(?:经)?[为帮替][你您]", text)) and _PERFORMED.search(text):
            return True
    return False


def model_answer(answer, frame, steps, question=""):
    """自主写入结果由回执生成。保留清晰的必要提问或失败说明。"""
    if not frame or not frame.autonomous:
        return answer
    if not steps and advice_only(question):
        if _claimed_in_advice(answer, question):
            return "本轮没有执行操作，不能把讲解当作实际完成。"
        return answer
    if re.match(r"^(?:无法|没有|未能|不支持|不能|尚未)", answer.strip()):
        return answer
    if not _CLAIM.search(answer):
        if not steps and not _COMMAND.match(question.strip()):
            return answer
        if re.search(r"请(?:提供|说明|问|确认|选择|指定)|无法|不能|没有|未能|不支持|[？?]$", answer):
            return answer
    try:
        counts = json.loads(frame.collaboration or "{}").get("本轮核验", {})
    except (TypeError, ValueError):
        counts = {}
    verified = counts.get("已满足", 0)
    if not steps:
        return "本轮没有执行操作，无法确认任务已完成。请核对目标或当前软件能力。"
    if verified != len(steps) or counts.get("待核实"):
        return f"本轮已核实 {verified}/{len(steps)} 步，仍有结果待确认，未重复操作。"
    return f"本轮已核实 {verified} 步操作。请核对最终效果。"
