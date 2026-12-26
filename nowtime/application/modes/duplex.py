"""Local listening, early (uncommitted) Flash decisions, streaming speech and UI tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event, Lock
from time import monotonic

from nowtime.application.ports.registry import resolve as service
from nowtime.application.ports.runtime import mailbox, QTimer, QSignalBlocker

from nowtime.core import profiles as providers
from nowtime.application.conversation import delegation, interaction, turns
from nowtime.core import observation as desktop
from nowtime.application.ports.vision import server
from nowtime.application import session as realtime
from nowtime.application.ports.audio import DeepAudio
from nowtime.application.ports.audio import DeepSpeaker
from nowtime.application.modes.floor import Floor
from nowtime.application.actions.worklist import Worklist


@dataclass(eq=False)
class Decision:
    words: str = field(repr=False)
    stop: Event = field(default_factory=Event)
    frame: object = field(default=None, repr=False)
    pending: list = field(default_factory=list, repr=False)
    token: int = -1
    speculative: bool = False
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
        if session.options.text_reply and not interaction.same_view(self.frame, latest):
            return False
        return not any(item.version > self.frame.version for item in session.feed.history())


class VoiceTurns:
    """Retire *speech* only on a manual override, not every task generation.

    The input worker owns the current utterance until its final transcript.
    A manual override invalidates queued packets and late ASR revisions of that
    utterance. A normal onset cancelling an action must still allow its own final.
    """

    KINDS = ("onset", "quiet", "partial", "final")

    def __init__(self):
        self.lock = Lock()
        self.epoch = 0
        self.active = None

    def supersede(self, *, reset=False):
        with self.lock:
            self.epoch += 1
            if reset:
                self.active = None

    def stamp(self, kind):
        # Caller holds lock across the fast cancellation path. UI changes to
        # the task after supersede() returns cannot be cancelled by an old edge.
        if kind == "onset" or (kind == "partial" and self.active is None):
            self.active = self.epoch
        stamp = self.epoch if self.active is None else self.active
        if kind == "final":
            self.active = None
        return stamp


class DeepRoom:
    """One room per explicit share. No hidden fallback to an ASR upload or a text-only agent."""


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
        self.speech_epoch = 0
        self.audio_hits = 0
        self.partial = ""
        self.prefix = ""
        self.resumed = False
        self.before_pause = ""
        self.rest = QTimer(self)
        self.rest.setSingleShot(True)
        self.rest.timeout.connect(self.unfinished)
        self.joins = 0
        self.voice_turns = VoiceTurns()
        self.onsets = self.dispatched = 0
        self.quiet = False
        self.attempted = False
        self.sent = self.reused = 0
        self.voice_start = self.first_pcm = self.first_token = 0
        self.started = monotonic()
        self.cut = Event()
        self.output_open = False
        self.outbox = []
        self.text_reply = session.options.text_reply
        self.local = interaction.Interaction(session) if self.text_reply else None
        self.analysis = delegation.Analysis(self) if self.text_reply else None
        self.vision = (
            server()
            if self.text_reply and session.options.provider == providers.LOCAL_VISION
            else None
        )
        self.channel = None
        if self.text_reply:
            if session.options.provider:
                self.channel = service("tool_calls").FlashSession(
                    session.options.provider, text_reply=True, local_server=self.vision
                )
        elif session.options.early or session.options.autonomous:
            self.channel = service("tool_calls").FlashSession()
        self.floor = Floor(self)
        self.io = DeepAudio(
            self.hear,
            c.cfg.headphones,
            adaptive=self.floor.enabled,
            observer=self.floor.detector,
            **({"input_only": True} if self.text_reply else {}),
        )
        self.speaker = None if self.text_reply else DeepSpeaker(self.audio, session.options.deep)
        self.io.set_muted(not c.cfg.read_aloud)

    def begin(self):
        c = self.c
        w = c.panel
        with QSignalBlocker(w.mic):
            w.mic.setChecked(True)
        w.live.setChecked(False)
        w.deep.setChecked(True)
        if self.text_reply:
            w.sound.hide()
        w.thumbnail.setVisible(bool(self.s.source))
        c.activity = "准备本地听音…"
        self.start_workers()

    def start_workers(self):
        if self.vision:
            self.vision.start()
        if self.channel:
            self.channel.warm()
        if self.floor.detector:
            self.floor.detector.start()
        self.io.start()

    @property
    def pending(self):
        return bool(self.speaker and (self.speaker.pending or self.io.pending or self.outbox))

    def hear(self, kind, value):
        if self.closed.is_set():
            return
        stamp = None
        if kind in VoiceTurns.KINDS:
            with self.voice_turns.lock:
                stamp = self.voice_turns.stamp(kind)
                if stamp != self.voice_turns.epoch or self.c.deep is not self:
                    return
                if kind == "onset":
                    self.onsets += 1
                    value = self.floor.edge()
                elif (
                    kind in ("partial", "final")
                    and value
                    and self.s.options.operate
                    and (self.c.busy or self.c.working or self.c.pending)
                ):
                    # Quiet corrections may reach ASR without a VAD edge.
                    self.cut_now()
                stamp = stamp, self.onsets
        elif kind == "error":
            self.cut_now()
        self.signal.emit(stamp, kind, value)

    def cut_now(self):
        self.cut.set()
        if self.c.deep is self:
            self.c.stop.set()
        preview = self.preview
        if preview:
            preview.stop.set()
        if self.speaker:
            self.speaker.stop()
        self.io.stop_playback()

    def audio(self, kind, value):
        if self.closed.is_set():
            return
        if kind == "pcm":
            if self.cut.is_set():
                return
            if not self.first_pcm:
                self.first_pcm = monotonic()
            self.io.play(value)
        else:
            self.signal.emit(None, "tts_" + kind, (self.speech_epoch, value))

    def mute(self, muted):
        if not self.speaker:
            return
        self.io.set_muted(muted)
        if muted:
            self.discard_preview()
            self.floor.reset()
            self.speech_epoch += 1
            self.speaker.stop()
            self.io.stop_playback()
            self.outbox.clear()
            self.output_open = False

    def _open_output(self):
        if not self.speaker or self.cut.is_set() or not self.c.cfg.read_aloud or self.c.muted_turn:
            return
        if not self.output_open and not self.speaker.pending:
            self.speaker.begin()
            self.output_open = True

    def say(self, text, *, end=False):
        if not self.speaker or not self.c.cfg.read_aloud or self.cut.is_set() or self.c.muted_turn:
            return
        self._open_output()
        if not self.output_open:
            # A preceding action's spoken explanation is still arriving.
            self.outbox.append((text, end))
            return
        if text:
            self.speaker.feed(text)
        if end:
            self.output_open = False
            self.speaker.finish()

    def discard_preview(self):
        self.expire.stop()
        if self.text_reply:
            self.c.panel.preview_text("")
        if self.preview:
            self.preview.stop.set()
            self.preview = None
            if self.speaker and not self.speaker.pending:
                self.speaker.stop()

    def supersede_voice(self):
        self.voice_turns.supersede()
        if self.local:
            self.local.clear(self.c.panel)
        self.rest.stop()
        self.prefix = ""
        self.resumed = False
        self.floor.reset()
        if self.c.near or self.partial or self.preview:
            self.partial = ""
            self.quiet = self.attempted = self.c.near = False
            self.c.panel.partial.hide()
        self.discard_preview()

    def cancel(self):
        if self.local:
            self.local.clear(self.c.panel)
        self.floor.reset()
        self.settle.stop()
        self.speech_epoch += 1
        self.discard_preview()
        if self.active:
            self.active.stop.set()
            self.active = None
        self.cut.set()
        if self.speaker and (self.reserved is None or self.closed.is_set() or self.speaker.pending):
            self.speaker.stop()
        self.io.stop_playback()
        self.output_open = False
        self.outbox.clear()

    def close(self):
        self.closed.set()
        self.rest.stop()
        self.prefix = ""
        self.partial = ""
        self.cancel()
        if self.analysis:
            self.analysis.cancel()
        if self.local:
            self.local.close()
        if self.vision:
            self.vision.close()
        if self.reserved:
            self.reserved.stop.set()
            self.reserved = None
        if self.channel:
            self.channel.close()
        if self.floor.detector:
            self.floor.detector.close()
        self.io.close()
        if self.speaker:
            self.speaker.close()
        if self.text_reply:
            self.c.panel.sound.show()
        self.c.panel.deep.setChecked(False)

    def join(self):
        if self.vision:
            self.vision.wait_closed()
        if self.local:
            self.local.join()
        self.io.wait_closed(2)
        if self.speaker:
            self.speaker.wait_closed(2)
        if self.channel:
            self.channel.wait_closed()
        if self.floor.detector:
            self.floor.detector.wait_closed()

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
                if not tentative and not steps and frame and frame.autonomous:
                    plan = s.resolve_local(frame, job.words)
                    if plan:
                        post("proposal", plan)
                        return
                    if getattr(s.options, "progressive", False) and not verify:
                        from nowtime.application.actions import daily

                        provider = s.options.provider if self.text_reply else service("tool_calls").FLASH
                        if daily.run(s, provider, frame, job.words, job.stop, post, fence):
                            return
                if self.local and not tentative:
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
                if self.text_reply and self.channel is None:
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
                    self.local.may_operate(job.words) if self.local else s.options.operate,
                    job.stop,
                    post,
                    channel=self.channel,
                )
            except (providers.ProviderError, desktop.DesktopError, ValueError) as exc:
                post("error", str(exc))
            except Exception:
                post("error", "双工推理失败，请重试。")

        self.sent += 1
        self.c.launch(run)

    def prefetch(self):
        words = self.partial
        if (
            self.closed.is_set()
            or self.dispatched != self.onsets
            or self.resumed
            or self.settle.isActive()
            or self.s.options.autonomous
            or not self.s.options.early
            or (self.text_reply and self.s.options.operate)
            or self.attempted
            or self.floor.waiting
            or self.floor.protected
            or not self.quiet
            or self.c.busy
            or not 3 <= len(words) <= 280
            or realtime.command(words) != "direct"
            or self.c.panel.entry.toPlainText().strip()
        ):
            return
        if self.local and (delegation.parse(words) or self.local.handles(words)):
            return
        # Incomplete speech commonly ends with a brief VAD pause. Allow one
        # speculative request per utterance, reserving it for the likely ending.
        detector = self.floor.detector
        cue = detector.last if detector else None
        if cue and not cue.paired and monotonic() - cue.when < 0.18 and cue.complete < 0.36:
            self.settle.start(80)
            return
        self.attempted = True
        self.preview = Decision(words)
        self.expire.start(2500)
        if self.speaker and self.c.cfg.read_aloud:
            self.speaker.prepare()
            if self.s.options.fast and not self.s.options.operate:
                self.preview.speculative = self.speaker.speculate()
        self._run(self.preview, [], tentative=True)

    def unfinished(self):
        if self.prefix and not self.closed.is_set() and self.quiet and not self.partial:
            self.prefix = ""
            self.resumed = self.attempted = False
            self.c.panel.partial.hide()
            self.c.panel.add("听到你继续说话，但没听清后半句。请再说一次。", "hint")

    def combined(self, value):
        text = str(value).strip()
        if not self.prefix or not text or realtime.command(text) != "direct":
            return text
        return (self.prefix + " " + text).strip()

    def commit(self, text):
        self.rest.stop()
        self.prefix = ""
        self.resumed = False
        self.expire.stop()
        self.settle.stop()
        self.partial = ""
        self.quiet = self.attempted = False
        job = self.preview
        if (
            job
            and not self.s.options.autonomous
            and job.matches(text, self.s, self.c.action_fence)
            and not any(kind in ("error", "proposal") and job.speculative for kind, _ in job.pending)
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
                if self.speaker:
                    self.speaker.stop()

    def request(self):
        c = self.c
        c.activity = "正在看…" if self.s.source else "正在想…"
        if not c.steps:
            self.voice_start = monotonic()
            self.first_pcm = self.first_token = 0
            self.cut = Event()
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
        spoken = bool(
            job.speculative
            and not job.stop.is_set()
            and c.cfg.read_aloud
            and not c.muted_turn
            and not self.cut.is_set()
            and self.speaker.commit_preview()
        )
        if spoken:
            self.audio_hits += 1
            self.output_open = not any(k == "finish" for k, v in job.pending)
        else:
            self._open_output()
        c.refresh()
        if reuse:
            self.reused += 1
            pending, job.pending = job.pending, []
            for kind, value in pending:
                self.model(job, kind, value, spoken=spoken)
        else:
            self._run(job, c.steps.copy(), verify=verify)

    def model(self, job, kind, value, *, spoken=False):
        c = self.c
        if job.stop.is_set():
            return
        if job is self.preview:
            if self.text_reply and not self.s.options.operate:
                if kind == "error":
                    self.discard_preview()
                    return
                if kind == "chunk" and len(job.draft) < 180:
                    if not job.matches(self.partial, self.s, c.action_fence):
                        self.discard_preview()
                        return
                    job.draft = (job.draft + value)[:180]
                    c.panel.preview_text(job.draft)
            # Only explicitly enabled, tool-free replies can be synthesized early.
            # The speaker keeps the audio private until commit_preview succeeds.
            job.pending.append((kind, value))
            if job.speculative:
                if kind == "chunk":
                    self.speaker.feed(value)
                elif kind == "finish":
                    self.speaker.finish()
                elif kind in ("error", "proposal"):
                    self.speaker.stop()
            return
        if job is not self.active or c.generation != job.token or c.stop.is_set():
            return
        if kind == "result":
            # 只播报最终核验结论，控件读数和结构化决策不进入合成队列。
            self.say("已核实目标状态。", end=True)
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
            if not spoken:
                self.say(value)
        elif kind in ("finish", "proposal", "check_activity"):
            waiting = self.s.source and self.s.source.monitor and not self.s.feed.latest(max_age=1.5)
            if (kind == "proposal" and not isinstance(value, Worklist) and not waiting
                    and not self.s.same_scene(value)):
                if (self.s.options.autonomous and self.channel and not job.local and not value.direct
                        and self.s.collaboration.yielded(value)):
                    self.say("", end=True)
                    c.reply = None
                    c.on_message(job.token, "check_activity", None)
                    return
                c.on_message(job.token, "error", "窗口发生变化，未执行旧操作。请按当前画面重新说明。")
                return
            if not spoken:
                self.say("", end=True)
            if kind in ("proposal", "check_activity"):
                c.reply = None
        c.on_message(job.token, kind, value)

    def accept(self, job, kind, value):
        c = self.c
        if self.closed.is_set() or c.deep is not self or c.closing:
            return
        w = c.panel
        if kind in VoiceTurns.KINDS:
            epoch, sequence = job
            if epoch != self.voice_turns.epoch or sequence < self.dispatched:
                return
            self.dispatched = sequence
            if kind == "final" and sequence < self.onsets:
                # This turn ended before a newer onset already queued for Qt.
                # Keep unfinished clauses (partial/quiet) for pause joining,
                # but never dispatch a stale final into a new foreground or analysis.
                self.prefix = self.partial = ""
                self.resumed = self.quiet = self.attempted = False
                self.settle.stop()
                self.discard_preview()
                return
        elif job is not None:
            self.model(job, kind, value)
            return
        if kind.startswith("tts_"):
            epoch, value = value
            if epoch != self.speech_epoch:
                return
        if kind == "acoustic":
            self.floor.acoustic(value)
            return
        if kind == "error":
            c.link.fail(str(value))
            return
        if kind == "level":
            c.pet.level = float(value)
            return
        if kind == "listening":
            c.listening = bool(value)
            if value:
                c.activity = ""
        elif kind == "speaking":
            c.speaking = bool(value) and not self.cut.is_set()
            if not value:
                c.pet.level = 0
        elif kind == "tts_error":
            w.add(str(value) + " 仍可继续听取指令。", "alert")
            c.muted_turn = True
            self.output_open = False
            self.outbox.clear()
        elif kind == "tts_done":
            queued, self.outbox = self.outbox, []
            for text, finish in queued:
                self.say(text, end=finish)
        elif kind in VoiceTurns.KINDS:
            if kind == "onset":
                self.rest.stop()
                self.resumed = bool(
                    (self.text_reply or self.s.options.adaptive or self.s.options.operate)
                    and self.quiet
                    and self.partial
                    and not (self.floor.waiting or self.floor.protected)
                )
                self.before_pause = self.partial if self.resumed else ""
                self.quiet = False
                self.discard_preview()
                self.s.silence()
                self.floor.onset(value)
                if self.channel and not self.floor.waiting:
                    self.channel.warm()
                c.near = True
                c.heard_until = monotonic() + 35
            elif kind == "quiet":
                self.quiet = True
                c.near = False
                c.not_before = monotonic() + 2
                if self.prefix and not self.partial:
                    self.rest.start(1650)
                # Let the online decoder complete its in-flight block before guessing.
                if not self.floor.quiet():
                    cue = self.floor.detector.last if self.floor.detector else None
                    settled = (
                        cue and not cue.paired and monotonic() - cue.when < 0.16 and cue.complete >= 0.7
                    )
                    self.settle.start(30 if settled else 155)
            elif kind == "partial":
                words = self.combined(value)
                retained = self.floor.text(words, False)
                if not retained and (c.busy or c.pending or c.narrating):
                    c.hold()
                self.s.silence()
                revised = words != self.partial
                # A late decoder update can finish the preceding command after
                # the next onset. Hold a short extension for the following clause.
                tail = words.removeprefix(self.before_pause)
                if revised and not (
                    self.resumed
                    and (self.s.options.operate or self.text_reply)
                    and len(tail) <= 4
                    and tail != words
                ):
                    self.resumed = False
                self.partial = words
                if self.local and self.s.feed and revised and not retained:
                    self.hint()
                if self.preview and self.partial != self.preview.words:
                    self.discard_preview()
                c.near = not self.quiet
                c.heard_until = monotonic() + 4
                c.not_before = monotonic() + 2
                w.partial.setText(("同时听你说  " if retained else "正在听  ") + words[-18:])
                w.partial.show()
                if not retained:
                    if revised and self.quiet and (self.s.options.fast or self.text_reply):
                        self.settle.stop()
                    self.prefetch()
            else:
                words = self.combined(value)
                # The online decoder may finalize the preceding phrase while
                # the next one is already audible. Never dispatch that old command.
                if (
                    self.resumed
                    and (
                        self.text_reply
                        or self.s.options.operate
                        or (not self.quiet and words == self.partial)
                    )
                    and words
                    and realtime.command(words) == "direct"
                ):
                    self.prefix = words[-2000:]
                    self.partial = ""
                    if self.local:
                        self.local.clear(w)
                    self.resumed = False
                    self.joins += 1
                    if self.quiet:
                        self.rest.start(1650)
                    self.discard_preview()
                    self.settle.stop()
                    w.partial.setText("继续听  " + self.prefix[-18:])
                    w.partial.show()
                    return
                c.near = False
                c.not_before = monotonic() + 1
                w.partial.hide()
                if self.floor.text(words, True):
                    self.prefix = self.partial = ""
                    self.resumed = False
                    self.quiet = self.attempted = False
                    self.discard_preview()
                else:
                    self.commit(words)
        c.refresh()

    def alert(self, text):
        self.cut = Event()
        self.first_pcm = self.first_token = self.voice_start = 0
        self.say(turns.speakable(text), end=True)

    def hint(self):
        c = self.c
        frame = self.s.feed.latest(max_age=1.0)
        if (
            not frame
            or not c.action_fence.released.is_set()
            or frame.created <= max(self.s.after, c.action_fence.finished_at)
            or c.pending
            or c.working
            or c.busy
        ):
            self.local.clear(c.panel)
            return
        result = self.local.resolve(self.partial, frame, final=False)
        self.local.indicate(c.panel, frame, result, preview=True)

    def tick(self, now, frame=None):
        w = self.c.panel
        if self.local:
            self.local.observe(w, frame, now)
            if self.s.feed and self.partial and not self.local.mark:
                self.hint()
        if self.s.source is None:
            w.scope_title.setText("仅麦克风 · 文字回复" if self.text_reply else "仅麦克风 · 语音回复")
        if (
            self.text_reply
            and self.preview
            and self.preview.draft
            and not self.preview.matches(self.partial, self.s, self.c.action_fence)
        ):
            self.discard_preview()
        secs = int(now - self.started)
        elapsed = f"{secs // 60:02d}:{secs % 60:02d}"
        status = "语音对话"
        diagnostics = []
        if self.s.source:
            diagnostics.append(f"采样 {self.s.latest_version}")
            if self.s.alerts:
                status = f"已提醒 {self.s.sent} 次"
        if self.analysis and self.analysis.active:
            status = "后台分析中"
        elif self.preview:
            status = "正在预览"
        elif self.floor.waiting:
            status = "边听边说"
        if self.text_reply:
            if self.voice_start and self.first_token:
                diagnostics.append(f"定稿至首字 {max(0, self.first_token - self.voice_start) * 1000:.0f} ms")
            diagnostics.append(f"预判命中 {self.reused} 次，主动跟进 {self.s.sent} 次。")
        else:
            if self.first_pcm and self.voice_start and self.first_pcm >= self.voice_start:
                diagnostics.append(f"定稿至首音 {self.first_pcm - self.voice_start:.1f}s")
            diagnostics.append(
                f"分析 {self.sent} 次，预判命中 {self.reused} 次，合成连接复用 {self.audio_hits} 次，主动跟进 {self.s.sent} 次。\n"
                f"识别附和 {self.floor.kept} 次，主动让话 {self.floor.yielded} 次，衔接停顿 {self.joins} 次。"
            )
        w.scope_status(f"{status} · {elapsed}", "\n".join(diagnostics))
