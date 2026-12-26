"""在内存视图与专用临时目录内验证文件定位、实际移动和取消。"""

from tests.support.paths import PROJECT_ROOT
from contextlib import nullcontext
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.models import tool_calls as deep_model
from nowtime.adapters.apps.explorer import (
    controls as explorer_controls,
    files as explorer_files,
    file_tasks,
)
from nowtime.application.modes import native_tools
from nowtime.application.collaboration import Collaboration
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, Takeover
from nowtime.application.conversation import turns
from nowtime.adapters.windows import watch, workspace


def frame():
    """模拟具有一个选中项的文件视图。"""
    nodes = (
        d.Control(50007, "项目", "样本.txt", (20, 10, 100, 30), (1,), True, False, selected=True),
        d.Control(50007, "项目", "示例", (20, 60, 100, 80), (2,), True, False, selected=False),
    )
    s = d.Snapshot(1, "测试目录", 17, (0, 0, 200, 100), nodes, "image", monotonic())
    return watch.Frame(1, s.created, True, None, s.text, s, s.rect, autonomous=True)


class FilePlanTests(unittest.TestCase):
    """验证本地意图与模型使用的同一份控件契约。"""

    def setUp(self):
        """仅为解析测试提供合成窗口与 Shell 身份，真实身份核验另见 HiddenExtensionTests。"""
        self.frame = frame()
        self.s = self.frame.snapshot
        self.enterContext(patch.object(explorer_controls, "explorer", return_value=True))
        self.enterContext(patch.object(explorer_files, "confirm_source",
                                       side_effect=lambda win, item, name: file_tasks.SourceIdentity(
                                           9, str(Path("测试目录") / name), 1, 23, 7, 3)))

    def test_local(self):
        """普通指令只请求移动，明确演示时才选择拖放。"""
        for text in ("拖到 示例的文件夹里", "把样本.txt移动到示例", "帮我把选中的文件拖入示例文件夹"):
            plan = file_tasks.direct_plan(self.frame, text)
            self.assertEqual(plan.action, {"type": "move", "id": 1, "to_id": 2})
            self.assertTrue(plan.direct)
            self.assertFalse(plan.demonstrate)
        self.assertTrue(file_tasks.direct_plan(self.frame, "演示把样本.txt拖入示例").demonstrate)
        self.assertEqual(file_tasks.direct_plan(self.frame, "点击打开").action, {"type": "open", "id": 1})
        self.assertEqual(file_tasks.direct_plan(self.frame, "打开示例").action["id"], 2)
        self.assertEqual(file_tasks.direct_plan(self.frame, "拖到存档里").action["folder"], "存档")

    def test_local_copy_and_rename(self):
        """重命名不允许模型指定路径，复制不得误转成移动。"""
        copy = file_tasks.direct_plan(self.frame, "把样本.txt复制到示例")
        self.assertEqual(copy.action, {"type": "copy", "id": 1, "to_id": 2})
        rename = file_tasks.direct_plan(self.frame, "把样本.txt重命名为复查.txt")
        self.assertEqual(rename.action, {"type": "rename", "id": 1, "name": "复查.txt"})
        with self.assertRaises(d.DesktopError):
            file_tasks.direct_plan(self.frame, "把样本.txt重命名为../上级.txt")
        with self.assertRaises(d.DesktopError):
            turns.proposal(self.s, dict(rename.action), autonomous=True)

    def test_no_unrequested_move(self):
        """否定、询问、只读和越界路径不产生自动任务。"""
        for words in ("不要拖到示例", "拖到示例吗？", "如何打开示例", "拖到示例，然后打开"):
            self.assertIsNone(file_tasks.direct_plan(self.frame, words))
        self.assertIsNone(file_tasks.direct_plan(replace(self.frame, autonomous=False), "拖到示例"))
        for words in ("拖到..", r"拖到..\上层", "拖到D:/示例"):
            with self.assertRaises(d.DesktopError):
                file_tasks.direct_plan(self.frame, words)
        with self.assertRaises(d.DesktopError):
            turns.proposal(self.s, {"type": "move", "id": 1, "folder": "本地专用"}, autonomous=True)

    def test_ambiguous(self):
        """多个同名目录或多个选中项目必须先明确目标。"""
        node = replace(self.s.controls[1], selected=True, runtime_id=(3,))
        f = replace(self.frame, snapshot=replace(self.s, controls=(*self.s.controls, node)))
        for words in ("把样本.txt拖到示例", "点击打开"):
            with self.assertRaisesRegex(d.DesktopError, "多个"):
                file_tasks.direct_plan(f, words)

    def test_literal_destination_punctuation(self):
        """目标名和句尾符号可能冲突，显式引用才能区分。"""
        extra = replace(self.s.controls[1], name="示例!", runtime_id=(3,))
        f = replace(self.frame, snapshot=replace(self.s, controls=(*self.s.controls, extra)))
        with self.assertRaisesRegex(d.DesktopError, "目标"):
            file_tasks.direct_plan(f, "把样本.txt移动到示例!")
        for text, target in [("「示例!」", 3), ("「示例」!", 2), ("示例。", 2)]:
            plan = file_tasks.direct_plan(f, "把样本.txt移动到" + text)
            self.assertEqual(plan.action["to_id"], target)

    def test_filename_is_not_a_command(self):
        """文件名中出现动作词仍可在文件任务里定位，普通点击保持原规则。"""
        file = replace(self.s.controls[0], name="提交记录.txt", blocked=True)
        snap = replace(self.s, controls=(file, self.s.controls[1]))
        plan = file_tasks.direct_plan(replace(self.frame, snapshot=snap), "把提交记录.txt移动到示例")
        self.assertEqual(file_tasks.endpoints(snap, plan.action)[0][1], file)
        with self.assertRaises(d.DesktopError):
            d.describe(snap, {"type": "click", "id": 1})

    def test_rebind(self):
        """控件顺序变化时根据身份重定位，选中对象改变即失效。"""
        plan = file_tasks.direct_plan(self.frame, "拖到示例")
        other = replace(self.s, controls=self.s.controls[::-1])
        self.assertEqual(file_tasks.rebind(plan, other).action, {"type": "move", "id": 2, "to_id": 1})
        changed = replace(self.s.controls[0], selected=False)
        with self.assertRaises(d.DesktopError):
            file_tasks.rebind(plan, replace(self.s, controls=(changed, self.s.controls[1])))

    def test_group(self):
        """跨窗口移动依据两个窗口各自的项目身份，保留全局编号。"""
        left = replace(self.s, controls=self.s.controls[:1], image=None)
        right = replace(self.s, hwnd=2, controls=self.s.controls[1:], image=None)
        source = watch.Source(1, left.title, left.pid, False, peers=(watch.Source(2, right.title, right.pid, False),))
        group = workspace.combine(source, [left, right], monotonic())
        plan = file_tasks.direct_plan(replace(self.frame, snapshot=group), "拖到示例")
        ends = file_tasks.endpoints(group, plan.action)
        self.assertEqual([win.hwnd for win, _ in ends], [1, 2])

    def test_drag_and_tools(self):
        """视觉工具与纯文字工具都能提议准确的文件操作。"""
        action = dict(type="drag", x=200, y=200, to_x=200, to_y=700)
        plan = turns.proposal(self.s, action, autonomous=True)
        self.assertTrue(plan.demonstrate)
        self.assertEqual(plan.action["type"], "move")
        self.assertIn("to_id", deep_model._tool(False, True)["function"]["parameters"]["properties"])
        self.assertNotIn("to_id", native_tools.tools(True)[1]["parameters"]["properties"])
        with self.assertRaises(d.DesktopError):
            turns.proposal(self.s, plan.action)
        with self.assertRaisesRegex(d.ActionParameterError, "整数"):
            turns.proposal(self.s, dict(plan.action, id="1"), autonomous=True)

    def test_takeover_of_destination_keeps_source_independent(self):
        """同一轮不能通过文件命令重新进入已经让出的目标窗口。"""
        left = replace(self.s, controls=self.s.controls[:1], image=None)
        right = replace(self.s, hwnd=2, controls=self.s.controls[1:], image=None)
        source = watch.Source(1, left.title, left.pid, False, peers=(watch.Source(2, right.title, right.pid, False),))
        group = replace(workspace.combine(source, [left, right], monotonic()), activity=Activity(True))
        plan = file_tasks.direct_plan(replace(self.frame, snapshot=group), "拖到示例")
        fresh = replace(group, activity=Activity(True, ((2, "前台"),)))
        with self.assertRaises(Takeover) as conflict:
            resolve("actions").bind(ActionRequest(plan, True), fresh)
        facts = Collaboration()
        facts.yield_window(plan, conflict.exception.windows)
        with self.assertRaisesRegex(d.DesktopError, "让出"):
            facts.guard(plan)
        facts.guard(replace(plan, action={"type": "open", "id": 1}))

    def test_actor_rechecks_routing_before_directory_navigation(self):
        """预告结束后的接管仍可阻止文件工作线程改变用户的标签页。"""
        snap = replace(self.s, activity=Activity(True))
        plan = file_tasks.direct_plan(replace(self.frame, snapshot=snap), "打开示例")
        entry = Mock(snap=snap)
        with (patch.object(explorer_controls, "apartment"), patch.object(d, "_session"),
              patch.object(explorer_files, "_entry", return_value=entry),
              patch.object(d, "foreground_root", return_value=snap.hwnd),
              patch.object(explorer_files.input_focus, "require_background",
                           side_effect=d.DesktopError("用户正在操作")) as check,
              patch.object(explorer_files, "_open") as navigate):
            with self.assertRaisesRegex(d.DesktopError, "用户正在操作"):
                explorer_files.execute(plan, Event())
        check.assert_called_once_with(snap.hwnd)
        navigate.assert_not_called()

    def test_correct_before_dispatch(self):
        """未发出的错误动作可修正一次，排队的只有纠正后的有效提议。"""
        post = Mock()
        with patch.object(turns.providers, "stream", side_effect=[
            ['{"type":"move","id":1,"to_id":88}'],
            ['{"type":"move","id":1,"to_id":2}'],
        ]) as stream:
            turns._proposal(None, [], self.s, [], Event(), post, autonomous=True)
        self.assertEqual(stream.call_count, 2)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.args[1].action["to_id"], 2)

    def test_repair_has_a_limit(self):
        """持续错误的字段不能触发循环请求或提交执行。"""
        post = Mock()
        with patch.object(turns.providers, "stream", return_value=['{"type":"open","id":9}']) as stream:
            with self.assertRaises(d.ActionParameterError):
                turns._proposal(None, [], self.s, [], Event(), post, autonomous=True)
        self.assertEqual(stream.call_count, 2)
        post.assert_not_called()


