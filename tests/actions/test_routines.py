"""用户选择保留、升级失效、跨会话复用与忘记。"""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.settings import Settings
from nowtime.application import routines
from nowtime.application.ports.actions import ActionResult
from nowtime.application.ports.registry import resolve
from nowtime.application.session import Options, Session
from nowtime.core.observation import Activity, Capability, DesktopError
from tests.apps.test_modeling import scene
from tests.support.session_frames import SRC


class RoutineTests(TestCase):
    def setUp(self):
        """使用测试目录，不读取个人设置。"""
        self.cfg = Settings()
        session = Session(Options(SRC, autonomous=True, operate=True), Mock(), lambda *_: Mock())
        self.addCleanup(session.close)
        self.file = Path(self.enterContext(TemporaryDirectory())) / "settings.json"
        self.owner = Mock(cfg=self.cfg, prefs_path=self.file, working=False, pending=None, session=session)
        self.frame = scene()
        self.plan = session.resolve_local(self.frame, "建圆柱体，半径5，高度10")
        self.result = ActionResult(self.plan.action_id, "已受理", "已满足", "不保存回执")
        session.candidate = routines.verified(self.plan, self.result)

    def test_round_trip(self):
        """保存参数、不保留身份，重复使用生成新计划。"""
        self.assertFalse(self.file.exists())
        self.assertIn("已保存", routines.manage(self.owner, "记住这次流程"))
        self.assertIn("半径 5", routines.manage(self.owner, "查看常用流程"))
        cfg = Settings.load(self.file)
        self.assertNotIn("不保存回执", str(cfg.routines))
        self.assertNotIn(self.plan.action_id, str(cfg.routines))
        self.assertNotIn(self.frame.snapshot.capabilities[0].identity, str(cfg.routines))
        records = routines.restore(cfg.routines)
        new = routines.reuse(scene(identity="a" * 24).snapshot, "使用常用流程1", records)
        self.assertNotEqual(new.action_id, self.plan.action_id)
        self.assertEqual(new.action, self.plan.action)
        for f in (scene(version=[5, 3]), scene(ready=False), scene(scale=1)):
            with self.assertRaises(DesktopError):
                routines.reuse(f.snapshot, "使用常用流程1", records)
        with self.assertRaises(DesktopError):
            routines.reuse(replace(self.frame.snapshot, activity=Activity(False)), "使用常用流程1", records)
        self.assertIn("已忘记", routines.manage(self.owner, "忘记常用流程1"))
        self.assertEqual(Settings.load(self.file).routines, [])

    def test_corrupt_or_not_verified(self):
        """未知字段、错误类型、过期知识和不确定结果不进入可用流程。"""
        for result in (replace(self.result, error="失败"), replace(self.result, effect="未核实"),
                       replace(self.result, action_id="wrong")):
            self.assertIsNone(routines.verified(self.plan, result))
        item = self.owner.session.candidate.export()
        self.assertEqual(routines.restore([item[:4] + [{"script": "external"}], ["x"], {}, None,
                                           item[:2] + ["2.0"] + item[3:]]), ())
        with patch.object(routines.settings, "save", side_effect=OSError()):
            self.assertIn("无法保存", routines.manage(self.owner, "记住这次流程"))
        self.assertFalse(self.owner.session.routines)
        self.assertEqual(self.cfg.routines, [])

    def test_second_provider(self):
        """复用同一契约保存协作网页只读核对，不包含页面内容。"""
        cap = Capability("协作浏览器", "local", 2, "不可保存", ("app_browser_checklist",), version=(1, 0))
        snap = replace(self.frame.snapshot, capabilities=(cap,))
        plan = resolve("actions").resolve_local(replace(self.frame, snapshot=snap), "检查协作窗口勾选状态")
        candidate = routines.verified(plan, replace(self.result, action_id=plan.action_id))
        self.assertNotIn("不可保存", str(candidate.export()))
        self.assertEqual(routines.reuse(snap, "使用常用流程1", (candidate,)).action, plan.action)
