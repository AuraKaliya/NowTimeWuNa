"""Live model callbacks and single-step tool approvals share the Qt owner thread."""

from __future__ import annotations

from collections import deque
from threading import Event
from time import monotonic

from nowtime.application.ports.runtime import mailbox, QSignalBlocker

from nowtime.application.conversation import awareness
from nowtime.core import observation as desktop
from nowtime.application.modes import native_tools
from nowtime.application.actions import dispatch as operations
from nowtime.application import session as realtime
from nowtime.application.ports.audio import NativeAudio
from nowtime.application.ports.models import Wire


class Call:
    """Fast paths run independently of Qt, including device playback and the stop flag."""

    def __init__(self, c, s, emit):
        self.closed = Event()
        self.engine = s.options.native
        self.emit = emit
        self.s = s
        self.gate = native_tools.Gate(s)
        self.io = NativeAudio(self.receive, c.cfg.headphones, overlap=self.engine.duplex)
        self.io.set_muted(not c.cfg.read_aloud)
        self.wire = Wire(
            self.engine,
            native_tools.instructions(c.cfg.name, s.options.operate)
            + (awareness.BACKGROUND if s.options.autonomous else ""),
            native_tools.tools(s.options.operate, files=s.options.autonomous),
            s.feed.latest,
            self.receive,
        )
        self.cancel = Event()
        self.suspended = False
        self.epoch = 0
        self.seen = deque(maxlen=160)
        self.request = None
        self.limit = 0.0
        self.began = monotonic()
        self.rows = {}
        self.local_onset = 0
        self.working_after = None
        self.queued_auto = False
        self.due = 0.0
        self.active = False

    def receive(self, kind, value):
        if self.closed.is_set():
            return
        if kind == "pcm":
            self.wire.pcm(value)
            return
        if kind == "audio":
            if not self.suspended:
                self.io.play(value)
            return
        if kind in ("onset", "interrupted", "speech_start", "error", "drain"):
            # Stop queued input even while the UI thread is handling activation.
            self.cancel.set()
            if kind == "onset":
                self.local_onset = monotonic()
                self.suspended = False
                if self.engine.region:
                    self.wire.command("interrupt")
            elif kind in ("interrupted", "speech_start", "drain", "error"):
                self.io.stop_playback()
            if kind != "interrupted" or not self.engine.region:
                self.epoch += 1
        self.emit(self, self.epoch, kind, value)

    def close(self):
        self.closed.set()
        self.cancel.set()
        self.suspended = True
        self.wire.close()
        self.io.close()
        self.rows.clear()
        self.gate.retire()

    def join(self):
        self.io.wait_closed()
        self.wire.wait_closed()


