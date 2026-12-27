"""本地参考资料。只产生可审阅的纯文本提纲，永远不进入命令、审批和模型消息。"""

from dataclasses import asdict, dataclass, replace
from io import BytesIO
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from nowtime.application.ports import settings
from nowtime.application.ports.registry import resolve
from nowtime.application.skills.library import normalize, similarity
from nowtime.core.observation import DesktopError

LIMIT = 64
BYTES = 2 * 1024 * 1024
KINDS = ("手工", "文档", "教程字幕", "示例模型")
SIZES = {"name": 70, "software": 48, "version": 24, "category": 48, "purpose": 360,
         "steps": 2400, "check": 500, "limits": 500}
PRIVATE = re.compile(r"(?i)(?:sk-[A-Za-z0-9_-]{14,}|(?:password|api[_-]?key|access[_-]?token|密码|密钥)\s*[:=：]|"
                     r"-----BEGIN [A-Z ]*PRIVATE KEY-----|[A-Z]:[\\/]|\\\\[^\s\\]+\\)")


@dataclass(frozen=True)
class Reference:
    """适用性、做法、验收、失败处理和来源独立保存，缺少的条件留给用户补充。"""

    name: str = ""
    software: str = ""
    version: str = ""
    category: str = ""
    purpose: str = ""
    steps: str = ""
    check: str = ""
    limits: str = ""
    source: str = "手工"
    revision: int = 1

    def validate(self):
        """个人路径和凭据不得写入资料。"""
        for field, limit in SIZES.items():
            value = getattr(self, field)
            if (not isinstance(value, str) or len(value) > limit or PRIVATE.search(value)
                    or any(not ch.isprintable() and ch != "\n" for ch in value)):
                raise DesktopError("请移除路径、凭据、控制字符或过长内容。")
        if (not normalize(self.name) or not self.software.strip() or not self.steps.strip()
                or self.source not in KINDS or type(self.revision) is not int or not 1 <= self.revision < 1000000):
            raise DesktopError("请填写标题、适用软件和步骤。")
        return self

    def text(self):
        """只供本机纯文本控件显示。"""
        return "\n".join(v for v in (
            f"仅供参考 · {self.software} {self.version} · {self.name}",
            self.purpose, self.steps,
            "核验 · " + self.check if self.check else "核验方法待补充",
            "限制 · " + self.limits if self.limits else "") if v)

    def applies(self, cap):
        """未指定版本时仅作为通用资料，指定版本时以分段数字精确比对。"""
        if not cap or normalize(self.software) != normalize(cap.provider):
            return False
        return self.version in ("", str(cap.version[0]), ".".join(map(str, cap.version)))


def records(cfg):
    """跳过无法理解的资料，不将其当作可执行项目。"""
    for raw in cfg.references[:LIMIT]:
        try:
            if isinstance(raw, dict) and set(raw) == set(SIZES) | {"source", "revision"}:
                yield Reference(**raw).validate()
        except (TypeError, DesktopError):
            continue


def find(cfg, query, cap=None):
    """按软件和版本筛选，标题、分类、步骤和验收均可检索。"""
    results = []
    for item in records(cfg):
        if cap and not item.applies(cap):
            continue
        score = similarity(query[:400], item.name, item.category + item.text()) if query else 1
        if score:
            results.append((score, item))
    return tuple(item for _,item in sorted(results, key=lambda x:-x[0]))


def change(owner, old, new):
    """保存经用户审阅的提纲，不留原件、文件位置或读取历史。"""
    rows = owner.cfg.references.copy()
    if old:
        if rows.count(asdict(old)) != 1:
            raise DesktopError("旧版本不存在或不唯一，请重新打开。")
        rows.remove(asdict(old))
    if new:
        new = replace(new, revision=old.revision+1 if old else 1).validate()
        if len(rows) >= LIMIT:
            raise DesktopError("资料库已满，请先清理不需要的资料。")
        if any(isinstance(r, dict) and all(
                isinstance(r.get(k),str) and normalize(r[k]) == normalize(getattr(new,k))
                for k in ("name", "software", "version")) for r in rows):
            raise DesktopError("已有同一软件和版本的同名资料，请选择原条目更新。")
        rows.insert(0, asdict(new))
    try:
        settings.save(replace(owner.cfg, references=rows), owner.prefs_path)
    except OSError as exc:
        raise DesktopError("资料写入失败，原有内容已保留。") from exc
    owner.cfg.references = rows
    return new


def _document(data):
    """只读取 Word 正文，不解压附件、关系文件、宏或外部链接。"""
    with ZipFile(BytesIO(data)) as source:
        entry = source.getinfo("word/document.xml")
        if entry.file_size > BYTES or entry.flag_bits & 1:
            raise DesktopError("文档正文过大或已加密。")
        xml = source.read(entry).decode("utf-8-sig")
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise DesktopError("不支持带实体声明的资料。")
    root = ElementTree.fromstring(xml)
    return "\n".join("".join(txt.text or "" for txt in p.iterfind(".//{*}t")) for p in root.iterfind(".//{*}p"))


