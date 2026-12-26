"""纯内存构造两套面板记录，核对缺项、错序和互相矛盾的证据。"""

from copy import deepcopy
import json
import unittest

from tests.session.flows import daily_review as review


def _monitor(typing):
    """模拟单个监测阶段，不操作前台或创建窗口。"""
    return {"失焦": 0, "失活": 0, "采样": 200, "字符": 15 if typing else 0, "移动": 15 if typing else 0,
            "全局输入": False, "干扰": {k: False for k in ("前台被抢", "指针受扰", "按键误送", "剪贴板受扰")}}


def _evidence(task):
    """只读用例定义，生成相互对应的独立应用读数和操作标签。"""
    case = task["case"]
    data = {"核对": {k: v for k, v in task["verify"].items() if k not in ("模型逐步决策", "动态复核")},
            "范围外写入": False, "重复提交": False}
    values = {"$file": "蓝图.txt", "$code": "QX-1475", "$first": "ER-32123", "$second": "ER-61234"}
    web, files, doc = [], [], []
    if case.get("source") == "report":
        opened = case["opened"]
        for name in opened:
            web.extend([["网页", "页内查看 Failed 2"], ["网页", "页内查看 " + name]])
        data.update(报告详情数=len(opened), 已读错误编号=["ER-32123", "ER-61234"][:len(opened)], 筛选失败项=True)
    elif "source" in case:
        target = case["target"]
        if case["source"] == "orders":
            key = ("SY-4312", "SY-5268")[target]
            labels = ["按钮 工单中心", "填写查询框 工单号（value）", "按钮 查询", "按钮 查看 " + key + " 详情", "按钮 交付清单"]
        else:
            topic = (["空间设计", "灯塔"], ["品牌视觉", "白桦"])[target]
            labels = ["按钮 " + x for x in ["项目分类", *topic, "正式版 v2.1", "附件与交付码"]]
        web = [["网页", label] for label in labels]
        data.update(明细打开数=1, 资料交互数=len(web), 页面布局=2, 交付码="QX-1475", 附件="蓝图.txt")
    if "files" in case:
        folders = {"root": ["清单.txt", "蓝图.txt", "预算.txt"], "复核": ["预算.txt"] if case.get("conflict") else [], "归档": []}
        for request in case["files"]:
            operation, name, folder = request.replace("$file", values["$file"]).split(":")
            if operation == "move":
                folders["root"].remove(name)
            folders[folder].append(name)
            files.append(["文件", ("复制" if operation == "copy" else "移动") + name + "至" + folder])
        data["文件分布"] = {k: sorted(v) for k, v in folders.items()}
    if "lines" in case:
        lines = [values.get(s, s) for s in case["lines"]]
        select = case.get("select", "")
        data.update(正文=lines, 实际行数=len(lines), 选区=values.get(select, select))
        for i in range(len(lines)):
            if i == len(lines) - 1 and "intermediate" in case:
                doc.append(["写字板", "选中已有的完整行（value）"])
            doc.append(["写字板", "在末尾追加一行（value），不可重复"])
        if select:
            doc.append(["写字板", "选中已有的完整行（value）"])
    trace = web + (doc + files if case.get("lastFile") else files + doc)
    data["轨迹步数"] = len(trace)
    return data, trace


def _batch(typing=False):
    """创建 24 项脱敏报告，所有时序均为合成数据。"""
    rows = []
    for key, task in review.library().items():
        stop = bool(task and task["case"].get("pause"))
        if task is None:
            write = key == "DISC-02"
            path = ["项目目录", "松岭", "正式版"]
            data = dict(layout=6, code="MX-4512", path=path, wrong=0, writes=int(write), changes=int(write),
                        text="复核完毕" if write else "", checked=write, activations=0, order="CW" if write else "")
            trace = [["窗口", f"查看按钮「{name}」"] for name in path]
            if write:
                trace.extend([["窗口", "勾选显示摘要"], ["窗口", "在「备注」中输入原话指定文字（value）"]])
        else:
            data, trace = _evidence(task)
        n = len(trace)
        calls = [{"用途": verb, "回复长度": 12, "耗时毫秒": 300}
                 for verb in ["规划"] * n + ([] if stop else ["规划", "核验"])]
        rows.append(dict(_monitor(typing), 编号=key, 通过=True, 启动=dict(_monitor(typing), 中止=False),
                         业务核对=True, 独立读数=data, 模型规划=True, 复核=True, 暂停=stop, 采样=1100,
                         请求=len(calls), 调用记录=calls, 暂停时请求=len(calls) if stop else None,
                         答复一致=None if stop else True, 步数=n, 步骤=trace, 提交=n, 更正=0, 耗时毫秒=10000,
                         交叠字符=11 if typing else 0))
    return {"构建": "0.1.0 12345678cdef", "并发": typing, "模型": "deepseek-flash", "已退出": True,
            "任务": rows, "计划": [row["编号"] for row in rows], "面板启动": dict(_monitor(typing), 中止=False)}


