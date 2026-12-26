"""面板按需评测离线反例。仅使用合成记录，绝不启动桌宠、联网或借用系统输入。"""

from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tests.session.flows import daily_review, visual_review, panel_batch as batch


_TOKEN = "a"*64
_REF = "1"*32


def _sample(kind):
    """只为定向复核搭建两种独立读数，避免选中其他测试时隐式借用它的执行。"""
    visual = kind == "visual"
    key = "PIX-07" if visual else "DISC-01"
    _, digest = batch._scope(kind, [key], False, _TOKEN)
    monitor = dict(失活=0, 失焦=0, 全局输入=False, 干扰=dict.fromkeys(daily_review._FLAGS, False),
                   字符=0, 移动=0, 采样=101)
    start = dict(monitor, 中止=False)
    steps = 0 if visual else 3
    calls = [dict(用途=s, 回复长度=16, 耗时毫秒=6) for s in ["规划"]*(steps + 1) + ["核验"]]
    row = dict(monitor, 启动=start, 编号=key, 通过=True, 业务核对=True, 交叠字符=0, 步数=steps,
               提交=steps, 更正=0, 请求=len(calls), 调用记录=calls, 耗时毫秒=100)
    data = dict(构建="0.1.0 abcdef123456", 模型="deepseek-flash", 并发=False, 计划=[key], 任务=[row],
                已退出=True, 面板启动=start, 计划指纹=_TOKEN, 库摘要=digest, 轮次=_REF,
                请求上限=10, 累计请求=len(calls), 预算受阻=False)
    if visual:
        data.update(专项="TASK-003", 修订=2)
        empty = dict(shapes=[], events=[], selected="", selected_center=[], down=0, activations=0)
        row.update(面板一致=True, 模型核对=True, 完成=True, 操作=[], 回答=None, 结论="blocked",
                   初态=empty, 独立读数=deepcopy(empty))
    else:
        path = ["项目目录", "松岭", "正式版"]
        row.update(模型规划=True, 复核=True, 暂停=False, 暂停时请求=None, 答复一致=True,
                   步骤=[["窗口", f"查看按钮「{label}」"] for label in path],
                   独立读数=dict(path=path, layout=2, wrong=0, activations=0, writes=0, changes=0,
                             checked=False, text="", order="", code="MX-4031"))
    return data


