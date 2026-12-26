"""把功能、任务、方法和 Git 差异合并为可解释的分层计划。只读取声明，不执行目标。"""

from collections import defaultdict
from dataclasses import dataclass
import json
import sys

from . import catalog, features, snapshot
from .external import resources


class NoChange(ValueError):
    """基线到工作区没有差异，不能宣称通过任何测试。"""


@dataclass(frozen=True)
class Selection:
    """选择范围、运行条件和授权相互独立。授予资源不会扩大选择范围。"""

    features: tuple = ()
    tasks: tuple = ()
    cases: tuple = ()
    methods: tuple = ()
    full: bool = False
    base: str = ""
    levels: tuple = (1, 2)
    inputs: tuple = (False,)
    repeat: int = 1
    grants: tuple = ()
    budget: int = 0


def registry():
    """静态校验全部库，保留用户入口的固定顺序。DISC 与 TASK-002 共用面板。"""
    model = catalog.cases()
    extra = json.loads((catalog.TESTS / "session/fixtures/面板探索.json").read_text("utf-8-sig"))
    from tests.actions import benchmark
    for library in benchmark.LIBRARIES:
        benchmark.library(library)
    from tests.session.flows import daily_review, panel_rules
    daily_review.library()
    panel_rules.plan(["all"])
    checks = features.inventory()
    known = {m for group in catalog.methods(None).values() for m in group}
    if set(checks) != known:
        raise ValueError("分层方法与工程清单不符")
    for key, case in model.items():
        if type(case["revision"]) is not int or case["revision"] < 1:
            raise ValueError(f"无效修订 {key}")
        if case["scope"] == "Offline" and any(
                m not in checks or checks[m]["level"] > 2 or m.startswith(catalog.OPT_IN)
                for m in case["targets"]):
            raise ValueError(f"离线用例引用无效或越界 {key}")
    tasks = {}
    for suite, kind in [("TASK-001", "local"), ("DISC", "daily"),
                        ("TASK-002", "daily"), ("TASK-003", "visual")]:
        source = extra if suite == "DISC" else model[suite]
        for t in source["tasks"]:
            if not t["id"] or t["id"] in tasks or not t["instruction"]:
                raise ValueError("任务编号重复或缺少原话")
            if suite != "DISC" and not t["checks"]:
                raise ValueError("任务缺少离线关联")
            refs = extra["checks"][t["id"]] if suite == "DISC" else t["checks"]
            if not refs or any(k not in checks or checks[k]["level"] > 2 for k in refs):
                raise ValueError("面板或任务的离线方法越界")
            tasks[t["id"]] = (kind, suite, refs)
    return model, checks, tasks, extra


def _check_selection(query):
    """显式的错误选择不能被其他有效选择掩盖。"""
    if not 1 <= query.repeat <= 100 or query.budget < 0:
        raise ValueError("重复次数应在 1 到 100 之间，预算不能为负")
    for seq in (query.features, query.tasks, query.cases, query.methods, query.levels):
        if len(seq) != len(set(seq)) or any(not item for item in seq):
            raise ValueError("选择项为空或重复")
    if query.full and any((query.features, query.cases, query.tasks, query.methods, query.base)):
        raise ValueError("完整回归不接受额外范围限制")
    if not set(query.levels) <= {1, 2, 3, 4} or query.inputs not in ((False,), (True,), (False, True)):
        raise ValueError("测试层次或输入条件无效")


