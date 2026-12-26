"""本机工作桌面的独立配对入口。仅在此处选择窗口与授权手势。"""

from html import escape
from threading import Event, Thread

import win32gui
import win32ts
from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QLineEdit, QScrollArea, QWidget

from nowtime.adapters.models.compatible import check_credentials
from nowtime.core.profiles import ProviderError
from nowtime.adapters.settings import Settings
from nowtime.adapters.apps.exploration import workspace_target
from nowtime.adapters.windows import foreground, window_capture, window_tree, workspace_pipe
from nowtime.application.session import Options
from nowtime.application.workspace import Scope, Worker
from nowtime.core.observation import DesktopError, Source
from nowtime.paths import PATHS
from nowtime.ui.choices import KIND, Choice
from nowtime.ui.dialogs import Sources, Switch
from nowtime.ui.glass import Glass
from nowtime.ui.style import box, btn, label


_CHANGED = "工作窗口或所属进程已变化，请刷新并重新选择。"


def _owner(source):
    """列表分类只用于展示。配对前后分别核对归属、可用性与进程出生信息。"""
    hwnd = source.hwnd
    try:
        if (window_tree.identify(hwnd) != (source.pid, source.title)
                or win32ts.ProcessIdToSessionId(source.pid) != PATHS.work_session
                or foreground.foreground_root(hwnd) != hwnd or win32gui.GetWindow(hwnd, 4)):
            raise DesktopError(_CHANGED)
        return window_tree.process(source.pid)
    except (DesktopError, OSError, win32gui.error):
        raise DesktopError(_CHANGED) from None


class _Connection(Thread):
    """每次配对独立持有一次性码、停止信号、管道和执行器。线程不接触界面。"""

    def __init__(self, code, options, owner, settings, scope):
        """冻结用户看到的模型与授权，不从主控消息或后续配置覆盖。"""
        super().__init__(name="workspace-agent", daemon=False)
        self.code, self.options, self.owner = code, options, owner
        self.settings, self.scope = settings, scope
        self.stop, self.connected = Event(), Event()
        self.message = "配对未完成，请检查两侧状态。"

    def run(self):
        """先验证对端再创建执行器。Worker 等待执行退出并回收资源后才能断开。"""
        link = None
        try:
            from nowtime.adapters.windows.workspace_task import Executor

            if PATHS.guest:
                from nowtime.adapters.windows import workspace_vm
                link = workspace_vm.connect(self.code.replace(" ", "").upper(), self.stop)
            else:
                link = workspace_pipe.connect(self.code, self.stop)
            self.code = ""
            if self.stop.is_set():
                return
            if _owner(self.options.source) != self.owner:
                raise DesktopError(_CHANGED)
            executor = Executor(self.options, self.owner, self.settings)
            worker = Worker(link, self.stop, self.scope, executor)
            self.connected.set()
            worker.serve()
            self.message = "工作窗口已交还。继续协作需要重新配对。"
        except DesktopError as exc:
            self.message = str(exc)
        except Exception:
            self.message = "工作连接异常，请先核对窗口与任务结果。"
        finally:
            self.code = ""
            if link is not None:
                link.close()


