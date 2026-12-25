"""Offline Qt integration for DeepSeek duplex. Only a disposable Win32 fixture is observable."""

from tests.support.offline import offline
from tests.support.qt import title, until
import os
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import win32api
import win32con
import win32gui as gui
import win32process
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.application.modes import duplex as deep_link
from nowtime.adapters.models import tool_calls as deep_model
from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.application.conversation import turns
from nowtime.ui.controller import Companion
from nowtime.ui.dialogs import DeepPicker
from nowtime.ui.pet import live2d
from nowtime.adapters.settings import Settings
from nowtime.ui.style import STYLE


class SilentAudio:
    def __init__(self, emit, headphones, *, adaptive=False, observer=None, input_only=False):
        self.input_only = input_only
        self.ducked = False
        self.adaptive = adaptive
        self.emit = emit
        self.pending = self.closed = False
        self.blocks = 0

    def start(self):
        self.emit("listening", True)

    def set_muted(self, muted):
        self.muted = muted

    def play(self, data):
        assert not self.closed and not self.muted and data
        self.blocks += 1
        self.pending = True
        self.emit("speaking", True)

    def duck(self, enabled):
        self.ducked = enabled

    def stop_playback(self):
        self.ducked = False
        if self.pending:
            self.pending = False
            self.emit("speaking", False)

    def close(self):
        self.closed = True

    def wait_closed(self, timeout):
        return self.closed


class SilentSpeaker:
    def __init__(self, emit, voice):
        self.emit = emit
        self.voice = voice
        self.pending = self.closed = False
        self.spoken = []
        self.hidden = None
        self.prepared = False
        self.reused = 0

    def prepare(self):
        assert not self.closed and not self.pending
        self.prepared = True

    def speculate(self):
        self.hidden = []
        return True

    def commit_preview(self):
        if self.hidden is None:
            return False
        pieces, self.hidden = self.hidden, None
        self.begin()
        for part in pieces:
            if part is None:
                self.finish()
            else:
                self.feed(part)
        return True

    def begin(self):
        assert not self.closed and not self.pending
        self.reused += int(self.prepared)
        self.prepared = False
        self.pending = True

    def feed(self, text):
        if self.hidden is not None:
            self.hidden.append(text)
            return
        assert self.pending
        self.spoken.append(text)
        self.emit("pcm", bytes(480))

    def finish(self):
        if self.hidden is not None:
            self.hidden.append(None)
            return
        assert self.pending
        self.pending = False
        self.emit("done", None)

    def stop(self):
        self.pending = self.prepared = False
        self.hidden = None

    def close(self):
        self.closed = True

    def wait_closed(self, timeout):
        return self.closed


def answer(req, *parts):
    for text in parts:
        req.post("chunk", text)
    req.post("finish", "".join(parts))


def propose(req, name):
    snap = req.frame.snapshot
    ident = next(i for i, node in enumerate(snap.controls, 1) if node.name == name and node.enabled)
    action = {"type": "click", "id": ident}
    plan = turns.Plan(snap, action, desktop.describe(snap, action))
    req.post("proposal", plan)
    return plan


