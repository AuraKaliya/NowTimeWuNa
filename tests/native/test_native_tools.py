"""Negative cases around the boundary between native function calls and Windows."""

from tests.support.session_frames import SRC, frame
import unittest
from dataclasses import replace
from time import monotonic
from unittest.mock import Mock


from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.application.modes import native_tools
from nowtime.application import session as realtime
from nowtime.adapters.models.live.protocol import ENGINES


class NativeToolTests(unittest.TestCase):
    def setUp(self):
        self.feed = Mock()
        self.session = realtime.Session(
            realtime.Options(SRC, True, True, mic=True, native=ENGINES[0]), Mock(), lambda *_: self.feed
        )
        self.gate = native_tools.Gate(self.session)
        self.feed.latest.return_value = frame(1)
        self.addCleanup(self.session.close)

    def test_readonly_has_no_tools(self):
        self.assertFalse(native_tools.tools(False))
        self.assertEqual([o["name"] for o in native_tools.tools(True)], ["read_window", "act_window"])
        readonly = realtime.Session(
            realtime.Options(SRC, mic=True, native=ENGINES[0]), Mock(), lambda *_: self.feed
        )
        gate = native_tools.Gate(readonly)
        gate.arm()
        with self.assertRaises(desktop.DesktopError):
            gate.observe()
        readonly.close()

    def test_modalities_require_permission(self):
        with self.assertRaises(ValueError):
            realtime.Options(replace(SRC, vision=False), mic=True, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(SRC, mic=False, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(watch.Source(monitor=55), operate=True, mic=True, native=ENGINES[0])
        with self.assertRaises(ValueError):
            realtime.Options(SRC, mic=True, native=ENGINES[0], alerts=True)

    def test_voice_required_expiry_and_fence(self):
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.gate.arm()
        self.session.after = monotonic() + 0.1
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.session.after = 0
        self.gate.until = 0
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.gate.arm()
        self.gate.steps = 12
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()

    def test_one_fresh_observation_per_action(self):
        self.gate.arm()
        old = self.gate.observe()
        self.gate.retire()
        self.gate.arm()
        new = self.gate.observe()
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose({"ticket": old["ticket"], "type": "click", "id": 1})
        action = {"ticket": new["ticket"], "type": "click", "id": 1}
        step = self.gate.propose(action)
        self.assertEqual(step.action, {"type": "click", "id": 1})
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose(action)
        self.gate.executed(step.summary)
        # 本例检查重复动作，使用严格晚于提交的观察。相同时刻另测。
        self.feed.latest.return_value = replace(frame(2), created=self.session.after + 0.001)
        with self.assertRaisesRegex(desktop.DesktopError, "重复"):
            self.gate.propose(dict(action, ticket=self.gate.observe()["ticket"]))

    def test_closing_and_detached_targets(self):
        self.gate.arm()
        f = frame(2)
        self.feed.latest.return_value = replace(f, snapshot=replace(f.snapshot, pid=SRC.pid + 1))
        with self.assertRaises(desktop.DesktopError):
            self.gate.observe()
        self.feed.latest.return_value = f
        before = self.gate.observe()
        self.session.close()
        with self.assertRaises(desktop.DesktopError):
            self.gate.propose({"ticket": before["ticket"], "type": "click", "id": 1})