def build(query, retry=None):
    """对显式选择和影响分析取并集。先去重，后按层、资源与入口拆开。"""
    _check_selection(query)
    source = snapshot.snapshot()
    base, paths = snapshot.changes(query.base) if query.base else ("", [])
    if query.base and not paths and not any((query.features, query.tasks, query.cases, query.methods)):
        raise NoChange("当前基线无改动，未生成测试项")
    model, checks, tasks, extra = registry()
    picked = features.resolve(list(query.features), paths)
    reasons = defaultdict(list)
    for key, why in picked["methods"].items():
        reasons[key].extend(why)
    notes = list(picked["warnings"])
    cases = set(query.cases) | set(picked["cases"])
    selected = set(query.tasks) | set(picked["tasks"])
    for key in query.methods:
        reasons[key].append("指定方法")
    if query.full:
        for key in checks:
            reasons[key].append("完整工程")
        cases.update(model)
        selected.update(tasks)
    for key in sorted(cases):
        if key not in model:
            raise ValueError(f"未知用例 {key}")
        spec = model[key]
        if "tasks" in spec:
            selected.update(t["id"] for t in spec["tasks"])
        elif spec["scope"] == "Offline":
            for m in spec["targets"]:
                reasons[m].append(key)
    if selected - tasks.keys():
        raise ValueError(f"未知任务 {sorted(selected - tasks.keys())}")
    related = set(selected)
    if selected & {"RACE-04", "PIX-04"}:
        related.update(("RACE-04", "PIX-04"))
    for key in sorted(related):
        for m in tasks[key][2]:
            reasons[m].append(key if key in selected else f"关联拖动判据 {key}")
    if set(reasons) - checks.keys():
        raise ValueError(f"方法未登记 {sorted(set(reasons) - checks.keys())}")
    if not (paths or reasons or selected or cases):
        raise ValueError("没有选择目标或没有检测到改动。请指定功能、任务、基线或完整回归")
    # 对资源受限的方法单列条件，不得通过直接点名绕开原有专项开关。
    live = {k for k in cases if model[k]["scope"] != "Offline"}
    linked = {m: k for k, c in model.items() if c["scope"] != "Offline" for m in c["targets"]}
    unmapped = []
    for key in sorted(reasons):
        if checks[key]["level"] == 3:
            if key in linked:
                live.add(linked[key])
            else:
                unmapped.append(key)
    # 跨卷夹具要求调用方指定另一卷的临时目录，统一入口固定在项目构建区，不能证明跨卷。
    cross = sorted(m for m in reasons if "cross-volume" in checks[m]["resources"])
    if cross:
        notes.append("跨卷移动须用另一卷的获准临时目录，单独运行 RunApps.ps1 -Case MOVE-001")
    if set(query.methods).intersection(cross) or "MOVE-001" in query.cases:
        raise ValueError("跨卷检查请在临时目录位于另一卷时单独使用 RunApps.ps1 -Case MOVE-001")
    if set(query.methods).intersection(unmapped):
        raise ValueError("此项须按专项指引使用独立入口，不能作为普通方法执行")
    if unmapped:
        notes.append(f"{len(unmapped)} 个交互方法另走专项入口，不计入本次可调度范围")
    groups = []
    outside = []
    grants = set(query.grants)

    def add(level, kind, ids, needs=(), typing=False):
        """保留选测边界，条件不足的项仍进入所选层的分母。"""
        if not ids:
            return
        batch = dict(kind=kind, level=level, ids=ids, resources=sorted(needs), typing=typing)
        if level not in query.levels:
            outside.append(batch)
            return
        missing = set(needs) - grants
        if "online" in needs and not query.budget:
            missing.add("budget")
        if level >= 3 and picked["broad"]:
            missing.add("需要按功能、任务或 Full 明确实测范围")
        if level == 4 and source["dirty"]:
            missing.add("clean-tree")
        groups.append(dict(batch, missing=sorted(missing), requires_selection=level >= 3 and picked["broad"]))

    offline = defaultdict(list)
    for m in sorted(reasons):
        info = checks[m]
        if info["level"] in (1, 2) and m not in cross:
            offline[info["level"], tuple(sorted(info["resources"]))].append(m)
    for (level, needs), ids in sorted(offline.items()):
        add(level, "offline", ids, needs)
    for key in sorted(live):
        add(3, "case", [key], resources(key))
    for mode in query.inputs:
        # 让 Win32 单窗任务与需要额外程序的任务分开，避免一个程序缺失挡住独立项目。
        local = defaultdict(list)
        for key, (kind, _, _) in tasks.items():
            if key in selected and kind == "local":
                family = "BLEND" if key == "COOP-05" else key.split("-")[0]
                local[tuple(sorted(resources(key))), family].append(key)
        for (needs, _), ids in local.items():
            add(3, "local", ids, needs, mode)
        for kind in ("daily", "visual"):
            ids = [k for k, (driver, _, _) in tasks.items() if k in selected and driver == kind]
            add(4, kind, ids, ("desktop", "apps", "online"), mode)
    if query.inputs != (False,) and not any(g["typing"] for g in groups):
        raise ValueError("选定层没有可进行持续输入验证的任务")
    if not groups and query.levels and not (paths and not reasons and not selected and not cases):
        raise ValueError("所选层没有可运行项，请检查任务所属入口或层次")
    if query.levels and paths and not groups and any(
            not p.lower().endswith((".md", ".rst")) for p in paths):
        raise ValueError("改动未匹配测试，需补充映射或扩大范围")
    if any(level > 2 for level in query.levels) and not any(g["level"] > 2 for g in groups):
        notes.append("未关联可调度的真实环境或面板任务，请按专项指引补验")
    if retry:
        groups = _retry(groups, retry["batches"])
        if retry.get("withheld"):
            notes.append("以下实测先核对终态并单独规划，未进入本次复测 " + "、".join(retry["withheld"]))
    skills = sorted(set(picked["skills"]).union(features.skills_for(query.tasks, query.cases)))
    counted = snapshot.inspect(paths, reasons)
    if source != snapshot.snapshot():
        raise ValueError("预览期间工程内容变化，请重新生成计划")
    # 仅保留可复核的稳定身份；没有执行该层时不把方法通过当成实测成功。
    expect = {t["id"]: t["expect"] for c in model.values() for t in c.get("tasks", [])}
    links = {k: dict(library=v[1], checks=v[2], expect=expect.get(k, "完成"))
             for k, v in tasks.items() if k in selected}
    return dict(version=2, links=links, source=source, base=base, paths=paths, python=sys.version.split()[0],
                features=picked["features"], skills=skills, warnings=notes,
                cases=sorted(cases), tasks=[k for k in tasks if k in selected], reasons=dict(reasons),
                static=counted, definitions=snapshot.digest([model, extra]), levels=list(query.levels),
                grants=sorted(grants), repeat=query.repeat, budget=query.budget, batches=groups,
                outside=outside, separate=unmapped + cross, total_tasks=len(tasks),
                parent=retry["id"] if retry else None, full=query.full)


def _retry(groups, batches):
    """精确复现失败的入口和输入条件。复测必须重新满足实测条件。"""
    remaining = {(b["kind"], key, b["typing"]) for b in batches for key in b["ids"]}
    selected = []
    for group in groups:
        ids = [k for k in group["ids"] if (group["kind"], k, group["typing"]) in remaining]
        if ids:
            selected.append(dict(group, ids=ids))
            remaining.difference_update((group["kind"], k, group["typing"]) for k in ids)
    if remaining:
        raise ValueError("旧项的入口或输入条件已变化，不能直接复用旧计划")
    return selected
