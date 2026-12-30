"""前台控制接管。暂停保留原目标，但绝不恢复旧审批、按键或执行票据。"""

import re
from time import monotonic


class EscapeSequence:
    """区分第一次按下、按住自动重复与释放后的第二次按下。"""

    def __init__(self):
        """初始没有待配对的按键。"""
        self.down = False
        self.first = None

    def update(self, down, now):
        """一秒内两次独立按下才结束。单按立即让出。"""
        if down == self.down:
            return None
        self.down = down
        if not down:
            return None
        if self.first is not None and 0 <= now - self.first <= 1.0:
            self.first = None
            return "end"
        self.first = now
        return "pause"


def paused(owner):
    """只读当前共享持有的接管状态，旧会话不能影响新共享。"""
    return bool(owner.session and getattr(owner.session, "control_paused", False) is True)


def take_over(owner):
    """优先阻断在途操作，再撤销排队消息和审批，保留待核实的实际结果。"""
    session = owner.session
    if not session or not session.options.foreground_control or paused(owner):
        return
    session.control_paused = True
    session.interrupted_goal = session.last_user or ""
    if session.options.native and owner.native.call:
        session.interrupted_goal = owner.native.call.gate.final_text or session.interrupted_goal
    session.input_pending = bool(owner.working or owner.steps or getattr(session, "control_submitted", False)
                                 or not owner.action_fence.released.is_set())
    owner.stop.set()
    owner.supersede_voice()
    owner.hold()
    session.suspend()
    owner.panel.add("已让出控制。说或输入“继续”后重新核对现场。连续按两次 Esc 结束共享。", "hint")
    owner.refresh()


def resume(owner, text):
    """只接受独立的正式恢复口令。不从临时转写、提问或否定语句推断同意。"""
    if not paused(owner):
        return text
    key = re.sub(r"[\s，,！!。\.]", "", text.casefold())
    if key not in {"继续", "继续操作", "请继续", "请继续操作", "可以继续了", "继续执行", "继续刚才的任务", "resume"}:
        owner.panel.add("你已接管，未执行新操作。说或输入“继续”交还控制，或结束共享。", "hint")
        return None
    if not owner.action_fence.released.is_set():
        owner.panel.add("前一步正在释放键鼠，退出后请再说“继续”。", "hint")
        return None
    s = owner.session
    s.control_paused = False
    s.after = monotonic()
    if s.options.autonomous:
        s.collaboration.local("交还操作")
    if s.feed:
        s.feed.refresh()
    owner.refresh()
    if not s.interrupted_goal:
        owner.panel.add("已交还控制。请说明下一步。", "hint")
        return None
    # 未执行的首步可按原话重新规划。已有动作只能结合新画面和历史核对，不能重放原命令。
    if s.goal or s.input_pending:
        return text
    return s.interrupted_goal
