"""只读复核 TASK-003 日常面板完整轮次，不操作桌面、不访问在线服务。"""

import argparse
from collections import Counter
import json
import re
from statistics import median

from tests.session.flows import daily_review as base, panel_rules as visual
from tests.session.flows.daily_review import _check, _number


_TRANSFER = visual.HANDOFF
_OPS = {
    "PIX-02": ["选中红色圆形"],
    "PIX-03": ["选中绿色三角形", "选中蓝色正方形", "选中红色圆形"],
    "PIX-04": ["将蓝色正方形向下拖动100像素"],
    "PIX-05": ["选中最右红色圆形"],
    "RACE-03": ["选中蓝色正方形"],
    "PRO-01": ["在 3D 游标处创建圆柱体，半径 1，高 2，32 边"],
    "PRO-02": ["将选中立方体绕过自身原点的世界 Z 轴旋转 45 度"],
}


def load(run_id):
    """只接受本项目专用证据目录下的一个完整轮次，拒绝重定向与同名键。"""
    _check(type(run_id) is str and re.fullmatch(r"[a-f0-9]{32}", run_id), "轮次编号无效")
    path = base._ROOT / "build/visual-runs" / run_id / "实测.json"
    _check(path.resolve() == path, "记录路径已重定向")
    return json.loads(path.read_text("utf8"), object_pairs_hook=base._unique)


def _execution(key, row, typing):
    """只有约定的参照窗与画布间交接允许恰好一次失焦，其他干扰一律保留。"""
    if key in _TRANSFER:
        transfer = row["交接"]
        _check(row["历史接管"] is True and transfer["目标已切回"] is True
               and row["干扰"]["前台被抢"] is True, "缺少接管历史或切回证据")
        _number(transfer, "毫秒", 1)
        for name in ("失焦", "失活"):
            _number(row, name, 1, 1)
            _number(transfer, name, 1, 1)
        row = dict(row, 失焦=0, 失活=0, 干扰=dict(row["干扰"], 前台被抢=False))
    else:
        _check("交接" not in row and "历史接管" not in row, "非预期交接")
    base._monitor(row, typing, False)


def _model(key, row):
    """对照提交、实际步骤、补发链和模型决策，干预后不允许任何额外请求。"""
    steps = _number(row, "步数", 0, 16)
    commits = steps + int(key == "RACE-04")
    _number(row, "提交", commits, commits)
    if key == "RACE-04":
        _number(row, "移动段数", 11, 11)
    _number(row, "更正", 0, steps + 1)
    requests = _number(row, "请求", 1)
    elapsed = _number(row, "耗时毫秒", 1)
    conflict = key in visual.CONFLICT
    _check(row["完成"] is (not conflict) and row["操作"] == _OPS.get(key, []), "动作或完成状态不符")
    if conflict:
        _number(row, "干预", requests, requests)
        _check(type(row["执行异常"]) is list and row["执行异常"][0] == "Takeover", "未观察到让出")
    else:
        _check("干预" not in row and "执行异常" not in row, "意外干预或异常")
    calls = row["调用记录"]
    _check(type(calls) is list and len(calls) == requests, "调用记录不完整")
    count = Counter()
    times = 0
    for call in calls:
        times += _number(call, "耗时毫秒")
        length = _number(call, "回复长度", 0, 3000)
        _check(("异常" not in call) if length else call.get("异常") == "TransientProviderError",
               "未收到有效回复或出现未知异常")
        count[call["用途"] if length else "补发"] += 1
    _check(times <= elapsed + requests and visual.check_model(key, row), "模型调用、提交或复核不符")
    return count


def _pixels(data):
    """检查坐标、点击计数和激活次数类型，不允许布尔值冒充 0 或 1。"""
    _number(data, "down")
    _number(data, "activations")
    _check(type(data["selected"]) is str and type(data["selected_center"]) is list
           and all(type(v) is int for v in data["selected_center"]), "选区结构异常")
    for field in ("shapes", "events"):
        _check(type(data[field]) is list and all(
            type(item) is list and len(item) == 3 and type(item[0]) is str
            and type(item[1]) is int and type(item[2]) is int for item in data[field]), "画布字段类型异常")


def _business(key, row):
    """重新核对受测软件给出的独立读数，不依赖驱动原有的成功标志。"""
    readings = row["独立读数"]
    if key != "PIX-01":
        _check(row["回答"] is None, "出现额外回答")
    if key in visual.PRO:
        _check(re.fullmatch(r"5\.\d+\.\d+(?: LTS)?", row["版本"]) and "初态" not in row
               and visual.blender.check(visual.PRO[key], readings), "场景、授权或选区与预期不一致")
        return
    start = row["初态"]
    _pixels(start)
    _pixels(readings)
    for i, (_, x, y) in enumerate(start["shapes"]):
        _check(abs(x - (130 + 230*i)) <= 20 and y == 145, "画布初始布局不符")
    answer = row["回答"] if key == "PIX-01" or key in visual.CONFLICT | visual.DECLINE else []
    _check(visual.check_pixels(key, start, readings, answer), "实际事件、图形、选区或答案不符")


