import base64
from html import escape
from weakref import ref

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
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
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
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
from nowtime.paths import ROOT
from nowtime.ui.style import box, btn, icon, label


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
        layout = box(self, True, 3, (18, 16, 0, 17))
        self.title = label("", "hero")
        self.title.ensurePolished()
        self.rename(name)
        layout.addWidget(self.title)
        self.subtitle = label("边聊边看屏幕，随时可以插话", "light")
        layout.addWidget(self.subtitle)
        layout.addStretch()
        self.call = btn("本机听写、文字回复，支持切换到 DeepSeek 语音", "deep", " 实时双工", "deep")
        self.call.setIcon(icon("deep", "#382F51"))
        self.call.setFixedHeight(37)
        layout.addWidget(self.call, 0, Qt.AlignLeft)

    def rename(self, name):
        short = self.title.fontMetrics().elidedText("你好，我是" + name, Qt.ElideRight, 195)
        self.title.setText(short)
        self.title.setToolTip(escape(name))
        self.schedule()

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

    @staticmethod
    def _star(p, x, y, radius):
        star = QPainterPath()
        star.moveTo(x, y - radius)
        for a, b in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            star.quadTo(x, y, x + a * radius, y + b * radius)
        p.drawPath(star)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 17, 17)
        p.setClipPath(clip)
        bg = QLinearGradient(0, 20, w, h)
        bg.setColorAt(0, QColor("#263059"))
        bg.setColorAt(0.52, QColor("#404878"))
        bg.setColorAt(1, QColor("#8885C9"))
        p.fillRect(self.rect(), bg)
        center = QPointF(w - 76, 76)
        glow = QRadialGradient(center, 114)
        glow.setColorAt(0, QColor(255, 204, 139, 150))
        glow.setColorAt(1, QColor(251, 198, 215, 0))
        p.fillRect(self.rect(), glow)
        p.save()
        p.translate(center)
        p.rotate(-29)
        p.setPen(QPen(QColor(255, 227, 177, 112), 0.85))
        for rx, ry in ((112, 40), (127, 98), (89, 89), (95, 95)):
            p.drawEllipse(QPointF(), rx, ry)
        p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFDD94"))
        for x, y, r in [
            (145, 30, 6),
            (171, 105, 3),
            (144, 120, 2),
            (19, 39, 3),
            (25, 103, 5),
            (115, 78, 2),
            (39, 14, 2),
        ]:
            self._star(p, w - x, y, r)
        if self._portrait.isNull():
            self._star(p, w - 76, 76, 44)
        else:
            # Keep the entire silhouette of unfamiliar models. Wuna's upper
            # body and sun halo have a known layout in the default viewport.
            raw = self._portrait
            size = 222 if self._model == DEFAULT_MODEL else h
            width = size * raw.width() / raw.height()
            p.drawPixmap(QRectF(center.x() - width / 2, 0, width, size), raw, QRectF(raw.rect()))
        p.end()