class AgentWindow(QWidget):
    """非模态子端面板。连接和断开均不激活窗口，不创建桌宠、托盘或音频会话。"""

    def __init__(self):
        """不沿用上次窗口或输入权限，手势逐项确认。"""
        super().__init__()
        self.setWindowTitle("NowTime  ·  工作桌面")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.resize(460, min(560, self.screen().availableGeometry().height() - 60))
        self._connection = None
        self._closing = False
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)

        surface = Glass("dialog")
        box(self, True, 0, (10, 10, 10, 10)).addWidget(surface)
        shell = box(surface, True, 12, (20, 18, 20, 18))
        shell.addWidget(label("连接主桌面", "title"))
        scroll = QScrollArea()
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidgetResizable(True)
        self.form = QWidget()
        self.form.setObjectName("history")
        body = box(self.form, True, 10, (0, 0, 6, 0))
        scroll.setWidget(self.form)
        shell.addWidget(scroll, 1)
        if PATHS.guest:
            body.addWidget(label("虚拟机工作端 · 请使用基本会话。配对后关闭查看器再授权，"
                                 "期间请勿向来宾输入。接管后请重新配对。", "hint", True))
        body.addWidget(label("选择一个工作窗口", "option"))
        row = box()
        self.source = Sources()
        self.source.setAccessibleName("工作窗口")
        self.source.currentIndexChanged.connect(self._select)
        row.addWidget(self.source, 1)
        self.refresh = btn("刷新窗口与模型设置", "refresh")
        self.refresh.clicked.connect(self._populate)
        row.addWidget(self.refresh)
        body.addLayout(row)
        body.addWidget(label("工作桌面模型", "option"))
        self.provider = Choice()
        self.provider.setAccessibleName("工作桌面模型")
        self.provider.currentIndexChanged.connect(self._model)
        body.addWidget(self.provider)
        self.visual = Switch("视觉探索 · 同时共享窗口画面")
        self.visual.toggled.connect(self._mode)
        body.addWidget(self.visual)
        row = box()
        self.gestures = {}
        for key, text in (("click", "点击"), ("scroll", "滚动"), ("drag", "拖动")):
            item = Switch(text)
            self.gestures[key] = item
            row.addWidget(item)
        body.addLayout(row)
        body.addWidget(label("主桌面授权派发后，乌娜会自主操作此窗口。任务、窗口标题与控件文字会发送给模型。"
                             "视觉探索还会发送画面，勾选的手势会使用工作桌面的指针。", "hint", True))
        self.code = QLineEdit()
        self.code.setAccessibleName("配对码")
        self.code.setPlaceholderText("输入主桌面显示的一次性配对码")
        self.code.setEchoMode(QLineEdit.Password)
        self.code.setMaxLength(40 if PATHS.guest else 32)
        self.code.textChanged.connect(self._controls)
        body.addWidget(self.code)
        body.addStretch()
        self.status = label("", "sub", True)
        shell.addWidget(self.status)
        row = box()
        row.addStretch()
        self.stop_button = btn("停止任务并断开配对", text="停止并断开", kind="danger")
        self.stop_button.clicked.connect(self._stop)
        row.addWidget(self.stop_button)
        self.pair = btn("配对并告知主桌面授权范围", text="配对", kind="act")
        self.pair.clicked.connect(self._start)
        row.addWidget(self.pair)
        shell.addLayout(row)
        self._populate()

    def _populate(self):
        """仅在当前子会话读取设置、枚举本地窗口。刷新撤销全部旧选择。"""
        self._settings, self._owners = None, {}
        self.code.setText("")
        with QSignalBlocker(self.source), QSignalBlocker(self.provider):
            self.source.clear()
            self.provider.clear()
            self.provider.setToolTip("")
            try:
                if PATHS.guest:
                    from nowtime.adapters.windows import workspace_vm
                    workspace_vm.guest_console(PATHS.work_session)
                else:
                    workspace_pipe.assert_child(PATHS.work_session)
                cfg = Settings.load()
                self.source.fill(False, True)
                for index in range(self.source.count()-1, 0, -1):
                    hwnd, title, pid, monitor = self.source.itemData(index)
                    if self.source.itemData(index, KIND) == "窗口" and not monitor:
                        try:
                            if not workspace_target(Source(hwnd, title, pid)):
                                self.source.removeItem(index)
                                continue
                            self._owners[hwnd] = window_tree.process(pid)
                            continue
                        except (DesktopError, OSError, win32gui.error):
                            pass
                    self.source.removeItem(index)
                self._settings = cfg
                for profile in cfg.profiles:
                    self.provider.addItem(f"{profile.name}  ·  {profile.model}")
                self.provider.setCurrentIndex(cfg.active)
                self.provider.setToolTip(escape(self.provider.currentText()))
                self.status.setText("请选择窗口和模型，核对共享范围后配对。")
                if not self._owners:
                    self.status.setText("请先在工作桌面打开并还原目标窗口，再刷新列表。")
            except DesktopError as exc:
                self.status.setText(str(exc))
            except (ValueError, OSError, win32gui.error):
                self.status.setText("无法读取工作桌面的配置或窗口，请检查后刷新。")
        self._select()

    def _model(self, index):
        """使用子会话本地的模型列表，选择只影响本次运行，不复制或传输凭据。"""
        if self._settings and self._connection is None and index >= 0:
            self._settings.active = index
            self.provider.setToolTip(escape(self.provider.currentText()))
            self._select()

    def _select(self):
        """更换窗口时收回上一个窗口的视觉和手势许可。"""
        self.visual.setChecked(False)
        self._mode(False)
        self._controls()

    def _placement(self):
        """视觉手势需要独占工作端前台，普通控件路径保留后台冲突约束。"""
        if self.visual.isChecked():
            return "请将工作窗口切到前台，再回主桌面授权。"
        return "请保持工作窗口在后台，可让配对面板留在前台，再回主桌面授权。"

    def _mode(self, visual):
        """只允许视觉模式逐项授权前台手势。"""
        for item in self.gestures.values():
            item.setChecked(False)
            item.setEnabled(visual)
        if self._settings and self.source.currentData():
            self.status.setText("配对后，" + self._placement())

    def _controls(self):
        """连接存续期间禁止修改或再次提交授权。"""
        busy = self._connection is not None
        selected = bool(self._settings and self.source.currentData())
        self.form.setEnabled(not busy)
        vision = bool(self._settings and self._settings.provider.vision)
        self.visual.setText("视觉探索 · 同时共享窗口画面" if vision else "视觉探索 · 需选择支持视觉的模型")
        self.visual.setEnabled(selected and vision)
        self.pair.setVisible(not busy)
        self.pair.setEnabled(not busy and selected and bool(self.code.text().strip()))
        self.stop_button.setVisible(busy)
        self.stop_button.setEnabled(busy and not self._connection.stop.is_set())

    def _start(self):
        """手工选定固定窗口。此刻配对面板本身可能在前台，不尝试夺取焦点。"""
        if not self.pair.isEnabled() or self._connection is not None:
            return
        hwnd, title, pid, monitor = self.source.currentData()
        visual = self.visual.isChecked()
        gestures = tuple(key for key, item in self.gestures.items() if item.isChecked())
        try:
            if (monitor or self.source.currentData(KIND) != "窗口"
                    or visual and not self._settings.provider.vision):
                raise DesktopError(_CHANGED)
            source = Source(hwnd, title, pid, vision=visual)
            owner = _owner(source)
            if owner != self._owners.get(hwnd):
                raise DesktopError(_CHANGED)
            if visual and not window_capture.available():
                raise DesktopError("视觉探索需要有效的单窗采集组件，请在工作端运行 tools/capture/Capture.ps1。")
            try:
                check_credentials(self._settings.provider)
            except ProviderError as exc:
                raise DesktopError(f"{exc} 请检查工作端的 {self._settings.provider.key_env}。") from None
            options = Options(source, operate=True, autonomous=True, progressive=True,
                              visual_explore=visual, visual_gestures=gestures)
            scope = Scope(self.source.currentText(), self.provider.currentText(), "visual" if visual else "controls", gestures)
            task = _Connection(self.code.text(), options, owner, self._settings, scope)
            self.code.setText("")
            task.start()
        except (DesktopError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        except RuntimeError:
            self.status.setText("无法启动配对线程，请稍后重试。")
            return
        self._connection = task
        self._controls()
        self.status.setText("正在配对… " + self._placement())
        self._timer.start()

    def _poll(self):
        """等实际执行和管道均退出后才允许下一次配对或关闭。"""
        task = self._connection
        if task is None:
            return
        if task.is_alive():
            if task.connected.is_set() and not task.stop.is_set():
                self.status.setText("已配对。" + self._placement())
            return
        self._timer.stop()
        task.join()
        self._connection = None
        if self._closing:
            self.close()
            return
        self.source.setCurrentIndex(0)
        self.status.setText("已停止并断开，请核对任务结果。" if task.stop.is_set() else task.message)
        self._controls()

    def _stop(self):
        """先撤销执行许可，等待实际交还，不直接关闭后台管道。"""
        if self._connection is not None:
            self._connection.stop.set()
            self.status.setText("正在停止并等待任务退出…")
            self._controls()

    def closeEvent(self, event):
        """正常关闭仍处理 Qt 事件，待线程退出再真正关闭。"""
        if self._connection is not None:
            self._closing = True
            self._stop()
            event.ignore()
            return
        super().closeEvent(event)

    def shutdown(self):
        """系统直接结束事件循环时也必须等工作线程退出再解锁。"""
        self._timer.stop()
        if self._connection is not None:
            self._connection.stop.set()
            self._connection.join()
            self._connection = None


def run(app):
    """只运行配对窗口，关闭最后一个窗口即退出子端进程。"""
    app.setQuitOnLastWindowClosed(True)
    window = AgentWindow()
    window.show()
    try:
        return app.exec()
    finally:
        window.shutdown()
