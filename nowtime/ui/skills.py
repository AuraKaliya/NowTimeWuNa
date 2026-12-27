"""审阅、维护和运行专业技能。操作对象只在当前会话重绑，草案默认不保存。"""

from dataclasses import replace

from PySide6.QtWidgets import QLineEdit, QMessageBox
from PySide6.QtCore import QSignalBlocker

from nowtime.application.skills import controls, library, references, review, run
from nowtime.core.observation import DesktopError
from nowtime.ui.choices import Choice
from nowtime.ui.dialogs import Dialog, Disclosure
from nowtime.ui.style import box, btn, label


class SkillDialog(Dialog):
    """浏览时不执行，预演时只读，明确运行才交给会话调度。"""

    def __init__(self, owner, suggested=None):
        super().__init__(owner.panel, "专业技能库")
        self.owner, self.session = owner, owner.session
        self.selected = self.draft = self.ready = self.original = None
        self.suggested = suggested
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索技能名称、软件或操作")
        self.main.addWidget(self.query)
        self.listing = Choice()
        self.main.addWidget(self.listing)
        self.name = QLineEdit()
        self.name.setPlaceholderText("给这组步骤取个名称")
        self.name.setMaxLength(40)
        self.main.addWidget(self.name)
        self.details = label("", "hint", True)
        self.main.addWidget(self.details)
        self.step = Choice()
        self.main.addWidget(self.step)
        row = box()
        self.parameters = QLineEdit()
        self.parameters.setPlaceholderText("本次修改，如高度 8 厘米")
        self.parameters.setMaxLength(100)
        row.addWidget(self.parameters, 1)
        self.revise = btn("更新当前草案，暂不保存", text="改参数", kind="flat")
        row.addWidget(self.revise)
        self.main.addLayout(row)
        self.more = Disclosure(self, "更换目标、组合步骤与查阅资料")
        self.main.addWidget(self.more)
        self.record = Disclosure(self, "运行复盘与版本回退")
        self.main.addWidget(self.record)
        self.summary = label("", "hint", True)
        self.record.items.addWidget(self.summary)
        history = box()
        self.old = Choice()
        self.reopen = btn("将选定的旧版载入草案，确认更新后才替换", text="载入旧版", kind="flat")
        history.addWidget(self.old, 1)
        history.addWidget(self.reopen)
        self.record.items.addLayout(history)
        self.past = label("", "hint", True)
        self.record.items.addWidget(self.past)
        self.old.currentIndexChanged.connect(self.preview_version)
        self.reopen.clicked.connect(self.restore_version)
        self.target = QLineEdit()
        self.target.setPlaceholderText("当前窗口中同类控件的完整名称")
        self.target.setMaxLength(60)
        self.rebind = btn("在本次草案中更换选中步骤的目标", text="换目标", kind="flat")
        self.tail = Choice()
        self.append = btn("按顺序追加所选技能的全部步骤", text="追加", kind="flat")
        for field, button in ((self.target, self.rebind), (self.tail, self.append)):
            line = box()
            line.addWidget(field, 1)
            line.addWidget(button)
            self.more.items.addLayout(line)
        self.shelf = Choice()
        self.material = label("", "hint", True)
        self.more.items.addWidget(self.shelf)
        self.more.items.addWidget(self.material)
        self.target.textChanged.connect(self.invalidate)
        self.rebind.clicked.connect(self.retarget)
        self.append.clicked.connect(self.combine)
        self.shelf.currentIndexChanged.connect(self.read_note)
        tools = box()
        self.main.addLayout(tools)
        self.create = btn("保存成新技能", text="另存", kind="flat")
        self.update = btn("明确替换选中的技能", text="更新", kind="flat")
        self.forget = btn("删除选中的本地技能", text="删除", kind="flat")
        self.rehearse = btn("只核对当前条件，不执行", text="预演", kind="flat")
        for button in (self.create, self.update, self.forget, self.rehearse):
            tools.addWidget(button)
        self.main.addWidget(label("本机保留最近五个旧版和有限运行统计。新增物体位于当前 3D 游标处，可能重叠。", "hint", True))
        self.footer("运行本次")
        self.query.textChanged.connect(self.populate)
        self.listing.currentIndexChanged.connect(self.select)
        self.parameters.textChanged.connect(self.invalidate)
        self.name.textChanged.connect(self.invalidate)
        self.create.clicked.connect(lambda: self.store(False))
        self.update.clicked.connect(lambda: self.store(True))
        self.forget.clicked.connect(self.remove)
        self.rehearse.clicked.connect(self.check)
        self.revise.clicked.connect(self.adjust)
        self.populate()

    def populate(self):
        """把最近成功步骤和持久化技能区别展示。"""
        options = []
        if not self.query.text():
            if self.suggested:
                old, new, _ = self.suggested
                options.append(("本次建议 · " + old.name, None, new))
            recent = self.session.skill_history.steps
            for count in range(1, len(recent)+1):
                item = library.Skill("", recent[-count:])
                options.append((f"最近核实的 {count} 步 · {item.provider}", None, item))
            for i, step in enumerate(self.session.routines, 1):
                options.append((f"常用流程 {i} · {step.describe()}", None, library.Skill("", (step,))))
        for item in library.search(self.owner.cfg, self.query.text()):
            options.append((f"{item.name} · {item.provider} · 第 {item.revision} 版", item, item))
        self.options = options
        with QSignalBlocker(self.listing):
            self.listing.clear()
            self.listing.addItems([v[0] for v in options])
        self.select()

    def select(self):
        """切换项目时丢弃尚未确认的旧参数。"""
        i = self.listing.currentIndex()
        self.selected, self.draft = self.options[i][1:] if i >= 0 else (None, None)
        self.name.setText(self.draft.name if self.draft else "")
        self.present()

    def present(self):
        """按当前草案刷新可调步骤、同源技能及独立的参考资料。"""
        self.step.clear()
        self.parameters.clear()
        self.target.clear()
        self.tail.clear()
        self.shelf.clear()
        self.material.clear()
        self.more.setVisible(bool(self.draft))
        self.record.setVisible(bool(self.selected))
        self.old.clear()
        self.past.clear()
        focus = None
        if self.selected:
            summary = review.summary(self.owner.cfg, self.selected)
            versions = tuple(library.versions(self.owner.cfg, self.selected))
            focus, prior = review.compare(self.owner.cfg, self.selected, versions)
            if self.draft != self.selected:
                focus = None
            self.old.addItem("选择需要比较的旧版本")
            for item in versions:
                self.old.addItem(f"第 {item.revision} 版 · {item.name}", item)
            if prior:
                summary += f"第 {prior.revision} 版上次已核实，可比较步骤。"
                if focus is not None:
                    self.old.setCurrentIndex(versions.index(prior) + 1)
            self.summary.setText(summary)
            self.old.setVisible(self.old.count() > 1)
            self.reopen.setVisible(self.old.count() > 1)
            self.reopen.setEnabled(self.old.currentIndex() > 0)
        self.target.setVisible(bool(self.draft and self.draft.generic))
        self.rebind.setVisible(bool(self.draft and self.draft.generic))
        self.tail.addItem("选择要追加的已保存技能")
        self.shelf.addItem("查看适用资料 · 仅供查阅")
        if self.draft:
            self.parameters.setPlaceholderText("本次使用的控件数值" if self.draft.generic else "本次修改，如高度 8 厘米")
            for j, item in enumerate(self.draft.steps):
                if item.values or self.draft.generic:
                    self.step.addItem(f"第 {j+1} 步 · {item.describe()}", j)
            if focus is not None and self.step.findData(focus) >= 0:
                self.step.setCurrentIndex(self.step.findData(focus))
            for saved in library.search(self.owner.cfg, provider=self.draft.provider):
                try:
                    library.combine(self.draft, saved)
                except DesktopError:
                    continue
                self.tail.addItem(f"{saved.name} · {len(saved.steps)} 步", saved)
            for note in references.find(self.owner.cfg, "", self._software()):
                self.shelf.addItem(note.name, note)
        for field in (self.parameters, self.revise):
            field.setVisible(bool(self.draft and any(step.values for step in self.draft.steps)))
        self.step.setVisible(self.step.count() > 0)
        self.tail.setEnabled(self.tail.count() > 1)
        self.shelf.setEnabled(self.shelf.count() > 1)
        self.append.setEnabled(self.tail.count() > 1)
        self.forget.setEnabled(bool(self.selected))
        self.create.setEnabled(bool(self.draft))
        self.rehearse.setEnabled(bool(self.draft))
        self.invalidate()

    def preview_version(self):
        """同一处比较旧版步骤和当时的实际运行结果。"""
        item = self.old.currentData()
        self.reopen.setEnabled(bool(item))
        self.past.setText(review.summary(self.owner.cfg, item) + "\n" + item.description() if item else "")

    def restore_version(self):
        """用户仍能取消、另存或明确更新；旧授权不会恢复。"""
        try:
            self.ensure_applied()
            earlier = self.old.currentData()
            self.draft = library.rollback(self.owner.cfg, self.selected, earlier)
            self.name.setText(self.selected.name)
            self.present()
            self.note(f"已载入第 {earlier.revision} 版。点「更新」确认后才保存为新版本。", False)
        except DesktopError as exc:
            self.note(str(exc))

    def _software(self):
        """资料按模板适用版本筛选，查阅本身无需额外授权。"""
        from types import SimpleNamespace
        return SimpleNamespace(provider=self.draft.provider, version=self.draft.steps[0].version)

    def read_note(self):
        """查看资料不改草案及其参数。"""
        note = self.shelf.currentData()
        self.material.setText(note.text() if note else "")

    def combine(self):
        """将兼容技能追加成独立草案，不静默替换原版。"""
        try:
            self.ensure_applied()
            self.draft = library.combine(self.draft, self.tail.currentData())
            self.selected = None
            self.name.setText(self.draft.name)
            self.present()
            self.note("已按顺序追加。请核对全部目标，命名后可另存。", False)
        except DesktopError as exc:
            self.note(str(exc))

    def retarget(self):
        """只根据用户亲自输入的当前完整名称换绑同类控件。"""
        try:
            self.active()
            if self.parameters.text().strip():
                raise DesktopError("请先应用或清空本次参数。")
            self.draft = self.draft.retarget(run.current(self.owner), self.step.currentData(), self.target.text().strip())
            self.present()
        except DesktopError as exc:
            self.note(str(exc))

    def invalidate(self):
        """任一编辑都要求新的只读核对。"""
        self.ready = None
        self.ok.setEnabled(False)
        if self.draft:
            text = f"本次方案 · {self.draft.origin}\n" + self.draft.description()
            if self.suggested and self.listing.currentIndex() == 0 and not self.query.text():
                old, _, words = self.suggested
                differences = [f"原第 {i} 步 · {before.describe()}"
                               for i, (before, after) in enumerate(zip(old.steps, self.draft.steps), 1)
                               if before != after]
                text = "\n".join(["本次要求 · " + words, *differences, text])
            self.details.setText(text)
        else:
            self.details.setText("尚无匹配项。完成一次专业操作后，从这里选择最近核实的步骤。")
        self.update.setEnabled(bool(self.replacement()))
        self.note("", False)

    def replacement(self):
        """允许选中旧技能后编辑，也可把新示范与同名旧技能比较后替换。"""
        if self.selected or not self.draft:
            return self.selected
        return next((v for v in library.entries(self.owner.cfg)
                     if v.name == self.name.text().strip() and v.provider == self.draft.provider), None)

    def active(self):
        """模态窗口期间发生共享结束或切换，不可保存和派发。"""
        if self.owner.session is not self.session or self.session.closed.is_set():
            raise DesktopError("共享范围已改变，请重新打开技能库。")
        if not self.draft:
            raise DesktopError("请先选择一项技能。")

    def adjust(self):
        """修改仅保留在当前草案，单位由软件适配器换算。"""
        try:
            self.active()
            if self.target.text().strip() or not self.parameters.text().strip():
                raise DesktopError("请先核对目标，再填写本次参数。")
            self.draft = self.draft.adjust(run.current(self.owner), self.parameters.text(), self.step.currentData())
            self.draft = replace(self.draft, origin="编辑")
            self.present()
        except DesktopError as exc:
            self.note(str(exc))

    def ensure_applied(self):
        """编辑框里还有未应用的改动时不能保存或运行旧数值。"""
        self.active()
        if self.target.text().strip():
            raise DesktopError("请先点「换目标」或清空未应用的名称。")
        if self.parameters.text().strip():
            raise DesktopError("先点「改参数」查看新数值，或清空未应用的输入。")

    def store(self, overwrite):
        """创建与修订分离，用户确认后才替换原版本。"""
        try:
            self.ensure_applied()
            old = self.replacement() if overwrite else None
            if overwrite and (not old or QMessageBox.question(self, "更新技能",
                    f"用当前草案替换「{old.name}」第 {old.revision} 版？\n原步骤\n{old.description()}\n新步骤\n{self.draft.description()}") != QMessageBox.Yes):
                return
            self.active()
            item = library.change(self.owner, old, replace(self.draft, name=self.name.text().strip()))
            self.query.clear()
            self.populate()
            self.listing.setCurrentIndex(next(i for i, row in enumerate(self.options) if row[1] == item))
            self.note(f"已保存第 {item.revision} 版。", False)
        except DesktopError as exc:
            self.note(str(exc))

    def remove(self):
        """删除一项，不改动已有常用流程和其它技能。"""
        item = self.selected
        if not item or QMessageBox.question(self, "删除技能", f"从本机删除「{item.name}」及其所有旧版和复盘？") != QMessageBox.Yes:
            return
        try:
            self.active()
            library.change(self.owner, item, None)
            self.suggested = None
            self.populate()
        except DesktopError as exc:
            self.note(str(exc))

    def check(self):
        """只核实工具可用性，真正执行时再检查现场。"""
        try:
            self.ensure_applied()
            self.original = self.draft.match(run.current(self.owner))
            self.ready = self.draft
            self.ok.setEnabled(True)
            self.note("预演通过。请核对上方每一步，尚未提交任何操作。", False)
        except DesktopError as exc:
            self.ready = None
            self.ok.setEnabled(False)
            self.note(str(exc))

    def accept(self):
        """只能运行刚才预演的那份对象。"""
        if self.ready is not None and self.ready is self.draft:
            super().accept()
