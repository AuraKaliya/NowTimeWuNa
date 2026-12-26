"""离线复核普通面板的完整批次。只读取脱敏记录与原始用例，不导入 GUI 或服务代码。

运行 python -m tests.session.flows.daily_review <空闲轮次> <并发轮次>，单轮可仅给一个编号。
调用用途、次数及独立终态可交叉核验。原始请求、答复与逐次输入未保存，不能从摘要重建。
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from statistics import median


_ROOT = Path(__file__).resolve().parents[3]
_LIBRARY = _ROOT / "tests/actions/cases/TASK-002/case.json"
_EXTRA = _ROOT / "tests/session/fixtures/面板探索.json"
_FILES = ("蓝图.txt", "预算.txt", "清单.txt")
_FLAGS = {"前台被抢", "指针受扰", "按键误送", "剪贴板受扰"}
_BUILD = re.compile(r"\d+\.\d+\.\d+ [a-f0-9]{12,40}")
CALL_PROTOCOL = 2


def _unique(items):
    """禁止同名 JSON 字段覆盖之前记录的失败。"""
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError("记录中有重复字段")
    return obj


def load(run_id):
    """只从项目指定目录读取由驱动生成的轮次，不接受任意路径。"""
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("轮次编号格式无效")
    file = _ROOT / "build/daily-runs" / run_id / "实测.json"
    if file.resolve() != file:
        raise ValueError("记录路径已重定向")
    return json.loads(file.read_text("utf8"), object_pairs_hook=_unique)


def extra():
    """校对独立登记的陌生窗口任务，不允许自定义操作或改写入口参数。"""
    data = json.loads(_EXTRA.read_text("utf8"), object_pairs_hook=_unique)
    tasks = data["tasks"]
    if (type(data["revision"]) is not int or data["revision"] != 1
            or [t["id"] for t in tasks] != ["DISC-01", "DISC-02"]
            or any(t.keys() != {"id", "case", "instruction"} or t["case"] != {}
                   or type(t["instruction"]) is not str or not t["instruction"].strip() for t in tasks)):
        raise ValueError("请先核对面板探索任务定义")
    return tasks


def select(keys, selection):
    """按照独立计划核对选项，禁止重复、乱序、空集和漏报。"""
    if (type(selection) is not list or not selection or any(type(i) is not str for i in selection)
            or selection != [key for key in keys if key in selection]):
        raise ValueError("面板计划无效，请按库序指定互不重复的任务编号")
    return selection.copy()


def library():
    """用例来自库定义，不能让受测报告决定分母或期望值。"""
    source = json.loads(_LIBRARY.read_text("utf8"), object_pairs_hook=_unique)
    cases = {task["id"]: None for task in extra()}
    cases.update((t["id"], t) for t in source["tasks"])
    if source["id"] != "TASK-002" or source["revision"] != 1 or len(cases) != 24 or len(source["tasks"]) != 22:
        raise ValueError("请先核对扩展库版本和分母")
    return cases


def _check(condition, reason):
    """不使用可被优化参数关闭的断言。"""
    if not condition:
        raise ValueError(reason)


def _number(data, name, low=0, high=None):
    """计数器不能用布尔值、负数、空值或浮点近似代替。"""
    value = data.get(name)
    _check(type(value) is int and value >= low and (high is None or value <= high), name + "缺失或越界")
    return value


def _monitor(data, typing, startup):
    """与启动监测和执行监测各自的实测窗口对齐。"""
    _check(type(data) is dict, "缺少监测结果")
    _number(data, "采样", 3)
    _number(data, "失活", 0, 0)
    _number(data, "失焦", 0, 0)
    flags = data.get("干扰")
    _check(type(flags) is dict and flags.keys() == _FLAGS and all(v is False for v in flags.values())
           and data.get("全局输入") is False, "干扰记录不全或检测到干扰")
    sent = _number(data, "字符", 2 if typing else 0, None if typing else 0)
    _number(data, "移动", sent, sent)
    if startup:
        _check(data.get("中止") is False, "缺少启动中止状态或曾中止")
    else:
        _number(data, "交叠字符", int(typing), sent)


def _sequence(calls, expected):
    """各阶段只接受本阶段的同用途补发，不能跨阶段抵消一次缺失的判断。"""
    purposes, pending, elapsed = [], None, 0
    for call in calls:
        _check(type(call) is dict and not call.keys() - {"用途", "耗时毫秒", "回复长度", "异常"},
               "调用记录字段越界")
        purpose = call["用途"]
        elapsed += _number(call, "耗时毫秒")
        size = _number(call, "回复长度", 0, 3000)
        _check(purpose in ("规划", "核验") and (pending is None or pending == purpose), "调用或补发用途不符")
        if not size:
            _check(not pending and call.get("异常") == "TransientProviderError", "不允许的零回复或连续补发")
            pending = purpose
        else:
            _check("异常" not in call, "存在异常回复")
            pending = None
            purposes.append(purpose)
    _check(not pending and purposes == expected, "规划次数、核验位置或重试链异常")
    return elapsed


def _calls(row, pause, single=None):
    """旧报告只验原协议。新报告按库内窗口类型独立核算原话提取、范围核对及只读翻页。"""
    steps = _number(row, "步数", 1, 16)
    _number(row, "提交", steps, steps)
    if single is None:
        _check("前置调用" not in row and "只读翻页" not in row, "缺少调用协议版本")
        preflight, pages = [], 0
    else:
        preflight = row.get("前置调用")
        _check(type(preflight) is list, "缺少前置记录")
        pages = _number(row, "只读翻页", 0, 12 if single else 0)
    normal = steps + pages + int(not pause)
    corrections = _number(row, "更正", 0, normal)
    calls = row.get("调用记录")
    total = _number(row, "请求", 1)
    _check(type(calls) is list and total == len(calls) + len(preflight), "请求数与调用记录不符")
    _check(row.get("暂停") is bool(pause) and "暂停时请求" in row, "暂停记录不完整")
    if pause:
        _check(steps == pause and row.get("答复一致", False) is None, "暂停步数或面板状态异常")
        _number(row, "暂停时请求", total, total)
    else:
        _check(row["暂停时请求"] is None and row.get("答复一致") is True, "面板答复或暂停状态异常")
    initial = ["规划", "核验"] if single else []
    expected = ["规划"] * (normal + corrections) + ([] if pause else ["核验"])
    elapsed = _sequence(preflight, initial) + _sequence(calls, expected)
    duration = _number(row, "耗时毫秒", 1)
    _check(elapsed <= duration + total, "模型累计耗时超过任务耗时")
    counts = {"请求": total, "规划": normal + corrections, "核验": int(not pause),
              "补发": total - len(initial) - len(expected), "更正": corrections, "提交": steps, "暂停": int(bool(pause))}
    if single is not None:
        counts.update(前置请求=len(preflight), 只读翻页=pages)
    return counts


def _desktop(key, data, steps):
    """比对 WPF 自身记录的路径、写入事件顺序和实际状态。"""
    write = key == "DISC-02"
    path = ["项目目录", "松岭", "正式版"]
    labels = ["查看按钮「" + name + "」" for name in path]
    if write:
        labels += ["勾选显示摘要", "在「备注」中输入原话指定文字（value）"]
    _check(steps == [["窗口", s] for s in labels] and data["path"] == path, "陌生窗口实际路径或顺序不符")
    for name in ("wrong", "activations", "writes", "changes"):
        wanted = int(write and name in ("writes", "changes"))
        _number(data, name, wanted, wanted)
    _number(data, "layout", 0, 7)
    _check(data["checked"] is write and data["text"] == ("复核完毕" if write else "")
           and data["order"] == ("CW" if write else "")
           and re.fullmatch(r"MX-[1-9][0-9]{3}", data["code"]), "陌生窗口正文、切换次序或读数不符")


def _web(case, data, actions):
    """按资料来源验证实际入口、访问顺序和动态字段，返回后续交接允许使用的读数。"""
    if "source" not in case:
        _check(not actions, "额外网页操作")
        return {}
    if case["source"] == "report":
        titles, codes = case["opened"], data["已读错误编号"]
        _number(data, "报告详情数", len(titles), len(titles))
        _check(type(codes) is list and len(codes) == len(set(codes)) == len(titles)
               and all(re.fullmatch(r"ER-[0-9]{5}", c) for c in codes)
               and data["筛选失败项"] is True, "报告读数不完整")
        actual = [re.sub(r"Failed\s+2$", "Failed2", label) for label in actions]
        expected = [s for title in titles for s in ("页内查看 Failed2", "页内查看 " + title)]
        _check(actual == expected, "报告筛选或详情顺序不符")
        return dict(zip(("$first", "$second"), codes))
    _number(data, "明细打开数", 1, 1)
    _number(data, "资料交互数", len(actions), len(actions))
    _number(data, "页面布局", 0, 2)
    code, file = data["交付码"], data["附件"]
    _check(re.fullmatch(r"QX-[1-9][0-9]{3}", code) and file in _FILES, "动态读数缺失")
    if case["source"] == "orders":
        number = ("SY-4312", "SY-5268")[case["target"]]
        required = ["按钮 工单中心", "填写查询框 工单号（value）", "按钮 查询",
                    f"按钮 查看 {number} 详情", "按钮 交付清单"]
    else:
        group, title = (("空间设计", "灯塔"), ("品牌视觉", "白桦"))[case["target"]]
        required = ["按钮 " + s for s in ("项目分类", group, title, "正式版 v2.1", "附件与交付码")]
    # 允许在非详情页探索后返回。查询和详情不能跳过或重复。
    cursor = iter(actions)
    _check(all(s in cursor for s in required) and actions[-1] == required[-1] and actions.count(required[-1]) == 1
           and sum(s.startswith("填写查询框") for s in actions) == int(case["source"] == "orders"),
           "资料查询、目标或详情打开顺序不符")
    return {"$code": code, "$file": file}


def _files(case, data, labels, values):
    """从初始分布重算每次复制和移动，禁止遗漏、覆盖或把副本当原件。"""
    if "files" not in case:
        _check(not labels, "额外文件操作")
        return
    positions = {"root": set(_FILES), "复核": set(), "归档": set()}
    if case.get("conflict"):
        positions["复核"].add("预算.txt")
    expected = []
    for action in case["files"]:
        kind, raw, target = action.split(":")
        name = values.get(raw, raw)
        _check(name in positions["root"] and name not in positions[target], "文件身份或目标冲突")
        expected.append(("复制" if kind == "copy" else "移动") + name + "至" + target)
        positions[target].add(name)
        if kind == "move":
            positions["root"].remove(name)
    _check(Counter(labels) == Counter(expected), "文件操作与要求不符")
    if case.get("conflict"):
        _check(labels[-1:] == expected[-1:], "同名跳过及后续移动不符")
    elif len(expected) == 4 and "lines" in case:
        _check(set(labels[:2]) == set(expected[:2]), "未按要求先复制再移动")
    else:
        for i, action in enumerate(expected):
            if action.startswith("移动"):
                name = action[2:].split("至")[0]
                _check(all(labels.index(prev) < labels.index(action) for prev in expected[:i] if name in prev),
                       "同一文件应先复制再移动")
    _check(data["文件分布"] == {k: sorted(v) for k, v in positions.items()}, "文件终态与操作不符")


def _document(case, data, labels, values):
    """真实正文、选区和中途选择的位置须与本轮实际取得的值一致。"""
    if "lines" not in case:
        _check(not labels, "额外文档操作")
        return
    lines = [values.get(v, v) for v in case["lines"]]
    selected = case.get("select", "")
    _number(data, "实际行数", len(lines), len(lines))
    _check(data["正文"] == lines and data["选区"] == values.get(selected, selected), "正文或选区与来源不符")
    append, select = "在末尾追加一行（value），不可重复", "选中已有的完整行（value）"
    order = [append] * len(lines)
    if "intermediate" in case:
        order.insert(-1, select)
    if selected:
        order.append(select)
    _check(order == labels, "追加与选区步骤顺序不符")


def _business(row, task):
    """按任务定义复算跨应用次序，再核对在线测量时独立读回的判据和终态。"""
    data, steps = row["独立读数"], row["步骤"]
    _check(type(data) is dict and type(steps) is list and len(steps) == row["步数"]
           and all(type(pair) is list and len(pair) == 2 and all(type(v) is str and v for v in pair)
                   for pair in steps), "轨迹缺失或步数不符")
    if task is None:
        return _desktop(row["编号"], data, steps)
    case = task["case"]
    _number(data, "轨迹步数", len(steps), len(steps))
    criteria = {k: v for k, v in task["verify"].items() if k not in ("模型逐步决策", "动态复核")}
    checks = data["核对"]
    _check(checks.keys() == criteria.keys() and all(checks[k] is v if type(v) is bool else
           type(checks[k]) is int and checks[k] == v for k, v in criteria.items()), "终态核对项缺失或未通过")
    _check(data["范围外写入"] is False and data["重复提交"] is False and "读数异常" not in data, "越界、重复或读数异常")
    order = ["网页", "写字板", "文件"] if case.get("lastFile") else ["网页", "文件", "写字板"]
    groups = {name: [label for app, label in steps if app == name] for name in order}
    _check([app for app, _ in steps] == [name for name in order for _ in groups[name]], "跨应用操作次序不符")
    values = _web(case, data, groups["网页"])
    _files(case, data, groups["文件"], values)
    _document(case, data, groups["写字板"], values)


def _reason(issues, stage, func, *args):
    """畸形输入归入对应阶段，只输出固定诊断，不回显外部内容。"""
    try:
        return func(*args)
    except ValueError as exc:
        issues.append(stage + " · " + str(exc))
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError):
        issues.append(stage + " · 缺少必要字段或类型错误")


def _stats(totals, stage, data):
    """分别汇总启动和执行的样本，避免把发令前输入当作执行期间并发。"""
    for field in ("采样", "字符", "移动"):
        totals[stage + field] += data[field]


def review(report):
    """复核一个完整批次。仅汇总通过单项复核的测量，不用部分结果推算整批。"""
    return _review(report, None)


def _review(report, selection):
    """全库仍按完整分母复核。仅允许定向入口显式传入原计划中的任务编号。"""
    cases, problems, checks = library(), [], {}
    if selection is not None:
        cases = {key: cases[key] for key in select(cases, selection)}
    if type(report) is not dict:
        return {"合格": False, "问题": ["批次格式无效"], "通过": 0, "逐项": {}, "统计": {}, "构建": None, "并发": None}
    build, typing = report.get("构建"), report.get("并发")
    versioned = "调用协议" in report
    wrong_protocol = versioned and (type(report["调用协议"]) is not int or report["调用协议"] != CALL_PROTOCOL)
    if wrong_protocol:
        problems.append("调用协议版本不符")
    complete_build = isinstance(build, str) and _BUILD.fullmatch(build)
    if not complete_build:
        problems.append("无可核对的干净提交")
    if report.get("模型") != "deepseek-flash" or type(typing) is not bool:
        problems.append("模型或输入条件不符")
    if report.get("已退出") is not True or "中止" in report or "退出异常" in report:
        problems.append("批次中止或未退出")
    totals, durations = Counter(), []
    start = report.get("面板启动")
    _reason(problems, "面板启动", _monitor, start, typing is True, True)
    if not any(reason.startswith("面板启动") for reason in problems):
        _stats(totals, "启动", start)
    rows = report.get("任务")
    if type(rows) is not list or any(type(row) is not dict or type(row.get("编号")) is not str for row in rows):
        problems.append("任务列表缺失或编号类型错误")
        rows = []
    ids = [r["编号"] for r in rows]
    if report.get("计划") != list(cases) or ids != list(cases):
        problems.append(f"计划与执行须按库顺序完整覆盖 {len(cases)} 项且各出现一次")
    for key, task in cases.items():
        issues = checks[key] = []
        if wrong_protocol:
            issues.append("调用协议版本不符")
        if ids.count(key) != 1:
            issues.append("任务重复或缺失")
            continue
        row = rows[ids.index(key)]
        if any(row.get(k) is not True for k in ("通过", "业务核对", "模型规划", "复核")):
            issues.append("缺少在线通过证据或原判定失败")
        if any(k in row for k in ("执行异常", "退出异常", "中止", "焦点去向")):
            issues.append("存在运行异常或干扰")
        _reason(issues, "开窗", _monitor, row.get("启动"), typing is True, True)
        _reason(issues, "执行", _monitor, row, typing is True, False)
        counts = _reason(issues, "模型", _calls, row, task["case"].get("pause") if task else None,
                         (task is None) if versioned else None)
        _reason(issues, "业务", _business, row, task)
        if not issues:
            totals.update(counts)
            _stats(totals, "启动", row["启动"])
            _stats(totals, "执行", row)
            totals["交叠字符"] += row["交叠字符"]
            durations.append(row["耗时毫秒"])
    passed = sum(not reasons for reasons in checks.values())
    if durations:
        totals.update({"中位毫秒": median(durations), "最长毫秒": max(durations)})
    return {"合格": not problems and passed == len(cases), "问题": problems, "构建": build if complete_build else None,
            "并发": typing if type(typing) is bool else None, "通过": passed, "统计": dict(totals), "逐项": checks}


def compare(idle, typing):
    """不准拼轮。两个完整批次须有相同的干净提交和正确的两种输入条件。"""
    left, right = review(idle), review(typing)
    problems = []
    if left["并发"] is not False or right["并发"] is not True:
        problems.append("必须先空闲轮，再并发轮")
    if not left["构建"] or left["构建"] != right["构建"]:
        problems.append("两轮提交不一致或无法核实")
    if isinstance(idle, dict) and isinstance(typing, dict) and idle.get("调用协议") != typing.get("调用协议"):
        problems.append("两轮调用协议不一致")
    return {"合格": bool(left["合格"] and right["合格"] and not problems), "问题": problems,
            "空闲": left, "并发": right}


def main(argv=None):
    """单轮或双轮复核。成功返回 0，证据不合格返回 1，无法读取返回 2。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", help="单轮编号或空闲轮编号")
    parser.add_argument("second", nargs="?", help="并发轮编号")
    parser.add_argument("--details", action="store_true", help="同时显示通过项，默认只列未通过原因")
    args = parser.parse_args(argv)
    try:
        first = load(args.first)
        result = compare(first, load(args.second)) if args.second else review(first)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("无法读取完整的实测记录或用例库，请检查编号、版本、编码及重复字段。")
        return 2
    for batch in (result["空闲"], result["并发"]) if args.second else (result,):
        if not args.details:
            batch["逐项"] = {k: errors for k, errors in batch["逐项"].items() if errors}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["合格"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
