"""主动保存与核对任务摘要。审阅期间不派发动作，也不自动恢复旧任务。"""

from dataclasses import asdict
from datetime import datetime
from time import time_ns

from PySide6.QtWidgets import QMessageBox, QPlainTextEdit

from nowtime.adapters.settings import read_checkpoints, write_checkpoints
from nowtime.application.task_memory import Checkpoint
from nowtime.core.observation import DesktopError
from nowtime.ui.choices import Choice
from nowtime.ui.dialogs import Dialog, Switch
from nowtime.ui.style import btn, label


class Review(Dialog):
    """保存前允许删改文字。读取时只展示本机记录，另行核对本次授权。"""

    def __init__(self, owner, save, rows):
        super().__init__(owner.panel, "保存检查点" if save else "任务检查点")
        self.owner, self.session, self.saving = owner, owner.session, save
        self.rows = rows
        self.items = [Checkpoint.parse(row) for row in rows]
        self.notice = ""
        self.scene = None
        if not save:
            self.choice = Choice()
            for item in self.items:
                when = datetime.fromtimestamp(item.created / 1e9).strftime("%m-%d %H:%M")
                self.choice.addItem(f"{when}  {item.goal[:26]}")
            self.main.addWidget(self.choice)

        self.goal = self.field("任务目标", 62)
        self.conditions = self.field("需要保持的条件 · 每行一项", 74)
        self.notes = self.field("最新修改、产物线索与后续依赖", 86)
        self.progress = label("", "sub", True)
        self.main.addWidget(self.progress)
        if save:
            self.draft = self.session.collaboration.summary_for_save()
            goal, conditions, latest, prior, verified, pending = self.draft
            self.goal.setPlainText(goal)
            self.conditions.setPlainText("\n".join(conditions))
            self.notes.setPlainText("\n".join(filter(None, (prior, latest))))
            self.progress.setText(Checkpoint(time_ns(), "摘要", (), "", verified, pending).progress())
            self.footer("保存到本机", label(
                "请删去私密内容。只保存以上文字、已核实步数和未决编号，保存在本机偏好目录中。", "hint", True))
        else:
            self.confirmed = Switch("我已逐项核对当前对象、产物、保护条件和未决结果")
            self.main.addWidget(self.confirmed)
            remove = btn("删除选中的检查点", text="删除此检查点", kind="flat")
            remove.clicked.connect(self.remove)
            self.main.addWidget(remove)
            self.footer("载入摘要", label(
                "先重新授权自主协作。载入后摘要可随新指令交给本次服务，仍需明确发令。无法核对时请取消。", "hint", True))
            self.choice.currentIndexChanged.connect(self.present)
            self.confirmed.toggled.connect(self.ok.setEnabled)
            self.present()

    def field(self, caption, height):
        """全部显示为纯文本，打开检查点时不接受编辑。"""
        self.main.addWidget(label(caption, "option"))
        editor = QPlainTextEdit(objectName="reference")
        editor.setAccessibleName(caption)
        editor.setFixedHeight(height)
        editor.setReadOnly(not self.saving)
        self.main.addWidget(editor)
        return editor

    def present(self):
        """换条目后重新读取现场，之前的确认失效。"""
        item = self.items[self.choice.currentIndex()]
        self.goal.setPlainText(item.goal)
        self.conditions.setPlainText("\n".join(item.constraints))
        self.notes.setPlainText(item.notes)
        self.scene = None
        self.confirmed.setChecked(False)
        self.ok.setEnabled(False)
        s = self.session
        note = "请先结束旧共享，重新选择范围与自主操作权限，再打开本记录。"
        if s and s.authorized_at > item.created:
            try:
                self.scene = s.review_scene()
                note = "当前范围  " + (s.source.title or "所选屏幕")
            except DesktopError as exc:
                note = str(exc)
        self.confirmed.setEnabled(self.scene is not None)
        self.progress.setText(item.progress() + "\n" + note)

    def remove(self):
        """仅删除当前选中的检查点，保留本次任务及其它用户记录。"""
        if QMessageBox.question(self, "删除检查点", "删除这份本机摘要？当前任务不受影响。") != QMessageBox.Yes:
            return
        index = self.choice.currentIndex()
        try:
            write_checkpoints(self.owner.prefs_path, self.rows, self.rows[:index] + self.rows[index+1:])
        except (OSError, ValueError):
            self.warn("检查点未删除，请重新打开或检查本机文件。")
            return
        self.notice = "已删除选中的检查点。"
        self.reject()

    def warn(self, message):
        """仅显示可处理的原因，不显示原始内容或路径。"""
        self.info.setText(message)
        self.info.show()
        self.adjustSize()

    def accept(self):
        """确认时再次检查同一共享、未决记录和本机文件，禁止自动提交操作。"""
        c, s = self.owner, self.session
        if (not s or c.session is not s or c.closing or s.closed.is_set() or c.near or c.pending
                or c.working or c.busy or not c.action_fence.released.is_set()):
            self.warn("任务或共享已变化，请重新打开。")
            return
        try:
            if self.saving:
                if s.collaboration.summary_for_save() != self.draft:
                    raise DesktopError("核验结果已变化，请重新审阅。")
                item = Checkpoint(time_ns(), self.goal.toPlainText().strip(),
                                  tuple(v.strip() for v in self.conditions.toPlainText().splitlines() if v.strip()),
                                  self.notes.toPlainText().strip(), *self.draft[-2:])
                write_checkpoints(c.prefs_path, self.rows, [asdict(item), *self.rows])
                self.notice = "已保存本机检查点。"
            else:
                if read_checkpoints(c.prefs_path) != self.rows:
                    raise DesktopError("记录已变化，请重新打开。")
                item = self.items[self.choice.currentIndex()]
                s.resume(item, self.scene, confirmed=self.confirmed.isChecked())
                self.notice = "已载入任务摘要。请说明下一步，操作前会重新观察。"
        except (OSError, UnicodeError):
            self.warn("请检查本机检查点文件及目录权限。")
            return
        except (DesktopError, ValueError) as exc:
            self.warn(str(exc))
            return
        super().accept()


def review(owner, save):
    """暂停旧语音并在弹窗退出时撤销排队的临时输入。"""
    c, s = owner, owner.session
    if (c.closing or c.modal or c.native.call or c.busy or c.near or c.pending or c.working
            or not c.action_fence.released.is_set() or s and (s.navigation.attempt or s.lesson)
            or save and (not s or not s.options.autonomous)):
        c.panel.add("请在任务空闲时审阅检查点，连续音画共享期间请先结束连接。", "hint")
        return
    try:
        rows = read_checkpoints(c.prefs_path)
        if not save and not rows:
            c.panel.add("本机还没有检查点。可在自主操作的任务菜单中保存。", "hint")
            return
        if s:
            s.silence()
            s.reviewing = True
        c.supersede_voice()
        dialog = c.modal = Review(c, save, rows)
        try:
            dialog.exec()
            if dialog.notice:
                c.panel.add(dialog.notice, "hint")
        finally:
            c.modal = None
            dialog.deleteLater()
    except (OSError, ValueError, RecursionError):
        c.panel.add("无法读取本机检查点，请检查文件格式和权限。", "alert")
    except DesktopError as exc:
        c.panel.add(str(exc), "hint")
    finally:
        if s:
            s.reviewing = False
        c.supersede_voice()
        c.refresh()
