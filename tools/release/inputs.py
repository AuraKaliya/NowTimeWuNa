"""按解释器发行文件、已安装分发记录与模型声明生成 Windows 运行库锁。"""

import argparse
import base64
import hashlib
import importlib.metadata as metadata
import json
import platform
import shutil
import stat
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from nowtime.paths import LIBRARY_ROOT, MODEL_ROOT

LOCK = HERE / "win-x64.lock.json"
CACHE = ROOT / "build/release/input"
MODEL_FILES = {
    "voice": {
        "SherpaOnnx/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20": [
            "decoder-epoch-99-avg-1.onnx", "encoder-epoch-99-avg-1.int8.onnx",
            "joiner-epoch-99-avg-1.int8.onnx", "tokens.txt"],
        "DuplexTurn/Nano-2.1": ["duplexturn_nano_v21_duplex_int8.onnx",
                                 "duplexturn_nano_v21_eou_int8.onnx"],
    },
    "ocr-models": {"NowTimeOCR/PP-OCRv6-small-3.10.1": [
        "PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx"]},
    "vision-models": {"Qwen3-VL/2B-Instruct-GGUF-52d6c8ff": [
        "Qwen3VL-2B-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"]},
}


def sha(path):
    """以流式方式核实大文件内容。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical(value):
    """固定描述顺序以标识同一组输入。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def fingerprint(rows):
    """计算目录相对路径、大小及逐件内容组成的整体身份。"""
    return hashlib.sha256(canonical(rows)).hexdigest()


