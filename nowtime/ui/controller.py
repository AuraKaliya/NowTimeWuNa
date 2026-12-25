"""The GUI thread owns a single cancellable turn and any pending authorization."""

from __future__ import annotations

import threading
from html import escape
from time import monotonic

import win32api
import win32gui
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from nowtime.adapters.windows import foreground as desktop
from nowtime.application.actions import dispatch as operations
from nowtime.adapters.models import compatible as providers
from nowtime.application import session as realtime
from nowtime.application.conversation import turns
from nowtime.application.modes.duplex import VoiceTurns
from nowtime.ui.dialogs import NativePicker, PickWindow, Preferences
from nowtime.application.modes.standard import LiveLink
from nowtime.application.modes.native import NativeHub
from nowtime.adapters.models.live.protocol import Engine, LiveError
from nowtime.adapters.models.live.wire import probe as probe_native
from nowtime.ui.panel import Panel
from nowtime.ui.pet import Pet
from nowtime.adapters.settings import PREFS, Settings
from nowtime.paths import ROOT
from nowtime.adapters.audio.voice import Voice


class Companion(QObject):
    message = Signal(int, str, object)
    audio = Signal(int, str, object)
    checked = Signal(object, object, str)

    def __init__(self, cfg: Settings, *, prefs_path=PREFS):
        super().__init__()
        self.cfg = cfg
        self.prefs_path = prefs_path
        self.closing = False
        self.modal = None
        self.probe = None
        self.history = []
        self.generation = 0
        self.stop = threading.Event()
        self.busy = self.speaking = self.listening = False
        self.target = self.pending = self.reply = None
        self.steps = []
        self.activity = self.question = self.text = ""
        self.input_hidden = self.working = self.muted_turn = False
        self.threads = []
        self.near = False
        self.heard_until = 0.0
        self.mic_epoch = 0
        self.voice_turns = VoiceTurns()
        self.want_audio = False
        self.not_before = 0.0
        self.single_correction = ""
        self.action_fence = realtime.ActionFence()
        self.deep = None
        self.native = NativeHub(self)
        self.link = LiveLink(self)
        self.pet = Pet(cfg)
        self.panel = w = Panel(cfg)
        self.pet.moved.connect(self.dock)
        self.pet.settled.connect(self.save)
        self.pet.clicked.connect(self.toggle)
        self.pet.closing.connect(self.quit)
        self.pet.context.connect(self.context)
        self.pet.failed.connect(self.rig_error, Qt.QueuedConnection)
        self.message.connect(self.on_message, Qt.QueuedConnection)
        self.audio.connect(self.checked_audio, Qt.QueuedConnection)
        self.checked.connect(self.tested, Qt.QueuedConnection)
        self.voice = Voice(self.receive_audio)
        self.voice.set_barge_in(cfg.headphones)
        w.dismiss.connect(self.dismiss)
        w.submit.connect(self.input)
        w.interrupt.connect(self.manual_hold)
        w.drafting.connect(self.drafting)
        w.deep.clicked.connect(self.link.choose_deep)
        w.live.clicked.connect(self.link.choose)
        w.native.clicked.connect(self.open_native)
        w.end_live.clicked.connect(self.disarm)
        w.mic.toggled.connect(self.listen)
        w.sound.toggled.connect(self.sound)
        w.pointer_changed.connect(self.pointer_preference)
        w.screen.clicked.connect(self.choose)
        w.settings.clicked.connect(self.preferences)
        w.target.clicked.connect(self.disarm)
        w.fresh.clicked.connect(self.reset)
        w.approve.clicked.connect(self.execute)
        w.reject.clicked.connect(self.reject_step)
        self.tray = QSystemTrayIcon(QIcon(str(ROOT / "assets/nowtime.ico")), self)
        self.tray.setToolTip("NowTime · 点击打开对话")
        self.menu = QMenu()
        self.menu.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.menu.addAction("打开对话", self.open)
        self.menu.addAction("实时双工", self.link.choose_deep)
        self.menu.addAction("原生音视频", self.open_native)
        self.menu.addAction("实时协作", self.open_live)
        self.menu.addAction("模型与偏好", self.preferences)
        self.menu.addMenu(w.pointer_menu)
        self.menu.addAction("停止任务和语音", self.silence)
        self.menu.addSeparator()
        self.hide_action = self.menu.addAction("隐藏角色", self.hide_pet)
        self.menu.addAction("移回屏幕右下角", self.home)
        self.menu.addSeparator()
        self.menu.addAction("退出 NowTime", self.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.tray_event)
        self.tray.show()
        self.escape = QTimer(self)
        self.escape.timeout.connect(self.poll_escape)
        self.escape.start(30)
        self.pet.show()
        self.open()
        self.refresh()

    @property
    def session(self):
        return self.link.current

    def open_live(self):
        self.open()
        if not self.session:
            self.link.choose()

    def open_native(self):
        self.panel.native.setChecked(bool(self.native.call))
        if self.modal:
            return
        if self.native.call:
            self.disarm()
            return
        if self.working:
            return
        self.silence()
        self.open()
        self.modal = dlg = NativePicker(self.panel, self.cfg)
        dlg.test.connect(self.test_provider)
        accepted = dlg.exec()
        if self.probe:
            self.probe.set()
            self.probe = None
        self.modal = None
        dlg.secret.clear()
        dlg.workspace.clear()
        if accepted and not self.closing:
            self.cfg.native_engine = dlg.engine.currentIndex()
            self.save()
            self.link.begin(dlg.result_options)
        dlg.deleteLater()

    def receive_audio(self, kind, value):
        # Wake HTTP/desktop waits directly. All UI state is mutated by queued slots.
        epoch = self.mic_epoch
        if kind in VoiceTurns.KINDS:
            with self.voice_turns.lock:
                if not self.want_audio or self.closing or self.deep or self.native.call:
                    return
                epoch = self.voice_turns.stamp(kind)
                if epoch != self.voice_turns.epoch:
                    return
                if self.busy and (kind == "onset" or (kind in ("partial", "final") and value)):
                    self.stop.set()
                if kind == "onset":
                    self.voice.stop()
        if not self.closing:
            self.audio.emit(epoch, kind, value)

    def checked_audio(self, epoch, kind, value):
        if self.native.call or self.deep:
            return
        if kind in VoiceTurns.KINDS:
            if self.want_audio and epoch == self.voice_turns.epoch:
                self.on_audio(kind, value)
            return
        if (
            epoch == self.mic_epoch
            or kind in ("level", "speaking")
            or (kind == "error" and str(value).startswith("朗读"))
        ):
            self.on_audio(kind, value)

    @property
    def narrating(self):
        return self.speaking or self.voice.pending or bool(self.deep and self.deep.pending)

    def poll_escape(self):
        if self.near and monotonic() > self.heard_until:
            self.near = False
            self.panel.partial.hide()
            self.refresh()
        if not self.modal and (
            self.busy or self.session or self.target or self.narrating or self.panel.mic.isChecked()
        ):
            if win32api.GetAsyncKeyState(27) & 0x8000:
                self.silence()

    def save(self):
        self.cfg.size = self.pet.height()
        self.cfg.pos = [self.pet.x(), self.pet.y()]
        try:
            self.cfg.save(self.prefs_path)
        except OSError:
            self.panel.add("无法保存偏好，请确认项目 data 目录可写。", "alert")

    def refresh(self):
        w = self.panel
        native = self.native.call
        state = self.activity
        if self.near:
            state = "听你说…"
        elif self.pending and operations.autonomous(self):
            state = "正在后台操作…"
        elif self.pending:
            state = "即将导航" if self.panel.step.text() == "即将导航" else "请确认窗口操作"
        elif native and self.speaking:
            state = "正在说话"
        elif self.narrating and not (self.deep and self.busy and not self.speaking):
            state = "正在朗读" if self.speaking else "准备朗读…"
        elif self.target and not state:
            state = "等待任务"
        elif self.session and self.session.notice_stop:
            state = "正在判断变化…"
        if native:
            tag = "千问" if native.engine.region else ("Duplex" if native.engine.duplex else "Live 1")
            state = tag + " · " + (state or "边看边听")
        elif self.deep:
            state = ("文字双工 · " if self.deep.text_reply else "DeepSeek · ") + (state or "正在听")
        elif self.listening:
            state = ("双向语音 · " + state) if state else "双向语音 · 正在听"
        state = state or "就绪"
        title = f"{self.cfg.provider.name[:11]}  ·  {state}"
        if native or self.deep or w.status.fontMetrics().horizontalAdvance(title) > 174:
            title = state
        w.status.setText(title)
        w.status.setToolTip(
            escape(
                (self.session.options.provider.model if self.session.options.provider else "仅本机")
                + " · 本机听写 · 文字回复"
            )
            if self.deep and self.deep.text_reply
            else "DeepSeek Flash · 本机听音 · DeepSeek 语音"
            if self.deep
            else native.engine.model
            if native
            else escape(f"{self.cfg.provider.name} / {self.cfg.provider.model}")
        )
        self.pet.ear = self.listening and (self.near or not self.speaking)
        w.busy(self.busy or self.narrating or bool(native and native.engine.duplex))
        w.native.setEnabled(bool(native) or (not self.busy and not self.session))
        w.screen.setEnabled(not self.busy and not self.session)
        w.deep.setEnabled(bool(self.deep) or (not self.session and not self.busy))
        w.live.setEnabled(not native and not self.deep and (bool(self.session) or not self.busy))
        w.settings.setEnabled(not self.working)
        w.fresh.setEnabled(not self.working)
        w.mic.setEnabled(True)
        w.mic.setToolTip("关闭麦克风" if w.mic.isChecked() else "双向语音 · 朗读和操作时都可以打断")
        w.approve.setEnabled(not self.near and not operations.autonomous(self))
        w.talk.setText("  结束语音" if w.mic.isChecked() else "  和我说话")
        w.target.setVisible(bool(self.target and not self.pending))
        if native:
            w.mic.setToolTip("关闭麦克风并结束原生音视频")
            if native.engine.duplex:
                w.entry.setPlaceholderText("直接说话改口 · 停止键暂停输出和操作\n按 Esc 结束共享")
            else:
                w.entry.setPlaceholderText("随时说话，或输入修改后的要求…")
        elif self.deep:
            w.mic.setToolTip("关闭麦克风并结束实时双工")
            w.entry.setPlaceholderText("可随时说话或打字改口，Esc 结束…")
        elif self.busy or self.narrating:
            w.entry.setPlaceholderText("可随时改指令，回车发送…")
        elif self.session:
            w.entry.setPlaceholderText(
                "继续指挥，或问问当前画面…"
                if self.session.options.operate
                else "问问当前画面，或比较刚才的变化…"
            )
        else:
            w.entry.setPlaceholderText("描述要在窗口中做的事…" if self.target else "输入消息…")

    def dock(self):
        self.panel.dock(self.pet)

    def open(self):
        if self.modal:
            self.modal.raise_()
            self.modal.activateWindow()
            return
        if self.working:
            return
        self.pet.show()
        self.hide_action.setText("隐藏角色")
        self.dock()
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.entry.setFocus()

    def toggle(self):
        if self.panel.isVisible():
            self.dismiss()
        else:
            self.open()

    def dismiss(self):
        if not self.modal:
            self.silence()
            self.panel.hide()

    def hide_pet(self):
        if self.pet.isVisible():
            self.dismiss()
            self.pet.hide()
            self.hide_action.setText("显示角色")
        else:
            self.open()

    def home(self):
        self.pet.home()
        self.open()

    def context(self, point):
        if not self.modal:
            self.menu.popup(point)

    def tray_event(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.open()

    def pointer_preference(self, mode):
        """仅变更本机指针显示偏好，不结束当前会话。"""
        self.cfg.pointer_mode = mode
        self.save()

    def sound(self, enabled):
        self.cfg.read_aloud = enabled
        if self.native.call:
            self.native.call.io.set_muted(not enabled)
        elif self.deep:
            self.deep.mute(not enabled)
        if not enabled:
            self.voice.stop()
            self.speaking = False
            self.pet.level = 0.0
        self.refresh()
        self.save()

    def listen(self, enabled):
        if self.native.call or self.deep:
            if not enabled:
                self.disarm()
            return
        if not enabled and self.busy and self.stop.is_set():
            self.hold()
        self.mic_epoch += 1
        self.want_audio = bool(enabled)
        self.voice_turns.supersede(reset=True)
        self.near = False
        if not enabled:
            self.panel.partial.hide()
            self.listening = False
            if not self.busy:
                self.activity = ""
        elif not self.busy:
            self.activity = "准备麦克风…"
        self.voice.listen(enabled)
        self.refresh()

    def on_audio(self, kind, value):
        if self.closing:
            return
        w = self.panel
        if kind == "level":
            self.pet.level = float(value)
            return
        if kind == "speaking":
            self.speaking = bool(value) and self.voice.pending
            if not value:
                self.pet.level = 0.0
        elif kind == "listening":
            if (value and not w.mic.isChecked()) or (not value and self.voice.capturing):
                return
            self.listening = bool(value)
            if not value:
                w.mic.setChecked(False)
            if not self.busy:
                self.activity = ""
        elif kind == "status" and w.mic.isChecked() and not self.busy:
            self.activity = "加载识别模型…"
        elif kind == "error":
            if str(value).startswith("朗读"):
                self.muted_turn = True
                self.speaking = False
                self.pet.level = 0.0
            elif not self.voice.capturing:
                w.mic.setChecked(False)
            else:
                return
            w.add(str(value), "alert")
        elif kind in ("onset", "quiet", "partial", "final") and w.mic.isChecked() and self.listening:
            if self.modal:
                return
            if kind == "quiet":
                self.near = False
                self.not_before = monotonic() + 1.2
            elif kind in ("onset", "partial"):
                self.near = True
                self.heard_until = monotonic() + 3.0
                self.not_before = monotonic() + 2.0
                if self.session:
                    self.session.silence()
                if self.busy or self.narrating or self.pending:
                    self.hold()
                if kind == "partial":
                    w.partial.setText("正在听  " + str(value)[-17:])
                    w.partial.show()
            else:
                self.near = False
                self.not_before = monotonic() + 1.0
                w.partial.hide()
                words = str(value).strip()
                if words:
                    self.direct(words)
        self.refresh()

    def direct(self, text):
        intent = realtime.command(text)
        if self.deep and self.stop.is_set() and (self.busy or self.working or self.pending):
            # A weak final can cancel an action before a queued onset/partial
            # ever runs. Clear its UI even for an out-of-band command.
            self.hold()
        if intent == "end":
            self.disarm()
        elif intent == "hold":
            if self.deep and self.deep.analysis:
                self.deep.analysis.cancel()
            self.hold()
            self.panel.add("已暂停，可以继续说。", "hint")
        elif self.native.call:
            self.native.typed(text)
        elif self.deep and self.deep.analysis and self.deep.analysis.handle(text):
            return
        else:
            if self.busy or self.pending or self.narrating:
                self.hold()
            self.start(text)

    def supersede_voice(self):
        if self.deep:
            self.deep.supersede_voice()
        elif self.want_audio:
            self.voice_turns.supersede()
            self.near = False
            self.panel.partial.hide()

    def drafting(self):
        self.supersede_voice()
        if self.native.call:
            if not self.native.call.suspended:
                self.native.abort(manual=True)
            return
        if self.session and not self.modal:
            self.session.silence()
            if self.busy or self.narrating or self.pending:
                self.hold()

    def manual_hold(self):
        # A stop click retires queued ASR packets too. An ordinary speech
        # onset still needs the final transcript from its own utterance.
        self.supersede_voice()
        if self.deep and self.deep.analysis:
            self.deep.analysis.cancel()
        self.hold()

    def hold(self):
        if self.native.call:
            self.native.abort(manual=True)
            return
        # Interrupting a turn must not revoke the user's selected source, nor
        # implicitly authorize a replacement action.
        target = self.target
        if self.session:
            self.session.pause(self.steps, self.working, self.pending, self.text)
            self.session.after = monotonic()
        elif self.busy and self.question:
            if target:
                self.single_correction = self.question[-800:]
            elif self.reply:
                self.history += [
                    {"role": "user", "content": self.question},
                    {"role": "assistant", "content": self.text[:800] + "（被打断，按新指令继续）"},
                ]
                self.history = self.history[-16:]
        self.cancel()
        if target:
            self.target = target
            self.label_target()
            self.refresh()

    def silence(self):
        self.link.end()
        self.panel.mic.setChecked(False)
        self.near = self.want_audio = self.listening = False
        self.single_correction = ""
        self.cancel()
        self.question = self.text = ""

    def reset(self):
        self.silence()
        self.history.clear()
        self.panel.reset()

    def reject_step(self):
        if self.session:
            self.supersede_voice()
            self.hold()
            self.panel.add("已取消本轮，仍在观察。可以直接说新要求。", "hint")
        else:
            self.disarm()

    def disarm(self):
        sharing = bool(self.session or self.target)
        self.silence()
        if sharing:
            self.panel.add("已停止共享。", "hint")

    def cancel(self):
        # Discard late callbacks even when HTTP has already emitted the next chunk.
        self.stop.set()
        if self.session:
            self.session.deferred = None
        self.generation += 1
        self.voice.stop()
        if self.deep:
            self.deep.cancel()
        if self.reply and not self.text:
            self.reply.setText("已停止。")
        self.reply = None
        self.busy = False
        if not self.native.call or not self.native.call.io.pending:
            self.speaking = False
            self.pet.level = 0.0
        self.activity = ""
        self.target = self.pending = None
        self.panel.target.setText(" ")
        self.panel.target.setToolTip("取消窗口共享")
        self.steps = []
        self.panel.close_plan()
        self.panel.partial.hide()
        self.panel.virtual_cursor(None, "")
        if self.working:
            self.working = False
            self.restore_windows()
        self.refresh()

    def input(self, text):
        if text:
            if len(text) > 4000:
                self.panel.add("一次最多发送 4000 个字符。", "alert")
                return
            self.supersede_voice()
            self.panel.entry.clear()
            self.direct(text)

    def launch(self, func):
        self.threads = [t for t in self.threads if t.is_alive()]
        t = threading.Thread(target=func, daemon=True)
        self.threads.append(t)
        t.start()

    def work(self, func, *, always_run=False):
        token, stop = self.generation, self.stop

        def post(kind, value):
            if not stop.is_set() and not self.closing:
                self.message.emit(token, kind, value)

        def task():
            try:
                if always_run or not stop.is_set():
                    func(stop, post)
            except (providers.ProviderError, desktop.DesktopError, ValueError) as exc:
                post("error", str(exc))
            except Exception as exc:
                post("error", f"处理失败（{type(exc).__name__}），请重试。")

        self.launch(task)

    def start(self, text):
        if self.working or self.pending:
            return
        target = self.target
        self.cancel()
        self.stop = threading.Event()
        self.busy = True
        self.muted_turn = False
        self.target = target
        if target:
            self.label_target()
        self.question = text
        self.panel.add(text, "user")
        self.text = ""
        if self.session:
            self.session.begin(text)
            if not self.session.options.operate and not self.session.options.text_reply:
                self.reply = self.panel.add("…")
            self.analyze()
        elif target:
            if self.single_correction:
                self.question = (
                    "之前的任务已中断，请以最新指令为准，重新检查状态。原要求："
                    + self.single_correction
                    + "。最新指令："
                    + text
                )
                self.single_correction = ""
            self.analyze()
        else:
            self.activity = "正在想…"
            self.reply = self.panel.add("…")
            self.refresh()
            messages = turns.conversation(self.cfg.name, self.history, text)
            provider = self.cfg.provider
            self.work(lambda stop, post: turns.chat(provider, messages, stop, post))

    def analyze(self):
        self.activity = "正在读取窗口…"
        self.refresh()
        if self.session:
            self.link.request()
            return
        args = self.cfg.provider, self.target, self.question, self.steps.copy()
        self.work(lambda stop, post: turns.plan(*args, stop, post))

    def on_message(self, token, kind, value):
        if self.closing or token != self.generation or self.stop.is_set():
            return
        outcome = None
        if kind == "pointer":
            if self.working:
                self.panel.show_pointer(value)
            return
        if kind == "file_result":
            item, outcome = value
            self.working = False
            if item.direct:
                kind, value = "result", outcome
            else:
                kind, value = "executed", item.summary
        if self.native.call:
            if kind in ("executed", "error"):
                self.native.completed(kind, value, outcome=outcome)
            return
        if kind == "chunk":
            self.text += value
            self.reply.setText(self.text)
            if self.activity != "回复中":
                self.activity = "回复中"
                self.refresh()
            return
        if kind == "say":
            if self.cfg.read_aloud and not self.muted_turn:
                self.voice.say(value)
                self.refresh()
            return
        if kind == "status":
            self.activity = value
        elif kind == "finish":
            if self.steps:
                self.panel.virtual_cursor(None, "")
            if self.session:
                self.session.complete(value, self.steps)
            else:
                self.history.extend(
                    [
                        {"role": "user", "content": self.question},
                        {"role": "assistant", "content": value},
                    ]
                )
                self.history = self.history[-16:]
            self.reply = None
            self.busy = False
            self.activity = ""
        elif kind == "proposal":
            if operations.queue(self, value, len(self.steps) + 1):
                QTimer.singleShot(
                    operations.pause_before_step(self), lambda: self.auto_step(token, value)
                )
        elif kind == "executed":
            self.working = False
            self.restore_windows()
            self.steps.append(value)
            self.panel.add(outcome or operations.receipt(value), "hint")
            if outcome and self.session:
                self.session.remember("assistant", outcome)
            limit = 12 if self.session else 6
            if len(self.steps) >= limit:
                if self.session:
                    self.session.complete("本轮到达步骤上限，请用户核实。")
                self.cancel()
                self.panel.add(f"本轮已执行 {limit} 步，请核对结果。", "hint")
            else:
                if self.session:
                    self.session.after = monotonic()
                if self.deep:
                    self.text = ""
                self.analyze()
        elif kind == "result":
            active = self.session
            if active:
                active.complete(value, self.steps)
            self.cancel()
            self.panel.add(value)
            if active and self.cfg.read_aloud and not self.muted_turn:
                self.voice.say(turns.speakable(value))
            elif not active:
                self.panel.add("已停止共享。", "hint")
        elif kind == "error":
            if self.session:
                self.session.pause(self.steps, self.working)
            self.cancel()
            self.panel.add(value, "alert")
        self.refresh()

    def auto_step(self, token, proposal):
        if (
            self.generation == token
            and self.pending is proposal
            and self.session
            and not self.stop.is_set()
            and not self.near
            and not self.modal
        ):
            self.execute(automatic=True)

    def restore_windows(self):
        if not self.closing and self.input_hidden:
            self.pet.show()
            self.panel.show()
        self.input_hidden = False

    def execute(self, checked=False, *, automatic=False):
        operations.execute(self, automatic)

    def avoid_overlap(self, item):
        # Leave controls visible whenever they won't intercept Windows input.
        left, top, right, bottom = item.snapshot.rect
        for widget in (self.panel, self.pet):
            x, y, r, b = win32gui.GetWindowRect(int(widget.winId()))
            if left < r and top < b and right > x and bottom > y:
                self.input_hidden = True
                widget.hide()

    def label_target(self):
        mark = "图文" if self.target.vision else "文字"
        self.panel.target.setText(f" {mark}  ·  {self.target.title[:18]}")
        self.panel.target.setToolTip("单击取消共享  " + escape(self.target.title))

    def choose(self):
        if self.modal or self.busy or self.session:
            return
        self.open()
        self.silence()
        self.modal = dlg = PickWindow(self.panel, self.cfg.provider)
        if dlg.exec() and dlg.target:
            self.target = dlg.target
            self.label_target()
            self.panel.quick.hide()
            self.panel.welcome.hide()
            self.panel.add("输入或说出任务后才共享。每次点击确认只执行一步，按 Esc 可停止。", "hint")
        self.modal = None
        dlg.deleteLater()
        self.panel.entry.setFocus()
        self.refresh()

    def test_provider(self, provider):
        if self.probe:
            self.probe.set()
        self.probe = stop = threading.Event()

        def ask():
            try:
                if isinstance(provider, Engine):
                    probe_native(provider, stop)
                    if not stop.is_set():
                        self.checked.emit(stop, provider, "")
                    return
                msg = [{"role": "user", "content": "只回复 OK"}]
                answer = "".join(providers.stream(provider, msg, stop))
                error = "" if answer.strip() else "没有收到回复。"
            except (providers.ProviderError, LiveError) as exc:
                error = str(exc)
            except Exception:
                error = "连接测试未能完成。"
            if not stop.is_set():
                self.checked.emit(stop, provider, error)

        self.launch(ask)

    def tested(self, token, p, err):
        if token != self.probe or not isinstance(self.modal, (Preferences, NativePicker)):
            return
        self.modal.check.setEnabled(True)
        if isinstance(self.modal, NativePicker):
            self.modal.engine.setEnabled(True)
            self.modal.secret.setEnabled(True)
            self.modal.workspace.setEnabled(True)
            self.modal.update_info()
            if self.modal.selected() == p:
                self.modal.note(err or "握手成功，模型已就绪。未发送声音或画面。", bool(err))
            return
        try:
            if self.modal.selected() == p:
                self.modal.note(err or "连接成功，模型已返回文字。", bool(err))
        except providers.ProviderError:
            pass

    def preferences(self):
        if self.modal or self.working:
            return
        self.open()
        self.silence()
        self.modal = dlg = Preferences(self.panel, self.cfg)
        dlg.test.connect(self.test_provider)
        accepted = dlg.exec()
        if self.probe:
            self.probe.set()
            self.probe = None
        self.modal = None
        if accepted:
            cfg = dlg.cfg
            try:
                self.pet.switch(cfg.path)
            except Exception:
                self.panel.add("角色加载失败，保留原有角色。", "alert")
                cfg.character = self.cfg.character
            if cfg.provider != self.cfg.provider or cfg.character != self.cfg.character:
                self.reset()
            self.cfg = cfg
            self.panel.welcome.rename(cfg.name)
            self.voice.set_barge_in(cfg.headphones)
            self.save()
            self.refresh()
        dlg.deleteLater()

    def rig_error(self, error):
        self.cfg.character = ""
        self.panel.welcome.rename(self.cfg.name)
        self.panel.add(error, "alert")

    def quit(self):
        self.closing = True
        if self.modal:
            self.modal.reject()
        self.silence()
        self.tray.hide()
        self.panel.hide()
        self.pet.hide()
        QApplication.exit(0)

    def close(self):
        self.closing = True
        if self.probe:
            self.probe.set()
        self.stop.set()
        self.link.end()
        self.tray.hide()
        self.voice.close()
        self.pet.release()
        self.voice.wait_closed(2.0)
        for thread in self.threads:
            thread.join(0.3)
