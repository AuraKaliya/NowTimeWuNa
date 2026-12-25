"""Resolve ambiguous overlaps locally while leaving Windows input fail-closed."""

from __future__ import annotations

from time import monotonic

from PySide6.QtCore import Qt, QTimer

from nowtime.application.modes.interruptions import classify
from nowtime.adapters.audio.turn_audio import TurnAudio


class Floor:
    def __init__(self, room):
        self.room = room
        self.enabled = room.s.options.adaptive
        self.started = 0.0
        self.last_cue = ""
        self.cue_time = 0.0
        self.ended = None
        self.waiting = False
        self.protected = False
        self.kept = self.yielded = self.muted_steps = 0
        self.restore = QTimer(room)
        self.restore.setSingleShot(True)
        self.restore.setTimerType(Qt.PreciseTimer)
        self.restore.timeout.connect(self._timeout)
        self.detector = (
            TurnAudio(lambda cue: room.signal.emit(None, "acoustic", cue)) if self.enabled else None
        )

    def eligible(self):
        r = self.room
        c = r.c
        return (
            self.enabled
            and not r.cut.is_set()
            and not c.pending
            and not c.working
            and c.action_fence.released.is_set()
            and not (r.s.options.operate and c.busy)
            and r.io.pending
            and c.cfg.read_aloud
            and not c.muted_turn
        )

    def edge(self):
        # This path runs on the device worker. Every authorization or uncompleted
        # action bypasses semantic waiting. Do not inspect any widgets here.
        r = self.room
        c = r.c
        can_wait = self.eligible()
        protected = bool(self.enabled and (c.pending or c.working or (r.s.options.operate and c.busy)))
        if can_wait:
            r.io.duck(True)
        else:
            r.cut_now()
        return (monotonic(), can_wait, protected)

    def reset(self):
        self.restore.stop()
        if self.waiting:
            self.room.io.duck(False)
        self.waiting = self.protected = False

    def onset(self, value):
        r = self.room
        c = r.c
        at, wait, protected = value
        self.restore.stop()
        self.started, self.ended = at, None
        self.last_cue = ""
        self.waiting = wait and not r.cut.is_set()
        if self.waiting:
            self.restore.start(460)
        else:
            c.hold()
        self.protected = protected
        if protected:
            self.muted_steps += 1

    def _duration(self):
        return max(0, (self.ended if self.ended is not None else monotonic()) - self.started)

    def _timeout(self):
        if not self.waiting or self.room.closed.is_set():
            return
        # Brief noise with no transcript: recover without generating a turn.
        if self.ended is not None:
            self.room.io.duck(False)
            self.waiting = False
            self.room.partial = ""
            self.room.c.near = False
            self.room.c.panel.partial.hide()
            self.room.c.refresh()
        elif self.room.partial and self._cue() and self._duration() < 1.6:
            self.restore.start(180)
        else:
            self.yield_floor()

    def _cue(self):
        return classify(self.room.partial, final=True, duration=self._duration()) == "backchannel"

    def quiet(self):
        self.ended = max(self.started, monotonic() - 0.32)
        if self.waiting:
            # Recover level once a short phrase has ended. Stay receptive to ASR revisions.
            if not self.room.partial or self._cue():
                self.room.io.duck(False)
            self.restore.start(1400)
        return self.waiting or self.protected

    def yield_floor(self):
        self.yielded += 1
        self.room.cut_now()
        self.room.c.hold()

    def acoustic(self, cue):
        if cue is None:
            self.room.c.panel.add("本机双声道模型不可用，已改用转写和时长判断插话。", "hint")
            return
        if (
            not self.waiting
            or self.ended is not None
            or cue.when < self.started
            or monotonic() - cue.when > 0.21
            or not cue.paired
        ):
            return
        if cue.action == "BACKCHANNEL" and not self.room.partial:
            self.room.io.duck(False)
        # Acoustic barge-in can precede even a one-word acknowledgment. Wait for the first ASR block.
        elif (
            cue.action == "BARGE_IN"
            and self.room.partial
            and cue.when - self.started >= 0.22
            and not self._cue()
        ):
            self.yield_floor()

    def text(self, words, final):
        if not (self.waiting or self.protected):
            return bool(self.last_cue and words == self.last_cue and monotonic() - self.cue_time < 1.2)
        verdict = classify(words, final=final, duration=self._duration())
        if verdict == "interrupt":
            if self.waiting:
                self.yield_floor()
            self.protected = False
            return False
        if final:
            if verdict == "backchannel":
                self.kept += 1
                self.cue_time = monotonic()
                self.last_cue = words
            self.reset()
        return True