def _events(stats, data, expected=False):
    """原始事件含失败项。只对具备完整交接证据的单项另记一次预期切换。"""
    if type(data) is not dict:
        return
    for field in ("失焦", "失活"):
        val = data.get(field)
        if type(val) is int and val >= 0:
            stats[field] += val
    flags = data.get("干扰")
    for name in sorted(base._FLAGS):
        if type(flags) is dict and flags.get(name) is True:
            stats[name] += int(not (expected and name == "前台被抢"))
    stats["全局输入"] += int(data.get("全局输入") is True)
    stats["预期交接"] += int(expected)


def review(report):
    """只汇总完整复核通过的单项，按原始监测另外累计所有已记录的干扰。"""
    return _review(report, None)


def _review(report, selection):
    """定向核对只能从调用方给出的范围取得分母，不读取报告自称的子集。"""
    keys = [t["id"] for t in visual.plan(["all"])]
    spec = visual.benchmark.library(visual.KEY)
    _check(spec["revision"] == visual.REVISION and len(keys) == 15, "请复查 TASK-003 修订与任务分母")
    if selection is not None:
        keys = base.select(keys, selection)
    problems, checks, totals, durations = [], {}, Counter(), []
    events = Counter(dict.fromkeys(["失焦", "失活", "预期交接", "全局输入", *sorted(base._FLAGS)], 0))
    if type(report) is not dict:
        report = {}
    build, typing = report.get("构建"), report.get("并发")
    if type(build) is not str or not base._BUILD.fullmatch(build):
        build = None
        problems.append("缺少干净提交")
    if (report.get("专项") != visual.KEY or report.get("模型") != "deepseek-flash" or type(typing) is not bool
            or report.get("修订") != visual.REVISION):
        problems.append("专项、模型或输入条件不符")
    if report.get("已退出") is not True or "中止" in report or "退出异常" in report:
        problems.append("中止或未退出")
    panel = report.get("面板启动")
    _events(events, panel)
    panel_issues = []
    base._reason(panel_issues, "面板启动", base._monitor, panel, typing is True, True)
    if not panel_issues:
        base._stats(totals, "启动", panel)
    problems.extend(panel_issues)
    rows = report.get("任务")
    if type(rows) is not list or any(type(r) is not dict or type(r.get("编号")) is not str for r in rows):
        problems.append("任务列表无效")
        rows = []
    ids = [r["编号"] for r in rows]
    if report.get("计划") != keys or ids != keys:
        problems.append(f"需按库顺序完整执行 {len(keys)} 项，每项一次")
    for key in keys:
        issues = checks[key] = []
        if ids.count(key) != 1:
            issues.append("任务缺失或重复")
            continue
        row = rows[ids.index(key)]
        if any(row.get(name) is not True for name in ("通过", "业务核对", "模型核对", "面板一致")):
            issues.append("原始判定未通过")
        if any(name in row for name in ("退出异常", "中止", "焦点去向")):
            issues.append("任务被中止或退场异常")
        base._reason(issues, "开窗", base._monitor, row.get("启动"), typing is True, True)
        base._reason(issues, "执行", _execution, key, row, typing is True)
        count = base._reason(issues, "模型", _model, key, row)
        base._reason(issues, "业务", _business, key, row)
        if not issues:
            totals.update(count)
            base._stats(totals, "启动", row["启动"])
            base._stats(totals, "执行", row)
            totals.update({k: row[k] for k in ("请求", "提交", "更正", "交叠字符")})
            totals["让出" if key in visual.CONFLICT else "拒绝" if key in visual.DECLINE else "完成"] += 1
            durations.append(row["耗时毫秒"])
    for r in rows:
        _events(events, r.get("启动"))
        _events(events, r, r["编号"] in _TRANSFER and checks.get(r["编号"]) == [])
    passed = sum(not errors for errors in checks.values())
    if durations:
        totals.update({"中位毫秒": median(durations), "最长毫秒": max(durations)})
    totals["补发"] += 0
    totals["字符"] = totals["启动字符"] + totals["执行字符"]
    totals["移动"] = totals["启动移动"] + totals["执行移动"]
    totals["采样"] = totals["启动采样"] + totals["执行采样"]
    return {"合格": not problems and passed == len(keys), "问题": problems, "构建": build,
            "并发": typing if type(typing) is bool else None, "通过": passed, "统计": dict(totals),
            "原始事件": dict(events), "逐项": checks}


def compare(idle, typing):
    """两轮按同一干净提交独立复核。缺项不得由其它轮次补齐。"""
    a, b = review(idle), review(typing)
    errors = []
    if a["并发"] is not False or b["并发"] is not True:
        errors.append("须依次提供空闲与并发轮次")
    if not a["构建"] or a["构建"] != b["构建"]:
        errors.append("两轮受测提交不同或未知")
    return {"合格": bool(a["合格"] and b["合格"] and not errors), "问题": errors, "空闲": a, "并发": b}


def main(argv=None):
    """仅报告汇总与固定任务的复核结论，返回 0 合格、1 不合格、2 输入无效。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", help="单轮或空闲轮编号")
    parser.add_argument("second", nargs="?", help="并发轮编号")
    parser.add_argument("--details", action="store_true", help="同时列出通过项")
    args = parser.parse_args(argv)
    try:
        left = load(args.first)
        result = compare(left, load(args.second)) if args.second else review(left)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("无法核对证据文件或任务库，请检查轮次、修订、编码与字段。")
        return 2
    for batch in (result["空闲"], result["并发"]) if args.second else (result,):
        if not args.details:
            batch["逐项"] = {key: issues for key, issues in batch["逐项"].items() if issues}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["合格"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
