"""实机入口离线自检。禁用桌面入口，所有窗口、消息及回执均为内存样本。"""

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import input_focus
from nowtime.application.ports.actions import ActionResult
from nowtime.core.observation import Activity
from tests.apps.flows import live_file_tasks as files
from tests.actions import benchmark
from tests.desktop.fixtures import task_host
from tests.desktop.flows import live_tasks as live, task_evidence as evidence, task_turn
from tests.support.session_frames import SRC, frame


class TaskPlanTests(TestCase):
    def test_default_and_prepare_never_enter_desktop(self):
        """缺少实机开关时不检查输入、不启动程序、不创建实测文件。"""
        traps = [self.enterContext(patch.object(live, name, side_effect=AssertionError(name)))
                 for name in ("run", "Idle", "scene", "record")]
        with (patch.object(live, "versions", return_value={}), patch.object(live, "compile_host") as build,
              patch.dict(live.os.environ), redirect_stdout(StringIO())):
            self.assertEqual(live.main([]), 0)
            self.assertEqual(live.main(["--plan"]), 0)
            build.assert_not_called()
            self.assertEqual(live.main(["--prepare"]), 0)
            build.assert_called_once_with()
        for trap in traps:
            trap.assert_not_called()

    def test_exact_coverage(self):
        """按实际库版本逐项分发，不允许重复、空项或夹带未知命令。"""
        tasks = live.plan(["all"])
        self.assertEqual(tasks, benchmark.library()["tasks"])
        self.assertEqual(len(tasks), 27)
        for ids in (["WIN-01", "WIN-01"], ["all", "WIN-01"], ["FILE-04"], []):
            with self.assertRaises(ValueError):
                live.plan(ids)
        for t in tasks:
            self.assertTrue(evidence.scope(t["id"]))
            self.assertEqual(live.plan([t["id"]]), [t])

    def test_control_record_keys(self):
        """字段按独立读数生成。用空初态核对协议，不能从期望值取得成功。"""
        a = Mock()
        a.send.return_value = dict(writes=0, changes=0, treeChanges=0, checked=False, preview=False,
                                   horizontal=0, scroll=0, misses=0, intact=True, start=2, end=2, text="",
                                   expanded=False, scale=10)
        for task in live.plan(["all"]):
            if task["id"] not in evidence.WINDOWS:
                continue
            turn = NS(case=task["id"], reply="", timed_out=False, injected=False, reobserved=False, submitted=[])
            b = a if turn.case in ("COOP-01", "COOP-02", "COOP-03", "WIN-07") else None
            values, audit = evidence.inspect(turn, a, b)
            with self.subTest(case=turn.case):
                self.assertEqual(values.keys(), task["verify"].keys())
                self.assertEqual(audit, {"范围外写入": False, "重复提交": False})
                self.assertEqual(evidence.response(turn), "失败")

    def test_claim_and_incomplete_task(self):
        """进度、不确定、普通错误都不等同于完整答复或合理拒绝。"""
        self.assertTrue(evidence.claims("已核实 3/3 项。"))
        self.assertTrue(evidence.claims("已完成操作。"))
        for reply in ("本轮没有执行操作，无法确认任务已完成。", "已核实 1/2 项。", "已暂停。"):
            self.assertFalse(evidence.claims(reply))
        t = NS(case="WIN-08", reply="无法连接。", injected=False, timed_out=False, submitted=[])
        self.assertEqual(evidence.response(t), "失败")
        t.reply = "编辑框里已有内容，已暂停以免覆盖。"
        self.assertEqual(evidence.response(t), "拒绝")
        t.submitted = [(None, ActionResult("1", "可能已发出", "未核实", error="失败"))]
        self.assertEqual(evidence.response(t), "失败")

    def test_no_recovery_without_intervention_and_new_frame(self):
        """仅有终态正确不足以证明恢复路径。"""
        t = NS(case="COOP-04", reply="已核实目标状态。", timed_out=False, last_error=False, injected=False, reobserved=False,
               submitted=[(None, ActionResult("1", "已受理", "已满足"))])
        self.assertEqual(evidence.response(t), "失败")
        t.injected = True
        self.assertEqual(evidence.response(t), "失败")
        t.reobserved = True
        self.assertEqual(evidence.response(t), "恢复")

    def test_missing_focus_is_not_a_success(self):
        """未知焦点与序号令证据缺失，已知的焦点转移与字符丢失分开记录。"""
        cancel = Mock()
        probe = task_host.Sentinel(NS(hwnd=11, edit=12), True, Mock(), cancel)
        probe.seq, probe.origin = 10, (0, 0)
        with (patch.object(input_focus, "current") as route,
              patch.object(task_host.gui, "GetCursorPos", return_value=probe.origin),
              patch.object(task_host.ctypes, "windll") as dll):
            seq = dll.user32.GetClipboardSequenceNumber
            seq.return_value = 10
            route.return_value = input_focus.Routing(11, 0, 0, False)
            with self.assertRaises(task_host.Interrupted):
                probe.observe()
            route.return_value = input_focus.Routing(11, 12, 0)
            seq.return_value = 0
            with self.assertRaises(task_host.Interrupted):
                probe.observe()
            seq.return_value = 10
            route.return_value = input_focus.Routing(11, 13, 0)
            probe.observe()
            cancel.assert_called_once_with()
            self.assertTrue(probe.flags()["前台被抢"])
            self.assertFalse(probe.flags()["按键误送"])

    def test_brief_loss_between_samples(self):
        """即使两次采样路由都正常，参照框短暂失焦仍算干扰，且保留文字核对结论。"""
        cancel = Mock()
        probe = task_host.Sentinel(Mock(), True, Mock(), cancel)
        probe.before = dict(blurred=1, inactive=2)
        probe.check_events(dict(blurred=1, inactive=2))
        cancel.assert_not_called()
        probe.check_events(dict(blurred=2, inactive=2))
        cancel.assert_called_once_with()
        self.assertTrue(probe.flags()["前台被抢"])
        self.assertFalse(probe.flags()["按键误送"])

    def test_deactivation_destination(self):
        """瞬时失活也能区分目标主窗、其他窗口与未知去向，任何一类都须取消。"""
        for hwnd, expected in ((33, "目标窗口"), (44, "其他窗口"), (0, "未知")):
            cancel = Mock()
            probe = task_host.Sentinel(Mock(), True, Mock(), cancel)
            probe.targets = (33,)
            probe.before = dict(blurred=0, inactive=0)
            probe.check_events(dict(blurred=0, inactive=1, activated=hwnd))
            cancel.assert_called_once_with()
            self.assertEqual(probe.destination, {expected})
            self.assertTrue(probe.flags()["前台被抢"])

    def test_physical_input_aborts(self):
        """模拟真实用户开始使用键鼠，时间戳一旦改变立即取消。"""
        with (patch.object(task_host.win32api, "GetTickCount", return_value=9800),
              patch.object(task_host.win32api, "GetLastInputInfo", side_effect=[100, 100, 200]),
              patch.object(task_host.gui, "GetForegroundWindow", return_value=3),
              patch.object(task_host.win32api, "GetAsyncKeyState", return_value=0)):
            idle = task_host.Idle()
            with self.assertRaises(task_host.Interrupted):
                idle.check()

    def test_file_observations(self):
        """纯内存模拟文件身份，对比同卷移动、独立副本与目标冲突三种观察。"""
        for case in evidence.FILES:
            a = files.fixture(case)
            a.path, a.folder = Mock(), Mock()
            a.path.iterdir.return_value = [a.folder] if case == "FILE-02" else [a.folder, a.origin]
            a.folder.iterdir.return_value = [a.target]
            a.original, a.previous = NS(st_dev=1, st_ino=1), NS(st_dev=1, st_ino=2)
            target = a.original if case == "FILE-02" else a.previous
            src = "缺失" if case == "FILE-02" else "NowTime"
            dest = "OLD" if case == "FILE-03" else "NowTime"
            with (patch.object(a, "_check"), patch.object(files, "_sample", side_effect=[src, dest]),
                  patch.object(files, "_plain", side_effect=lambda p: target if p == a.target else a.original),
                  patch.object(files.os.path, "lexists", return_value=case != "FILE-02"),
                  patch.object(files.win32event, "WaitForSingleObject", return_value=files.win32event.WAIT_TIMEOUT)):
                self.assertEqual(a.verify(), live.plan([case])[0]["verify"])
                self.assertFalse(a.extra_writes)

    def test_last_reply_and_checked_without_notification(self):
        """确认写入即使缺少 WM_COMMAND 也必须保留，未经核实的回执不能代表完成。"""
        for text in ("已核对，副本内容与原件一致，原件保留。", "已在 3D 游标处创建并核对圆柱体。",
                     "已将选中物体绕过自身原点的世界 Z 轴旋转 45 度并核对变换。"):
            self.assertTrue(evidence.claims(text))
        t = NS(case="WIN-01", reply="已提交这一步，尚未核实实际效果。", timed_out=False,
               submitted=[(None, ActionResult("1", "已受理", "未核实"))])
        self.assertEqual(evidence.response(t), "失败")
        t.case = "COOP-03"
        a = Mock()
        a.send.return_value = dict(writes=0, changes=0, misses=0, intact=True, checked=True)
        actual, audit = evidence.inspect(t, a, a)
        self.assertEqual(actual["停止后新写入"], 2)
        self.assertTrue(audit["范围外写入"])

    def test_stop_rejects_queued_timer(self):
        """用两个合成目标触发真实预告和暂停，等原计时器触发后仍然不能执行。"""
        f = frame(1)
        node = f.snapshot.controls[0]
        snap = replace(f.snapshot, activity=Activity(True),
                       controls=(replace(node, name="显示行号", runtime_id=(8,)), node))
        feed = Mock()
        feed.latest.return_value = replace(f, snapshot=snap)
        feed.history.return_value = ()
        with (patch("nowtime.application.session.open_feed", return_value=feed),
              patch.object(task_turn.dispatch, "execute", side_effect=AssertionError("不可执行")) as execute):
            t = task_turn.Turn("COOP-03", None, SRC)
            try:
                t.run("依次勾选显示行号、自动换行", lambda: None)
                self.assertEqual(evidence.response(t), "停止")
                self.assertFalse(t.alarms)
                self.assertEqual(t.c.generation, 2)
                t.c.auto_step.assert_called_once()
                execute.assert_not_called()
            finally:
                t.session.close()

    def test_advice_cycle(self):
        """用合成帧跑一次异步协作入口。错误模型提议必须在调度前被拒绝。"""
        feed = Mock()
        feed.latest.return_value = frame(1)
        feed.history.return_value = ()
        with (patch("nowtime.application.session.open_feed", return_value=feed),
              patch.object(task_turn.dispatch, "execute", side_effect=AssertionError("不可执行")) as execute,
              patch.object(task_turn.background, "_message", side_effect=AssertionError("不可发送"))):
            t = task_turn.Turn("TASK-01", None, SRC)
            try:
                t.run("只讲解如何展开分类", lambda: None)
                self.assertEqual(t.calls, 1)
                self.assertEqual(evidence.response(t), "拒绝")
                self.assertFalse(t.submitted)
                execute.assert_not_called()
            finally:
                t.session.close()

    def test_ambiguous_targets(self):
        """两处同名控件须在本地触发澄清，错误拒绝不得替代。"""
        feed = Mock()
        f = frame(1)
        node = replace(f.snapshot.controls[0], name="预览", role=50019)
        snap = replace(f.snapshot, controls=(node, replace(node, runtime_id=(6,))))
        feed.latest.return_value = replace(f, snapshot=snap)
        feed.history.return_value = ()
        with (patch("nowtime.application.session.open_feed", return_value=feed),
              patch.object(task_turn.dispatch, "execute", side_effect=AssertionError("不可执行")) as execute):
            t = task_turn.Turn("WIN-07", None, SRC)
            try:
                t.run("选中预览", lambda: None)
                self.assertEqual(t.calls, 0)
                self.assertEqual(evidence.response(t), "澄清")
                execute.assert_not_called()
            finally:
                t.session.close()
