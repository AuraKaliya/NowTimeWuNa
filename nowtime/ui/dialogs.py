from collections import Counter
from dataclasses import replace
from html import escape
from pathlib import Path

import win32gui
import win32process
from PySide6.QtCore import QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QTabWidget,
    QWidget,
)

from nowtime.adapters.windows import foreground as desktop, watch
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.adapters.vision import local_vision
from nowtime.application import session as realtime
from nowtime.adapters.models.live.protocol import ENGINES, Access, LiveError
from nowtime.adapters.models.compatible import LOCAL_VISION, check_credentials, validate
from nowtime.core.profiles import Provider, ProviderError
from nowtime.adapters.settings import DEFAULT_MODEL
from nowtime.application.ports.settings import validate_character
from nowtime.ui.style import box, btn, icon, label
from nowtime.ui.choices import CAPTION, KIND, Choice, SourceChoice
from nowtime.ui.glass import Glass


class Switch(QCheckBox):
    """保留 Qt 原生开关语义和键盘焦点，用位置与颜色同时表示状态。"""

    def __init__(self, text):
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        """复用当前字体和 DPI 下的指示器布局，只绘制开关自身。"""
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        bounds = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        rect = QRectF(bounds)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setOpacity(1.0 if self.isEnabled() else 0.56)
            p.setBrush(QColor("#5268D6" if self.isChecked() else "#8698B9"))
            p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
            knob = rect.height() - 4
            x = rect.right() - knob - 2 if self.isChecked() else rect.left() + 2
            p.setBrush(QColor("white"))
            p.drawEllipse(QRectF(x, rect.top() + 2, knob, knob))


class Disclosure(QWidget):
    """次要配置就地展开。折叠只改变可见性，不更改选择。"""

    def __init__(self, dialog, title):
        super().__init__()
        self.dialog = dialog
        layout = box(self, True, 4)
        self.toggle = btn(title, "right", " " + title, "disclosure", check=True)
        layout.addWidget(self.toggle)
        self.body = QWidget()
        self.items = box(self.body, True, 8, (6, 2, 2, 4))
        self.body.hide()
        layout.addWidget(self.body)
        self.toggle.toggled.connect(self.expand)

    def expand(self, opened):
        """保持标题与底部按钮可达，折叠时不占用正文高度。"""
        self.toggle.setIcon(icon("down" if opened else "right", "#405699"))
        self.body.setVisible(opened)
        self.dialog.adjustSize()


