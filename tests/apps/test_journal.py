"""用内存消息替身核对文档身份、焦点、追加与独立读数。离线不创建应用进程。"""

import ctypes
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as wc

from nowtime.adapters.windows import document as d
from nowtime.core.observation import DesktopError, Takeover
from tests.apps.fixtures import journal


class JournalTests(TestCase):
    """编辑区以单个 CR 表示换行，外部读取返回 CRLF。"""

    def setUp(self):
        """所有操作仅限内存中编号为 22 的专用子控件。"""
        self.lines = ""
        self.start = self.end = 0
        self.children = [22]
        self.writes = []
        self.stop = Event()
        self.focus = d.input_focus.Routing(99, 100, 0)
        self.route = self.enterContext(patch.object(d.input_focus, "current", return_value=self.focus))
        self.enterContext(patch.object(d.gui, "EnumChildWindows",
                                       side_effect=lambda _, f, arg: [f(h, arg) for h in self.children]))
        self.enterContext(patch.object(d.gui, "IsWindowVisible", return_value=True))
        self.enterContext(patch.object(d.gui, "IsWindowEnabled", return_value=True))
        self.enterContext(patch.object(d.gui, "IsChild", side_effect=lambda parent, child: child in self.children))
        self.enterContext(patch.object(d.gui, "GetClassName", return_value="RICHEDIT50W"))
        self.style = self.enterContext(patch.object(d.gui, "GetWindowLong", return_value=wc.ES_MULTILINE))
        self.enterContext(patch.object(d.win32process, "GetWindowThreadProcessId", return_value=(33, 44)))
        self.birth = self.enterContext(patch.object(d.window_tree, "process", return_value=(123, "wordpad")))
        self.target = self.enterContext(patch.object(d.foreground, "_target", return_value=(44, "样本")))
        self.enterContext(patch.object(d.foreground, "foreground_root", return_value=11))
        self.enterContext(patch.object(journal, "_windows", return_value=[11]))
        self.enterContext(patch.object(d.gui, "SendMessageTimeout",
                                       side_effect=lambda *a: (1, self.message(*a[:4]))))
        self.port = journal.fixture()
        self.port.pid, self.port.hwnd = 44, 11
        self.port.proc = Mock(pid=44)
        self.port.proc.poll.return_value = None
        self.port.idle = Mock(last=700)
        self.input = self.enterContext(patch.object(journal.win32api, "GetLastInputInfo", return_value=700))
        self.port.doc = d.RichDocument(11, 44)

    def message(self, edit, msg, wp, lp):
        """将窗体消息映射到内存正文，可精确统计每次选区变化和写入。"""
        self.assertEqual(edit, 22)
        if msg == wc.WM_GETTEXT:
            content = self.lines.replace("\r", "\r\n")
            data = ctypes.create_unicode_buffer(content)
            ctypes.memmove(lp, data, ctypes.sizeof(data))
            return len(content)
        if msg == wc.EM_GETSEL:
            return self.start | self.end << 16
        if msg == wc.EM_GETMODIFY:
            return bool(self.lines)
        self.writes.append(msg)
        if msg == wc.EM_SETSEL:
            self.start, self.end = wp, lp
        elif msg == wc.EM_REPLACESEL:
            self.assertEqual((self.start, self.end), (len(self.lines), len(self.lines)))
            self.lines += ctypes.wstring_at(lp)
            self.start = self.end = len(self.lines)
        else:
            self.fail("收到未授权的编辑消息")
        return 1

    def test_ribbon_fields_are_not_document(self):
        """加载 UIA 后写字板会新增两个同类单行工具栏控件，只能绑定唯一多行正文。"""
        self.children[:] = [20, 21, 22]
        self.style.side_effect = lambda hwnd, _: wc.ES_MULTILINE if hwnd == 22 else 0x88
        self.port.validate()
        self.assertEqual(self.port.doc.edit, 22)

    def test_append_and_select(self):
        """选区不在末尾时先收起，不覆盖选区。不同长度和换行均须核对。"""
        for op, value in (("append", "初稿"), ("append", "A-17.txt"), ("select", "初稿"),
                          ("append", "下一步"), ("select", "A-17.txt")):
            self.port.perform(op, value, self.stop)
        self.assertEqual(self.writes.count(wc.EM_REPLACESEL), 3)
        self.assertEqual(self.writes.count(wc.EM_SETSEL), 3)
        self.assertEqual(self.port.verify(), dict(lines=["初稿", "A-17.txt", "下一步"], selected="A-17.txt", extra=False))
        self.assertNotIn("样本", str(self.port.observe()))

    def test_invalid_text_and_duplicate_blocked(self):
        """拒绝未授权的多行、路径、命令和重复行，不按子串匹配。"""
        self.port.perform("append", "A-01", self.stop)
        for op, value in (("append", "A-01"), ("select", "A"), ("append", "A\nB"),
                          ("append", "C:/xxx.txt"), ("append", "A" * 61), ("save", "A"), ("append", None)):
            with self.subTest(op=op, value=value), self.assertRaises(DesktopError):
                self.port.perform(op, value, self.stop)
        self.assertEqual(self.writes, [wc.EM_REPLACESEL])

    def test_user_edits_never_exported(self):
        """同长修改后不可继续追加，也不能将用户文字送回复核。"""
        self.port.perform("append", "测试", self.stop)
        self.lines = "私人"
        self.assertEqual(self.port.verify(), dict(lines=[], selected="", extra=True))
        with self.assertRaises(Takeover):
            self.port.observe()
        with self.assertRaises(Takeover):
            self.port.perform("append", "样本", self.stop)
        with self.assertRaises(Takeover):
            self.port.__exit__(None, None, None)
        self.port.proc.terminate.assert_not_called()

    def test_exit_owned_only(self):
        """只有专用进程存活、输入时间戳不变且读数完整才可退出。"""
        self.port.perform("append", "测试", self.stop)
        self.port.proc.pid = 45
        with self.assertRaises(RuntimeError):
            self.port.__exit__(None, None, None)
        self.port.proc.pid = 44
        self.input.side_effect = [700, 700, 701]
        with self.assertRaisesRegex(RuntimeError, "用户活动"):
            self.port.__exit__(None, None, None)
        self.port.proc.terminate.assert_not_called()
        self.input.side_effect = None
        self.port.__exit__(None, None, None)
        self.port.proc.terminate.assert_called_once_with()
        self.port.proc.wait.assert_called_once_with(timeout=5)

    def test_identity_or_style_changed(self):
        """进程复用、原文档改名、第二个编辑区、密码与只读字段必须中止。"""
        self.birth.return_value = (124, "wordpad")
        with self.assertRaises(Takeover):
            self.port.validate()
        self.birth.return_value = (123, "wordpad")
        self.target.return_value = (44, "其他")
        with self.assertRaises(Takeover):
            self.port.validate()
        self.target.return_value = (44, "*样本")
        self.port.validate()
        self.children.append(23)
        with self.assertRaises(DesktopError):
            self.port.validate()
        self.children.pop()
        for style in (wc.ES_PASSWORD, wc.ES_READONLY):
            self.style.return_value = wc.ES_MULTILINE | style
            with self.assertRaises(DesktopError):
                self.port.perform("append", "样本", self.stop)
        self.assertEqual(self.writes, [])

    def test_cancel_or_focus_before_commit(self):
        """从评估到提交期间取消或编辑区切到前台，都不能写入。"""
        self.route.side_effect = [self.focus, d.input_focus.Routing(11, 22, 0), self.focus]
        with self.assertRaises(Takeover):
            self.port.perform("append", "样本", self.stop)
        self.route.side_effect = None
        self.stop.set()
        with self.assertRaises(DesktopError):
            self.port.perform("append", "样本", self.stop)
        self.assertEqual(self.writes, [])

    def test_takeover_between_selection_and_append(self):
        """收起选区后目标被接管，后续追加必须停下。"""
        self.port.perform("append", "第一行", self.stop)
        self.port.perform("select", "第一行", self.stop)
        self.route.side_effect = [self.focus, self.focus, d.input_focus.Routing(11, 22, 0), self.focus]
        with self.assertRaises(Takeover):
            self.port.perform("append", "第二行", self.stop)
        self.assertEqual(self.writes, [wc.EM_REPLACESEL, wc.EM_SETSEL, wc.EM_SETSEL])
        self.assertEqual(self.lines, "第一行")
