"""一次共享的任务记录。由 Collaboration 在自身锁下访问，不依赖模型生成摘要。"""

from collections import Counter
from dataclasses import dataclass
import re

from nowtime.core.operations import CLICKABLE
from nowtime.core.observation import DesktopError, Group, Screen, _point, inside

_SENSITIVE = re.compile(r"密码|密钥|验证码|口令|令牌|银行卡|https?://|password|api[ _-]?key|token|bearer|sk-", re.I)
_PROTECTED = re.compile(r"不要|不得|不许|禁止|不能|别|保留|保持|维持|不变|只用|仅限|务必|必须|改成|改为|改到|毫米|厘米|\d")
_QUERY = re.compile(r"(?:查看)?任务进度|回查第([1-9][0-9]{0,6})步|已核对第([1-9][0-9]{0,6})步|交还操作|清除任务记录")
_NAMES = {"click": "点击", "type": "填写", "drag": "拖动", "copy": "复制", "move": "移动",
          "open": "打开", "rename": "更名", "scroll": "滚动", "hover": "悬停",
          "expand": "展开", "collapse": "折叠", "set_range": "调整数值", "hscroll": "水平滚动",
          "set_checked": "调整勾选", "select": "选中", "key": "调整选区",
          "add_selection": "追加选择", "remove_selection": "取消选择"}


@dataclass
class Step:
    """事实与授权分开。历史项不能生成可执行动作。"""

    index: int
    revision: int
    receipt: object
    label: str
    resource: tuple | None

    def line(self):
        """界面、回查与上下文使用相同判据。"""
        fact = self.receipt
        return f"第{self.index}步 {self.label}，{fact.submission}，{fact.effect}，" + (
            "已退出" if fact.exited else "尚在执行")


def owner(snap, index):
    """仅获取已经绑定的窗口和本帧控件，不把历史编号重新当作动作。"""
    window = snap
    if isinstance(snap, (Group, Screen)):
        slot = snap.owners[index - 1][0]
        window = snap.clients[slot] if isinstance(snap, Group) else snap.regions[slot].client
    return window, snap.controls[index - 1]


def resource(plan):
    """按业务对象挡住未知结果的再次提交，重排控件编号不改变身份。"""
    snap, kind = plan.snapshot, plan.action["type"]
    if plan.object_action:
        for cap in snap.capabilities:
            if kind in cap.writes:
                return (cap.provider, cap.identity, kind)
    if kind in ("move", "copy", "rename", "open", "type", "set_range", "add_selection",
                "remove_selection", "expand", "collapse", "key", "select", "set_checked", "click") and "id" in plan.action:
        win, node = owner(snap, plan.action["id"])
        if win and node.runtime_id:
            return (win.hwnd, win.pid, node.runtime_id, "控件")
    action = plan.action
    if kind in ("click", "drag") and "x" in action:
        if isinstance(snap, (Group, Screen)):
            snap, action = snap.resolve(action)
        roles = CLICKABLE if kind == "click" else {50015}
        point = _point(snap, action)
        hits = [i for i, node in enumerate(snap.controls, 1)
                if node.role in roles and node.runtime_id and inside(point, node.box)]
        if len(hits) == 1:
            win, node = owner(snap, hits[0])
            return (win.hwnd, win.pid, node.runtime_id, "控件")
    if kind in ("click", "drag") and "x" in plan.action:
        return (snap.hwnd, snap.pid, kind, action["x"], action["y"])
    return None


