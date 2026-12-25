"""Constrain enumeration, input and screenshots to disposable windows, including real child processes."""

from __future__ import annotations

from tests.desktop.fixtures.window import WindowFixture

import os
import threading
import unittest
from unittest.mock import patch

import win32con as wc
import win32gui as gui
import win32process
from tests.desktop.fixtures import window_family as f

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import window_tree as t


class FamilyContract(unittest.TestCase):
    def test_manual_launcher_only_runs_once(self):
        with patch.object(f, "main") as main:
            name = rf"Local\NowTime.Family.Check.{os.getpid()}"
            lock = f.win32event.CreateMutex(None, False, name)
            try:
                f.single_instance(name)
                main.assert_not_called()
            finally:
                lock.Close()
            f.single_instance(name)
            main.assert_called_once_with()

    def test_lineage_checks_each_generation(self):
        dates = {30: 30, 20: 20, 10: 10}

        def birth(pid):
            return dates[pid], "app"

        with patch.object(t, "process", birth):
            graph = {30: 20, 20: 10, 10: 99}
            self.assertTrue(t._child_chain(graph, 30, 10, 21, 10))
            self.assertFalse(t._child_chain(graph, 30, 10, 31, 10))
            self.assertFalse(t._child_chain(graph, 30, 10, 21, 25))
            self.assertFalse(t._child_chain({30: 20, 20: 30}, 30, 10, 1, 10))
            self.assertFalse(t._child_chain({30: 20}, 30, 10, 1, 10))
            self.assertFalse(t._child_chain(graph, 10, 10, 1, 10))

    def test_ambiguous_or_disabled_roots(self):
        with self.assertRaises(d.DesktopError):
            d._target(0)
        with (
            patch.object(t, "process", return_value=(2, "x")),
            patch.object(t, "_chain", return_value=(1,)),
            patch.object(t, "identify", return_value=(22, "a")),
        ):
            grant = t.Family(1, 22, "a")
            with (
                patch.object(t, "_tops", return_value=[]),
                patch.object(gui, "GetForegroundWindow", return_value=0),
                patch.object(gui, "IsWindowEnabled", return_value=False),
                self.assertRaises(d.FrameMoved),
            ):
                grant.resolve()
            with patch.object(t, "process", return_value=(3, "x")), self.assertRaises(d.DesktopError):
                grant.resolve()

    def test_owner_and_child_are_distinct_scopes(self):
        with patch.object(gui, "IsChild", return_value=False):
            self.assertFalse(d.within(1, 2))
            self.assertTrue(d.within(1, 1))


