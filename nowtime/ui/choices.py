"""限制普通下拉列表的尺寸，并为共享范围提供就地查找。"""

from html import escape

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QLineEdit,
    QListView,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
)

from nowtime.ui.glass import shadow
from nowtime.ui.style import box, btn, icon, label


class Choice(QComboBox):
    """使用可滚动的下拉列表，避免 Fusion 菜单按最长选项和全部行扩张。"""

    def __init__(self):
        super().__init__()
        self.chevron = icon("down")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMaxVisibleItems(7)
        self.setView(QListView())
        self.view().setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view().setTextElideMode(Qt.ElideMiddle)

    def initStyleOption(self, option):
        """只省略绘制出来的中间文字，保留真实选项、后缀和键盘导航。"""
        super().initStyleOption(option)
        field = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, self)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.ElideMiddle, field.width() - 4)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            self.chevron.paint(p, self.width() - 25, (self.height() - 16) // 2, 16, 16)


# Qt.UserRole 只存放原有的 (hwnd, title, pid, monitor)，分类与文本不参与授权。
KIND = Qt.UserRole + 1
CAPTION = Qt.UserRole + 2
ROW_HEIGHT = 36


def category(kind):
    """独立浏览器归在主窗口中，列表仍单独标识。"""
    return "窗口" if kind == "协作浏览器" else kind


class SourceRow(QStyledItemDelegate):
    """窗口标题占剩余宽度，类别与同名编号始终能看见。"""

    def __init__(self, view):
        super().__init__(view)
        self.icons = {
            kind: icon(glyph, color)
            for kind, glyph, color in (
                ("窗口", "window", "#4F65BD"),
                ("协作浏览器", "globe", "#267F89"),
                ("子窗口", "layers", "#6562BC"),
                ("弹窗", "popup", "#8863B1"),
                ("屏幕", "screen", "#297E87"),
                ("", "minus", "#647592"),
            )
        }

    def sizeHint(self, option, index):
        return QSize(1, ROW_HEIGHT)

    def paint(self, p, option, index):
        """直接绘制纯文本，避免把第三方窗口名当作格式或快捷键。"""
        kind = index.data(KIND) or ""
        title = index.data(CAPTION) or "清除选择"
        rect = option.rect.adjusted(0, 1, -3, -1)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipRect(rect)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E3EAFF" if option.state & QStyle.State_Selected else "#EFF3FE"))
            p.drawRoundedRect(rect, 9, 9)
        self.icons[kind].paint(p, rect.left() + 9, rect.top() + (rect.height() - 18) // 2, 18, 18)
        font = option.font
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor("#596B8E"))
        p.drawText(rect.adjusted(0, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter, kind)
        end = 20 + p.fontMetrics().horizontalAdvance(kind)
        text = rect.adjusted(36, 0, -end, 0)
        font.setPixelSize(14)
        p.setFont(font)
        p.setPen(QColor("#1B3058"))
        p.drawText(text, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideMiddle, text.width()))
        p.restore()


class SourcePopup(QFrame):
    """仅在弹层内筛选和高亮，点选或按回车后才把原始行交给共享对话框。"""

    def __init__(self, combo):
        super().__init__(combo, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.combo = combo
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoMouseReplay)
        surface = QFrame(objectName="choices")
        shadow(surface, blur=14, dy=2, strength=68)
        box(self, True, 0, (8, 6, 8, 10)).addWidget(surface)
        self.content = box(surface, True, 6, (9, 9, 9, 9))
        self.search = QLineEdit(objectName="lookup")
        self.search.setPlaceholderText("搜索标题或进程号")
        self.search.setAccessibleName("搜索标题或进程号")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("inspect"), QLineEdit.LeadingPosition)
        self.search.setFixedHeight(34)
        self.content.addWidget(self.search)
        self.tabs = QFrame()
        row = box(self.tabs, gap=2)
        self.group = QButtonGroup(self)
        for name in ("全部", "窗口", "子窗口", "弹窗", "屏幕"):
            button = btn(name, text=name, kind="category", check=True)
            button.setFixedHeight(28)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.group.addButton(button)
            row.addWidget(button, 1)
        self.content.addWidget(self.tabs)
        self.items = QListView(objectName="sourceList")
        self.items.setModel(combo.model())
        self.items.setAccessibleName(combo.accessibleName())
        self.items.setItemDelegate(SourceRow(self.items))
        self.items.setUniformItemSizes(True)
        self.items.setMouseTracking(True)
        self.items.setEditTriggers(QListView.NoEditTriggers)
        self.items.setCursor(Qt.PointingHandCursor)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.content.addWidget(self.items, 1)
        self.empty = label("", "sub")
        self.empty.setAlignment(Qt.AlignCenter)
        self.content.addWidget(self.empty, 1)
        for widget in (self.empty, self.items):
            widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.search.textChanged.connect(self.filter)
        self.search.installEventFilter(self)
        self.items.installEventFilter(self)
        self.group.buttonClicked.connect(self.switch_category)
        self.items.clicked.connect(self.choose)

    def switch_category(self):
        """点分类后可继续打字，或直接按方向键。"""
        self.filter()
        self.search.setFocus(Qt.PopupFocusReason)

    def open(self):
        """每次从当前选项开始，弹层宽度与输入框对齐，纵向选可用的一侧。"""
        kinds = {category(self.combo.itemData(i, KIND)) for i in range(1, self.combo.count())}
        for button in self.group.buttons():
            button.setVisible(button.text() == "全部" or button.text() in kinds)
        self.group.buttons()[0].setChecked(True)
        self.tabs.setVisible(len(kinds) > 1)
        self.ensurePolished()
        if self.search.text():
            self.search.clear()  # textChanged 会重算列表和弹层尺寸
        else:
            self.filter()
        self.show()
        self.search.setFocus(Qt.PopupFocusReason)

    def place(self, count):
        """按所在屏幕的逻辑坐标计算，短屏减少行数，余下的内容可以滚动。"""
        anchor = QRect(self.combo.mapToGlobal(QPoint()), self.combo.size())
        screen = QApplication.screenAt(anchor.center()) or self.combo.screen()
        area = screen.availableGeometry()
        width = min(self.combo.width(), 448, area.width())
        # 列表区不设最小高度，由布局计算其余控件、边距和描边，避免末行被截断。
        header = self.layout().minimumSize().height()
        desired = header + max(1, min(6, count)) * ROW_HEIGHT
        below = area.bottom() - anchor.bottom()
        above = anchor.top() - area.top()
        if not self.isVisible():
            self.down = below >= desired or below >= above
        elif not self.down:
            # 向上展开时保持搜索框原位，筛选过程中不跳到控件另一侧。
            return
        room = below if self.down else above
        rows = max(1, (room - header) // ROW_HEIGHT)
        height = min(desired, header + rows * ROW_HEIGHT, area.height())
        x = min(max(area.left(), anchor.left()), area.right() + 1 - width)
        y = anchor.bottom() + 1 if self.down else anchor.top() - height
        y = min(max(area.top(), y), area.bottom() + 1 - height)
        self.setFixedSize(width, height)
        self.move(x, y)

    def filter(self):
        """筛选原始行，不复制授权对象。未匹配时不能用回车提交隐藏项。"""
        query = self.search.text().strip().casefold()
        group = self.group.checkedButton().text()
        visible = []
        for row in range(self.combo.count()):
            match = group == "全部" or category(self.combo.itemData(row, KIND)) == group
            if row == 0:
                match = match and not query and self.combo.allow_empty()
            elif query:
                pid = self.combo.itemData(row)[2]
                match = match and query in f"{self.combo.itemText(row)} {pid or ''}".casefold()
            self.items.setRowHidden(row, not match)
            if match:
                visible.append(row)
        current = self.combo.currentIndex()
        row = current if current in visible else (visible[0] if visible else -1)
        index = self.combo.model().index(row, 0)
        self.items.setCurrentIndex(index)
        self.items.setVisible(bool(visible))
        self.empty.setText("没有匹配的结果" if query else "暂无可选窗口，请刷新")
        self.empty.setVisible(not visible)
        # 分类条和空结果提示可能刚切换，先把新的布局高度传到外层。
        self.content.activate()
        self.place(len(visible))
        self.items.scrollTo(index)

    def choose(self, index):
        """只提交仍可见的目标。"""
        if self.isVisible() and index.isValid() and not self.items.isRowHidden(index.row()):
            self.combo.hidePopup()
            self.combo.setCurrentIndex(index.row())

    def hideEvent(self, event):
        """点到弹层外部关闭时也要复位组合框的按下状态。"""
        super().hideEvent(event)
        QComboBox.hidePopup(self.combo)

    def eventFilter(self, watched, event):
        """焦点可留在输入框，方向键浏览，Esc 只收起弹层。"""
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self.choose(self.items.currentIndex())
                return True
            if key == Qt.Key_Escape:
                self.combo.hidePopup()
                return True
            if watched is self.search and key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp):
                QApplication.sendEvent(self.items, event)
                return True
        return super().eventFilter(watched, event)