class Dialog(QDialog):
    def __init__(self, panel, title):
        super().__init__(panel, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("NowTime  ·  " + title)
        self.setFixedWidth(min(526, self.screen().availableGeometry().width() - 8))
        outer = box(self, True, 0, (16, 16, 16, 16))
        self.surface = Glass("dialog")
        outer.addWidget(self.surface)
        self.shell = box(self.surface, True, 14, (22, 19, 22, 19))
        self.heading = heading = box(gap=10)
        logo = label("")
        logo.setPixmap(
            icon(
                {
                    "单次操作": "pointer",
                    "实时协作": "live",
                    "实时音画输入": "native",
                }.get(title, "sliders"),
                "#4656C6",
            ).pixmap(22, 22)
        )
        heading.addWidget(logo)
        heading.addWidget(label(title, "title"))
        heading.addStretch()
        self.dismiss = btn("关闭", "close", kind="header")
        self.dismiss.clicked.connect(self.reject)
        heading.addWidget(self.dismiss)
        self.shell.addLayout(heading)
        self.scroll = QScrollArea()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        self.content = QWidget()
        self.content.setObjectName("history")
        self.main = box(self.content, True, 10, (0, 1, 7, 1))
        self.main.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.content)
        self.shell.addWidget(self.scroll, 1)
        self.info = label("", "warning", True)
        self.info.hide()

    def mousePressEvent(self, event):
        """无系统标题栏时仍能从标题区域拖动，按钮和滚动区自行处理事件。"""
        if event.button() == Qt.LeftButton and 16 <= event.position().y() <= 72:
            self.windowHandle().startSystemMove()
            return
        super().mousePressEvent(event)

    def footer(self, text, consent=None):
        """授权范围和发送对象随确认按钮固定显示，正文独立滚动。"""
        self.consent = consent
        if consent is not None:
            self.shell.addWidget(consent)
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
        available = self.width() - 32 - 44
        self.main.invalidate()
        body = self.main.heightForWidth(available - 6)
        if body < 0:
            body = self.main.sizeHint().height()
        self.content.setMinimumHeight(body)
        extra = 0
        for line in (self.consent, self.info):
            if line is not None and not line.isHidden():
                required = max(line.fontMetrics().height(), line.heightForWidth(available))
                line.setFixedHeight(required)
                extra += required + self.shell.spacing()
        # 将可滚动内容以外的高度按当前字体重新计算，避免遮住底部确认键。
        fixed = (32 + 38 + self.shell.itemAt(0).sizeHint().height()
                 + self.shell.itemAt(self.shell.count() - 1).sizeHint().height() + self.shell.spacing() * 2)
        height = min(body + fixed + extra + 2, self.screen().availableGeometry().height() - 12)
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
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.main.addWidget(self.tabs)
        page = QWidget()
        models = box(page, True, 12, (0, 12, 0, 0))
        self.tabs.addTab(page, "模型服务")
        row = box()
        self.choose = Choice()
        self.choose.addItems([p.name for p in cfg.profiles])
        self.choose.setCurrentIndex(cfg.active)
        self.choose.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.choose.setAccessibleName("当前模型服务")
        self.choose.currentIndexChanged.connect(self.populate)
        row.addWidget(self.choose, 1)
        new = btn("添加服务", "plus", " 新增", "flat")
        new.clicked.connect(self.new)
        row.addWidget(new)
        self.remove = btn("移除这份配置", text="移除")
        self.remove.clicked.connect(self.delete)
        row.addWidget(self.remove)
        models.addLayout(row)
        self.service = label("", "sub", True)
        self.service.setTextInteractionFlags(Qt.TextSelectableByMouse)
        models.addWidget(self.service)
        self.connection = Disclosure(self, "编辑连接信息")
        models.addWidget(self.connection)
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
        self.connection.items.addLayout(form)
        self.vision = Switch("模型支持图片输入")
        self.vision.toggled.connect(self.changed)
        self.connection.items.addWidget(self.vision)
        self.connection.items.addWidget(
            label(
                "支持兼容 OpenAI Chat Completions 的服务。只填写环境变量名，请勿粘贴密钥。",
                "sub",
                True,
            )
        )
        self.check = btn("发送一句问候检查连接", text="测试连接", kind="flat")
        self.check.clicked.connect(self.check_now)
        test = box(gap=12)
        test.addWidget(self.check)
        test.addWidget(label("测试时只会发送一句问候。", "small", True), 1)
        models.addLayout(test)
        models.addStretch()
        general = QWidget()
        self.tabs.addTab(general, "角色与输入")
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
        prefs.addWidget(
            label(
                "语音默认在本机识别。仅通过实时音画输入连接千问时，才会持续发送声音及所选画面。",
                "sub",
                True,
            )
        )
        prefs.addStretch()
        if PATHS.installed:
            self.component_page(PATHS)
        self.populate(cfg.active)
        self.footer("保存并使用")
        self.tabs.currentChanged.connect(lambda _: self.adjustSize())

    def adjustSize(self):
        """偏好窗口只为当前标签的可见表单分配高度。"""
        page = self.tabs.currentWidget()
        if page:
            self.ensurePolished()
            form = page.layout()
            form.invalidate()
            body = form.heightForWidth(self.width() - 92)
            self.tabs.setFixedHeight(self.tabs.tabBar().sizeHint().height() + 6 +
                                     (body if body >= 0 else form.sizeHint().height()))
        super().adjustSize()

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
        self.remove.setVisible(i >= 3)
        self.changed()

    def changed(self):
        self.info.hide()
        self.check.setEnabled(True)
        model = self.fields[2].text().strip() or "还未填写模型 ID"
        scope = "可接收文字和图片" if self.vision.isChecked() else "只接收文字"
        self.service.setText(f"{model}  ·  {scope}\n{self.fields[1].text().strip()}")
        if hasattr(self, "ok"):
            self.adjustSize()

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
        self.connection.toggle.setChecked(True)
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
            self.connection.toggle.setChecked(True)
            self.note(str(e))
            return
        self.check.setEnabled(False)
        self.note("正在测试连接…", False)
        self.test.emit(p)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择角色描述文件", "", "Cubism (*.model3.json)",
                                              options=QFileDialog.DontUseNativeDialog)
        if path:
            self.file.setText(path)

    def accept(self):
        i = self.choose.currentIndex()
        try:
            p = self.selected()
            validate_character(Path(self.file.text()) if self.file.text() else DEFAULT_MODEL)
        except ProviderError as e:
            self.tabs.setCurrentIndex(0)
            self.connection.toggle.setChecked(True)
            self.note(str(e))
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.note("无法加载这个角色，请检查 .model3.json 和贴图、动作文件。")
            return
        self.cfg.profiles[i] = p
        self.cfg.active = sum(1 for j, item in enumerate(self.cfg.profiles) if j < i and item.base_url)
        self.cfg.profiles = [v for v in self.cfg.profiles if v.base_url]
        self.cfg.character = self.file.text()
        super().accept()


