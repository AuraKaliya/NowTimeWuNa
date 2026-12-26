"""供主桌面手动准备、检查及另存工作副本。"""

from concurrent.futures import Future
from threading import Event, Thread

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QLineEdit, QSizePolicy, QWidget

from nowtime.adapters.windows import workspace_files as files
from nowtime.core.observation import DesktopError
from nowtime.ui.choices import Choice
from nowtime.ui.style import box, btn, label


# Windows 原生文件框会暂停 Qt 定时器，主控需要在选择期间继续处理心跳与撤销。
_DIALOG = QFileDialog.DontUseNativeDialog | QFileDialog.DontResolveSymlinks


def _run(future, operation, args, stop):
    """后台只接收本次路径或不可变的修订记录，不能持有窗口或调用界面。"""
    try:
        future.set_result(operation(*args, stop=stop))
    except DesktopError as exc:
        future.set_exception(exc)
    except Exception:
        future.set_exception(DesktopError("文件处理异常，请核实原件和工作副本。"))


def _location(title):
    """长路径允许水平滚动与选取，不改变对话框宽度。"""
    path = QLineEdit()
    path.setAccessibleName(title)
    path.setPlaceholderText(title)
    path.setReadOnly(True)
    path.setMinimumWidth(0)
    path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    return path


