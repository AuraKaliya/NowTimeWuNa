"""在独立 Qt 离屏进程中检查窗口布局和关键交互，避免污染其它事件循环。"""

import os
import subprocess
import sys
import unittest

from tests.support.paths import PROJECT_ROOT


class PanelTests(unittest.TestCase):
    def check_scale(self, factor):
        """各缩放单独创建 QApplication，禁用原生窗口。"""
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-X", "utf8", "-m", "tests.session.flows.panel_preview"],
            cwd=PROJECT_ROOT, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=factor),
            capture_output=True, encoding="utf8", errors="replace", timeout=40, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS offscreen", result.stdout)

    def test_standard(self):
        self.check_scale("1")

    def test_intermediate(self):
        self.check_scale("1.5")

    def test_compact(self):
        self.check_scale("2")