class Sources(SourceChoice):
    """为每个共享入口枚举本次可用的范围，保留真实窗口和显示器身份。"""

    def fill(self, screens, single):
        """先列主窗口，再列子窗口和弹窗。同类按系统枚举的先后顺序显示。"""
        from nowtime.application.ports.observation import list_sources
        items = list_sources()
        counts = Counter(title for _, title in items)
        numbers = Counter()
        groups = {"窗口": [], "子窗口": [], "弹窗": []}
        for hwnd, title in items:
            try:
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                x, y, *_ = win32gui.GetWindowRect(hwnd)
                nested = desktop.foreground_root(hwnd) != hwnd
                owner = win32gui.GetWindow(hwnd, 4)
            except (OSError, win32gui.error, desktop.DesktopError):
                continue
            kind = "子窗口" if nested else ("弹窗" if owner else "窗口")
            caption = title
            detail = f"{kind}　{escape(title)}<br>进程 {pid}"
            if counts[title] > 1:
                numbers[title] += 1
                caption += f"  ·  {numbers[title]}"
                detail += f"　位置 {x}, {y}　窗口 {hwnd:X}"
            text = caption if single and kind == "窗口" else f"{kind}   {caption}"
            groups[kind].append((text, (hwnd, title, pid, 0), kind, caption, detail))

        with QSignalBlocker(self):
            self.clear()
            self.addItem("请选择窗口或显示器" if screens else "请选择窗口", None)
            for group in groups.values():
                for source in group:
                    self.add_source(*source)
            if screens:
                for monitor, name in watch.list_monitors():
                    self.add_source("屏幕   " + name, (0, name, 0, monitor), "屏幕", name, escape(name))
        self.hint()


