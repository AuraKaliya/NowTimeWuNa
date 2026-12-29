"""确认用户切回目标时后台操作让出。"""

from nowtime.adapters.windows import controls as uia
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import input_focus as focus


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
            uia.guard(snap, None)
            for state in [(12, 0, 0), (1, 14, 0), (1, 2, 14), (0, 0, 0)]:
                read.return_value = focus.Routing(*state)
                with self.assertRaises(d.DesktopError):
                    uia.guard(snap, None)
