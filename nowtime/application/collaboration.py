"""会话内的协作事实。模型和界面只取得按本次授权筛选的摘要。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from nowtime.core.observation import DesktopError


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

    def begin(self):
        """仅新用户意图重置检查预算，保留上一动作的实际去向。"""
        with self.lock:
            self._checks = 0
            self._message = ""

    def close(self):
        """停止接收旧执行结果，并清除本轮所有摘要。"""
        with self.lock:
            self._closed = True
            self._last = None
            self._message = ""

    def check(self):
        """允许模型申请更新现场，不把查询当成任何业务写入。"""
        with self.lock:
            if self._closed or self._checks >= 2:
                raise DesktopError("已复查两次，现场仍不明确，请确认目标。")
            self._checks += 1

    def preparing(self, plan):
        """绑定本机动作身份，提议本身不代表提交。"""
        with self.lock:
            if not self._closed:
                self._last = Receipt(plan.action_id, plan.action["type"])

    def submitted(self, action_id):
        """在提交边界登记可能已发出，不能因等待超时再发一次。"""
        with self.lock:
            if self._last and self._last.action_id == action_id and not self._last.exited:
                self._last = Receipt(action_id, self._last.kind, "可能已发出")

    def finished(self, result):
        """只回填同一动作的事实，停止后也不恢复计划。"""
        with self.lock:
            if self._last and self._last.action_id == result.action_id and not self._last.exited:
                self._last = Receipt(result.action_id, self._last.kind, result.submission, result.effect, True)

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
        with self.lock:
            if self._closed:
                return {}
            last, note, count = self._last, self._message, self._checks
        activity = snap.activity
        known = activity is not None and activity.known
        info = {
            "输入状态": ("未知" if not known else
                     "目标窗口可能正被使用" if activity.occupied else "未发现目标被占用"),
            "依据": sorted({signal for _, signal in activity.occupied}) if known else [],
            "占用控件": list(activity.controls) if known else [],
            "复查次数": count,
        }
        if last:
            info["乌娜最近动作"] = {
                "操作": last.kind, "提交": last.submission, "效果": last.effect, "已退出": last.exited,
            }
        if note:
            info["任务进展"] = note
        return info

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
