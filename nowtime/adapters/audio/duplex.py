"""Full duplex (one 10 ms mono int16 frame per step), with local WebRTC AEC3."""

import time
from collections import deque

import numpy as np
from pywebrtc_audio import AudioProcessor, VoiceDetector

RATE = 16_000
FRAME = RATE // 100
FRAME_BYTES = FRAME * 2
SILENCE = bytes(FRAME_BYTES)


class AudioClock:
    """Map PortAudio's per-device timestamps onto one local monotonic timeline."""

    def __init__(self, output: bool):
        self.field = "outputBufferDacTime" if output else "inputBufferAdcTime"
        self.next = None

    def stamp(self, timing, frames):
        # Different streams need not share an epoch. Use the offset from currentTime.
        delta = getattr(timing, self.field, 0.0) - getattr(timing, "currentTime", 0.0)
        stamp = time.monotonic() + (delta if abs(delta) <= 0.5 else 0.0)
        # Some Windows drivers deliver several buffers at once. Preserve their spacing.
        if self.next is not None and abs(self.next - stamp) < 0.045:
            stamp = self.next
        self.next = stamp + frames / RATE
        return stamp


class PlaybackReference:
    """Single render callback producer, single input worker consumer."""

    def __init__(self):
        self.frames = deque(maxlen=100)

    def push(self, when, block):
        self.frames.append((when, block))

    def take(self, captured):
        # Feed render slightly ahead of capture. AEC3 estimates the residual path delay.
        deadline = captured + 0.030
        while self.frames and self.frames[0][0] < deadline - 0.045:
            self.frames.popleft()
        if self.frames and self.frames[0][0] <= deadline + 0.005:
            return self.frames.popleft()[1]
        return SILENCE


class Duplex:
    """AEC3 on speakers, low-latency VAD on both paths. Audio always reaches ASR."""

    def __init__(self):
        self.ap = AudioProcessor(sample_rate=RATE, echo_cancellation=True, noise_suppression=True)
        self.vad = VoiceDetector(sample_rate=RATE)
        self.render = np.zeros(34 * FRAME, dtype=np.float32)
        self.capture = np.zeros(4 * FRAME, dtype=np.float32)
        self.votes = deque(maxlen=7)
        self.talking = False
        self.quiet_frames = 0

    def _echo_fraction(self, near, far):
        # During AEC convergence, compare 40 ms of raw mic signal to up to
        # 300 ms of render history. Normalization makes it independent of volume.
        self.render[:-FRAME] = self.render[FRAME:]
        self.render[-FRAME:] = far
        self.capture[:-FRAME] = self.capture[FRAME:]
        self.capture[-FRAME:] = near
        if not np.any(self.render):
            return 0.0
        energy = self.capture @ self.capture
        if energy < 30**2 * self.capture.size:
            return 0.0
        dot = np.correlate(self.render, self.capture)
        total = np.cumsum(self.render**2, dtype=np.float64)
        power = total[self.capture.size - 1 :].copy()
        power[1:] -= total[: -self.capture.size]
        return float(np.max(dot**2 / (energy * (power + 1e5))))

    def process(self, microphone: bytes, reference: bytes, headphones: bool):
        near = np.frombuffer(microphone, dtype=np.int16)
        if headphones:
            clean = near
            probability = self.vad.process(near)
            echo = 0.0
        else:
            far = np.frombuffer(reference, dtype=np.int16)
            clean = self.ap.process(near, far)
            probability = self.ap.speech_probability
            echo = self._echo_fraction(near, far)
            # Attenuate a coherent playback residual while the adaptive filter
            # converges. Double-talk with independent speech lowers coherence.
            if echo > 0.64:
                clean = clean // 64
        power = np.mean(clean.astype(np.float32) ** 2)
        voiced = probability > 0.65 and power > 100**2 and echo < 0.58
        self.votes.append(bool(voiced))
        self.quiet_frames = 0 if voiced else self.quiet_frames + 1
        event = None
        if not self.talking and sum(self.votes) >= (3 if headphones else 5):
            self.talking = True
            event = "onset"
        elif self.talking and self.quiet_frames >= 32:
            self.talking = False
            event = "quiet"
        return clean.tobytes(), event