class SourceDialog(Dialog):
    """同一协作设置的预选项。切换时丢弃尚未确认的权限，重新显示对应的接收方与范围。"""

    def __init__(self, panel, title):
        super().__init__(panel, "协作设置")
        self.next_preset = None
        self.preset = Choice()
        compact = self.width() < 490
        if compact:
            self.heading.itemAt(0).widget().hide()
        self.preset.setAccessibleName("输入与共享方式")
        for key, name in (("实时协作", "实时协作 · 文字或语音"),
                          ("仅本次任务", "仅本次任务 · 逐步确认"), ("实时音画输入", "连续音画 · 交给实时模型")):
            self.preset.addItem(key if compact else name, key)
        self.preset.setCurrentIndex(self.preset.findData(title))
        self.preset.currentIndexChanged.connect(self.change_preset)
        # Choice 允许挤压长文字。标题栏已有弹性空位，须显式给选择框分配剩余宽度。
        self.heading.insertWidget(3, self.preset, 1)

    def change_preset(self):
        """更换预选项只更新设置页面，明确确认之前不开流。"""
        self.next_preset = self.preset.currentData()
        self.reject()

    def selector(self):
        """搜索和分类放入下拉列表，刷新仍由用户显式触发。"""
        row = box()
        self.source = Sources()
        row.addWidget(self.source, 1)
        refresh = btn("刷新可选范围", "refresh")
        refresh.clicked.connect(self.populate)
        row.addWidget(refresh)
        self.main.addLayout(row)


class PickWindow(SourceDialog):
    def __init__(self, panel, provider):
        super().__init__(panel, "仅本次任务")
        self.target = None
        self.provider = provider
        self.main.addWidget(label("选择要操作的范围", "option"))
        self.selector()
        self.windows = self.source
        self.vision = Switch("共享截图，帮助识别图标和布局")
        self.main.addWidget(self.vision)
        self.notice = label("", "sub", True)
        self.main.addWidget(self.notice)
        self.footer("选择并继续", label(
            f"接收方　{provider.name}  ·  {provider.base_url}\n"
            "发送任务后才共享标题、控件文字和已开启的截图。逐步确认，最多 6 步。按 Esc 停止。", "hint", True))
        self.windows.currentIndexChanged.connect(self.changed)
        self.populate()

    def populate(self):
        self.windows.fill(self.provider.vision, True)
        self.changed()

    def changed(self):
        item = self.windows.currentData()
        screen = bool(item and item[3])
        self.vision.setEnabled(self.provider.vision and not screen)
        self.vision.setChecked(screen)
        self.notice.setText(
            "整屏可能包含通知和私人内容。确认后使用你的鼠标和键盘。"
            if screen
            else ("确认后使用你的鼠标和键盘。" if self.provider.vision else "仅共享控件文字，确认后使用你的鼠标和键盘。")
        )
        self.ok.setEnabled(bool(item))
        self.adjustSize()

    def accept(self):
        item = self.windows.currentData()
        if not item:
            return
        hwnd, title, pid, monitor = item
        self.target = watch.Source(hwnd, title, pid, self.vision.isChecked(), monitor, interactive=bool(monitor))
        self.result_options = realtime.Options(self.target, operate=True, once=True)
        super().accept()


