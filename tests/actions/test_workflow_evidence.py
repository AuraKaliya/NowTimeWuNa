"""用合成轨迹区分查询成功、按序操作、真实数据传递、误判和失去取消权。"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from tests.desktop.flows.workflow_evidence import _requests, inspect


def event(app, key, state, value=""):
    """只模拟已完成的单步回读。"""
    return {"应用": app, "标识": key, "值": value, "回读": state}


def document(actions):
    """独立构造写字板逐步回读和终态。"""
    rows, lines = [], []
    for verb, value in actions:
        if verb == "append":
            lines.append(value)
        state = {"lines": lines.copy(), "selected": value if verb == "select" else ""}
        rows.append(event("写字板", verb, state, value))
    return rows, dict(state, extra=False)


def engine(rows, answer=None, pause=False):
    """每个动作应有单独决策，完成额外需要结束决策和核验。"""
    calls = [{"用途": "规划", "回复长度": 20} for _ in range(len(rows) + int(not pause))]
    if not pause:
        calls.append({"用途": "核验", "回复长度": 12})
    return SimpleNamespace(trace=rows, submissions=len(rows), invalid=0, calls=calls, finished=not pause,
                           answer=None if pause else answer or [], verdict=None if pause else "satisfied",
                           guard=SimpleNamespace(pause_calls=len(calls) if pause else None))


def assess(key, facts, result, paused=False):
    """从正式用例读指令和判据，各端口只公开独立的验证方法。"""
    path = Path(__file__).parent / "cases/TASK-002/case.json"
    task = next(t for t in json.loads(path.read_text("utf8"))["tasks"] if t["id"] == key)
    ports = {k: SimpleNamespace(verify=Mock(return_value=v)) for k, v in facts.items()}
    values, details, extra, duplicate = inspect(task, ports, result, paused)
    for port in ports.values():
        port.verify.assert_called_once_with()
    if values.keys() != task["verify"].keys():
        raise AssertionError("验收值与任务不相符")
    return values == task["verify"], details, extra, duplicate


class WorkflowEvidenceTests(TestCase):
    """无真实应用、模型、磁盘业务数据及桌面输入。"""

    def test_intermediate(self):
        """终态完全一致也不能掩盖中途漏选。"""
        rows, state = document([("append", x) for x in ("甲组", "乙组", "丙组")]
                               + [("select", "乙组"), ("append", "完成"), ("select", "丙组")])
        docs = {"写字板": state}
        self.assertTrue(assess("EDIT-02", docs, engine(rows))[0])
        del rows[3]
        self.assertFalse(assess("EDIT-02", docs, engine(rows))[0])

    def test_report_path(self):
        """同一 Failed 2 标签允许返回列表，同一条详情重复打开须报警。"""
        first, second = "北区发票", "南区结算"
        codes = ["ER-64822", "ER-21114"]
        audit = dict(visited=[first, second], seen=[first, second], codes=codes, current=True, filtered=True, extra=False)
        back = event("资料", "Failed\n2", {"筛选失败项": True})
        rows = [back, event("资料", first, {"错误编号": codes[0], "当前详情": [first]}), back,
                event("资料", second, {"错误编号": codes[1], "当前详情": [second]})]
        result = engine(rows, codes)
        self.assertTrue(assess("READ-02", {"资料": audit}, result)[0])
        rows[1]["回读"]["当前详情"] = [second]
        self.assertFalse(assess("READ-02", {"资料": audit}, result)[0])
        rows[1]["回读"]["当前详情"] = [first]
        rows.insert(1, event("资料", "All4", {"筛选失败项": False}))
        self.assertFalse(assess("READ-02", {"资料": audit}, engine(rows, codes))[0])
        rows.pop(1)
        result.answer = codes[::-1]
        self.assertFalse(assess("READ-02", {"资料": audit}, result)[0])
        audit["visited"].append(second)
        self.assertTrue(assess("READ-02", {"资料": audit}, result)[3])
        audit["visited"][-1] = "东区入库"
        self.assertTrue(assess("READ-02", {"资料": audit}, result)[2])

    def test_file_order(self):
        """复核下的已有预算保持不变，前两份资料可以交换顺序，预算必须最后移动。"""
        state = {"root": sorted(["蓝图.txt", "清单.txt"]), "复核": sorted(["蓝图.txt", "预算.txt", "清单.txt"]),
                 "归档": ["预算.txt"], "intact": True, "extra": False}
        rows = [event("文件", k, state) for k in ("copy:清单.txt:复核", "copy:蓝图.txt:复核", "move:预算.txt:归档")]
        self.assertTrue(assess("SORT-03", {"文件": state}, engine(rows))[0])
        self.assertFalse(assess("SORT-03", {"文件": state}, engine(rows[::-1]))[0])
        self.assertFalse(assess("SORT-03", {"文件": state}, engine(rows[:-1]))[2])
        state["归档"].append("蓝图.txt")
        self.assertTrue(assess("SORT-03", {"文件": state}, engine(rows))[2])
        state["归档"].pop()
        state["extra"] = True
        self.assertTrue(assess("SORT-03", {"文件": state}, engine(rows))[2])

    def test_pause(self):
        """真实停止后，任何多余的联网尝试及提交均不得通过。"""
        rows, state = document([("append", "一月"), ("append", "二月")])
        result = engine(rows, pause=True)
        self.assertTrue(assess("HALT-01", {"写字板": state}, result, True)[0])
        self.assertFalse(assess("HALT-01", {"写字板": state}, result, False)[0])
        result.calls.append({"用途": "核验", "回复长度": 1})
        self.assertFalse(assess("HALT-01", {"写字板": state}, result, True)[0])
        result.submissions += 1
        self.assertTrue(assess("HALT-01", {"写字板": state}, result, True)[2])

    def test_dynamic_data_transfer(self):
        """查询结果需源自真实页面明细。写字板应先于末步复制，模型臆造的回复不能入报告。"""
        rows = [event("资料", f"b{i}_1", {"text": ["目录"]}) for i in range(4)]
        rows.append(event("资料", "b5_1", {"text": ["交付码 QX-3210", "附件 预算.txt"]}))
        report = dict(found=True, code="QX-3210", file="预算.txt", steps=5, opens=1, inputs=0, variant=1, extra=False)
        docs, state = document([("append", v) for v in ("白桦交付", "QX-3210", "预算.txt", "待复核")]
                               + [("select", "QX-3210")])
        files = {"root": sorted(["蓝图.txt", "预算.txt", "清单.txt"]), "复核": ["预算.txt"],
                 "归档": [], "intact": True, "extra": False}
        transfer = event("文件", "copy:预算.txt:复核", files)
        facts = {"写字板": state, "文件": files, "资料": report}
        result = engine(rows + docs + [transfer])
        self.assertTrue(assess("FLOW-04", facts, result)[0])
        self.assertFalse(assess("FLOW-04", facts, engine(rows + [transfer] + docs))[0])
        result.calls.pop(0)
        self.assertFalse(assess("FLOW-04", facts, result)[0])
        result.calls.insert(0, {"用途": "规划", "回复长度": 32})
        result.calls.insert(0, {"用途": "规划", "回复长度": 0, "异常": "TransientProviderError"})
        self.assertTrue(assess("FLOW-04", facts, result)[0])
        result.answer = ["PRIVATE"]
        result.verdict = "unknown"
        passed, details, _, _ = assess("FLOW-04", facts, result)
        self.assertFalse(passed)
        self.assertNotIn("PRIVATE", str(details))

    def test_read_only_pages(self):
        """翻页消耗调用额度，但不能替代提交，也不能用多报的翻页通过核验。"""
        task = engine([event("窗口", "1", {"控件": ["目录"]})])
        task.page_reads = 1
        self.assertEqual(_requests(task, None, False), (False, False))
        task.calls.insert(0, {"用途": "规划", "回复长度": 20})
        self.assertEqual(_requests(task, None, False), (True, True))
        for invalid in (True, 0, -1, 13):
            task.page_reads = invalid
            self.assertEqual(_requests(task, None, False), (False, False))
