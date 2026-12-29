"""本机实时输入、只读预分析和定稿后的文字与工具调度。"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event
from time import monotonic

from nowtime.application.ports.registry import resolve as service
from nowtime.application.ports.runtime import mailbox, QTimer, QSignalBlocker

from nowtime.core import profiles as providers
from nowtime.application.conversation import delegation, interaction
from nowtime.application.conversation.listening import VoiceTurns
from nowtime.core import observation as desktop
from nowtime.application.ports.vision import server
from nowtime.application import session as realtime
from nowtime.application.ports.audio import DeepAudio, TurnAudio
from nowtime.application.actions.worklist import Worklist


@dataclass(eq=False)
class Decision:
    words: str = field(repr=False)
    stop: Event = field(default_factory=Event)
    frame: object = field(default=None, repr=False)
    pending: list = field(default_factory=list, repr=False)
    token: int = -1
    when: float = field(default_factory=monotonic)
    draft: str = field(default="", repr=False)
    local: interaction.Match | None = field(default=None, repr=False)

    def matches(self, words, session, fence):
        if (
            self.stop.is_set()
            or self.words != words
            or session.closed.is_set()
            or not fence.released.is_set()
            or monotonic() - self.when > 2.5
        ):
            return False
        if session.source is None:
            return True
        latest = session.feed.latest(max_age=1.3)
        if not self.frame or not latest or self.frame.created <= max(session.after, fence.finished_at):
            return False
        if (self.frame.rect, self.frame.title, self.frame.text) != (
            latest.rect,
            latest.title,
            latest.text,
        ):
            return False
        if latest.changed and latest.version > self.frame.version:
            return False
        if self.frame.autonomous and (not latest.snapshot or
                session.collaboration.encode(latest.snapshot) != self.frame.collaboration):
            return False
        if not interaction.same_view(self.frame, latest):
            return False
        return not any(item.version > self.frame.version for item in session.feed.history())


class DeepRoom:
    """显式选择输入来源和模型，未选模型时只在本机处理。"""

    def __init__(self, c, session):
        self.c = c
        self.s = session
        self.closed = Event()
        self.signal = mailbox(self.accept)
        self.active = self.preview = self.reserved = None
        self.settle = QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(self.prefetch)
        self.expire = QTimer(self)
        self.expire.setSingleShot(True)
        self.expire.timeout.connect(self.discard_preview)
        self.rest = QTimer(self)
        self.rest.setSingleShot(True)
        self.rest.timeout.connect(self.unfinished)
        self.voice_turns = VoiceTurns()
        self.draft = self.voice_turns.draft
        self.dispatched = 0
        self.attempted = False
        self.sent = self.reused = 0
        self.voice_start = self.first_token = 0
        self.started = monotonic()
        self.local = interaction.Interaction(session)
        self.analysis = delegation.Analysis(self)
        provider = session.options.provider
        self.vision = server() if provider == providers.LOCAL_VISION else None
        self.channel = (service("tool_calls").FlashSession(provider, local_server=self.vision)
                        if provider else None)
        self.audio_off = not session.options.mic
        self.io = self.detector = None
        if not self.audio_off:
            self._new_input()

    def _new_input(self):
        """每次显式开麦创建独立转写流，旧设备回调不能改变新流状态。"""
        self.detector = TurnAudio() if self.s.options.early else None
        stream = DeepAudio(lambda kind, value: self.hear(kind, value, source=stream), observer=self.detector)
        self.io = stream

    def begin(self):
        c = self.c
        w = c.panel
        with QSignalBlocker(w.mic):
            w.mic.setChecked(not self.audio_off)
        w.thumbnail.setVisible(bool(self.s.source))
        c.activity = "" if self.audio_off else "准备本地听音…"
        self.start_workers()

    def start_workers(self):
        if self.vision:
            self.vision.start()
        if self.channel:
            self.channel.warm()
        if self.io:
            self._start_input()

    def _start_input(self):
        """本机识别故障只影响输入，已选择的来源与推理通道仍归原会话。"""
        try:
            if self.detector:
                self.detector.start()
            self.io.start()
        except Exception:
            self.hear("error", "无法启动语音识别。")

    def retry_audio(self):
        """只响应用户重新开麦，不等待或抢占仍在关闭的设备。"""
        if not self.audio_off or self.closed.is_set():
            return
        c = self.c
        if (self.io and not self.io.wait_closed(0)) or (self.detector and not self.detector.wait_closed(0)):
            with QSignalBlocker(c.panel.mic):
                c.panel.mic.setChecked(False)
            c.panel.add("正在释放麦克风，请稍后重试。", "hint")
        else:
            self._new_input()
            self.audio_off = False
            self.voice_turns.supersede(reset=True)
            self._start_input()
        c.refresh()

    def _lost_input(self, token, message):
        """放弃不完整的语音与旧提议，在同一共享中保留键盘入口。"""
        c = self.c
        if not self.s.source:
            c.link.fail(str(message))
            return
        self.mute()
        if c.stop is token:
            self.analysis.cancel()
            c.hold()
        c.panel.add(str(message) + " 已关闭麦克风，仍在共享。可打字或点击麦克风重试。", "hint")
        c.refresh()

    def mute(self):
        """关麦只撤销语音预览和在途转写，窗口与服务继续归当前协作。"""
        c = self.c
        self.audio_off = True
        if self.io:
            self.io.close()
        if self.detector:
            self.detector.close()
        self.supersede_voice()
        c.listening = False
        with QSignalBlocker(c.panel.mic):
            c.panel.mic.setChecked(False)
        if not c.busy:
            c.activity = ""

    def hear(self, kind, value, *, source=None):
        if self.closed.is_set() or self.audio_off or (source is not None and source is not self.io):
            return
        stamp = None
        if kind in VoiceTurns.KINDS:
            with self.voice_turns.lock:
                stamp = self.voice_turns.stamp(kind, value)
                if stamp != self.voice_turns.epoch or self.c.deep is not self:
                    return
                if kind == "onset":
                    self.cut_now()
                elif (
                    kind in ("partial", "final")
                    and value
                    and self.s.options.operate
                    and (self.c.busy or self.c.working or self.c.pending)
                ):
                    # Quiet corrections may reach ASR without a VAD edge.
                    self.cut_now()
                stamp = stamp, self.voice_turns.sequence
        elif kind == "error":
            # 先让排在 Qt 队列里的语音定稿失效，不能等界面收到设备故障。
            token = self.c.stop
            stamp = (self.io if source is None else source, token)
            if self.c.deep is self:
                token.set()
            self.voice_turns.supersede(reset=True)
            if self.preview:
                self.preview.stop.set()
            kind = "device_error"
        elif kind == "listening":
            stamp = self.io
        self.signal.emit(stamp, kind, value)

    def cut_now(self):
        if self.c.deep is self:
            self.c.stop.set()
        preview = self.preview
        if preview:
            preview.stop.set()

    def discard_preview(self):
        self.expire.stop()
        self.c.panel.preview_text("")
        if self.preview:
            self.preview.stop.set()
            self.preview = None

    def supersede_voice(self):
        self.voice_turns.supersede()
        self.settle.stop()
        self.c.link.preview()
        self.local.clear(self.c.panel)
        self.rest.stop()
        self.attempted = self.c.near = False
        self.c.panel.partial.hide()
        self.discard_preview()

    def cancel(self):
        self.c.link.preview()
        self.local.clear(self.c.panel)
        self.settle.stop()
        self.discard_preview()
        if self.active:
            self.active.stop.set()
            self.active = None

    def close(self):
        self.closed.set()
        self.rest.stop()
        self.draft.reset()
        self.cancel()
        self.analysis.cancel()
        self.local.close()
        if self.vision:
            self.vision.close()
        if self.reserved:
            self.reserved.stop.set()
            self.reserved = None
        if self.channel:
            self.channel.close()
        if self.detector:
            self.detector.close()
        if self.io:
            self.io.close()

    def join(self):
        if self.vision:
            self.vision.wait_closed()
        self.local.join()
        if self.io:
            self.io.wait_closed(2)
        if self.channel:
            self.channel.wait_closed()
        if self.detector:
            self.detector.wait_closed()

    def _run(self, job, steps, *, verify=None, tentative=False):
        s = self.s
        dialogue = s.dialogue.copy()
        since = s.after
        fence = self.c.action_fence

        def post(kind, value):
            if not (job.stop.is_set() or self.closed.is_set()):
                self.signal.emit(job, kind, value)

        def run():
            try:
                frame = None
                history = ()
                if s.source:
                    packet = s.frame_for_turn(job.stop, since, fence)
                    if packet is None:
                        return
                    frame, history = packet
                job.frame = frame
                if job.stop.is_set() or self.closed.is_set():
                    return
                if not tentative and not steps and not verify and frame and frame.autonomous:
                    from nowtime.application.actions import daily

                    if daily.first_step(s, s.options.provider, frame, job.words, job.stop, post, fence):
                        return
                if not tentative:
                    if verify:
                        post(
                            "local",
                            interaction.Match(
                                verify.verify(frame, after=max(since, fence.finished_at))
                            ),
                        )
                        return
                    if not steps:
                        match = self.local.resolve(job.words, frame, final=True)
                        if match:
                            post("local", match)
                            return
                if self.channel is None:
                    post("local", interaction.Match("本机未找到匹配的控件。" if frame else ""))
                    return
                if self.vision:
                    self.vision.ensure(job.stop)
                    if job.stop.is_set() or self.closed.is_set():
                        return
                    if frame:
                        packet = s.frame_for_turn(job.stop, since, fence)
                        if packet is None:
                            return
                        latest, history = packet
                        if not interaction.same_view(frame, latest) or any(
                            item.version > frame.version for item in history
                        ):
                            post("error", "画面已更新，请按当前画面重新提问。")
                            return
                        frame = job.frame = latest
                service("tool_calls").run(
                    frame,
                    history,
                    job.words,
                    dialogue,
                    steps,
                    self.local.may_operate(job.words),
                    job.stop,
                    post,
                    channel=self.channel,
                )
            except (providers.ProviderError, desktop.DesktopError, ValueError) as exc:
                post("error", str(exc))
            except Exception:
                post("error", "实时推理失败，请重试。")

        self.sent += 1
        self.c.launch(run)

    def prefetch(self):
        words = self.draft.partial
        if (
            self.closed.is_set()
            or self.dispatched != self.voice_turns.sequence
            or self.draft.resumed
            or self.settle.isActive()
            or self.s.options.autonomous
            or not self.s.options.early
            or self.s.options.operate
            or self.attempted
            or not self.draft.quiet
            or self.c.busy
            or not 3 <= len(words) <= 280
            or realtime.command(words) != "direct"
            or self.c.panel.entry.toPlainText().strip()
        ):
            return
        if delegation.parse(words) or self.local.handles(words):
            return
        # Incomplete speech commonly ends with a brief VAD pause. Allow one
        # speculative request per utterance, reserving it for the likely ending.
        detector = self.detector
        cue = detector.last if detector else None
        if cue and monotonic() - cue.when < 0.18 and cue.complete < 0.36:
            self.settle.start(80)
            return
        self.attempted = True
        self.preview = Decision(words)
        self.expire.start(2500)
        self._run(self.preview, [], tentative=True)

    def unfinished(self):
        if self.draft.prefix and not self.closed.is_set() and self.draft.quiet and not self.draft.partial:
            self.draft.reset()
            self.attempted = False
            self.c.panel.partial.hide()
            self.c.panel.add("听到你继续说话，但没听清后半句。请再说一次。", "hint")

    def commit(self, text):
        self.rest.stop()
        self.draft.reset()
        self.expire.stop()
        self.settle.stop()
        self.attempted = False
        job = self.preview
        if (
            job
            and not self.s.options.autonomous
            and job.matches(text, self.s, self.c.action_fence)
            and not any(kind in ("error", "proposal") for kind, _ in job.pending)
            and realtime.command(text) == "direct"
        ):
            self.preview = None
            self.reserved = job
        else:
            self.discard_preview()
        try:
            if text:
                self.c.direct(text)
        finally:
            if self.reserved:
                self.reserved.stop.set()
                self.reserved = None

    def request(self):
        c = self.c
        c.activity = "正在看…" if self.s.source else "正在想…"
        if not c.steps:
            self.voice_start = monotonic()
            self.first_token = 0
        verify = self.active.local if self.active and c.steps else None
        if self.active:
            self.active.stop.set()
        job, self.reserved = self.reserved, None
        reuse = job is not None
        if not reuse:
            job = Decision(c.question)
        job.token = c.generation
        self.active = job
        c.stop = job.stop
        c.refresh()
        if reuse:
            self.reused += 1
            pending, job.pending = job.pending, []
            for kind, value in pending:
                self.model(job, kind, value)
        else:
            self._run(job, c.steps.copy(), verify=verify)

    def model(self, job, kind, value):
        c = self.c
        if job.stop.is_set():
            return
        if job is self.preview:
            if kind in ("error", "proposal") or self.s.options.operate:
                self.discard_preview()
                return
            if kind == "chunk" and len(job.draft) < 180:
                if not job.matches(self.draft.partial, self.s, c.action_fence):
                    self.discard_preview()
                    return
                job.draft = (job.draft + value)[:180]
                c.panel.preview_text(job.draft)
            job.pending.append((kind, value))
            return
        if job is not self.active or c.generation != job.token or c.stop.is_set():
            return
        if kind == "result":
            if c.reply is None:
                c.reply = c.panel.add(value)
            else:
                c.reply.setText(value)
            c.on_message(job.token, "finish", value)
            return
        if kind == "local":
            if job.frame and not interaction.same_view(job.frame, self.s.feed.latest(max_age=1.5)):
                c.on_message(job.token, "error", "画面已更新，本次结果无法核实，请重新确认。")
                return
            if value.plan:
                job.local = value
                self.model(job, "proposal", value.plan)
                return
            if value.position:
                self.local.indicate(c.panel, job.frame, value)
            if interaction.read_command(job.words):
                # Keep locally extracted text out of future provider requests.
                self.s.last_user = ""
            if value.text:
                self.model(job, "chunk", value.text)
            self.model(job, "finish", value.text)
            return
        if kind == "chunk":
            if not self.first_token:
                self.first_token = monotonic()
            if c.reply is None:
                c.reply = c.panel.add("…")
        elif kind in ("finish", "proposal", "check_activity"):
            waiting = self.s.source and not self.s.feed.latest(max_age=1.5)
            if (kind == "proposal" and not isinstance(value, Worklist) and not waiting
                    and not self.s.same_scene(value)):
                if (self.s.options.autonomous and self.channel and not job.local and not value.direct
                        and self.s.collaboration.yielded(value)):
                    c.reply = None
                    c.on_message(job.token, "check_activity", None)
                    return
                c.on_message(job.token, "error", "窗口发生变化，未执行旧操作。请按当前画面重新说明。")
                return
            if kind in ("proposal", "check_activity"):
                c.reply = None
        c.on_message(job.token, kind, value)

    def accept(self, job, kind, value):
        c = self.c
        if self.closed.is_set() or c.deep is not self or c.closing:
            return
        w = c.panel
        if kind == "device_error":
            # 旧设备的故障可能在关麦重开后才送达，不能关闭新一轮输入。
            stream, token = job
            if not self.audio_off and stream is self.io:
                self._lost_input(token, value)
            return
        if kind == "listening":
            if self.audio_off or (job is not None and job is not self.io):
                return
        elif kind in VoiceTurns.KINDS:
            epoch, sequence = job
            if epoch != self.voice_turns.epoch or sequence < self.dispatched:
                return
            self.dispatched = sequence
            if kind == "final" and sequence < self.voice_turns.sequence:
                # This turn ended before a newer onset already queued for Qt.
                # Keep unfinished clauses (partial/quiet) for pause joining,
                # but never dispatch a stale final into a new foreground or analysis.
                self.draft.reset()
                self.attempted = False
                self.settle.stop()
                self.discard_preview()
                return
        elif job is not None:
            self.model(job, kind, value)
            return
        if kind == "error":
            c.link.fail(str(value))
            return
        if kind == "listening":
            c.listening = bool(value)
            if value:
                c.activity = ""
        elif kind in VoiceTurns.KINDS:
            if getattr(self.s, "reviewing", False) is True:
                return
            if getattr(self.s, "lesson", None) is not None:
                from nowtime.application.skills.teaching import Lesson
                if isinstance(self.s.lesson, Lesson):
                    if kind == "final" and realtime.command(value) in ("end", "hold"):
                        c.direct(value)
                    return
            if kind == "onset":
                c.link.preview()
                self.rest.stop()
                self.draft.onset()
                self.discard_preview()
                self.s.silence()
                c.hold()
                if self.channel:
                    self.channel.warm()
                c.near = True
                c.heard_until = monotonic() + 35
            elif kind == "quiet":
                self.draft.quiet = True
                c.near = False
                c.not_before = monotonic() + 2
                if self.draft.prefix and not self.draft.partial:
                    self.rest.start(1650)
                # Let the online decoder complete its in-flight block before guessing.
                cue = self.detector.last if self.detector else None
                settled = cue and monotonic() - cue.when < 0.16 and cue.complete >= 0.7
                self.settle.start(30 if settled else 155)
            elif kind == "partial":
                if c.busy or c.pending or c.working:
                    c.hold()
                self.s.silence()
                words, revised = self.draft.revise(value)
                if self.s.feed and revised:
                    c.link.preview(words)
                if self.preview and self.draft.partial != self.preview.words:
                    self.discard_preview()
                c.near = not self.draft.quiet
                c.heard_until = monotonic() + 4
                c.not_before = monotonic() + 2
                w.partial.setText("正在听  " + words[-18:])
                w.partial.show()
                if revised and self.draft.quiet:
                    self.settle.stop()
                self.prefetch()
            else:
                c.link.preview()
                words = self.draft.finish(value)
                if words is None:
                    self.local.clear(w)
                    if self.draft.quiet:
                        self.rest.start(1650)
                    self.discard_preview()
                    self.settle.stop()
                    w.partial.setText("继续听  " + self.draft.prefix[-18:])
                    w.partial.show()
                    return
                c.near = False
                c.not_before = monotonic() + 1
                w.partial.hide()
                self.local.clear(w)
                self.commit(words)
        c.refresh()

    def tick(self, now, frame=None):
        w = self.c.panel
        if self.local:
            self.local.observe(w, frame, now)
        if self.s.source is None:
            w.scope_title.setText("仅麦克风 · 文字回复")
        if (
            self.preview
            and self.preview.draft
            and not self.preview.matches(self.draft.partial, self.s, self.c.action_fence)
        ):
            self.discard_preview()
        secs = int(now - self.started)
        elapsed = f"{secs // 60:02d}:{secs % 60:02d}"
        status = "文字输入" if self.audio_off else "语音输入"
        diagnostics = []
        if self.s.source:
            diagnostics.append(f"采样 {self.s.latest_version}")
            if self.s.alerts:
                status = f"已提醒 {self.s.sent} 次"
        if self.analysis and self.analysis.active:
            status = "后台分析中"
        elif self.preview:
            status = "正在预览"
        if self.voice_start and self.first_token:
            diagnostics.append(f"定稿至首字 {max(0, self.first_token - self.voice_start) * 1000:.0f} ms")
        diagnostics.append(f"预判命中 {self.reused} 次，主动跟进 {self.s.sent} 次，衔接停顿 {self.draft.joins} 次。")
        w.scope_status(f"{status} · {elapsed}", "\n".join(diagnostics))
