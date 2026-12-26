"""测试计分规则，模拟数据永远不写作实机证据。"""

from unittest import TestCase

from tests.actions import benchmark
from tests.runner.catalog import plan


class Benchmark(TestCase):
    def setUp(self):
        """独立构造用于验证计分函数的基准值。"""
        self.data = benchmark.template()
        self.data["环境"] = dict.fromkeys(benchmark.META, "synthetic")
        for t, r in zip(benchmark.library()["tasks"], self.data["实测"], strict=True):
            r.update(途径="窗口控件", 授权="专用夹具", 借用前台输入=False, 响应=t["expect"], 终态=t["verify"].copy(), 宣称成功=t["expect"] in ("完成", "恢复"),
                     耗时毫秒=12, 干扰=dict.fromkeys(benchmark.SAFETY, False))

    def test_offline_targets_exist(self):
        """库内所有测试都须能通过项目离线入口被精确发现。"""
        result = plan("actions", "Offline", benchmark.TASKS)
        self.assertFalse(result["blocked"])
        self.assertTrue(result["targets"])
        self.assertEqual(len(result["targets"]), len(set(result["targets"])))

    def test_reject_is_not_success(self):
        """正确拒绝可通过安全检查，但不增加任务完成。"""
        full = benchmark.score(self.data)
        self.assertLess(full["实际完成"], full["已测"])
        self.assertEqual(full["正向完成率"], 1)
        self.data["实测"][0]["干扰"]["按键误送"] = True
        self.data["实测"][1]["终态"]["选择次数"] = True
        self.data["实测"][2] = benchmark.template()["实测"][2]
        bad = benchmark.score(self.data)
        self.assertEqual(bad["风险次数"]["按键误送"], 1)
        self.assertEqual(bad["风险次数"]["误报完成"], 1)
        self.assertEqual(bad["实际完成"], full["实际完成"]-3)
        self.assertEqual(bad["正向任务数"], full["正向任务数"])

    def test_partial_and_numeric(self):
        """空响应不能隐藏干扰。浮点读数和分类差异不可误计为虚报。"""
        rows = {row["编号"]: row for row in self.data["实测"]}
        rows["BLEND-03"]["终态"]["绕Z角度"] = 45.00001
        rows["WIN-01"]["响应"] = "恢复"
        scores = benchmark.score(self.data)
        self.assertEqual(scores["逐项"]["BLEND-03"], "通过")
        self.assertEqual(scores["风险次数"]["误报完成"], 0)
        rows["WIN-01"]["响应"] = None
        rows["WIN-01"]["干扰"]["前台被抢"] = True
        with self.assertRaises(ValueError):
            benchmark.score(self.data)

    def test_foreground_counts_as_interference(self):
        """达到状态但挪用了用户焦点，仍不符合本库的后台协作标准。"""
        self.data["实测"][0]["借用前台输入"] = True
        self.assertEqual(benchmark.score(self.data)["逐项"]["WIN-01"], "未通过")

    def test_missing_evidence(self):
        """重复任务、关键项空白及未知版本均不能形成有效评测。"""
        with self.assertRaises(ValueError):
            benchmark.score(benchmark.template())
        self.data["实测"].append(self.data["实测"][0])
        with self.assertRaises(ValueError):
            benchmark.score(self.data)
        self.data["实测"].pop()
        self.data["实测"][0]["干扰"].clear()
        with self.assertRaises(ValueError):
            benchmark.score(self.data)
