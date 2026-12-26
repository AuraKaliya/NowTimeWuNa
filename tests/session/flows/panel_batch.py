"""按已冻结的工程计划运行真实面板子集。离线复核不加载应用、桌面或服务驱动。"""

from hashlib import sha256
import json
import os
import re
from threading import Lock
from uuid import uuid4

from tests.session.flows import daily_review, visual_review, panel_rules
from tests.session.flows.daily_review import _check, _number


def _scope(kind, ids, typing, token):
    """计划在执行前由工程运行器指定。禁止以报告中的成功任务反推分母。"""
    _check(kind in ("daily", "visual") and type(typing) is bool, "面板入口或输入方式无效")
    _check(type(token) is str and re.fullmatch("[0-9a-f]{64}", token), "计划指纹无效")
    if kind == "visual":
        keys = [t["id"] for t in panel_rules.plan(["all"])]
        sources = ["tests/actions/cases/TASK-003/case.json", "tests/actions/cases/TASK-001/case.json"]
    else:
        keys = list(daily_review.library())
        sources = ["tests/actions/cases/TASK-002/case.json", "tests/session/fixtures/面板探索.json"]
    selected = daily_review.select(keys, ids)
    digest = sha256()
    for path in sources:
        digest.update(sha256((daily_review._ROOT / path).read_bytes()).digest())
    return selected, digest.hexdigest()


class _Budget:
    """同一批次按实际请求尝试计数，所有任务、补发和只读复核共享上限。"""

    def __init__(self, ceiling, token, digest):
        """为受测原件分配独立的轮次编号。"""
        _check(type(ceiling) is int and ceiling > 0, "面板实测需要正整数请求上限")
        self.ref = uuid4().hex
        self.lock = Lock()
        self.ceiling = ceiling
        self.token = token
        self.digest = digest
        self.used = 0
        self.blocked = False

    def attach(self, report):
        """在开窗前绑定原始计划，便于异常退出后核对调用量。"""
        self.report = report
        report.update(计划指纹=self.token, 轮次=self.ref, 库摘要=self.digest, 请求上限=self.ceiling,
                      累计请求=0, 预算受阻=False)

    def available(self):
        """不足以再发一次请求时不打开下一个目标。"""
        if self.used >= self.ceiling:
            self.blocked = self.report["预算受阻"] = True
            return False
        return True

    def reserve(self):
        """在线程实际交给真实服务前检查和占用一次，失败或未读回响应仍算一次。"""
        with self.lock:
            if not self.available():
                raise RuntimeError("面板请求数达到本批上限")
            self.used += 1
            self.report["累计请求"] = self.used
            row = self.report["任务"][-1]
            row["请求"] = row.get("请求", 0) + 1


def run_batch(kind, ids, typing, budget, token):
    """仅供确认在线、桌面和应用授权后的独立进程调用，返回本批原始证据编号。"""
    if not __debug__:
        raise RuntimeError("面板测试不能使用优化模式")
    selected, digest = _scope(kind, ids, typing, token)
    meter = _Budget(budget, token, digest)
    from tests.session.flows import daily, visual

    if not daily_review._BUILD.fullmatch(daily.live_tasks.build_id()):
        raise RuntimeError("面板实测需要干净的工程提交")
    driver = visual if kind == "visual" else daily
    tasks = driver.plan(selected)
    _check([t["id"] for t in tasks] == selected, "执行计划和库序不一致")
    daily.TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(daily.TMP)
    try:
        daily.run(tasks, typing, suite=visual if kind == "visual" else None, meter=meter)
    except Exception as exc:
        # 准备条件不足时没有已执行任务。发令后的退出异常由原件判定，不能吞掉已计量的请求。
        if not hasattr(meter, "report"):
            raise RuntimeError("无法准备专用面板或在线服务") from exc
        if not (daily.ROOT / "build" / (kind + "-runs") / meter.ref / "实测.json").is_file():
            raise
    return meter.ref


def review_batch(kind, ids, typing, token, ref):
    """按执行前范围复核原件。执行中断仍保留已通过项目及全部调用量，缺项不计通过。"""
    selected, digest = _scope(kind, ids, typing, token)
    _check(type(ref) is str and re.fullmatch("[0-9a-f]{32}", ref), "轮次编号无效")
    reviewer = visual_review if kind == "visual" else daily_review
    report = reviewer.load(ref)
    _check(type(report) is dict and report.get("计划指纹") == token and report.get("轮次") == ref
           and report.get("库摘要") == digest and report.get("计划") == selected
           and report.get("并发") is typing and (kind == "visual") == ("专项" in report),
           "报告与工程计划、用例修订或输入方式不符")
    limit = _number(report, "请求上限", 1)
    requests = _number(report, "累计请求", 0, limit)
    rows = report.get("任务")
    _check(type(rows) is list and all(type(row) is dict for row in rows)
           and [row.get("编号") for row in rows] == selected[:len(rows)], "执行项目与冻结范围不符")
    _check(sum(_number(r, "请求") for r in rows) == requests, "报告调用量与实际明细不符")
    _check(type(report.get("预算受阻")) is bool and (not report["预算受阻"] or limit == requests),
           "预算状态异常")
    detail = reviewer._review(report, selected)
    blocked = (report["预算受阻"] or "中止" in report or "退出异常" in report
               or report.get("已退出") is not True)
    passed = [key for key in selected if not detail["逐项"][key]]
    # 允许预算不足时保留已核对的前缀。构建、面板启动或退出不合格时整批均无通过证据。
    startup = []
    daily_review._reason(startup, "面板启动", daily_review._monitor, report.get("面板启动"), typing, True)
    if (startup or "中止" in report or not detail["构建"] or report.get("模型") != "deepseek-flash"
            or report.get("已退出") is not True or "退出异常" in report
            or kind == "visual" and (report["专项"] != panel_rules.KEY
                                     or report.get("修订") != panel_rules.REVISION)):
        passed = []
    canonical = json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True)
    stats = dict(detail["统计"], 构建=detail["构建"], 请求上限=limit, 原件摘要=sha256(canonical.encode()).hexdigest())
    if "面板释放毫秒" in report:
        stats["面板释放毫秒"] = _number(report, "面板释放毫秒")
    for field in ("目标释放毫秒", "核对耗时毫秒"):
        stats[field] = sum(_number(row, field) for row in rows if field in row)
    if "原始事件" in detail:
        stats["原始事件"] = detail["原始事件"]
    else:
        samples = [report.get("面板启动")] + [p for row in rows for p in (row.get("启动"), row)]
        stats["原始事件"] = {key: sum(1 for item in samples if isinstance(item, dict)
                                      and isinstance(item.get("干扰"), dict) and item["干扰"].get(key) is True)
                             for key in sorted(daily_review._FLAGS)}
    issues = {k: "、".join(v) for k, v in detail["逐项"].items() if v}
    return dict(passed=passed, ok=detail["合格"] and not blocked, requests=requests, blocked=blocked,
                stats=stats, unavailable=selected[len(rows):], issues=issues)