def exercise(c, hwnd, pid, checked):
    w = c.panel
    requests = []

    def run(frame, history, question, dialogue, steps, operate, stop, post, *, channel=None):
        requests.append(
            SimpleNamespace(
                frame=frame,
                history=history,
                question=question,
                dialogue=dialogue,
                steps=steps,
                operate=operate,
                stop=stop,
                post=post,
            )
        )

    def take(words):
        until(lambda: bool(requests), 5)
        req = requests.pop(0)
        assert req.question == words and not req.stop.is_set()
        if c.session.feed:
            assert req.operate and req.frame.image
            assert (req.frame.snapshot.hwnd, req.frame.snapshot.pid) == (hwnd, pid)
        else:
            assert not req.operate and req.frame is None and not req.history
        return req

    def pick(window, early, adaptive):
        dlg = c.modal
        assert isinstance(dlg, DeepPicker)
        dlg.text_reply.setChecked(False)  # Exercise the legacy synthesized speech contract here.
        assert (
            dlg.source.currentIndex() == 0 and not dlg.mode.isEnabled() and not dlg.alerts.isEnabled()
        )
        if window:
            dlg.source.setCurrentIndex(1)
            assert dlg.source.currentData() == (hwnd, title, pid, 0)
            dlg.mode.setCurrentIndex(2)
            QTest.qWait(80)
            assert dlg.grab().save("build/deep-window.png")
        else:
            if early:
                assert dlg.grab().save("build/deep-picker.png")
            dlg.ok.click()
            assert dlg.isVisible() and not c.session
            dlg.voices.setCurrentIndex(1)
        dlg.early.setChecked(early)
        dlg.adaptive.setChecked(adaptive)
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture-only"}):
            dlg.ok.click()
        assert not dlg.isVisible()

    def connect(window, early=True, adaptive=False):
        QTimer.singleShot(120, lambda: pick(window, early, adaptive))
        w.deep.click()
        assert c.deep and w.mic.isChecked() and w.deep.isChecked()
        until(lambda: c.listening)
        return c.deep

    def preview(room, words):
        room.hear("onset", None)
        room.hear("partial", words)
        until(lambda: room.partial == words and c.near)
        assert not room.preview
        room.hear("quiet", None)
        return take(words)

    with patch.object(deep_model, "run", run):
        voice = connect(False)
        assert voice.speaker.voice == "tide" and not voice.s.feed
        original = w.last
        hello = preview(voice, "听得到吗")
        answer(hello, "听到", "了。")
        until(lambda: len(voice.preview.pending) == 3)
        assert w.last is original and not c.busy and not voice.s.dialogue
        assert voice.speaker.prepared and not voice.pending
        assert not voice.speaker.spoken and not voice.io.blocks and not voice.speaker.pending
        assert voice.speaker.hidden == ["听到", "了。", None]
        voice.hear("final", hello.question)
        until(lambda: c.speaking and not c.busy)
        assert voice.reused == voice.speaker.reused == voice.sent == 1 and not requests
        assert w.last.toPlainText() == "听到了。" and voice.speaker.spoken == ["听到", "了。"]
        assert c.listening and voice.io.pending and voice.first_pcm
        QTest.qWait(190)
        assert w.grab().save("build/deep-voice.png")
        print(
            "PASS voice only, key preflight, preview and speech preconnection reused, simultaneous listening"
        )

        stale = preview(voice, "说个长故事")
        stale.post("chunk", "从前")
        voice.hear("final", stale.question)
        until(lambda: c.speaking and c.busy)
        old = voice.active
        blocks = voice.io.blocks
        voice.hear("onset", None)
        assert stale.stop.is_set() and not voice.io.pending and not voice.speaker.pending
        voice.audio("pcm", bytes(480))
        assert voice.io.blocks == blocks
        voice.hear("partial", "讲讲太阳")
        voice.hear("quiet", None)
        guess = take("讲讲太阳")
        answer(guess, "错误预判")
        until(lambda: len(voice.preview.pending) == 2)
        voice.hear("final", "改讲月亮")
        correction = take("改讲月亮")
        assert guess.stop.is_set() and voice.reused == voice.speaker.reused == 2
        assert any("从前" in item["content"] for item in correction.dialogue)
        answer(stale, "过期回复")
        voice.signal.emit(old, "chunk", "排队的旧回复")
        answer(correction, "月亮绕地球转。")
        until(lambda: not c.busy)
        assert w.last.toPlainText() == "月亮绕地球转。"
        assert voice.speaker.spoken == ["听到", "了。", "从前", "月亮绕地球转。"]
        tentative = preview(voice, "开始下一个故事")
        assert voice.speaker.prepared
        w.entry.setPlainText("改成打字")
        assert tentative.stop.is_set() and not voice.speaker.prepared
        w.go.click()
        typed = take("改成打字")
        voice.hear("final", tentative.question)
        answer(typed, "继续打字。")
        until(lambda: not c.busy)
        assert not requests and not typed.stop.is_set() and w.last.toPlainText() == "继续打字。"
        w.end_live.click()
        assert not c.session and not c.deep and not c.listening and not voice.s.dialogue
        assert voice.closed.is_set() and voice.io.closed and voice.speaker.closed
        print("PASS barge-in cancels playback before Qt, rejects obsolete partial and queued replies")

        room = connect(True, adaptive=True)
        assert room.s.options.adaptive and not room.s.options.fast
        assert room.s.options.auto and room.s.options.operate and not room.s.dialogue
        until(lambda: room.s.latest_version >= 2)
        first = preview(room, "勾选显示行号")
        assert not first.dialogue and not first.steps
        first.post("chunk", "旧提议")
        propose(first, "显示行号")
        until(lambda: len(room.preview.pending) == 2)
        QTest.qWait(750)  # Longer than the automatic navigation timer.
        assert not c.pending and not c.busy and not room.speaker.spoken
        assert checked(107) == checked(106) == 0
        room.hear("final", "点击测试按钮")
        revise = take("点击测试按钮")
        assert first.stop.is_set()
        button = propose(revise, "测试按钮")
        until(lambda: c.pending is button)
        QTest.qWait(100)
        assert w.grab().save("build/deep-review.png")
        assert w.approve.isVisible() and checked(107) == 0
        room.hear("onset", None)
        assert revise.stop.is_set()
        w.approve.click()
        assert not c.working
        until(lambda: c.near and not c.pending)
        room.hear("partial", "改成自动换行")
        room.hear("quiet", None)
        toggle = take("改成自动换行")
        assert any("测试按钮" in item["content"] for item in toggle.dialogue)
        toggle.post("chunk", "准备开启换行。")
        plan = propose(toggle, "自动换行")
        until(lambda: len(room.preview.pending) == 2)
        assert not room.speaker.spoken and not c.pending
        room.hear("final", toggle.question)
        until(lambda: c.pending is plan)
        assert room.reused == 1 and room.speaker.spoken == ["准备开启换行。"]
        assert checked(106) == 0
        print("PASS speculative tools stay inert, changed final replans, onset invalidates approval")

        after = take(toggle.question)
        assert checked(106) == 1 and checked(107) == 0
        assert after.steps == [plan.summary] and after.frame.version > toggle.frame.version
        assert after.frame.created >= c.action_fence.finished_at
        assert any(n.name == "自动换行" and n.checked for n in after.frame.snapshot.controls)
        assert c.listening and room.io.pending and c.speaking
        answer(after, "自动换行已开启。")
        until(lambda: not c.busy)
        assert room.speaker.spoken == ["准备开启换行。", "自动换行已开启。"]
        assert w.last.toPlainText() == "自动换行已开启。"
        print("PASS real fixture UIA toggle, duplex playback, fresh observation and execution feedback")

        room.hear("onset", None)
        room.hear("final", "再确认一下")
        check = take("再确认一下")
        check.post("proposal", plan)  # The proposed state still says the checkbox is off.
        until(lambda: not c.busy or c.pending)
        assert check.stop.is_set() and not c.pending and checked(106) == 1
        print("PASS stale checkbox state rejected despite matching target identity")

        entered, cancelled, release = threading.Event(), threading.Event(), threading.Event()

        def blocked(snapshot, action, *, stop, **kwargs):
            assert (snapshot.hwnd, snapshot.pid) == (hwnd, pid) and kwargs["require_focus"]
            entered.set()
            if stop.wait(2):
                cancelled.set()
            release.wait(3)

        room.hear("onset", None)
        room.hear("final", "点击按钮")
        held = take("点击按钮")
        proposal = propose(held, "测试按钮")
        until(lambda: c.pending is proposal)
        with patch.object(desktop, "execute", blocked):
            try:
                w.approve.click()
                until(entered.is_set, 2)
                room.hear("onset", None)
                assert cancelled.wait(1) and not c.action_fence.released.is_set()
                room.hear("final", "检查当前状态")
                until(lambda: c.question == "检查当前状态")
                QTest.qWait(250)
                assert not requests
            finally:
                release.set()
        current = take("检查当前状态")
        assert current.frame.created >= c.action_fence.finished_at and current.stop is not held.stop
        assert not current.steps and checked(106) == 1
        voice.signal.emit(old, "finish", "其他会话的旧回复")
        voice.signal.emit(None, "error", "其他会话的错误")
        answer(current, "仍然开启。")
        until(lambda: not c.busy)
        assert w.last.toPlainText() == "仍然开启。" and c.deep is room and not c.pending
        room.hear("onset", None)
        room.hear("partial", "停一下")
        room.hear("quiet", None)
        room.hear("final", "停一下")
        until(lambda: not c.near and not c.narrating and not room.partial)
        assert c.deep is room and not requests
        w.mic.click()
        assert not c.deep and not c.session and not w.mic.isChecked()
        assert not c.listening and not c.speaking and not c.near
        assert room.closed.is_set() and room.io.closed and room.speaker.closed
        assert not room.s.dialogue and not room.s.feed.latest() and room.s.feed.wait_closed(2)
        print(
            "PASS in-flight cancellation, action fence, session isolation, local pause and mic shutdown"
        )

        quiet = connect(False, early=False)
        quiet.hear("onset", None)
        quiet.hear("partial", "暂定文字")
        quiet.hear("quiet", None)
        until(lambda: quiet.quiet)
        QTest.qWait(250)
        assert not quiet.speaker.prepared and not quiet.preview and not requests and quiet.sent == 0
        quiet.hear("final", "正式文字")
        spoken = take("正式文字")
        spoken.post("chunk", "第一句")
        until(lambda: c.busy and c.speaking)
        w.entry.setPlainText("改用键盘")
        assert spoken.stop.is_set() and not quiet.io.pending and not c.busy
        w.go.click()
        typed = take("改用键盘")
        answer(typed, "收到。")
        until(lambda: not c.busy)
        assert w.last.toPlainText() == "收到。" and quiet.reused == 0 and quiet.sent == 2
        w.end_live.click()
        print("PASS optional early requests disabled and typing supersedes speech")

        live = connect(False, adaptive=True)
        assert live.s.options.fast and live.io.adaptive
        live.hear("onset", None)
        live.hear("final", "请讲一段故事")
        story = take("请讲一段故事")
        story.post("chunk", "故事开头。")
        until(lambda: c.speaking and c.busy)
        live.hear("onset", None)
        assert live.io.ducked and live.io.pending and not story.stop.is_set()
        live.hear("partial", "对")
        until(lambda: live.floor.waiting and live.partial == "对")
        QTest.qWait(180)
        assert w.grab().save("build/deep-overlap.png")
        story.post("chunk", "故事中间。")
        until(lambda: live.io.blocks == 2)
        live.hear("quiet", None)
        live.hear("final", "对")
        until(lambda: live.floor.kept == 1)
        assert not live.io.ducked and not story.stop.is_set()
        live.hear("partial", "对")
        live.hear("final", "对")
        QTest.qWait(60)
        assert not requests and not story.stop.is_set() and c.busy
        live.hear("onset", None)
        live.hear("partial", "嗯")
        until(lambda: live.floor.waiting)
        live.hear("partial", "嗯但是停一下")
        until(lambda: story.stop.is_set() and not live.io.pending)
        live.hear("final", "改成一句话")
        new = take("改成一句话")
        story.post("chunk", "过期内容")
        answer(new, "好。")
        until(lambda: not c.busy and w.last.toPlainText() == "好。")
        assert not requests and live.floor.yielded == 1
        assert live.speaker.spoken == ["故事开头。", "故事中间。", "好。"]
        w.end_live.click()
        print("PASS overlap, acknowledgment recovery, repeated transcripts and revised interruption")
        joined = connect(False, early=False, adaptive=True)
        for event, value in [
            ("onset", None),
            ("partial", "先帮我看一下"),
            ("quiet", None),
            ("onset", None),
            ("final", "先帮我看一下"),
        ]:
            joined.hear(event, value)
        until(lambda: joined.joins == 1)
        assert joined.prefix and not requests and c.near
        joined.hear("partial", "这里")
        joined.hear("quiet", None)
        joined.hear("final", "这里是什么")
        merged = take("先帮我看一下 这里是什么")
        answer(merged, "这一轮只回答一次。")
        until(lambda: not c.busy)
        assert not requests and not joined.prefix
        w.end_live.click()
        print("PASS decoder final during continued speech is held and joined before submission")

        # The new default has no playback path, even if the global sound flag is set.
        def select_text(local):
            dlg = c.modal
            assert dlg.text_reply.isChecked() and not dlg.early.isChecked()
            if local:
                dlg.models.setCurrentIndex(dlg.models.count() - 1)
                dlg.source.setCurrentIndex(1)
                dlg.mode.setCurrentIndex(1)
                assert not dlg.early.isVisible() and not dlg.alerts.isVisible()
                assert dlg.grab().save("build/text-picker.png")
            else:
                dlg.early.setChecked(True)
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture-only"}):
                dlg.ok.click()
            assert not dlg.isVisible()

        QTimer.singleShot(90, lambda: select_text(False))
        w.deep.click()
        text = c.deep
        until(lambda: c.listening)
        assert text.io.input_only and text.speaker is None and w.sound.isHidden()
        candidate = preview(text, "给我解释一下")
        answer(candidate, "第一句", "。")
        until(lambda: w.draft.isVisible())
        assert "第一句" in w.draft.text() and not text.s.dialogue
        text.hear("partial", "给我解释一下天气")
        until(lambda: not w.draft.isVisible())
        assert candidate.stop.is_set()
        text.hear("final", "给我解释一下天气")
        current = take("给我解释一下天气")
        answer(current, "已改口。")
        until(lambda: not c.busy)
        assert w.last.toPlainText() == "已改口。" and "第一句" not in repr(text.s.dialogue)
        candidate = preview(text, "另一个问题")
        answer(candidate, "正式文字。")
        until(lambda: w.draft.isVisible())
        text.hear("final", "另一个问题")
        until(lambda: text.reused == 1 and not c.busy)
        assert not w.draft.text() and not requests and w.last.toPlainText() == "正式文字。"
        c.input("后台分析第一段")
        first = take("第一段")
        assert not first.operate and not c.busy
        c.input("前台问题")
        front = take("前台问题")
        answer(front, "前台回复")
        until(lambda: not c.busy)
        assert not first.stop.is_set() and w.last.toPlainText() == "前台回复"
        c.input("后台分析第二段")
        second = take("第二段")
        assert first.stop.is_set()
        answer(first, "旧结果")
        answer(second, "新结果")
        until(lambda: text.analysis.active is None)
        assert w.last.toPlainText().endswith("新结果") and not c.pending
        assert "新结果" not in repr(text.s.dialogue)
        c.input("后台分析第三段")
        third = take("第三段")
        c.input("取消后台分析")
        assert third.stop.is_set()
        c.input("后台分析第四段")
        fourth = take("第四段")
        w.end_live.click()
        assert fourth.stop.is_set()
        print("PASS independent read-only delegation, replacement, cancel and scope close")
        assert not w.sound.isHidden()
        print("PASS input-only text preview, revision, reuse and no playback")

        QTimer.singleShot(90, lambda: select_text(True))
        w.deep.click()
        local = c.deep
        until(lambda: local.s.latest_version >= 2 and c.listening)
        assert local.channel is None and local.speaker is None and not checked(107)
        local.hear("onset", None)
        local.hear("partial", "勾选显示行号")
        until(lambda: w.thumbnail.point is not None)
        assert not c.pending and not requests and not checked(107)
        local.hear("final", "勾选显示行号")
        until(lambda: c.pending is not None)
        local.hear("final", "取消后台分析")
        until(lambda: not c.pending and not c.busy)
        assert not checked(107)
        c.input("勾选显示行号")
        until(lambda: c.pending is not None)
        local.hear("onset", None)
        w.approve.click()
        until(lambda: not c.pending and c.near)
        assert not checked(107)
        local.hear("final", "标出显示行号")
        until(lambda: w.thumbnail.point is not None and not c.busy)
        assert not c.pending and not requests
        assert "显示行号" in w.progress.text()
        assert w.grab().save("build/text-target.png")
        c.input("勾选显示行号")
        until(lambda: c.pending is not None)
        w.approve.click()
        until(lambda: not c.busy)
        assert checked(107) and "已核对" in w.last.toPlainText(), w.last.toPlainText()
        c.input("勾选显示行号")
        until(lambda: not c.busy)
        assert checked(107) and not c.pending and "当前已勾选" in w.last.toPlainText()
        assert not requests
        w.end_live.click()
        assert not local.s.dialogue and not w.draft.text() and not w.thumbnail.point
        print("PASS offline final-only UIA plan, blocked stale approval, readback and no retry")