def outline(text, source="文档"):
    """按标题和章节提炼动作、检查项与注意事项，保留原顺序并提示遗漏。"""
    text = text.replace("\r\n","\n").replace("\r","\n")
    blocks = {k:[] for k in ("purpose","steps","check","limits")}
    key, heading, fenced = "steps", "", False
    sections = {"purpose":r"用途|目的|适用条件|前提|准备|目标|条件|prerequisites?|purpose",
                "steps":r"步骤|操作|操作步骤|流程|方法|steps?|procedure",
                "check":r"检查|验证|验收|核验|完成标准|预期结果|verify|check|expected result",
                "limits":r"限制|注意事项|注意|失败处理|排错|风险|警告|warnings?|limitations?"}
    omitted = False
    for raw in text.splitlines():
        if raw.lstrip().startswith(("```","~~~")):
            fenced, omitted = not fenced, True
            continue
        line = " ".join(raw.strip().split())
        if fenced or not line or line == "WEBVTT":
            continue
        if source == "教程字幕" and (line.isdecimal() or "-->" in line):
            continue
        if PRIVATE.search(line):
            omitted = True
            continue
        line = re.sub(r"\[([^\[\]]{1,512})\]\([^)]+\)", r"\1",line)
        line = re.sub(r"^(?:#+\s*|[-*+]\s+|\d+[.、)]\s*)","",line).strip("* ")
        if not line:
            continue
        for field, pattern in sections.items():
            title = re.fullmatch("(?:"+pattern+r")(?:\s*[：:]\s*(.*))?", line, re.I)
            if title:
                key, line = field, title[1] or ""
                break
        else:
            if not heading and raw.startswith("# "):
                heading = line
                continue
        if line and (not blocks[key] or blocks[key][-1] != line):
            blocks[key].append(line)
    if not blocks["steps"]:
        raise DesktopError("缺少可供审阅的正文步骤。")
    values = {}
    for kind, lines in blocks.items():
        result = "\n".join(lines)
        omitted |= len(result) > SIZES[kind]
        values[kind] = result[:SIZES[kind]]
    title = heading or blocks["steps"][0]
    return Reference(name=title[:70],source=source,**values), omitted or len(title)>70


def load(path):
    """仅读取用户选择的一份本地资料。示例格式由已注册适配器进行静态分析。"""
    file = Path(path)
    suffix = file.suffix.lower()
    try:
        if (str(file).startswith("//") or str(file).startswith("\\\\")
                or str(file.resolve()).startswith("\\\\") or not file.is_file() or file.stat().st_size > BYTES):
            raise DesktopError("请选择不超过 2 MiB 的本地普通文件。")
        with file.open("rb") as stream:
            data = stream.read(BYTES+1)
        if len(data) > BYTES:
            raise DesktopError("资料过大。")
        if suffix == ".docx":
            return outline(_document(data))
        if suffix in (".txt",".md",".srt",".vtt"):
            kind = "教程字幕" if suffix in (".srt",".vtt") else "文档"
            return outline(data.decode("utf-8-sig"),kind)
        for provider in resolve("actions").objects.plugins:
            readers = getattr(provider,"references",{})
            if suffix in readers:
                return Reference(**readers[suffix](data), software=provider.name, source="示例模型"), False
        raise DesktopError("不支持此格式。可导入文本、Markdown、Word、教程字幕或 OBJ 基础形体。")
    except (ValueError, OSError, KeyError, BadZipFile, CompressionError, EOFError,
            ElementTree.ParseError, RuntimeError, OverflowError) as exc:
        if isinstance(exc, DesktopError):
            raise
        raise DesktopError("读取失败。请检查资料格式、编码或示例结构。") from exc


def answer(owner, words):
    """公开的本机查阅入口。检索结果不放入模型或后续的动作上下文。"""
    query = re.fullmatch(r"(?:(?:查找|查看|搜索|查|检索)(当前软件|当前窗口)?(?:学习资料|资料库|参考资料|资料|教程)"
                         r"|资料库[ ：:])[ ：:]*(.*)", words.strip().rstrip("。？?"))
    if not query:
        return False
    if owner.busy or owner.pending or owner.working:
        owner.hold()
    owner.panel.add(words, "user")
    cap = None
    if query[1]:
        from nowtime.application.skills.run import current
        try:
            snap = current(owner)
            if len(snap.capabilities) != 1:
                raise DesktopError("请先共享一个可识别的专业窗口，或说“查资料”搜索全部软件。")
            cap, = snap.capabilities
        except DesktopError as exc:
            owner.panel.add(str(exc), "hint")
            return True
    items = find(owner.cfg, query[2], cap)
    if not items:
        owner.panel.add("本机尚无匹配资料。可用「资料学习」导入或整理。", "hint")
        return True
    note = items[0].text()
    if cap:
        note = f"按 {cap.provider} {'.'.join(map(str, cap.version))} 筛选\n" + note
    if len(items) > 1:
        note += "\n还找到 · " + "、".join(v.name for v in items[1:4])
    owner.panel.add(note, "hint")
    return True
