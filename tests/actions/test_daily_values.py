"""日常入口逐步规划的本机授权值与终态。只使用合成观察。"""

from threading import Event
from types import SimpleNamespace
import unittest

from nowtime.application.actions import daily
from tests.actions import benchmark


TASKS = {t["id"]: t for t in benchmark.library("TASK-002")["tasks"]}
DATA = {"$file": "汇总.txt", "$code": "QC-4367", "$first": "X-3197", "$second": "X-6201"}


def grant(words, *ports):
    """构造只测业务值的会话边界，不触发系统观察或模型请求。"""
    mock = SimpleNamespace(check_order=lambda file: None, writes_verified=lambda: True)
    frame = SimpleNamespace(snapshot=SimpleNamespace(hwnd=2, pid=5))
    guard = daily.Grant(SimpleNamespace(options=None), frame, words, Event())
    guard.ports = {name: mock for name in ports}
    return guard


def page(*lines):
    """模拟浏览器只保留可见文本的投影，不携带地址或隐藏答案。"""
    return {"网页": {"可见内容": list(lines)}}


def history(case):
    """依据预期来源生成带有替代编号、文件名的实际访问记录。"""
    trace, states = [], {}
    if case.get("source") == "report":
        for i, title in enumerate(case["opened"]):
            trace.append({"应用": "网页", "操作": "页内查看 Failed2", "回读": {"可见内容": ["Failed"]}})
            states = page("Desktop", title, "Error: 校验未通过，错误编号 " + DATA[("$first", "$second")[i]])
            trace.append({"应用": "网页", "操作": "页内查看 " + title, "回读": states["网页"]})
    elif "source" in case:
        if case["source"] == "orders":
            labels = ("工单中心 / " + ("SY-4312", "SY-5268")[case["target"]], "资料交付清单")
        else:
            labels = (("空间设计 / 灯塔", "品牌视觉 / 白桦")[case["target"]], "正式版 v2.1 附件")
        states = page(*labels, "交付码 " + DATA["$code"], "附件 " + DATA["$file"])
        trace.append({"应用": "网页", "操作": "按钮 附件详情", "回读": states["网页"]})
    return states, trace