class Copies(QWidget):
    """本次主控中逐件管理独立成果，选择另一份即撤销旧的另存确认。"""

    def __init__(self, parent=None):
        """仅在用户主动选择文件时开始，不从外部命令或对话内容提取路径。"""
        super().__init__(parent)
        self._revision = self._future = self._stop = None
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._finish)

        body = box(self, True, 10, (14, 14, 14, 14))
        body.addWidget(label("工作副本", "option"))
        body.addWidget(label("先保存并关闭原件。请在工作桌面中打开下方副本，修改后保存并关闭。"
                             "仅复制单个文件，不同步关联资源。", "sub", True))
        row = box()
        self.items = Choice()
        self.items.setAccessibleName("已创建或恢复的工作副本")
        self.items.setPlaceholderText("尚未选择文件")
        self.items.currentIndexChanged.connect(self._select)
        row.addWidget(self.items, 1)
        self.choose = btn("选择原件并创建工作副本", text="选择原件…", kind="flat")
        self.choose.clicked.connect(self._choose)
        row.addWidget(self.choose)
        self.restore = btn("重新选择工作副本和原件，核实创建时的版本", text="恢复副本…", kind="flat")
        self.restore.clicked.connect(self._recover)
        row.addWidget(self.restore)
        body.addLayout(row)
        self.original = _location("原件路径")
        self.location = _location("工作副本路径")
        for name, widget in (("原件", self.original), ("工作副本", self.location)):
            row = box()
            row.addWidget(label(name, "small"))
            row.addWidget(widget, 1)
            body.addLayout(row)
        self.status = label("原件不会被覆盖。重启后可选择「恢复副本」，再选择同名原件核对。", "hint", True)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body.addWidget(self.status)
        body.addStretch()
        row = box()
        self.cancel = btn("停止当前文件操作", text="取消", kind="flat")
        self.cancel.clicked.connect(self._cancel)
        row.addWidget(self.cancel)
        row.addStretch()
        self.review = btn("检查已保存的修改和原件变化", text="检查修改", kind="flat")
        self.review.clicked.connect(self._inspect)
        row.addWidget(self.review)
        self.export = btn("将核实的成果保存到新文件", text="另存成果…", kind="act")
        self.export.clicked.connect(self._deliver)
        row.addWidget(self.export)
        body.addLayout(row)
        self._controls()

    def _controls(self):
        """写入和检查串行化。只有当前选中修订可以交付。"""
        ready = not self._closed and self._future is None
        self.choose.setEnabled(ready)
        self.restore.setEnabled(ready)
        self.items.setEnabled(ready and self.items.count() > 0)
        self.review.setEnabled(ready and self.items.currentIndex() >= 0)
        self.export.setEnabled(ready and self._revision is not None)
        self.cancel.setVisible(self._future is not None)
        self.cancel.setEnabled(self._stop is not None and not self._stop.is_set())

    def _select(self, index):
        """显示主控已持有的路径，不打开资源管理器或改动系统剪贴板。"""
        self._revision = None
        copy = self.items.itemData(index)
        self.original.setText(str(copy.source) if copy else "")
        self.location.setText(str(copy.path) if copy else "")
        self.status.setText("工作副本已就绪。修改完成后，回到这里检查并另存。")
        self._controls()

    def _start(self, operation, message, *args):
        """在界面线程确认未退出，再将一次操作交给独立线程。"""
        if self._closed or self._future is not None:
            return
        self._revision = None
        self._stop, self._future = Event(), Future()
        self.status.setText(message)
        self._controls()
        try:
            Thread(target=_run, args=(self._future, operation, args, self._stop), name="workspace-files").start()
        except RuntimeError:
            self._future = self._stop = None
            self.status.setText("无法启动文件处理，请稍后再试。")
            self._controls()
            return
        self._timer.start()

    def _choose(self):
        """仅使用本机文件选择器传回的原件位置。"""
        path, _ = QFileDialog.getOpenFileName(self, "选择已保存的原件", options=_DIALOG)
        if path:
            self._start(files.prepare, "正在创建并核对工作副本…", path)

    def _recover(self):
        """恢复必须由主桌面用户逐一选中双方，旧任务不能自动读取任何原件。"""
        self._revision = None
        self._controls()
        path, _ = QFileDialog.getOpenFileName(self, "选择已有的工作副本", str(files.work_folder()), options=_DIALOG)
        if not path or self._closed:
            return
        source, _ = QFileDialog.getOpenFileName(self, "重新选择创建副本时的原件", options=_DIALOG)
        if source:
            self._start(files.recover, "正在核实任务和原件版本…", source, path)

    def _inspect(self):
        """先比较主作品及独立副本；确认修订之前不弹出保存对话框。"""
        self._start(files.inspect, "正在核对原件与工作副本…", self.items.currentData())

    def _deliver(self):
        """对用户选择的新位置另存，不给出替换现有文件的选项。"""
        copy, revision = self.items.currentData(), self._revision
        if not copy or not revision:
            return
        target = copy.source.with_name(f"{copy.source.stem} - 成果{copy.source.suffix}")
        path, _ = QFileDialog.getSaveFileName(
            self, "另存成果到新文件", str(target),
            options=_DIALOG | QFileDialog.DontConfirmOverwrite)
        if path and self._revision is revision:
            self._start(files.deliver, "正在复核版本并另存…", copy, revision, path)

    def _finish(self):
        """只消费本次任务完成后的真实结果。已经提交则报告实际状态，不宣称撤销。"""
        if self._closed or self._future is None or not self._future.done():
            return
        self._timer.stop()
        future = self._future
        self._future = self._stop = None
        try:
            result = future.result()
            if isinstance(result, files.WorkCopy):
                index = next((i for i in range(self.items.count())
                              if self.items.itemData(i).task_id == result.task_id), self.items.count())
                if index == self.items.count():
                    self.items.addItem(f"{result.source.name} · {result.task_id[:6]}", result)
                self.items.setCurrentIndex(index)
                self._select(index)
            elif isinstance(result, files.Revision):
                if result.changed:
                    self._revision = result
                    self.status.setText(f"原件未变，副本已更新（{result.size:,} 字节）。请核对作品后另存到新文件。")
                else:
                    self.status.setText("副本与原件内容相同。请先在工作桌面保存修改。")
            else:
                self.status.setText(f"已核实并另存为 {result.name}。原件和工作副本均已保留。")
        except DesktopError as exc:
            self.status.setText(str(exc))
        finally:
            self._controls()

    def _cancel(self):
        """取消时保持互斥，等待实际线程退出再恢复按钮。"""
        if self._stop is not None:
            self._stop.set()
            self.cancel.setEnabled(False)
            self.status.setText("正在停止并确认文件状态…")

    def shutdown(self):
        """关闭页面会撤销未提交操作。工作线程释放句柄后自行退出，不再访问控件。"""
        self._closed = True
        if self._stop is not None:
            self._stop.set()
        self._timer.stop()
        self._controls()
