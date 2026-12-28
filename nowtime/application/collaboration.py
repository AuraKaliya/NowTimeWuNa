"""会话内的协作事实。模型和界面只取得按本次授权筛选的摘要。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic

from nowtime.application.ports.registry import resolve
from nowtime.application.actions.evidence import Expected
from nowtime.application.actions.targets import observed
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
    if action.get("type") not in ("click", "set_checked"):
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
        # 点击要求翻转，显式勾选要求达到目标值。
        return (window.hwnd, window.pid, window.title, node.runtime_id, node.name), action.get("checked", not node.checked)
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
        self._missed = {}
        self._yielded = set()
        self.book = TaskBook()
        self._query = ""
        self._probes = {}
        self._focus = self._candidate = None

    def begin(self, text=None):
        """新问题不能交还窗口。无参仅供宿主显式重置，语音缺少原话传空串。"""
        with self.lock:
            if self._closed:
                return
            self.book.begin(text)
            self._missed.clear()
            if text and text.strip():
                self._retired.clear()  # 本轮防重复。跨轮未决回执和用户接管仍分别受保护。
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
            for index in tuple(self._probes):
                if index not in self.book.pending:
                    del self._probes[index]
            if answer and text.strip().rstrip("。！!") == "交还操作":
                self._yielded.clear()
                self._retired.clear()
                self._missed.clear()
            return answer

    def summary_for_save(self):
        """取得待审阅的摘要副本，不允许从已关闭的共享读取。"""
        with self.lock:
            if self._closed:
                raise DesktopError("共享已结束。")
            return self.book.summary_for_save()

    def resume(self, item):
        """在当前共享锁内检查空任务并接纳历史线索。"""
        with self.lock:
            if self._closed or self._yielded or self._last:
                raise DesktopError("共享或输入归属已变化，请重新核对。")
            self.book.resume(item)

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
            self._probes.clear()
            self._retired.clear()
            self._yielded.clear()
            self._missed.clear()

    def miss(self, plan, reason):
        """同一轮点位定位失败后只允许重新观察和可靠定位，不在该窗口继续猜点。"""
        descriptions = {"missing_control": "未找到可验证控件", "changed_control": "原控件已变化",
                        "ambiguous_control": "位置对应多个控件"}
        if reason not in descriptions or plan.action["type"] != "click" or "x" not in plan.action:
            return False
        targets = _write_targets(plan)
        with self.lock:
            if self._closed or self._checks >= 2 or targets.intersection(self._missed):
                return False
            self._missed.update(dict.fromkeys(targets, plan.snapshot.created))
            self._message = descriptions[reason] + "，未点击。先复查用户活动，只用新帧明确控件或已授权接口。"
            return True

    def _respect_interruption(self, snap):
        """持锁对比定位失败时的现场。重新采样不能缩短用户接管的检测时间。"""
        for target, since in self._missed.items():
            if snap.created < since or target in self._yielded:
                continue
            if not snap.activity or snap.activity.blocks(target[0], since):
                self._yielded.add(target)
                self._message = "重新定位期间目标被接管或输入状态不明。已让出该窗口，请先核对用户修改。"
                if self._focus and self._focus[:2] == target:
                    self._focus = None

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
            self._respect_interruption(plan.snapshot)
            if ("x" in plan.action and plan.action["type"] in ("click", "drag")
                    and targets.intersection(self._missed)):
                raise DesktopError("无法确认这个窗口中的点击目标，本轮已停止坐标尝试。请指定控件或软件对象。")
            if self._yielded.intersection(targets):
                raise DesktopError("已让出该窗口。请说“交还操作”后重新指定。")
            if targets:
                for hwnd, pid in targets:
                    self.book.guard((hwnd, pid, "explore"))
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
            self._respect_interruption(snap)
            pending = tuple(self._probes.items())
        for index, probe in pending:
            target, last, after = probe
            if snap.created <= after or target.read(snap) is not True:
                continue
            with self.lock:
                # 用户明确核对之后，迟到观察不得恢复该步骤的重试限制。
                if self._probes.get(index) is not probe or index not in self.book.pending:
                    continue
                del self._probes[index]
                updated = replace(last, effect="已满足")
                if self._last is last:
                    self._last = updated
                self.book.record(updated, index=index)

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
                self._expected = Expected.from_plan(plan, target)

    def intent_state(self):
        """取得一份不可变的当前任务代次与限制。历史要求只能收紧本轮许可。"""
        with self.lock:
            return self.book.revision, tuple(self.book.constraints)

    @property
    def revision(self):
        """快速撤销检查可发生在已有锁内。正式提交仍须重新检查窗口和输入归属。"""
        return self.book.revision

    def guard_windows(self, targets, current=None):
        """所有依赖窗口都必须仍在授权范围，未决提交先交由用户检查。"""
        with self.lock:
            if self._closed or self._yielded.intersection(targets):
                raise DesktopError("已让出该窗口，请先核对现场再交还操作。")
            if self.book.overflow or any(self.book.steps[i].receipt.action_id != current for i in self.book.pending):
                raise DesktopError("还有操作需要核对，请先查看任务进度。")

    def exploring(self, action_id, target, label):
        """把一次实际操作纳入现有进度账本，未知回执阻止同窗口重放。"""
        with self.lock:
            if self._closed or target in self._yielded:
                raise DesktopError("窗口已让出或共享已结束。")
            self._expected = self._candidate = None
            self._last = Receipt(action_id, "explore")
            self.book.prepare_step(self._last, label, (*target, "explore"))

    def submitted(self, action_id):
        """在提交边界登记可能已发出，不能因等待超时再发一次。"""
        with self.lock:
            if self._last and self._last.action_id == action_id and not self._last.exited:
                self._focus = self._candidate
                self._last = Receipt(action_id, self._last.kind, "可能已发出")
                self.book.record(self._last)
                if self._expected and self._expected.field == "checked":
                    h, pid, title, runtime, _, name = self._expected.identity
                    self._retired.add((h, pid, title, runtime, name))

    def finished(self, result):
        """只回填同一动作的事实，停止后也不恢复计划。"""
        with self.lock:
            if self._last and self._last.action_id == result.action_id and not self._last.exited:
                self._last = Receipt(result.action_id, self._last.kind, result.submission, result.effect, True)
                self.book.record(self._last)
                index = self.book.sequence
                if self._expected and index in self.book.pending:
                    self._probes[index] = (self._expected, self._last, monotonic())
                self._expected = None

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
            counts = self.book.outcomes()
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
        if candidates := observed(snap):
            info["可核对状态的候选控件"] = {key: ids[:24] for key, ids in candidates.items()}
        if counts:
            info["本轮核验"] = counts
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
                 "可用操作": list(resolve("actions").objects.callable_commands(cap, activity)),
                 **resolve("actions").objects.guidance(cap, query)}
                for cap in self.scoped(snap).capabilities
            ]
        return info

    def help(self, snap):
        """仅展示当前有效的命令，流程知识与执行按钮分开说明。"""
        if not snap:
            return "正在等待窗口画面。"
        labels = {"set_range": "调值", "select": "选中", "set_checked": "勾选",
                  "key": "调整选区", "expand": "展开", "collapse": "折叠"}
        counts = "、".join(f"{labels[k]} {len(ids)} 项" for k, ids in observed(snap).items())
        lines = ["当前可尝试  " + counts] if counts else []
        if not snap.capabilities:
            return "\n".join(lines + ["未连接专业插件。后台操作以实际可核实的控件为准。"])
        objects = resolve("actions").objects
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
