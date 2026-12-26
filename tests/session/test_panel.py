"""在独立 Qt 离屏进程中检查窗口布局和关键交互，避免污染其它事件循环。"""

import os
import subprocess
import sys
import unittest

from tests.support.paths import PROJECT_ROOT


class CharacterMask(unittest.TestCase):
    """用角色自身的合成透明帧核对原生轮廓更新次数，无桌面输入。"""

    def test_stationary_pointer_away_from_animation(self):
        """远处轻微动画不更新原生轮廓，真实指针靠近、跨出余量或姿态收缩时更新。"""
        from unittest.mock import Mock, patch
        from PySide6.QtCore import QPoint, QRect, Qt
        from PySide6.QtGui import QImage, QRegion
        from nowtime.ui import pet

        rig = Mock()
        rig.height.return_value = 320
        rig.devicePixelRatioF.return_value = 1.25
        rig.rect.return_value = QRect(0, 0, 240, 320)
        rig.mapFromGlobal.side_effect = lambda point: point
        rig._cursor_near.side_effect = lambda: pet.Pet._cursor_near(rig)
        rig.mask.return_value = QRegion()

        def render(x, width, cursor, *, edge=False):
            """在同一透明窗口中移动或收缩可见矩形。"""
            image = QImage(300, 400, QImage.Format_RGBA8888)
            image.fill(Qt.transparent)
            for y in range(380, 400) if edge else range(160, 180):
                for col in range(x, x+width):
                    image.setPixelColor(col, y, Qt.white)
            rig.grabFramebuffer.return_value = image
            rig.setMask.reset_mock()
            with patch.object(pet, "QCursor") as mouse:
                mouse.pos.return_value = cursor
                pet.Pet.refresh_shape(rig)
            if rig.setMask.called:
                rig.mask.return_value = rig.setMask.call_args.args[0]
            return rig.setMask.call_count

        far = QPoint(600, 700)
        self.assertEqual(render(100, 100, far), 1)
        self.assertFalse(rig.mask().contains(QPoint(0, 0)))
        self.assertEqual(render(105, 100, far), 0)
        self.assertEqual(render(105, 100, QPoint(88, 128)), 1)
        self.assertEqual(render(105, 100, QPoint(88, 128)), 0)
        self.assertEqual(render(150, 100, far), 1)
        self.assertTrue(rig.mask().contains(QPoint(199, 138)))
        self.assertEqual(render(150, 20, far), 1)
        self.assertFalse(rig.mask().contains(QPoint(199, 138)))

        # 最后一格比实际窗口高一像素，窗口外的余量不能让动画每帧重置系统命中。
        rig.rect.return_value = QRect(0, 0, 240, 319)
        self.assertEqual(render(100, 100, far, edge=True), 1)
        self.assertEqual(render(105, 100, far, edge=True), 0)
        self.assertTrue(rig.mask().contains(QPoint(90, 318)))
        self.assertFalse(rig.mask().contains(QPoint(90, 319)))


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