class HiddenExtensionTests(unittest.TestCase):
    """只用合成的 Shell 返回值与文件标识，不访问系统窗口或文件。"""

    def setUp(self):
        """将同一测试视图改成隐藏扩展名，所有系统入口由内存对象代替。"""
        f = frame()
        self.source = replace(f.snapshot.controls[0], name="样本")
        self.dest = f.snapshot.controls[1]
        self.view = replace(f, snapshot=replace(f.snapshot, controls=(self.source, self.dest)))
        self.enterContext(patch.object(explorer_controls, "explorer", return_value=True))
        self.enterContext(patch.object(explorer_controls, "apartment", return_value=nullcontext()))
        self.enterContext(patch.object(d, "_session", return_value=nullcontext(Mock())))
        self.entry = self.enterContext(patch.object(explorer_files, "_entry"))
        self.sample = Mock(path=Path("测试目录/样本.txt"), pane=9)
        self.sample.identity = SimpleNamespace(st_dev=1, st_ino=23, st_mode=stat.S_IFREG, st_size=7,
                                               st_mtime_ns=3, st_file_attributes=0)
        self.entry.return_value = self.sample
        self.copy = self.enterContext(patch.object(explorer_files, "duplicate_or_rename"))
        self.move = self.enterContext(patch.object(explorer_files, "move"))

    def test_confirm_and_rebind(self):
        """只读规划与执行各自通过 Shell 确认文件，控件重排后仍定位原文件。"""
        for verb, kind in (("复制", "copy"), ("拖", "move")):
            with self.subTest(verb=verb):
                self.entry.reset_mock(side_effect=True)
                self.entry.return_value = self.sample
                plan = file_tasks.direct_plan(self.view, f"把样本.txt{verb}到示例")
                self.assertIsNotNone(plan)
                self.entry.assert_called_once()
                self.assertEqual(dict(plan.action), {"type": kind, "id": 1, "to_id": 2})
                self.assertNotIn(repr(str(self.sample.path)), repr(plan))
                fresh = replace(self.view.snapshot, controls=(self.dest, self.source))
                bound = file_tasks.rebind(plan, fresh)
                self.assertEqual(bound.action["id"], 2)
                self.entry.side_effect = [self.sample, Mock(path=Path("测试目录/示例"))]
                explorer_files.execute(bound, Event())
        self.assertEqual(self.copy.call_args.args[:2], (self.sample.path, Path("测试目录/示例/样本.txt")))
        self.assertEqual(self.move.call_args.args[:2], (self.sample.path, Path("测试目录/示例")))

    def test_no_prefix_or_wrong_extension(self):
        """短前缀不产生候选，Shell 返回别的扩展名、双扩展名或文件夹也不能提交。"""
        self.assertIsNone(file_tasks.direct_plan(self.view, "把样本一.txt复制到示例"))
        self.entry.assert_not_called()
        for name in ("样本", "样本.doc", "样本.txt.exe"):
            self.sample.path = Path("测试目录") / name
            with self.subTest(name=name), self.assertRaises(d.DesktopError):
                file_tasks.direct_plan(self.view, "把样本.txt复制到示例")
        self.sample.path = Path("测试目录/样本.txt")
        self.sample.identity.st_mode = stat.S_IFDIR
        with self.assertRaises(d.DesktopError):
            file_tasks.direct_plan(self.view, "把样本.txt复制到示例")

    def test_ambiguous_before_or_after_preview(self):
        """多个显示候选同名时不尝试按顺序操作。"""
        other = replace(self.source, runtime_id=(3,))
        snap = replace(self.view.snapshot, controls=(self.source, self.dest, other))
        with self.assertRaises(d.DesktopError):
            file_tasks.direct_plan(replace(self.view, snapshot=snap), "把样本.txt拖到示例")
        self.entry.assert_not_called()
        plan = file_tasks.direct_plan(self.view, "把样本.txt拖到示例")
        with self.assertRaises(d.DesktopError):
            file_tasks.rebind(plan, snap)

    def test_displayed_suffix_is_not_a_second_hidden_extension(self):
        """即使界面显示完整名称，实际多出一个隐藏后缀也不得写入。"""
        plan = file_tasks.direct_plan(frame(), "把样本.txt复制到示例")
        self.sample.path = Path("测试目录/样本.txt.exe")
        self.entry.side_effect = [self.sample, Mock(path=Path("测试目录/示例"))]
        with self.assertRaises(d.DesktopError):
            explorer_files.execute(plan, Event())
        self.copy.assert_not_called()

    def test_prefer_complete_filename_over_stem(self):
        """文件和去掉扩展名后同名的目标目录可共存，重排后保持正确两端。"""
        f = frame()
        snap = replace(f.snapshot, controls=(f.snapshot.controls[0], replace(self.dest, name="样本")))
        plan = file_tasks.direct_plan(replace(f, snapshot=snap), "把样本.txt复制到样本")
        self.entry.assert_called_once()
        self.assertEqual(plan.action, {"type": "copy", "id": 1, "to_id": 2})
        new = replace(snap, controls=snap.controls[::-1])
        bound = file_tasks.rebind(plan, new)
        self.assertEqual(bound.action, {"type": "copy", "id": 2, "to_id": 1})
        self.entry.side_effect = [self.sample, Mock(path=Path("测试目录/样本"))]
        explorer_files.execute(bound, Event())
        self.assertEqual(self.copy.call_args.args[1], Path("测试目录/样本/样本.txt"))

    def test_exact_filename_duplicate_windows(self):
        """不同窗口显示同一完整文件名时，不能任意挑选，并拒绝预告后新增的歧义。"""
        f = frame()
        left = replace(f.snapshot, image=None)
        right = replace(left, hwnd=2, controls=(left.controls[0],))
        source = watch.Source(1, left.title, left.pid, False, peers=(watch.Source(2, right.title, right.pid, False),))
        group = workspace.combine(source, [left, right], monotonic())
        with self.assertRaises(d.DesktopError):
            file_tasks.direct_plan(replace(f, snapshot=group), "把样本.txt复制到示例")
        self.entry.assert_not_called()
        other = replace(right, controls=(replace(right.controls[0], name="其他.txt"),))
        prior = workspace.combine(source, [left, other], monotonic())
        plan = file_tasks.direct_plan(replace(f, snapshot=prior), "把样本.txt复制到示例")
        with self.assertRaises(d.DesktopError):
            file_tasks.rebind(plan, group)

    def test_exact_filename_replaced_at_same_path(self):
        """预告后目录及原文件名不变，新的文件身份依然不能继承提交许可。"""
        plan = file_tasks.direct_plan(frame(), "把样本.txt复制到示例")
        self.sample.identity.st_ino += 1
        self.entry.side_effect = [self.sample, Mock(path=Path("测试目录/示例"))]
        with self.assertRaises(d.DesktopError):
            explorer_files.execute(plan, Event())
        self.copy.assert_not_called()

    def test_exact_filename_casefold_collision(self):
        """候选名字折叠后相同也要对照用户原话逐字复核 Shell 实名。"""
        f = frame()
        snap = replace(f.snapshot, controls=(replace(f.snapshot.controls[0], name="Strasse.txt"), self.dest))
        self.sample.path = Path("测试目录/Strasse.txt")
        with self.assertRaises(d.DesktopError):
            file_tasks.direct_plan(replace(f, snapshot=snap), "把Straße.txt复制到示例")
        self.copy.assert_not_called()

    def test_changed_before_dispatch(self):
        """同一控件在预告后被替换，变更目录或改成其他文件时不得复制。"""
        plan = file_tasks.direct_plan(self.view, "把样本.txt复制到示例")
        for path, number in (("测试目录/样本.txt", 24), ("新目录/样本.txt", 23), ("测试目录/样本.doc", 23)):
            self.sample.path = Path(path)
            self.sample.identity.st_ino = number
            with self.subTest(path=path), self.assertRaises(d.DesktopError):
                explorer_files.execute(plan, Event())
        self.copy.assert_not_called()

    def test_last_check_rejects_late_change(self):
        """执行线程定位成功后到真正写入前，文件内容或属性的变化仍须阻止提交。"""
        plan = file_tasks.direct_plan(self.view, "把样本.txt复制到示例")
        self.entry.side_effect = [self.sample, Mock(path=Path("测试目录/示例"))]
        self.copy.side_effect = lambda source, dest, stop, check: check()
        current = SimpleNamespace(**vars(self.sample.identity))
        current.st_mtime_ns += 1
        with patch.object(Path, "lstat", return_value=current), self.assertRaises(d.DesktopError):
            explorer_files.execute(plan, Event())
        self.copy.assert_called_once()


