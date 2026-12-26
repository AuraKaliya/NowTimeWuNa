"""在隔离的工程目录检验执行记录、预算、计划绑定和复测范围。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.runner import records, planning


class RegressionReview(TestCase):
    """使用合成结果验证调度，禁止调用真实桌面或模型。"""

    def setUp(self):
        """每个测试拥有独立的证据目录与假执行器。"""
        root = records.ROOT / "build" / "tmp"
        root.mkdir(exist_ok=True, parents=True)
        self.store = Path(self.enterContext(TemporaryDirectory(dir=root)))
        self.enterContext(patch.object(records, "STORE", self.store))
        self.source = {"version": "0.1.0", "commit": "b"*40, "tree": "a", "dirty": False}
        self.enterContext(patch.object(records, "snapshot", return_value=self.source))
        self.invoke = self.enterContext(patch.object(records, "invoke"))
        self.verify = self.enterContext(patch.object(records, "verify"))
        self.batch = dict(kind="offline", level=1, typing=False, resources=[], ids=["A", "B"], missing=[])
        self.plan = dict(version=2, source=self.source, repeat=1, budget=0, grants=[], batches=[self.batch])
        self.success = dict(passed=["A", "B"], ok=True, requests=0, blocked=False)
        self.failure = dict(passed=["B"], ok=False, requests=0, blocked=False)

    def test_first_attempt_and_retry(self):
        """重跑全通过不能覆盖首次失败。复测只取失败身份。"""
        self.invoke.side_effect = [self.failure.copy(), self.success.copy(), self.success.copy()]
        plan, rows, summary = records.execute(dict(self.plan, repeat=3))
        self.assertEqual(summary["exit"], 1)
        self.assertEqual(summary["counts"], {"passed": 5, "failed": 1})
        self.assertEqual(summary["stability"]["offline"], {"first": 1, "consistent": 1, "total": 2})
        retry = records.retry_targets(plan["id"])
        self.assertEqual(retry["batches"][0]["ids"], ["A"])
        self.assertEqual(planning._retry([self.batch], retry["batches"])[0]["ids"], ["A"])
        self.assertEqual(len({r["token"] for r in rows}), 3)

    def test_plan_and_results(self):
        """修改计划或单次结果时，即使摘要文件可读仍然拒绝验收。"""
        for name in ("plan.json", "0000.json", "result.json"):
            self.invoke.return_value = self.success.copy()
            plan, _, _ = records.execute(self.plan)
            self.assertEqual(records.review(plan["id"])[2]["exit"], 0)
            path = self.store / plan["id"] / name
            data = json.loads(path.read_bytes())
            data["mutated"] = True
            path.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaises(ValueError):
                records.review(plan["id"])

    def test_missing_and_budget(self):
        """条件不足时不能触发执行，跨轮请求数也不能超过总预算。"""
        panel = dict(self.batch, kind="visual", level=4, resources=["online", "apps", "desktop"])
        missing = dict(panel, missing=["desktop"])
        sample = dict(self.success, requests=2, ref="a" * 32,
                      stats={"构建": "0.1.0 bbbbbbbbbbbb", "请求上限": 2})
        self.invoke.return_value = sample.copy()
        self.verify.return_value = {k: v for k, v in sample.items() if k != "ref"}
        plan, rows, summary = records.execute(dict(self.plan, budget=2, batches=[missing, panel, panel]))
        self.assertEqual(self.invoke.call_count, 1)
        self.assertEqual((summary["requests"], summary["exit"]), (2, 2))
        self.assertEqual(summary["counts"]["blocked"], 4)
        self.assertEqual(records.review(plan["id"])[2]["exit"], 2)
        self.verify.return_value["requests"] = 0
        with self.assertRaises(ValueError):
            records.review(plan["id"])

    def test_no_false_positive(self):
        """漏项、重复、额外请求等异常均不能当作合格。"""
        for changes in (dict(passed=["A"]), dict(passed=["A", "B", "B"]), dict(requests=1), dict(requests=True)):
            self.invoke.return_value = dict(self.success, **changes)
            _, _, report = records.execute(self.plan)
            self.assertEqual(report["exit"], 3)

    def test_no_new_real_action(self):
        """前一批发现问题时停止实际操作，未执行的任务保留在分母。"""
        group = dict(self.batch, kind="local", level=3, resources=["desktop"])
        self.invoke.return_value = self.failure.copy()
        _, rows, report = records.execute(dict(self.plan, batches=[self.batch, group]))
        self.assertEqual(self.invoke.call_count, 1)
        self.assertEqual(report["exit"], 1)
        self.assertTrue(rows[1]["blocked"])

    def test_source_changed(self):
        """执行期间版本改变应作废结果，历史复查明确区分现行代码。"""
        self.invoke.return_value = self.success.copy()
        with patch.object(records, "snapshot", return_value=dict(self.source, tree="new")):
            plan, _, summary = records.execute(self.plan)
            self.assertEqual(summary["exit"], 3)
            self.assertTrue(records.review(plan["id"])[2]["historical"])
        with self.assertRaises(ValueError):
            records.review("../other")

    def test_interruption_and_widened_selection(self):
        """接管或版本未知不得继续真实批次，保守扩围不能通过复测静默提权。"""
        group = dict(self.batch, kind="case", level=3, resources=["desktop"])
        self.invoke.return_value = dict(ok=False, passed=[], blocked=True, requests=0, interrupted=True)
        plan, _, summary = records.execute(dict(self.plan, batches=[group, group]))
        self.assertEqual(self.invoke.call_count, 1)
        self.assertTrue(summary["unknown_requests"])
        with self.assertRaises(ValueError):
            records.retry_targets(plan["id"])
        wide = dict(group, requires_selection=True, missing=["重新指定范围"])
        plan, _, _ = records.execute(dict(self.plan, batches=[wide]))
        with self.assertRaises(ValueError):
            records.retry_targets(plan["id"])

    def test_bound_build_and_budget(self):
        """模型批次认领的版本和请求上限必须匹配实际传给子进程的值。"""
        panel = dict(self.batch, kind="daily", level=4, resources=["online"])
        cases = [("0.1.0 aaaaaaaaaaaa", 5), ("9.9.9 bbbbbbbbbbbb", 5),
                 ("0.1.0 bbbbbbbbbbbb", 10)]
        for version, budget in cases:
            self.invoke.return_value = dict(self.success, requests=5, ref="c"*32,
                                            stats={"构建": version, "请求上限": budget})
            _, _, report = records.execute(dict(self.plan, budget=5, batches=[panel]))
            self.assertEqual(report["exit"], 3)

    def test_conditions_and_unstarted(self):
        """按输入方式保留失败、未执行和跨条件全通过分母。"""
        first = dict(self.batch, kind="visual", level=4, resources=["online"])
        second = dict(first, typing=True)
        self.invoke.side_effect = [
            dict(self.success, requests=2, ref="a"*32, stats={"构建": "0.1.0 bbbbbbbbbbbb", "请求上限": 6}),
            dict(ok=False, passed=[], requests=1, blocked=False, unavailable=["B"],
                 ref="b"*32, stats={"构建": "0.1.0 bbbbbbbbbbbb", "请求上限": 4})]
        _, _, report = records.execute(dict(self.plan, budget=6, batches=[first, second]))
        self.assertEqual(report["conditions"]["visual-typing"], {"failed": 1, "blocked": 1})
        self.assertEqual(report["paired"], {"total": 2, "consistent": 0})
        self.assertEqual(report["counts"], {"failed": 1, "blocked": 1, "passed": 2})

    def test_earlier_execution_requires_observation(self):
        """已发出外部操作但退出未明时不能用失败复测重放。"""
        group = dict(self.batch, kind="case", level=3, resources=["desktop"])
        self.invoke.return_value = dict(ok=False, passed=[], blocked=True, requests=0, ref="c"*32)
        self.verify.return_value = dict(ok=False, passed=[], blocked=True, requests=0)
        plan, _, _ = records.execute(dict(self.plan, batches=[group]))
        with self.assertRaisesRegex(ValueError, "先核对终态"):
            records.retry_targets(plan["id"])
