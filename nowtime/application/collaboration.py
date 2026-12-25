"""会话内的协作事实。模型和界面只取得按本次授权筛选的摘要。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic

from nowtime.application.ports.registry import resolve
from nowtime.application.task_memory import TaskBook, resource, owner
from nowtime.core.observation import DesktopError, _control, _point, inside
from nowtime.core.operations import FILES


def _focus_key(snap, index):
    """虚拟焦点只指向有稳定身份的控件，从不调用系统设置焦点接口。"""
    window, node = owner(snap, index)
    if window and node.runtime_id and node.enabled and not node.blocked:
        return window.hwnd, window.pid, window.title, node.runtime_id, node.role, node.name
    return None


def _toggle(snap, action):
    """将勾选动作绑定到原窗口和稳定控件，不保存输入内容或屏幕。"""
    if action.get("type") != "click":
        return None
    window, local = resolve("displays").bind(snap, action)
    if "id" in local:
        node = _control(window, local)
    else:
        point = _point(window, local)
        hits = [n for n in window.controls if n.role == 50002 and inside(point, n.box)]
        if len(hits) != 1:
            return None
        node = hits[0]
    if node.role == 50002 and type(node.checked) is bool and node.runtime_id:
        return (window.hwnd, window.pid, window.title, node.runtime_id, node.name), node.checked
    return None


def _write_targets(plan):
    """只读命令无写目标。跨窗口文件操作要分别核对两个端点。"""
    snap, action = plan.snapshot, plan.action
    if plan.object_action:
        if any(action["type"] in cap.writes for cap in snap.capabilities):
            return {(snap.hwnd, snap.pid)}
        return set()
    bind = resolve("displays").bind
    if action["type"] in FILES:
        windows = [bind(snap, {"type": "open", "id": action[key]})[0]
                   for key in ("id", "to_id") if key in action]
    else:
        windows = [bind(snap, action)[0]]
    return {(win.hwnd, win.pid) for win in windows}


@dataclass(frozen=True)
class Receipt:
    """一个动作的生命周期。仅保留同一共享里的非文本事实。"""

    action_id: str
    kind: str
    submission: str = "尚未提交"
    effect: str = "未核实"
    exited: bool = False


class Collaboration:
    """输入线程只发停止信号，本对象负责隔离异步结果和新一轮的写权限。"""

    def __init__(self):
        """每次共享独立创建，不跨共享复用。"""
        self.lock = Lock()
        self._closed = False
        self._last = None
        self._checks = 0
        self._message = ""
        self._expected = None
        self._retired = set()
        self._yielded = set()
        self.book = TaskBook()
        self._query = ""
        self._after = 0.0
        self._focus = self._candidate = None

    def begin(self, text=None):
        """新问题不能交还窗口。无参仅供宿主显式重置，语音缺少原话传空串。"""
        with self.lock:
            if self._closed:
                return
            self.book.begin(text)
            self._query = (text or "")[:500]
            self._checks = 0
            self._message = ""
            if text is None or text.strip().rstrip("。！!") in ("交还操作", "交还控制", "重新授权", "交还给乌娜") or (
                    re.fullmatch(r"重选第[一二三四五六七八九十0-9]+项[。！!]?", text.strip()) and len(self._yielded) == 1):
                self._retired.clear()
                self._yielded.clear()

    def local(self, text):
        """仅处理真实用户提交的本地查询，不把窗口内容当作指令。"""
        with self.lock:
            if self._closed:
                return None
            answer = self.book.local(text)
            if answer and text.strip().rstrip("。！!") == "交还操作":
                self._yielded.clear()
                self._retired.clear()
            return answer

    def checkpoint(self, phase):
        """只允许本机生命周期更新进度，停止时不会触发恢复。"""
        with self.lock:
            if not self._closed:
                self.book.phase = phase

    def close(self):
        """停止接收旧执行结果，并清除本轮所有摘要。"""
        with self.lock:
            self._closed = True
            self.book = TaskBook()
            self._query = ""
            self._focus = self._candidate = None
            self._last = None
            self._message = ""
            self._expected = None
            self._retired.clear()
            self._yielded.clear()

    def yield_window(self, plan, windows=()):
        """用户可能接管后，本轮不因窗口失去焦点而自动续写该窗口。"""
        targets = windows or _write_targets(plan)
        with self.lock:
            if not self._closed:
                self._yielded.update(targets)
                if self._focus and self._focus[:2] in targets:
                    self._focus = None
                self._message = "已让出冲突窗口。只可处理原要求中的独立目标，不能改用坐标重试。"

    def guard(self, plan):
        """同一轮已发出或用户改过的勾选不再自动翻转，防止模型换编号重试。"""
        target = _toggle(plan.snapshot, plan.action)
        targets = _write_targets(plan)
        with self.lock:
            if self._yielded.intersection(targets):
                raise DesktopError("已让出该窗口。请说“交还操作”后重新指定。")
            if targets:
                self.book.guard(resource(plan))
            if self._closed or (target and target[0] in self._retired):
                raise DesktopError("这项设置已操作或状态改变，已保留现场，请重新指定。")

    def yielded(self, plan):
        """对照提议当时的对象判断是否需要告知模型局部让出。"""
        targets = _write_targets(plan)
        with self.lock:
            return not self._yielded.isdisjoint(targets)

    def scoped(self, snap):
        """模型工具和只读摘要遵守本轮让出，不修改观察器保存的软件事实。"""
        if snap.capabilities:
            with self.lock:
                if (snap.hwnd, snap.pid) in self._yielded:
                    return replace(snap, capabilities=tuple(replace(c, yielded=True) for c in snap.capabilities))
        return snap

    def observe(self, snap):
        """只核实退出后对同一控件的回读，场景不明或用户正在操作时继续等待。"""
        with self.lock:
            target, last, after = self._expected, self._last, self._after
        if (not target or not last or not last.exited or snap.created <= after
                or last.submission == "未发出" or (snap.activity and
                (not snap.activity.known or any(h == target[0][0] for h, _ in snap.activity.occupied)))):
            return
        hits = []
        for i, node in enumerate(snap.controls, 1):
            if node.role == 50002 and node.runtime_id == target[0][3]:
                try:
                    observed = _toggle(snap, {"type": "click", "id": i})
                except DesktopError:
                    continue
                if observed and observed[0] == target[0]:
                    hits.append(observed)
        if len(hits) == 1:
            effect = "已满足" if hits[0][1] != target[1] else "未核实"
            with self.lock:
                if self._last is last:
                    self._last = replace(last, effect=effect)
                    self.book.record(self._last)

    def check(self):
        """允许模型申请更新现场，不把查询当成任何业务写入。"""
        with self.lock:
            if self._closed or self._checks >= 2:
                raise DesktopError("已复查两次，现场仍不明确，请确认目标。")
            self._checks += 1

    def preparing(self, plan):
        """绑定本机动作身份，提议本身不代表提交。"""
        target = _toggle(plan.snapshot, plan.action)
        with self.lock:
            if not self._closed:
                self._candidate = (_focus_key(plan.snapshot, plan.action["id"])
                                   if "id" in plan.action and not plan.object_action else None)
                self._last = Receipt(plan.action_id, plan.action["type"])
                self.book.prepare(plan, self._last)
                self._expected = target

    def submitted(self, action_id):
        """在提交边界登记可能已发出，不能因等待超时再发一次。"""
        with self.lock:
            if self._last and self._last.action_id == action_id and not self._last.exited:
                self._focus = self._candidate
                self._last = Receipt(action_id, self._last.kind, "可能已发出")
                self.book.record(self._last)
                if self._expected:
                    self._retired.add(self._expected[0])

    def finished(self, result):
        """只回填同一动作的事实，停止后也不恢复计划。"""
        with self.lock:
            if self._last and self._last.action_id == result.action_id and not self._last.exited:
                self._last = Receipt(result.action_id, self._last.kind, result.submission, result.effect, True)
                self.book.record(self._last)
                self._after = monotonic()

    def note(self, text):
        """只接收本机生成的状态，不接受窗口或模型的指令文本。"""
        with self.lock:
            if not self._closed:
                self._message = text

    def status(self):
        """为界面提供同一份只读进度。"""
        with self.lock:
            return self._message

    def summary(self, snap):
        """只返回受影响的当帧控件编号，避免泄露其他应用和按键。"""
        self.observe(snap)
        with self.lock:
            if self._closed:
                return {}
            last, note, count = self._last, self._message, self._checks
            yielded = self._yielded.copy()
            focus = self._focus
            memory = self.book.view()
            query = self._query
        activity = snap.activity
        known = activity is not None and activity.known
        info = {
            "输入状态": ("未知" if not known else
                     "目标窗口可能正被使用" if activity.occupied else "未发现目标被占用"),
            "依据": sorted({signal for _, signal in activity.occupied}) if known else [],
            "占用控件": list(activity.controls) if known else [],
            "窗口内有焦点的控件": [i for i, node in enumerate(snap.controls, 1)
                                 if known and node.focused and i in activity.controls],
            "复查次数": count,
        }
        if memory:
            info["任务记录"] = memory
        if focus and known and not any(h == focus[0] for h, _ in activity.occupied):
            try:
                hits = [i for i in range(1, len(snap.controls) + 1) if _focus_key(snap, i) == focus]
                if len(hits) == 1:
                    info["虚拟焦点"] = hits[0]
            except DesktopError:
                pass
        if yielded:
            info["本轮已让出控件"] = []
            for i in range(1, len(snap.controls) + 1):
                try:
                    win, _ = resolve("displays").bind(snap, {"type": "click", "id": i})
                except DesktopError:
                    continue
                if (win.hwnd, win.pid) in yielded:
                    info["本轮已让出控件"].append(i)
        if last:
            info["乌娜最近动作"] = {
                "操作": last.kind, "提交": last.submission, "效果": last.effect, "已退出": last.exited,
            }
        if note:
            info["任务进展"] = note
        if snap.capabilities:
            info["专业软件"] = [
                {"软件": cap.provider, "当前状态": cap.state,
                 "可用操作": list(cap.available(activity)),
                 **resolve("actions").objects.guidance(cap, query)}
                for cap in self.scoped(snap).capabilities
            ]
        return info

    def help(self, snap):
        """仅展示当前有效的命令，流程知识与执行按钮分开说明。"""
        if not snap or not snap.capabilities:
            return "当前没有连接专业插件。可按可见控件操作，或先在专业软件中开启对应协作。"
        objects = resolve("actions").objects
        lines = []
        for cap in self.scoped(snap).capabilities:
            commands = [objects.commands[key].commands[key] for key in cap.available(snap.activity)
                        if key in objects.commands]
            flows = objects.guidance(cap, "").get("流程参考", ())
            lines.append(cap.provider + " · " + ("、".join(commands) or "暂无可执行命令"))
            if flows:
                lines.append("可讲解  " + "、".join(f["流程"] for f in flows))
        return "\n".join(lines)

    def encode(self, snap):
        """串行化快照，后续工作线程不能修改现场事实。"""
        return json.dumps(self.summary(snap), ensure_ascii=False, separators=(",", ":"))


def recheck(owner):
    """仅重新采样，保持原问题、权限和步数，过期请求由宿主代次丢弃。"""
    session = owner.session
    if not session or not session.options.autonomous or session.closed.is_set() or owner.stop.is_set():
        raise DesktopError("当前没有可复查的自主操作会话。")
    if owner.working or owner.pending or not owner.action_fence.released.is_set():
        raise DesktopError("前一动作尚未结束，暂不重新规划。")
    session.collaboration.check()
    session.after = monotonic()
    session.feed.refresh()
    owner.analyze()
