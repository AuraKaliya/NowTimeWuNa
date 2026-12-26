"""从产品、测试、夹具和工具的静态导入关系追查受影响的测试。预览不加载这些模块。"""

import ast
from collections import defaultdict, deque
from importlib.util import resolve_name
from pathlib import PurePosixPath

from .catalog import ROOT


def module_name(path):
    """把相对路径转成包名，删除的模块也能用旧路径匹配仍存在的引用。"""
    name = PurePosixPath(path).with_suffix("").as_posix().replace("/", ".")
    return name.removesuffix(".__init__")


def _imports(path, module):
    """包含函数中的延迟导入和相对导入，同时兼容从包和从模块导入。"""
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_text("utf-8-sig"), str(path))):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield base
            yield from (base + "." + a.name for a in node.names)


def _reverse(paths):
    """只保留工程内部的反向边，避免把一个目录下的全部模块当成互相依赖。"""
    graph = defaultdict(set)
    modules = {module_name(p.relative_to(ROOT)): p for top in ("nowtime", "tests", "tools")
               for p in (ROOT / top).rglob("*.py") if not p.is_symlink()}
    known = modules.keys() | set(paths)
    for module, path in modules.items():
        for dependency in _imports(path, module):
            if dependency in known and module != dependency:
                graph[dependency].add(module)
    return graph


def callers(changed, tests):
    """按最短传递路径解释每个受影响的测试模块。已访问集合同时打断循环导入。"""
    roots = {module_name(p) for p in changed if p.endswith(".py")}
    if not roots:
        return {}
    graph = _reverse(roots)
    chains = {m: (m,) for m in sorted(roots)}
    queue = deque(chains)
    while queue:
        source = queue.popleft()
        for caller in sorted(graph.get(source, ())):
            if caller not in chains:
                chains[caller] = (*chains[source], caller)
                queue.append(caller)
    return {m: " → ".join(chains[m]) for m in sorted(tests) if m in chains}
