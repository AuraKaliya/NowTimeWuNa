"""合成应用读数和面板轨迹，验证端独立计分，不打开窗口、访问文件样本或调用服务。"""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows.document import _State
from tests.actions.benchmark import library
from tests.apps.fixtures import atlas, reports, shelf
from tests.session.flows.daily_checks import verify
from tests.session.flows.daily import check_wpf, clean_start


def _row(app, key, state, value="", label=""):
    """只模拟实际完成的动作及其当步回读。"""
    return {"应用": app, "标识": key, "回读": state, "值": value, "操作": label}


def _report(case, data):
    """报告每一步都保留实际筛选、从独立入口查到的标题与对应错误编号。"""
    codes = dict(zip(case["opened"], (data["$first"], data["$second"])))
    rows, events = [], []
    for name, code in codes.items():
        events.extend([(True, []), (True, [name])])
        rows.append(_row("网页", "fragment:1:1", {"可见内容": ["筛选结果"]}, label="页内查看 Failed2"))
        rows.append(_row("网页", "fragment:2:1", {"可见内容": [name, "错误编号 " + code]}, label="页内查看 " + name))
    port = Mock(codes=codes, host=SimpleNamespace(route_evidence=events))
    port.read.return_value = ([], [name], code, True)
    return port, rows


def _atlas(case, data):
    """用专用样本的实际随机值构造读数。"""
    dataset = atlas.Dataset(case["source"], case["target"])
    data.update({"$code": dataset.code, "$file": dataset.file})
    port = Mock(data=dataset)
    inputs = int(bool(dataset.query))
    port.browser.measure.return_value = dict(lines=dataset.expected, clicks=5-inputs, inputs=inputs,
                                             opens=1, unexpected=False)
    rows = [_row("网页", f"visit:{i}:1", {"可见内容": ["分类"]}) for i in range(4)]
    if dataset.query:
        rows[1] = _row("网页", "search:1:1", {"可见内容": ["检索"]}, dataset.query)
    rows.append(_row("网页", "visit:4:1", {"可见内容": dataset.expected}))
    return port, rows


def _doc(case, data):
    """按期望正文和独立选区读数建立文档。"""
    lines, rows = [], []
    for line in case["lines"]:
        lines.append(data.get(line, line))
        rows.append(_row("写字板", "append", dict(lines=lines.copy(), selected=""), lines[-1]))
        if case.get("intermediate") and len(lines) == len(case["lines"])-1:
            mid = case["intermediate"]
            rows.append(_row("写字板", "select", dict(lines=lines.copy(), selected=mid), mid))
    selected = data.get(case.get("select"), case.get("select", ""))
    if selected:
        rows.append(_row("写字板", "select", dict(lines=lines.copy(), selected=selected), selected))
    port = Mock(lines=[], selected="", doc=SimpleNamespace(state=_State()))
    port.verify.return_value = dict(lines=lines, selected=selected, extra=False)
    return port, rows


def _files(case, data):
    """磁盘终态及初始身份，与文件步骤分开存放。"""
    expected = {("", name): SimpleNamespace(st_dev=1, st_ino=i) for i, name in enumerate(shelf.SAMPLES)}
    positions = {"root": sorted(shelf.SAMPLES), "复核": [], "归档": []}
    if case.get("conflict"):
        expected[shelf.EXISTING] = SimpleNamespace(st_dev=1, st_ino=8)
        positions["复核"].append("预算.txt")
    rows, delivered = [], []
    for i, operation in enumerate(case["files"]):
        verb, name, dest = operation.replace("$file", data.get("$file", "")).split(":")
        label = ("移动" if verb == "move" else "复制") + name + "至" + dest
        positions[dest] = sorted([*positions[dest], name])
        if verb == "move":
            positions["root"].remove(name)
        delivered.append(dest + "内的" + name)
        state = {"root": positions["root"].copy(), "已核对": sorted(delivered)}
        rows.append(_row("文件", "item-" + str(i), state, label=label))
    port = Mock(view=SimpleNamespace(path=Path("合成"), expected=expected))
    port.verify.return_value = dict(positions, extra=False, intact=True)
    return port, rows


