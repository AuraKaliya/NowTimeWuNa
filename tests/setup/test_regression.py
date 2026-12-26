"""按用户目标验证分层计划，所有检查仅在本地读取清单。"""

from unittest import TestCase
from unittest.mock import patch

from tests.runner import catalog, planning, regression, snapshot


class RegressionPlan(TestCase):
    """通过真实静态索引验证优先采用的三类功能及外部边界。"""

    def setUp(self):
        """计划测试隔离 Git 状态。Windows 进程的环境还原可能丢弃空的 Git 配置值。"""
        self.enterContext(patch.object(snapshot, "snapshot", return_value={"dirty": False}))

    def plan(self, *args):
        """用与 PowerShell 相同的参数解析，不进入实际执行。"""
        return regression.prepare(regression.arguments(args))

    def test_drag_pair(self):
        """单项中断回归会补正常位移的错误判定反例。面板仍只核验显式选择。"""
        plan = self.plan("--task", "RACE-04", "--max-level", "4", "--pair")
        ids = [m for b in plan["batches"] if b["level"] <= 2 for m in b["ids"]]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(any(m.endswith(".test_scoring") for m in ids))
        self.assertTrue(any(m.endswith(".test_interrupted_segment") for m in ids))
        visual = [b for b in plan["batches"] if b["kind"] == "visual"]
        self.assertEqual([b["typing"] for b in visual], [False, True])
        for b in visual:
            self.assertEqual(b["ids"], ["RACE-04"])
            self.assertTrue({"desktop", "online", "apps", "budget"} <= set(b["missing"]))

    def test_pilots(self):
        """跨功能并集和任务关联不能重复执行，也不能越过离线范围。"""
        plan = self.plan("--feature", "WebTransfer,CanvasDrag,Interruption", "--task", "PIX-04")
        self.assertTrue({"READ-02", "FLOW-05", "LOOK-04", "PIX-04", "RACE-04"} <= set(plan["tasks"]))
        methods = [m for b in plan["batches"] for m in b["ids"]]
        self.assertEqual(len(methods), len(set(methods)))
        self.assertTrue(any(m.startswith("tests.duplex.") for m in methods))
        self.assertTrue(all(b["kind"] == "offline" for b in plan["batches"]))
        self.assertFalse(any(m.startswith(catalog.OPT_IN) for m in methods))

    def test_full_includes_all_layers(self):
        """完整四层保持三库、两项面板探索和独立应用/设备条件。"""
        plan = self.plan("--full", "--max-level", "4")
        batches = plan["batches"]
        ids = {b["kind"]: b["ids"] for b in batches if b["level"] == 4}
        self.assertEqual([len(ids["daily"]), len(ids["visual"])], [24, 15])
        self.assertEqual(sum(len(b["ids"]) for b in batches if b["kind"] == "local"), 27)
        self.assertTrue(all(b["missing"] for b in batches if b["level"] > 2))
        self.assertTrue(any(m.endswith(".test_cross_volume") for m in plan["separate"]))
        represented = {k for b in batches if b["kind"] == "offline" for k in b["ids"]}
        self.assertEqual(represented, {m for m in plan["reasons"] if not m.startswith(catalog.OPT_IN)
                                       and not m.endswith(".test_cross_volume")})

    def test_preview_grants(self):
        """预算、在线许可、真实应用和桌面彼此独立。"""
        plan = self.plan("--level", "4", "--task", "DISC-02", "--apps", "--online", "--budget", "5")
        self.assertEqual(plan["batches"][0]["missing"], ["desktop"])
        self.assertEqual(plan["batches"][0]["ids"], ["DISC-02"])
        self.assertEqual(plan["batches"][0]["kind"], "daily")

    def test_docs(self):
        """仅修改指引时只做引用和清单检查。"""
        with patch.object(snapshot, "changes", return_value=("base", ["tests/README.md"])):
            plan = self.plan("--changed")
        self.assertEqual(plan["batches"], [])
        self.assertEqual(plan["static"], 1)

    def test_bad_choices(self):
        """错误选择不能部分执行或扩大范围，复核不应触发预览和真实服务。"""
        with patch.object(snapshot, "snapshot", return_value={"dirty": False}):
            for opts in [("--task", "PIX-04,PIX-04"), ("--task", "NO-00"), ("--full", "--changed"),
                         ("--feature", "typo"), ("--case", "TASK-003", "--level", "3"),
                         ("--case", "LIVE-001", "--pair", "--level", "3")]:
                with self.subTest(opts=opts), self.assertRaises(ValueError):
                    self.plan(*opts)

    def test_git_paths(self):
        """暂存后还原、删除、新增和中文文件同时纳入，不折叠为单条改名。"""
        with patch.object(snapshot, "git", side_effect=["0" * 40, "旧.py\0新.py\0", "暂存.py\0", "新建.py\0"]):
            _, files = snapshot.changes("HEAD")
        self.assertEqual(set(files), {"暂存.py", "旧.py", "新.py", "新建.py"})

    def test_changed_verifiers(self):
        """共享判据会改变实测结论，不能只复验计分器的单元测试。"""
        for path, count in [("panel_rules", 15), ("panel_batch", 39), ("daily", 39)]:
            with patch.object(snapshot, "changes", return_value=("base", [f"tests/session/flows/{path}.py"])):
                plan = self.plan("--changed", "--level", "4")
            keys = {key for b in plan["batches"] for key in b["ids"]}
            self.assertEqual(len(keys), count)
        with patch.object(snapshot, "changes", return_value=("base", ["tests/actions/benchmark.py"])):
            plan = self.plan("--changed", "--level", "3", "--desktop", "--apps", "--online",
                             "--device", "--budget", "100")
        self.assertTrue(plan["batches"])
        self.assertTrue(all(b["missing"] and b["requires_selection"] for b in plan["batches"]))

    def test_local_driver_impact(self):
        """本机任务驱动的改动须覆盖全部实际业务组。"""
        for module in ("live_tasks", "task_turn", "task_evidence"):
            path = f"tests/desktop/flows/{module}.py"
            with patch.object(snapshot, "changes", return_value=("base", [path])):
                plan = self.plan("--changed", "--level", "3")
            self.assertEqual(sum(len(g["ids"]) for g in plan["batches"] if g["kind"] == "local"), 27)

    def test_discovery_offline(self):
        """单独选择陌生窗口任务也能先检查动态探索、明确写入和答复判据。"""
        plan = self.plan("--task", "DISC-02")
        self.assertTrue(any(m.endswith("test_explicit_writes_checked_against_latest_state")
                            for m in plan["reasons"]))
        self.assertEqual(plan["tasks"], ["DISC-02"])
        self.assertIn("nowtime-desktop", plan["skills"])

    def test_cross_volume_is_separate(self):
        """不能用统一临时目录假装完成跨卷检查。"""
        with self.assertRaisesRegex(ValueError, "另一卷"):
            self.plan("--case", "MOVE-001")
