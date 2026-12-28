"""Non-secret device preferences. Transcripts, audio and UI observations stay in memory."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from nowtime.paths import PATHS
from nowtime.paths import ROOT as ROOT
from nowtime.adapters.models.compatible import PRESETS, validate
from nowtime.core.profiles import Provider, ProviderError

DEFAULT_MODEL = ROOT / "assets" / "Wuna" / "Wuna.model3.json"
PREFS = PATHS.data / "settings.json"


@dataclass
class Settings:
    profiles: list[Provider] = field(default_factory=lambda: PRESETS.copy())
    active: int = 0
    character: str = ""
    size: int = 388
    pos: list[int] | None = None
    native_engine: int = 0
    pointer_mode: str = "desktop"
    routines: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    references: list = field(default_factory=list)
    skill_versions: list = field(default_factory=list)
    skill_results: list = field(default_factory=list)

    @property
    def provider(self):
        return self.profiles[self.active]

    @property
    def path(self):
        return Path(self.character) if self.character else DEFAULT_MODEL

    @property
    def name(self):
        return "乌娜" if self.path == DEFAULT_MODEL else self.path.name[:-12][:20] or "小伴"

    def save(self, path=PREFS):
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), "utf-8")
        pending.replace(path)

    @classmethod
    def load(cls, path=PREFS):
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text("utf-8"))
            data["profiles"] = [Provider(**d) for d in data["profiles"]]
            data.pop("read_aloud", None)
            data.pop("headphones", None)
            cfg = cls(**data)
            if not isinstance(cfg.routines, list):
                cfg.routines = []
            if not isinstance(cfg.skills, list):
                cfg.skills = []
            if not isinstance(cfg.skill_versions, list):
                cfg.skill_versions = []
            if not isinstance(cfg.skill_results, list):
                cfg.skill_results = []
            if not isinstance(cfg.references, list):
                cfg.references = []
            if cfg.pointer_mode not in ("desktop", "preview", "hidden"):
                cfg.pointer_mode = "desktop"
            from nowtime.adapters.models.live.protocol import ENGINES

            # 延续已保存的千问编号 1 至 4，0 表示未选择，停用的服务不能自动改选。
            if type(cfg.native_engine) is not int or not 0 <= cfg.native_engine <= len(ENGINES):
                cfg.native_engine = 0
            for p in cfg.profiles:
                validate(p)
            if (
                type(cfg.active) is not int
                or type(cfg.size) is not int
            ):
                raise TypeError("Invalid setting type")
            if not 0 <= cfg.active < len(cfg.profiles) or not 200 <= cfg.size <= 900:
                raise ValueError()
            if cfg.pos is not None and (len(cfg.pos) != 2 or not all(type(n) is int for n in cfg.pos)):
                cfg.pos = None
            if not isinstance(cfg.character, str):
                raise TypeError("Invalid model path")
            return cfg
        except (
            ValueError,
            ProviderError,
            IndexError,
            TypeError,
            OSError,
            KeyError,
            AttributeError,
        ) as exc:
            raise ValueError("设置文件异常，请检查 data/settings.json。") from exc


def read_checkpoints(prefs):
    """用户打开检查点时才读取，与普通偏好和自动保存分开。"""
    path = prefs.with_name("task-checkpoints.json")
    if not path.exists():
        return []
    if path.stat().st_size > 512_000:
        raise ValueError("检查点文件过大。")
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, list) or len(data) > 24:
        raise ValueError("检查点格式无效。")
    return data


def write_checkpoints(prefs, previous, items):
    """在同一目录原子替换。拒绝覆盖审阅期间被别处更改的记录。"""
    if len(items) > 24:
        raise ValueError("已保存 24 个检查点，请先删除不再需要的记录。")
    path = prefs.with_name("task-checkpoints.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(items, ensure_ascii=False, indent=2)
    if read_checkpoints(prefs) != previous:
        raise ValueError("检查点已更改，请重新打开。")
    pending = path.with_suffix(".tmp")
    pending.write_text(body, "utf-8")
    pending.replace(path)


def validate_rig(path):
    if not path.name.lower().endswith(".model3.json"):
        raise ValueError("请选择 Cubism 的 .model3.json 文件。")
    ref = json.loads(path.read_text("utf-8-sig"))["FileReferences"]
    files = [ref["Moc"], *ref["Textures"]]
    if len(files) < 2:
        raise ValueError("模型没有贴图。")
    files += [ref[k] for k in ("Physics", "Pose", "UserData") if k in ref]
    files += [motion["File"] for group in ref.get("Motions", {}).values() for motion in group]
    files += [exp["File"] for exp in ref.get("Expressions", [])]
    for name in files:
        f = (path.parent / name).resolve()
        if not f.is_relative_to(path.parent.resolve()) or not f.is_file():
            raise ValueError("模型资源不完整，请使用同一目录内的完整模型包。")
    with (path.parent / files[0]).open("rb") as f:
        if f.read(4) != b"MOC3":
            raise ValueError("无法识别模型的 .moc3 文件。")