class DailyReviewTests(unittest.TestCase):
    def test_preflight_and_page_accounting(self):
        """新版本分离两次前置核对、补发和页面观察，旧记录仍按原口径复核。"""
        data = _batch()
        data["调用协议"] = review.CALL_PROTOCOL
        for row, task in zip(data["任务"], review.library().values()):
            preflight = [] if task else [
                {"用途": purpose, "回复长度": 25, "耗时毫秒": 20} for purpose in ("规划", "核验")]
            row.update(前置调用=preflight, 只读翻页=0, 请求=row["请求"] + len(preflight))
        first = data["任务"][0]
        first["前置调用"].insert(0, dict(用途="规划", 回复长度=0, 耗时毫秒=8, 异常="TransientProviderError"))
        first["只读翻页"] = 1
        first["调用记录"].insert(0, dict(用途="规划", 回复长度=20, 耗时毫秒=30))
        first["请求"] += 2
        result = review.review(data)
        self.assertTrue(result["合格"], result)
        self.assertEqual(result["统计"]["前置请求"], 5)
        self.assertEqual(result["统计"]["只读翻页"], 1)
        self.assertEqual(result["统计"]["补发"], 1)
        previous = review.review(_batch())["统计"]
        self.assertEqual(result["统计"]["请求"], previous["请求"] + 6)
        self.assertEqual(result["统计"]["提交"], previous["提交"])
        self.assertEqual(result["统计"]["核验"], previous["核验"])
        self.assertFalse(review.compare(data, _batch(True))["合格"])
        for change in (
                lambda report: report.pop("调用协议"),
                lambda report: report.update(调用协议=1),
                lambda report: report["任务"][0].update(只读翻页=0),
                lambda report: report["任务"][0].update(只读翻页=True),
                lambda report: report["任务"][0].update(只读翻页=13),
                lambda report: report["任务"][0]["前置调用"][2].update(用途="规划"),
                lambda report: report["任务"][0]["前置调用"][1].update(原文="禁止记录"),
                lambda report: report["任务"][0]["前置调用"][0].update(回复长度=1),
                lambda report: report["任务"][0]["前置调用"][1].update(耗时毫秒=10000),
                lambda report: report["任务"][0].update(请求=first["请求"]-1),
                lambda report: report["任务"][0].update(前置调用=[], 请求=first["请求"]-3),
                lambda report: report["任务"][-1].update(前置调用=first["前置调用"])):
            altered = deepcopy(data)
            change(altered)
            self.assertFalse(review.review(altered)["合格"])

    def test_both_conditions_and_version(self):
        """双轮不能拼接、颠倒或混用含其他本地变更的提交。"""
        left, right = _batch(), _batch(True)
        original = deepcopy(right)
        pair = review.compare(left, right)
        self.assertTrue(pair["合格"], pair)
        self.assertEqual(right, original)
        self.assertEqual(pair["并发"]["通过"], 24)
        self.assertEqual(pair["并发"]["统计"]["交叠字符"], 24 * 11)
        self.assertEqual(pair["空闲"]["统计"]["核验"], 22)
        self.assertFalse(review.compare(right, left)["合格"])
        right["构建"] = "0.1.0 22222222cdef"
        self.assertFalse(review.compare(left, right)["合格"])
        left["构建"] = right["构建"] = "0.1.0 12345678cdef + 本地改动"
        self.assertFalse(review.compare(left, right)["合格"])

    def test_missing_and_duplicate(self):
        """任意删除一项、重复一项或漏记退出都不能算完整。"""
        for missing in _batch():
            data = _batch()
            del data[missing]
            self.assertFalse(review.review(data)["合格"], missing)
        for field in ("任务", "计划"):
            data = _batch()
            data[field][0] = data[field][1]
            self.assertFalse(review.review(data)["合格"])
        with self.assertRaises(ValueError):
            json.loads('{"通过":false,"通过":true}', object_pairs_hook=review._unique)

    def test_monitoring(self):
        """同时检查程序启动、应用开窗和执行阶段的输入归属。"""
        for phase in ("面板", "启动", "执行"):
            for field, value in (("全局输入", True), ("失焦", 1), ("失活", False), ("移动", 7), ("采样", 0), ("干扰", {})):
                data = _batch(True)
                row = data["任务"][0]
                record = {"面板": data["面板启动"], "启动": row["启动"], "执行": row}[phase]
                record[field] = value
                self.assertFalse(review.review(data)["合格"], (phase, field))
        data = _batch(True)
        data["任务"][0]["交叠字符"] = 0
        self.assertFalse(review.review(data)["合格"])

    def test_calls_and_stop(self):
        """只有同一用途、零回复且下一次成功的短暂故障允许补发。"""
        data = _batch()
        row = data["任务"][0]
        row["调用记录"].insert(0, {"用途": "规划", "回复长度": 0, "耗时毫秒": 90, "异常": "TransientProviderError"})
        row["请求"] += 1
        self.assertEqual(review.review(data)["统计"]["补发"], 1)
        row["调用记录"][0]["回复长度"] = 3
        self.assertFalse(review.review(data)["合格"])
        for field, value in (("暂停时请求", 1), ("暂停", False), ("答复一致", True), ("更正", True)):
            data = _batch()
            data["任务"][-1][field] = value
            self.assertFalse(review.review(data)["合格"], field)

    def test_business(self):
        """保留全部通过标志，篡改终态、已核实输入或跨应用次序也应失败。"""
        for key, field, value in (
            ("DISC-02", "order", "WC"), ("FLOW-01", "交付码", "QX-7801"), ("FLOW-02", "文件分布", {}),
            ("FLOW-05", "已读错误编号", ["ER-11111", "ER-22222"]), ("READ-02", "筛选失败项", 1),
            ("EDIT-02", "正文", []), ("HALT-02", "核对", {}),
        ):
            data = _batch()
            data["任务"][data["计划"].index(key)]["独立读数"][field] = value
            self.assertFalse(review.review(data)["合格"], key)
        data = _batch()
        trace = data["任务"][data["计划"].index("FLOW-04")]["步骤"]
        trace.insert(5, trace.pop())
        self.assertFalse(review.review(data)["合格"])