def python_files(base):
    """只包含 CPython 自身的运行文件，排除 site-packages、构建和个人缓存。"""
    for name in ("python.exe", "pythonw.exe", "python311.dll", "python3.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        yield base / name
    for folder in ("Lib", "DLLs"):
        for item in sorted((base / folder).rglob("*")):
            if set(item.relative_to(base).parts) & {
                "__pycache__", "site-packages", "test", "tests", "idlelib", "ensurepip", "venv",
                "tkinter", "turtledemo", "lib2to3", "distutils",
            }:
                continue
            if (item.is_file() and item.suffix.lower() in {".py", ".txt", ".dll", ".pyd", ".pem"}
                    and not item.name.startswith(("_test", "_tkinter", "tk86", "tcl86"))):
                yield item


def catalog(files):
    """只接受常规文件，禁止联接穿越、重复条目和未验证的包内容。"""
    result = {}
    for name, path, digest in files:
        if (path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not path.is_file() or name in result or ".." in Path(name).parts):
            raise ValueError(name)
        value = sha(path)
        if digest and value != digest:
            raise ValueError(f"安装记录摘要不符 {name}")
        result[name] = {"sha256": value, "size": path.stat().st_size}
    return result


def runtime(venv, package_lock):
    """按 wheel 的 RECORD 提取实际运行文件，拒绝把开发环境整目录当成交付件。"""
    site = (ROOT / "build" / venv / "Lib/site-packages").resolve()
    result = {}
    for dist in sorted(metadata.distributions(path=[str(site)]), key=lambda d: d.name.lower()):
        if dist.name.lower() in {"pip", "setuptools", "wheel"}:
            continue
        files = []
        for file in dist.files or ():
            if (file.is_absolute() or ".." in file.parts or file.suffix in {".pyc", ".pyo", ".lib", ".h"}
                    or "__pycache__" in file.parts or file.name in {"direct_url.json", "RECORD", "INSTALLER",
                        "REQUESTED", "uv_cache.json"}):
                continue
            if file.parts[0] == "nvidia" and not (file.suffix == ".dll" or ".dist-info" in str(file)):
                continue
            path = file.locate()
            if not path.resolve().is_relative_to(site):
                raise ValueError(file)
            if file.hash is None or file.hash.mode != "sha256":
                raise ValueError(f"缺少分发内容摘要 {file}")
            digest = base64.urlsafe_b64decode(file.hash.value + "==").hex()
            files.append(("Lib/site-packages/" + str(file), path, digest))
        names = dict((name, digest) for name, _, digest in files)
        package_lock[dist.name] = {"version": dist.version, "origin": "installed RECORD",
                                  "files": len(files), "sha256": fingerprint(names)}
        for key, path, digest in files:
            if key in result and result[key][1] != digest:
                raise ValueError(key)
            result[key] = (path, digest)
    return [(key, *item) for key, item in result.items()]


def sources():
    """解析本机显式位置，输出锁定信息时移除个人路径。"""
    if sys.version_info[:2] != (3, 11) or platform.machine().upper() != "AMD64":
        raise ValueError("需要 CPython 3.11 Windows x64")
    base = Path(sys.base_prefix).resolve()
    core = [(p.relative_to(base).as_posix(), p, None) for p in python_files(base)]
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / "python311._pth"
    path.write_text(".\nLib\nDLLs\nLib/site-packages\nLib/site-packages/win32\n"
                    "Lib/site-packages/win32/lib\nLib/site-packages/pythonwin\nimport site\n", "ascii", newline="\n")
    core.append((path.name, path, None))
    groups = {"kit": core}
    manifest = {"platform": "win-x64", "python": platform.python_version(),
                "distribution": "local-evaluation", "groups": {}, "packages": {}}
    for name, venv in (("main", "venv"), ("ocr-runtime", "ocr-venv")):
        packages = manifest["packages"][name] = {}
        info = (ROOT / "build" / venv / "pyvenv.cfg").read_text()
        if f"version = {platform.python_version()}" not in info:
            raise ValueError("主环境和识字解释器版本不一致")
        groups[name] = core + runtime(venv, packages)
    for name, trees in MODEL_FILES.items():
        groups[name] = [(f"{folder}/{file}", MODEL_ROOT / folder / file, None)
                        for folder, names in trees.items() for file in names]
    folder = "llama.cpp/b13693-cuda13.5"
    groups["vision-runtime"] = [
        (f"{folder}/{path.name}", path, None) for path in sorted((LIBRARY_ROOT / folder).iterdir())
        if path.suffix.lower() == ".dll" or path.name == "llama-server.exe" or path.name.startswith("LICENSE")]
    for name, files in groups.items():
        items = catalog(files)
        if not items:
            raise ValueError(name)
        manifest["groups"][name] = {
            "sha256": fingerprint(items), "bytes": sum(row["size"] for row in items.values()),
            "files": len(items) if name in {"kit", "main", "ocr-runtime"} else items}
    return groups, manifest


def pack(files, target):
    """以固定时间、相对路径和压缩参数生成可检查的 ZIP64 组件。"""
    partial = target.with_suffix(".partial")
    with zipfile.ZipFile(partial, "w", allowZip64=True) as archive:
        for name, source, expected in sorted(files):
            entry = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry._compresslevel = 1
            entry.file_size = source.stat().st_size
            with source.open("rb") as src, archive.open(entry, "w") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    partial.replace(target)


def prepare(update=False):
    """核对完整锁后生成组件缓存，已有缓存也按记录重新核验。"""
    groups, current = sources()
    if update:
        LOCK.write_text(json.dumps(current, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                        "utf-8", newline="\n")
    if current != json.loads(LOCK.read_text("utf-8")):
        raise ValueError("构建输入与锁定版本不同，请先审查差异")
    for key, items in groups.items():
        if key == "vision-models":
            continue
        identity = current["groups"][key]["sha256"]
        folder = CACHE / identity
        folder.mkdir(exist_ok=True)
        archive = folder / (key + ".zip")
        index = folder / "index.json"
        if not index.exists() or not archive.exists() or json.loads(index.read_bytes())["sha256"] != sha(archive):
            rows = catalog(items)
            pack(items, archive)
            if fingerprint(rows) != identity:
                raise ValueError("组装期间输入发生变化")
            index.write_bytes(canonical({"sha256": sha(archive), "files": rows}))
        print(key, archive.stat().st_size, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--update-lock", action="store_true")
    prepare(parser.parse_args().update_lock)
