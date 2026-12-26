"""把可回读的状态与动作分开，只有同一对象上的新观察能更新证据。"""

from dataclasses import dataclass
import json
import re

from nowtime.application.task_memory import owner
from nowtime.core.observation import DesktopError, _control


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
    return bool(re.search(r"不要操作|不要动手|别动手|仅(?:解释|说明|讲解|查看)|只(?:讲解|回答|解释|告诉我)|"
                          r"^(?:请问|请教我|告诉我)?(?:怎么|如何|怎样|为什么)|"
                          r"^(?:请)?(?:不要|别|禁止)[^，,。；;\n]+[。！!]?$", text.strip()))


_CLAIM = re.compile(r"已(?:经)?(?:为你|帮你)?(?:完成|成功|执行|创建|新建|添加|勾选|取消勾选|切换|修改|输入|填写|调整|旋转|移动|复制|打开|点击|选中|设置|处理|更新|建好|移入|开启|关闭)|"
                    r"(?:任务|操作)?完成(?:了|[。！!]|$)|搞定|操作成功|\b(?:done|completed|successfully)\b", re.I)


def model_answer(answer, frame, steps):
    """模型可以回答或澄清。任务进度只由本轮实际回执确定，不沿用上一轮成功。"""
    if not frame or not frame.autonomous or not _CLAIM.search(answer):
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