class SourceChoice(Choice):
    """各共享入口及协作窗口共用选择器。"""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("共享范围")
        self.popup = None
        self.setMinimumWidth(180)
        self.setMinimumContentsLength(12)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.currentIndexChanged.connect(self.hint)

    def add_source(self, text, data, kind, caption, detail):
        """展示信息与原有窗口身份分开，完整标题与位置留在悬停提示中。"""
        self.addItem(text, data)
        row = self.count() - 1
        self.setItemData(row, kind, KIND)
        self.setItemData(row, caption, CAPTION)
        self.setItemData(row, detail, Qt.ToolTipRole)

    def hint(self):
        self.setToolTip(self.currentData(Qt.ToolTipRole) or escape(self.currentText()))

    def allow_empty(self):
        """保留关闭画面和移除协作窗口的入口，跳过未选择时的提示语。"""
        return self.currentIndex() > 0 or bool(self.itemData(0, CAPTION))

    def clear(self):
        """刷新或异步打开协作浏览器时，不允许继续提交旧行。"""
        self.hidePopup()
        super().clear()

    def showPopup(self):
        if self.popup is None:
            self.popup = SourcePopup(self)
        self.popup.open()

    def hidePopup(self):
        if self.popup is not None and self.popup.isVisible():
            self.popup.hide()
        else:
            super().hidePopup()

    def hideEvent(self, event):
        """所属授权窗口关闭时同时收起独立弹层。"""
        self.hidePopup()
        super().hideEvent(event)

    def wheelEvent(self, event):
        """滚动对话框时不能顺带切换授权范围。"""
        event.ignore()
