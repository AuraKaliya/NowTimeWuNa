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
from nowtime.application.api import SessionCommands
from nowtime.application.ports import settings as preferences, models
from nowtime.application import coordination
from nowtime.application.actions import handover, pointer
from nowtime.ui.input_control import ControlMonitor
from nowtime.application.actions import dispatch as operations
from nowtime.adapters.models import compatible as providers
from nowtime.application import session as realtime
from nowtime.application.conversation import turns
from nowtime.application.conversation.listening import VoiceTurns
from nowtime.ui.dialogs import Preferences, LivePicker
from nowtime.application.modes.standard import LiveLink
from nowtime.application.modes.native import NativeHub
from nowtime.adapters.models.live.protocol import ENGINES, Engine, LiveError
from nowtime.adapters.models.live.wire import probe as probe_native
from nowtime.ui.panel import Panel
from nowtime.ui.pet import Pet
from nowtime.adapters.settings import PREFS, Settings
from nowtime.paths import ROOT
from nowtime.adapters.audio.streaming_asr import Voice


class Companion(QObject):
    message = Signal(int, str, object)
    audio = Signal(object, str, object)
    checked = Signal(object, object, str)

    def __init__(self, cfg: Settings, *, prefs_path=PREFS):
        super().__init__()
        self.cfg = cfg
        self.prefs_path = prefs_path
        self.closing = False
        self.modal = None
        self.probe = None
        self.history = []
        self.commands = SessionCommands(self)
        self.stop = threading.Event()
        self.busy = self.listening = False
        self.reply = None
        self.steps = []
        self.activity = self.question = self.text = ""
        self.input_hidden = self.working = False
        self.threads = []
        self.near = False
        self.heard_until = 0.0
        self.mic_epoch = 0
        self.voice_turns = VoiceTurns()
        self.want_audio = False
        self.not_before = 0.0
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
        self.control_monitor = ControlMonitor(self)
        w.escape_key.connect(self.control_monitor.panel_escape)
        w.dismiss.connect(self.dismiss)
        w.submit.connect(self.submit)
        w.task_requested.connect(lambda facts, text: coordination.quick(self, facts, text))
        w.interrupt.connect(self.manual_hold)
        w.drafting.connect(self.drafting)
        w.live.clicked.connect(self.configure_session)
        w.end_live.clicked.connect(self.disarm)
        w.mic.toggled.connect(self.listen)
        w.pointer_changed.connect(self.pointer_preference)
        w.settings.clicked.connect(self.preferences)
        w.target.clicked.connect(self.disarm)
        w.fresh.clicked.connect(self.reset)
        for button, decide in ((w.approve, self.commands.approve), (w.reject, self.commands.reject)):
            button.pressed.connect(lambda b=button: b.setProperty("action_id", self.commands.snapshot().action_id))
            button.clicked.connect(lambda checked=False, b=button, call=decide: call(b.property("action_id")))
        self.tray = QSystemTrayIcon(QIcon(str(ROOT / "assets/nowtime.ico")), self)
        self.tray.setToolTip("NowTime · 点击打开对话")
        self.menu = QMenu()
        self.menu.setWindowFlag(Qt.WindowStaysOnTopHint)
        self.menu.addAction("打开对话", self.open)
        self.tray_live = self.menu.addAction("实时协作", self.open_live)
        self.menu.addAction("资料学习…", self.open_references)
        w.more.menu().addAction("打开任务检查点…", self.open_checkpoints)
        w.more.menu().addAction("资料学习…", self.open_references)
        self.menu.addAction("模型与偏好", self.preferences)
        self.menu.addMenu(w.pointer_menu)
        self.menu.addAction("停止任务并关麦", self.silence)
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
        # 冷启动只显示，用户显式唤回面板时才请求前台与输入焦点。
        self.pet.show()
        self.dock()
        self.panel.show()
        self.refresh()

    @property
    def generation(self):
        """沿用工作线程的原有代次查询入口。"""
        return self.commands.generation

    @property
    def pending(self):
        """所有模式共用一个待审批动作。"""
        return self.commands.pending

    @pending.setter
    def pending(self, item):
        """提议更换时撤销旧动作的恢复资格。"""
        if self.commands.pending is not item and self.session:
            self.session.deferred = None
        self.commands.pending = item

    @property
    def session(self):
        return self.link.current

    @property
    def target(self):
        """临时任务与持续观察共用会话持有的范围。"""
        s = self.session
        return s.source if s and s.options.once else None

    def open_live(self):
        self.open()
        if not self.session:
            self.configure_session()

    def configure_session(self):
        """首页、菜单和托盘共用一个授权页，确认后才启动设备与连接。"""
        w = self.panel
        w.live.setChecked(bool(self.session))
        if self.modal or self.working or self.closing:
            return
        if self.session:
            self.disarm()
            return
        if self.busy:
            return
        self.open()
        had_mic = w.mic.isChecked()
        self.silence()
        self.modal = dlg = LivePicker(w, self.cfg)
        dlg.voice.setChecked(had_mic)
        dlg.test.connect(self.test_provider)
        try:
            accepted = dlg.exec()
        finally:
            self.modal = None
            if self.probe:
                self.probe.set()
                self.probe = None
            dlg.clear_credentials()
            dlg.deleteLater()
        if accepted and not self.closing:
            options = dlg.result_options
            if options.native:
                self.cfg.native_engine = ENGINES.index(options.native) + 1
                self.save()
            self.commands.start(options)
            return
        if had_mic and not self.closing:
            w.mic.setChecked(True)

    def receive_audio(self, kind, value):
        # Wake HTTP/desktop waits directly. All UI state is mutated by queued slots.
        epoch = self.mic_epoch
        if kind in VoiceTurns.KINDS:
            with self.voice_turns.lock:
                if not self.want_audio or self.closing or self.deep or self.native.call:
                    return
                stamp = self.voice_turns.stamp(kind, value)
                epoch = stamp, self.voice_turns.sequence
                if stamp != self.voice_turns.epoch:
                    return
                if (self.busy or self.pending or self.working) and (kind == "onset" or (kind in ("partial", "final") and value)):
                    self.stop.set()
        elif kind == "error" and self.want_audio and not self.deep and not self.native.call:
            # 失去正在使用的纠偏通道时，不得继续提交下一步。
            self.stop.set()
        if not self.closing:
            self.audio.emit(epoch, kind, value)

    def checked_audio(self, epoch, kind, value):
        if self.native.call or self.deep:
            return
        if kind in VoiceTurns.KINDS:
            if self.want_audio and epoch == (self.voice_turns.epoch, self.voice_turns.sequence):
                self.on_audio(kind, value)
            return
        if epoch == self.mic_epoch:
            self.on_audio(kind, value)

    def poll_escape(self):
        if self.near and monotonic() > self.heard_until:
            self.near = False
            self.panel.partial.hide()
            self.refresh()
        if not self.modal and (
            self.busy or self.session or self.target or self.panel.mic.isChecked()
        ):
            down = bool(win32api.GetAsyncKeyState(27) & 0x8000)
            if self.session:
                self.control_monitor.poll(down)
            elif down:
                self.silence()

    def save(self):
        self.cfg.size = self.pet.height()
        self.cfg.pos = [self.pet.x(), self.pet.y()]
        try:
            preferences.save(self.cfg, self.prefs_path)
        except OSError:
            self.panel.add("无法保存偏好，请确认项目 data 目录可写。", "alert")

    def refresh(self):
        view = self.commands.publish()
        w = self.panel
        native = self.native.call
        state = self.activity
        teaching = self.session and self.session.lesson is not None
        if self.session:
            w.task_state(bool(teaching), local=not self.session.options.native)
        if handover.paused(self):
            state = "已让出控制 · 说或输入“继续”恢复"
        elif teaching:
            state = "示范中 · 仅本机记录"
        elif self.near:
            state = "听你说…"
        elif view.action_id and operations.autonomous(self):
            state = "正在核对前台目标…" if operations.controlled(self) else "正在后台操作…"
        elif view.action_id:
            state = "即将导航" if operations.automatic_navigation(self) else "等待确认"
        elif self.target and not state:
            state = view.observation
        elif self.session and self.session.notice_stop:
            state = "正在判断变化…"
        typed = bool(self.deep and self.deep.audio_off)
        if typed and not state:
            state = "文字输入"
        if not state:
            state = "正在听" if self.listening else "正在连接" if native or self.deep else "就绪"
        w.set_activity(state)
        if self.deep:
            provider = self.session.options.provider
            service = (provider.model if provider else "仅本机") + (" · 文字输入" if typed else " · 本机听写") + " · 文字回复"
        elif native:
            service = native.engine.model
        else:
            provider = self.session.options.provider if self.session and self.session.options.provider else self.cfg.provider
            service = f"{provider.name} / {provider.model}"
        w.status.setToolTip(escape(f"{state}\n{service}"))
        self.pet.ear = self.listening
        self.pet.working = view.executing
        waiting = bool(self.target and self.session.goal.waiting)
        w.busy(bool(self.busy or teaching))
        w.live.setEnabled(bool(self.session) or not self.busy)
        w.sync_menu()
        self.tray_live.setEnabled(w.live.isEnabled())
        w.settings.setEnabled(not self.working)
        w.fresh.setEnabled(not self.working)
        w.mic.setEnabled(True)
        # 语音与音画共享启动时会阻断麦克风信号，显示只跟随实际开关状态。
        w.mic_state(w.mic.isChecked())
        w.mic.setToolTip("关闭麦克风" if w.mic.isChecked() else "开启麦克风 · 操作时可以随时改口")
        w.approve.setEnabled(not self.near and not operations.autonomous(self))
        w.target.setVisible(bool(self.target and not self.pending))
        if self.target:
            self.label_target()
            if self.session.goal.paused:
                w.entry.setPlaceholderText("已暂停，可补充要求或说何时继续…")
            elif waiting or self.session.goal.observing:
                w.entry.setPlaceholderText("可直接说或打字补充、改口 · 双按 Esc 结束")
            else:
                w.entry.setPlaceholderText("描述本次目标，发送后才读取窗口…")
        elif native:
            w.mic.setToolTip("关闭麦克风并结束音画共享")
            w.entry.setPlaceholderText("随时说话，或输入修改后的要求…")
        elif typed:
            w.mic.setToolTip("开启麦克风")
            w.entry.setPlaceholderText("麦克风已关闭，请打字，双按 Esc 结束共享…")
        elif self.deep:
            w.mic.setToolTip("关闭麦克风" if self.session.source else "关闭麦克风并结束协作")
            w.entry.setPlaceholderText("可随时说话或打字改口，双按 Esc 结束…")
        elif self.busy:
            w.entry.setPlaceholderText("可随时改指令，回车发送…")
        elif self.session:
            w.entry.setPlaceholderText(
                "继续指挥，或问问当前画面…"
                if self.session.options.operate
                else "问问当前画面，或比较刚才的变化…"
            )
        else:
            w.entry.setPlaceholderText("想问什么，或需要我做什么？")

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

    def listen(self, enabled):
        if self.native.call or self.deep:
            if not enabled:
                if self.deep and self.session.source:
                    self.deep.mute()
                    if (self.busy or self.pending or self.working) and self.stop.is_set():
                        self.hold()
                    self.refresh()
                else:
                    self.disarm()
            elif self.deep and self.deep.audio_off:
                self.deep.retry_audio()
            return
        if not enabled and (self.busy or self.pending or self.working) and self.stop.is_set():
            self.hold()
        self.mic_epoch += 1
        self.want_audio = bool(enabled)
        self.voice_turns.supersede(reset=True)
        self.near = False
        if not enabled:
            self.link.preview()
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
        if kind == "listening":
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
            if not self.voice.capturing:
                w.mic.setChecked(False)
            else:
                return
            w.add(str(value), "alert")
        elif kind in ("onset", "quiet", "partial", "final") and w.mic.isChecked() and self.listening:
            if self.modal:
                return
            if self.session and getattr(self.session, "lesson", None) is not None:
                from nowtime.application.skills.teaching import Lesson
                if isinstance(self.session.lesson, Lesson):
                    if kind == "final" and realtime.command(value) in ("end", "hold"):
                        self.direct(value)
                    return
            draft = self.voice_turns.draft
            if kind == "quiet":
                self.near = False
                draft.quiet = True
                self.not_before = monotonic() + 1.2
                if draft.prefix and not draft.partial:
                    self._await_continuation()
            elif kind in ("onset", "partial"):
                if kind == "onset":
                    draft.onset()
                self.near = not draft.quiet
                self.heard_until = monotonic() + 3.0
                self.not_before = monotonic() + 2.0
                if self.session:
                    self.session.silence()
                if self.busy or self.pending or self.working:
                    self.hold()
                if kind == "partial":
                    words, revised = draft.revise(value)
                    if revised:
                        self.link.preview(words)
                    w.partial.setText("正在听  " + words[-17:])
                    w.partial.show()
                else:
                    self.link.preview()
            else:
                self.link.preview()
                words = draft.finish(value)
                if words is None:
                    w.partial.setText("继续听  " + draft.prefix[-18:])
                    w.partial.show()
                    if draft.quiet:
                        self._await_continuation()
                    return
                self.near = False
                self.not_before = monotonic() + 1.0
                w.partial.hide()
                if words:
                    if self.session and getattr(self.session.options, "once", False) is True:
                        self.commands.submit(self.session.session_id, words, expected_turn=self.generation)
                    else:
                        self.direct(words)
        self.refresh()

    def _await_continuation(self):
        """没听清续句时明确放弃前半句，旧定时任务不得清除新一轮。"""
        turns = self.voice_turns
        stamp = turns.epoch, turns.sequence
        def expire():
            draft = turns.draft
            if (not self.closing and stamp == (turns.epoch, turns.sequence)
                    and draft.quiet and draft.prefix and not draft.partial):
                draft.reset()
                self.panel.partial.hide()
                self.panel.add("没听清后半句，请再说一次。", "hint")
        QTimer.singleShot(1650, expire)

    def direct(self, text):
        """处理暂停、改口与正式指令。"""
        return coordination.direct(self, text)

    def supersede_voice(self):
        self.link.preview()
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
            if self.busy or self.pending:
                self.hold()

    def manual_hold(self):
        if self.session and getattr(self.session.options, "once", False) is True:
            self.disarm()
            return
        # A stop click retires queued ASR packets too. An ordinary speech
        # onset still needs the final transcript from its own utterance.
        self.supersede_voice()
        if self.deep and self.deep.analysis:
            self.deep.analysis.cancel()
        if self.session and self.session.lesson is not None:
            from nowtime.application.skills.teaching import command
            command(self, "放弃示范")
            return
        self.hold()

    def hold(self):
        """撤销本轮并保留共享范围。"""
        return coordination.hold(self)

    def silence(self):
        self.link.end()
        self.panel.mic.setChecked(False)
        self.near = self.want_audio = self.listening = False
        self.cancel()
        self.question = self.text = ""

    def reset(self):
        self.silence()
        self.history.clear()
        self.panel.reset()

    def reject_step(self):
        if self.session and not self.target:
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
        """终止当前工作并使旧回调失效。"""
        return coordination.cancel(self)

    def submit(self, text):
        """将面板正式输入交给当前会话，草稿走单独的撤销路径。"""
        if not text:
            return
        if len(text) > 4000:
            self.panel.add("一次最多发送 4000 个字符。", "alert")
            return
        state = self.commands.snapshot()
        self.supersede_voice()
        self.panel.entry.clear()
        self.commands.submit(state.session_id, text, expected_turn=state.turn_id)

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
        """开始一轮正式对话或桌面操作。"""
        return coordination.start(self, text)

    def analyze(self):
        """按作用范围发起分析。"""
        return coordination.analyze(self)

    def on_message(self, token, kind, value):
        """按代次核对工作结果并决定是否继续。"""
        return coordination.on_message(self, token, kind, value)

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
        """只在操作位置或拖动路径可能被挡住时避让，尽量保留接管入口和执行提示。"""
        left, top, right, bottom = item.snapshot.rect
        if operations.controlled(self):
            if item.object_action or item.action["type"] == "key":
                return
            start, end = pointer.route(item)
            if start and end:
                x1, y1 = start.physical
                x2, y2 = end.physical
                left, top = min(x1, x2), min(y1, y2)
                right, bottom = max(x1, x2) + 1, max(y1, y2) + 1
        for widget in (self.panel, self.pet):
            x, y, r, b = win32gui.GetWindowRect(int(widget.winId()))
            if left < r and top < b and right > x and bottom > y:
                self.input_hidden = True
                widget.hide()

    def label_target(self):
        mark = "图文" if self.target.vision else "文字"
        scope = "只读" if self.session.goal.read_only else self.session.options.mode
        if self.session.goal.waiting:
            scope = "已暂停读屏"
        self.panel.target.setText(f" 结束任务  ·  {scope}  ·  {mark}  ·  {self.target.title[:14]}")
        self.panel.target.setToolTip("单击取消共享  " + escape(self.target.title))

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
                answer = models.probe(provider, msg, stop)
                error = "" if answer.strip() else "没有收到回复。"
            except (providers.ProviderError, LiveError) as exc:
                error = str(exc)
            except Exception:
                error = "连接测试未能完成。"
            if not stop.is_set():
                self.checked.emit(stop, provider, error)

        self.launch(ask)

    def tested(self, token, p, err):
        if token != self.probe or not isinstance(self.modal, (Preferences, LivePicker)):
            return
        self.modal.check.setEnabled(True)
        if isinstance(self.modal, LivePicker):
            self.modal.models.setEnabled(True)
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

    def open_references(self, *, suggested=None):
        """资料管理与模型请求、桌面操作隔离。"""
        from nowtime.ui.references import ReferenceDialog

        s = self.session
        if (self.modal or self.busy or self.pending or self.working or self.near or self.native.call or self.target
                or not self.action_fence.released.is_set() or s and s.lesson):
            self.panel.add("请在当前任务结束后打开资料学习。", "hint")
            return
        if s:
            s.silence()
            s.reviewing = True
        self.supersede_voice()
        self.modal = dialog = ReferenceDialog(self)
        try:
            if suggested:
                dialog.fill(suggested)
                dialog.note("这是本次工程观察的草案。请核实适用范围后保存。", False)
            if dialog.exec():
                self.panel.add("资料已保存，可用“查资料”加关键词查阅。", "hint")
        finally:
            if s:
                s.reviewing = False
            self.modal = None
            self.supersede_voice()
            dialog.deleteLater()

    def open_checkpoints(self, *, save=False):
        """只在任务空闲时审阅。打开摘要不会开始共享或请求模型。"""
        from nowtime.ui.checkpoints import review

        review(self, save)

    def open_skills(self, suggested=None):
        """只在任务空闲时审阅。关闭对话框后再次绑定当前授权，丢弃期间排队的旧语音。"""
        from nowtime.ui.skills import SkillDialog
        from nowtime.application.skills import run

        s = self.session
        if (not s or self.native.call or self.busy or self.pending or self.working or self.near or self.modal
                or not self.action_fence.released.is_set()):
            self.panel.add("请在实时协作的任务空闲时打开技能库。", "hint")
            return
        s.silence()
        self.supersede_voice()
        dlg = self.modal = SkillDialog(self, suggested)
        s.reviewing = True
        try:
            accepted = dlg.exec()
        finally:
            s.reviewing = False
            self.modal = None
            self.supersede_voice()
            dlg.deleteLater()
        if accepted and self.session is s and not s.closed.is_set():
            try:
                question = "执行已审阅的技能" + (dlg.ready.name or "草案")
                run.start(self, dlg.ready, dlg.original, question)
            except desktop.DesktopError as exc:
                self.panel.add(str(exc), "alert")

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
