"""保存事前计划和每次尝试。只按确定的分母判定，不用执行结果反推计划。"""

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
import subprocess
import sys
import time
from uuid import uuid4

from .catalog import ROOT
from .snapshot import digest, snapshot
from .worker import verify

STORE = ROOT / "build" / "regression-runs"


def _write(path, value):
    """独立尝试写入一次，半途退出时保留已生成的记录。"""
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)


def _read(path):
    """读取计划或执行记录。"""
    return json.loads(path.read_text(encoding="utf8"))


@contextmanager
def exclusive(enabled):
    """共享桌面、设备与真实进程按工作树串行运行。进程退出会释放系统锁。"""
    if not enabled:
        yield True
        return
    import msvcrt
    with (STORE / "external.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
        else:
            try:
                yield True
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def invoke(batch, token, plan, budget):
    """单独解释器隔离发现、环境开关及 Qt 生命周期。只接收最后一行结构化记录。"""
    payload = dict(batch=batch, token=token, grants=plan["grants"], source=plan["source"], budget=budget)
    proc = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", "tests.runner.worker"],
                          cwd=ROOT, input=json.dumps(payload).encode(), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL)
    if proc.returncode or not proc.stdout.rstrip().split(b"\n")[-1].startswith(b"NOWTIME_TEST "):
        raise ValueError("执行器异常退出")
    return json.loads(proc.stdout.rstrip().split(b"\n")[-1][len(b"NOWTIME_TEST "):])


def _gate(batch, budget, halted, locked):
    """没有授权和预算时连启动都不允许。实测中断后不启动后续真实任务。"""
    if batch["missing"]:
        return "缺少 " + ", ".join(batch["missing"])
    if batch["level"] >= 3:
        if not locked:
            return "实测资源正在使用"
        if halted:
            return "先复查前序失败或中止"
        if "online" in batch["resources"] and budget < 1:
            return "请求预算已用尽"
    return ""


def _validate(batch, row, budget, source):
    """检查通过身份、真实请求计数及终态一致性。任何越界或漏项都不能判合格。"""
    ids, passed, used = batch["ids"], row["passed"], row["requests"]
    if (type(row["ok"]) is not bool or type(row["blocked"]) is not bool or
            type(used) is not int or not 0 <= used <= (budget if "online" in batch["resources"] else 0) or
            type(passed) is not list or len(passed) != len(set(passed)) or not set(passed) <= set(ids)):
        raise ValueError("执行范围或请求数和计划不符")
    not_run = row.get("unavailable", [])
    if (not isinstance(not_run, list) or not set(not_run) <= set(ids) - set(passed)
            or len(not_run) != len(set(not_run))):
        raise ValueError("未执行项与计划不符")
    if row.get("ref") and batch["kind"] in ("visual", "daily", "local"):
        stats = row["stats"]
        actual = stats["构建"]
        dirty = " + 本地改动" if source["dirty"] else ""
        if (not isinstance(actual, str) or not actual.endswith(dirty) or
                not actual.startswith(source["version"] + " ")):
            raise ValueError("实测版本与计划不符")
        commit = actual.removesuffix(dirty).split(" ", 1)[1]
        if not 12 <= len(commit) <= 40 or not source["commit"].startswith(commit):
            raise ValueError("实测提交与计划不符")
        if batch["kind"] != "local" and (dirty or type(stats.get("请求上限")) is not int
                                          or stats["请求上限"] != budget):
            raise ValueError("面板请求上限或受测状态与本批不符")
    if row["ok"] and (row["blocked"] or set(passed) != set(ids) or row.get("invalid")):
        raise ValueError("通过证据不完整")
    if batch["kind"] != "offline" and not row.get("ref") and (passed or used or row["ok"]):
        raise ValueError("缺少实测记录")


def attempts(plan):
    """同一轮的空闲和并发条件分别执行。不同轮次不相互补分。"""
    for number in range(1, plan["repeat"] + 1):
        for batch in plan["batches"]:
            yield number, batch


def _summarize(plan, records):
    """分开报告测试方法与实际场景、首次通过以及重复条件下的一致性。"""
    counts, trials = Counter(), defaultdict(list)
    conditions, outcomes, events = defaultdict(Counter), defaultdict(Counter), Counter()
    uncertain = False
    calls = code = 0
    for (number, batch), row in zip(attempts(plan), records, strict=True):
        _validate(batch, row, plan["budget"] - calls, plan["source"])
        calls += row["requests"]
        uncertain |= bool(row.get("invalid") or row.get("interrupted"))
        mode = batch["kind"] + ("-typing" if batch["typing"] else "-idle")
        stats = row.get("stats", {})
        events.update(stats.get("原始事件", stats.get("干扰", {})))
        done = set(row["passed"])
        blocked = set(row.get("unavailable", []))
        kind = batch["kind"]
        for key in batch["ids"]:
            ok = key in done
            trials[kind, key, batch["typing"]].append(ok)
            status = "passed" if ok else "blocked" if row["blocked"] or key in blocked else "failed"
            counts[status] += 1
            conditions[mode][status] += 1
            if ok and key in plan.get("links", {}):
                outcomes[mode][plan["links"][key]["expect"]] += 1
        if not row["ok"]:
            if row.get("invalid"):
                code = 3
            elif code != 3 and not row["blocked"]:
                code = 1
            elif not code:
                code = 2
    stability = {}
    for kind in sorted({t[0] for t in trials}):
        values = [v for k, v in trials.items() if k[0] == kind]
        stability[kind] = dict(total=len(values), first=sum(v[0] for v in values),
                               consistent=sum(all(v) for v in values))
    summary = dict(exit=code, counts=dict(counts), requests=calls, stability=stability)
    if plan.get("version", 2) >= 2:
        paired = {(kind, key) for kind, key, mode in trials if mode and (kind, key, False) in trials}
        pairs = sum(all(trials[k, key, False]) and all(trials[k, key, True]) for k, key in paired)
        evidence = {}
        for key, task in plan.get("links", {}).items():
            methods = [trials.get(("offline", name, False)) for name in task["checks"]]
            evidence[key] = "未全选" if not all(methods) else "齐全" if all(map(all, methods)) else "未通过"
        summary.update(conditions=dict(conditions), outcomes=dict(outcomes), events=dict(events),
                       paired={"total": len(paired), "consistent": pairs}, offline_evidence=evidence,
                       unknown_requests=uncertain)
    return summary


