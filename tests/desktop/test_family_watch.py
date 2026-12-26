"""Exercise worker transitions only on disposable HWNDs with no access to desktop pixels."""

from __future__ import annotations

from tests.desktop.fixtures.window import WindowFixture
from tests.desktop.fixtures.task_host import check_session_input

import queue
import time
from unittest.mock import patch

import win32gui as gui
from tests.desktop.fixtures import window_family as f

from nowtime.adapters.windows import background
from nowtime.adapters.windows import watch as v


class FamilyWatch(WindowFixture):
    def watch(self, follow):
        self.enterContext(patch.object(v, "_monitor_pixels", side_effect=AssertionError("monitor")))
        self.events = queue.Queue()
        source = v.Source(self.hwnd, f.TITLE, self.pid, True, follow=follow)
        self.stream = v.Watch(source, lambda *args: self.events.put(args)).start()
        self.addCleanup(self.stop_stream)

    def stop_stream(self):
        self.stream.close()
        self.assertTrue(self.stream.wait_closed(4))
        self.assertIsNone(self.stream.latest())

    def wait_frame(self, hwnd, *, after=0):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            check_session_input()
            try:
                kind, frame = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "error":
                self.fail(frame)
            self.assertEqual(kind, "frame")
            self.assertIsNotNone(frame.snapshot)
            if frame.created >= after and frame.snapshot.hwnd == hwnd:
                self.assertTrue(frame.image)
                self.assertEqual(frame.snapshot.title, frame.title)
                return frame
        self.fail("window did not appear in Watch output")

    def test_watch_follows_process_and_modal_then_returns(self):
        self.watch(True)
        prior = self.wait_frame(self.hwnd)
        self.assertIn("显示网格", prior.text)
        for key, expected in [(f.CHILD, "显示行号"), (f.MODAL, "显示标尺")]:
            win = self.spawn(key)
            focused = self.wait_frame(win)
            self.assertGreater(focused.version, prior.version)
            self.assertIn(expected, focused.text)
            self.assertNotIn("显示网格", focused.text)
            self.assertTrue(focused.changed)
            self.assertEqual(focused.snapshot.pid == self.pid, key == f.MODAL)
            self.dismiss(key, win)
            prior = self.wait_frame(self.hwnd, after=focused.created)
            self.assertGreater(prior.version, focused.version)
            self.assertIn("显示网格", prior.text)
            self.assertNotIn(expected, prior.text)
            self.assertTrue(prior.changed)

    def test_autonomous_click_opens_process_then_acts_and_returns(self):
        self.watch(True)
        # Simulate a known unrelated foreground. A null foreground now pauses.
        self.foreground.return_value = gui.GetDesktopWindow()

        def click(frame, name):
            matches = [i for i, n in enumerate(frame.snapshot.controls, 1) if n.name == name]
            self.assertEqual(len(matches), 1)
            background.execute(frame.snapshot, dict(type="click", id=matches[0]))

        root = self.wait_frame(self.hwnd)
        click(root, "打开子进程")
        child = self.wait(lambda: gui.SendMessage(self.hwnd, f.QUERY, f.CHILD, 0))
        self.assertEqual(gui.GetClassName(child), f.CLASS)
        self.tops.insert(0, child)
        frame = self.wait_frame(child)
        self.assertNotEqual(frame.snapshot.pid, self.pid)
        click(frame, "显示行号")
        refreshed = self.wait_frame(child, after=time.monotonic())
        line = next(n for n in refreshed.snapshot.controls if n.name == "显示行号")
        self.assertTrue(line.checked)
        click(refreshed, "返回主界面")
        self.wait(lambda: not gui.IsWindow(child))
        self.tops.remove(child)
        restored = self.wait_frame(self.hwnd, after=time.monotonic())
        self.assertIn("显示网格", restored.text)
        self.assertNotIn("显示行号", restored.text)

    def test_watch_disabled_stays_on_original(self):
        self.watch(False)
        self.wait_frame(self.hwnd)
        child = self.spawn(f.CHILD)
        self.foreground.return_value = child
        updated = self.wait_frame(self.hwnd, after=time.monotonic())
        self.assertIn("显示网格", updated.text)
        self.assertNotIn("显示行号", updated.text)
        self.assertTrue(all(frame.snapshot.hwnd == self.hwnd for frame in self.stream.history()))