@offline()
def test():
    app = QApplication([])
    from nowtime.ui.panel import _has_detail

    sample = QPixmap(320, 72)
    sample.fill(QColor("#ffffff"))
    assert not _has_detail(sample)
    painter = QPainter(sample)
    painter.drawText(35, 45, "显示行号")
    painter.end()
    assert _has_detail(sample)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    proc = subprocess.Popen(
        [sys.executable, "tests/desktop/fixtures/practice.py", "--window"], stdout=subprocess.PIPE, text=True
    )
    hwnd, pid = map(int, proc.stdout.readline().split())

    def ours():
        return (
            gui.IsWindow(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.GetClassName(hwnd) == "NowTimeUiTest"
            and gui.GetWindowText(hwnd) == title
        )

    def fixture_guard(s, *args):
        assert ours() and (s.hwnd, s.pid) == (hwnd, pid)

    def fixture_hit(api, point, expected, *, exact=False):
        # Keep UIA in the child process even if another application covers the fixture.
        assert exact and expected.role == 50002 and ours()
        ident = {"自动换行": 106, "显示行号": 107}[expected.name]
        child = gui.GetDlgItem(hwnd, ident)
        assert gui.GetParent(child) == hwnd and win32process.GetWindowThreadProcessId(child)[1] == pid
        view = SimpleNamespace(ElementFromPoint=lambda _: api.ElementFromHandle(child))
        return actual_hit(view, point, expected, exact=True)

    actual_hit = desktop._check_hit

    observe = desktop._observe

    def fixture_observe(api, target, *args, **kwargs):
        assert ours() and target == hwnd
        return observe(api, target, *args, **kwargs)

    def checked(ident):
        assert ours() and ident in (106, 107)
        child = gui.GetDlgItem(hwnd, ident)
        assert gui.GetParent(child) == hwnd and win32process.GetWindowThreadProcessId(child)[1] == pid
        return gui.SendMessage(child, win32con.BM_GETCHECK, 0, 0)

    try:
        assert ours()
        with ExitStack() as stack:
            traps = [
                stack.enter_context(patch(path, side_effect=AssertionError(path)))
                for path in (
                    "socket.socket.connect",
                    "nowtime.adapters.models.compatible.stream",
                    "sounddevice.RawInputStream",
                    "sounddevice.RawOutputStream",
                    "nowtime.adapters.audio.voice._load_model",
                    "nowtime.adapters.audio.voice._Narrator",
                    "win32api.SetCursorPos",
                    "nowtime.adapters.windows.foreground._send",
                    "nowtime.adapters.windows.watch._monitor_pixels",
                    "win32gui.SetForegroundWindow",
                )
            ]
            stack.enter_context(patch.object(Settings, "save"))
            stack.enter_context(patch.object(deep_link, "DeepAudio", SilentAudio))
            stack.enter_context(patch.object(deep_link, "DeepSpeaker", SilentSpeaker))
            stack.enter_context(patch.object(deep_model, "FlashSession", create=True))
            stack.enter_context(patch.object(win32api, "GetAsyncKeyState", return_value=0))
            stack.enter_context(patch.object(desktop, "list_windows", lambda: [(hwnd, title)]))
            stack.enter_context(patch.object(watch, "list_monitors", return_value=[]))
            stack.enter_context(patch.object(gui, "GetForegroundWindow", return_value=hwnd))
            stack.enter_context(patch.object(desktop, "_observe", fixture_observe))
            stack.enter_context(patch.object(desktop, "_guard", side_effect=fixture_guard))
            stack.enter_context(patch.object(desktop, "_check_hit", fixture_hit))
            c = Companion(Settings(pos=[1090, 340], read_aloud=True, headphones=True))
            errors = []

            def failed(t, exc, tb):
                sys.__excepthook__(t, exc, tb)
                errors.append(exc)
                if c.modal:
                    c.modal.reject()

            with patch.object(sys, "excepthook", failed):
                try:
                    QTest.qWait(360)
                    exercise(c, hwnd, pid, checked)
                finally:
                    c.silence()
                    QTimer.singleShot(60, c.quit)
                    app.exec()
                    c.close()
            assert not errors
            for trap in traps:
                trap.assert_not_called()
            print(
                "PASS no network, physical audio, system input, monitor capture or SetForegroundWindow"
            )
    finally:
        if ours():
            gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        proc.wait(timeout=4)
        proc.stdout.close()


if __name__ == "__main__":
    test()
