"""把功能、变更和最低测试条件映射到现有工程检查。此处只规划，不执行。"""

from collections import defaultdict
from fnmatch import fnmatchcase
import json
from pathlib import Path

from . import catalog, impact


INDEX = Path(__file__).with_name("功能索引.json")
# 这些变动可能影响跨进程调用、动态装配或工具链，静态导入关系不足以缩小范围。
_SHARED = ("nowtime/core/*", "nowtime/application/ports/*", "nowtime/application/api.py",
           "nowtime/assembly.py", "nowtime/bootstrap.py", "*/__init__.py", "tests/support/*",
           "tests/runner/*", "tests/run/*", "tests/actions/benchmark.py", "Test.ps1", "requirements*.txt")
_FIELDS = {"title", "skills", "paths", "l1", "l2", "tasks", "cases"}


def _unique(pairs):
    """重复功能、重复字段均须在解析时报告，禁止后者静默覆盖前者。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"功能索引中存在重复键 {key}")
        result[key] = value
    return result


def _definitions():
    """校验功能、能力标签及技能入口。模块与用例的存在性由清单核验。"""
    items = json.loads(INDEX.read_text("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(items, dict) or not items or len({k.casefold() for k in items}) != len(items):
        raise ValueError("功能定义为空或存在同名功能")
    for key, spec in items.items():
        if (not key.isidentifier() or not isinstance(spec, dict) or set(spec) - _FIELDS
                or not isinstance(spec.get("title"), str) or not spec["title"].strip()
                or not spec.get("paths") or not spec.get("skills") or not (spec.get("l1") or spec.get("l2"))):
            raise ValueError(f"功能定义无效 {key}")
        for field in spec.keys() - {"title"}:
            values = spec[field]
            if (not isinstance(values, list) or not values or any(not isinstance(v, str)
                    or not v.strip() for v in values) or len(values) != len(set(values))):
                raise ValueError(f"功能索引参数无效或重复 {key}.{field}")
        for skill in spec["skills"]:
            if not (skill.replace("-", "").isalnum()
                    and (catalog.ROOT / ".agents" / "skills" / skill / "SKILL.md").is_file()):
                raise ValueError(f"专项技能不存在 {skill}")
    return items


def listing():
    """返回稳定功能标识和用途，用于命令行列举和技能选测。"""
    return {name: row["title"] for name, row in _definitions().items()}


def _execution(key, level):
    """外部条件优先于功能层级，新增未登记模块不得自动执行。"""
    resources = []
    if key.startswith(catalog.OPT_IN):
        level = 3
        resources = [{"providers": "online", "vision": "device", "desktop": "desktop"}
                     .get(key.split(".")[1], "unclassified")]
        if key == "tests.desktop.test_desktop.WindowTest.test_window":
            resources.append("exclusive-input")
    elif level is None:
        level = 2
        resources = ["unclassified"]
    elif key == "tests.apps.test_file_tasks.MoveTests.test_cross_volume":
        resources = ["cross-volume"]
    return {"level": level, "resources": resources}


def _index():
    """一次核对测试目录、外部场景和任务库引用，多个功能可共享同一测试。"""
    features = _definitions()
    modules, cases = catalog.methods(None), catalog.cases()
    extra = json.loads((catalog.TESTS / "session/fixtures/面板探索.json").read_text("utf-8-sig"))
    tasks = {t["id"] for t in extra["tasks"]}
    for case in cases.values():
        tasks.update(t["id"] for t in case.get("tasks", ()))
    levels, owners = {}, defaultdict(set)
    for name, spec in features.items():
        spec["methods"] = set()
        for level in (1, 2):
            for target in spec.get(f"l{level}", ()):
                # 只允许明确的模块或测试类，避免通配符把新建模块误列为无人值守。
                module = ".".join(target.split(".")[:3])
                selected = [m for m in modules.get(module, ()) if m.startswith(target + ".")]
                if not selected:
                    raise ValueError(f"功能 {name} 的测试引用不存在 {target}")
                owners[module].add(name)
                for method in selected:
                    if levels.setdefault(method, level) != level:
                        raise ValueError(f"测试层级冲突 {method}")
                    spec["methods"].add(method)
        for key in spec.get("cases", ()):
            if key not in cases or cases[key]["scope"] == "Offline":
                raise ValueError(f"功能 {name} 的外部用例无效 {key}")
        matched = set()
        for pattern in spec.get("tasks", ()):
            resolved = {task for task in tasks if fnmatchcase(task, pattern)}
            if not resolved:
                raise ValueError(f"功能 {name} 的实际任务无效 {pattern}")
            matched.update(resolved)
        spec["tasks"] = matched
    inventory = {m: _execution(m, levels.get(m)) for group in modules.values() for m in group}
    return features, modules, owners, cases, inventory


def inventory():
    """为每个静态发现的工程方法返回独立层级及执行条件。"""
    return _index()[-1]


def skills_for(tasks, cases):
    """按任务、用例补足专项技能。逆向查找只建议阅读，不增加实际执行范围。"""
    if not tasks and not cases:
        return []
    definitions, _, _, model, _ = _index()
    wanted, cases = set(tasks), set(cases)
    targets = set()
    for case in cases:
        if case not in model:
            raise ValueError(f"未知用例 {case}")
        spec = model[case]
        if "tasks" in spec:
            wanted.update(t["id"] for t in spec["tasks"])
        else:
            targets.update(spec["targets"])
    return sorted({skill for spec in definitions.values()
                   if (wanted & spec["tasks"] or targets & spec["methods"]
                       or cases.intersection(spec.get("cases", ())))
                   for skill in spec["skills"]})


def resolve(features, paths):
    """合并显式功能、源码归属和传递调用方。范围增大不会赋予执行条件。"""
    definitions, modules, owners, model, items = _index()
    selected, reasons = defaultdict(set), defaultdict(set)
    tasks, skills, cases, warnings = set(), set(), set(), set()
    names = {name.casefold(): name for name in definitions}
    for requested in features:
        name = names.get(requested.casefold())
        if name is None:
            raise ValueError(f"没有登记功能 {requested}")
        selected[name].add("指定功能")
    changed = sorted({path.replace("\\", "/") for path in paths
                      if not path.lower().endswith((".md", ".rst"))})
    case_paths = {f"tests/{row['category']}/cases/{key}/case.json": row for key, row in model.items()}
    broad = False
    for path in changed:
        targets = {name for name, spec in definitions.items()
                   if any(fnmatchcase(path, mask) for mask in spec["paths"])}
        if path.endswith(".py"):
            targets.update(owners.get(impact.module_name(path), ()))
        # 复核器也决定实测是否合格。通过共享驱动的修改关联全部面板路径。
        if path in ("tests/session/flows/panel_batch.py", "tests/session/flows/daily.py",
                    "tests/session/flows/daily_review.py"):
            tasks.update(t["id"] for lib in ("TASK-002", "TASK-003") for t in model[lib]["tasks"])
            tasks.update(t["id"] for t in json.loads(
                (catalog.TESTS / "session/fixtures/面板探索.json").read_text("utf8"))["tasks"])
        if path in ("tests/desktop/flows/live_tasks.py", "tests/desktop/flows/task_evidence.py",
                    "tests/desktop/flows/task_turn.py"):
            tasks.update(t["id"] for t in model["TASK-001"]["tasks"])
        if path == "tests/session/flows/panel_rules.py":
            tasks.update(t["id"] for t in model["TASK-003"]["tasks"])
        # 用例修订直接命中该库的任务或场景。不能只运行检查计分器的测试。
        if path in case_paths:
            spec = case_paths[path]
            if spec["scope"] == "Offline":
                tasks.update(t["id"] for t in spec.get("tasks", ()))
                for key in spec["targets"]:
                    reasons[key].add(f"{spec['id']} 用例定义变化")
            else:
                cases.add(spec["id"])
        elif path.endswith("/case.json"):
            targets.clear()  # 已删除或改名的旧声明无法通过新的目录确定作用范围。
        shared = any(fnmatchcase(path, mask) for mask in _SHARED)
        if shared or not targets:
            broad = True
            kind = "公共契约、装配或测试基础设施" if shared else "未映射的路径"
            warnings.add(f"{kind} {path}，按全功能范围规划")
            targets = definitions
        for name in targets:
            selected[name].add(path)
    if broad:
        for method in items:
            reasons[method].add("保守扩大到全部工程方法")
    else:
        for module, chain in impact.callers(changed, modules).items():
            for method in modules[module]:
                reasons[method].add(f"改动或调用关系 {chain}")

    for name, sources in selected.items():
        spec = definitions[name]
        skills.update(spec["skills"])
        cases.update(spec.get("cases", ()))
        tasks.update(spec["tasks"])
        # 完整路径另存于计划，避免大批迁移时为每个方法重复数百行文件名。
        trigger = "、".join(sorted(sources)[:3])
        if len(sources) > 3:
            trigger += f"等 {len(sources)} 项"
        why = f"{name} {spec['title']}（{trigger}）"
        for method in spec["methods"]:
            reasons[method].add(why)
    for method, rule in items.items():
        if "unclassified" in rule["resources"]:
            warnings.add(f"{method.rsplit('.', 2)[0]} 尚未登记运行条件，禁止自动执行")
    return {"broad": broad, "features": sorted(selected), "methods": {m: sorted(r) for m, r in sorted(reasons.items())},
            "tasks": sorted(tasks), "cases": sorted(cases), "skills": sorted(skills),
            "warnings": sorted(warnings)}
