"""仅使用安装介质内置的标准库。按当前用户、版本和内容独立维护组件。"""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path, PureWindowsPath
from concurrent.futures import ThreadPoolExecutor

BASE = ("main", "voice")
OPTIONS = {"ocr": ("ocr-runtime", "ocr-models"), "vision": ("vision-runtime", "vision-models")}
MARKER = ".nowtime-owned.json"


def sha(path):
    """流式读取文件，不把模型载入 Python 内存。"""
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def identity(value):
    """按相对路径排序，确定不可变组件目录的身份。"""
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def atomic(path, value):
    """以同卷替换提交单一状态文件，失败保留原组合。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    with tmp.open("xb") as target:
        target.write(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())
        target.flush()
        os.fsync(target.fileno())
    tmp.replace(path)


def checked(path):
    """拒绝路径中的目录联接和重解析点，维护操作不穿越到别处。"""
    for parent in (path, *path.parents):
        if os.path.lexists(parent) and parent.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("安装位置不能经过目录联接或符号链接。")
    return path


def child(folder, name):
    """只允许清单内的规范相对路径，拒绝设备名、回退与备用数据流。"""
    value = PureWindowsPath(name)
    if (not value.parts or value.anchor or value.as_posix() != name or
            any(part in ("", ".", "..") or ":" in part or part.rstrip(" .") != part
                or PureWindowsPath(part).is_reserved() for part in value.parts)):
        raise ValueError("组件清单路径不合法。")
    return folder.joinpath(*value.parts)


def matches(path, row):
    """对照原件的大小和内容。"""
    return path.is_file() and path.stat().st_size == row["size"] and sha(path) == row["sha256"]


def verify_files(home, files):
    """按目录核对安装文件，禁止继承开发目录联接。"""
    checked(home)
    entries = {}
    directories = set()
    for name in files:
        file = child(home, name)
        directories.add(file.parent)
        entries[file] = files[name]
    if not home.is_dir():
        return False

    # 逐级核对目录柄，避免同一层的每个文件分别回查整条路径。
    folders = set(directories)
    for directory in directories:
        folders.update(p for p in directory.parents if home in p.parents)
    for directory in sorted(folders, key=lambda p: len(p.parts)):
        try:
            attrs = directory.lstat().st_file_attributes
        except OSError:
            return False
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT or not attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
            return False

    def verify(item):
        """每项仅取一次元数据，内容仍按完整摘要复核。"""
        file, row = item
        try:
            meta = file.lstat()
            return (stat.S_ISREG(meta.st_mode) and meta.st_size == row["size"]
                    and not meta.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    and sha(file) == row["sha256"])
        except OSError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        return all(pool.map(verify, entries.items()))


def download(base, name, target, row):
    """仅在明确指定 HTTPS 来源时下载缺件，保留未完成部分供同一摘要续传。"""
    if urllib.parse.urlsplit(base).scheme != "https":
        raise ValueError("网络来源必须使用 HTTPS。")
    target.parent.mkdir(exist_ok=True, parents=True)
    checked(target)
    if matches(target, row):
        return
    part = checked(target.with_suffix(".part"))
    offset = part.stat().st_size if part.exists() else 0
    if offset >= row["size"]:
        offset = 0
    request = urllib.request.Request(base.rstrip("/") + "/" + urllib.parse.quote(name))
    if offset:
        request.add_header("Range", f"bytes={offset}-")
    with urllib.request.urlopen(request, timeout=30) as response:
        if urllib.parse.urlsplit(response.url).scheme != "https":
            raise ValueError("组件来源发生变化。")
        if response.status == 206:
            expected = f"bytes {offset}-{row['size'] - 1}/{row['size']}"
            if response.headers.get("Content-Range") != expected:
                raise ValueError("续传范围不匹配。")
        elif response.status == 200:
            offset = 0
        else:
            raise ValueError("无法获取组件。")
        with part.open("ab" if offset else "wb") as out:
            while block := response.read(1024 * 1024):
                offset += len(block)
                if offset > row["size"]:
                    raise ValueError("下载超出组件声明长度。")
                out.write(block)
    if not matches(part, row):
        raise ValueError("下载不完整或校验不符，请重试。")
    part.replace(target)


def managed_root(state, key):
    """将每个对象限制在本安装独有的子目录内。"""
    root = Path(state["root"])
    if key == "app":
        return root / "versions"
    if key not in BASE and key not in sum(OPTIONS.values(), ()):
        raise ValueError("未知组件。")
    base = "models" if key.endswith("-models") or key == "voice" else "libraries"
    return Path(state[base]) / "NowTime" / "installed" / state["id"] / key


def ownership(state, record):
    """读回专属标记，变更内容前同时核对目录、安装身份与原始清单。"""
    path = checked(Path(record["path"]))
    key = record["key"]
    if (not path.is_absolute() or path.parent != managed_root(state, key) or
            not path.name.endswith("-" + record["token"])):
        raise ValueError("维护位置不属于本安装。")
    marker = checked(path / MARKER)
    manifest = json.loads(marker.read_bytes())
    if (manifest["id"] != state["id"] or manifest["key"] != key or
            identity(manifest["files"]) != record["digest"]):
        raise ValueError("组件归属或摘要失效。")
    return path, manifest["files"]


def check_slot(state, slot):
    """回退或核实时逐件复读组合，不依赖当前安装介质中的版本。"""
    for record in slot["objects"]:
        if record["path"] != slot[record["key"]]:
            raise ValueError("组件记录与激活位置不同。")
        if record.get("external"):
            home, files = Path(record["path"]), record["files"]
        else:
            home, files = ownership(state, record)
        if not verify_files(home, files):
            raise ValueError("文件不完整，请修复 " + record["key"])
    if not matches(Path(state["root"]) / "NowTime.exe", state["launcher"]):
        raise ValueError("启动器缺失或内容已变，请修复。")


def remove_owned(state):
    """仅移除核实归属和内容的文件。保留外部原件、改动项及个人资料。"""
    retained = 0
    for record in state["owned"]:
        if not Path(record["path"]).exists():
            continue
        path, files = ownership(state, record)
        parents = set()
        checked_dirs = set()
        for name, row in files.items():
            file = child(path, name)
            if not file.exists():
                continue
            if file.parent not in checked_dirs:
                checked(file.parent)
                checked_dirs.add(file.parent)
            if file.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("异常文件链接。")
            if matches(file, row):
                file.unlink()
                parents.update(p for p in file.parents if p != path and path in p.parents)
            else:
                retained += 1
        (path / MARKER).unlink()
        for parent in sorted(parents, key=lambda x: -len(x.parts)) + [path]:
            with contextlib.suppress(OSError):
                parent.rmdir()
    return retained


def run_check(slot):
    """在候选私有解释器内核实运行路径和资源，检查期间不启动桌面共享。"""
    app = Path(slot["app"])
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join((slot["main"], str(Path(os.environ["SystemRoot"]) / "System32"), os.environ["SystemRoot"]))
    for name in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "NOWTIME_ASR_MODEL"):
        env.pop(name, None)
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "result.json"
        result = subprocess.run([str(Path(slot["main"]) / "python.exe"), "-I", "-B", "-X", "utf8",
                                 str(app / "entry.py"), "--check", str(report)], cwd=app, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=120)
        if result.returncode or not report.is_file():
            detail = json.loads(report.read_bytes()) if report.is_file() else result.returncode
            raise ValueError(f"运行环境自检失败 {detail}，原组合保持不变。")
        return json.loads(report.read_bytes())


class Install:
    """在目标盘并排准备新组合，仅最后一步切换激活记录。"""

    def __init__(self, options, catalog, state):
        """绑定安装器内置的清单及用户选定的位置。"""
        self.options, self.catalog, self.state = options, catalog, state
        self.root = Path(state["root"])
        self.reuse = []
        self.inputs = {}
        self.missing = []

    def existing(self, key, group):
        """先查有效自管对象，再按件核验允许只读复用的外置资源。"""
        for item in reversed(self.state["owned"]):
            if item["key"] == key and item["digest"] == group["digest"]:
                try:
                    path, files = ownership(self.state, item)
                except (ValueError, OSError):
                    continue
                if verify_files(path, files):
                    return item
        if key in ("voice", "ocr-models", "vision-models"):
            home = Path(self.state["models"])
            if verify_files(home, group["files"]):
                return dict(key=key, external=True, path=str(home), files=group["files"])

    def acquire(self, group):
        """只查需要的介质，缺少时列出所有必需件，不隐式联网。"""
        for part in group["parts"]:
            name = part["name"]
            if part.get("embedded"):
                continue
            sources = [self.options.setup.parent / "components"]
            if self.options.source:
                sources.insert(0, self.options.source)
            for folder in sources:
                path = checked(child(folder, name))
                if matches(path, part):
                    self.inputs[name] = path
                    break
            else:
                if self.options.online:
                    path = Path(self.state["data"]) / "cache/downloads" / part["sha256"]
                    download(self.options.online, name, path, part)
                    self.inputs[name] = path
                else:
                    self.missing.append({k: part[k] for k in ("name", "size", "sha256")})

    def reserve(self, key, files):
        """在该组件所属盘建立独立目录并记录归属。"""
        parent = checked(managed_root(self.state, key))
        token = uuid.uuid4().hex[:16]
        digest = identity(files)
        path = parent / (digest[:12] + "-" + token)
        path.mkdir(parents=True)
        atomic(path / MARKER, dict(id=self.state["id"], key=key, files=files))
        record = dict(key=key, token=token, path=str(path), digest=digest)
        self.state["owned"].append(record)
        atomic(self.root / "preparing.json", self.state)
        return record

    def expand(self, group, home, media):
        """只展开目录声明中的文件，不接受 ZIP 自带的额外或重复路径。"""
        files = group["files"]
        for part in group["parts"]:
            name = part["name"]
            if not name.endswith(".zip"):
                dest = child(home, part["target"])
                dest.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(self.inputs[name], dest)
                continue
            with contextlib.ExitStack() as stack:
                if part.get("embedded"):
                    path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "package.zip"
                    with media.open(name) as source, path.open("xb") as output:
                        shutil.copyfileobj(source, output, 1024 * 1024)
                    if not matches(path, part):
                        raise ValueError("内置组件摘要不符。")
                else:
                    path = self.inputs[name]
                with zipfile.ZipFile(path) as package:
                    if len(package.namelist()) != len(files) or set(package.namelist()) != files.keys():
                        raise ValueError("组件条目与清单不符。")
                    for member in package.infolist():
                        if member.file_size != files[member.filename]["size"]:
                            raise ValueError("组件文件大小不符。")
                        dest = child(home, member.filename)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with package.open(member) as source, dest.open("xb") as target:
                            shutil.copyfileobj(source, target, 1024 * 1024)

    def apply(self, features):
        """复用有效组件，校验全部新内容并原子切换。"""
        info = self.catalog
        keys = list(BASE) + [k for f in features if f in OPTIONS for k in OPTIONS[f]]
        slot = {key: str(self.root / "disabled" / key) for key in sum(OPTIONS.values(), ())}
        slot.update(format=1, data=self.state["data"], features=features, version=info["version"],
                    build=info["build"], commit=info["commit"], objects=[])
        pending = {}
        space = {}
        for key in keys:
            group = info["groups"][key]
            found = self.existing(key, group)
            if found:
                self.reuse.append(key)
                slot[key] = found["path"]
                slot["objects"].append(found)
            else:
                pending[key] = group
                self.acquire(group)
        if self.missing:
            raise ValueError("缺少或摘要不符 " + "、".join(p["name"] for p in self.missing))
        for key, group in (pending | {"app": info["groups"]["app"]}).items():
            drive = managed_root(self.state, key).anchor
            space[drive] = space.get(drive, 0) + sum(row["size"] for row in group["files"].values())
        for drive, size in space.items():
            if shutil.disk_usage(drive).free < size + 64 * 1024 ** 2:
                raise ValueError("磁盘可用空间不足。")
        with zipfile.ZipFile(self.options.setup) as media:
            for key, group in pending.items():
                record = self.reserve(key, group["files"])
                self.expand(group, Path(record["path"]), media)
                if not verify_files(Path(record["path"]), group["files"]):
                    raise ValueError("展开后文件不一致 " + key)
                slot[key] = record["path"]
                slot["objects"].append(record)
            app = info["groups"]["app"]
            record = self.reserve("app", app["files"])
            folder = Path(record["path"])
            slot["app"] = str(folder)
            self.expand(app, folder, media)
            layout = folder / "layout.json"
            atomic(layout, {k: v for k, v in slot.items() if k != "objects"})
            files = dict(app["files"])
            files["layout.json"] = {"size": layout.stat().st_size, "sha256": sha(layout)}
            atomic(folder / MARKER, dict(id=self.state["id"], key="app", files=files))
            record["digest"] = identity(files)
            slot["objects"].append(record)
            atomic(self.root / "preparing.json", self.state)
            if not verify_files(folder, files):
                raise ValueError("程序文件不一致。")
            check = run_check(slot)
            launcher = self.root / "NowTime.exe"
            if not matches(launcher, info["launcher"]):
                data = media.read("NowTime.exe")
                if hashlib.sha256(data).hexdigest() != info["launcher"]["sha256"]:
                    raise ValueError("安装入口摘要不符。")
                temporary = self.root / (uuid.uuid4().hex + ".tmp")
                with temporary.open("xb") as target:
                    target.write(data)
                temporary.replace(launcher)
        previous = self.state.get("current")
        if self.options.action == "repair" and self.state.get("previous"):
            previous = self.state["previous"]
        self.state.update(current=slot, previous=previous, launcher=info["launcher"])
        return {"message": "安装完成，运行环境已检查。请从程序目录启动 NowTime.exe。",
                "reused": self.reuse, "check": check, "space": space}


def maintain(options, catalog, report):
    """持有独占锁时维护当前安装，拒绝误用其他实例、版本和目录。"""
    import msvcrt

    root = checked(options.root.absolute()).resolve()
    if root == Path(root.anchor):
        raise ValueError("请使用专属的程序目录。")
    active = root / "active.json"
    preparing = root / "preparing.json"
    root.mkdir(exist_ok=True, parents=True)
    if not active.exists() and not preparing.exists() and any(p.name != "running.lock" for p in root.iterdir()):
        raise ValueError("请使用新的程序目录，不覆盖其他软件或开发副本。")
    for path in (active, preparing, root / "NowTime.exe", root / "running.lock"):
        checked(path)
    with (root / "running.lock").open("a+b") as lease:
        lease.seek(0)
        msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        state = None
        if active.exists():
            state = json.loads(active.read_bytes())
        if preparing.exists():
            partial = json.loads(preparing.read_bytes())
            if state and state["id"] != partial["id"]:
                raise ValueError("中断记录不属于此安装。")
            if not state:
                state = partial
            elif len(partial["owned"]) > len(state["owned"]):
                state["owned"] = partial["owned"]
        if not state:
            if options.action != "install":
                raise ValueError("没有可维护的安装。")
            data = options.data or Path(os.environ["LOCALAPPDATA"]) / "NowTime/User"
            if any(root == p.resolve() for p in (data, options.models or data / "Models",
                                                    options.libraries or data / "Libraries")):
                raise ValueError("程序根目录须单独选择。")
            state = dict(format=1, id=uuid.uuid4().hex, root=str(root), owned=[],
                         models=str(checked((options.models or data / "Models").resolve())),
                         libraries=str(checked((options.libraries or data / "Libraries").resolve())),
                         data=str(checked(data.resolve())))
        if state.get("format") != 1 or Path(state["root"]) != root or not uuid.UUID(hex=state["id"]):
            raise ValueError("程序目录和安装记录不一致。")
        current = state.get("current")
        if current and options.action == "install":
            for key in ("data", "models", "libraries"):
                provided = getattr(options, key)
                if provided and provided.resolve() != Path(state[key]):
                    raise ValueError("升级沿用已登记位置，请勿更改原目录。")
        if not current and options.action in {"verify", "repair", "rollback"}:
            raise ValueError("安装尚未完成，请先重新安装。")
        if options.action == "verify":
            check_slot(state, current)
            return {"message": "当前组合校验通过。", "check": run_check(current)}
        if options.action == "uninstall":
            retained = remove_owned(state)
            launcher = root / "NowTime.exe"
            if launcher.is_file() and state.get("launcher") and matches(launcher, state["launcher"]):
                launcher.unlink()
            active.unlink(missing_ok=True)
            preparing.unlink(missing_ok=True)
            return {"message": "已移除已登记的程序，保留用户资料及外部文件。", "retained": retained}
        if options.action == "rollback":
            previous = state.get("previous")
            if not previous:
                raise ValueError("没有可回退的上一组合。")
            check_slot(state, previous)
            result = {"message": "已回退到上一个可用组合。", "check": run_check(previous)}
            state.update(current=previous, previous=current)
        else:
            if current and tuple(map(int, catalog["version"].split("."))) < tuple(map(int, current["version"].split("."))):
                raise ValueError("低版本请使用回退操作。")
            if current and catalog["version"] == current["version"] and catalog["build"] < current["build"]:
                raise ValueError("旧构建请使用回退操作。")
            if current and options.action == "repair" and (catalog["version"], catalog["build"], catalog["commit"]) != (
                    current["version"], current["build"], current["commit"]):
                raise ValueError("修复须使用同一候选介质。")
            features = (current or {}).get("features", ["base"])
            if options.features is not None and options.action != "repair":
                features = sorted(set(options.features.split(",")) | {"base"})
            if set(features) - {"base", *OPTIONS}:
                raise ValueError("未知的组件选择。")
            if (current and not preparing.exists() and current["features"] == features
                    and all(current[k] == catalog[k] for k in ("version", "build", "commit"))):
                try:
                    check_slot(state, current)
                except (ValueError, OSError):
                    pass
                else:
                    return {"message": "当前组合完整，无需重复安装。", "reused": ["current"],
                            "check": run_check(current)}
            install = Install(options, catalog, state)
            try:
                result = install.apply(features)
            finally:
                report["missing"] = install.missing
        atomic(active, state)
        preparing.unlink(missing_ok=True)
        return result


def main():
    """向安装向导或自动验收返回同一份脱敏结果。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("setup", type=Path)
    parser.add_argument("action", choices=("install", "repair", "verify", "uninstall", "rollback"))
    for name in ("root", "models", "libraries", "data", "source", "report"):
        parser.add_argument("--" + name, type=Path, required=name in ("root", "report"))
    parser.add_argument("--features")
    parser.add_argument("--online")
    options = parser.parse_args()
    if options.report.exists():
        raise FileExistsError("请使用新的验收记录位置。")
    report = {"ok": False, "action": options.action}
    try:
        catalog = json.loads(Path(__file__).with_name("catalog.json").read_bytes())
        report.update(maintain(options, catalog, report))
        report["ok"] = True
    except Exception as exc:
        report["message"] = str(exc) if isinstance(exc, ValueError) else (
            "请先退出 NowTime 或核对文件权限。" if isinstance(exc, PermissionError)
            else "维护未完成，请检查介质和可用空间。")
        report["error"] = type(exc).__name__
        trace = exc.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        report["line"] = trace.tb_lineno
    if options.report.exists():
        raise FileExistsError("请使用新的验收记录位置。")
    atomic(options.report, report)
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
