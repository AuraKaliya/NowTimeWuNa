"""User takeover and stalled browser job regression checks."""

import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from nowtime.adapters.windows import background
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus as focus
from nowtime.adapters.apps.browser import session as web


class Routing(unittest.TestCase):
    def test_user_switch_to_target_before_dispatch(self):
        snap = SimpleNamespace(hwnd=14, pid=10, title="app", rect=(5, 6, 7, 8))
        with (
            patch.object(d, "_target", return_value=(10, "app")),
            patch.object(d, "_rect", return_value=snap.rect),
            patch.object(d, "foreground_root", return_value=12),
            patch.object(d, "within", side_effect=lambda root, h: h in (root, 14)),
            patch.object(focus, "current") as read,
        ):
            read.return_value = focus.Routing(1, 2, 3)
            background._guard(snap, None)
            for state in [(12, 0, 0), (1, 14, 0), (1, 2, 14), (0, 0, 0)]:
                read.return_value = focus.Routing(*state)
                with self.assertRaises(d.DesktopError):
                    background._guard(snap, None)

    def test_running_request_expires_and_cannot_dispatch_late(self):
        browser = web.Browser()
        clock = [10]

        def start(job):
            self.assertTrue(job[-1].set_running_or_notify_cancel())
            clock[0] += 6

        with (
            patch.object(web, "monotonic", side_effect=lambda: clock[0]),
            patch.object(browser.requests, "put_nowait", side_effect=start) as submit,
        ):
            with self.assertRaisesRegex(d.DesktopError, "结果未确认"):
                browser.invoke(None, None, None, None, Event())
            pending = submit.call_args.args[0][-2]
            self.assertTrue(pending.is_set())
            with self.assertRaises(d.DesktopError):
                browser.invoke(None, None, None, None, Event())
            submit.assert_called_once()

    def test_running_request_interrupted_before_expiry(self):
        stop = Event()
        browser = web.Browser()

        def start(job):
            self.assertTrue(job[-1].set_running_or_notify_cancel())
            stop.set()

        with patch.object(browser.requests, "put_nowait", side_effect=start):
            with self.assertRaisesRegex(d.DesktopError, "结果未确认"):
                browser.invoke(None, None, None, None, stop)
        self.assertFalse(browser.stalled)
