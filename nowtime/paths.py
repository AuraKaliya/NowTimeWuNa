"""安装脚本和应用共用的本机模型与第三方库目录。"""

import json
import sys
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_paths(project: Path) -> tuple[Path, Path]:
    """优先读取本机配置，相对路径始终以项目根目录为基准。"""
    source = project / "data" / "paths.json"
    if not source.is_file():
        source = project / "paths.default.json"
    values = json.loads(source.read_text(encoding="utf-8-sig"))

    def directory(key: str) -> Path:
        """拒绝空路径和依赖当前盘符或当前目录的半绝对路径。"""
        value = values.get(key) if isinstance(values, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{source} 缺少有效的 {key}")
        path = Path(value)
        if path.anchor and not path.is_absolute():
            raise ValueError(f"{source} 中的 {key} 必须使用完整绝对路径或项目相对路径")
        return (project / path).resolve()

    return directory("model_root"), directory("library_root")


@dataclass(frozen=True)
class Locations:
    """安装组合绑定的只读路径，运行期间不读取另一版本的激活指针。"""

    data: Path
    cache: Path
    models: Path
    libraries: Path
    ocr_models: Path
    ocr_runtime: Path
    vision_models: Path
    instance: str
    features: tuple[str, ...] = ()
    installed: bool = False
    work_session: int | None = None
    guest: bool = False


def locations(root=ROOT):
    """安装模式使用安装器冻结的组合，开发模式继续使用本机目录声明。"""
    record = root / "layout.json"
    if not record.is_file():
        models, libraries = load_paths(root)
        return Locations(root / "data", root / "build", models, libraries, models,
                         root / "build" / "ocr-venv", models, "NowTime.DesktopCompanion.1")
    selection = json.loads(record.read_bytes())
    if selection["format"] != 1 or Path(selection["app"]).resolve() != root.resolve():
        raise ValueError("安装位置与当前应用版本不一致，请修复。")

    def path(name):
        """拒绝缺失和相对位置，不回退到工作区。"""
        value = Path(selection[name])
        if not value.is_absolute():
            raise ValueError("安装路径无效，请修复。")
        return value

    user = path("data")
    scope = sha256(str(user.resolve()).casefold().encode()).hexdigest()[:24]
    return Locations(user / "data", user / "cache", path("voice"), path("vision-runtime"),
                     path("ocr-models"), path("ocr-runtime"), path("vision-models"),
                     "NowTime.Installed." + scope, tuple(selection["features"]), True)


def work_paths(paths, expected, current, console):
    """仅本进程所在的非控制台会话可选择隔离配置。编号不能用来跨会话操作。"""
    if (type(current) is not int or not 0 < current < 0xFFFFFFFF or str(current) != expected
            or console in (0, 0xFFFFFFFF, current)):
        raise ValueError("工作桌面编号不符或仍在主桌面，已停止启动。")
    suffix = f"workspace-{current}"
    return replace(paths, data=paths.data / suffix, cache=paths.cache / suffix,
                   instance=paths.instance + "." + suffix, work_session=current)


def guest_paths(paths, current, console):
    """独立目录只标识启动角色。实际授权还要验证虚拟机、宿主和实时配对。"""
    if (paths.installed or paths.work_session is not None or type(current) is not int
            or type(console) is not int or not 0 < current == console < 0xFFFFFFFF):
        raise ValueError("虚拟机工作端只支持来宾中的本地开发版控制台。")
    suffix = f"guest-{current}"
    return replace(paths, data=paths.data / suffix, cache=paths.cache / suffix,
                   instance=paths.instance + "." + suffix, work_session=current, guest=True)


def active_paths(paths, args):
    """没有显式工作会话选项时沿用原有单实例和目录，不查询桌面。"""
    if not any(arg.partition("=")[0] in ("--work-session", "--workspace-agent", "--vm-agent") for arg in args):
        return paths
    agent = tuple(args) == ("--workspace-agent",)
    guest = tuple(args) == ("--vm-agent",)
    if not guest and not agent and (len(args) != 2 or args[0] != "--work-session" or not args[1].isdecimal()):
        raise ValueError("请单独使用 --workspace-agent 或指定 --work-session 和会话编号。")
    import ctypes
    import os

    kernel = ctypes.WinDLL("kernel32")
    kernel.WTSGetActiveConsoleSessionId.restype = ctypes.c_uint32
    session = ctypes.c_uint32()
    if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise ValueError("无法读取本进程的会话编号。")
    if guest:
        return guest_paths(paths, session.value, kernel.WTSGetActiveConsoleSessionId())
    expected = str(session.value) if agent else args[1]
    return work_paths(paths, expected, session.value, kernel.WTSGetActiveConsoleSessionId())


PATHS = active_paths(locations(), sys.argv[1:])
MODEL_ROOT, LIBRARY_ROOT = PATHS.models, PATHS.libraries
VERSION = (ROOT / "VERSION").read_text("utf-8-sig").strip()