class MoveTests(unittest.TestCase):
    """用真实 Windows 文件接口验证目标和源状态。"""

    def setUp(self):
        """创建本轮独立的合成文件与目录。"""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "样本.txt"
        self.path.write_bytes(b"NowTime")
        self.folder = root / "文件夹"
        self.folder.mkdir()
        self.target = self.folder / self.path.name
        self.stop = Event()

    def test_copy_and_rename(self):
        """复用项目内临时数据，验证副本、保留原件和重命名身份。"""
        op = explorer_files.duplicate_or_rename
        self.assertIn("原件保留", op(self.path, self.target, self.stop, Mock()))
        self.assertEqual(self.target.read_bytes(), self.path.read_bytes())
        with self.assertRaisesRegex(d.DesktopError, "同名"):
            op(self.path, self.target, self.stop, Mock())
        with self.assertRaises(d.DesktopError):
            op(self.path, self.path.with_suffix(".exe"), self.stop, Mock(), rename=True)
        new = self.path.with_name("改名.txt")
        identity = self.path.stat().st_ino
        self.assertIn("已更名", op(self.path, new, self.stop, Mock(), rename=True))
        self.assertFalse(self.path.exists())
        self.assertEqual(new.stat().st_ino, identity)

    def test_copy_cancel_or_change(self):
        """核验期间源内容变化、目标同名抢占和用户停止均不能覆盖。"""
        op = explorer_files.duplicate_or_rename
        with self.assertRaises(d.DesktopError):
            op(self.path, self.target, self.stop, lambda: self.path.write_bytes(b"changed"))
        self.assertFalse(self.target.exists())
        with self.assertRaises(d.DesktopError):
            op(self.path, self.target, self.stop, self.stop.set)
        self.assertFalse(self.target.exists())
        self.stop.clear()
        with self.assertRaises(d.DesktopError):
            op(self.path, self.target, self.stop, lambda: self.target.write_bytes(b"old"))
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_move(self):
        """移动恰好一次，结果与源内容相同。"""
        result = explorer_files.move(self.path, self.folder, self.stop, Mock())
        self.assertIn("已核对", result)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.target.read_bytes(), b"NowTime")

    def test_cross_volume(self):
        """在项目构建区与系统临时区位于不同卷时实测跨卷结果核对。"""
        base = PROJECT_ROOT / "build" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=base)))
        if self.path.stat().st_dev == folder.stat().st_dev:
            self.skipTest("系统临时目录与项目在同一卷")
        result = explorer_files.move(self.path, folder, self.stop, Mock())
        self.assertIn("已核对", result)
        self.assertFalse(self.path.exists())
        self.assertEqual((folder / self.path.name).read_bytes(), b"NowTime")

    def test_document_open(self):
        """无法保证关联程序不激活时，拒绝必须发生在写入边界之前。"""
        entry = Mock(path=self.path)
        with (patch.object(os, "startfile") as launch, patch.object(d, "begin_input") as begin,
              patch.object(explorer_files, "_dangerous", return_value=False) as dangerous):
            with self.assertRaisesRegex(d.DesktopError, "关联应用"):
                explorer_files._open(entry, self.stop)
            dangerous.return_value = True
            with self.assertRaisesRegex(d.DesktopError, "危险"):
                explorer_files._open(entry, self.stop)
        begin.assert_not_called()
        launch.assert_not_called()
        entry.window.Navigate2.assert_not_called()

    def test_open_folder_in_existing_window(self):
        """原标签导航后回读同一窗口与目录，检测接管时不能继续或重发。"""
        entry = Mock(path=self.folder, identity=self.folder.lstat())
        entry.window.HWND, entry.window.Busy = 42, False
        entry.window.Document.Folder.Self.Path = str(self.folder)
        with (patch.object(os, "startfile") as launch, patch.object(d, "foreground_root", return_value=42),
              patch.object(explorer_files.input_focus, "require_background") as route):
            self.assertIn("已核对", explorer_files._open(entry, self.stop))
            entry.window.Navigate2.assert_called_once_with(str(self.folder))
            route.side_effect = [None, Takeover("用户接管")]
            with self.assertRaises(Takeover):
                explorer_files._open(entry, self.stop)
            self.assertEqual(entry.window.Navigate2.call_count, 2)
            entry.identity = self.path.lstat()
            with self.assertRaisesRegex(d.DesktopError, "身份"):
                explorer_files._open(entry, self.stop)
            self.assertEqual(entry.window.Navigate2.call_count, 2)
        launch.assert_not_called()

    def test_unknown_does_not_repeat(self):
        """底层仅受理但文件仍留在原位时，不能自行重发或返回成功。"""
        with (
            patch.object(explorer_files.win32api, "MoveFileEx") as move,
            patch.object(explorer_files, "monotonic", side_effect=[0, 5]),
            self.assertRaisesRegex(d.DesktopError, "无法确认"),
        ):
            explorer_files.move(self.path, self.folder, self.stop, Mock())
        move.assert_called_once()
        self.assertTrue(self.path.exists())

    def test_preexisting_target(self):
        """同名目标在执行前已存在时，不覆盖也不误判已完成。"""
        self.target.write_bytes(b"NowTime")
        with self.assertRaisesRegex(d.DesktopError, "同名"):
            explorer_files.move(self.path, self.folder, self.stop, Mock())
        self.assertTrue(self.path.exists())

    def test_drop(self):
        """真实 Shell 协商、静默交付和普通移动使用相同的完成判据。"""
        import pythoncom

        pythoncom.CoInitialize()
        try:
            result = explorer_files.move(self.path, self.folder, self.stop, Mock(), drop_point=(5, 8))
        finally:
            pythoncom.CoUninitialize()
        self.assertIn("已核对", result)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.target.read_bytes(), b"NowTime")

    def test_drop_cancel_after_negotiation(self):
        """目标接受拖放后、提交前的取消会保留源文件。"""
        import pythoncom

        check = Mock(side_effect=[None, d.DesktopError("已取消")])
        pythoncom.CoInitialize()
        try:
            with self.assertRaisesRegex(d.DesktopError, "取消"):
                explorer_files.move(self.path, self.folder, self.stop, check, drop_point=(5, 8))
        finally:
            pythoncom.CoUninitialize()
        self.assertEqual(check.call_count, 2)
        self.assertEqual(self.path.read_bytes(), b"NowTime")
        self.assertFalse(self.target.exists())

    def test_silent_transfer_aborted(self):
        """只交付同一份拖放数据，遇到系统中止不允许弹窗重试或再次提交。"""
        import pythoncom
        from win32com.shell import shellcon

        data, target, operation = Mock(), Mock(), Mock()
        target.DragEnter.return_value = target.DragOver.return_value = 2
        operation.GetAnyOperationsAborted.return_value = True
        with (
            patch.object(explorer_files, "_object", side_effect=(data, target)),
            patch.object(pythoncom, "CoCreateInstance", return_value=operation),
            patch.object(d, "_checkpoint"),
            self.assertRaisesRegex(d.DesktopError, "没有重复移动"),
        ):
            explorer_files.move(self.path, self.folder, self.stop, Mock(), drop_point=(5, 8))
        target.DragLeave.assert_called_once()
        target.Drop.assert_not_called()
        flags = operation.SetOperationFlags.call_args.args[0]
        self.assertTrue(flags & shellcon.FOF_SILENT)
        self.assertFalse(flags & shellcon.FOF_NOCONFIRMATION)
        self.assertIs(operation.MoveItems.call_args.args[0], data)
        operation.PerformOperations.assert_called_once()
        self.assertTrue(self.path.exists())
        self.assertFalse(self.target.exists())

    def test_no_overwrite(self):
        """核对过程中产生同名目标时保留两份原始数据。"""
        with self.assertRaisesRegex(d.DesktopError, "同名"):
            explorer_files.move(self.path, self.folder, self.stop, lambda: self.target.write_bytes(b"old"))
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertTrue(self.path.exists())

    def test_cancel(self):
        """最后一次身份核对时取消，不交给文件系统。"""
        with self.assertRaisesRegex(d.DesktopError, "取消"):
            explorer_files.move(self.path, self.folder, self.stop, self.stop.set)
        self.assertTrue(self.path.exists())
        self.assertFalse(self.target.exists())