class NativeHub:

    def __init__(self, owner):
        self.c = owner
        self.call = None
        self.update = mailbox(self.deliver)

    def begin(self, s):
        c = self.c
        w = c.panel
        call = self.call = Call(c, s, self.update.emit)
        c.activity = "连接实时模型…"
        w.entry.setReadOnly(True)
        with QSignalBlocker(w.mic):
            w.mic.setChecked(True)
        w.add(call.engine.name + "。连接时持续共享所选画面和麦克风，Esc 结束。", "hint")
        call.wire.start()
        c.refresh()

    def end(self):
        call, self.call = self.call, None
        if not call:
            return
        call.close()
        self.c.launch(call.join)
        self.c.panel.entry.setReadOnly(False)
        self.c.panel.partial.hide()
        self.c.near = False
        self.c.listening = False
        self.c.speaking = False
        self.c.pet.level = 0

    def _answer(self, call, data):
        if call.request:
            ident, name = call.request
            call.request = None
            call.working_after = None
            call.queued_auto = False
            call.wire.command("result", ident, name, data)

    def abort(self, *, manual=False):
        c = self.c
        call = self.call
        if not call:
            return
        call.cancel.set()
        if manual:
            call.epoch += 1
            call.suspended = True
            call.io.stop_playback()
            call.wire.command("interrupt")
        call.gate.retire()
        call.s.after = monotonic()
        self._answer(call, {"error": "用户已打断。可能只执行了一部分，等待新指令并核对最新窗口。"})
        c.cancel()
        call.rows.pop("caption", None)
        if manual:
            c.activity = "已暂停 · 说话继续"
            c.refresh()

    def typed(self, text):
        call = self.call
        if not call or call.engine.duplex or not call.active:
            return
        self.abort(manual=True)
        call.suspended = False
        call.gate.arm(text)
        self.c.activity = ""
        self.c.panel.add(text, "user")
        call.wire.command("text", text)
        self.c.refresh()

    def _caption(self, call, kind, value):
        w = self.c.panel
        channel = kind.split("_")[0]
        if kind.endswith("_end"):
            row = call.rows.pop(channel, None)
            if row and channel == "heard":
                final = row[1].strip()
                intent = realtime.command(final)
                if intent == "end":
                    self.c.disarm()
                elif intent == "hold":
                    self.abort(manual=True)
                elif call.gate.armed and self.c.session and self.c.session.options.autonomous:
                    if call.gate.final_text and call.gate.final_text != final:
                        self.abort()
                        return
                    call.gate.ticket = call.gate.snapshot = None
                    call.gate.final_text = final
                    self.c.session.collaboration.begin(final)
            return
        if channel == "caption" and call.suspended:
            return
        if not isinstance(value, str) or not value:
            return
        row = call.rows.get(channel)
        if row is None or len(row[1]) > 350 or row[2] not in w.messages:
            msg = w.add("…", "user" if channel == "heard" else "bubble")
            row = call.rows[channel] = [msg, "", msg.parentWidget()]
        preview = kind.endswith("_preview")
        if not preview:
            row[1] += value[:1200]
        row[0].setText(row[1] + (value[:160] if preview else ""))

    def deliver(self, call, epoch, kind, value):
        c = self.c
        if call is not self.call or call.closed.is_set() or c.closing:
            return
        if kind == "error":
            c.link.fail(str(value))
            return
        if kind == "ready":
            call.active = True
            c.activity = "正在连接音频设备…"
            c.panel.entry.setReadOnly(call.engine.duplex)
            call.io.start()
        elif kind == "drain":
            call.active = False
            self.abort()
            c.activity = "正在恢复实时连接…"
            c.panel.entry.setReadOnly(True)
        elif kind == "resumed":
            call.active = True
            c.activity = ""
            c.panel.entry.setReadOnly(call.engine.duplex)
        elif kind == "listening":
            c.listening = bool(value)
            if value:
                c.activity = ""
        elif kind == "speaking":
            c.speaking = bool(value)
        elif kind == "level":
            c.pet.level = float(value)
            return
        elif kind in ("onset", "speech_start"):
            self.abort()
            call.suspended = False
            c.activity = ""
            call.gate.arm()
            c.near = True
            c.heard_until = monotonic() + 45
            if kind == "onset":
                call.rows.pop("heard", None)
        elif kind == "interrupted":
            self.abort()
            if not call.engine.region and monotonic() - call.local_onset < 4:
                call.gate.arm()
        elif kind in ("quiet", "speech_end"):
            c.near = False
        elif kind.startswith(("heard", "caption")):
            self._caption(call, kind, value)
            return
        elif kind == "turn_end":
            call.rows.pop("caption", None)
            call.rows.pop("heard", None)
        elif kind == "cancel_calls":
            if call.request and call.request[0] in value:
                self.abort()
        elif kind == "call":
            self._tool(call, epoch, *value)
            return
        c.refresh()

    def _tool(self, call, epoch, ident, name, args):
        c = self.c
        if not isinstance(ident, str) or not 0 < len(ident) <= 256 or not isinstance(name, str):
            c.link.fail("实时工具标识异常。")
            return
        if ident in call.seen:
            return
        call.seen.append(ident)

        def answer(result):
            call.wire.command("result", ident, name, result)

        if (
            not call.active
            or call.suspended
            or epoch != call.epoch
            or call.request
            or c.working
            or c.pending
            or not c.action_fence.released.is_set()
            or not isinstance(args, dict)
            or not call.s.options.operate
        ):
            answer({"error": "该步已取消、无权限或前一步尚未结束，禁止重试。"})
            return
        try:
            call.s.after = max(call.s.after, c.action_fence.finished_at)
            if name == native_tools.READ and not args:
                call.gate.check()
                call.s.after = monotonic()
                call.s.feed.refresh()
                call.gate.ticket = call.gate.snapshot = None
                # Don't make the model guess when a command arrives before the
                # first post-interruption frame or the end of the new utterance.
                call.request = (ident, name)
                call.limit = monotonic() + 6
                call.cancel = Event()
                return
            if name != native_tools.ACT:
                raise desktop.DesktopError("不支持的工具。")
            plan = call.gate.propose(args)
        except (desktop.DesktopError, ValueError, KeyError, TypeError) as exc:
            message = str(exc) if isinstance(exc, desktop.DesktopError) else "动作参数无效。"
            answer({"error": message})
            c.panel.add(message, "hint")
            return
        c.cancel()
        c.stop = call.cancel = Event()
        if epoch != call.epoch or call.closed.is_set():
            c.stop.set()
            answer({"error": "已被新指令替换。"})
            return
        call.request = (ident, name)
        call.limit = monotonic() + 15
        c.busy = True
        call.queued_auto = operations.queue(c, plan, call.gate.steps + 1)
        if call.queued_auto:
            call.due = monotonic() + operations.pause_before_step(c) / 1000
        c.refresh()

    def completed(self, kind, value, *, outcome=None):
        c = self.c
        call = self.call
        if not call or not call.request:
            return
        c.working = False
        c.restore_windows()
        if kind == "error":
            self._answer(call, {"error": value, "note": "可能只完成部分操作，请勿自动重试。"})
            c.panel.add(value, "alert")
            call.gate.retire()
            c.cancel()
            return
        call.gate.executed(value)
        call.outcome = outcome
        c.panel.add(outcome or operations.receipt(value), "hint")
        c.activity = "核对窗口…"
        call.working_after = monotonic()
        c.refresh()

    def tick(self, frame, mode, now):
        call = self.call
        if not call:
            return
        c = self.c
        w = c.panel
        if frame:
            w.show_frame(frame, mode, 0, False,
                         collaboration=call.s.collaboration if call.s.options.autonomous else None)
            seconds = int(now - call.began)
            state = "通话中" if c.listening else "正在连接"
            w.scope_status(f"{state} · {seconds // 60:02d}:{seconds % 60:02d}",
                           f"已上传 {call.wire.frames} 帧画面")
        if call.request and call.request[1] == native_tools.READ:
            if not call.cancel.is_set() and not c.near and frame and frame.created > call.s.after:
                try:
                    self._answer(call, call.gate.observe())
                except desktop.DesktopError as exc:
                    self._answer(call, {"error": str(exc)})
            elif now > call.limit:
                self._answer(call, {"error": "用户仍在说话或尚未取得新画面，请稍后重新观察。"})
            return
        if c.pending and now > call.limit:
            self.abort(manual=True)
            w.add("操作提议已过期。请重新说明要求。", "hint")
        elif c.pending and call.queued_auto and not c.near and now >= call.due:
            call.queued_auto = False
            c.auto_step(c.generation, c.pending)
        elif c.pending and not call.queued_auto:
            w.step.setText(f"第 {call.gate.steps + 1} 步 · {int(call.limit - now) + 1}s")
        if call.working_after and call.request and not call.cancel.is_set():
            fresh = frame and frame.created > max(call.s.after, c.action_fence.finished_at)
            if fresh and c.action_fence.released.is_set():
                result = {"status": "executed", "step": call.gate.steps}
                if getattr(call, "outcome", None):
                    result["note"] = call.outcome
                if call.gate.steps < 12:
                    try:
                        result.update(call.gate.observe())
                    except desktop.DesktopError:
                        result["note"] = "需要重新核对画面。"
                self._answer(call, result)
                c.cancel()
            elif now - call.working_after > 3.5:
                self._answer(call, {"error": "已提交动作但无法核对，禁止重试。"})
                call.gate.retire()
                c.cancel()
