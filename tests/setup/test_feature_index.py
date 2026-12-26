"""验证按需选测的功能覆盖与限制。仅静态读取声明，不启动受测流程。"""

import unittest
from unittest.mock import patch

from tests.runner import catalog, features, impact


class FeatureIndexTests(unittest.TestCase):
    """确保选测不漏风险路径，扩大范围也不会开启外部资源。"""

    def test_layer_and_resources(self):
        """同一模块可有离线和专项方法，不能据分类或方法所在功能授予条件。"""
        records = features.inventory()
        self.assertEqual({m.split(".")[1] for m in records}, set(catalog.CATEGORIES))
        for key, rule in records.items():
            if key.startswith(catalog.OPT_IN):
                self.assertEqual(rule["level"], 3)
                self.assertTrue(rule["resources"])
        self.assertIn("exclusive-input", records["tests.desktop.test_desktop.WindowTest.test_window"]["resources"])
        self.assertEqual(records["tests.apps.test_file_tasks.MoveTests.test_cross_volume"]["resources"],
                         ["cross-volume"])
        self.assertEqual({rule["level"] for rule in records.values()}, {1, 2, 3})

    def test_registered_features_cover_actual_scopes(self):
        """每个既有业务测试、实际任务与专项入口至少能从一个功能到达。"""
        result = features.resolve(list(features.listing()), [])
        model = catalog.cases()
        self.assertEqual(set(result["methods"]), {m for group in catalog.methods(None).values() for m in group})
        self.assertEqual(set(result["cases"]), {k for k, c in model.items() if c["scope"] != "Offline"})
        self.assertTrue({t["id"] for c in model.values() for t in c.get("tasks", ())} <= set(result["tasks"]))
        self.assertTrue({"DISC-01", "DISC-02"} <= set(result["tasks"]))

    def test_pilots(self):
        """相邻目标明确保留，场景和检查复用相同身份去重。"""
        drag = features.resolve(["CanvasDrag"], [])
        self.assertEqual(set(drag["tasks"]), {"RACE-04", "PIX-04"})
        self.assertIn("nowtime-background", drag["skills"])
        self.assertIn("tests.desktop.test_canvas.DragReleaseTests.test_interrupted_segment", drag["methods"])
        audio = features.resolve(["Interruption", "VoiceCancel"], [])
        self.assertEqual({m.split(".")[1] for m in audio["methods"]}, {"duplex", "voice"})
        report = features.resolve(["WebTransfer"], [])
        self.assertTrue({"READ-02", "FLOW-05", "LOOK-04"} <= set(report["tasks"]))
        self.assertNotIn("BLENDER-001", report["cases"])
        overlap = features.resolve(["CanvasDrag", "InputConflict"], [])
        self.assertEqual(len(overlap["methods"]["tests.desktop.test_canvas.DragReleaseTests.test_interrupted_segment"]), 2)
        self.assertEqual(overlap["tasks"], sorted(set(overlap["tasks"])))

    def test_skills_for_direct_request(self):
        """指定任务与用例时能反查相同功能技能，未知场景不能推定。"""
        self.assertIn("nowtime-background", features.skills_for(["RACE-04"], []))
        self.assertIn("nowtime-apps", features.skills_for([], ["MOVE-001"]))
        self.assertIn("nowtime-providers", features.skills_for([], ["LIVE-001"]))
        with self.assertRaises(ValueError):
            features.skills_for([], ["MISSING-001"])

    def test_dependency_cycle(self):
        """改动经两次调用到达测试，循环必须终止，输出稳定的最短路径。"""
        graph = {"a": {"b"}, "b": {"a", "test_c"}, "test_c": set()}
        with patch.object(impact, "_reverse", return_value=graph):
            self.assertEqual(impact.callers(["a.py"], ["test_c", "test_d"]), {"test_c": "a → b → test_c"})

    def test_changed(self):
        """共享字段改动须附带来源与跨窗口任务，并给出传递导入依据。"""
        result = features.resolve([], ["nowtime/application/actions/daily_values.py"])
        self.assertIn("WebTransfer", result["features"])
        self.assertIn("FLOW-05", result["tasks"])
        self.assertFalse(result["broad"])
        self.assertTrue(any("→" in reason for reasons in result["methods"].values() for reason in reasons))
        self.assertNotIn("Blender", result["features"])

    def test_changed_case(self):
        """任务定义变更选中整库，专项条件变化保留原专项范围。"""
        result = features.resolve([], ["tests/actions/cases/TASK-003/case.json"])
        library = catalog.cases()["TASK-003"]
        self.assertEqual(set(result["tasks"]), {task["id"] for task in library["tasks"]})
        self.assertTrue(set(library["targets"]) <= result["methods"].keys())
        result = features.resolve([], ["tests/apps/cases/BLENDER-001/case.json"])
        self.assertEqual(result["cases"], ["BLENDER-001"])

    def test_bad_definition(self):
        """误写方法、任务或专项编号须在启动前暴露。"""
        for field, target in (("l1", "tests.desktop.missing"), ("tasks", "MISSING-01"), ("cases", "TASK-003")):
            with self.subTest(field=field):
                rows = features._definitions()
                rows["Interruption"][field] = [target]
                with patch.object(features, "_definitions", return_value=rows), self.assertRaises(ValueError):
                    features.inventory()

    def test_new_module_is_not_trusted(self):
        """全量回退也只纳入新方法的身份，等待确认该模块的运行条件。"""
        original = catalog.methods(None)
        module = "tests.desktop.test_pending_fixture"
        method = module + ".ApprovalTest.test_monitor"
        with patch.object(catalog, "methods", return_value={**original, module: [method]}):
            result = features.resolve([], ["tests/desktop/test_pending_fixture.py"])
            self.assertIn(method, result["methods"])
            self.assertIn("unclassified", features.inventory()[method]["resources"])
            self.assertTrue(result["warnings"])

    def test_impact_bounds(self):
        """文档不触发业务执行，公共契约、改名旧路径和未知来源不能静默变成空集合。"""
        self.assertFalse(features.resolve([], ["README.md"])["methods"])
        for changed in (["nowtime/core/operations.py"], ["a/old.py", "a/new.py"]):
            result = features.resolve([], changed)
            self.assertTrue(result["broad"])
            self.assertEqual(set(result["methods"]), set(features.inventory()))
            self.assertTrue(result["warnings"])
        with self.assertRaises(ValueError):
            features.resolve(["NotAFeature"], [])
