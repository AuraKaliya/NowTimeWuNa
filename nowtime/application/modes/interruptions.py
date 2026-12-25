"""Local cues for deciding whether to yield the floor during assistant speech.

The caller keeps listening while the assistant's volume is lowered. This module
never grants permission to continue a desktop action or commits a transcript.
"""

from __future__ import annotations

import re
from unicodedata import normalize

# Measure speech only, excluding decoder and GUI delays. For a sustained
# interjection, favor yielding even if the transcript looks like an assent.
_MAX_CUE_SECONDS = 1.6

# Match whole listener cues. "对了", "继续点击", "right now" and "嗯但是"
# all have additional content, even though their first partial is a cue.
_ZH = frozenset(
    "嗯 嗯哼 唔 哦 噢 啊 对 对的 对啊 对呀 是 是呀 是啊 是的 没错 "
    "好 好的 好啊 好呀 行 可以 明白 明白了 知道了 了解 我在听 "
    "你说 你说吧 你接着说 继续 请继续 继续说 继续讲 你继续 你继续说 你继续讲 你继续说吧 说下去".split()
)
_EN = frozenset(
    "mm mmm hmm mhm mmhm mmhmm uhhuh aha yeah yep yes yup right exactly "
    "ok okay sure gotit isee goon goahead continue keepgoing imlistening".split()
)
_REPEATED = {"嗯", "唔", "哦", "对", "是", "好", "行", "yes", "yeah", "ok", "okay", "right"}
_CUES = _ZH | _EN | {word * n for word in _REPEATED for n in (2, 3)}
# Common brief combinations, e.g. "嗯嗯，你继续" and "OK, go on".
_LEADS = ("嗯嗯", "嗯", "哦", "啊", "好", "好的", "对", "ok", "okay", "yeah", "yes")
_PREFIXES = {cue[:i] for cue in _CUES for i in range(1, len(cue))}
# Yield on a one-syllable veto or a change of subject. "对了" also happens
# to be a possible prefix of "对，了解", so explicit intent takes priority.
_TAKE_FLOOR = frozenset("停等别不错改换慢先听喂") | {"no", "对了", "好了"}
_TAG = re.compile(
    r"[\[<【(]\s*(?:noise|music|laughter|cough|silence|unk|blank|噪音|噪声|笑声|咳嗽|静音|杂音)\s*[\]>】)]"
)
_SEPARATOR = re.compile(r"[\W_]+")
_HESITATION = {"uh", "um", "erm", "呃", "呃呃", "额"}


def _matches(word: str, choices: set[str] | frozenset[str]) -> bool:
    # Consume at most one lead; never discard arbitrary filler in the middle.
    return word in choices or any(
        word.startswith(lead) and word[len(lead) :] in choices for lead in _LEADS
    )


def classify(text: str, *, final: bool, duration: float) -> str:
    """Return 'wait', 'backchannel' or 'interrupt' for the latest ASR hypothesis.

    Duration is seconds of near-end speech. Pass the recognizer's latest
    complete hypothesis on every revision, never concatenated partials.
    'wait' on empty/noisy final input means there is no new instruction.
    """
    spoken = _TAG.sub("", normalize("NFKC", text).casefold())
    word = _SEPARATOR.sub("", spoken)
    if not word:
        return "wait"
    if "?" in spoken or word in _TAKE_FLOOR:
        return "interrupt"
    if word in _HESITATION:
        return "wait"
    if 0 <= duration <= _MAX_CUE_SECONDS:
        if _matches(word, _CUES):
            return "backchannel" if final else "wait"
        if not final and (_matches(word, _PREFIXES) or len(word) == 1):
            return "wait"
    return "interrupt"