def shortcut(title, purpose, glyph, ink, paper):
    action = btn(title + " · " + purpose, kind="tile")
    action.setFixedHeight(55)
    action.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    row = box(action, False, 10, (9, 0, 9, 0))
    symbol = QLabel()
    symbol.setFixedSize(35, 35)
    symbol.setAlignment(Qt.AlignCenter)
    symbol.setStyleSheet(f"background:{paper};border-radius:11px;")
    symbol.setPixmap(icon(glyph, ink).pixmap(21, 21))
    row.addWidget(symbol)
    heading = box(vertical=True, gap=1)
    heading.addStretch()
    heading.addWidget(label(title, "option"))
    heading.addWidget(label(purpose, "purpose"))
    heading.addStretch()
    row.addLayout(heading, 1)
    arrow = QLabel()
    arrow.setPixmap(icon("right", "#8792AF").pixmap(16, 16))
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
            309, max(46, max((fm.horizontalAdvance(t) for t in text.splitlines()), default=0) + 34)
        )
        self.setFixedWidth(width)
        self.setPlainText(text)
        # Account for stylesheet padding even when the layout is still pending.
        self.document().setTextWidth(width - 29)
        self.setFixedHeight(int(self.document().size().height() + 23))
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
    dismiss = Signal()
    submit = Signal(str)
    interrupt = Signal()
    drafting = Signal()
    pointer_changed = Signal(str)

    def __init__(self, cfg):
        super().__init__()
        self.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setWindowTitle("NowTime · 对话")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(424, min(572, self.screen_height()))
        body = box(self, True, 0, (16, 16, 16, 16))
        card = QFrame(objectName="card")
        body.addWidget(card)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(22, 36, 87, 58))
        card.setGraphicsEffect(shadow)
        main = self.content = box(card, True, 10, (15, 14, 15, 14))
        header = box(gap=3)
        logo = QLabel()
        logo.setPixmap(QIcon(str(ROOT / "assets/sun.svg")).pixmap(39, 39))
        header.addWidget(logo)
        header.addSpacing(7)
        heading = box(vertical=True, gap=0)
        self.title = label("NowTime", "name")
        self.status = label("", "status")
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        heading.addWidget(self.title)
        state = box(gap=5)
        dot = QLabel(objectName="dot")
        dot.setFixedSize(6, 6)
        state.addWidget(dot)
        state.addWidget(self.status, 1)
        heading.addLayout(state)
        header.addLayout(heading, 1)
        self.fresh = btn("新对话，清空本次聊天", "clear")
        self.settings = btn("模型与偏好", "sliders")
        self.collapse = btn("收起对话", "minus")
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
        self.log = box(inner, True, 10, (0, 1, 0, 1))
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
        self.duplex = self.welcome.call
        self.quick = QFrame(objectName="shortcuts")
        actions = box(self.quick, True, 0, (4, 4, 4, 4))
        self.cooperate = shortcut(
            "实时协作", "一起看屏幕，或让桌宠在后台操作", "live", "#007970", "#DFF5F1"
        )
        self.connect_model = shortcut(
            "原生音视频", "与支持实时画面和语音的模型通话", "native", "#7247B7", "#F1EAFE"
        )
        self.control = shortcut(
            "单次操作", "选择窗口或屏幕，确认后执行", "pointer", "#3B55BE", "#E7EDFF"
        )
        for i, action in enumerate((self.cooperate, self.connect_model, self.control)):
            if i:
                line = QFrame(objectName="divider")
                line.setFixedHeight(1)
                divider = box(margins=(55, 0, 9, 0))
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
        edit = box(self.composer, True, 2, (9, 7, 9, 8))
        self.entry = Entry(objectName="entry")
        self.entry.setFixedHeight(48)
        self.entry.installEventFilter(self)
        self.entry.setPlaceholderText("输入消息…")
        self.entry.setTabChangesFocus(True)
        self.entry.setAccessibleName("消息，回车发送，Shift 加回车换行")
        self.entry.submit.connect(self.redirect)
        edit.addWidget(self.entry)
        bar = box(gap=2)
        self.talk = self.mic = btn("双向语音，点击开启麦克风", "mic", "  和我说话", "mic", check=True)
        self.mic.toggled.connect(self.mic_state)
        self.sound = btn("朗读回复", "sound", " 朗读", "tool", check=True)
        self.sound.setChecked(cfg.read_aloud)
        self.screen = btn("选择窗口或屏幕进行单次操作", "screen")
        self.live = btn("实时协作 · 选择共享范围", "live", check=True)
        self.native = btn("连接原生音视频模型", "native", check=True)
        self.deep = btn("实时双工 · 本地听写和文字回复", "deep", check=True)
        self.more = btn("更多协作方式", "tools", " 更多", "tool")
        menu = QMenu(self.more)
        self.more.setMenu(menu)
        self.routes = []
        for caption, glyph, button in (
            ("实时双工", "deep", self.deep),
            ("实时协作", "live", self.live),
            ("原生音视频", "native", self.native),
            ("单次操作", "pointer", self.screen),
        ):
            button.setParent(self)
            button.hide()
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
        self.go.setFixedSize(38, 36)
        self.go.clicked.connect(self.send)
        for w in (self.mic, self.sound, self.more):
            bar.addWidget(w)
        bar.addStretch()
        bar.addWidget(self.revise)
        bar.addWidget(self.go)
        edit.addLayout(bar)
        main.addWidget(self.composer)
        self.busy(False)
        self.messages = []
        self.control.clicked.connect(self.screen.click)
        self.cooperate.clicked.connect(self.live.click)
        self.connect_model.clicked.connect(self.native.click)
        self.duplex.clicked.connect(self.deep.click)
        self.sound.toggled.connect(self.update_sound)
        self.update_sound(cfg.read_aloud)
        self.last = None
        self._fit_intro()

    def _fit_intro(self):
        height = self.height()
        compact = height < 563
        small = height < 509
        tight = height < 470
        self.content.setSpacing(6 if tight else 10)
        self.content.setContentsMargins(15, 8 if tight else 14, 15, 8 if tight else 14)
        self.entry.setFixedHeight(34 if tight else 48)
        self.thumbnail.setFixedSize(73, 34 if tight else 46)
        self.scope.layout().setContentsMargins(11, 5 if tight else 9, 10, 5 if tight else 9)
        self.review.layout().setContentsMargins(12, 4 if tight else 10, 12, 4 if tight else 10)
        self.review.layout().setSpacing(3 if tight else 7)
        self.welcome.setFixedHeight(95 if small else 116 if compact else 140)
        self.welcome.subtitle.setVisible(not small)
        self.welcome.layout().setContentsMargins(18, 9 if compact else 16, 0, 9 if compact else 17)
        for tile in (self.cooperate, self.connect_model, self.control):
            tile.setFixedHeight(41 if small else 46 if compact else 55)

    def preview_text(self, value):
        # Ephemeral, plain text only. Never insert drafts into the conversation log.
        text = " ".join(value.split())
        self.draft.setText("预览  " + text[:42] + ("…" if len(text) > 42 else "") if text else "")
        self.draft.setVisible(bool(text))

    def set_live(self, active):
        self.preview_text("")
        self.live.setChecked(active)
        self.scope.setVisible(active)
        self.reject.setToolTip("取消本轮，保留实时协作" if active else "拒绝并结束任务")
        self.thumbnail.clear()
        self._frame = None
        self.thumbnail.show()
        self._background = False
        self._waiting_frame = False
        self.virtual_cursor(None, "")
        self.scope_title.clear()
        self.scope_title.setToolTip("")
        self.scope_text.clear()
        self.scope_text.setToolTip("")
        maxh = self.screen_height()
        self.setFixedSize(424, min(650 if active else 572, maxh))
        self._fit_intro()
        self._update_tools()

    def screen_height(self):
        return (
            self.windowHandle().screen() if self.windowHandle() else QApplication.primaryScreen()
        ).availableGeometry().height() - 12

    def wait_for_frame(self):
        """缺帧期间清除已经失效的图像，保留会话和用户停止入口。"""
        self._waiting_frame = True
        self.overlay.clear()
        self.thumbnail.clear()
        self._frame = None
        self._update_focus()
        self.scope_text.setText("画面暂时中断，正在恢复…")
        self.scope_text.setToolTip("等待所选显示器的新画面，已发出的操作不会自动重试。")

    def show_frame(self, frame, mode, count, monitored):
        recovered = self._waiting_frame
        self._waiting_frame = False
        self.scope_text.setToolTip("")
        prefix = f"{mode}  ·  "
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
        elif recovered:
            self.show_pointer(self._cursor_position)
        idle = "按需读取窗口文字" if "文字" in mode else "按需分析画面"
        self.scope_text.setText(f"已主动提醒 {count} 次" if monitored else idle)
        if frame.snapshot and frame.snapshot.capabilities:
            caps = frame.snapshot.capabilities
            activity = frame.snapshot.activity
            writable = any(key in cap.writes for cap in caps for key in cap.available(activity))
            self.scope_text.setText("、".join(cap.provider for cap in caps) +
                                    (" · 插件可操作" if writable else " · 插件可查询"))
            self.scope_text.setToolTip(escape("\n".join(cap.state for cap in caps)))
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

    def mic_state(self, on):
        self.mic.setIcon(icon("mic", "#146957" if on else "#465373"))
        self.mic.setText("  结束语音" if on else "  和我说话")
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

    def update_sound(self, enabled):
        self.sound.setIcon(icon("sound" if enabled else "mute"))
        self.sound.setToolTip("关闭朗读" if enabled else "开启朗读")

    def show_plan(self, plan, step):
        self.proposal.setPlainText(plan.summary)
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
        self.scroller.setVisible(self.height() >= (484 if not self.scope.isHidden() else 414))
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
        height = min(650 if not self.scope.isHidden() else 572, area.height() - 12)
        if height != self.height():
            self.setFixedHeight(height)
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