class MultiWindow(WindowFixture):
    def test_nested_areas_clipped_and_scoped(self):
        outer = gui.GetDlgItem(self.hwnd, 109)
        pane = gui.GetDlgItem(outer, 110)
        found = dict(d.list_windows())
        self.assertIn(pane, found)
        self.assertEqual(d._target(pane), (self.pid, found[pane]))
        self.assertNotIn(gui.GetDlgItem(pane, 120), found)
        self.assertNotIn(gui.GetDlgItem(self.hwnd, f.MODAL), found)
        snap = d.observe(pane, True)
        self.assertIn("显示网格", snap.text)
        self.assertNotIn("打开弹窗", snap.text)
        self.assertTrue(snap.image)
        self.assertEqual(d.foreground_root(pane), self.hwnd)
        d.activate(snap)
        button = gui.GetDlgItem(pane, 120)
        sibling = gui.GetDlgItem(self.hwnd, f.CHILD)
        with (
            patch.object(d.win32api, "GetAsyncKeyState", return_value=0),
            patch.object(gui, "WindowFromPoint", return_value=button),
        ):
            d._guard(snap, snap.controls[0].center)
        with (
            patch.object(d.win32api, "GetAsyncKeyState", return_value=0),
            patch.object(gui, "WindowFromPoint", return_value=sibling),
            self.assertRaises(d.DesktopError),
        ):
            d._guard(snap, snap.controls[0].center)
        with d._session() as api:
            d._verify_focus_scope(api, snap, api.ElementFromHandle(button))
            with self.assertRaises(d.DesktopError):
                d._verify_focus_scope(api, snap, api.ElementFromHandle(sibling))
        with self.assertRaises(d.DesktopError):
            d._target(button)

    def test_owned_and_untitled_modal_then_return(self):
        for key in (f.MODAL, f.UNTITLED):
            modal = self.spawn(key)
            self.assertFalse(gui.IsWindowEnabled(self.hwnd))
            chosen = self.g.resolve()
            self.assertEqual((chosen[0], chosen[1]), (modal, self.pid))
            self.assertEqual(dict(d.list_windows())[modal], chosen[2])
            with d._session() as api:
                snap = self.g.sample(api, True, threading.Event(), observe=d._observe)
                self.assertIn("显示标尺", snap.text)
                self.assertNotIn("显示网格", snap.text)
            self.dismiss(key, modal)
            self.wait(lambda: gui.IsWindowEnabled(self.hwnd))
            self.assertEqual(self.g.resolve(), (self.hwnd, self.pid, f.TITLE))

    def test_unrelated_sibling_is_not_followed(self):
        other = self.spawn(f.OTHER)
        self.foreground.return_value = other
        self.assertIn(other, dict(d.list_windows()))
        self.assertEqual(self.g.resolve()[0], self.hwnd)

    def test_descendant_pid_and_previous_generation(self):
        win = self.spawn(f.CHILD)
        after = t.Family(self.hwnd, self.pid, f.TITLE)
        actual = win32process.GetWindowThreadProcessId(win)[1]
        self.assertNotEqual(self.pid, actual)
        with patch.object(self.g, "_requires_owner", True):
            self.assertEqual(self.g.resolve()[0], self.hwnd)
        self.assertEqual(self.g.resolve(), (win, actual, f.PROCESS))
        self.assertEqual(after.resolve()[0], self.hwnd)
        with d._session() as api:
            self.assertIn("显示行号", self.g.sample(api, True, threading.Event(), observe=d._observe).text)
        self.dismiss(f.CHILD, win)
        self.assertEqual(self.g.resolve()[0], self.hwnd)

    def test_cross_process_host_and_nested_pid(self):
        embedded = self.spawn(f.EMBED)
        pid = win32process.GetWindowThreadProcessId(embedded)[1]
        self.assertNotEqual(pid, self.pid)
        self.assertTrue(d.within(self.hwnd, embedded))
        title = dict(d.list_windows())[embedded]
        self.assertIn("子进程", title)
        self.assertEqual(d._target(embedded), (pid, title))
        self.assertIn("显示行号", d.observe(embedded, True).text)
        self.assertIn("显示行号", d.observe(self.hwnd).text)
        self.assertEqual(self.g.resolve()[0], self.hwnd)

    def test_disabled_parent_waits_for_modal_instead_of_switching_apps(self):
        self.spawn(f.CHILD)
        dialog = self.spawn(f.MODAL)
        self.tops.remove(dialog)
        with self.assertRaises(d.FrameMoved):
            self.g.resolve()
        self.tops.insert(0, dialog)
        self.assertEqual(self.g.resolve()[0], dialog)

    def test_sensitive_nested_edit_hidden_and_not_selectable(self):
        self.assertTrue(self.ours())
        pane = gui.GetDlgItem(gui.GetDlgItem(self.hwnd, 109), 110)
        gui.SendMessage(self.hwnd, wc.WM_COMMAND, f.MASKED, 0)
        edit = gui.GetDlgItem(pane, f.MASKED)
        self.assertNotIn(edit, dict(d.list_windows()))
        with self.assertRaises(d.DesktopError):
            d._target(edit)
        for target in (pane, self.hwnd):
            self.assertNotIn("test-mask-value", d.observe(target).text)
            with patch.object(d, "_capture") as capture, self.assertRaisesRegex(d.DesktopError, "敏感"):
                d.observe(target, True)
            capture.assert_not_called()

    def test_rejected_popup_does_not_escape_modal(self):
        modal = self.spawn(f.MODAL)
        original = t._caption
        with patch.object(
            t,
            "_caption",
            side_effect=lambda h: (
                (_ for _ in ()).throw(d.DesktopError("blocked")) if h == modal else original(h)
            ),
        ):
            with self.assertRaises(d.DesktopError):
                self.g.resolve()

    def test_switch_while_observing_retries_without_old_frame(self):
        def change(*a, **kw):
            self.spawn(f.MODAL)
            raise d.DesktopError("stale")

        with patch.object(d, "_observe", side_effect=change), self.assertRaises(d.FrameMoved):
            self.g.sample(None, True, threading.Event(), observe=d._observe)
