import base64
from html import escape
from weakref import ref

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QActionGroup,
    QColor,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QWidget,
)

from nowtime.application.actions import pointer as virtual_pointer
from nowtime.ui.pet import fit
from nowtime.ui.pointer_overlay import Overlay
from nowtime.adapters.settings import DEFAULT_MODEL
from nowtime.paths import PATHS, ROOT
from nowtime.ui.style import box, btn, icon, label
from nowtime.ui.glass import Glass


def review_text(plan):
    """仅在目标名称唯一时省略编号和像素位置，保留输入原文与完整动作歧义信息。"""
    action = plan.action
    if action.get("type") not in ("click", "type") or "id" not in action:
        return plan.summary
    snap = plan.snapshot
    node = snap.controls[action["id"] - 1]
    if not node.name or sum(n.name == node.name for n in snap.controls) != 1:
        return plan.summary
    header = f"窗口「{snap.title}」\n"
    control = f"{node.kind}「{node.name}」"
    if action["type"] == "type":
        return f"{header}在{control}中输入\n{action['text']}"
    if node.role == 50002 and type(node.checked) is bool:
        return header + ("取消勾选" if node.checked else "勾选") + f"「{node.name}」"
    return f"{header}点击{control}"


def action_preview(plan, height, ratio):
    """Show enough context to verify an exact target on large and high-DPI displays."""
    snap, action = plan.snapshot, plan.action
    raw = QPixmap()
    if not snap.image or not raw.loadFromData(base64.b64decode(snap.image)):
        return None
    w, h = raw.width(), raw.height()
    focus = None
    if "id" in action:
        node = snap.controls[action["id"] - 1]
        left, top, right, bottom = snap.rect
        sx, sy = w / (right - left), h / (bottom - top)
        x, y, x2, y2 = node.box
        cx, cy = ((x + x2) * 0.5 - left) * sx, ((y + y2) * 0.5 - top) * sy
        # Keep some adjacent content visible and scale the crop as a unit.
        scale = max(1.1, (x2 - x) * sx * 1.53 / 300, (y2 - y) * sy * 1.65 / height)
        cw, ch = min(w, round(300 * scale)), min(h, round(height * scale))
        ox, oy = max(0, min(w - cw, round(cx - cw / 2))), max(0, min(h - ch, round(cy - ch / 2)))
        raw = raw.copy(ox, oy, cw, ch)
        focus = ((x - left) * sx - ox, (y - top) * sy - oy, (x2 - left) * sx - ox, (y2 - top) * sy - oy)
    pic = raw.scaled(
        round(300 * ratio), round(height * ratio), Qt.KeepAspectRatio, Qt.SmoothTransformation
    )
    pic.setDevicePixelRatio(ratio)
    painter = QPainter(pic)
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        pw, ph = pic.width() / ratio, pic.height() / ratio
        painter.setPen(QPen(QColor("#DD4828"), 2))
        if focus:
            ax, ay, bx, by = focus
            sx, sy = pw / raw.width(), ph / raw.height()
            painter.drawRoundedRect(
                QRectF(
                    ax * sx + 1, ay * sy + 1, max(1, (bx - ax) * sx - 2), max(1, (by - ay) * sy - 2)
                ),
                4.0,
                4.0,
            )
        elif "x" in action:
            center = QPointF(action["x"] * pw / 1000, action["y"] * ph / 1000)
            painter.drawEllipse(center, 5.0, 5.0)
            if "to_x" in action:
                painter.drawLine(
                    center, QPointF(action["to_x"] * pw / 1000, action["to_y"] * ph / 1000)
                )
    finally:
        painter.end()
    return pic


