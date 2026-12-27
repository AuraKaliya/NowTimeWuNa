"""只负责近端语音检测。设备每 10 毫秒交付一块 16 kHz 单声道 PCM。"""

from collections import deque

import numpy as np
from pywebrtc_audio import AudioProcessor, VoiceDetector

RATE = 16_000
FRAME = RATE // 100
FRAME_BYTES = FRAME * 2
SILENCE = bytes(FRAME_BYTES)


class SpeechActivity:
    """语音起点用于立即暂停旧任务，停顿只用于预读，定稿由识别器负责。"""

    def __init__(self):
        """不再有应用播放参考，保留麦克风降噪和短时投票。"""
        self.ap = AudioProcessor(sample_rate=RATE, echo_cancellation=False, noise_suppression=True)
        self.vad = VoiceDetector(sample_rate=RATE)
        self.votes = deque(maxlen=7)
        self.talking = False
        self.quiet_frames = 0

    def process(self, microphone: bytes):
        """无论投票结果如何都交付完整音频，避免丢掉弱声和指令开头。"""
        samples = np.frombuffer(microphone, dtype=np.int16)
        clean = self.ap.process(samples)
        voiced = self.vad.process(clean) > 0.65 and np.mean(clean.astype(np.float32) ** 2) > 100**2
        self.votes.append(bool(voiced))
        self.quiet_frames = 0 if voiced else self.quiet_frames + 1
        event = None
        if not self.talking and sum(self.votes) >= 3:
            self.talking = True
            event = "onset"
        elif self.talking and self.quiet_frames >= 32:
            self.talking = False
            event = "quiet"
        return clean.tobytes(), event
