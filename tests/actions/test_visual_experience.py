"""只使用临时设置、专用样本与合成窗口身份测试视觉操作经验。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nowtime.adapters.windows import experience as xp
from nowtime.paths import ROOT


class VisualExperienceTests(TestCase):
    """经验只影响候选优先级，不保存目标内容、窗口或可重放坐标。"""

    def setUp(self):
        """隔离数据目录与程序样本，禁止访问用户进程、真实窗口和偏好文件。"""
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=ROOT / "build")))
        self.store = self.folder / "profile"
        self.enterContext(patch.object(xp, "PATHS", SimpleNamespace(data=self.store)))
        self.who = self.enterContext(patch.object(xp.win32process, "GetWindowThreadProcessId",
                                                  return_value=(10012, 58394)))
        self.proc = self.enterContext(patch.object(xp.window_tree, "process", return_value=(112233, "图像编辑器")))
        self.exe = self.folder / "图像编辑器.exe"
        self.exe.write_bytes(b"fixture")
        self.program = self.enterContext(patch.object(xp, "_program", return_value=self.exe))
        self.info = self.enterContext(patch.object(xp.win32api, "GetFileVersionInfo",
                                                   return_value={"FileVersionMS": 2, "FileVersionLS": 3}))
        self.app = xp.Experience.for_window(78914, pid=58394)
        self.file = self.store / "visual-experience.json"

    def test_permission_withdrawn(self):
        """等待互斥锁或准备原子替换期间被取消，保留原件。"""
        self.assertTrue(self.app.remember("layer", ["layers"]))
        old = self.file.read_bytes()
        for calls in ((False,), (True, False)):
            self.assertFalse(self.app.remember("tool", ["crop"], active=iter(calls).__next__))
            self.assertFalse(self.app.clear(active=iter(calls).__next__))
            self.assertEqual(self.file.read_bytes(), old)
            self.assertEqual(list(self.store.glob(".visual-*.tmp")), [])

    def test_revoked_during_final_identity_check(self):
        """写盘前核对程序版本也需时间，其间撤销授权不能替换原件或删除其它记录。"""
        self.assertTrue(self.app.remember("crop", ["crop", "top_left"]))
        old = self.file.read_bytes()
        for action, args in ((self.app.remember, ("crop", ["crop", "top_right"])), (self.app.clear, ())):
            with self.subTest(action=action.__name__), patch.object(xp, "_binding", return_value=self.app._owner) as bind:
                self.assertFalse(action(*args, active=lambda: bind.call_count < 2))
                self.assertEqual(self.file.read_bytes(), old)
                self.assertEqual(list(self.store.iterdir()), [self.file])

    def test_version_changes_during_read(self):
        """读取历史期间软件被替换时，旧版线索不能交给下一步定位。"""
        self.assertTrue(self.app.remember("crop", ["crop", "top_left"]))
        original = xp._load

        def upgrade(file):
            """原件读出后、返回给调用方之前模拟就地升级。"""
            rows = original(file)
            self.info.return_value["FileVersionLS"] += 1
            return rows

        with patch.object(xp, "_load", side_effect=upgrade):
            self.assertEqual(self.app.paths("crop"), [])

    def test_executable_updated_during_version_query(self):
        """文件身份不变时，就地更新程序也不能继续沿用旧版本的绑定。"""
        def update(*args):
            """在两次核实程序文件之间改写同一份文件。"""
            self.exe.write_bytes(b"updated fixture")
            return self.info.return_value

        self.info.side_effect = update
        self.assertFalse(self.app.available)

    def test_verified_history_only(self):
        """查询不创建记录，新会话按最近核实的经验排序，仅保留当前也存在的候选。"""
        self.assertTrue(self.app.available)
        self.assertEqual(self.app.rank("crop", ["top", "left"]), [])
        self.assertFalse(self.store.exists())
        for zone in ("bottom", "top", "left", "right", "left"):
            self.assertTrue(self.app.remember("crop", (zone, "toolbar", "crop")))
        self.who.return_value = (912, 93801)
        self.proc.return_value = (99999, "图像编辑器")
        again = xp.Experience.for_window(1234, pid=93801)
        self.assertEqual(again.paths("crop"), [(zone, "toolbar", "crop") for zone in ("left", "right", "top")])
        self.assertEqual(again.rank("crop", ["top", "center", "left", "left"]), ["left", "top"])
        self.assertEqual(again.rank("eraser", ["top", "left"]), [])
        raw = self.file.read_text("ascii")
        for private in (self.exe.stem, self.folder.name, ".exe"):
            self.assertNotIn(private, raw)
        records = json.loads(raw)["paths"]
        for digest, kind, keys in records:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertEqual(kind, "crop")
            self.assertTrue(set(keys) <= xp.KEYS)
        self.assertEqual(len(list(self.store.iterdir())), 1)

    def test_rejects_user_content(self):
        """候选、脚本和界面文字不得混入存储，整条路径无效时不保留部分值。"""
        for path in ([], ["left"] * 17, "top", ["left", "图层 12"], [True], [["left"]], [1, 2],
                     ["top", "click(200,300)"], ["user/title"], ["123,4"], ["TOP"], None):
            self.assertFalse(self.app.remember("tool", path))
        self.assertFalse(self.app.remember("用户原话", ["tool"]))
        self.assertFalse(self.app.remember(["crop"], ["toolbar"]))
        self.assertFalse(self.store.exists())

    def test_stale_window(self):
        """进程号、进程出生或窗口拥有者变化即放弃旧授权；旧实例也不能清空。"""
        self.assertFalse(xp.Experience.for_window(78914, pid=841).available)
        self.assertTrue(self.app.remember("find", ["menu", "view"]))
        self.proc.return_value = (223344, "图像编辑器")
        self.assertFalse(self.app.remember("find", ["menu", "tools"]))
        self.assertFalse(self.app.clear())
        self.assertEqual(self.app.paths("find"), [])
        self.assertEqual(xp.Experience.for_window(78914).paths("find"), [("menu", "view")])
        self.who.side_effect = OSError()
        failed = xp.Experience.for_window(78914)
        self.assertFalse(failed.available)
        self.assertFalse(failed.remember("find", ["toolbar"]))
        self.assertEqual(failed.rank("find", ["menu"]), [])
        self.assertFalse(failed.clear())

    def test_upgrade_and_forgetting(self):
        """不同软件和版本不能混用经验，忘记当前软件同时清理该路径的旧版。"""
        self.assertTrue(self.app.remember("layer", ["layers", "eye", "hide"]))
        self.info.return_value["FileVersionLS"] += 1
        upgrade = xp.Experience.for_window(78914)
        self.assertEqual(upgrade.paths("layer"), [])
        self.assertFalse(self.app.remember("layer", ["top"]))
        self.assertTrue(upgrade.remember("layer", ["right"]))
        other = self.exe.with_name("另一程序.exe")
        other.write_bytes(b"other")
        self.program.return_value = other
        second = xp.Experience.for_window(78914)
        self.assertEqual(second.paths("layer"), [])
        self.assertTrue(second.remember("layer", ["left"]))
        self.program.return_value = self.exe
        self.assertTrue(upgrade.clear())
        self.assertEqual(upgrade.paths("layer"), [])
        self.info.return_value["FileVersionLS"] -= 1
        self.assertEqual(self.app.paths("layer"), [])
        self.program.return_value = other
        self.info.return_value["FileVersionLS"] += 1
        self.assertEqual(second.paths("layer"), [("left",)])

    def test_without_version_resource_and_unknown_host(self):
        """无版本资源的独立软件仍按文件版本区分，通用脚本宿主不能共享经验。"""
        self.info.side_effect = xp.pywintypes.error(1813, "GetFileVersionInfo", "missing")
        app = xp.Experience.for_window(78914)
        self.assertTrue(app.remember("layer", ["panel"]))
        self.exe.write_bytes(b"another file version")
        self.assertFalse(app.available)
        self.assertEqual(xp.Experience.for_window(78914).paths("layer"), [])
        self.info.side_effect = xp.pywintypes.error(5, "GetFileVersionInfo", "denied")
        self.assertFalse(xp.Experience.for_window(78914).available)
        self.info.side_effect = None
        self.program.return_value = self.exe.with_name("pythonw.exe")
        self.program.return_value.write_bytes(b"host")
        self.assertFalse(xp.Experience.for_window(78914).available)

    def test_changed_during_binding_and_timeout(self):
        """观察过程中换进程或经验存储繁忙时不写入，也不把未取得的锁释放。"""
        self.who.side_effect = [(10, 58394), (11, 58395)]
        self.assertFalse(xp.Experience.for_window(78914).available)
        self.who.side_effect = None
        with (patch.object(xp.win32event, "WaitForSingleObject", return_value=xp.win32event.WAIT_TIMEOUT),
              patch.object(xp.win32event, "ReleaseMutex") as release):
            self.assertFalse(self.app.remember("tool", ["crop"]))
            self.assertFalse(self.app.clear())
            self.assertEqual(self.app.paths("tool"), [])
            release.assert_not_called()
        self.assertFalse(self.store.exists())

    def test_bounded_history(self):
        """达到总量上限时只淘汰最早记录，最新任务仍能直接检索。"""
        with patch.object(xp, "_ROWS", 2):
            self.assertTrue(self.app.remember("find", ["toolbar"]))
            self.assertTrue(self.app.remember("menu", ["view"]))
            self.assertTrue(self.app.remember("panel", ["right"]))
        self.assertEqual(self.app.paths("find"), [])
        self.assertEqual(self.app.paths("menu"), [("view",)])
        self.assertEqual(self.app.paths("panel"), [("right",)])

    def test_storage_limits_and_corruption(self):
        """丢弃损坏的记录，保留兼容数据；对未知版本、超大文件拒绝盲目覆盖。"""
        self.store.mkdir()
        self.file.write_bytes(b"{partial")
        self.assertEqual(self.app.paths("select"), [])
        self.assertFalse(self.app.clear())
        self.assertEqual(self.file.read_bytes(), b"{partial")
        self.assertTrue(self.app.remember("select", ["tools", "crop"]))
        body = json.loads(self.file.read_text())
        owner = body["paths"][0][0]
        body["paths"].extend([[owner, "select", ["script"]], [owner, "select", [["top"]]], None])
        self.file.write_text(json.dumps(body))
        self.assertEqual(self.app.paths("select"), [("tools", "crop")])
        self.assertTrue(self.app.remember("select", ["toolbar"]))
        self.assertNotIn("script", self.file.read_text())
        for content in (b'{"version":2,"paths":[]}', b" " * (xp._LIMIT + 1)):
            self.file.write_bytes(content)
            self.assertEqual(self.app.paths("select"), [])
            self.assertFalse(self.app.remember("select", ["toolbar"]))
            self.assertFalse(self.app.clear())
            self.assertEqual(self.file.read_bytes(), content)

    def test_parallel_writes_and_interruption(self):
        """并发操作不覆盖其他任务，替换失败后保留上份记录并清除本次暂存。"""
        kinds = sorted(xp.KINDS)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertTrue(all(pool.map(lambda k: self.app.remember(k, ["tools", "panel"]), kinds)))
        for kind in kinds:
            self.assertEqual(self.app.paths(kind), [("tools", "panel")])
        old = self.file.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError()):
            self.assertFalse(self.app.remember("select", ["left"]))
            self.assertFalse(self.app.clear())
        self.assertEqual(old, self.file.read_bytes())
        self.assertEqual(list(self.store.iterdir()), [self.file])
