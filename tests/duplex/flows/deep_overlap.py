"""离线回放公开语音，核对主入口起声撤销、Qt 队列、实际转写、标注与定稿次序。"""

import argparse
import json
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject, Qt

from nowtime.adapters.audio.streaming_asr import Voice
from nowtime.application.conversation.listening import ListeningPreview
from nowtime.application.conversation.listening import VoiceTurns
from nowtime.application.modes.standard import LiveLink
from nowtime.application.session import ActionFence, Options, Session
from nowtime.core.observation import Source
from nowtime.ui.controller import Companion
from tests.support.frames import frame
from tests.support.recordings import RecordedSpeech


class Fixture(Companion):
    """保留产品的真实输入信号、槽和预览。用受控窗口、待审批任务替代桌面执行器。"""

    def __init__(self):
        QObject.__init__(self)
        self.commands = Mock(pending=object())
        self.busy = self.want_audio = True
        self.closing = self.working = self.near = self.listening = False
        self.modal = self.deep = None
        self.native = Mock(call=None)
        self.action_fence = ActionFence()
        self.voice_turns = VoiceTurns()
        self.stop = Event()
        self.mic_epoch = 0
        self.panel = Mock()
        self.panel.mic.isChecked.return_value = True
        self.feed = Mock()
        self.feed.latest.side_effect = lambda **_: frame(10, "星期三", image="synthetic")
        self.link = LiveLink(self)
        self.link.current = Session(Options(Source(22, "示例", 1), operate=True, mic=True),
                                    Mock(), lambda *_: self.feed)
        self.session.latest_version = 10
        self.link.listening_preview = ListeningPreview(self.session)
        self.marks = []
        self.finals = []
        self.panel.virtual_cursor.side_effect = self.mark
        self.audio.connect(self.checked_audio, Qt.QueuedConnection)
        self.voice = Voice(self.receive_audio)

    def mark(self, point, label):
        if point:
            self.marks.append((monotonic(), label, self.stop.is_set(), self.pending is None))

    def hold(self):
        assert self.stop.is_set()
        self.busy = False
        self.pending = None

    def direct(self, words):
        self.finals.append((monotonic(), words))

    def refresh(self):
        pass


def wait(predicate, timeout=6):
    """只处理本测试的 Qt 队列，不访问系统桌面。"""
    until = monotonic() + timeout
    while monotonic() < until:
        QCoreApplication.processEvents()
        if predicate():
            return
        sleep(0.003)
    raise AssertionError("未收到预期输入事件")


def verify(cue):
    """返回本轮公开样本各阶段实测时间，禁止联网及真实声音输出。"""
    owner = Fixture()
    with RecordedSpeech() as card, patch("socket.socket.connect", side_effect=AssertionError):
        try:
            owner.voice.listen(True)
            wait(lambda: owner.listening, 12)
            card.play(cue)
            wait(owner.stop.is_set)
            paused = monotonic()
            wait(lambda: bool(owner.finals))
            final, words = owner.finals[0]
            start = card.first_voice_at
            assert len(owner.finals) == 1 and start <= paused <= final
            assert not owner.busy and not owner.pending and owner.listening
            assert owner.link.listening_preview.mark is None
            result = dict(cue=cue, stop_ms=round((paused-start)*1000), final_ms=round((final-start)*1000))
            if cue == "redirect":
                marked, name, stopped, unarmed = owner.marks[0]
                assert stopped and unarmed and marked < final and "星期三" in name and words == "星期三"
                result["locate_ms"] = round((marked-start)*1000)
            else:
                assert words == "暂停" and not owner.marks
            return result
        finally:
            owner.voice.close()
            assert owner.voice.wait_closed(4)
            owner.session.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    app = QCoreApplication([])
    for cue in ("redirect", "hold", "weak") if args.sweep else ("redirect",):
        print(json.dumps(verify(cue)), flush=True)