class PanelScopeTests(TestCase):
    """定向复核的分母来自运行前计划，运行环境和真实授权不能由原始记录决定。"""

    def test_bound_subset(self):
        """拒绝与正常完成各复核一次，单项报告均不能冒充完整批次。"""
        for kind, module in (("daily", daily_review), ("visual", visual_review)):
            raw = _sample(kind)
            original = deepcopy(raw)
            ids = raw["计划"]
            with patch.object(module, "load", return_value=raw):
                result = batch.review_batch(kind, ids, False, _TOKEN, _REF)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["passed"], ids)
                self.assertFalse(result["blocked"])
                self.assertEqual(result["requests"], raw["累计请求"])
                self.assertFalse(module.review(raw)["合格"])
                self.assertEqual(original, raw)
                self.assertEqual(result["stats"]["构建"], raw["构建"])
                self.assertEqual(result["stats"]["请求上限"], 10)
                raw["任务"][0]["核对耗时毫秒"] = 12
                changed = batch.review_batch(kind, ids, False, _TOKEN, _REF)
                self.assertNotEqual(changed["stats"]["原件摘要"], result["stats"]["原件摘要"])
                self.assertEqual(changed["stats"]["核对耗时毫秒"], 12)
                raw["任务"][0]["提交"] += 1
                self.assertFalse(batch.review_batch(kind, ids, False, _TOKEN, _REF)["ok"])

    def test_plan_integrity(self):
        """预先拒绝拼错编号、顺序错误和未知批次，原件不能更换计划、输入或单项。"""
        for ids in ([], ["DISC-02", "DISC-01"], ["DISC-01"]*2, ["PIX-04"], ["all"], ["DISC-03"]):
            with self.assertRaises(ValueError):
                batch._scope("daily", ids, False, _TOKEN)
        raw = _sample("daily")
        for patchset in ({"计划指纹": "a"*63}, {"轮次": "2"*32}, {"计划": ["DISC-02"]},
                         {"任务": raw["任务"]*2}, {"并发": True}, {"请求上限": 4},
                         {"累计请求": 6}, {"库摘要": ""}, {"预算受阻": 1}):
            with patch.object(daily_review, "load", return_value=dict(raw, **patchset)):
                with self.assertRaises(ValueError):
                    batch.review_batch("daily", ["DISC-01"], False, _TOKEN, _REF)

    def test_partial_interrupted(self):
        """预算触顶不掩盖尚未执行的任务。退出失败同样不可借用已执行的读数判成功。"""
        raw = _sample("visual")
        ids = ["PIX-07", "RACE-04"]
        raw.update(计划=ids, 请求上限=raw["累计请求"], 预算受阻=True)
        with patch.object(visual_review, "load", return_value=raw):
            partial = batch.review_batch("visual", ids, False, _TOKEN, _REF)
            self.assertFalse(partial["ok"])
            self.assertTrue(partial["blocked"])
            self.assertEqual(partial["passed"], ["PIX-07"])
            self.assertEqual(partial["unavailable"], ["RACE-04"])
            raw.update(计划=ids[:1], 预算受阻=False, 已退出=False)
            self.assertFalse(batch.review_batch("visual", ids[:1], False, _TOKEN, _REF)["ok"])
            raw.update(已退出=True, 预算受阻=False, 任务=[], 累计请求=0)
            self.assertFalse(batch.review_batch("visual", ids[:1], False, _TOKEN, _REF)["ok"])

    def test_invalid_before_launch(self):
        """未提交的工作树与无效预算在准备窗口前失败。"""
        from tests.session.flows import daily
        with patch.object(daily, "run") as launch, patch.object(
                daily.live_tasks, "build_id", return_value="0.1.0 abcdef123456 + 本地改动"):
            with self.assertRaises(ValueError):
                batch.run_batch("visual", ["PIX-04"], False, 0, _TOKEN)
            with self.assertRaises(RuntimeError):
                batch.run_batch("visual", ["PIX-04"], False, 5, _TOKEN)
            launch.assert_not_called()

    def test_request_budget(self):
        """首个请求失败仍占用额度，下一次尝试必须在调用服务前被拒绝。"""
        from tests.session.flows import daily
        from nowtime.application.actions import workflow
        from nowtime.adapters.models import compatible, tool_calls
        for invalid in (-1, 0, True, 1.5):
            with self.assertRaises(ValueError):
                batch._Budget(invalid, _TOKEN, "x")
        meter = batch._Budget(1, _TOKEN, "x")
        report = {"任务": [{"请求": 0}]}
        meter.attach(report)
        task = daily.EXTRA[0]
        c = SimpleNamespace(session=object(), threads=[], busy=False, action_fence=Mock())
        messages = [{"content": workflow.STEP}, {"content": json.dumps({"用户原话": task["instruction"]})}]
        with patch.object(compatible, "stream", side_effect=TimeoutError) as transport:
            with daily.audit(c, task, Mock(), meter=meter) as state:
                state["engine"] = SimpleNamespace(guard=c)
                for expected in (TimeoutError, RuntimeError):
                    with self.assertRaises(expected):
                        list(compatible.stream(tool_calls.FLASH, messages, Event()))
            self.assertEqual(transport.call_count, 1)
            self.assertEqual(state["net"], 1)
        self.assertTrue(report["预算受阻"])
        self.assertEqual(report["累计请求"], 1)
        self.assertEqual(report["任务"][0]["请求"], 1)