class TaskBook:
    """保留受保护条件和未决回执，已结束的旧步骤折叠成计数。"""

    def __init__(self):
        """一份记录只服务一个共享。"""
        self.revision = self.sequence = 0
        self.goal = ""
        self.constraints = []
        self.phase = ""
        self.steps = {}
        self.pending = {}
        self.counts = Counter()
        self.overflow = False

    def begin(self, text):
        """只有用户正式输入可改变意图，提问不自动恢复旧写入。"""
        if not text or not text.strip():
            return
        text = text.strip()
        self.revision += 1
        if text.startswith(("新任务：", "新任务:")):
            self.reset()
            text = text[4:].strip()
        if _QUERY.fullmatch(text.rstrip("。！!")) or not text:
            return
        self.phase = "按最新要求重新核对"
        if _SENSITIVE.search(text):
            return
        if not self.goal and not text.endswith(("？", "?")):
            self.goal = text if len(text) <= 600 else ""
            self.overflow |= not self.goal
        for part in re.split(r"[，,。；;\n]", text):
            part = part.strip()
            if not _PROTECTED.search(part) or part in self.constraints:
                continue
            if len(part) > 240 or sum(map(len, self.constraints)) + len(part) > 800 or len(self.constraints) >= 16:
                self.overflow = True
                continue
            self.constraints.append(part)

    def reset(self):
        """允许清除旧任务摘要。已有未决提交只留核对所需的编号与事实。"""
        self.goal = self.phase = ""
        self.constraints.clear()
        self.steps = {i: s for i, s in self.steps.items() if not s.receipt.exited or i in self.pending}
        self.counts.clear()
        self.overflow = False

    def guard(self, key):
        """未决回执优先于重规划。过长的约束不截断后继续写入。"""
        if self.overflow:
            raise DesktopError("任务条件过多，请用“新任务：…”重新列出全部有效条件。")
        if len(self.pending) >= 32:
            raise DesktopError("有多步结果待核实，请先查看任务进度。")
        if key is not None and key in self.pending.values():
            number = next(i for i, value in self.pending.items() if value == key)
            raise DesktopError(f"第{number}步可能已提交。请检查结果后说“已核对第{number}步”，再明确下一步。")

    def prepare(self, plan, receipt):
        """只有实际进入执行阶段才分配编号，保存本机标签，不保存输入内容。"""
        label = _NAMES.get(receipt.kind, "操作")
        if plan.object_action:
            from nowtime.application.ports.registry import resolve

            plugin = resolve("actions").objects.commands.get(receipt.kind)
            if plugin:
                label = plugin.commands[receipt.kind]
        self.prepare_step(receipt, label, resource(plan))

    def prepare_step(self, receipt, label, key):
        """只保留动作类型与本机资源键，逐步探索不写入窗口数据。"""
        self.sequence += 1
        self.steps[self.sequence] = Step(self.sequence, self.revision, receipt, label, key)
        if len(self.steps) > 128:
            for i, old in self.steps.items():
                if old.receipt.exited and i not in self.pending:
                    self.counts[old.receipt.effect] += 1
                    del self.steps[i]
                    break

    def record(self, receipt, *, index=None):
        """按动作身份更新同一项。迟到结果不会修改目标、计划或授权。"""
        step = self.steps.get(self.sequence if index is None else index)
        if not step or step.receipt.action_id != receipt.action_id:
            return
        step.receipt = receipt
        if receipt.effect == "已满足":
            self.pending.pop(step.index, None)
        elif step.resource is not None and (receipt.submission == "可能已发出" or
                (receipt.submission == "已受理" and receipt.kind in (
                    "click", "drag", "type", "select", "set_checked", "set_range", "key", "expand", "collapse",
                    "add_selection", "remove_selection"))):
            self.pending[step.index] = step.resource
        elif receipt.exited and receipt.submission == "已受理" and not receipt.kind.startswith("app_"):
            self.pending.pop(step.index, None)

    def outcomes(self):
        """只汇总本轮有执行依据的步骤。未提交的定位失败不算已做一步。"""
        results = [s.receipt for s in self.steps.values() if s.revision == self.revision
                   and s.receipt.exited and (s.receipt.effect == "已满足" or s.receipt.submission != "未发出")]
        if not results:
            return {}
        verified = sum(item.effect == "已满足" for item in results)
        return {"已满足": verified, "待核实": len(results) - verified}

    def view(self):
        """上下文固定目标与条件，附最近四步、未决编号和更早的分类累计。"""
        if not (self.goal or self.steps or self.constraints or self.overflow):
            return {}
        steps = list(self.steps.values())
        counts = self.counts.copy()
        counts.update(item.receipt.effect for item in steps[:-4])
        return {"修订": self.revision, "阶段": self.phase, "最初要求": self.goal,
                "历次条件按时间排列": self.constraints.copy(), "条件过长": self.overflow,
                "更早步骤": dict(counts), "近期步骤": [item.line() for item in steps[-4:]],
                "重试前须核对": list(self.pending)}

    def local(self, text):
        """只在本机响应精确的用户查询。用户核对仅解除重试限制，不伪造成功。"""
        command = text.strip().rstrip("。！!")
        match = _QUERY.fullmatch(command)
        if not match:
            return None
        if command == "交还操作":
            return "已交还操作。请说明下一步，我会重新检查现场。"
        if command == "清除任务记录":
            self.reset()
            return "已清除任务摘要和已结束的记录。仍保留待核实的提交与接管状态。"
        if match[1]:
            step = self.steps.get(int(match[1]))
            return step.line() if step else "当前共享中没有这一步的详细记录。"
        if match[2]:
            index = int(match[2])
            if index not in self.pending or not self.steps[index].receipt.exited:
                return "该步骤仍在执行或没有待解除的重试限制。"
            del self.pending[index]
            return "已记录你的核对。没有重新执行，请明确下一步。"
        info = self.view()
        if not info:
            return "本次共享暂无任务记录。"
        parts = [self.phase or "本次共享", *info["近期步骤"]]
        if self.overflow:
            parts.append("条件已超出安全保留范围，等待重新明确任务。")
        if info["更早步骤"]:
            parts.append("更早步骤  " + "，".join(f"{k} {v} 步" for k, v in info["更早步骤"].items()))
        if self.pending:
            parts.append("重试前须核对第" + "、".join(map(str, self.pending)) + "步。")
        return "\n".join(parts)
