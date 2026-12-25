from collections import Counter
from dataclasses import replace
from pathlib import Path

import win32gui
import win32process
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QListView,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QWidget,
)

from nowtime.adapters.apps.browser import controls as browser_controls, session as web_session
from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.adapters.vision import local_vision
from nowtime.application import session as realtime
from nowtime.adapters.models.live.protocol import ENGINES, Access, LiveError
from nowtime.adapters.models.compatible import LOCAL_VISION, PRESETS, check_credentials, validate
from nowtime.core.profiles import Provider, ProviderError
from nowtime.adapters.settings import DEFAULT_MODEL
from nowtime.application.ports.settings import validate_character
from nowtime.ui.style import box, btn, icon, label
from nowtime.core.actions import Target


class Choice(QComboBox):
    def __init__(self):
        super().__init__()
        self.chevron = icon("down")
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QComboBox::down-arrow {image:none;}")

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            self.chevron.paint(p, self.width() - 25, (self.height() - 16) // 2, 16, 16)


class Dialog(QDialog):
    def __init__(self, panel, title):
        super().__init__(panel, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle("NowTime  ·  " + title)
        self.setFixedWidth(min(504, self.screen().availableGeometry().width() - 24))
        self.shell = box(self, True, 12, (20, 16, 20, 16))
        heading = box(gap=10)
        logo = label("")
        logo.setPixmap(
            icon(
                {
                    "单次操作": "pointer",
                    "实时协作": "live",
                    "实时双工": "orbit",
                    "原生音视频": "native",
                }.get(title, "sliders"),
                "#4656C6",
            ).pixmap(22, 22)
        )
        heading.addWidget(logo)
        heading.addWidget(label(title, "title"))
        heading.addStretch()
        self.shell.addLayout(heading)
        self.scroll = QScrollArea()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        self.content = QWidget()
        self.content.setObjectName("history")
        self.main = box(self.content, True, 9, (0, 1, 10, 1))
        self.main.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.content)
        self.shell.addWidget(self.scroll, 1)
        self.info = label("", "warning", True)
        self.info.hide()

    def footer(self, text):
        self.shell.addWidget(self.info)
        row = box()
        row.addStretch()
        cancel = btn("关闭", text="取消", kind="flat")
        self.ok = btn(text, text=text, kind="act")
        self.ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        row.addWidget(self.ok)
        self.shell.addLayout(row)
        self.adjustSize()

    def showEvent(self, event):
        self.adjustSize()
        super().showEvent(event)

    def adjustSize(self):
        # Keep the primary and cancel actions reachable on short or scaled displays.
        self.ensurePolished()
        self.main.invalidate()
        body = self.main.heightForWidth(self.width() - 48)
        if body < 0:
            body = self.main.sizeHint().height()
        self.content.setMinimumHeight(body)
        extra = (
            0
            if self.info.isHidden()
            else max(self.info.sizeHint().height(), self.info.heightForWidth(self.width() - 40)) + 12
        )
        height = min(body + 122 + extra, self.screen().availableGeometry().height() - 64)
        self.setFixedHeight(max(220, height))
        if self.isVisible():
            area = self.screen().availableGeometry()
            if self.frameGeometry().bottom() > area.bottom():
                self.move(self.x(), max(area.y(), area.bottom() - self.frameGeometry().height() - 6))

    def note(self, text, warn=True):
        self.info.setStyleSheet("color:#A24626" if warn else "color:#336B63")
        self.info.setText(text)
        self.info.setVisible(bool(text))
        self.adjustSize()


class Preferences(Dialog):
    test = Signal(object)

    def __init__(self, panel, cfg):
        from nowtime.paths import VERSION, PATHS
        title = "模型与偏好"
        if PATHS.installed:
            title += "  ·  " + VERSION
        super().__init__(panel, title)
        self.cfg = replace(cfg, profiles=cfg.profiles.copy())
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet("""
        QTabWidget::pane {border:none;}
        QTabBar::tab {padding:8px 14px; border-bottom:2px solid #DDE2F0; color:#59667E;}
        QTabBar::tab:selected {color:#202944; border-bottom:2px solid #4556CC;}
        """)
        self.main.addWidget(self.tabs)
        page = QWidget()
        models = box(page, True, 12, (0, 12, 0, 0))
        self.tabs.addTab(page, "模型服务")
        row = box()
        self.choose = Choice()
        self.choose.addItems([p.name for p in cfg.profiles])
        self.choose.setCurrentIndex(cfg.active)
        self.choose.setMinimumWidth(185)
        self.choose.currentIndexChanged.connect(self.populate)
        row.addWidget(self.choose, 1)
        new = btn("添加服务", "plus", " 新增", "flat")
        new.clicked.connect(self.new)
        row.addWidget(new)
        self.remove = btn("移除这份配置", text="移除")
        self.remove.clicked.connect(self.delete)
        row.addWidget(self.remove)
        models.addLayout(row)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.fields = []
        for title in ["服务名称", "API 地址", "模型 ID", "密钥变量名"]:
            field = QLineEdit()
            field.setMaxLength(256)
            field.textEdited.connect(self.changed)
            self.fields.append(field)
            form.addRow(title, field)
        self.fields[-1].setPlaceholderText("只填变量名，本地免密可留空")
        models.addLayout(form)
        self.vision = QCheckBox("模型支持图片输入")
        self.vision.toggled.connect(self.changed)
        models.addWidget(self.vision)
        models.addWidget(
            label(
                "支持兼容 OpenAI Chat Completions 的服务。密钥从环境变量读取。图片共享需在选择窗口时单独开启。",
                "sub",
                True,
            )
        )
        self.check = btn("发送一句问候检查连接", text="测试连接", kind="flat")
        self.check.clicked.connect(self.check_now)
        models.addWidget(self.check)
        models.addStretch()
        general = QWidget()
        self.tabs.addTab(general, "角色与语音")
        prefs = box(general, True, 14, (0, 14, 0, 0))
        prefs.addWidget(label("Live2D 角色"))
        self.file = QLineEdit()
        self.file.setReadOnly(True)
        self.file.setPlaceholderText("乌娜 · 内置角色")
        self.file.setText(cfg.character)
        prefs.addWidget(self.file)
        brow = box()
        browse = btn("载入模型", text="选择 .model3.json", kind="flat")
        browse.clicked.connect(self.browse)
        brow.addWidget(browse)
        restore = btn("恢复默认角色", text="恢复乌娜")
        restore.clicked.connect(self.file.clear)
        brow.addWidget(restore)
        prefs.addLayout(brow)
        prefs.addWidget(
            label("只打开可信的本地 Cubism 角色包，保留同目录下的模型、贴图和动作文件。", "sub", True)
        )
        prefs.addSpacing(12)
        self.headphones = QCheckBox("使用耳机 · 跳过扬声器回声处理")
        self.headphones.setChecked(cfg.headphones)
        prefs.addWidget(self.headphones)
        prefs.addWidget(
            label(
                "开启麦克风后，朗读期间仍在听。外放时启用回声处理，使用耳机可勾选上方选项。普通协作只发送语音转写。原生音视频会持续发送声音及所选画面。",
                "sub",
                True,
            )
        )
        prefs.addStretch()
        if PATHS.installed:
            self.component_page(PATHS)
        self.populate(cfg.active)
        self.footer("保存并使用")

    def component_page(self, locations):
        """按同一安装组合列出选择和文件状态，展开详情时不启动模型。"""
        from nowtime.application.ports.vision import capabilities

        page = QWidget()
        self.tabs.addTab(page, "已安装组件")
        layout = box(page, True, 12, (0, 14, 0, 0))
        current = capabilities()
        for key, title, models, runtime in (
            ("ocr", "本机识字", locations.ocr_models, locations.ocr_runtime),
            ("vision", "本机视觉", locations.vision_models, locations.libraries),
        ):
            selected = key in locations.features
            state = ("文件齐全" if current[key] else "需要修复") if selected else "未安装"
            button = btn("展开组件位置", text=title + "  ·  " + state)
            button.setCheckable(True)
            layout.addWidget(button)
            details = label(
                f"模型\n{models}\n运行库\n{runtime}" if selected else "可从安装介质添加此组件。",
                "sub", True,
            )
            details.setTextInteractionFlags(Qt.TextSelectableByMouse)
            details.hide()
            button.toggled.connect(details.setVisible)
            layout.addWidget(details)
        layout.addWidget(label(
            "文件状态仅表示本机安装情况。退出 NowTime 后重新运行安装程序，可检查、修复或更改组件。",
            "sub", True,
        ))
        layout.addStretch()

    def populate(self, i):
        if i < 0:
            return
        p = self.cfg.profiles[i]
        for field, value in zip(self.fields, [p.name, p.base_url, p.model, p.key_env], strict=True):
            field.setText(value)
        self.vision.setChecked(p.vision)
        self.remove.setEnabled(i >= 3)
        self.changed()

    def changed(self):
        self.info.hide()
        self.check.setEnabled(True)

    def selected(self):
        p = Provider(*(f.text().strip() for f in self.fields), self.vision.isChecked())
        validate(p)
        return p

    def new(self):
        if self.choose.count() >= 20:
            self.note("请先移除不再使用的配置。")
            return
        self.cfg.profiles.append(Provider("自定义", "", "", ""))
        self.choose.addItem("自定义")
        self.choose.setCurrentIndex(self.choose.count() - 1)
        self.fields[0].setFocus()
        self.fields[0].selectAll()

    def delete(self):
        i = self.choose.currentIndex()
        if i >= 3:
            self.choose.setCurrentIndex(0)
            self.cfg.profiles.pop(i)
            self.choose.removeItem(i)

    def check_now(self):
        try:
            p = self.selected()
        except ProviderError as e:
            self.note(str(e))
            return
        self.check.setEnabled(False)
        self.note("正在测试连接…", False)
        self.test.emit(p)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择角色描述文件", "", "Cubism (*.model3.json)")
        if path:
            self.file.setText(path)

    def accept(self):
        i = self.choose.currentIndex()
        try:
            p = self.selected()
            validate_character(Path(self.file.text()) if self.file.text() else DEFAULT_MODEL)
        except ProviderError as e:
            self.note(str(e))
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.note("无法加载这个角色，请检查 .model3.json 和贴图、动作文件。")
            return
        self.cfg.profiles[i] = p
        self.cfg.active = sum(1 for j, item in enumerate(self.cfg.profiles) if j < i and item.base_url)
        self.cfg.profiles = [v for v in self.cfg.profiles if v.base_url]
        self.cfg.character = self.file.text()
        self.cfg.headphones = self.headphones.isChecked()
        super().accept()


class Sources(Choice):
    """Filtering never turns free text into a target or retains a hidden selection."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("共享范围")
        self.setView(QListView())
        self.setMaxVisibleItems(11)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(180)
        self.setMinimumContentsLength(12)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.currentIndexChanged.connect(self.hint)

    def hint(self):
        self.setToolTip(self.currentText())

    def fill(self, screens, single):
        self.blockSignals(True)
        self.clear()
        self.addItem("请选择窗口或显示器" if screens else "请选择窗口", None)
        from nowtime.application.ports.observation import list_sources
        items = list_sources()
        counts = Counter(title for _, title in items)
        for hwnd, title in items:
            try:
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                x, y, *_ = win32gui.GetWindowRect(hwnd)
                nested = desktop.foreground_root(hwnd) != hwnd
                owner = win32gui.GetWindow(hwnd, 4)
            except (OSError, win32gui.error, desktop.DesktopError):
                continue
            prefix = "子窗口" if nested else ("弹窗" if owner else "窗口")
            if not nested and web_session.find(hwnd):
                prefix = "协作浏览器"
            caption = title if counts[title] == 1 else f"{title}  ·  {x}, {y} / {hwnd:X}"
            if not single or nested or owner:
                caption = prefix + "   " + caption
            self.addItem(caption, (hwnd, title, pid, 0))
            self.setItemData(self.count() - 1, f"{caption}  ·  进程 {pid}", Qt.ToolTipRole)
        if screens:
            for monitor, name in watch.list_monitors():
                self.addItem("屏幕   " + name, (0, name, 0, monitor))
        self.blockSignals(False)
        self.filter("")
        self.hint()

    def filter(self, query):
        self.setCurrentIndex(0)
        query = query.strip().casefold()
        for i in range(1, self.count()):
            caption = self.itemData(i, Qt.ToolTipRole) or self.itemText(i)
            self.view().setRowHidden(i, query not in caption.casefold())


class SourceDialog(Dialog):
    def selector(self):
        row = box()
        self.source = Sources()
        row.addWidget(self.source, 1)
        search = btn("按窗口名或进程号筛选", "inspect", check=True)
        row.addWidget(search)
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入标题或进程号，再从上方列表选择")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.source.filter)
        self.search.hide()

        def filtering(on):
            self.search.setVisible(on)
            if on:
                self.search.setFocus()
            elif self.search.text():
                self.search.clear()
            self.adjustSize()

        search.toggled.connect(filtering)
        refresh = btn("刷新可选范围", "refresh")
        refresh.clicked.connect(self.populate)
        row.addWidget(refresh)
        self.main.addLayout(row)
        self.main.addWidget(self.search)


class PickWindow(SourceDialog):
    def __init__(self, panel, provider):
        super().__init__(panel, "单次操作")
        self.target = None
        self.provider = provider
        self.main.addWidget(label("选择要操作的范围", "option"))
        self.selector()
        self.windows = self.source
        self.vision = QCheckBox("同时发送截图，识别图标和布局")
        self.main.addWidget(self.vision)
        self.notice = label("", "sub", True)
        self.main.addWidget(self.notice)
        self.main.addWidget(
            label(
                f"发送任务后，所选范围的标题、控件文字及启用的画面将发给 {provider.name}（{provider.base_url}）。每一步都由你确认，最多 6 步，按 Esc 停止。",
                "hint",
                True,
            )
        )
        self.footer("选择并继续")
        self.windows.currentIndexChanged.connect(self.changed)
        self.populate()

    def populate(self):
        self.windows.fill(self.provider.vision, True)
        self.search.clear()
        self.changed()

    def changed(self):
        item = self.windows.currentData()
        screen = bool(item and item[3])
        self.vision.setEnabled(self.provider.vision and not screen)
        self.vision.setChecked(screen)
        self.notice.setText(
            "整屏可能包含通知和私人内容。只能操作可见的应用区域。"
            if screen
            else ("执行时会使用鼠标和键盘。" if self.provider.vision else "当前模型仅接收控件文字。")
        )
        self.ok.setEnabled(bool(item))
        self.adjustSize()

    def accept(self):
        item = self.windows.currentData()
        if not item:
            return
        hwnd, title, pid, monitor = item
        self.target = Target(hwnd, title, pid, self.vision.isChecked(), monitor)
        super().accept()


class SharedPicker(SourceDialog):
    def populate(self):
        self.source.fill(self.show_monitors, False)
        self.search.clear()
        self.source_changed()

    def scope(self):
        self.selector()
        row = box()
        self.web_hint = label("独立协作浏览器 · 支持后台点击和填写", "small", True)
        row.addWidget(self.web_hint, 1)
        self.web_buttons = []
        for name, channel in [("Chrome", "chrome"), ("Edge", "msedge")]:
            button = btn("打开独立 " + name + " 窗口 · 退出桌宠时关闭", text=name, kind="flat")
            button.clicked.connect(lambda _, key=channel: self.open_browser(key))
            self.web_buttons.append(button)
            row.addWidget(button)
        self.main.addLayout(row)
        self.web_timer = QTimer(self)
        self.web_timer.setInterval(125)
        self.web_timer.timeout.connect(self.browser_ready)
        self.follow = QCheckBox("跟随所选窗口的弹窗和新开的子进程窗口")
        self.follow.setToolTip("关闭弹窗后回到原窗口。切换时会共享新窗口的内容。")
        self.main.addWidget(self.follow)
        self.mode = Choice()
        self.mode.setAccessibleName("连续处理")
        self.mode.addItems(
            [
                "只观察和对话",
                "逐步确认   ·   每一步由我批准",
                "连续导航   ·   其他操作仍需批准",
                "自主操作   ·   后台连续执行，无需批准",
            ]
        )
        self.mode_label = label("连续处理", "option")
        self.main.addWidget(self.mode_label)
        self.main.addWidget(self.mode)
        self.peers = [Sources(), Sources()]
        for i, combo in enumerate(self.peers, 2):
            combo.setAccessibleName(f"协作窗口 {i}")
            self.main.addWidget(combo)
            combo.hide()
        self.mode.currentIndexChanged.connect(self.choose_peers)
        self.peers[0].currentIndexChanged.connect(self.choose_third)
        self.peers[1].currentIndexChanged.connect(self.update_info)

    def open_browser(self, channel):
        if self.web_timer.isActive():
            return
        from nowtime.application.ports.observation import open_browser
        self.opening = open_browser(channel)
        self.web_hint.setText("正在打开独立窗口…")
        for button in self.web_buttons:
            button.setEnabled(False)
        self.web_timer.start()

    def browser_ready(self):
        host = self.opening
        if not host.ready.is_set():
            return
        self.web_timer.stop()
        for button in self.web_buttons:
            button.setEnabled(True)
        if host.error or host.closed.is_set():
            self.web_hint.setText(host.error or "浏览器已关闭。")
            self.adjustSize()
            return
        self.web_hint.setText("可试用欢迎页。切换网页后请刷新列表。")
        self.populate()
        for i in range(1, self.source.count()):
            if self.source.itemData(i)[0] == host.hwnd:
                self.source.setCurrentIndex(i)
                break
        self.adjustSize()

    def populate_peer(self, combo, exclude, number):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(f"＋  添加第{number}个协作窗口（可选）", None)
        for i in range(1, self.source.count()):
            data = self.source.itemData(i)
            if data and data[0] and data[0] not in exclude:
                combo.addItem(self.source.itemText(i), data)
                combo.setItemData(
                    combo.count() - 1, self.source.itemData(i, Qt.ToolTipRole), Qt.ToolTipRole
                )
        combo.blockSignals(False)
        combo.hint()

    def choose_peers(self):
        data = self.source.currentData()
        allowed = bool(data and data[0] and self.mode.currentIndex() == 3)
        self.peers[0].setVisible(allowed)
        self.populate_peer(self.peers[0], {data[0]} if data else set(), "二")
        self.choose_third()

    def choose_third(self):
        current = self.source.currentData()
        second = self.peers[0].currentData()
        self.peers[1].setVisible(bool(current and second))
        self.populate_peer(
            self.peers[1], {current[0], second[0]} if current and second else set(), "三"
        )
        self.update_info()

    def reset_scope(self, item, optional=False):
        self.follow.setChecked(False)
        self.follow.setVisible(bool(item and item[0]))
        self.mode.setCurrentIndex(0)
        self.mode.setEnabled(bool(item))
        self.choose_peers()
        for w in (self.mode, self.mode_label):
            w.setVisible(bool(item) or not optional)

    def selected_source(self, vision):
        hwnd, title, pid, monitor = self.source.currentData()
        follow = bool(hwnd and self.follow.isChecked())
        peers = (
            tuple(
                watch.Source(*combo.currentData()[:3], vision, follow=follow)
                for combo in self.peers
                if combo.currentData()
            )
            if self.mode.currentIndex() == 3
            else ()
        )
        return watch.Source(
            hwnd,
            title,
            pid,
            vision,
            monitor,
            follow=follow,
            peers=peers,
            interactive=bool(monitor and self.mode.currentIndex()),
        )

    def permission(self):
        src = self.source.currentData()
        mode = self.mode.currentIndex()
        rule = (
            "只会回答问题和提醒你，不点击或输入。",
            "执行前先预览，确认后使用你的鼠标和键盘。",
            "自动滚动或切换视图，普通点击和输入会先询问。执行时会使用鼠标。",
            "虚拟鼠标不占用真实鼠标。可打开或移动文件，每轮最多 12 步。按 Esc 结束。",
        )[mode]
        if src and self.peers[0].currentData():
            rule = f"已选 {2 + bool(self.peers[1].currentData())} 个窗口，可跨应用操作。" + rule
        if src and mode == 3:
            for item in [src, *(w.currentData() for w in self.peers)]:
                if (
                    item
                    and item[0]
                    and browser_controls.is_browser(watch.Source(*item[:3]))
                    and not web_session.find(item[0])
                ):
                    rule = (
                        "普通浏览器可能抢走焦点。请先用上方 Chrome 或 Edge 打开独立协作窗口，再选择它。"
                    )
                    break
        if src and src[3]:
            rule += "  整屏可能包含通知和私人内容。"
        return rule


class LivePicker(SharedPicker):
    """Consent to one observation source. No ambient privileges are persisted."""

    def __init__(self, panel, cfg):
        super().__init__(panel, "实时协作")
        self.provider = cfg.provider
        self.result_options = None
        self.main.addWidget(label("共享范围", "option"))
        self.show_monitors = self.provider.vision
        self.scope()
        self.rule = label("", "sub", True)
        self.main.addWidget(self.rule)
        self.images = QCheckBox("共享画面 · 同时识别图标和布局")
        self.voice = QCheckBox(
            "开启双向语音 · 说话可随时打断" if cfg.read_aloud else "开启麦克风 · 点扬声器可恢复朗读"
        )
        self.voice.setChecked(panel.mic.isChecked())
        self.alerts = QCheckBox("主动提醒 · 画面变化时交给模型判断")
        for cb in (self.images, self.voice, self.alerts):
            self.main.addWidget(cb)
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("例如，出现编译错误就提醒我（可选）")
        self.topic.setMaxLength(180)
        self.main.addWidget(self.topic)
        self.notice = label("", "hint", True)
        self.main.addWidget(self.notice)
        self.source.currentIndexChanged.connect(self.source_changed)
        self.mode.currentIndexChanged.connect(self.update_info)
        self.alerts.toggled.connect(self.update_info)
        self.images.toggled.connect(self.update_info)
        self.voice.toggled.connect(self.update_info)
        self.footer("开始协作")
        self.populate()

    def source_changed(self):
        data = self.source.currentData()
        screen = data is not None and not data[0]
        self.alerts.setChecked(False)
        self.images.setChecked(
            bool(data and self.provider.vision and not (data[0] and web_session.find(data[0])))
        )
        self.images.setEnabled(bool(data and self.provider.vision and not screen))
        self.reset_scope(data)
        self.update_info()

    def update_info(self):
        item = self.source.currentData()
        screen = bool(item and not item[0])
        self.ok.setEnabled(item is not None)
        self.topic.setVisible(self.alerts.isChecked())
        self.rule.setText(self.permission())
        provider = self.provider
        data = (
            ("屏幕图像与可见控件文字" if self.mode.currentIndex() else "屏幕图像")
            if screen
            else ("窗口控件与截图" if self.images.isChecked() else "窗口标题与控件文字")
        )
        when = (
            "另在内容变化时自动分析，最多每 10 秒一次，可能产生持续费用。"
            if self.alerts.isChecked()
            else "仅在提问或执行任务时发送。"
        )
        self.notice.setText(
            f"开启后在本机持续观察。{data}、问题和语音转写将发给 {provider.name}（{provider.base_url}）。{when}按 Esc 结束共享与拾音。"
        )
        self.adjustSize()

    def accept(self):
        src = self.source.currentData()
        if not src:
            return
        selected = self.selected_source(self.images.isChecked())
        self.result_options = realtime.Options(
            selected,
            self.mode.currentIndex() > 0,
            self.mode.currentIndex() == 2,
            self.voice.isChecked(),
            self.alerts.isChecked(),
            self.topic.text().strip(),
            autonomous=self.mode.currentIndex() == 3,
        )
        super().accept()


class DeepPicker(SharedPicker):
    show_monitors = True

    def __init__(self, panel, cfg):
        super().__init__(panel, "实时双工")
        self.result_options = None
        self.text_reply = QCheckBox("文字回复 · 只收音，不启动扬声器")
        self.text_reply.setChecked(True)
        self.main.addWidget(self.text_reply)
        self.models = Choice()
        self.models.setAccessibleName("文字回复服务")
        for provider in cfg.profiles:
            self.models.addItem(f"{provider.name}  ·  {provider.model}", provider)
        if LOCAL_VISION not in cfg.profiles:
            self.models.addItem("本机 Qwen3-VL · 独立 GPU 会话", LOCAL_VISION)
        self.models.addItem("仅本机 · 听写和控件指令，无模型请求", None)
        self.models.setCurrentIndex(cfg.active)
        self.main.addWidget(self.models)
        self.voices = Choice()
        self.voices.addItem("海星   ·   女声", "stella")
        self.voices.addItem("暗潮   ·   男声", "tide")
        self.main.addWidget(self.voices)
        self.main.addWidget(label("共享范围   ·   可选", "option"))
        self.scope()
        self.rule = label("", "sub", True)
        self.main.addWidget(self.rule)
        self.text_only = QCheckBox("只共享窗口控件文字，不发送截图")
        self.main.addWidget(self.text_only)
        self.text_only.toggled.connect(self.update_info)
        self.ocr = QCheckBox("本机 GPU 识字 · 只用于预览和定位")
        self.ocr.setEnabled(gpu_ocr.available())
        if not self.ocr.isEnabled():
            self.ocr.setText("本机 GPU 识字 · 需先运行 install_ocr.ps1")
        self.main.addWidget(self.ocr)
        self.ocr.toggled.connect(self.update_info)
        self.adaptive = QCheckBox("智能插话 · 简短附和时继续讲，改口时停下")
        self.adaptive.setChecked(True)
        self.main.addWidget(self.adaptive)
        self.early = QCheckBox("停顿时提前分析 · 可能增加请求")
        self.early.setChecked(False)
        self.main.addWidget(self.early)
        self.fast = QCheckBox("提前合成语音 · 仅限只读，可能增加费用")
        self.fast.setChecked(True)
        self.main.addWidget(self.fast)
        self.alerts = QCheckBox("主动跟进画面变化 · 最多每 5 秒一次")
        self.main.addWidget(self.alerts)
        self.topic = QLineEdit()
        self.topic.setMaxLength(180)
        self.topic.setPlaceholderText("例如，出现报错就提醒我（可选）")
        self.main.addWidget(self.topic)
        self.notice = label("", "hint", True)
        self.main.addWidget(self.notice)
        self.audible = cfg.read_aloud
        self.footer("开始双工")
        self.source.currentIndexChanged.connect(self.source_changed)
        self.mode.currentIndexChanged.connect(self.update_info)
        self.alerts.toggled.connect(self.update_info)
        self.early.toggled.connect(self.update_info)
        self.fast.toggled.connect(self.update_info)
        self.text_reply.toggled.connect(self.backend_changed)
        self.models.currentIndexChanged.connect(self.backend_changed)
        self.populate()

    def backend_changed(self):
        self.early.setChecked(not self.text_reply.isChecked() or self.provider() == LOCAL_VISION)
        self.source_changed()

    def provider(self):
        return self.models.currentData() if self.text_reply.isChecked() else PRESETS[0]

    def source_changed(self):
        self.source.setItemText(0, "仅麦克风   ·   不读取屏幕")
        src = self.source.currentData()
        self.ocr.setChecked(False)
        p = self.provider()
        fixed = bool(p and not p.vision)
        self.text_only.setChecked(bool(src and src[0] and (fixed or web_session.find(src[0]))))
        self.text_only.setEnabled(not fixed)
        self.text_only.setVisible(bool(src and src[0]))
        self.reset_scope(src, True)
        self.alerts.setChecked(False)
        self.alerts.setVisible(bool(src and p and p != LOCAL_VISION))
        self.alerts.setEnabled(bool(src and p and p != LOCAL_VISION))
        self.update_info()

    def update_info(self):
        src = self.source.currentData()
        writing = self.text_reply.isChecked()
        p = self.provider()
        self.models.setVisible(writing)
        self.voices.setVisible(not writing)
        self.adaptive.setVisible(not writing)
        self.ocr.setVisible(bool(writing and src and not self.text_only.isChecked()))
        can_prefetch = p is not None and not (writing and self.mode.currentIndex())
        self.early.setVisible(can_prefetch)
        self.early.setText(
            "停顿时发送暂定转写 · 可能增加请求" if writing else "停顿时提前分析 · 可能增加请求"
        )
        self.ok.setEnabled(not (src and src[3] and p and not p.vision))
        self.rule.setText(
            self.permission() if src else "说话时可以随时插话。选择窗口或屏幕后，还可以让桌宠动手。"
        )
        self.topic.setVisible(self.alerts.isChecked())
        self.fast.setVisible(not writing and self.early.isChecked() and self.mode.currentIndex() == 0)
        content = "转写文字"
        if can_prefetch and self.early.isChecked():
            content += "（含暂定转写）"
        if src:
            content += (
                "、窗口标题与控件文字"
                if self.text_only.isChecked()
                else "、画面关键帧" + ("和控件文字" if src[0] or self.mode.currentIndex() else "")
            )
        if self.alerts.isChecked():
            content += "、提醒条件"
        if not self.ok.isEnabled():
            note = "整屏需要视觉模型，请改选单窗或更换模型。"
        elif not p:
            note = "只在本机听写、标注和核对控件，不发送模型请求。"
            if self.mode.currentIndex():
                note += "仅可操作已核验的复选框。"
            note += "按 Esc 结束。"
        elif writing:
            note = f"声音留在本机。{content}按需发给 {p.name}（{p.base_url}）。"
            if p == LOCAL_VISION:
                note += "小模型只回答问题，操作仅支持本机已核验的复选框。"
            if self.early.isChecked() and not self.mode.currentIndex():
                note += "预览会随改口撤回。"
            note += "按 Esc 结束。"
        else:
            note = f"麦克风声音在本机处理。{content}会发给 DeepSeek，回复由其合成语音。按调用量计费。关麦或按 Esc 结束。"
            if not self.audible:
                note += "当前已静音，点扬声器开启语音。"
        self.notice.setText(note)
        self.adjustSize()

    def accept(self):
        p = self.provider()
        if not self.ok.isEnabled():
            return
        try:
            if p:
                validate(p)
                check_credentials(p)
                if p == LOCAL_VISION and not local_vision.available():
                    self.note("请先运行 tools/install_local_vision.ps1 安装本机模型。")
                    return
        except ProviderError as exc:
            self.note(str(exc))
            return
        src = self.source.currentData()
        scope = self.selected_source(not self.text_only.isChecked()) if src else None
        mode = self.mode.currentIndex()
        writing = self.text_reply.isChecked()
        self.result_options = realtime.Options(
            scope,
            operate=bool(mode),
            auto=mode == 2,
            autonomous=mode == 3,
            mic=True,
            alerts=self.alerts.isChecked(),
            topic=self.topic.text().strip(),
            deep="text" if writing else self.voices.currentData(),
            provider=p if writing else None,
            ocr=bool(
                writing and scope and scope.vision and self.ocr.isEnabled() and self.ocr.isChecked()
            ),
            early=p is not None and self.early.isChecked() and not (writing and mode),
            adaptive=writing or self.adaptive.isChecked(),
            fast=not writing and not mode and self.early.isChecked() and self.fast.isChecked(),
        )
        super().accept()


class NativePicker(SharedPicker):
    test = Signal(object)
    show_monitors = True

    def __init__(self, panel, cfg):
        super().__init__(panel, "原生音视频")
        self.result_options = None
        self.read_aloud = cfg.read_aloud
        self.main.addWidget(label("实时模型   ·   与普通聊天独立切换", "sub"))
        self.engine = Choice()
        self.engine.addItems([e.name for e in ENGINES])
        self.engine.setCurrentIndex(cfg.native_engine)
        self.main.addWidget(self.engine)
        self.detail = label("", "sub", True)
        self.main.addWidget(self.detail)
        credentials = box()
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret.setMaxLength(4096)
        self.secret.setPlaceholderText("本次 API Key · 有环境变量可留空")
        self.secret.setAccessibleName("临时模型密钥，仅本次连接使用")
        self.workspace = QLineEdit()
        self.workspace.setPlaceholderText("Workspace ID")
        self.workspace.setMaxLength(63)
        for item in (self.secret, self.workspace):
            item.textEdited.connect(self.edited_credentials)
            credentials.addWidget(item, 2 if item is self.secret else 1)
        self.main.addLayout(credentials)
        row = box()
        self.keys = label("", "small", True)
        row.addWidget(self.keys, 1)
        self.check = btn("仅握手，不发送声音和画面", text="检查连接", kind="flat")
        self.check.clicked.connect(self.probe)
        row.addWidget(self.check)
        self.main.addLayout(row)
        self.main.addWidget(label("共享范围", "option"))
        self.scope()
        self.rules = label("", "sub", True)
        self.main.addWidget(self.rules)
        self.notice = label("", "hint", True)
        self.main.addWidget(self.notice)
        self.footer("连接并共享")
        self.source.currentIndexChanged.connect(self.source_changed)
        self.mode.currentIndexChanged.connect(self.update_info)
        self.engine.currentIndexChanged.connect(self.changed)
        self.populate()
        self.changed()

    def edited_credentials(self):
        self.info.hide()
        if self.secret.text().strip():
            self.keys.setText("临时密钥 · 仅供本次连接\n退出后不保留")
        else:
            self.keys.setText("密钥来源 · " + ENGINES[self.engine.currentIndex()].key)
        self.adjustSize()

    def selected(self):
        profile = ENGINES[self.engine.currentIndex()]
        key = self.secret.text().strip()
        space = self.workspace.text().strip() if profile.workspace else ""
        if not key and not space:
            return profile
        return replace(profile, access=Access(profile, key, space))

    def source_changed(self):
        item = self.source.currentData()
        self.reset_scope(item)
        self.update_info()

    def changed(self):
        self.secret.clear()
        self.workspace.clear()
        self.secret.setEnabled(True)
        self.workspace.setEnabled(True)
        engine = self.selected()
        self.workspace.setVisible(engine.workspace)
        self.info.hide()
        self.check.setEnabled(True)
        if engine.duplex:
            spec = "同时看、听、说，支持语音改口。偏重英语，中文表现可能波动。"
        elif engine.region:
            spec = "流式音视频与原声回复，支持语音打断和打字改口。密钥需匹配地域。"
        else:
            spec = "支持中文、语音打断和打字改口。采用轮流发言。"
        self.detail.setText(engine.model + "\n" + spec)
        try:
            engine.connection()
            status = "已读取本机凭证 · 未连接"
        except LiveError:
            status = (
                engine.key
                + ("\nDASHSCOPE_WORKSPACE_ID" if engine.workspace else "")
                + "\n未配置 · 可在上方临时填写，不保存"
            )
        self.keys.setText(status)
        self.update_info()

    def update_info(self):
        item = self.source.currentData()
        self.ok.setEnabled(bool(item) and self.check.isEnabled())
        self.rules.setText(
            self.permission() + (" 提议 15 秒后失效。" if self.mode.currentIndex() == 1 else "")
        )
        data = "声音和所选画面" + ("、窗口控件" if self.mode.currentIndex() else "")
        dest = "阿里云百炼" if self.selected().region else "Google Gemini"
        self.notice.setText(
            f"连接后持续向 {dest} 发送{data}。视频约每秒 1 帧，静音时仍可能计费。请先告知在场人员。按 Esc 或关麦结束。"
            + ("当前喇叭静音。" if not self.read_aloud else "")
        )
        self.adjustSize()

    def probe(self):
        engine = self.selected()
        try:
            engine.connection()
        except LiveError as exc:
            self.note(str(exc))
            return
        self.check.setEnabled(False)
        self.secret.setEnabled(False)
        self.engine.setEnabled(False)
        self.workspace.setEnabled(False)
        self.update_info()
        self.note("正在检查实时握手，不采集声音和画面…", False)
        self.test.emit(engine)

    def accept(self):
        src = self.source.currentData()
        if not src or not self.check.isEnabled():
            return
        engine = self.selected()
        try:
            engine.connection()
        except LiveError as exc:
            self.note(str(exc))
            return
        scope = self.selected_source(True)
        mode = self.mode.currentIndex()
        self.result_options = realtime.Options(
            scope, operate=bool(mode), auto=mode == 2, mic=True, native=engine, autonomous=mode == 3
        )
        super().accept()
