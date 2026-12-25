"""为已准备的独立交付目录生成清单，复查时只读原件和清单。"""

import argparse
import hashlib
import json
import re
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def version():
    """读取与启动器共用的三段产品版本，零版本只允许开发预演。"""
    value = (ROOT / "VERSION").read_text(encoding="utf-8-sig").strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", value):
        raise ValueError("VERSION 应为三段版本号")
    if any(int(x) > 65534 for x in value.split(".")):
        raise ValueError("版本字段超出启动器范围")
    return value


def inventory(folder):
    """只接收指定交付原件，拒绝递归进入目录联接、开发环境或用户现场。"""
    entries = []
    seen = set()

    def visit(directory):
        """以规范相对路径逐件计量，拒绝大小写冲突和异常文件。"""
        for path in directory.iterdir():
            rel = path.relative_to(folder).as_posix()
            meta = path.lstat()
            if path.is_symlink() or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"交付目录含链接 {rel}")
            if rel.casefold() in seen or path.name.startswith("."):
                raise ValueError(f"名称冲突或隐藏文件 {rel}")
            seen.add(rel.casefold())
            if path.is_dir():
                if not (rel == "components" or rel.startswith("components/")):
                    raise ValueError(f"未声明的交付目录 {rel}")
                visit(path)
                continue
            if not path.is_file():
                raise ValueError(f"非常规文件 {rel}")
            if rel.startswith("components/"):
                allowed = path.suffix.lower() in (".gguf", ".zip", ".onnx")
            else:
                allowed = rel in ("发布说明.md", "SHA256SUMS") or rel.endswith("-win-x64-Setup.exe")
            if not allowed:
                raise ValueError(f"未声明的交付文件 {rel}")
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            entries.append({"path": rel, "bytes": meta.st_size, "sha256": digest})

    if folder.resolve() == ROOT or folder.is_symlink() or (
        getattr(folder.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("请指定独立的实际交付目录")
    visit(folder)
    return sorted(entries, key=lambda item: item["path"])


def canonical(manifest):
    """使用唯一编码与字段顺序生成候选身份。"""
    return (json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def check_identity(record):
    """核实安装入口与版本、平台和来源的一致性，独立于本机当前版本。"""
    files = record["files"]
    installers = [item["path"] for item in files if item["path"].endswith(".exe")]
    expected = f"NowTime-{record['version']}-win-x64-Setup.exe"
    if (record["format"] != 1 or record["platform"] != "win-x64" or installers != [expected]
            or not re.fullmatch("(?:[0-9a-f]{40}|[0-9a-f]{64})", record["commit"])
            or type(record["build"]) is not int or not 0 <= record["build"] <= 65534):
        raise ValueError("安装程序、构建号、来源或平台与清单不符")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", record["version"]):
        raise ValueError("版本无效")


def create(folder, path, build, commit):
    """从构建记录取得准确的来源提交，保留已有原件和历史身份。"""
    if path.resolve().is_relative_to(folder.resolve()):
        raise ValueError("清单须放在交付目录之外")
    record = {"format": 1, "version": version(), "platform": "win-x64", "commit": commit,
              "build": build, "files": inventory(folder)}
    check_identity(record)
    raw = canonical(record)
    with path.open("xb") as file:
        file.write(raw)
    return hashlib.sha256(raw).hexdigest()


def verify(folder, path, expected):
    """先核对登记时的完整身份，再核对每个文件及额外、缺失项。"""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("清单与给定候选摘要不一致")
    record = json.loads(raw)
    check_identity(record)
    if canonical(record) != raw or record["files"] != inventory(folder):
        raise ValueError("交付目录或清单格式发生变化")
    return record


def main():
    """生成或复核交付清单，不能发起打包、签名或发布。"""
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "verify"):
        sub = cmd.add_parser(action)
        sub.add_argument("folder", type=Path)
        sub.add_argument("manifest", type=Path)
        if action == "create":
            sub.add_argument("--build", type=int, required=True)
            sub.add_argument("--commit", required=True, help="构建记录中的完整源提交")
        else:
            sub.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        if args.action == "create":
            print(create(args.folder, args.manifest, args.build, args.commit))
        else:
            record = verify(args.folder, args.manifest, args.sha256)
            print(record["version"], record["platform"], "files", len(record["files"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