class DailyValuesTests(unittest.TestCase):
    def test_all_instructions_reach_original_business_targets(self):
        """覆盖整库原话。文件落点由文件适配器负责，这里只查跨应用、写入和选择依赖。"""
        for key, task in TASKS.items():
            with self.subTest(task=key):
                words, case = task["instruction"], task["case"]
                options = SimpleNamespace(progressive=True, autonomous=True, operate=True, native=False,
                                          source=SimpleNamespace(hwnd=2, follow=False))
                self.assertTrue(daily.requested(options, object(), words))
                states, trace = history(case)
                if "files" in case:
                    states["文件"] = {}
                if "lines" in case:
                    states["写字板"] = {"lines": [], "selected": ""}
                check = grant(words, *states)
                if "files" in case or "lines" in case:
                    check._ready(states, trace)
                if any("$file" in item for item in case.get("files", [])):
                    self.assertEqual(daily.attachment(words, states), DATA["$file"])
                actions = [("append", DATA.get(s, s)) for s in case.get("lines", ())]
                if "intermediate" in case:
                    actions.insert(-1, ("select", case["intermediate"]))
                if "select" in case:
                    value = case["select"]
                    actions.append(("select", DATA.get(value, value)))
                for action, value in actions:
                    daily.verify_text(words, (value, action), states, trace)
                    doc = states["写字板"]
                    if action == "append":
                        doc["lines"].append(value)
                    doc["selected"] = value if action == "select" else ""
                    trace.append({"应用": "写字板", "标识": action, "值": value,
                                  "回读": {"lines": doc["lines"].copy(), "selected": doc["selected"]}})
                if "pause" not in case:
                    check.answer([DATA[item] for item in case.get("answer", ())], states, trace or [{"应用": "文件", "回读": {}}])

    def test_scope_cannot_mix_pages_and_wrong_versions(self):
        """相同文件名、相同项目名或另一个窗口提供的编号均不能替代原来源。"""
        words = "查策划分类下松岭项目正式版，随后把该附件复制到复核。"
        for trail, version in (("别处 / 松岭", "正式版"), ("策划 / 松岭", "草稿版，正式版未发布"),
                               ("策划 / 松岭乙", "正式版")):
            with self.subTest(trail=trail, version=version):
                self.assertIsNone(daily.attachment(words, page(trail, version, "附件 汇总.txt")))
        mixed = page("工单中心 / AA-1148")
        mixed["窗口"] = {"控件": [{"角色": "文本", "名称": "附件 汇总.txt"}]}
        self.assertIsNone(daily.attachment("查 AA-1148 的附件", mixed))

    def test_preserve_proven_web_fields(self):
        """查齐后不再引导回退。详情缺失、版本错误和非结构化浏览仍保留导航。"""
        menu = [SimpleNamespace(app="网页")]
        for key in ("LOOK-01", "LOOK-04", "READ-02", "FLOW-05", "FLOW-07"):
            with self.subTest(key=key):
                task = TASKS[key]
                states, trace = history(task["case"])
                guard = grant(task["instruction"], *states)
                self.assertEqual(guard.planning_choices(states, menu, []), menu)
                self.assertEqual(guard.planning_choices(states, menu, trace), [])
                self.assertEqual(guard.planning_choices(page("版本档案"), menu, trace), menu)
        self.assertFalse(daily.web_fields_ready("浏览项目版本", states, trace))

    def test_wrong_code_wrong_field_wrong_position(self):
        """工单号、页首时间和可见但顺序错误的真实值均无法写入。"""
        task = TASKS["FLOW-01"]
        states, trace = history(task["case"])
        states["写字板"] = {"lines": [], "selected": ""}
        for text in ["SY-4312", DATA["$code"], DATA["$file"], "附件文件名"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                daily.verify_text(task["instruction"], (text, "append"), states, trace)

    def test_wrong_selection_and_extra_data(self):
        """即使全是用户引用过的值，错误选区也不应通过。"""
        words = "在写字板分两行依次写「晨间」「夜间」，最后选中「夜间」。"
        states = {"写字板": {"lines": ["晨间", "夜间"], "selected": ""}}
        trace = [{"应用": "写字板", "标识": "append", "值": v, "回读": {}} for v in ["晨间", "夜间"]]
        with self.assertRaises(ValueError):
            daily.verify_text(words, ("晨间", "select"), states, trace)
        states["写字板"]["selected"] = "晨间"
        with self.assertRaises(ValueError):
            grant(words, "写字板").answer([], states, trace)

    def test_query_cannot_authorize_writes(self):
        """引用中的动词、检索目标和另一子句中的答复字段都不能扩张写权限。"""
        for words in ("在写字板查找「写入」「任意内容」", "在写字板查看记录「任意内容」"):
            with self.subTest(words=words):
                self.assertEqual(daily.document_values(words), [])
        words = "在写字板写入「说明」，然后告诉我批次编号。"
        states = page("批次编号 LL-2149")
        states["写字板"] = {"lines": ["说明"], "selected": ""}
        trace = [{"应用": "写字板", "标识": "append", "值": "说明", "回读": states["写字板"]}]
        with self.assertRaises(ValueError):
            daily.verify_text(words, ("LL-2149", "append"), states, trace)
        grant(words, *states).answer(["LL-2149"], states, trace)

    def test_document_order_uses_quotes_as_data(self):
        """引用内容中的动作不影响后续行的解释。"""
        self.assertEqual(daily.document_values("在写字板依次写入「选中」「查看，告诉我」「完成」"),
                         ["选中", "查看，告诉我", "完成"])
        self.assertIsNone(daily.count_lines("每项一行，另起一行"))
        self.assertIsNone(daily.attachment("查建筑规划分类下南松岭项目正式版",
                                          page("规划 / 松岭", "正式版", "附件 清单.txt")))

    def test_no_prefix_or_reversed_answer(self):
        """部分编号、颠倒顺序或把别的可见文本当成读数都必须拒绝。"""
        task = TASKS["READ-02"]
        states, trace = history(task["case"])
        for answer in [["X-31", DATA["$second"]], [DATA["$second"], DATA["$first"]], ["Desktop"]]:
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                grant(task["instruction"], "网页").answer(answer, states, trace)

    def test_unfiltered_or_wrong_detail_cannot_authorize_writing(self):
        """未筛选、错误标题及未查齐两项均在写入首行前阻断。"""
        task = TASKS["FLOW-05"]
        states, trace = history(task["case"])
        wrong = dict(trace[1], 回读=page("其他报告", "错误编号 " + DATA["$first"])["网页"])
        other = dict(trace[0], 操作="页内查看 Passed2")
        for rows in [trace[1:], [trace[0], wrong, *trace[2:]], trace[2:], [trace[0], other, *trace[1:]]]:
            with self.subTest(count=len(rows)), self.assertRaises(ValueError):
                grant(task["instruction"], "网页", "写字板")._ready(states, rows)

    def test_unknown_desktop_window(self):
        """陌生应用的数字需在目标项目标题同页出现。"""
        words = "在共享窗口逐层查找松岭项目正式版，勾选显示摘要，然后在备注中输入「复核完毕」，告诉我批次编号。"
        states = {"窗口": {"控件": [{"角色": "文本", "名称": "松岭项目 · 正式版"},
                                   {"角色": "文本", "名称": "批次编号 MX-4321"}]}}
        check = grant(words, "窗口")
        check.answer(["MX-4321"], states, [])
        states["窗口"]["控件"][0]["名称"] = "其他项目 · 正式版"
        with self.assertRaises(ValueError):
            check.answer(["MX-4321"], states, [])
