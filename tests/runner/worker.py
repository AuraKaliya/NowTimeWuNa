"""独立测试进程。授权只来自本次调用，外部流程使用受限的固定入口。"""

import json
import os
import sys

from .catalog import ROOT, OPT_IN
from .snapshot import snapshot


class _FailureLocations:
    """仅收集测试方法的异常类型与最后一个工程行号，不保存断言原文。"""

    def __init__(self):
        self.items = {}

    def __call__(self, test, error):
        """跳过第三方帧，避免把设备路径和用户数据写入测试证据。"""
        import traceback
        from pathlib import Path
        location = ""
        for f in traceback.extract_tb(error[2]):
            path = Path(f.filename)
            if path.is_relative_to(ROOT) and path.relative_to(ROOT).parts[0] in {"tests", "nowtime"}:
                location = f"{path.relative_to(ROOT).as_posix()}:{f.lineno}"
        self.items[test.id()] = [error[0].__name__, location]


def verify(batch, ref, token):
    """只重读外部原件，使用事前确定的范围重算每项判据。"""
    if batch["kind"] in ("daily", "visual"):
        from tests.session.flows.panel_batch import review_batch
    else:
        from .external import review_batch
    return review_batch(batch["kind"], batch["ids"], batch["typing"], token, ref)


def _offline(batch):
    """只交给 unittest 已登记、明确分层且不需要外部资源的方法。"""
    from .execute import run
    from .features import inventory

    checks = inventory()
    ids = batch["ids"]
    if any(key.startswith(OPT_IN) or checks[key]["level"] != batch["level"] or
           checks[key]["resources"] for key in ids):
        raise ValueError("离线范围越界")
    # 通过 runner 自带的精确发现校验。对异常和跳过仅保留方法身份、分类。
    locations = _FailureLocations()
    code, rows = run(dict(category="all", case={"id": "selection"}, scope="Offline",
                          targets=ids, blocked=[]), on_failure=locations)
    passed = [key for key, state, *_ in rows if state == "passed"]
    blocked = [key for key, state, *_ in rows if state == "blocked"]
    if code == 3 or len({r[0] for r in rows}) != len(rows):
        raise ValueError("工程检查发现异常")
    return dict(ok=code == 0, passed=passed, requests=0, blocked=code == 2,
                locations=locations.items, unavailable=blocked, errors=[r[0] for r in rows if r[1] == "failed" and r[0] in ids])


def perform(batch, token, grants, budget):
    """按真实入口复算所需资源，防止未声明的高层行为被自动启用。"""
    kind, ids, mode = batch["kind"], batch["ids"], batch["typing"]
    if kind == "offline":
        return _offline(batch)
    from . import external
    panel = kind in ("daily", "visual")
    needs = {"desktop", "online", "apps"} if panel else set().union(*(external.resources(i) for i in ids))
    if not needs.issubset(grants) or ("online" in needs and budget < 1):
        raise ValueError("运行条件与授权不符")
    if "desktop" in needs:
        os.environ.pop("QT_QPA_PLATFORM", None)
    if panel:
        from tests.session.flows.panel_batch import run_batch
        ref = run_batch(kind, ids, mode, budget, token)
    else:
        ref = external.run_batch(kind, ids, mode, token)
    return dict(verify(batch, ref, token), ref=ref)


def main():
    """只使用标准输入传递本次计划，输出保留给统一报告的脱敏记录。"""
    request = json.load(sys.stdin)
    batch = request["batch"]
    if batch["missing"] or request["source"] != snapshot():
        raise ValueError("执行前版本或运行条件不符")
    temp = ROOT / "build" / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(temp)
    from .external import Unavailable
    try:
        result = perform(batch, request["token"], request["grants"], request["budget"])
    except Unavailable as exc:
        result = dict(ok=False, passed=[], blocked=True, requests=0, preflight=True, reason=str(exc))
    except RuntimeError as exc:
        if batch["kind"] == "offline":
            raise
        result = dict(ok=False, passed=[], blocked=True, requests=0, interrupted=True,
                      reason=f"{type(exc).__name__}，实测中断或退出未确认，请复查目标和请求记录")
    print("\nNOWTIME_TEST " + json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
