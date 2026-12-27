"""资料学习和修订。所有字段为纯文本，导入与持久化分开。"""

from dataclasses import replace

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QFileDialog, QMessageBox

from nowtime.application.skills import references
from nowtime.core.observation import DesktopError
from nowtime.ui.choices import Choice
from nowtime.ui.dialogs import Dialog
from nowtime.ui.style import btn, box, label


class ReferenceDialog(Dialog):
    """来源、软件、版本与用户修改在同一份提纲中维护。"""

    def __init__(self, owner):
        super().__init__(owner.panel, "资料学习")
        self.owner = owner
        self.selected = None
        self.form = {}
        tools = box()
        self.query = QLineEdit()
        self.query.setPlaceholderText("查标题、软件、分类或步骤")
        tools.addWidget(self.query,1)
        self.importer = btn("选择本地资料", text="导入", kind="flat")
        tools.addWidget(self.importer)
        self.main.addLayout(tools)
        self.entries = Choice()
        self.main.addWidget(self.entries)
        info = box()
        self.summary = label("", "small", True)
        info.addWidget(self.summary, 1)
        self.forget = btn("忘记选中资料", text="删除当前资料", kind="flat")
        info.addWidget(self.forget)
        self.main.addLayout(info)
        captions = {"name": "标题", "software": "软件", "version": "版本", "category": "分类",
                    "purpose": "前提", "steps": "步骤", "check": "核验", "limits": "限制"}
        for field, desc, height in (
                ("name", "标题", 0), ("category", "如几何、材质", 0),
                ("software", "如 Blender", 0), ("version", "如 5.2，可留空", 0),
                ("purpose", "目的与前提", 60), ("steps", "操作步骤", 96),
                ("check", "如何核实结果", 60), ("limits", "不适用情况与失败处理", 60)):
            if field not in ("version", "category"):
                row = box()
                self.main.addLayout(row)
            caption = label(captions[field], "sub")
            caption.setFixedWidth(32)
            row.addWidget(caption)
            control = QPlainTextEdit() if height else QLineEdit()
            control.setPlaceholderText(desc)
            control.setAccessibleName(desc)
            if height:
                control.setObjectName("reference")
                control.setFixedHeight(height)
                control.setTabChangesFocus(True)
            else:
                control.setMaxLength(references.SIZES[field])
            row.addWidget(control, 1)
            self.form[field] = control
        self.footer("保存资料",label("仅供本机查阅，不会执行。请删去私人内容，只保存已核对的提纲。","hint",True))
        self.importer.clicked.connect(self.browse)
        self.query.textChanged.connect(self.populate)
        self.entries.currentIndexChanged.connect(self.select)
        self.forget.clicked.connect(self.remove)
        self.populate()

    def populate(self):
        """展示符合条件的提纲，无匹配时仍允许手动新建。"""
        self.items = references.find(self.owner.cfg, self.query.text())
        with QSignalBlocker(self.entries):
            self.entries.clear()
            self.entries.addItem("新建参考资料")
            self.entries.addItems([f"{item.software} {item.version} · {item.name}" for item in self.items])
            if self.query.text() and self.items:
                self.entries.setCurrentIndex(1)
        self.select()

    def select(self):
        """准确绑定要替换的资料和修订号。"""
        i = self.entries.currentIndex()
        self.selected = self.items[i-1] if i>0 else None
        self.fill(self.selected or references.Reference())

    def fill(self, item):
        """资料原文不会作为富文本、网页或工具呈现。"""
        self.draft = item
        self.summary.setText(f"{item.source} · 第 {item.revision} 版 · 仅作参考")
        self.forget.setEnabled(bool(self.selected))
        self.ok.setText("更新资料" if self.selected else "保存资料")
        for k, field in self.form.items():
            if isinstance(field,QLineEdit):
                field.setText(getattr(item,k))
            else:
                field.setPlainText(getattr(item,k))
        self.note("",False)

    def browse(self):
        """只导入用户主动选择的文件。未保存时关闭窗口即可放弃。"""
        filename,_ = QFileDialog.getOpenFileName(self,"选择资料","","参考资料 (*.md *.txt *.docx *.srt *.vtt *.obj)",
                                                options=QFileDialog.DontUseNativeDialog)
        if not filename:
            return
        try:
            item, omitted = references.load(filename)
            self.entries.setCurrentIndex(0)
            self.selected = None
            self.fill(item)
            self.note("部分内容因长度或格式限制已省略，请核对后保存。" if omitted else "已提取草案，尚未保存。", omitted)
        except DesktopError as exc:
            self.note(str(exc))

    def remove(self):
        """仅删除当前用户点选的提纲，不修改源文件。"""
        if self.selected and QMessageBox.question(self,"删除资料","从本机删除当前资料？") == QMessageBox.Yes:
            try:
                references.change(self.owner, self.selected, None)
                self.populate()
            except DesktopError as exc:
                self.note(str(exc))

    def accept(self):
        """只将当前表单的已审阅内容交给本机资料库。"""
        values = {k:(field.text() if isinstance(field,QLineEdit) else field.toPlainText()).strip()
                  for k,field in self.form.items()}
        try:
            references.change(self.owner,self.selected,replace(self.draft,**values))
            super().accept()
        except DesktopError as exc:
            self.note(str(exc))
