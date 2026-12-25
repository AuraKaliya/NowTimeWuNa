"""Opt-in real GPU and Qt latency check, public speech fixture, no personal input or cloud."""

from tests.support.paths import PROJECT_ROOT
import hashlib
import io
import sys
import wave
from contextlib import ExitStack
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

import httpx
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication


from nowtime.adapters.models import compatible as providers
from nowtime.application import session as realtime
from nowtime.ui.controller import Companion
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE

ROOT = PROJECT_ROOT


class Paint(QObject):
    def __init__(self, events):
        super().__init__()
        self.events = events

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Paint and widget.text().strip():
            self.events.setdefault("preview", monotonic())
        return False


def sample():
    raw = (ROOT / "build/voice-asr-test.wav").read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b"
    ):
        raise ValueError("Expected the public ASR fixture")
    with wave.open(io.BytesIO(raw)) as src:
        assert src.getparams()[:3] == (1, 2, 16000)
        return src.readframes(41600)


def main():
    data = sample()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    live2d.enableLog(False)
    live2d.init()
    events = {}
    done = Event()
    requests = []
    send = httpx.AsyncClient.send

    def wait(predicate, limit=15):
        end = monotonic() + limit
        while monotonic() < end:
            QApplication.processEvents()
            if predicate():
                return
            sleep(0.004)
        raise AssertionError("Timed out after events " + str(list(events)))

    async def local(client, request, *args, **kwargs):
        if str(request.url) != providers.LOCAL_VISION.base_url + "/chat/completions":
            raise AssertionError("Unexpected endpoint")
        requests.append(monotonic())
        return await send(client, request, *args, **kwargs)

    def pump(record):
        tick = monotonic()
        for offset in range(0, len(data) + 320 * 1500, 320):
            if done.is_set():
                break
            record(data[offset : offset + 320] or bytes(320), 160, None, None)
            if offset + 320 == len(data):
                events["sample_end"] = monotonic()
            tick += 0.010
            sleep(max(0, tick - monotonic()))

    with ExitStack() as st:
        st.enter_context(patch.object(httpx.AsyncClient, "send", local))
        st.enter_context(patch.object(Settings, "save"))
        st.enter_context(patch("win32api.GetAsyncKeyState", return_value=0))
        mic = st.enter_context(patch("sounddevice.RawInputStream"))
        mic.return_value.__enter__.return_value.active = True
        traps = [
            st.enter_context(patch(path, side_effect=AssertionError(path)))
            for path in (
                "sounddevice.RawOutputStream",
                "nowtime.application.modes.duplex.DeepSpeaker",
                "nowtime.adapters.windows.watch.Watch",
                "nowtime.adapters.windows.foreground.execute",
                "nowtime.adapters.audio.voice._Narrator",
            )
        ]
        c = Companion(Settings(headphones=True, read_aloud=True))
        timer = Paint(events)
        c.panel.draft.installEventFilter(timer)
        worker = None
        try:
            c.link.begin(
                realtime.Options(
                    None,
                    deep="text",
                    mic=True,
                    adaptive=True,
                    early=True,
                    provider=providers.LOCAL_VISION,
                )
            )
            r = c.deep
            assert r and r.vision and not r.s.feed and r.speaker is None

            def stamped(job, kind, value):
                if kind in ("quiet", "final", "onset", "chunk", "finish", "error"):
                    events.setdefault(kind, monotonic())

            r.signal.ready.connect(lambda values: stamped(*values))
            wait(lambda: c.listening)
            worker = Thread(target=pump, args=(mic.call_args.kwargs["callback"],), daemon=True)
            worker.start()
            wait(lambda: "error" in events or ("finish" in events and "final" in events and not c.busy))
            assert "error" not in events and r.reused == 1 and len(requests) == 1 and not c.pending, (
                list(events)
            )
            assert not c.panel.draft.text() and len(r.s.dialogue) == 2 and "preview" in events

            def ms(k):
                return round((events[k] - events["sample_end"]) * 1000)

            print(
                "ms since fixture end",
                {k: ms(k) for k in ["quiet", "chunk", "preview", "final", "finish"]},
            )
            print("PASS managed GPU / input-only public ASR / Qt preview paint / final reuse")
        finally:
            done.set()
            if worker:
                worker.join(1)
            c.silence()
            QTimer.singleShot(60, c.quit)
            app.exec()
            c.close()
        assert r.vision.wait_closed(4)
        for t in traps:
            t.assert_not_called()


if __name__ == "__main__":
    main()
