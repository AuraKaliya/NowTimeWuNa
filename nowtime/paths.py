"""安装脚本和应用共用的本机模型与第三方库目录。"""

import json
from dataclasses import dataclass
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


PATHS = locations()
MODEL_ROOT, LIBRARY_ROOT = PATHS.models, PATHS.libraries
VERSION = (ROOT / "VERSION").read_text("utf-8-sig").strip()
