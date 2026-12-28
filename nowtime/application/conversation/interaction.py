"""Session-bound local text routing. No execution privileges or network."""

from time import monotonic

from nowtime.application.ports.vision import reader
from nowtime.application.conversation import local_intent
from nowtime.core import profiles as providers
from nowtime.application.conversation.local_intent import Match


def read_command(words):
    key = "".join(words.split()).rstrip("。.!！?？")
    return key in {"识别屏幕文字", "识别窗口文字", "本机识字", "提取画面文字"}


def same_view(left, right):
    if not left or not right or left.continuity != right.continuity:
        return False
    a, b = left.snapshot, right.snapshot
    return (
        (left.title, left.rect, left.text, left.image)
        == (right.title, right.rect, right.text, right.image)
        and type(a) is type(b)
        and all(
            getattr(a, k, None) == getattr(b, k, None)
            for k in ("hwnd", "pid", "controls", "identities")
        )
    )


class Interaction:
    """One instance per authorization. OCR supplies hints, never an action."""

    def __init__(self, session):
        self.session = session
        self.reader = reader() if session.options.ocr else None
        self.failed = False
        self.mark = None
        self.until = 0

    def close(self):
        self.mark = None
        if self.reader:
            self.reader.close()

    def join(self):
        if self.reader:
            self.reader.wait_closed()

    def handles(self, words):
        frame = self.session.feed.latest(max_age=1.0) if self.session.feed else None
        return local_intent.target_name(words) or self.resolve(words, frame, final=False)

    def may_operate(self, words):
        p = self.session.options.provider
        return bool(
            p
            and p != providers.LOCAL_VISION
            and self.session.options.operate
            and not local_intent.read_only(words)
            and not read_command(words)
        )

    def resolve(self, words, frame, *, final):
        if self.session.closed.is_set():
            return None
        if read_command(words):
            if not self.reader:
                return Match("请先选择画面并启用本机 GPU 识字。")
            lines = self.reader.latest(frame)
            if not lines:
                return Match("当前没有可用的识字结果，请等画面稳定后重试。")
            return Match("\n".join(line.text for line in lines)[:3000])
        local = local_intent.resolve(words, frame, operate=self.session.options.operate, final=final)
        if local:
            return local
        name = local_intent.target_name(words)
        if name and self.reader and frame:
            hits = [
                line
                for line in self.reader.latest(frame)
                if line.label.strip().casefold() == name.casefold()
            ]
            if len(hits) > 1:
                return Match("有多处相同文字，请指定区域。")
            if hits and hits[0].score >= 0.85:
                x, y, r, b = hits[0].box
                return Match("已在预览中标出匹配的文字。", ((x + r) / 2000, (y + b) / 2000))
        return None

    def clear(self, panel):
        if self.mark:
            panel.virtual_cursor(None, "")
            self.mark = None

    def indicate(self, panel, frame, result, *, preview=False):
        if not result or not result.position or not frame:
            self.clear(panel)
            return
        self.mark = frame
        self.until = monotonic() + 3
        panel.virtual_cursor(
            result.position if frame.image else None, ("预览 · " if preview else "") + result.text
        )

    def observe(self, panel, frame, now):
        if self.reader and frame:
            self.reader.submit(frame)
            if self.reader.failed and not self.failed:
                self.failed = True
                panel.add("本机 GPU 识字不可用，仍可定位窗口控件。", "hint")
        if self.mark and (now >= self.until or (frame and not same_view(self.mark, frame))):
            self.clear(panel)
