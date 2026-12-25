"""只读盘点项目文件、产品依赖和测试身份，比较一轮工程迁移。"""

import argparse
import ast
import graphlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
LOCAL = ("build/", "data/", "dist/", "models/", "本地开发记录/", "本地发布测试/", "本地正式发布/")


def git_files(*options):
    """读取 Git 所见的原始相对路径，保留中文与空格。"""
    data = subprocess.check_output(["git", "ls-files", "-z", *options], cwd=ROOT)
    return {s.decode("utf-8") for s in data.split(b"\0") if s}


def module_name(name):
    """把 Python 文件换算为显式包名。"""
    return name[:-3].replace("/", ".").removesuffix(".__init__")


def inspect_source(name, modules, methods, edges, issues):
    """不执行源码，核对静态导入和原始测试方法在新文件中的身份。"""
    try:
        contents = (ROOT / name).read_text(encoding="utf-8-sig")
        tree = ast.parse(contents, filename=name)
        # 语法树可接受的位置仍可能无法编译，例如 future 声明出现在普通导入之后。
        compile(tree, name, "exec", dont_inherit=True)
    except (SyntaxError, OSError, UnicodeError) as exc:
        issues.append(f"{name} 无法分析 {type(exc).__name__}")
        return
    source = module_name(name)
    package = source if name.endswith("/__init__.py") else source.rpartition(".")[0]
    if name.startswith("tests/") and Path(name).name.startswith("test_"):
        methods[name] = []
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                for method in cls.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith("test"):
                        key = f"{cls.name}.{method.name}"
                        if key in methods[name]:
                            issues.append(f"{name} 重复定义 {key}")
                        methods[name].append(key)
        methods[name].sort()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            try:
                base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            except (ImportError, ValueError):
                issues.append(f"{name}:{node.lineno} 相对导入越界")
                continue
            targets = [base]
            if base in ("nowtime", "tests") or (ROOT / base.replace(".", "/") / "__init__.py").is_file():
                targets = [f"{base}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        else:
            continue
        for target in targets:
            if target.split(".")[0] not in ("nowtime", "tests"):
                continue
            if target not in modules and target not in ("nowtime", "tests"):
                issues.append(f"{name}:{node.lineno} 找不到 {target}")
            if source.startswith("nowtime.") and target != source:
                edges.add((source, target))
                if target.startswith("tests.") or (source.startswith("nowtime.core.") and
                                                   not target.startswith("nowtime.core.")):
                    issues.append(f"{name}:{node.lineno} 不应依赖 {target}")


def compare(before, moves, files, methods, issues):
    """根据旧文件与新文件的对应关系查出丢失的文件和方法。"""
    old = set(before["files"])
    for key in sorted(moves.keys() - old):
        issues.append(f"旧盘点不含 {key}")
    mapped = set()
    for name in sorted(old):
        dest = moves.get(name, name)
        if dest not in files:
            issues.append(f"未找到 {name} 的去向 {dest}")
        if dest in mapped:
            issues.append(f"需要核对合并目标 {dest}")
        mapped.add(dest)
        missing = set(before["methods"].get(name, [])) - set(methods.get(dest, []))
        for key in sorted(missing):
            issues.append(f"{name} 缺少 {key}")


def main():
    """输出可保存的盘点结果，退出码区分正常、差异和输入错误。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--moves", type=Path)
    args = parser.parse_args()
    if args.moves and not args.before:
        parser.error("--moves 需要 --before")
    issues, methods, edges = [], {}, set()
    tracked = git_files()
    removed = git_files("--deleted")
    new = git_files("--others", "--exclude-standard")
    files = set()
    for name in sorted((tracked | new) - removed):
        if (name.startswith(LOCAL) or name == "NowTime.exe" or
                (Path(name).name.startswith(".env") and Path(name).name != ".env.example")):
            issues.append(f"检查本机文件的 Git 范围 {name}")
        elif (ROOT / name).is_file():
            files.add(name)
        else:
            issues.append(f"检查工作区缺件 {name}")
    sources = sorted(n for n in files if n.endswith(".py") and n.startswith(("nowtime/", "tests/", "tools/")))
    modules = {module_name(n) for n in sources}
    for name in sources:
        inspect_source(name, modules, methods, edges, issues)
    if not methods or not any(methods.values()):
        issues.append("未发现工程测试")
    if args.before:
        baseline = json.loads(args.before.read_text(encoding="utf-8-sig"))
        mapping = json.loads(args.moves.read_text(encoding="utf-8-sig")) if args.moves else {}
        compare(baseline, mapping, files, methods, issues)
    else:
        issues.extend(f"工作区缺件 {path}" for path in sorted(removed))
    cycles = sorted((a, b) for a, b in edges if a < b and (b, a) in edges)
    order = graphlib.TopologicalSorter()
    for caller, dependency in sorted(edges):
        order.add(caller, dependency)
    try:
        order.prepare()
    except graphlib.CycleError as error:
        issues.append("循环导入 " + " → ".join(error.args[1]))
    report = {"files": sorted(files), "untracked": sorted(new & files), "methods": methods,
              "method_count": sum(map(len, methods.values())), "dependencies": sorted(edges),
              "mutual_imports": cycles, "issues": issues}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
