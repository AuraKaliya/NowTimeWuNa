"""工程计划、运行及只读复查入口。"""

import argparse
import hashlib
import json
import re
import sys
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .catalog import CATEGORIES, ROOT, SCOPES, plan


def show(record, detail):
    """从记录展示范围、未通过的检查和实际退出码。"""
    print(record["id"], record["scope"], record["category"], "exit", record["exit"])
    print(dict(Counter(row[1] for row in record["results"])))
    if detail:
        for row in record["results"]:
            if row[1] != "passed":
                print(*row)
        for reason in record["blocked"]:
            print(reason)
    return record["exit"]


def review(folder, run_id):
    """按运行编号读取记录及摘要，不导入用例或修改原文件。"""
    if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{12}", run_id):
        raise ValueError("运行编号无效")
    path = folder / run_id
    raw = (path / "result.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != (path / "result.sha256").read_text("ascii").strip():
        raise ValueError("结果记录与保存时不一致")
    record = json.loads(raw)
    if record["id"] != run_id:
        raise ValueError("记录编号不一致")
    return show(record, True)


def main():
    """预览不写盘，执行保留独立计划与脱敏判定，审查复用已有结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", choices=CATEGORIES)
    parser.add_argument("--case")
    parser.add_argument("--scope", choices=SCOPES, default="Offline")
    parser.add_argument("--review")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "build/test-runs")
    args = parser.parse_args()
    if args.review:
        return review(args.output, args.review)
    request = plan(args.category, args.scope, args.case)
    if args.plan_only:
        print(json.dumps(request, ensure_ascii=False, indent=2))
        return 0
    if not __debug__:
        raise ValueError("不允许在优化模式下执行测试")
    from .execute import run

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = stamp + "-" + uuid.uuid4().hex[:12]
    path = args.output / key
    path.mkdir(parents=True, exist_ok=False)
    (path / "plan.json").write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Run", key, flush=True)
    started = time.monotonic()
    try:
        code, results = run(request)
    except KeyboardInterrupt:
        code, results = 2, []
        request["blocked"].append("执行中断，检查退出和资源状态")
    except Exception as exc:
        code, results = 3, []
        request["blocked"].append(type(exc).__name__)
        print(exc, file=sys.stderr)
    record = dict(id=key, scope=args.scope, category=request["category"], case=args.case,
                  python=sys.version.split()[0], elapsed=round(time.monotonic() - started, 3),
                  results=results, blocked=request["blocked"], exit=code)
    raw = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
    (path / "result.json").write_bytes(raw)
    (path / "result.sha256").write_text(hashlib.sha256(raw).hexdigest() + "\n", encoding="ascii")
    return show(record, bool(code))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, SyntaxError, TypeError, ValueError) as error:
        print(f"工程检查无法完成 {error}", file=sys.stderr)
        sys.exit(3)