class SharedPicker(SourceDialog):
    def populate(self):
        self.source.fill(self.show_monitors, False)
        self.source_changed()

    def scope(self):
        self.selector()
        self.follow = Switch("同时共享它的弹窗和新开的子窗口")
        self.follow.setToolTip("关闭弹窗后回到原窗口。切换时会共享新窗口的内容。")
        self.main.addWidget(self.follow)
        self.mode = Choice()
        self.mode.setAccessibleName("允许乌娜做什么")
        self.mode.addItems(
            [
                "只读   ·   观察和回答问题",
                "逐步确认   ·   每一步都先问我",
                "连续导航   ·   自动浏览，其他操作先问我",
                "自主操作   ·   后台执行，无需逐步确认",
            ]
        )
        self.mode_label = label("允许乌娜做什么", "option")
        self.main.addWidget(self.mode_label)
        self.main.addWidget(self.mode)
        self.peers = [Sources(), Sources()]
        for i, combo in enumerate(self.peers, 2):
            combo.setAccessibleName(f"协作窗口 {i}")
            self.main.addWidget(combo)
            combo.hide()
        self.progressive = Switch("逐步规划 · 探索界面并核对每一步")
        self.progressive.setChecked(True)
        self.progressive.hide()
        self.main.addWidget(self.progressive)
        self.progressive.toggled.connect(self.update_info)
        self.follow.toggled.connect(self.update_info)
        self.mode.currentIndexChanged.connect(self.choose_peers)
        self.peers[0].currentIndexChanged.connect(self.choose_third)
        self.peers[1].currentIndexChanged.connect(self.update_info)

    def populate_peer(self, combo, exclude, number):
        """沿用主列表的分类和编号，排除整屏和已经选定的窗口。"""
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItem(f"＋  添加第{number}个协作窗口（可选）", None)
            for i in range(1, self.source.count()):
                data = self.source.itemData(i)
                if data and data[0] and data[0] not in exclude:
                    combo.add_source(
                        self.source.itemText(i), data, self.source.itemData(i, KIND),
                        self.source.itemData(i, CAPTION), self.source.itemData(i, Qt.ToolTipRole),
                    )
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

    def planning(self):
        """只有固定的自主窗口、实际有在线对话通道时才授予逐步规划。"""
        src = self.source.currentData()
        if not src or not src[0] or self.mode.currentIndex() != 3 or self.follow.isChecked():
            return False
        return isinstance(self, LivePicker) and self.provider not in (None, LOCAL_VISION)

    def blocked_background(self):
        """主窗口与附加窗口使用相同的后台输入限制，不降低已选确认级别。"""
        return self.mode.currentIndex() == 3 and any(
            item and item[0] and desktop.is_browser(watch.Source(*item[:3]))
            for item in (self.source.currentData(), *(combo.currentData() for combo in self.peers))
        )

    def permission(self):
        src = self.source.currentData()
        self.progressive.setVisible(self.planning())
        mode = self.mode.currentIndex()
        rule = (
            "只会回答问题和提醒你，不点击或输入。",
            "执行前先预览，确认后使用你的鼠标和键盘。",
            "自动滚动或切换视图，普通点击和输入会先询问。执行时会使用鼠标。",
            "不占用鼠标。可打开目录或整理文件，每轮最多 12 步。",
        )[mode]
        if self.planning() and self.progressive.isChecked():
            rule = "后台执行。分步探索最多 16 步，会多次将所选窗口的可见文字和步骤发给模型，按调用计费。"
        if src and self.peers[0].currentData():
            rule = f"已选 {2 + bool(self.peers[1].currentData())} 个窗口，可跨应用操作。" + rule
        if self.blocked_background():
            rule = "此窗口不支持后台操作。请改用逐步确认，或移除不支持的协作窗口。"
        if src and src[3]:
            rule += "  整屏可能包含通知和私人内容。"
        return rule