class Greeting(QFrame):
    """Use the pet's transparent OpenGL surface once per model. No desktop capture."""

    def __init__(self, name):
        super().__init__()
        self._pet = None
        self._portrait = QPixmap()
        self._model = None
        self._capture = QTimer(self)
        self._capture.setSingleShot(True)
        self._capture.timeout.connect(self._read_portrait)
        layout = box(self, True, 0, (10, 6, 0, 6))
        layout.addStretch(2)
        self.title = label("", "hero")
        self.title.ensurePolished()
        layout.addWidget(self.title)
        layout.addSpacing(5)
        self.subtitle = label("今天想一起做点什么？", "light")
        layout.addWidget(self.subtitle)
        layout.addSpacing(20)
        self.before_call = layout.itemAt(layout.count() - 1)
        self.call = btn("实时协作 · 选择共享范围", "live", " 实时协作", "deep")
        self.call.setIcon(icon("live", "#FFFFFF"))
        self.call.setIconSize(QSize(21, 21))
        self.call.setFixedHeight(42)
        layout.addWidget(self.call, 0, Qt.AlignLeft)
        layout.addStretch(3)
        self.rename(name)

    def rename(self, name):
        """角色名过长时保留完整悬停说明，给右侧的角色留出位置。"""
        self.name = name
        self.arrange(self.height(), self.width())
        self.title.setToolTip(escape(name))
        self.schedule()

    def arrange(self, height, width):
        """高度不足时将问候与协作入口放到同一行，长角色名按实际余量省略。"""
        inline = height < 100
        self.title.setProperty("compact", inline or width < 355)
        self.title.style().unpolish(self.title)
        self.title.style().polish(self.title)
        limit = max(94, width - 163) if inline else int(width * 0.55)
        self.title.setText(self.title.fontMetrics().elidedText("你好，我是" + self.name, Qt.ElideRight, limit))
        self.subtitle.setVisible(height >= 138)
        self.before_call.changeSize(0, 5 if height < 118 else 20)
        self.layout().setDirection(QBoxLayout.LeftToRight if inline else QBoxLayout.TopToBottom)

    def attach(self, pet):
        self._pet = ref(pet)
        self.schedule()

    def showEvent(self, event):
        super().showEvent(event)
        self.schedule()

    def schedule(self):
        pet = self._pet and self._pet()
        if pet is not None and pet.path != self._model:
            self._portrait = QPixmap()
            if not self._capture.isActive():
                self._capture.start(80)

    def _read_portrait(self):
        pet = self._pet and self._pet()
        if pet is None or not self.isVisible():
            return
        try:
            if not pet.isVisible() or not pet.isValid() or not pet.model:
                return
            frame = pet.portrait()
            if frame.isNull():
                return
            self._portrait = QPixmap.fromImage(frame)
            self._model = pet.path
            self.update()
        except RuntimeError:
            # A queued read can arrive after the GL surface was released.
            return

    def paintEvent(self, event):
        """角色模型就绪后用透明立绘覆盖星球，保留自定义角色的完整轮廓。"""
        if self._portrait.isNull() or self.height() < 100:
            return
        raw = self._portrait
        h = self.height()
        size = min(282, h * 1.55) if self._model == DEFAULT_MODEL else h
        width = size * raw.width() / raw.height()
        room = int(self.width() * 0.44)
        if self._model != DEFAULT_MODEL and width > room:
            size *= room / width
            width = room
        dpi = self.devicePixelRatioF()
        layer = QPixmap(round(room * dpi), round(h * dpi))
        layer.setDevicePixelRatio(dpi)
        layer.fill(Qt.transparent)
        with QPainter(layer) as p:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF((room - width) / 2, 0, width, size), raw, QRectF(raw.rect()))
            if size > h:
                fade = QLinearGradient(0, h * 0.81, 0, h)
                fade.setColorAt(0, Qt.white)
                fade.setColorAt(1, Qt.transparent)
                p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                p.fillRect(QRectF(0, 0, room, h), fade)
        with QPainter(self) as p:
            p.drawPixmap(self.width() - room, 0, layer)


def shortcut(title, purpose, glyph, ink, paper):
    """使用同一个按钮承载名称和用途，整行都可点击和键盘聚焦。"""
    action = btn(title + " · " + purpose, kind="tile")
    action.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    row = box(action, False, 13, (11, 0, 12, 0))
    symbol = QLabel()
    symbol.setObjectName("symbol")
    symbol.setFixedSize(40, 40)
    symbol.setAlignment(Qt.AlignCenter)
    symbol.setStyleSheet(
        f"background:qlineargradient(x1:0,y1:0,x2:0.8,y2:1,stop:0 #FFFFFF,stop:1 {paper});"
        "border:1px solid white; border-radius:14px;"
    )
    symbol.setPixmap(icon(glyph, ink).pixmap(23, 23))
    row.addWidget(symbol)
    heading = box(vertical=True, gap=3)
    heading.addStretch()
    heading.addWidget(label(title, "option"))
    heading.addWidget(label(purpose, "purpose"))
    heading.addStretch()
    row.addLayout(heading, 1)
    arrow = QLabel()
    arrow.setPixmap(icon("right", "#7687AA").pixmap(17, 17))
    row.addWidget(arrow)
    for item in action.findChildren(QLabel):
        item.setAttribute(Qt.WA_TransparentForMouseEvents)
    return action


