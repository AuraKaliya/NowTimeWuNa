"""Resolve short commands against one authorized observation. Never dispatch input."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from time import monotonic

from nowtime.application.ports.registry import resolve as service
from nowtime.core import observation as watch
from nowtime.application.conversation import turns
from nowtime.application.actions.evidence import advice_only

_CHECKBOX = 50002
_TOGGLE = r"(取消勾选|取消选中|勾选|选中|勾上)"
_POINT = r"(?:指出|标出|圈出|高亮|标记)"
_WAIT = r"(?:等等|等一下)[，,…。. ]*"
_UNKNOWN = "未能确认勾选结果，请检查当前窗口。没有重复操作。"


def _compact(text):
    # Bilingual ASR may put spaces between Chinese characters. Preserve the
    # spaces in English names (e.g. Word Wrap) and all negations/punctuation.
    return re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])", "", text.strip())


def _label(value):
    value = value.strip()
    if value[:1] + value[-1:] in ("「」", "“”", '""', "‘’", "『』"):
        value = value[1:-1].strip()
    return value if re.fullmatch(r"[\w .+\-]{1,80}", value) else ""


def _parse(text):
    if not text or len(text) > 128:
        return "", ""
    text = re.sub(r"^(?:请 *)?(?:帮我 *)?", "", _compact(text))
    # A correction may request a marker, but never infer its name from an
    # earlier turn. ASR output doesn't always include pause punctuation.
    if hit := re.fullmatch(
        rf"(?:不要|别)?{_TOGGLE}(.+?)[，,…。. ]*(?:{_WAIT})?只{_POINT}(?:来|位置)[。！!]?", text
    ):
        return "locate", _label(hit[2])
    if hit := re.fullmatch(rf"(?:{_WAIT})?只?{_POINT}(.+?)[。！？?!]?", text):
        if hit[1].rstrip("。！？?!") in ("来", "位置"):
            return "", ""
        return "locate", _label(hit[1])
    question = text.removeprefix("问").lstrip()
    if hit := re.fullmatch(r"(.+?)(?:在哪里|在哪儿|在哪)[。？?]?", question):
        return "locate", _label(hit[1])
    if hit := re.fullmatch(
        r"(.+?)(?:(?:是否|有没有)已?(?:勾选|选中|打开)|(?:勾选|选中|打开)了吗)[。？?]?", question
    ):
        return "state", _label(hit[1])
    if hit := re.fullmatch(r"是否已?(?:勾选|选中)(.+?)[。？?]?", question):
        return "state", _label(hit[1])
    if hit := re.fullmatch(rf"{_TOGGLE}(.+?)[？?]", question):
        return "state", _label(hit[2])
    if hit := re.fullmatch(rf"(?:先)?(?:不要|别|不用){_TOGGLE}(.+?)[。！!]?", text):
        return "decline", _label(hit[2])
    # Only a whole imperative can request a write. Never strip a question mark
    # or look for a quoted command inside a longer instruction.
    if hit := re.fullmatch(_TOGGLE + r"(.+?)[。！!]?", text):
        verb, label = hit.groups()
    elif hit := re.fullmatch(r"(?:把|将)(.+?)" + _TOGGLE + r"[。！!]?", text):
        label, verb = hit.groups()
    else:
        return "", ""
    return verb, _label(label)


def target_name(text: str) -> str:
    """Only a location query may fall back to an OCR label, never a write."""
    kind, name = _parse(text)
    return name if kind == "locate" else ""


def read_only(text: str) -> bool:
    """Keep tool permission off even on a miss or when only pixels are available."""
    kind, _ = _parse(text)
    key = _compact(text)
    return advice_only(text) or kind in {"locate", "state", "decline"} or any(
        word in key
        for word in ("只标", "只圈", "只指", "别点", "别动", "不要点", "不要操作", "不要勾选")
    )


def _fresh(frame):
    if frame is None or frame.snapshot is None:
        return False
    snap = frame.snapshot
    return frame.rect == snap.rect and monotonic() - min(frame.created, snap.created) < 1.5


def _find(snap, name, *, checkbox):
    # Include disabled/blocked names when checking uniqueness. A status label
    # mirroring the checkbox isn't a second checkbox.
    key = name.casefold()
    return [
        (i, node)
        for i, node in enumerate(snap.controls, 1)
        if (not checkbox or node.role == _CHECKBOX) and _compact(node.name).casefold() == key
    ]


def _identity(snap, action, *, read_only=False, after=0.0):
    """Rebind the global control on this frame. Local indices may be reordered."""
    try:
        target = watch._control(snap, action)
        window, local = service("displays").bind(snap, action)
        node = watch._control(window, local)
    except (watch.DesktopError, IndexError):
        return None
    # Window groups translate boxes into the combined preview, but must keep
    # every other property of the mapped client control intact.
    if (
        not window.hwnd
        or not window.pid
        or window.created <= after
        or replace(node, box=target.box) != target
        or not service("displays").contained(target.box, snap.rect)
        or not service("displays").contained(node.box, window.rect)
    ):
        return None
    if not read_only and (
        node.role != _CHECKBOX
        or type(node.checked) is not bool
        or not service("observation").auto_allowed(window, local)
    ):
        return None
    return (
        type(snap),
        getattr(snap, "monitor", None),
        getattr(snap, "source", None),
        getattr(snap, "identities", None),
        window.hwnd,
        window.pid,
        window.title,
        node.runtime_id,
        node.name,
    )


@dataclass(frozen=True)
class Match:
    text: str
    position: tuple[float, float] | None = None
    plan: turns.Plan | None = field(default=None, repr=False)
    _version: int = 0
    _target_id: int = 0

    def verify(self, frame: watch.Frame | None, *, after: float) -> str:
        """Return a terminal receipt, including on failure. Never issue a retry."""
        if not self.plan or not _fresh(frame) or frame.version <= self._version:
            return _UNKNOWN
        old, action = self.plan.snapshot, self.plan.action
        new = frame.snapshot
        if action != {"type": "click", "id": self._target_id} or not old.created <= after < min(
            frame.created, new.created
        ):
            return _UNKNOWN
        expected = _identity(old, action)
        if expected is None:
            return _UNKNOWN
        before = watch._control(old, action)
        hits = _find(new, _compact(before.name), checkbox=True)
        if len(hits) != 1:
            return _UNKNOWN
        i, node = hits[0]
        if _identity(new, {"type": "click", "id": i}, after=after) != expected:
            return _UNKNOWN
        if node.checked == before.checked:
            return _UNKNOWN
        return "已核对，当前已勾选。" if node.checked else "已核对，当前未勾选。"


def resolve(
    text: str, frame: watch.Frame | None, *, operate: bool = False, final: bool = False
) -> Match | None:
    """None delegates to normal routing. Only a final, authorized request may yield a Plan."""
    kind, name = _parse(text)
    if not name or not _fresh(frame):
        return None
    if kind == "decline":
        return Match("收到，不更改勾选状态。")
    snap = frame.snapshot
    matches = _find(snap, name, checkbox=kind != "locate")
    if not matches:
        # A same-named button or mirror label is not a fallback for a checkbox.
        # "选中" also addresses Explorer items, which use the normal tool route.
        if kind not in ("locate", "选中", "取消选中") and _find(snap, name, checkbox=False):
            return Match("没有找到同名的复选框，请核对目标。")
        return None
    if len(matches) != 1:
        return Match("有多个同名控件，请指定目标。")
    i, node = matches[0]
    action = {"type": "click", "id": i}
    if _identity(snap, action, read_only=True) is None:
        return Match("该控件不可用，请手动核对。")
    x, y = node.center
    left, top, right, bottom = snap.rect
    pos = ((x - left) / max(1, right - left - 1), (y - top) / max(1, bottom - top - 1))
    if kind == "locate" or final is not True:
        horizontal = ("左", "", "右")[min(2, int(pos[0] * 3))]
        vertical = ("上", "", "下")[min(2, int(pos[1] * 3))]
        area = horizontal + vertical + "方" if horizontal or vertical else "中间"
        return Match(f"「{name}」在共享区域的{area}。", pos)
    if type(node.checked) is not bool:
        return Match("无法确认该复选框的当前状态。", pos)
    if kind == "state" or node.checked == (not kind.startswith("取消")):
        return Match("当前已勾选。" if node.checked else "当前未勾选。", pos)
    if operate is not True or advice_only(text):
        return Match("当前只读，未更改勾选状态。", pos)
    if service("observation").auto_allowed(snap, action) and _identity(snap, action) is not None:
        plan = turns.Plan(snap, action, service("observation").describe(snap, action))
        return Match("已定位复选框。", pos, plan, frame.version, i)
    return Match("未能核验可操作的显示选项，请手动处理。", pos)


def mentioned(words, frame, after):
    """只读提取当前画面被提及的控件及其状态，不能生成计划或复用为动作参数。"""
    if not _fresh(frame) or frame.snapshot.created <= after:
        return None
    snap = frame.snapshot
    utterance = _compact(words).casefold()
    hits = []
    for index, node in enumerate(snap.controls, 1):
        label = _compact(node.name).casefold()
        if 2 <= len(label) <= 100 and label in utterance:
            hits.append((index, node, label))
    # 选择最后提及的完整名称。同一结尾优先完整长名称，重名不猜。
    if not hits:
        return None
    index, node, label = max(hits, key=lambda hit: (utterance.rfind(hit[2]) + len(hit[2]), len(hit[2])))
    if sum(key == label for _, _, key in hits) != 1:
        return None
    if _identity(snap, {"type": "click", "id": index}, read_only=True, after=after) is None:
        return None
    state = ""
    for value, yes, no in ((node.checked, "已勾选", "未勾选"), (node.selected, "已选中", "未选中"),
                           (node.expanded, "已展开", "未展开")):
        if type(value) is bool:
            state = " · " + (yes if value else no)
            break
    x, y = node.center
    left, top, right, bottom = snap.rect
    pos = ((x - left) / max(1, right - left - 1), (y - top) / max(1, bottom - top - 1))
    return Match("画面中提到的「" + node.name.strip()[:60] + "」" + state, pos)