def execute(plan):
    """执行前保存计划，逐批保存原始结论，所有结果与本次计划及序号关联。"""
    key = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:12]
    folder = STORE / key
    folder.mkdir(parents=True)
    plan = dict(plan, id=key)
    fingerprint = digest(plan)
    _write(folder / "plan.json", plan)
    records = []
    remaining, halted = plan["budget"], False
    real = any(b["level"] >= 3 and not b["missing"] for b in plan["batches"])
    with exclusive(real) as locked:
        for idx, (number, batch) in enumerate(attempts(plan)):
            token = digest([fingerprint, idx])
            reason = _gate(batch, remaining, halted, locked)
            start = time.monotonic()
            if reason:
                row = dict(ok=False, blocked=True, requests=0, passed=[], reason=reason)
            else:
                try:
                    row = invoke(batch, token, plan, remaining)
                    _validate(batch, row, remaining, plan["source"])
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    row = dict(ok=False, blocked=False, invalid=True, requests=0, passed=[],
                               reason=f"执行异常 {type(exc).__name__}，请核查本批原件与调用量")
            remaining -= row["requests"]
            if not row["ok"] and not reason and not row.get("preflight"):
                halted = True
            row.update(token=token, attempt=number, elapsed=round(time.monotonic() - start, 3))
            records.append(row)
            _write(folder / f"{idx:04}.json", row)
    summary = _summarize(plan, records)
    summary["changed"] = snapshot() != plan["source"]
    if summary["changed"]:
        summary["exit"] = 3
    report = dict(id=key, plan=fingerprint, results=list(map(digest, records)), summary=summary)
    _write(folder / "result.json", report)
    (folder / "result.sha256").write_text(digest(report), encoding="ascii")
    return plan, records, summary


def review(key):
    """复查冻结范围、所有尝试及摘要。原代码一致时同时复核外部原件。"""
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", key):
        raise ValueError("运行编号无效")
    folder = STORE / key
    plan = _read(folder / "plan.json")
    report = _read(folder / "result.json")
    if (digest(report) != (folder / "result.sha256").read_text("ascii") or
            plan["id"] != key or report["id"] != key or digest(plan) != report["plan"] or
            len(report["results"]) != len(plan["batches"]) * plan["repeat"]):
        raise ValueError("计划、结果或运行身份已变化")
    current = snapshot() == plan["source"]
    records = []
    for idx, (number, batch) in enumerate(attempts(plan)):
        row = _read(folder / f"{idx:04}.json")
        token = digest([report["plan"], idx])
        if digest(row) != report["results"][idx] or row["token"] != token or row["attempt"] != number:
            raise ValueError("尝试记录与计划不一致")
        if current and row.get("ref"):
            detail = verify(batch, row["ref"], token)
            if any(digest(value) != digest(row.get(name)) for name, value in detail.items()):
                raise ValueError("外部证据复核与登记结论不一致")
        records.append(row)
    summary = _summarize(plan, records)
    if report["summary"]["changed"]:
        summary["exit"] = 3
    if any(value != report["summary"][k] for k, value in summary.items()):
        raise ValueError("汇总与逐项记录不符")
    return plan, records, dict(report["summary"], historical=not current)


def retry_targets(key):
    """从已校验记录中取失败与未完成项。排除已通过项，不继承原授权。"""
    plan, rows, _ = review(key)
    batches, withheld = [], set()
    # 一旦实测发生接管或已启动失败，后续因停批而未执行的同一项也不得自动重放。
    pairs = list(zip(attempts(plan), rows, strict=True))
    protect = plan.get("version", 1) < 2 or any(
        batch["level"] >= 3 and not row["ok"] and (
            batch.get("requires_selection") or row.get("invalid") or row.get("interrupted") or row.get("ref"))
        for (_, batch), row in pairs)
    for (_, batch), row in pairs:
        if not row["ok"]:
            if batch["level"] >= 3 and protect:
                withheld.update(batch["ids"])
                continue
            ids = [k for k in batch["ids"] if k not in row["passed"]]
            if ids:
                batches.append(dict(batch, ids=ids))
    if not batches:
        if withheld:
            raise ValueError("实测范围扩大、曾启动或状态未明。先核对终态和退出，再按任务重新规划")
        raise ValueError("该轮没有待复测项")
    return dict(id=key, batches=batches, withheld=sorted(withheld))