def _has_detail(pic):
    # PrintWindow may briefly supply a flat background before child controls paint.
    # Reject an empty crop instead of retaining a previous frame under the marker.
    sample = pic.scaled(96, 24, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    image = sample.toImage().convertToFormat(QImage.Format_RGB888)
    pixels = bytes(image.constBits())
    for start in range(3):
        channel = pixels[start::3]
        if max(channel) - min(channel) >= 12:
            return True
    return False


class FeedPreview(QLabel):
    """Paint the in-app cursor over the actual image bounds, not the letterbox."""

    point = None
    show_marker = True

    def paintEvent(self, event):
        pic = self.pixmap()
        if not pic or pic.isNull():
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        size = pic.deviceIndependentSize()
        ox, oy = (self.width() - size.width()) / 2, (self.height() - size.height()) / 2
        frame = QRectF(ox, oy, size.width(), size.height())
        mask = QPainterPath()
        mask.addRoundedRect(frame, 6, 6)
        p.setClipPath(mask)
        p.drawPixmap(frame, pic, QRectF(pic.rect()))
        if self.point is not None and self.show_marker:
            p.setClipping(False)
            x, y = self.point
            p.translate(ox + x * size.width(), oy + y * size.height())
            p.setBrush(QColor(252, 190, 65, 155))
            p.setPen(QPen(QColor("white"), 1.2))
            p.drawEllipse(QPointF(), 6.5, 6.5)
            p.scale(-1 if x > 0.78 else 1, -1 if y > 0.62 else 1)
            cursor = QPainterPath()
            cursor.lineTo(3.0, 13.0)
            cursor.lineTo(5.8, 8.8)
            cursor.lineTo(10.6, 8.6)
            cursor.closeSubpath()
            p.setPen(QPen(QColor("#372216"), 1.3))
            p.fillPath(cursor, QColor("#FFD46C"))
            p.drawPath(cursor)
        p.end()


class Bubble(QTextEdit):
    """Read-only plain text with wrapping even for long paths or code."""

    def __init__(self, text, kind):
        super().__init__()
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)
        self.document().setDocumentMargin(0)
        self.setObjectName(kind)
        self.setText(text)

    def setText(self, text):
        self.ensurePolished()
        fm = self.fontMetrics()
        width = min(
            321, max(46, max((fm.horizontalAdvance(t) for t in text.splitlines()), default=0) + 34)
        )
        self.setFixedWidth(width)
        self.setPlainText(text)
        # Account for stylesheet padding even when the layout is still pending.
        self.document().setTextWidth(width - 30)
        self.setFixedHeight(int(self.document().size().height() + 25))
        self.verticalScrollBar().setValue(0)


class Entry(QPlainTextEdit):
    submit = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not e.modifiers() & Qt.ShiftModifier:
            if not e.isAutoRepeat():
                self.submit.emit()
            return
        super().keyPressEvent(e)