class LivePicker(SharedPicker):
    """在同一处选择共享范围、麦克风和本次使用的模型。"""

    def __init__(self, panel, cfg):
        super().__init__(panel, "实时协作")
        self.result_options = None
        self.main.addWidget(label("本次使用的模型", "option"))
        self.models = Choice()
        self.models.setAccessibleName("本次使用的模型")
        names = Counter(p.name for p in cfg.profiles)
        for provider in cfg.profiles:
            title = provider.name if names[provider.name] == 1 else f"{provider.name}  ·  {provider.model}"
            self.models.addItem(title, provider)
        if LOCAL_VISION not in cfg.profiles:
            self.models.addItem("本机 Qwen3-VL", LOCAL_VISION)
        self.models.addItem("仅本机 · 不使用模型", None)
        self.models.setCurrentIndex(cfg.active)
        self.main.addWidget(self.models)
        self.main.addWidget(label("共享范围", "option"))
        self.show_monitors = self.provider is None or self.provider.vision
        self.scope()
        self.rule = label("", "sub", True)
        self.main.addWidget(self.rule)
        self.canvas = Switch("本机识别画布 · 允许选择和拖动图形")
        self.main.addWidget(self.canvas)
        self.canvas.toggled.connect(self.update_info)
        self.images = Switch("共享画面，帮助识别图标和布局")
        self.visual_explore = Switch("视觉探索 · 找工具、图层和连接端口")
        self.gestures = QWidget()
        group = box(self.gestures, True, 4)
        group.addWidget(label("自绘区域留空仅定位。只勾选已验证的后台动作，拖动须支持中途安全释放。普通控件仍按自主权限执行。", "hint", True))
        row = box(gap=8)
        group.addLayout(row)
        self.gesture_choices = {}
        for key, name in (("click", "点击"), ("scroll", "滚动"), ("drag", "拖动")):
            control = self.gesture_choices[key] = QCheckBox(name)
            row.addWidget(control)
        self.visual_memory = Switch("记住这款软件的操作经验")
        self.visual_memory.setToolTip("只在本机保存已核验的步骤类别和大致方位。可说“清除当前软件的探索经验”。")
        self.visual_explore.toggled.connect(self.update_info)
        self.visual_memory.toggled.connect(self.update_info)
        self.voice = Switch("开启麦克风 · 说话时预定位，随时改口")
        self.voice.setChecked(panel.mic.isChecked())
        self.alerts = Switch("画面变化时主动提醒我")
        for cb in (self.images, self.visual_explore, self.gestures, self.visual_memory, self.voice, self.alerts):
            self.main.addWidget(cb)
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("例如，出现编译错误就提醒我（可选）")
        self.topic.setMaxLength(180)
        self.main.addWidget(self.topic)
        self.advanced = Disclosure(self, "更多选项")
        self.ocr = Switch("本机识字 · 仅用于预览和定位")
        self.early = Switch("停顿时发送暂定转写 · 可能增加请求")
        for switch in (self.ocr, self.early):
            self.advanced.items.addWidget(switch)
            switch.toggled.connect(self.update_info)
        self.main.addWidget(self.advanced)
        self.notice = label("", "hint", True)
        self.models.currentIndexChanged.connect(self.backend_changed)
        self.source.currentIndexChanged.connect(self.source_changed)
        self.mode.currentIndexChanged.connect(self.update_info)
        self.alerts.toggled.connect(self.update_info)
        self.images.toggled.connect(self.update_info)
        self.voice.toggled.connect(self.update_info)
        self.footer("开始协作", self.notice)
        self.populate()

    @property
    def provider(self):
        """仅对这次协作有效，不更改偏好中的默认模型。"""
        return self.models.currentData()

    def backend_changed(self):
        """更换接收方需重新选择共享对象，不复用刚才的授权。"""
        self.note("")
        self.show_monitors = self.provider is None or self.provider.vision
        self.voice.setChecked(False)
        self.populate()

    def source_changed(self):
        data = self.source.currentData()
        self.early.setChecked(False)
        self.ocr.setChecked(False)
        self.alerts.setChecked(False)
        self.topic.clear()
        self.canvas.setChecked(False)
        self.visual_explore.setChecked(False)
        self.visual_memory.setChecked(False)
        self.images.setChecked(bool(data and self.show_monitors))
        self.images.setEnabled(bool(data and self.show_monitors and data[0]))
        self.reset_scope(data, optional=True)
        self.update_info()

    def update_info(self):
        item = self.source.currentData()
        screen = bool(item and not item[0])
        provider = self.provider
        mic = self.voice.isChecked()
        caption = "不共享屏幕 · 仅麦克风" if mic else "请选择窗口，或只开启麦克风"
        if self.source.count() and self.source.itemText(0) != caption:
            self.source.setItemText(0, caption)
            self.source.setItemData(0, caption, CAPTION)
            self.source.hint()
        self.models.setToolTip(escape(provider.model) if provider else "不调用对话模型")
        self.ok.setEnabled(bool(item or mic) and not self.blocked_background())
        self.ok.setText("开启麦克风" if not item and mic else "开始协作")
        self.images.setVisible(bool(item and self.show_monitors and not screen))
        self.alerts.setVisible(bool(item and provider and provider != LOCAL_VISION))
        self.topic.setVisible(self.alerts.isChecked())
        self.rule.setText(self.permission() if item else "可打字或说话。开启麦克风后，声音留在本机。")
        available = (self.planning() and self.progressive.isChecked() and not self.images.isChecked()
                     and not any(p.currentData() for p in self.peers))
        if not available:
            self.canvas.setChecked(False)
        self.canvas.setVisible(bool(available))
        visual = (self.planning() and self.progressive.isChecked() and self.images.isChecked()
                  and self.provider.vision and not any(p.currentData() for p in self.peers)
                  and not self.blocked_background())
        if not visual:
            self.visual_explore.setChecked(False)
        self.visual_explore.setVisible(bool(visual))
        self.gestures.setVisible(self.visual_explore.isChecked())
        if not self.visual_explore.isChecked():
            for gesture in self.gesture_choices.values():
                gesture.setChecked(False)
            self.visual_memory.setChecked(False)
        self.visual_memory.setVisible(self.visual_explore.isChecked())
        prefetch = bool(mic and provider and not self.mode.currentIndex())
        ocr = bool(item and self.images.isChecked() and not self.visual_explore.isChecked()
                   and gpu_ocr.available())
        for control, allowed in ((self.early, prefetch), (self.ocr, ocr)):
            if not allowed:
                control.setChecked(False)
            control.setVisible(allowed)
        self.advanced.setVisible(prefetch or ocr)
        shared = ["问题"]
        if mic:
            shared.append("语音转写（含暂定内容）" if self.early.isChecked() else "语音定稿")
        if item:
            if not screen:
                shared.append("窗口标题和控件文字")
            elif self.mode.currentIndex():
                shared.append("可见控件文字")
            if self.images.isChecked():
                shared.append("屏幕画面" if screen else "窗口截图和局部细节")
        if self.visual_explore.isChecked():
            detail = "菜单、列表和图层将在本机识字复核。" if gpu_ocr.available() else "未安装本机识字，菜单、列表和图层操作不可用。"
            self.rule.setText("仅对可信窗口开启，模型可能误判。会多次发送画面。" + detail)
        if self.visual_memory.isChecked():
            shared.append("已核实的操作类别和方位（本机记住）")
        if provider is None:
            note = "仅在本机处理，不发送模型请求。可听写、定位和核对控件。"
        elif provider == LOCAL_VISION:
            note = "本机 Qwen3-VL 回答问题，操作由本机核对。不会切换到在线服务。"
        else:
            note = f"接收方　{provider.name}  ·  {provider.base_url}\n按需发送{'、'.join(shared)}。"
            if self.alerts.isChecked():
                note += "变化时发送提醒条件并自动分析，可能产生持续费用。"
            if self.canvas.isChecked():
                note += "在本机截取客户区，发送图形特征，截图不外发。"
        self.notice.setText(note + "按 Esc 结束。")
        self.adjustSize()

    def accept(self):
        item, p = self.source.currentData(), self.provider
        mic = self.voice.isChecked()
        if not (item or mic) or self.blocked_background():
            return
        if p:
            try:
                validate(p)
                check_credentials(p)
            except ProviderError as exc:
                self.note(str(exc))
                return
        if p == LOCAL_VISION and not local_vision.available():
            self.note("请先安装本机视觉组件。")
            return
        mode = self.mode.currentIndex()
        self.result_options = realtime.Options(
            self.selected_source(self.images.isChecked()) if item else None,
            operate=bool(mode), auto=mode == 2, autonomous=mode == 3, mic=mic,
            provider=p, local_only=p is None,
            alerts=self.alerts.isChecked(), topic=self.topic.text().strip(),
            early=self.early.isChecked(), ocr=self.ocr.isChecked(),
            progressive=self.planning() and self.progressive.isChecked(),
            canvas=self.canvas.isChecked(),
            visual_explore=self.visual_explore.isChecked(),
            visual_memory=self.visual_memory.isChecked(),
            visual_gestures=tuple(key for key, cb in self.gesture_choices.items() if cb.isChecked()),
        )
        super().accept()


