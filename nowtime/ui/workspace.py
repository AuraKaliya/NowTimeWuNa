"""主桌面只负责查看、派发和撤销。实时协作仍由原来的会话持有。"""

from functools import partial
from secrets import token_hex
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTabWidget, QWidget

from nowtime.adapters.windows import workspace_host as host, workspace_pipe as pipe
from nowtime.application.workspace import Dispatch, Outbox, require
from nowtime.core.observation import DesktopError
from nowtime.ui.choices import Choice
from nowtime.ui.style import box, btn, label
from nowtime.ui.workspace_files import Copies


class Channel:
    """将查看器与每次配对分别绑定到对象身份，丢弃旧线程迟到的通知。"""

    def __init__(self, notify, run):
        self.stop = Event()
        self.commands = Outbox()
        self.thread = Thread(target=self._serve, args=(notify, run), daemon=False)
        self.thread.start()

    def _serve(self, notify, run):
        """阻塞 IO 不进入界面线程，出错先撤销再通知。"""
        try:
            run(self.commands, self.stop, lambda data: notify(self, data))
        except Exception:
            self.stop.set()
            notify(self, None)

    def alive(self):
        """与仅核对最近一条显示消息区分。"""
        return not self.stop.is_set() and self.thread.is_alive()


class Workspace(QWidget):
    """独立的任务入口。隐藏主控或只读查看器不撤销任务，退出应用才断开。"""

    changed = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("乌娜 · 工作桌面")
        self.resize(514, 550)
        self.setObjectName("workspace")
        self.setStyleSheet("""
            QWidget#workspace {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                stop:0 #DEEDFE, stop:0.62 #EEF1FF, stop:1 #F8EBEF);}
            QTabWidget::pane {border:1px solid white; border-radius:14px; background:rgba(255,255,255,105);}
            QTabBar::tab {padding:8px 14px; color:#516385; border-radius:9px;}
            QTabBar::tab:selected {background:rgba(255,255,255,185); color:#3345AB;}
            QPlainTextEdit {border:1px solid white; border-radius:12px; padding:8px; background:#FAFCFF;}
        """)
        self.viewer = self.peer = self.dispatch = self.child = None
        self.mode = self.pending = self.code = ""
        self.failed = self.recovering = self.virtual = False
        self.updated = monotonic()
        self.changed.connect(self._receive, Qt.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(300)
        body = box(self, True, 10, (18, 18, 18, 16))
        body.addWidget(label("工作桌面", "title"))
        body.addWidget(label("在独立环境中执行任务。要协作同一份打开的作品，请从对话面板进入实时协作。", "sub", True))
        tabs = QTabWidget()
        body.addWidget(tabs, 1)
        area = QWidget()
        tabs.addTab(area, "独立操作")
        self.copies = Copies()
        tabs.addTab(self.copies, "工作副本")
        stack = box(area, True, 9, (12, 14, 12, 12))
        self.environment = Choice()
        self.environment.setAccessibleName("独立输入环境")
        self.environment.addItems(["Windows 本机子会话", "已有 Hyper-V 虚拟机 · 实验性"])
        self.environment.currentIndexChanged.connect(self._environment)
        stack.addWidget(self.environment)
        self.vmid = QLineEdit()
        self.vmid.setMaxLength(80)
        self.vmid.setAccessibleName("目标虚拟机 VMId")
        self.vmid.setPlaceholderText("目标 VMId · 在宿主用 Get-VM 查看")
        stack.addWidget(self.vmid)
        self.status = label("", "option")
        stack.addWidget(self.status)

        def buttons(*items):
            """一行只显示当前可用的状态转换。"""
            row = box()
            for name, caption, slot in items:
                button = btn(caption, text=caption, kind="act" if name in ("launch","vm_pair","arm","send") else "flat")
                button.clicked.connect(slot)
                row.addWidget(button)
                setattr(self, name, button)
            row.addStretch()
            stack.addLayout(row)

        buttons(("launch","连接工作桌面",self._launch), ("resume","恢复已断开桌面",lambda: self._launch(True)),
                ("show_view","只读查看",lambda: self._view("show")),
                ("hide_view","隐藏",lambda: self._view("hide")), ("setup","进入设置",lambda: self._view("setup")),
                ("disconnect","断开",self._disconnect))
        buttons(("vm_pair","配对虚拟机",self._pair_vm),
                ("vm_reset","已核对来宾与结果，清除断线状态",self._acknowledge))
        self.hint = label("", "hint", True)
        self.hint.setTextFormat(Qt.PlainText)
        stack.addWidget(self.hint)
        buttons(("pair","生成配对码",self._pair), ("cancel","取消配对",self._cancel),
                ("arm","锁定为只读并授权",lambda: self._view("watch")), ("release","交还操作",self._release))
        self.escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self.escape.activated.connect(self.stop_task)
        self.words = QPlainTextEdit()
        self.words.setPlaceholderText("仅发送到已配对的窗口，最长 4000 字")
        self.words.setAccessibleName("工作桌面指令")
        self.words.setMaximumHeight(90)
        self.words.textChanged.connect(self._enable)
        stack.addWidget(self.words)
        buttons(("send","发送指令",self._send), ("halt","停止任务 · Esc",self.stop_task))
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setAccessibleName("工作桌面回执")
        self.result.setPlaceholderText("这里显示本轮核验结果")
        stack.addWidget(self.result, 1)
        self._refresh()

    @property
    def state(self):
        """任务状态由协议确认。"""
        return self.dispatch.state if self.dispatch else ""

    def _tick(self):
        """主界面长时间失去响应时，通信线程不再续期。"""
        self.updated = monotonic()

    def _environment(self, index):
        """仅在所有连接都已结束时允许切换，草稿不会跨环境迁移。"""
        if self.viewer or self.peer or self.failed or self.state or self.pending or index not in (0, 1):
            if index != int(self.virtual):
                self.environment.setCurrentIndex(int(self.virtual))
            return
        self.virtual = bool(index)
        self.words.clear()
        self.result.clear()
        self._refresh()

    def _available(self):
        """子会话要求只读查看器，来宾只依赖独立连接，不能在两者间降级。"""
        if self.failed or self.pending or not self.peer or not self.peer.alive():
            return False
        if self.virtual:
            return self.viewer is None and self.child is None
        return self.mode in ("hidden", "visible") and self.viewer and self.viewer.alive()

    def _ready(self):
        """可派发仅由授权回执和实时连接共同决定。"""
        return self.state == "idle" and self._available()

    def _enable(self):
        """指令草稿在本地修改，只有按下发送才派发。"""
        words = self.words.toPlainText()
        self.send.setEnabled(bool(self._ready() and words.strip() and len(words) <= 4000 and "\0" not in words))

    def _refresh(self):
        """状态、权限和任务进度取自同一份回执。"""
        state = self.state
        online = bool(self.child and self.viewer and not self.viewer.stop.is_set())
        change = online and not self.pending
        setup = self.mode == "setup"
        free = not (self.viewer or self.peer or self.failed or state or self.pending)
        self.environment.setEnabled(free)
        self.vmid.setVisible(self.virtual)
        self.vmid.setEnabled(free)
        self.vm_pair.setVisible(self.virtual and free)
        self.vm_reset.setVisible(self.virtual and self.failed and not self.peer)
        self.launch.setVisible(not self.virtual and free)
        self.resume.setVisible(not self.virtual and self.viewer is None)
        self.arm.setText("已关闭查看器，授权操作" if self.virtual else "锁定为只读并授权")
        change = change or (self.virtual and self._available())
        self.show_view.setVisible(change and self.mode == "hidden")
        self.hide_view.setVisible(change and self.mode in ("visible","setup"))
        self.setup.setVisible(not self.virtual and change and not setup and state in ("","pairing","bound") and not self.failed)
        self.disconnect.setVisible(bool(self.viewer and not self.viewer.stop.is_set() and not self.pending
                                        and (not state or self.failed or state == "stopping")
                                        or self.virtual and state == "stopping"))
        self.disconnect.setText("中止连接" if state == "stopping" else "断开")
        self.pair.setVisible(not self.virtual and change and setup and not state and not self.failed)
        self.cancel.setVisible(state == "pairing")
        self.arm.setVisible(change and state == "bound" and not self.failed)
        self.release.setVisible(change and state in ("bound","idle","review") and not self.failed)
        self.words.setVisible(state in ("idle","sending","running","stopping","review"))
        self.words.setEnabled(bool(self._ready()))
        self.send.setVisible(state == "idle")
        self.halt.setVisible(state in ("sending","running"))
        self._enable()
        if self.failed:
            self.status.setText("连接异常 · 已停止派发")
            self.hint.setText("未确认执行端已退出，请核对工作桌面。不会切回主桌面执行。")
            return
        status = {"pairing":"等待配对","bound":"待核对授权","arming":"正在授权","idle":"可派发",
                  "sending":"正在发送","running":"执行中","stopping":"正在停止","review":"结果待查",
                  "releasing":"正在交还"}
        if state == "review" and self.dispatch.last["result"] == "takeover":
            status["review"] = "输入已暂停，等待交还"
        modes = {"hidden":"已隐藏","visible":"只读查看","setup":"手动设置"}
        if self.virtual:
            text = "独立来宾  ·  " + status.get(state, "未配对")
        elif not online:
            text = "未连接" if not self.viewer else "正在断开" if self.viewer.stop.is_set() else "正在连接…"
        else:
            text = modes[self.mode] + "  ·  " + status.get(state,"未配对")
        self.status.setText(text)
        if self.virtual and not state:
            hint = "在专用 Windows 虚拟机基本会话中打开目标和「虚拟机工作端.cmd」。此入口不会启动或配置虚拟机。"
        elif not self.virtual and not online:
            hint = "需要 Windows 本机子会话。不会自动修改系统设置。断开保留会话。恢复只尝试接回当前用户已断开的原桌面，不重放任务。"
        elif state == "pairing":
            code = " ".join(self.code[i:i+4] for i in range(0, len(self.code), 4))
            hint = f"配对码  {code}\n两分钟内在工作端输入。请勿分享。"
        elif self.dispatch:
            scope = self.dispatch.scope
            actions = {"click":"点击", "scroll":"滚动", "drag":"拖动"}
            mode = ("控件 · 后台操作" if scope.mode == "controls" else
                    "视觉 · " + ("、".join(actions[g] for g in scope.gestures) or "仅定位"))
            hint = f"{scope.title}\n{scope.provider[:56]}  ·  {mode}"
            if state == "bound":
                hint += "\n授权前请将目标置于工作桌面" + ("前台。" if scope.mode == "visual" else "后台。")
        elif setup:
            hint = "在工作桌面打开目标应用，再运行项目目录的「工作桌面.cmd」，选择目标和权限。"
        else:
            hint = "进入设置可手动操作。只读查看或隐藏不暂停任务。断开前请保存作品，结束时可在工作桌面内注销。"
        if self.virtual and self.dispatch and state != "pairing":
            hint += ("\n无法锁定外部查看器。请关闭查看器后再授权。" if state == "bound" else
                     "\n虚拟机查看器不受主控锁定。需要接管时请先交还操作。")
        self.hint.setText(hint)

    def _launch(self, recover=False):
        """不在应用启动或打开面板时创建会话。"""
        if self.virtual or self.viewer or self.failed and not recover:
            return
        self.recovering = recover
        self.result.clear()
        self.viewer = Channel(self.changed.emit, partial(host.run_viewer, recover=recover))
        self._refresh()

    def _view(self, command):
        """交互入口受配对状态约束。只读确认前禁止授权。"""
        if self.virtual:
            if command == "watch" and self.state == "bound" and self._available():
                self.peer.commands.put(self.dispatch.arm())
                self._refresh()
            return
        if not self.child or self.pending or not self.viewer or not self.viewer.alive():
            return
        if command == "setup" and (self.failed or self.state not in ("","pairing","bound")):
            return
        if command == "watch" and self.state != "bound":
            return
        self.pending = command
        self.viewer.commands.put(command)
        self._refresh()

    def _pair(self):
        """一套配对码只用于一次连接。主控和工作端都不能远程改变对方的设置。"""
        if self.virtual or self.state or self.failed or self.pending or self.mode != "setup":
            return
        self.dispatch = Dispatch()
        self.code = code = pipe.pairing_code()
        viewer, child = self.viewer, self.child

        def serve(commands, stop, emit):
            """以当前查看器的寿命约束此次配对。"""
            link = pipe.accept(code, child, stop)
            try:
                host.serve_parent(link, stop, commands, emit,
                                  lambda: viewer.alive() and monotonic() - self.updated < 2)
            finally:
                link.close()

        self.peer = Channel(self.changed.emit, serve)
        self._refresh()

    def _pair_vm(self):
        """只为指定来宾监听一次，绑定后复用单窗工作端和逐步执行协议。"""
        from nowtime.adapters.windows import workspace_vm as vm

        if not self.virtual or self.viewer or self.peer or self.failed or self.state or self.pending:
            return
        try:
            target = vm.target_id(self.vmid.text())
            vm.host_ready()
        except DesktopError as exc:
            self.result.setPlainText(str(exc))
            return
        self.result.clear()
        self.dispatch = Dispatch()
        self.code = code = token_hex(16).upper()

        def serve(commands, stop, emit):
            """来宾没有本机查看器，主控和来宾仍须持续互相确认存活。"""
            link = vm.accept(code, target, stop)
            try:
                host.serve_parent(link, stop, commands, emit, lambda: monotonic() - self.updated < 2)
            finally:
                link.close()

        self.peer = Channel(self.changed.emit, serve)
        self._refresh()

    def _acknowledge(self):
        """人工核对后只清除本地断线状态，不恢复任务或授权。"""
        if self.virtual and self.failed and not self.peer and not self.viewer:
            self.failed = False
            self.result.setPlainText("已清除本地断线状态。继续操作需重新配对。")
            self._refresh()

    def _cancel(self):
        """尚未授权时撤销配对，迟到的作用域不会被采用。"""
        if self.state == "pairing":
            self.peer.stop.set()
            self.peer = self.dispatch = None
            self.code = ""
            self._refresh()

    def _send(self):
        """仅将用户亲自确认的原话发给已核对的环境，不允许跨环境重试。"""
        if self._ready() and self.send.isEnabled():
            self.peer.commands.put(self.dispatch.run(self.words.toPlainText()))
            self.words.clear()
            self.result.setPlainText("已请求派发，等待工作端确认。")
            self._refresh()

    def stop_task(self):
        """停止后等待执行退出，不能直接将按钮变为已交还。"""
        if self.state in ("sending","running"):
            self.peer.commands.put(self.dispatch.stop())
            self._refresh()

    def _release(self):
        """用户重新获得交互资格必须等到 released。"""
        if self.state in ("idle","review","bound") and not self.pending:
            self.peer.commands.put(self.dispatch.release())
            self._refresh()

    def _disconnect(self):
        """明确断开，查看器隐藏只改变可见性。"""
        if (self.viewer or self.virtual) and self.state == "stopping":
            # 卡在应用回收阶段也能断开，不能据此开放交互或宣称已停止。
            self._lost(False)
        if self.viewer and (not self.state or self.failed):
            self.viewer.stop.set()
        self._refresh()

    def _receive(self, sender, data):
        """从不同线程送达的事件只能作用于创建它的连接。"""
        if sender is None or sender not in (self.viewer, self.peer):
            return
        try:
            if sender is self.viewer:
                self._display(data)
            else:
                self._reply(data)
        except (DesktopError, TypeError, KeyError, ValueError):
            if self.state == "pairing" and sender is self.peer:
                self._cancel()
                self.result.setPlainText("未配对。请核对工作端和配对码后重新尝试。")
            else:
                self._lost(sender is self.viewer)
        self._refresh()

    def _lost(self, viewer):
        """断线不推断动作未生效，也不开放设置供人机同时接管。"""
        self.failed = self.failed or self.state in ("arming","idle","sending","running","stopping","review","releasing")
        if self.peer:
            self.peer.stop.set()
        self.peer = self.dispatch = None
        self.code = self.pending = ""
        self.words.clear()
        if viewer:
            self.viewer.stop.set()
            self.viewer = self.child = None
            self.mode = ""
        if self.virtual:
            self.result.setPlainText("请在来宾核对工作端已退出和作品结果。旧任务不会重放。"
                                     if self.failed else "虚拟机连接中断，请重新核对环境和配对码。")
        elif self.failed:
            self.result.setPlainText("未确认工作端已退出。请先只读查看，断开后可尝试恢复原桌面，重新配对前请核对已有操作。")
        else:
            self.result.setPlainText("连接未建立或已中断。请检查子会话设置及查看器构建状态。")

    def _display(self, data):
        """以已确认的显示状态为准，手动关闭查看器也视作隐藏。"""
        require(type(data) is str)
        if data.startswith("ready "):
            require(not self.child and 0 < int(data[6:]) < 0xffffffff)
            self.child, self.mode = int(data[6:]), "hidden"
            if self.recovering:
                self.failed = self.recovering = False
                self.result.setPlainText("已连接当前关联的工作桌面。请只读核对是否为原桌面，旧任务不会恢复。")
        elif data == "busy":
            require(self.child and self.pending == "setup")
            self.pending = ""
            self.result.setPlainText("旧操作仍在退出，当前只能只读查看。请稍后再进入设置。")
        elif (reason := host.disconnect_reason(data)) is not None:
            require(not self.child and not self.peer and not self.viewer.stop.is_set())
            self.viewer = None
            advice = ("连接超时。可检查本机子会话服务或选用已配置的独立虚拟机。"
                      if reason == 516 else "请核对本机子会话服务和连接条件。")
            self.result.setPlainText(f"未建立 Windows 本机子会话连接（断开码 {reason}）。{advice}未向主桌面派发任务。")
        elif data == "disabled":
            require(not self.child and not self.peer)
            self.viewer = None
            self.result.setPlainText("Windows 子会话尚未启用。请参阅项目使用说明中“独立工作桌面”的启用步骤。未修改系统。")
        elif data == "closed":
            require(self.viewer.stop.is_set() and not self.peer)
            self.viewer = self.child = None
            self.mode = self.pending = ""
            if not self.failed:
                self.result.setPlainText("查看器已断开，未注销工作会话。")
        else:
            require(self.child and data in ("hidden","visible","setup"))
            expected = {"setup":"setup","watch":"visible","show":"visible","hide":"hidden"}.get(self.pending)
            require(data == expected or data == "hidden")
            self.mode = data
            if data == expected:
                command, self.pending = self.pending, ""
                if command == "watch":
                    require(self.peer and self.peer.alive() and self.viewer.alive())
                    self.peer.commands.put(self.dispatch.arm())

    def _reply(self, data):
        """区分受理、已核验、仅定位和待查。"""
        require(type(data) is dict)
        start = self.dispatch.update(data)
        if start:
            require(self._available())
            self.peer.commands.put(start)
        self.code = ""
        if data["op"] == "unready":
            self.result.setPlainText("工作窗口未就绪。请核对来宾窗口、前后台与输入状态，再授权。" if self.virtual
                                     else "工作窗口未就绪。请进入设置核对窗口身份、遮挡和前后台，再授权。")
        elif data["op"] == "accepted":
            self.result.setPlainText("工作端已受理，正在核对目标。" if start else "已请求撤销，等待确认。")
        elif data["op"] == "done":
            labels = {"complete":"已核验", "located":"已定位", "blocked":"未完成",
                      "stopped":"已停止", "uncertain":"待核对", "takeover":"已暂停"}
            self.result.setPlainText(f"{labels[data['result']]}  ·  已核实 {data['steps']} 步\n{data['message']}")
        elif self.state == "released":
            self.peer = self.dispatch = None
            self.words.clear()
            self.result.appendPlainText("工作端已交还，可在虚拟机内手动操作。" if self.virtual
                                        else "工作端已交还。进入设置后可手动操作。")

    def shutdown(self):
        """退出主程序先撤销配对，再通知查看器关闭。工作线程持有资源直到真实退出。"""
        self.timer.stop()
        self.copies.shutdown()
        for channel in (self.peer, self.viewer):
            if channel:
                channel.stop.set()
        self.hide()
