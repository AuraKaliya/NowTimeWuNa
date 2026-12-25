"""Exercise NowTime on dedicated browser, Explorer and owned process windows.

Only --live sends fixed example commands and allowlisted state booleans to Flash.
Never expose a desktop frame, file path, real window title, speech or draft.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import win32api
import win32con as wc
import win32gui as gui
import win32process
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import window_family as f
from real_browser import BrowserFixture
from real_explorer import ExplorerFixture
from real_speech import RecordedSpeech

from nowtime import (
    background,
    deep_model,
    input_focus,
    providers,
    realtime,
    turns,
    watch,
    window_tree,
)
from nowtime import desktop as d
from nowtime.controller import Companion
from nowtime.dialogs import DeepPicker, LivePicker
from nowtime.pet import live2d
from nowtime.settings import Settings
from nowtime.style import STYLE
from nowtime.workspace import Group

ROOT = Path(__file__).resolve().parents[1]
FIRST = "按顺序先勾选网页的显示网格，再选中资源管理器的星期一文件夹，最后勾选网页的显示标尺。按最新状态逐个操作，每步使用控件编号。"
SECOND = "打开多窗口验证的子进程，勾选子进程的显示行号并返回主界面，再勾选网页的显示标尺。如果我改口说星期几，就放弃剩余步骤，只选中同名文件夹。"
REDIRECT = "星期三"
WEAK = "请先等我说话"
ACTIONS = {
    FIRST: [(0, "显示网格"), (1, "星期一"), (0, "显示标尺")],
    SECOND: [(2, "打开子进程"), (2, "显示行号"), (2, "返回主界面"), (0, "显示标尺")],
    REDIRECT: [(1, "星期三")],
}
END = "已核对，星期三已选中。"


@contextmanager
def family():
    child = subprocess.Popen(
        [sys.executable, str(ROOT / "tests/window_family.py")], stdout=subprocess.PIPE, text=True
    )
    hwnd, pid = map(int, child.stdout.readline().split())
    try:
        assert (
            gui.GetClassName(hwnd) == f.CLASS and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
        )
        yield watch.Source(hwnd, f.TITLE, pid, False)
    finally:
        if (
            gui.IsWindow(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and gui.GetClassName(hwnd) == f.CLASS
        ):
            gui.PostMessage(hwnd, wc.WM_CLOSE, 0, 0)
        child.wait(timeout=9)
        child.stdout.close()


class Audit:
    """Sample the input destination every 5 ms, retaining only statistics."""

    def __init__(self, roots):
        self.roots = roots
        self.stop = threading.Event()
        self.samples = self.focus_samples = self.gains = self.moved = self.external = 0
        self.adjacent = 0
        self.log = []
        self.failure = None
        self.worker = threading.Thread(target=self.monitor, daemon=True)

    def monitor(self):
        try:
            self.poll()
        except Exception as exc:
            self.failure = exc

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join(2)
        if self.failure:
            raise self.failure
        assert not self.worker.is_alive()
        print(
            f"FOCUS samples={self.samples} keyboard={self.focus_samples} target_gained={self.gains} cursor_moves_when_idle={self.moved} input_intervals={self.external} motion_next_to_input={self.adjacent}",
            flush=True,
        )

    def poll(self):
        last = None
        pending = None
        while not self.stop.is_set():
            state = input_focus.current()
            stamp = win32api.GetLastInputInfo()
            pos = gui.GetCursorPos()
            now = win32api.GetLastInputInfo()
            if state.keyboard:
                self.focus_samples += 1
            self.samples += 1
            if state.foreground in self.roots or any(
                state.keyboard and d.within(h, state.keyboard) for h in tuple(self.roots)
            ):
                self.gains += 1
            # Cursor and last-input ticks are separate Win32 reads. When they
            # change on adjacent polls, record that boundary separately.
            if pending is not None:
                if stamp == pending and now == stamp:
                    self.moved += 1
                else:
                    self.adjacent += 1
                pending = None
            if last:
                if stamp != last[0] or now != stamp:
                    self.external += 1
                elif pos != last[1] and ((win32api.GetTickCount() - stamp) & 0xFFFFFFFF) > 120:
                    pending = stamp
            last = (now, pos)
            self.stop.wait(0.005)
        if pending is not None:
            self.moved += 1

    def checked(self, snap, action, stop):
        assert action["type"] == "click" and "id" in action
        control = d._control(snap, action)
        assert (snap.hwnd, control.name) == self.allowed
        start = win32api.GetLastInputInfo()
        before = gui.GetCursorPos(), input_focus.current()
        background_execute(snap, action, stop)
        after = gui.GetCursorPos(), input_focus.current()
        external = start != win32api.GetLastInputInfo()
        self.log.append(control.name)
        print(
            "STEP",
            len(self.log),
            control.name,
            "same cursor/foreground/keyboard",
            before[0] == after[0],
            before[1].foreground == after[1].foreground,
            before[1].keyboard == after[1].keyboard,
            "concurrent_input",
            external,
            flush=True,
        )
        if not external and ((win32api.GetTickCount() - start) & 0xFFFFFFFF) > 120:
            assert before[0] == after[0], "Unexpected pointer movement"
        assert after[1].foreground not in self.roots


background_execute = background.execute
flash = deep_model.run


def select_frame(snap, step):
    i, name = step
    options = [
        j
        for j, (owner, _) in enumerate(snap.owners, 1)
        if i == owner
        and snap.controls[j - 1].name == name
        and snap.controls[j - 1].role in (50000, 50002, 50007, 50029)
    ]
    if len(options) != 1:
        raise ValueError("未找到唯一的专用测试控件 " + name)
    return options[0]


def fixed_payload(snap):
    controls = []
    child = any(n.name == "返回主界面" for n in snap.clients[2].controls)
    family_buttons = ACTIONS[SECOND][1:3] if child else ACTIONS[SECOND][:1]
    for i, name in [*ACTIONS[FIRST], *ACTIONS[REDIRECT], *family_buttons]:
        ident = select_frame(snap, (i, name))
        n = snap.controls[ident - 1]
        item = {
            "id": ident,
            "窗口": ("网页", "资源管理器", "多窗口验证子进程" if child else "多窗口验证")[i],
            "名称": name,
        }
        if n.role == 50002:
            item["已勾选"] = n.checked
        elif i == 1:
            item["已选中"] = n.selected
        else:
            item["类型"] = "按钮"
        controls.append(item)
    return json.dumps({"标题": "三个测试应用", "控件": controls}, ensure_ascii=False)


class Program:
    """A small allowlisted sequence. Refuse unexpected predictions even on owned windows."""

    def __init__(self, live, audit):
        self.live = live
        self.audit = audit
        self.requests = 0
        self.waiting = threading.Event()
        self.failed = None

    def next(self, snap, q, count):
        assert type(snap) is Group and not snap.image and len(snap.clients) == 3
        if q not in ACTIONS:
            raise ValueError("意料外的识别结果")
        if count == len(ACTIONS[q]):
            assert q == REDIRECT and snap.controls[select_frame(snap, (1, REDIRECT)) - 1].selected
            return None
        slot, name = ACTIONS[q][count]
        ident = select_frame(snap, (slot, name))
        a = dict(type="click", id=ident)
        self.audit.allowed = (snap.clients[slot].hwnd, name)
        return a

    def model(self, frame, history, question, dialogue, steps, operate, stop, post, **_):
        try:
            assert operate and frame.autonomous
            if question == WEAK:
                self.waiting.set()
                if not stop.wait(4):
                    raise ValueError("语音未中止模型等待。")
                return
            snap = frame.snapshot
            action = self.next(snap, question, len(steps))
            if self.live and question in (FIRST, SECOND, REDIRECT):
                if self.requests >= 9:
                    raise ValueError("测试请求超出限制")
                # Replace every provider-visible field. Only fixed text, integers and booleans.
                state = fixed_payload(snap)
                mock = replace(frame, text=state, title="测试应用", image=None)
                prior = []
                if question == REDIRECT:
                    assert any(x.get("role") == "user" and x.get("content") == SECOND for x in dialogue)
                    pause_note = "上一轮已被用户中断。撤销尚未执行的计划，按最新要求调整。"
                    assert any(
                        x.get("role") == "assistant" and x.get("content", "").startswith(pause_note)
                        for x in dialogue
                    )
                    prior = [
                        {"role": "user", "content": SECOND},
                        {"role": "assistant", "content": pause_note},
                    ]
                completed = [f"已点击{name}" for _, name in ACTIONS[question][: len(steps)]]
                events = []
                self.requests += 1
                flash(
                    mock,
                    (),
                    question,
                    prior,
                    completed,
                    True,
                    stop,
                    lambda k, v: events.append((k, v)),
                    channel=_.get("channel"),
                )
                if stop.is_set():
                    return
                kind, value = events[-1]
                if action is not None:
                    if kind != "proposal" or value.action != action:
                        raise ValueError("模型选择与测试目标不符，停止。")
                    print("Flash chose expected control", self.requests, flush=True)
                    post(kind, value)
                else:
                    if kind != "finish":
                        raise ValueError("未按已选中状态停止")
                    print("Flash finished after confirmation", flush=True)
                    post("chunk", END)
                    post("finish", END)
                return
            if action:
                post("proposal", turns.Plan(snap, action, d.describe(snap, action)))
            else:
                post("chunk", END)
                post("finish", END)
        except Exception as exc:
            self.failed = exc
            raise

    def stream(self, provider, messages, stop):
        try:
            text = messages[1]["content"]
            assert "后台自主操作" in messages[0]["content"] and isinstance(text, str)
            ctx = json.loads(text.splitlines()[0])
            q = ctx["最新用户话语（优先）"]
            if q == WEAK:
                self.waiting.set()
                if not stop.wait(4):
                    raise ValueError("语音未中止模型等待。")
                return
            count = len(ctx["已执行步骤"])
            if q not in ACTIONS:
                raise ValueError("意料外的识别结果")
            if count == len(ACTIONS[q]):
                assert q == REDIRECT
                yield json.dumps({"type": "done", "text": END})
                return
            slot, name = ACTIONS[q][count]
            fixed = json.loads(text.splitlines()[-1])["控件"]
            options = [
                n["id"]
                for n in fixed
                if n["窗口"] == slot + 1 and n["名称"] == name and "不可操作" not in n
            ]
            snap = self.session.feed.latest().snapshot
            ident = select_frame(snap, (slot, name))
            assert ident in options
            self.audit.allowed = (snap.clients[slot].hwnd, name)
            yield json.dumps({"type": "click", "id": ident})
        except Exception as exc:
            self.failed = exc
            raise


def setup(c, mode, windows):
    primary, second, third = windows
    options = None
    with (
        patch.object(d, "list_windows", return_value=[(s.hwnd, s.title) for s in windows]),
        patch.object(watch, "list_monitors", return_value=[]),
        patch("nowtime.dialogs._headers", return_value={}),
    ):
        dlg = (LivePicker if mode == "live" else DeepPicker)(c.panel, c.cfg)
        dlg.setAttribute(Qt.WA_ShowWithoutActivating)
        if mode == "deep":
            dlg.text_reply.setChecked(False)
        dlg.source.setCurrentIndex(1)
        dlg.mode.setCurrentIndex(3)
        dlg.peers[0].setCurrentIndex(1)
        dlg.peers[1].setCurrentIndex(1)
        dlg.follow.setChecked(True)
        if mode != "live":
            dlg.early.setChecked(False)
            dlg.text_only.setChecked(True)
        else:
            dlg.images.setChecked(False)
            dlg.voice.setChecked(True)
        dlg.accept()
        options = dlg.result_options
        assert options.text_reply == (mode == "text")
        assert options.mic and options.autonomous and not options.source.vision
        assert options.source.hwnd == primary.hwnd
        assert tuple(s.hwnd for s in options.source.peers) == (second.hwnd, third.hwnd)
        assert all(s.follow for s in (options.source, *options.source.peers))
        dlg.mode.setCurrentIndex(0)
        assert not dlg.selected_source(False).peers
        dlg.deleteLater()
    return options


def settle_startup(web, files, base):
    # Cold launching Chromium can activate it, and hiding it can expose
    # the new Explorer window underneath. Only hide our verified fixtures.
    candidates = {web.hwnd: "browser", files.root: "Explorer", base.hwnd: "family"}
    hidden = []
    try:
        for _ in range(len(candidates)):
            foreground = gui.GetForegroundWindow()
            if foreground not in candidates or foreground in hidden:
                break
            if foreground == web.hwnd:
                assert web._owns(foreground) and web.token in gui.GetWindowText(foreground)
            elif foreground == files.root:
                files.source()
            else:
                assert gui.GetClassName(foreground) == f.CLASS
                assert win32process.GetWindowThreadProcessId(foreground)[1] == base.pid
            print("Cold start still active:", candidates[foreground], flush=True)
            hidden.append(foreground)
            gui.ShowWindow(foreground, wc.SW_HIDE)
            sleep(0.3)
    finally:
        for h in reversed(hidden):
            if gui.IsWindow(h):
                gui.ShowWindow(h, wc.SW_SHOWNOACTIVATE)
    if hidden:
        sleep(0.4)
    files.source()
    web.wait_for("显示网格")


def check_flow(c, card, mode, live, web, files, base):
    settle_startup(web, files, base)
    options = setup(c, mode, (web.source, files.source(), base))
    roots = {web.hwnd, files.root, base.hwnd, int(c.panel.winId()), int(c.pet.winId())}

    def tops():
        child = gui.SendMessage(base.hwnd, f.QUERY, f.CHILD, 0)
        if child and gui.IsWindow(child) and gui.GetClassName(child) == f.CLASS:
            roots.add(child)
            return [child, web.hwnd, files.root, base.hwnd]
        return [web.hwnd, files.root, base.hwnd]

    audit = Audit(roots)
    program = Program(live, audit)
    events = []

    def event(_, kind, value):
        if kind in ("onset", "partial", "final"):
            events.append((monotonic(), kind, value))

    def wait(condition, step, seconds=12):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            QApplication.processEvents()
            if program.failed:
                raise program.failed
            if not c.session:
                raise RuntimeError("Session ended during " + step)
            if condition():
                return
            if not c.busy and c.panel.last and c.panel.last.objectName() == "alert":
                raise RuntimeError(
                    "Operation stopped at " + step + " " + c.panel.last.toPlainText()[:100]
                )
            sleep(0.005)
        raise TimeoutError(step)

    def interrupt(clip, expected):
        events.clear()
        old = c.stop
        assert not old.is_set()
        position = len(audit.log)
        card.play(clip)
        wait(lambda: old.is_set(), "cancel " + clip, 3)
        delay = round(1000 * (monotonic() - card.first_voice_at))
        wait(
            lambda: card.done and any(kind == "final" for _, kind, _ in events), "transcript " + clip, 6
        )
        final = next(v for _, k, v in events if k == "final")
        if expected == "暂停":
            assert realtime.command(final) == "hold"
        else:
            assert final == expected
        assert len(audit.log) == position
        print(
            "PASS spoken",
            clip,
            expected,
            "cut_ms",
            delay,
            "onset",
            any(k == "onset" for _, k, _ in events),
            "no obsolete input",
            flush=True,
        )
        if expected == "暂停":
            wait(lambda: not c.busy and not c.pending and not c.working, "pause")
            QTest.qWait(170)
            assert len(audit.log) == position

    with ExitStack() as guard:
        guard.enter_context(patch.object(window_tree, "_tops", tops))
        guard.enter_context(patch.object(providers, "stream", program.stream))
        guard.enter_context(patch.object(deep_model, "run", program.model))
        guard.enter_context(patch.object(background, "execute", audit.checked))
        if not live:
            guard.enter_context(patch("httpx.AsyncClient.send", side_effect=AssertionError("No HTTP")))
            guard.enter_context(patch.object(deep_model.FlashSession, "warm"))
        traps = []
        if mode == "text":
            traps.append(
                guard.enter_context(
                    patch("sounddevice.RawOutputStream", side_effect=AssertionError("No speaker"))
                )
            )
        for obj, name in [
            (d, "activate"),
            (d, "_send"),
            (d, "execute"),
            (win32api, "SetCursorPos"),
            (gui, "SetForegroundWindow"),
            (gui, "SetFocus"),
            (watch, "_monitor_pixels"),
            (d, "_capture"),
        ]:
            traps.append(guard.enter_context(patch.object(obj, name, side_effect=AssertionError(name))))
        c.link.begin(options)
        guard.callback(c.disarm)
        program.session = c.session
        assert c.session
        if mode != "live":
            c.deep.signal.connect(event)
        else:
            c.audio.connect(event)
        wait(
            lambda: card.ready and c.listening and c.session.latest_version >= 2, "observer and ASR", 18
        )
        QTest.qWait(360)
        print("Ready:", mode, "observer + real speech decoder", flush=True)
        assert gui.GetForegroundWindow() not in roots, "A test window is still active after startup"
        with audit:
            c.input(WEAK)
            wait(program.waiting.is_set, "old request")
            interrupt("weak", "暂停")
            c.input(FIRST)
            wait(lambda: len(audit.log) == 2 and c.pending is not None, "web -> Explorer", 45)
            assert not c.panel.approve.isVisible()
            interrupt("hold", "暂停")
            assert web.checked("显示网格") and not web.checked("显示标尺") and files.selected(0)
            print("PASS browser -> Explorer -> interrupted iframe click", flush=True)
            c.input(SECOND)
            wait(
                lambda: len(audit.log) == 5 and c.pending is not None,
                "follow child, observe and return",
                45,
            )
            assert len(roots) >= 6
            interrupt("redirect", REDIRECT)
            wait(lambda: not c.busy and len(audit.log) == 6, "voice correction", 35)
            assert files.selected(1) and not files.selected(0) and not web.checked("显示标尺")
            assert audit.log == ["显示网格", "星期一", "打开子进程", "显示行号", "返回主界面", "星期三"]
            for trap in traps:
                trap.assert_not_called()
        if live:
            assert program.requests == 9
        assert not audit.moved, "Cursor moved without an adjacent system input event"
        assert not audit.gains and audit.focus_samples, (
            "An action target gained focus, or keyboard focus was not observable"
        )
        print(
            "PASS changed target via speech, confirmed 星期三. Actions",
            len(audit.log),
            "Flash requests",
            program.requests,
            flush=True,
        )
        c.disarm()
        QTest.qWait(250)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--mode", choices=["deep", "text", "live"], default="deep")
    parser.add_argument("--browser", choices=["chrome", "edge"], default="chrome")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Allow up to nine billable Flash requests containing only fixed synthetic tasks and test states",
    )
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Assertions required")
    if args.live and args.mode != "deep":
        parser.error("--live requires --mode deep")
    if not args.live:
        os.environ.pop("DEEPSEEK_API_KEY", None)
    os.chdir(ROOT)
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    live2d.enableLog(False)
    live2d.init()
    errors = []

    def failed(t, exc, tb):
        sys.__excepthook__(t, exc, tb)
        errors.append(exc)

    sys.excepthook = failed

    def passive(c):
        c.panel.setAttribute(Qt.WA_ShowWithoutActivating)
        c.dock()
        c.panel.show()

    with (
        patch.object(Settings, "save"),
        patch.object(Companion, "open", passive),
        RecordedSpeech() as card,
        family() as base,
        ExplorerFixture() as files,
        BrowserFixture(args.browser) as web,
    ):
        print(
            "Cold launch activation: browser",
            web.launch_activated,
            "explorer",
            files.startup_activated,
            flush=True,
        )
        c = Companion(Settings(pos=[30, 250], read_aloud=False))
        try:
            QTest.qWait(240)
            check_flow(c, card, args.mode, args.live, web, files, base)
            assert not errors
        finally:
            c.pet.hide()
            c.panel.hide()
            c.close()
    print("PASS test-only windows closed", flush=True)


if __name__ == "__main__":
    main()
