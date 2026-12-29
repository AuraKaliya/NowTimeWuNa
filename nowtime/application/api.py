"""面向面板、托盘和其他客户端的会话命令及只读视图。"""

from dataclasses import dataclass
from uuid import uuid4

from nowtime.application.ports import observation, vision


@dataclass(frozen=True)
class SessionState:
    session_id: str
    turn_id: int
    mode: str
    busy: bool
    action_id: str | None
    observation: str
    pointer_mode: str
    executing: bool
    collaboration: str = ""


class SessionView:
    """多个显示位置观察同一份状态，永不在通知中排队画面。"""

    def __init__(self, owner):
        """绑定唯一会话宿主并初始化隐式聊天。"""
        self.owner = owner
        self.chat_id = uuid4().hex
        self.generation = 0
        self.pending = None
        self._listeners = set()
        self._last = None
        self._decided = None

    def snapshot(self):
        """提取 UI 需要的值，排除输入文本、密钥及控件对象。"""
        c = self.owner
        s = c.session
        observation_state = "未共享"
        if s and getattr(s.options, "once", False) is True:
            observation_state = "按需观察" if s.goal.active else s.goal.phase
        elif s and s.feed:
            observation_state = "等待恢复" if s.stale else ("观察中" if s.latest_version else "等待首帧")
        return SessionState(
            s.session_id if s else self.chat_id, self.generation,
            s.options.mode if s else "对话", c.busy,
            self.pending.action_id if self.pending else None, observation_state,
            c.cfg.pointer_mode, not c.action_fence.released.is_set(),
            s.collaboration.status() if s and s.options.autonomous else "",
        )

    def subscribe(self, listener):
        """订阅并立即交付当前快照，返回可重复调用的注销操作。"""
        self._listeners.add(listener)
        listener(self.snapshot())
        return lambda: self._listeners.discard(listener)

    def publish(self):
        """只发布实际变更，允许回调注销自身。"""
        state = self.snapshot()
        if state != self._last:
            self._last = state
            for listener in tuple(self._listeners):
                listener(state)
        return state

    def list_sources(self):
        """只枚举候选窗口。"""
        return observation.list_sources()

    def capabilities(self, selection):
        """以用户选定的范围报告本机组件的静态可用性。"""
        return {key: bool(selection and selection.vision and ready)
                for key, ready in vision.capabilities().items()}


class SessionCommands(SessionView):
    """所有变更由主线程串行应用，停止信号仍可由音频线程立即置位。"""

    def start(self, options):
        """启动新范围，连接状态和首帧由观察通知给出。"""
        self.owner.link.begin(options)
        return self.owner.session.session_id if self.owner.session else None

    def submit(self, session_id, text, *, continue_turn=None):
        """拒绝过期会话输入，接受本次正式文本。"""
        if self.owner.closing or session_id != self.snapshot().session_id or not text:
            return None
        session = self.owner.session
        if session and getattr(session.options, "once", False) is True and session.goal.waiting:
            # 补充只能指向界面实际展示的那轮，迟到的发送按钮不能延长授权。
            if continue_turn != self.generation:
                return None
            self.owner.direct(text, continuing=True)
        elif continue_turn is not None:
            return None
        else:
            self.owner.direct(text)
        return self.generation

    def decide(self, action_id, accepted):
        """只能决定按下按钮时对应的那一步，拒绝迟到和重复输入。"""
        c = self.owner
        if (not self.pending or self.pending.action_id != action_id or c.closing
                or self._decided == action_id
                or c.working or c.stop.is_set()):
            return False
        if accepted:
            if c.near or (c.session and (c.session.options.autonomous or c.session.deferred)):
                return False
            self._decided = action_id
            c.execute()
        else:
            self._decided = action_id
            c.reject_step()
        return True

    def approve(self, action_id):
        """提交一次明确批准。"""
        return self.decide(action_id, True)

    def reject(self, action_id):
        """拒绝指定动作，不处理替代提议。"""
        return self.decide(action_id, False)

    def pause(self, turn_id):
        """暂停指定轮次，保留共享范围。"""
        if turn_id != self.generation:
            return False
        self.owner.manual_hold()
        return True

    def end(self, session_id):
        """仅结束指定会话，隐式聊天也换用新的身份。"""
        if session_id != self.snapshot().session_id:
            return False
        self.owner.disarm()
        self.chat_id = uuid4().hex
        self.publish()
        return True
