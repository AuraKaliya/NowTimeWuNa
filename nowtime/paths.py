"""安装脚本和应用共用的本机模型与第三方库目录。"""

import json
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


MODEL_ROOT, LIBRARY_ROOT = load_paths(ROOT)