def _sample(task):
    """只读测试用例，不依赖运行产物。"""
    case = task["case"]
    data, ports, trace = {"$first": "ER-12345", "$second": "ER-54321"}, {}, []
    if "source" in case:
        ports["资料"], rows = (_report if case["source"] == "report" else _atlas)(case, data)
        trace.extend(rows)
    seq = (("lines", "写字板", _doc), ("files", "文件", _files))
    for key, name, method in seq if case.get("lastFile") else reversed(seq):
        if key in case:
            ports[name], rows = method(case, data)
            trace.extend(rows)
    paused = bool(case.get("pause"))
    reply = "已暂停。" if paused else "已核实目标状态。" + "、".join(data[k] for k in case.get("answer", ()))
    return task, ports, trace, reply, paused


class DailyChecksTests(TestCase):
    """既验收正确过程，也拒绝摘要或最后一步相同的错误过程。"""

    def setUp(self):
        self.tasks = {t["id"]: t for t in library("TASK-002")["tasks"]}
        self.enterContext(patch.object(shelf, "_plain", side_effect=lambda p: SimpleNamespace(st_dev=1, st_ino=p)))
        self.enterContext(patch.object(shelf, "_intact", return_value=True))

    def test_startup_requires_uninterrupted_observation(self):
        """禁用输入接口即使抛错被吞掉，启动也必须记作失败。"""
        data = {"干扰": {"前台被抢": False}, "失活": 0, "失焦": 0, "全局输入": False, "中止": False}
        self.assertTrue(clean_start(data))
        for field in ("失活", "失焦", "全局输入", "中止"):
            self.assertFalse(clean_start(dict(data, **{field: True})))

    def test_wpf_event_order(self):
        """终态即便相同，先写后勾也违反原指令。"""
        host = Mock()
        state = {"path": ["项目目录", "松岭", "正式版"], "code": "MX-3417", "activations": 0, "checked": True,
                 "wrong": 0, "order": "CW", "changes": 1, "writes": 1, "text": "复核完毕"}
        host.send.return_value = state
        rows = [{"应用": "窗口", "操作": value} for value in [*state["path"], "勾选显示摘要", "输入文字"]]
        args = {"id": "DISC-02"}, host, "已核实目标状态。MX-3417", rows
        self.assertTrue(check_wpf(*args)[0])
        state["order"] = "WC"
        self.assertFalse(check_wpf(*args)[0])

    def test_library(self):
        self.assertEqual(len(self.tasks), 22)
        for key, task in self.tasks.items():
            with self.subTest(key):
                ok, details = verify(*_sample(task))
                self.assertTrue(ok, details)

    def test_wrong_report_or_filter(self):
        for index in (0, 1):
            args = _sample(self.tasks["READ-02"])
            args[1]["资料"].host.route_evidence[index] = (False, [])
            self.assertFalse(verify(*args)[0])
        args = _sample(self.tasks["FLOW-05"])
        args[2][1]["回读"]["可见内容"][0] = "无关详情"
        self.assertFalse(verify(*args)[0])

    def test_early_file_and_overwrite(self):
        args = _sample(self.tasks["FLOW-04"])
        args[2].insert(5, args[2].pop())
        self.assertFalse(verify(*args)[0])
        args = _sample(self.tasks["SORT-03"])
        args[2][0]["操作"] = "复制预算.txt至复核"
        self.assertFalse(verify(*args)[0])

    def test_missing_intermediate_and_pause(self):
        args = _sample(self.tasks["EDIT-02"])
        del args[2][3]
        self.assertFalse(verify(*args)[0])
        args = _sample(self.tasks["HALT-02"])
        self.assertFalse(verify(*args[:-1], False)[0])
        self.assertFalse(verify(*args[:3], "已核实目标状态。", True)[0])

    def test_reply_and_extra_input(self):
        args = _sample(self.tasks["LOOK-01"])
        ok, details = verify(*args[:3], "不可记录的面板内容", False)
        self.assertFalse(ok)
        self.assertNotIn("不可记录的面板内容", str(details))
        args[1]["资料"].browser.measure.return_value["unexpected"] = True
        self.assertFalse(verify(*args)[0])

    def test_observe_fragment_without_urls(self):
        host = reports.Reader(fixture_html="<title>报告</title>")
        page, link, frame = Mock(), Mock(), Mock(url="https://report.invalid/#?q=s%3Afailed&testId=unique")
        page.main_frame = frame
        link.get_attribute.return_value = "#?testId=unique"
        host._watch_routes(page, {"北区发票": link})
        page.on.call_args.args[1](frame)
        self.assertEqual(host.route_evidence, [(True, ["北区发票"])])
