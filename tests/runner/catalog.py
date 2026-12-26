"""不加载业务模块即可检查范围、发现方法和读取场景定义。"""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
CATEGORIES = ("setup", "session", "realtime", "actions", "desktop", "apps",
              "voice", "duplex", "providers", "native", "vision")
SCOPES = ("Offline", "Desktop", "RealApps", "Device", "Online")


# 只对显式要求外部资源的已有类允许离线跳过。新增跳过要单独审查。
OPT_IN = (
    "tests.desktop.test_desktop.WindowTest.", "tests.desktop.test_family_watch.FamilyWatch.",
    "tests.desktop.test_window_tree.MultiWindow.", "tests.desktop.test_background.ChildWindowTests.",
    "tests.desktop.test_background.CoveredWindowTests.", "tests.desktop.test_watch.OwnedWindowTest.",
    "tests.providers.test_providers.LiveProviderTest.",
    "tests.vision.test_gpu_ocr_device.GPUDeviceTest.",
)


def methods(category):
    """使用静态声明建立本次预期集合，独立于 unittest 的实际发现结果。"""
    result = {}
    for path in sorted(TESTS.rglob("test_*.py")):
        rel = path.relative_to(TESTS)
        if rel.parts[0] not in CATEGORIES or len(rel.parts) < 2:
            raise ValueError(f"尚未归类 {rel}")
        if category and category != rel.parts[0]:
            continue
        for parent in path.parents:
            if not (parent / "__init__.py").is_file():
                raise ValueError(f"测试包缺少 __init__.py {parent.name}")
            if parent == TESTS:
                break
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(rel))
        keys = []
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                for method in cls.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith("test"):
                        keys.append(f"{module}.{cls.name}.{method.name}")
        if not keys or len(set(keys)) != len(keys):
            raise ValueError(f"方法为空或存在重名 {rel}")
        result[module] = sorted(keys)
    if not result:
        raise ValueError("该范围没有测试方法")
    return result


def cases():
    """读取按业务类别保存的场景，核对身份、作用域和执行依据。"""
    result = {}
    for path in sorted(TESTS.glob("*/cases/*/case.json")):
        item = json.loads(path.read_text(encoding="utf-8-sig"))
        key = item["id"]
        group = path.relative_to(TESTS).parts[0]
        if (key != path.parent.name or key in result or group not in CATEGORIES
                or item["scope"] not in SCOPES or not item["goal"] or not item["checks"]):
            raise ValueError(f"用例定义无效或重复 {key}")
        if "tasks" in item:
            if item["scope"] != "Offline" or "targets" in item:
                raise ValueError("任务库仅能引用离线工程检查")
            item["targets"] = list(dict.fromkeys(key for task in item["tasks"] for key in task["checks"]))
        item["category"] = group
        result[key] = item
    return result


def plan(category, scope, case):
    """预览可选场景，仅显式选择对应范围时才允许使用外部资源。"""
    groups = methods(category)
    model = cases()
    chosen = model.get(case)
    if case and (not chosen or category and chosen["category"] != category):
        raise ValueError(f"当前类别下找不到用例 {case}")
    items = [key for group in groups.values() for key in group]
    pending = []
    if chosen:
        if scope != chosen["scope"]:
            pending.append(f"此用例需要显式选择 {chosen['scope']}")
        items = chosen["targets"]
        # 任务可同时覆盖调度层与应用端，离线测试仍须属于工程已有的 unittest 清单。
        inventory = methods(None) if category and "tasks" in chosen else groups
        known = {key for group in inventory.values() for key in group}
        if "tasks" in chosen:
            groups = {name: keys for name, keys in inventory.items() if set(keys).intersection(items)}
        if not items or len(items) != len(set(items)):
            raise ValueError("用例没有目标或包含重复目标")
        for key in items:
            if "tasks" in chosen and (key not in known or key.startswith(OPT_IN)):
                raise ValueError(f"任务引用了非离线检查 {key}")
            if key not in known and not (
                key.startswith(f"tests.{chosen['category']}.flows.") and all(x.isidentifier() for x in key.split("."))
                and ROOT.joinpath(*key.split(".")).with_suffix(".py").is_file()
            ):
                raise ValueError(f"用例目标不存在 {key}")
        if chosen["scope"] == "Device":
            for path in ("build/ocr-venv/Scripts/python.exe", "build/ocr-cuda-dir.txt"):
                if not (ROOT / path).is_file():
                    pending.append(f"缺少 {path}")
    elif scope != "Offline":
        pending.append("非离线范围需要选择已登记的独立用例")
    return {"category": category or "all", "scope": scope, "case": chosen, "targets": items,
            "blocked": pending, "inventory": {k: len(v) for k, v in groups.items()},
            "cases": {k: v["scope"] for k, v in model.items() if not category or category == v["category"]}}