class NativePicker(SharedPicker):
    test = Signal(object)
    show_monitors = True

    def __init__(self, panel, cfg):
        super().__init__(panel, "实时音画输入")
        self.result_options = None
        self.main.addWidget(label("文字回复与工具调用", "option"))
        self.engine = Choice()
        self.engine.addItems([e.name for e in ENGINES])
        self.engine.setPlaceholderText("选择千问模型和地域")
        self.engine.setCurrentIndex(cfg.native_engine - 1)
        self.main.addWidget(self.engine)
        self.detail = label("", "sub", True)
        self.main.addWidget(self.detail)
        self.access_options = Disclosure(self, "连接与临时凭证")
        self.main.addWidget(self.access_options)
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
        self.access_options.items.addLayout(credentials)
        row = box()
        self.keys = label("", "small", True)
        row.addWidget(self.keys, 1)
        self.check = btn("仅握手，不发送声音和画面", text="检查连接", kind="flat")
        self.check.clicked.connect(self.probe)
        row.addWidget(self.check)
        self.access_options.items.addLayout(row)
        self.main.addWidget(label("共享范围", "option"))
        self.scope()
        self.rules = label("", "sub", True)
        self.main.addWidget(self.rules)
        self.notice = label("", "hint", True)
        self.footer("连接并共享", self.notice)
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
            self.keys.setText("密钥来源 · DASHSCOPE_API_KEY")
        self.adjustSize()

    def selected(self):
        index = self.engine.currentIndex()
        if not 0 <= index < len(ENGINES):
            raise LiveError("请先选择支持文字输出的千问模型和地域。")
        profile = ENGINES[index]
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
        if self.engine.currentIndex() < 0:
            self.check.setEnabled(False)
            self.detail.setText("请选择服务和地域。未选择时不会连接。")
            self.workspace.hide()
            self.keys.clear()
            self.update_info()
            return
        engine = self.selected()
        self.workspace.setVisible(engine.workspace)
        self.info.hide()
        self.check.setEnabled(True)
        spec = "仅文字回复，可随时说话或打字改口。密钥需匹配地域。"
        self.detail.setText(spec)
        self.engine.setToolTip(engine.model)
        try:
            engine.connection()
            status = "已读取本机凭证 · 未连接"
            ready = True
        except LiveError:
            ready = False
            status = (
                engine.key
                + ("\nDASHSCOPE_WORKSPACE_ID" if engine.workspace else "")
                + "\n未配置 · 可在上方临时填写，不保存"
            )
        self.keys.setText(status)
        self.access_options.toggle.setChecked(not ready)
        self.update_info()

    def update_info(self):
        item = self.source.currentData()
        self.ok.setEnabled(bool(item) and self.check.isEnabled() and not self.blocked_background())
        self.rules.setText(
            self.permission() + (" 提议 15 秒后失效。" if self.mode.currentIndex() == 1 else "")
        )
        data = "声音和所选画面" + ("、窗口控件" if self.mode.currentIndex() else "")
        dest = "阿里云百炼"
        self.notice.setText(
            f"连接后持续向 {dest} 发送{data}。视频约每秒 1 帧，无对话时仍可能计费。请先告知在场人员。按 Esc 或关麦结束。"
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
        if not src or not self.check.isEnabled() or self.blocked_background():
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
