"""计算改动与受测快照。预览阶段不导入业务模块，也不对外部环境做探测。"""

import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

from .catalog import ROOT


def digest(data):
    """按固定的 JSON 编码计算关联摘要，避免缩进影响校验。"""
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def git(*args):
    """所有命令均使用仓库根目录和单独参数，保留空格和中文路径。"""
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL).decode("utf8")
    except subprocess.CalledProcessError as exc:
        raise ValueError("无法取得 Git 工作树或指定基线") from exc


def changes(base):
    """采用明确版本到工作区的差异，禁用改名折叠以保留旧路径和新路径。"""
    revision = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
    changed = git("diff", "--no-renames", "--name-only", "-z", revision, "--")
    # 暂存后又还原工作区时，两份差异可能刚好相消。仍需检查待提交的内容。
    staged = git("diff", "--cached", "--name-only", "--no-renames", "-z", revision, "--")
    added = git("ls-files", "--others", "--exclude-standard", "-z")
    return revision, sorted(set((changed + staged + added).split("\0")) - {""})


def snapshot():
    """绑定提交和当前文件内容。忽略被 Git 排除的个人设置、凭据、构建输出和运行记录。"""
    files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    entries = {}
    for name in sorted(set(files) - {""}):
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            entries[name] = None
        else:
            with path.open("rb") as stream:
                entries[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"version": (ROOT / "VERSION").read_text("utf8").strip(),
            "commit": git("rev-parse", "HEAD").strip(), "tree": digest(entries),
            "dirty": bool(git("status", "--porcelain", "-z", "--untracked-files=normal"))}


def inspect(paths, modules):
    """只编译源码、解析结构化定义并核对文档的本地文件引用。已删除路径只参与影响分析。"""
    files = {ROOT / p for p in paths}
    files.update(ROOT.joinpath(*m.split(".")[:-2]).with_suffix(".py") for m in modules)
    checked = 0
    for path in sorted(files):
        if not path.is_file() or path.is_symlink():
            continue
        ext = path.suffix.lower()
        if ext not in (".py", ".json", ".md"):
            continue
        value = path.read_text("utf-8-sig")
        if ext == ".py":
            compile(ast.parse(value, str(path)), str(path), "exec", dont_inherit=True)
        elif ext == ".json":
            json.loads(value)
        else:
            for rel in re.findall(r"\]\(([^()\s]+)\)", value):
                target = unquote(rel.partition("#")[0])
                if not target or ":" in target or target.startswith(("/", "\\")):
                    continue
                local = (path.parent / target).resolve()
                if not local.is_relative_to(ROOT) or not local.exists():
                    raise ValueError(f"文档引用无效 {path.relative_to(ROOT)} → {target}")
        checked += 1
    return checked
