"""One explicit, read-only analysis per text room. No action/approval channel."""

import re
from threading import Event, Lock

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from nowtime.adapters.models import tool_calls as deep_model


def parse(text):
    value = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text.strip())
    if value.rstrip("。！!") in ("取消后台分析", "停止后台分析", "结束后台分析"):
        return "cancel", ""
    match = re.fullmatch(r"(?:请)?后台分析[\s，,：:]*(.*)", value, re.S)
    if match:
        return "start", match[1].strip()
    return None


class Analysis(QObject):
    """A task survives foreground turns but never a scope change or an explicit stop."""

    done = Signal(object, str, str)

    def __init__(self, room):
        super().__init__(room)
        self.room = room
        self.active = None
        self._lock = Lock()
        self._next = None
        self._running = False
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.expire)
        self.done.connect(self.deliver, Qt.QueuedConnection)

    def expire(self):
        if self.active:
            self.cancel()
            self.room.c.panel.add("后台分析已超时。", "hint")
            self.room.c.refresh()

    def _drain(self):
        # One in flight and only the latest replacement, even during slow cancellation.
        while True:
            with self._lock:
                fn, self._next = self._next, None
                if fn is None:
                    self._running = False
                    return
            fn()

    def cancel(self, *, announce=False):
        self.deadline.stop()
        with self._lock:
            self._next = None
        token, self.active = self.active, None
        if token:
            token.set()
        if announce:
            self.room.c.panel.add("已取消后台分析。" if token else "当前没有后台分析。", "hint")

    def handle(self, text):
        command = parse(text)
        if not command:
            return False
        kind, prompt = command
        r = self.room
        c, s = r.c, r.s
        if kind == "cancel":
            self.cancel(announce=True)
        elif not prompt:
            c.panel.add("请在“后台分析”后说明要分析的内容。", "hint")
        elif not r.channel or r.vision:
            c.panel.add("后台分析需要支持并发的对话服务。本机模式仅处理前台问题。", "hint")
        else:
            self.cancel()
            s.silence()
            self.active = token = Event()
            self.deadline.start(60_000)
            since, fence, dialogue = s.after, c.action_fence, s.dialogue.copy()
            c.panel.add(text, "user")
            c.panel.add("正在后台只读分析。可继续提问，或说“取消后台分析”。", "hint")

            def post(event, value):
                if event in ("finish", "error") and not token.is_set() and not r.closed.is_set():
                    self.done.emit(token, event, value)

            def run():
                frame, history = None, ()
                try:
                    if s.source:
                        packet = s.frame_for_turn(token, since, fence)
                        if packet is None:
                            return
                        frame, history = packet
                    if not token.is_set() and not r.closed.is_set():
                        deep_model.run(
                            frame, history, prompt, dialogue, [], False, token, post, channel=r.channel
                        )
                except Exception:
                    post("error", "后台分析未完成。")

            with self._lock:
                self._next = run
                launch = not self._running
                self._running = True
            if launch:
                c.launch(self._drain)
        c.refresh()
        return True

    def deliver(self, token, event, value):
        r = self.room
        if (
            self.active is not token
            or token.is_set()
            or r.closed.is_set()
            or r.s.closed.is_set()
            or r.c.deep is not r
            or r.c.closing
        ):
            return
        self.deadline.stop()
        self.active = None
        title = "后台分析 · 取自任务开始时的画面" if r.s.source else "后台分析"
        if event == "finish":
            r.c.panel.add(title + "\n" + value)
        else:
            r.c.panel.add("后台分析未完成。", "alert")
        r.c.refresh()
