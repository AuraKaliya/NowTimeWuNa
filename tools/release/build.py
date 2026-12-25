"""由锁定输入构建 Windows x64 当前用户离线安装介质。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import inputs
import manifest

ROOT = inputs.ROOT


def git(*arguments):
    """只读取仓库已跟踪来源及当前修订。"""
    return subprocess.check_output(["git", "-C", str(ROOT), *arguments], encoding="utf-8").strip()


def row(path):
    """记录交付字节、大小与摘要。"""
    return {"size": path.stat().st_size, "sha256": inputs.sha(path)}


def compile_host(folder, setup=False, resources=()):
    """在构建目录内编译 x64 程序，嵌入维护运行库及冻结的组件描述。"""
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    target = folder / ("Setup.exe" if setup else "NowTime.exe")
    args = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
            "/optimize+", "/out:" + str(target), "/win32icon:" + str(ROOT / "assets/nowtime.ico")]
    args.extend("/reference:" + name + ".dll" for name in (
        "System.Windows.Forms", "System.Web.Extensions", "System.IO.Compression",
        "System.IO.Compression.FileSystem", "System.Drawing"))
    if setup:
        args.append("/define:SETUP")
    args.extend(f"/resource:{path},{path.name}" for path in resources)
    subprocess.run([*args, str(HERE / "Host.cs"), str(folder / "version.cs")], check=True, cwd=folder,
                   env=dict(os.environ, TEMP=str(folder), TMP=str(folder)))
    return target


def build(number, draft=False):
    """签名待审核的本机验收介质只落到新目录，禁止覆盖已有候选。"""
    version = manifest.version()
    if not 0 < number <= 65534 or version == "0.0.0":
        raise ValueError("请指定有效产品版本和构建号。")
    dirty = git("status", "--porcelain")
    if dirty and not draft:
        raise ValueError("冻结候选前请核对工作区和来源提交。")
    commit = git("rev-parse", "HEAD")
    lock = json.loads(inputs.LOCK.read_bytes())
    name = f"{version}-{number}"
    folder = ROOT / "build/release" / name
    folder.mkdir(parents=True)
    dest = folder if draft else ROOT / "dist" / name
    media = dest / f"NowTime-{version}-win-x64"
    parts = media / "components"
    parts.mkdir(parents=True)
    info = dict(version=version, build=number, commit=commit, platform="win-x64", groups={},
                signing="unsigned-local-evaluation", draft=draft, lock=inputs.sha(inputs.LOCK))
    (folder / "version.cs").write_text(
        "using System.Reflection;\n" + "".join(
            f'[assembly: Assembly{field}("{value}")]\n'
            for field, value in (("Version", f"{version}.{number}"), ("FileVersion", f"{version}.{number}"),
                                 ("InformationalVersion", version))), "utf-8")
    launcher = compile_host(folder)
    info["launcher"] = row(launcher)
    selected = git("ls-files", "-z", "--", "nowtime", "assets", "VERSION").strip("\0").split("\0")
    files = [(name, ROOT / name, None) for name in selected]
    files += [("entry.py", HERE / "entry.py", None), ("runtime.lock.json", inputs.LOCK, None)]
    app = folder / "app.zip"
    inputs.pack(files, app)
    bundled = [launcher, app]
    members = inputs.catalog(files)
    info["groups"]["app"] = dict(files=members, digest=inputs.fingerprint(members),
                                 parts=[dict(name=app.name, embedded=True, **row(app))])
    for key, spec in lock["groups"].items():
        folder_in = inputs.CACHE / spec["sha256"]
        if key == "vision-models":
            transfer = []
            for relative, item in spec["files"].items():
                source = inputs.MODEL_ROOT / relative
                target = parts / (key + "-" + spec["sha256"][:12]) / source.name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(source, target)
                if row(target) != item:
                    raise ValueError(relative)
                transfer.append(dict(name=target.relative_to(parts).as_posix(), target=relative, **item))
            members = spec["files"]
        else:
            archive = folder_in / (key + ".zip")
            index = json.loads((folder_in / "index.json").read_bytes())
            members = index["files"]
            if inputs.fingerprint(members) != spec["sha256"] or inputs.sha(archive) != index["sha256"]:
                raise ValueError("请重新准备输入 " + key)
            if key == "kit":
                kit = archive
                continue
            if key in ("main", "voice"):
                bundled.append(archive)
                transfer = [dict(name=archive.name, embedded=True, size=archive.stat().st_size,
                                 sha256=index["sha256"])]
            else:
                target = parts / f"{key}-{spec['sha256'][:12]}-win-x64.zip"
                shutil.copyfile(archive, target)
                if inputs.sha(target) != index["sha256"]:
                    raise ValueError(key)
                transfer = [dict(name=target.name, size=target.stat().st_size, sha256=index["sha256"])]
        info["groups"][key] = dict(files=members, digest=spec["sha256"], parts=transfer)
        print(key, flush=True)
    catalog = folder / "catalog.json"
    catalog.write_bytes(inputs.canonical(info))
    host = compile_host(folder, True, [kit, catalog, HERE / "installer.py"])
    package = media / f"NowTime-{version}-win-x64-Setup.exe"
    with package.open("xb") as output:
        with host.open("rb") as source:
            shutil.copyfileobj(source, output)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as payload:
            for member in bundled:
                payload.write(member, member.name)
    (media / "发布说明.md").write_text(
        f"# NowTime {version} · Windows x64 · 本机验收构建 {number}\n\n"
        "本机验收专用。未签名，组件与角色的外部分发审核尚未完成，请勿分发。\n\n"
        f"运行同目录 NowTime-{version}-win-x64-Setup.exe，选择当前用户有写权限的位置。基础功能与语音离线安装。"
        "GPU 选项从相邻 components 目录读取。保留这些文件用于修复。"
        "在程序目录双击 NowTime.exe。退出程序后再次打开安装器即可检查、更改组件、修复、回退或卸载。"
        "个人设置与已复用的外部资源保留。现有位置由安装记录沿用。\n", "utf-8")
    if not draft:
        if git("status", "--porcelain") or git("rev-parse", "HEAD") != commit:
            raise RuntimeError("构建期间源码发生变化。")
        receipt = dest / "交付清单.json"
        digest = manifest.create(media, receipt, number, commit)
        manifest.verify(media, receipt, digest)
        (dest / "候选摘要.txt").write_text(digest + "\n", "ascii")
        print(digest, flush=True)
    print(package)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", required=True, type=int)
    parser.add_argument("--draft", action="store_true")
    options = parser.parse_args()
    build(options.build, options.draft)
