"""检查核心类型归属、包边界和掩码换算，使用合成输入。"""

import ast
import unittest
from pathlib import Path

from PIL import Image

from nowtime.core import actions, observation, profiles


class StructureTests(unittest.TestCase):
    """在目录迁移后核对公开对象和原先的图像判据。"""

    def test_core_has_no_device_imports(self):
        """核心模块只依赖标准库及同层定义，局部导入同样纳入检查。"""
        import sys

        for path in Path(observation.__file__).parent.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                else:
                    continue
                for name in names:
                    with self.subTest(module=path.name, dependency=name):
                        self.assertTrue(name.startswith("nowtime.core.") or name.split(".")[0] in sys.stdlib_module_names)

    def test_shared_identity(self):
        """兼容调用仍引用唯一的共享类型，保持异常捕获与类型判断。"""
        from nowtime.adapters.windows import foreground as desktop, displays, watch, workspace
        from nowtime.adapters.models import compatible as providers
        from nowtime.application.conversation import turns
        from nowtime.application.actions import pointer as virtual_pointer

        for owner, shared, keys in (
            (desktop, observation, ("Control", "Snapshot", "DesktopError", "ActionParameterError")),
            (watch, observation, ("Source", "Frame")),
            (displays, observation, ("Region", "Screen")),
            (workspace, observation, ("Group",)),
            (turns, actions, ("Target", "Plan")),
            (virtual_pointer, actions, ("Position",)),
            (providers, profiles, ("Provider", "ProviderError")),
        ):
            for name in keys:
                self.assertIs(getattr(owner, name), getattr(shared, name))

    def test_mask_crop(self):
        """对照原图像裁剪计算，覆盖位边界、末尾补位和行偏移。"""
        for width in (1, 7, 8, 9, 17, 31):
            for fill in (0, 0x01, 0x80, 0x55):
                data = bytes([0] * ((width + 7) // 8) + [fill] * (2 * ((width + 7) // 8)))
                image = Image.frombytes("1", (width, 3), data)
                for left in range(width):
                    for right in range(left + 1, width + 1):
                        for top, bottom in ((0, 1), (0, 3), (1, 2)):
                            rect = (left, top, right, bottom)
                            self.assertEqual(observation.mask_intersects(data, width, rect),
                                             bool(image.crop(rect).getbbox()), (width, fill, rect))
        with self.assertRaises(ValueError):
            observation.mask_intersects(b"", 8, (0, 0, 1, 1))