class Panel(QWidget):
    WIDTH = 452
    HOME_HEIGHT = 656
    LIVE_HEIGHT = 694
    dismiss = Signal()
    submit = Signal(str)
    interrupt = Signal()
    drafting = Signal()
    pointer_changed = Signal(str)
    task_requested = Signal(object, str)

    def __init__(self, cfg):
        super().__init__()
        self.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setWindowTitle("NowTime · 对话")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.panel_size(False))
        body = box(self, True, 0, (16, 16, 16, 16))
        self.card = Glass("home")
        body.addWidget(self.card)
        main = self.content = box(self.card, True, 14, (18, 16, 18, 18))
        header = box(gap=7)
        logo = QLabel()
        logo.setPixmap(QIcon(str(ROOT / "assets/sun.svg")).pixmap(32, 32))
        header.addWidget(logo)
        header.addSpacing(1)
        self.title = label("NowTime", "name")
        self.status = label("就绪", "status")
        self._activity = "就绪"
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        header.addWidget(self.title)
        header.addSpacing(3)
        state = box(gap=5)
        self.dot = QLabel(objectName="dot")
        self.dot.setFixedSize(6, 6)
        state.addWidget(self.dot)
        state.addWidget(self.status, 1)
        header.addLayout(state, 1)
        self.fresh = btn("新对话，清空本次聊天", "clear", kind="header")
        self.settings = btn("模型与偏好", "sliders", kind="header")
        self.collapse = btn("收起对话", "minus", kind="header")
        self.collapse.clicked.connect(self.dismiss)
        for w in (self.fresh, self.settings, self.collapse):
            header.addWidget(w)
        main.addLayout(header)
        self.scope = QFrame(objectName="scope")
        scope_box = box(self.scope, True, 5, (11, 9, 10, 9))
        livebar = box(gap=9)
        self.thumbnail = FeedPreview()
        self.thumbnail.setFixedSize(73, 46)
        livebar.addWidget(self.thumbnail)
        metadata = box(vertical=True, gap=3)
        self.scope_title = label("", "scopeTitle")
        self.scope_text = label("", "scopeText")
        for item in (self.scope_title, self.scope_text):
            item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            metadata.addWidget(item)
        livebar.addLayout(metadata, 1)
        self.end_live = btn("结束共享和语音 (Esc)", text="结束", kind="leave")
        livebar.addWidget(self.end_live)
        scope_box.addLayout(livebar)
        self.progress_bar = QWidget()
        progress_line = box(self.progress_bar, gap=5)
        symbol = QLabel()
        symbol.setPixmap(icon("pointer", "#146957").pixmap(15, 15))
        progress_line.addWidget(symbol)
        self.progress = label("", "progress")
        self.progress.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        progress_line.addWidget(self.progress, 1)
        self.passive = label("不占用鼠标", "progress")
        progress_line.addWidget(self.passive)
        self._facts = self._menu_facts = None
        self.task_button = btn("任务进度、软件能力、专业技能和示范", text="任务", kind="tool")
        self.task_menu = QMenu(self.task_button)
        self.task_menu.aboutToShow.connect(self._bind_tasks)
        self.task_actions = {}
        for title in ("查看任务进度", "查看软件能力", "查看常用流程", "记住这次流程", "专业技能库", "资料学习", "整理工程经验",
                      "我来教你", "结束示范", "放弃示范", "切换本次提前滚动"):
            action = self.task_menu.addAction(title)
            self.task_actions[title] = action
            action.triggered.connect(lambda checked=False, key=title: self.task_requested.emit(self._menu_facts, key))
        self.task_state(False, False)
        self.task_button.setMenu(self.task_menu)
        progress_line.addWidget(self.task_button)
        scope_box.addWidget(self.progress_bar)
        self.progress_bar.hide()
        self.detail = FeedPreview()
        self.detail.setFixedSize(320, 72)
        scope_box.addWidget(self.detail, 0, Qt.AlignCenter)
        self.detail.hide()
        self._frame = None
        self._background = False
        self._cursor_label = ""
        self._cursor_position = None
        self._waiting_frame = False
        self._scope_note = self._scope_tip = self._scope_idle = ""
        self.overlay = Overlay(self)
        self.pointer_mode = cfg.pointer_mode
        self.pointer_menu = QMenu("虚拟鼠标", self)
        self.pointer_options = QActionGroup(self.pointer_menu)
        for mode, name in virtual_pointer.MODES.items():
            option = self.pointer_menu.addAction(name)
            option.setData(mode)
            option.setCheckable(True)
            option.setChecked(mode == self.pointer_mode)
            self.pointer_options.addAction(option)
        self.pointer_options.triggered.connect(self.choose_pointer)
        self.pointer_button = btn("切换虚拟鼠标显示位置", "pointer", " 桌面", "tool")
        self.pointer_button.setMenu(self.pointer_menu)
        progress_line.addWidget(self.pointer_button)
        main.addWidget(self.scope)
        self.scope.hide()
        self.scroller = QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget(objectName="history")
        self.scroller.setWidget(inner)
        self.log = box(inner, True, 12, (0, 1, 0, 1))
        self.log.setAlignment(Qt.AlignTop)
        self.scroll_lock = True
        scroll = self.scroller.verticalScrollBar()

        def follow(_, end):
            if not self.welcome.isHidden():
                scroll.setValue(0)
            elif self.scroll_lock:
                scroll.setValue(end)

        scroll.rangeChanged.connect(follow)
        scroll.valueChanged.connect(lambda v: setattr(self, "scroll_lock", v >= scroll.maximum() - 9))
        self.welcome = Greeting(cfg.name)
        self.log.addWidget(self.welcome)
        self.cooperate = self.welcome.call
        self.quick = QFrame(objectName="shortcuts")
        actions = box(self.quick, True, 0, (6, 5, 6, 5))
        self.dictation = shortcut(
            "本机转写", "开麦听写，选择模型或仅用本机控件", "deep", "#3666CE", "#B9D9FF"
        )
        self.connect_model = shortcut(
            "实时音画输入", "把声音和画面共享给千问，文字回复", "native", "#8D4FC4", "#E1C5FF"
        )
        self.control = shortcut(
            "单次操作", "选好窗口，每一步都由你确认", "pointer", "#107D80", "#AEEAE9"
        )
        for i, action in enumerate((self.dictation, self.control, self.connect_model)):
            if i:
                line = QFrame(objectName="divider")
                line.setFixedHeight(1)
                divider = box(margins=(64, 0, 14, 0))
                divider.addWidget(line)
                actions.addLayout(divider)
            actions.addWidget(action)
        self.log.addWidget(self.quick)
        main.addWidget(self.scroller, 1)
        self.target = btn("单击解除窗口共享", "close", " ", "target")
        self.target.hide()
        self.target.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        main.addWidget(self.target)
        self.partial = label("", "listening")
        self.partial.hide()
        main.addWidget(self.partial)
        self.draft = label("", "hint", True)
        self.draft.setMaximumHeight(68)
        self.draft.hide()
        main.addWidget(self.draft)
        self.review = QFrame(objectName="review")
        rl = box(self.review, True, 7, (12, 10, 12, 10))
        review_title = box(gap=5)
        glass = QLabel()
        glass.setPixmap(icon("inspect", "#93612A").pixmap(16, 16))
        review_title.addWidget(glass)
        review_title.addWidget(label("确认操作", "reviewTitle"))
        review_title.addStretch()
        self.step = label("", "reviewTitle")
        review_title.addWidget(self.step)
        rl.addLayout(review_title)
        self.proposal = QTextEdit(objectName="proposal")
        self.proposal.setReadOnly(True)
        self.proposal.setAcceptRichText(False)
        self.proposal.document().setDocumentMargin(0)
        self.proposal.setFixedHeight(48)
        self.proposal.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rl.addWidget(self.proposal)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        rl.addWidget(self.preview)
        buttons = box()
        self.reject = btn("拒绝并结束任务", text="取消")
        self.approve = btn("只执行这一步", text="确认这一步", kind="act")
        buttons.addWidget(self.reject, 1)
        buttons.addWidget(self.approve, 2)
        rl.addLayout(buttons)
        self.review.hide()
        main.addWidget(self.review)

        self.composer = QFrame(objectName="composer")
        edit = box(self.composer, True, 2, (11, 9, 11, 10))
        self.entry = Entry(objectName="entry")
        self.entry.document().setDocumentMargin(1)
        self.entry.setFixedHeight(48)
        self.entry.installEventFilter(self)
        self.entry.setPlaceholderText("想问什么，或需要我做什么？")
        self.entry.setTabChangesFocus(True)
        self.entry.setAccessibleName("消息，回车发送，Shift 加回车换行")
        self.entry.submit.connect(self.redirect)
        edit.addWidget(self.entry)
        bar = box(gap=2)
        self.talk = self.mic = btn("开启麦克风", "mic", " 麦克风", "mic", check=True)
        self.mic.toggled.connect(self.mic_state)
        self.screen = btn("选择窗口或屏幕进行单次操作", "screen")
        self.live = btn("实时协作 · 选择共享范围", "live", check=True)
        self.native = btn("实时音画输入", "native", check=True)
        self.deep = btn("本机转写 · 选择模型或仅本机", "deep", check=True)
        self.more = btn("更多协作方式", "tools", " 更多", "tool")
        menu = QMenu(self.more)
        self.more.setMenu(menu)
        self.routes = []
        self.entries = (
            ("实时协作", "live", self.live, self.cooperate),
            ("本机转写", "deep", self.deep, self.dictation),
            ("单次操作", "pointer", self.screen, self.control),
            ("实时音画输入", "native", self.native, self.connect_model),
        )
        for caption, glyph, button, home in self.entries:
            button.setParent(self)
            button.hide()
            home.clicked.connect(button.click)
            action = menu.addAction(icon(glyph), caption)
            action.triggered.connect(button.click)
            self.routes.append((action, button))
        menu.addSeparator()
        menu.addMenu(self.pointer_menu)
        menu.aboutToShow.connect(self.sync_menu)
        self.revise = btn("停止当前步骤，发送修改后的要求", text="改指令", kind="next")
        self.revise.hide()
        self.revise.clicked.connect(self.redirect)
        self.entry.textChanged.connect(self.draft_changed)
        self.go = btn("发送", "send", kind="send")
        self.go.setFixedSize(38, 38)
        self.go.setIconSize(QSize(21, 21))
        self.go.clicked.connect(self.send)
        for w in (self.mic, self.more):
            bar.addWidget(w)
        bar.addStretch()
        bar.addWidget(self.revise)
        bar.addWidget(self.go)
        edit.addLayout(bar)
        main.addWidget(self.composer)
        self.busy(False)
        self.messages = []
        self.last = None
        self._fit_intro()

    def _fit_intro(self):
        """为标题、输入和停止键预留空间，紧凑高度下先缩短欢迎区。"""
        height = self.height()
        compact = height < 614
        tight = height < 522
        brief = height < 472
        gap = 6 if tight else 10 if compact else 14
        margin = 8 if tight else 13 if compact else 18
        lines = 32 if tight else 42 if compact else 48
        tile = 37 if brief else 46 if tight else 56 if compact else 66
        self.content.setSpacing(gap)
        self.content.setContentsMargins(18, margin, 18, margin)
        self.entry.setFixedHeight(lines)
        self.thumbnail.setFixedSize(61 if tight else 71, 34 if tight else 46)
        self.scope.layout().setContentsMargins(11, 5 if tight else 9, 10, 5 if tight else 9)
        self.review.layout().setContentsMargins(12, 4 if tight else 10, 12, 4 if tight else 10)
        self.review.layout().setSpacing(3 if tight else 7)
        for action in (self.dictation, self.control, self.connect_model):
            action.setFixedHeight(tile)
            action.findChild(QLabel, "purpose").setVisible(not brief)
            action.findChild(QLabel, "symbol").setFixedSize(QSize(30, 30) if brief else QSize(40, 40))
        # 面板外阴影、标题、输入控件、卡片留白和分隔线均使用逻辑像素。
        room = height - (32 + 34 + 61 + lines + 2 * (margin + gap) + 28 + 3 * tile)
        self.welcome.setFixedHeight(max(56, room - 4))
        self.welcome.arrange(self.welcome.height(), self.width() - 68)
        self.detail.setFixedWidth(min(320, self.width() - 94))
        self.welcome.layout().setContentsMargins(9, 2 if tight else 6, 0, 3 if tight else 6)
        self.set_activity(self._activity)

    def set_activity(self, text):
        """短状态跟随会话，长状态留给辅助阅读和悬停说明。"""
        self._activity = text
        self.status.setAccessibleName(text)
        room = max(55, self.width() - 340)
        self.status.setText(self.status.fontMetrics().elidedText(text, Qt.ElideRight, room))
        active = text != "就绪"
        if self.dot.property("active") != active:
            self.dot.setProperty("active", active)
            self.dot.style().unpolish(self.dot)
            self.dot.style().polish(self.dot)

    def preview_text(self, value):
        # Ephemeral, plain text only. Never insert drafts into the conversation log.
        text = " ".join(value.split())
        self.draft.setText("预览  " + text[:42] + ("…" if len(text) > 42 else "") if text else "")
        self.draft.setVisible(bool(text))

    def task_state(self, teaching, early, *, local=True):
        """展示会话实际持有的状态。菜单本身不授予权限。"""
        for key, action in self.task_actions.items():
            if key in ("结束示范", "放弃示范"):
                action.setVisible(teaching)
            elif key in ("我来教你", "专业技能库", "资料学习", "整理工程经验", "切换本次提前滚动"):
                action.setVisible(local and not teaching)
            else:
                action.setVisible(not teaching)
        self.task_actions["切换本次提前滚动"].setText("关闭本次提前滚动" if early else "开启本次提前滚动")

    def _bind_tasks(self):
        """菜单保持打开时切换共享会使原命令失效。"""
        self._menu_facts = self._facts

    def set_live(self, active):
        self.task_menu.close()
        self._facts = self._menu_facts = None
        self.preview_text("")
        self.live.setChecked(active)
        self.scope.setVisible(active)
        self.reject.setToolTip("取消本轮，保留实时协作" if active else "拒绝并结束任务")
        self.thumbnail.clear()
        self._frame = None
        self.thumbnail.show()
        self._background = False
        self._waiting_frame = False
        self._scope_note = self._scope_tip = self._scope_idle = ""
        self.virtual_cursor(None, "")
        self.scope_title.clear()
        self.scope_title.setToolTip("")
        self.scope_text.clear()
        self.scope_text.setToolTip("")
        self.setFixedSize(self.panel_size(active))
        self._fit_intro()
        self._update_tools()

    def panel_size(self, active, area=None):
        """使用所在显示器的可用逻辑尺寸。screen 按钮与 QWidget.screen 同名。"""
        if area is None:
            area = super().screen().availableGeometry()
        return QSize(min(self.WIDTH, area.width()), min(self.LIVE_HEIGHT if active else self.HOME_HEIGHT,
                                                       area.height() - 12))

    def wait_for_frame(self, reason=""):
        """立即清除旧图、标题和定位，等待期间保留对话与停止入口。"""
        self._waiting_frame = True
        self.thumbnail.clear()
        self._frame = None
        self.virtual_cursor(None, "")
        self.scope_title.setText("正在恢复共享画面")
        self.scope_title.setToolTip("")
        message = reason or "画面暂时中断，正在恢复"
        self.scope_text.setText(message + "…")
        self.scope_text.setToolTip(escape(message + "。等待原来源的新画面，已发出的操作不会自动重试。"))

    def scope_status(self, message="", details=""):
        """任务进展和操作条件优先于计时，完整进展与诊断仅在悬停时展开。"""
        if self._waiting_frame:
            return
        text = self._scope_note or message or self._scope_idle
        room = self.scope_text.width() if self.scope_text.width() > 100 else 174
        self.scope_text.setText(self.scope_text.fontMetrics().elidedText(text, Qt.ElideRight, room))
        tip = "\n".join(part for part in (self._scope_tip, message, details) if part)
        self.scope_text.setToolTip(escape(tip))

    def show_frame(self, frame, mode, count, monitored, *, collaboration=None):
        """按共享范围更新缩略图和操作限度，切换窗口后不沿用上个插件的状态。"""
        self._waiting_frame = False
        self._facts = collaboration
        prefix = f"{mode}  ·  " if not PATHS.work_session else f"工作桌面 {PATHS.work_session} · {mode} · "
        metrics = self.scope_title.fontMetrics()
        room = max(177, self.scope_title.width()) - metrics.horizontalAdvance(prefix)
        self.scope_title.setText(prefix + metrics.elidedText(frame.title, Qt.ElideMiddle, room))
        clients = getattr(frame.snapshot, "clients", ())
        names = "\n".join(f"{i} · {client.title}" for i, client in enumerate(clients, 1))
        self.scope_title.setToolTip(escape(prefix + frame.title + ("\n" + names if names else "")))
        background = mode.startswith("自主操作")
        if background != self._background:
            self._background = background
            self.virtual_cursor(self.thumbnail.point, self._cursor_label)
        snap = frame.snapshot
        if collaboration and snap:
            snap = collaboration.scoped(snap)
        progress = collaboration.status() if collaboration else ""
        self._scope_note = self._scope_tip = ""
        idle = "按需读取窗口文字" if "文字" in mode else "按需分析画面"
        self._scope_idle = f"已主动提醒 {count} 次" if monitored else idle
        if snap and snap.capabilities:
            caps = snap.capabilities
            activity = snap.activity
            writable = any(key in cap.writes for cap in caps for key in cap.available(activity))
            self._scope_note = "插件可操作" if writable else "插件仅可查询"
            if not writable and any(cap.writes for cap in caps):
                self._scope_note = "写入已暂停，仍可查询"
            self._scope_tip = "\n".join(f"{cap.provider} · {cap.state}" for cap in caps)
        if progress:
            self._scope_note = progress.split("。")[0]
            self._scope_tip = "\n".join(filter(None, (progress, self._scope_tip)))
        if getattr(frame.snapshot, "redactions", ()):
            self._scope_note = "已遮挡敏感区域" + (" · " + self._scope_note if self._scope_note else "")
            self._scope_tip = "\n".join(filter(None, ("敏感区域已在本机遮挡，仅共享其余内容。", self._scope_tip)))
        elif getattr(frame, "screen_mask", b""):
            self._scope_tip = "\n".join(filter(None, ("屏幕中的深灰区域已在本机遮挡。", self._scope_tip)))
        self.scope_status()
        pic = QPixmap()
        self._frame = None
        if frame.image and pic.loadFromData(base64.b64decode(frame.image)):
            self._frame = pic
            scale = self.devicePixelRatioF()
            pic = pic.scaled(
                round(self.thumbnail.width() * scale),
                round(self.thumbnail.height() * scale),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            pic.setDevicePixelRatio(scale)
            self.thumbnail.setPixmap(pic)
        else:
            self.thumbnail.setPixmap(icon("screen", "#2C7265").pixmap(27, 27))
        self._update_focus()

    def choose_pointer(self, action):
        """面板、协作栏和托盘共用一个菜单，即时应用并保存显示偏好。"""
        self.pointer_mode = action.data()
        self.show_pointer(self._cursor_position)
        self.pointer_changed.emit(self.pointer_mode)

    def show_pointer(self, point):
        """同时更新可见位置与按键状态，显示切换不会重发动作。"""
        self._cursor_position = point
        if point and self._cursor_label:
            self.thumbnail.point = point.preview
        mode = self.pointer_mode
        if mode == "desktop" and point and self._cursor_label and not self._waiting_frame:
            if not self.overlay.display(point):
                mode = "preview"
        else:
            self.overlay.clear()
        self.pointer_button.setText(" " + {"desktop": "桌面", "preview": "预览", "hidden": "隐藏"}[mode])
        self.pointer_button.setToolTip(
            "桌面显示暂不可用，已在预览显示" if mode != self.pointer_mode else "虚拟鼠标 · " + virtual_pointer.MODES[mode]
        )
        # 只读定位没有桌面交互目标，沿用原来的本机预览标记。
        marker = mode == "preview" or (mode == "desktop" and point is None)
        self.thumbnail.show_marker = self.detail.show_marker = marker
        self.thumbnail.update()
        self._update_focus()

    def virtual_cursor(self, position, label):
        self._cursor_label = label
        self.thumbnail.point = position if label else None
        self.show_pointer(self._cursor_position if label else None)
        self.progress_bar.setVisible(bool(label) or self._background)
        self.passive.setVisible(self._background and not label)
        self.pointer_button.setVisible(self._background)
        self.task_button.setVisible(self._background)
        message = label or ("后台协作中" if self._background else "")
        self.progress.setText(
            self.progress.fontMetrics().elidedText(
                message, Qt.ElideRight, 192 if self._background else 306
            )
        )
        self.progress.setToolTip(escape(message))
        self._update_focus()

    def _update_focus(self):
        # A miniature shows where the target is. Keep text in the actual target
        # readable by displaying a crop from the latest authorized frame only.
        frame = self._frame
        point = self.thumbnail.point if self.pointer_mode != "hidden" else None
        crop = None
        if frame is not None and point is not None and self.height() >= 470 and self.review.isHidden():
            x, y = point[0] * frame.width(), point[1] * frame.height()
            w, h = min(frame.width(), self.detail.width()), min(frame.height(), self.detail.height())
            left = max(0, min(round(x - w / 2), frame.width() - w))
            top = max(0, min(round(y - h / 2), frame.height() - h))
            crop = frame.copy(left, top, w, h)
        if crop is None or not _has_detail(crop):
            self.detail.hide()
            self.detail.clear()
            self.detail.point = None
            return
        self.detail.point = ((x - left) / w, (y - top) / h)
        self.detail.setPixmap(crop)
        self.detail.show()

    def eventFilter(self, watched, event):
        if watched is self.entry and event.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self.composer.setProperty("focus", event.type() == QEvent.FocusIn)
            self.composer.style().unpolish(self.composer)
            self.composer.style().polish(self.composer)
        return super().eventFilter(watched, event)

    def _update_tools(self):
        self.more.setVisible(self.scope.isHidden() and self.revise.isHidden())

    def sync_menu(self):
        for action, button in self.routes:
            action.setEnabled(button.isEnabled())

    def sync_entries(self):
        """首页按钮跟随真实入口的可用性，不在视图复制业务判断。"""
        for _, _, button, home in self.entries:
            home.setEnabled(button.isEnabled())

    def mic_state(self, on):
        """用于常规切换，也支持在会话切换时静默同步图标。"""
        if self.mic.property("recording") == on:
            return
        self.mic.setProperty("recording", on)
        self.mic.setIcon(icon("mic", "#146957" if on else "#465373"))
        self.mic.setText(" 关麦" if on else " 麦克风")
        self.mic.setAccessibleName("关闭麦克风" if on else "开启麦克风")

    def draft_changed(self):
        dirty = bool(self.entry.toPlainText().strip())
        self.revise.setVisible(dirty and self.go.objectName() == "stop")
        self._update_tools()
        if dirty and (self.live.isChecked() or self.native.isChecked() or self.deep.isChecked()):
            self.drafting.emit()

    def redirect(self):
        text = self.entry.toPlainText().strip()
        if text:
            self.submit.emit(text)

    def show_plan(self, plan, step):
        self.proposal.setPlainText(review_text(plan))
        self.proposal.ensurePolished()
        self.proposal.document().setTextWidth(324)
        needed = int(self.proposal.document().size().height()) + 5
        self.proposal.setFixedHeight(min(68 if self.height() >= 550 else 44, max(35, needed)))
        self.proposal.verticalScrollBar().setValue(0)
        self.step.setText(f"第 {step} 步")
        self.preview.hide()
        room = max(36, min(90, self.height() - (535 if not self.scope.isHidden() else 432)))
        pic = action_preview(plan, room, self.devicePixelRatioF())
        if pic:
            self.preview.setFixedHeight(room)
            self.preview.setPixmap(pic)
            self.preview.show()
        self.target.hide()
        self.partial.hide()
        self.composer.show()
        # On small work areas the confirmation takes the place of the chat.
        self.scroller.setVisible(self.height() >= (440 if not self.scope.isHidden() else 414))
        self.review.show()
        self._update_focus()

    def close_plan(self):
        self.review.hide()
        self.scroller.show()
        self.preview.clear()
        self.proposal.clear()
        self.composer.show()

    def busy(self, stop):
        role = "stop" if stop else "send"
        if self.go.objectName() == role and self.go.property("ready"):
            return
        self.revise.setVisible(stop and bool(self.entry.toPlainText().strip()))
        self._update_tools()
        self.go.setProperty("ready", True)
        self.go.setObjectName(role)
        self.go.setIcon(icon(role, "#FFFFFF"))
        self.go.setToolTip("停止" if stop else "发送")
        self.go.setAccessibleName(self.go.toolTip())
        self.go.style().unpolish(self.go)
        self.go.style().polish(self.go)

    def send(self):
        if self.go.objectName() == "stop":
            self.interrupt.emit()
        elif self.entry.isEnabled():
            self.submit.emit(self.entry.toPlainText().strip())

    def add(self, text, kind="bubble"):
        self.card.set_scene("chat")
        self.quick.hide()
        self.welcome.hide()
        self.scroll_lock = True
        row = QWidget()
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        flow = box(row)
        msg = Bubble(text, kind)
        if kind == "user":
            flow.addStretch()
        flow.addWidget(msg)
        if kind != "user":
            flow.addStretch()
        self.log.addWidget(row)
        self.messages.append(row)
        if len(self.messages) > 50:
            self.messages.pop(0).deleteLater()
        self.last = msg
        return msg

    def reset(self):
        self.card.set_scene("home")
        for w in self.messages:
            w.hide()
            w.deleteLater()
        self.messages.clear()
        self.last = None
        self.welcome.show()
        self.quick.show()
        self.entry.clear()

    def dock(self, pet):
        self.welcome.attach(pet)
        area = pet.screen().availableGeometry()
        size = self.panel_size(not self.scope.isHidden(), area)
        if size != self.size():
            self.setFixedSize(size)
            self._fit_intro()
        right = pet.geometry().right() - 15
        left = pet.x() - self.width() + 15
        x = left if left >= area.left() else right
        y = pet.y() + (pet.height() - self.height()) // 2
        self.move(fit(self, QPoint(x, y)))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() < 80:
            self.windowHandle().startSystemMove()

    def closeEvent(self, e):
        e.ignore()
        self.dismiss.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.dismiss.emit()
        else:
            super().keyPressEvent(e)
