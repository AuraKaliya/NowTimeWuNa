"""按用户提交、模型追问、撤销、再次授权的顺序验证同一个目标。"""

import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions.execution import ActionFence
from nowtime.application.api import SessionCommands
from nowtime.application.conversation import turns
from nowtime.application.modes.standard import LiveLink
from nowtime.application.session import Options, Session, command
from nowtime.core.observation import DesktopError
from nowtime.core.profiles import Provider
from nowtime.ui.controller import Companion
from tests.support.session_frames import SRC, frame


class Host:
    """保留控制器、会话和命令接口，只代替桌面、定时器和现场设备。"""

    session = Companion.session
    pending = Companion.pending
    generation = Companion.generation
    target = Companion.target
    direct = Companion.direct
    hold = Companion.hold
    start = Companion.start
    analyze = Companion.analyze
    on_message = Companion.on_message
    cancel = Companion.cancel
    silence = Companion.silence
    disarm = Companion.disarm
    reject_step = Companion.reject_step
    manual_hold = Companion.manual_hold
    supersede_voice = Companion.supersede_voice
    drafting = Companion.drafting
    submit = Companion.submit

    def __init__(self, options, factory=None):
        self.deep = self.reply = self.modal = None
        self.closing = self.near = self.busy = self.working = self.want_audio = False
        self.native = Mock(call=None)
        self.panel = Mock()
        self.execute, self.restore_windows, self.dock = Mock(), Mock(), Mock()
        self.refresh = Mock()
        self.activity = self.text = self.question = ""
        self.cfg = SimpleNamespace(pointer_mode="preview", provider=Provider("默认", "https://example.invalid", "test", "", True))
        self.steps = []
        self.history = []
        self.stop = Event()
        self.action_fence = ActionFence()
        self.commands = SessionCommands(self)
        self.link = LiveLink.__new__(LiveLink)
        self.link.owner = self
        self.link.timer = Mock()
        self.link.listening_preview = None
        self.link.current = Session(options, Mock(), factory)
        self.link.current.start()
        self.tasks = []

    def work(self, run):
        """保留排队时的代次和停止信号。"""
        token = self.generation
        self.tasks.append((run, self.stop, lambda k, v: self.on_message(token, k, v)))

    def answer(self, payload):
        """使用同一组模型消息解析读取答案、追问和单步动作。"""
        run, stop, post = self.tasks.pop(0)
        with patch.object(turns.providers, "stream", return_value=[json.dumps(payload)]) as request:
            try:
                run(stop, post)
            except (ValueError, DesktopError) as exc:
                post("error", str(exc))
        return request

    def launch(self, fn):
        fn()


class TaskScopeTests(TestCase):
    def setUp(self):
        self.read = self.enterContext(patch("nowtime.application.ports.observation.observe",
                                             side_effect=lambda *args: frame(1)))
        self.selected = Provider("本次", "https://example.invalid", "choice", "", True)

    def host(self, operate=False, **options):
        host = Host(Options(SRC, once=True, operate=operate, provider=self.selected, **options))
        self.addCleanup(host.link.end)
        return host

    def test_clarify_twice_and_release_the_original_target(self):
        """每次补充都需新的确认和新观察，原话和追问保留到目标结束。"""
        c = self.host(mic=True)
        original = c.session
        self.assertEqual(c.commands.snapshot().observation, "等待任务")
        self.read.assert_not_called()
        c.submit("请查一下总额")
        for index, (question, supplement) in enumerate((("哪张表？", "第二张"), ("哪个季度？", "改成第三张的一季度")), 1):
            request = c.answer({"type": "clarify", "text": question})
            self.assertEqual(request.call_args.args[0], self.selected)
            self.assertEqual(c.commands.snapshot().observation, "等待补充")
            self.assertIs(c.session, original)
            self.assertFalse(c.busy)
            with self.assertRaises(DesktopError):
                original.frame_for_turn(Event(), 0)
            self.assertEqual(self.read.call_count, index)
            self.assertIsNone(c.commands.submit(original.session_id, supplement))
            self.assertIsNone(c.commands.submit(original.session_id, supplement, continue_turn=c.generation-1))
            self.assertFalse(c.tasks)
            c.submit(supplement)
        request = c.answer({"type": "done", "text": "合计 217 元"})
        body = request.call_args.args[1][1]["content"]
        self.assertIn("请查一下总额", body)
        self.assertIn("第二张", body)
        self.assertIn("哪个季度", body)
        self.assertIn("改成第三张的一季度", body)
        self.assertEqual(self.read.call_count, 3)
        self.assertTrue(original.closed.is_set())
        self.assertFalse(original.dialogue)
        self.assertIsNone(c.session)
        self.assertIsNone(c.commands.submit(original.session_id, "另一个目标"))
        c.panel.mic.setChecked.assert_called_with(False)
        c.execute.assert_not_called()

    def test_correction_retires_approval_and_old_model_results(self):
        """等待确认时打字改口，只准核对新目标。"""
        c = self.host(operate=True)
        c.submit("勾选自动换行")
        c.answer({"type": "click", "id": 1})
        previous, old = c.pending, c.generation
        self.assertIsNotNone(previous)
        c.drafting()
        self.assertTrue(c.session.goal.waiting)
        self.assertFalse(c.commands.approve(previous.action_id))
        c.submit("先不改，解释这个选项")
        c.on_message(old, "result", "旧结论")
        c.on_message(old, "proposal", previous)
        self.assertIsNone(c.pending)
        self.assertTrue(c.busy)
        c.answer({"type": "done", "text": "按宽度换行。"})
        self.assertIsNone(c.session)
        c.execute.assert_not_called()

    def test_voice_correction_pauses_without_auto_resuming(self):
        """后续语音走草稿，确认前不能触发下一次采集。"""
        c = self.host(operate=True, mic=True)
        c.direct("调整当前文档")
        c.direct("先看第二章")
        c.panel.offer_update.assert_called_once_with("先看第二章")
        request = c.answer({"type": "done", "text": "过期"})
        request.assert_not_called()
        self.read.assert_not_called()
        c.submit("先看第二章")
        c.answer({"type": "clarify", "text": "要读标题吗？"})
        self.assertTrue(c.session.goal.waiting)
        c.direct("结束任务")
        self.assertIsNone(c.session)
        self.assertEqual(self.read.call_count, 1)

    def test_read_only_cannot_approve_or_reuse_malformed_clarification(self):
        for payload in ({"type": "click", "id": 1}, {"type": "clarify", "text": "?", "action": {}},
                        {"type": "clarify", "text": ""}):
            with self.subTest(payload=payload):
                c = self.host()
                c.submit("核对该项")
                c.answer(payload)
                self.assertIsNone(c.session)
                self.assertIsNone(c.pending)
                c.execute.assert_not_called()

    def test_reject_stop_limit_and_new_goal_release_scope(self):
        for exit_kind in ("reject", "stop", "new", "limit"):
            with self.subTest(exit_kind=exit_kind):
                c = self.host(operate=True)
                c.submit("勾选自动换行")
                if exit_kind == "limit":
                    c.session.goal.attempts = 6
                    c.on_message(c.generation, "executed", "确认一步")
                    c.answer({"type": "done", "text": "过期"}).assert_not_called()
                else:
                    c.answer({"type": "click", "id": 1})
                    if exit_kind == "reject":
                        self.assertTrue(c.commands.reject(c.pending.action_id))
                    elif exit_kind == "stop":
                        c.manual_hold()
                    else:
                        c.drafting()
                        c.submit("新任务：打开另外一份表格")
                self.assertIsNone(c.session)
                self.assertFalse(c.tasks)
                c.execute.assert_not_called()

    def test_autonomous_watch_exists_only_while_working(self):
        """自主操作需要监测接管。暂停即关，迟到的错误不得关闭重新授权的观察。"""
        feeds = []

        def factory(source, notify):
            feed = Mock(notify=notify)
            feed.latest.side_effect = lambda **kw: frame(1)
            feed.history.return_value = ()
            feed.wait_closed.return_value = True
            feeds.append(feed)
            return feed

        c = Host(Options(SRC, once=True, operate=True, autonomous=True), factory)
        self.addCleanup(c.link.end)
        self.assertFalse(feeds)
        c.submit("帮我调整这份表")
        feeds[0].start.assert_called_once()
        with patch("nowtime.application.actions.daily.first_step", return_value=False):
            c.answer({"type": "clarify", "text": "哪几列？"})
        feeds[0].close.assert_called_once()
        self.assertIsNone(c.session.feed)
        self.assertFalse(c.session.owns(frame(1).snapshot))
        feeds[0].wait_closed.return_value = False
        c.submit("前两列")
        self.assertTrue(c.session.goal.waiting)
        self.assertEqual(len(feeds), 1)
        feeds[0].wait_closed.return_value = True
        c.submit("前两列")
        feeds[1].start.assert_called_once()
        c.link.deliver(c.session, "task_feed_error", (feeds[0], "过时故障"))
        self.assertIs(c.session.feed, feeds[1])
        c.disarm()
        feeds[1].close.assert_called_once()

    def test_input_constraints_survive_many_clarifications(self):
        c = self.host()
        c.submit("检查归档目录，保留所有原件")
        for i in range(8):
            c.answer({"type": "clarify", "text": "需要补充范围"})
            c.submit(f"第 {i} 项")
        self.assertEqual(len(c.session.dialogue), 16)
        request = c.answer({"type": "done", "text": "已核对。"})
        context = request.call_args.args[1][1]["content"]
        self.assertIn("保留所有原件", context)
        self.assertIn("第 0 项", context)

    def test_read_only_request_survives_a_short_supplement(self):
        """最初的只读意图在补充指代后仍由程序独立执行。"""
        c = self.host(operate=True)
        c.submit("只讲解如何调整设置")
        c.answer({"type": "clarify", "text": "哪一项？"})
        c.submit("自动换行")
        request = c.answer({"type": "click", "id": 1})
        self.assertIn("只读", request.call_args.args[1][0]["content"])
        self.assertIsNone(c.session)
        c.execute.assert_not_called()

    def test_context_limit_ends_instead_of_losing_a_condition(self):
        """上下文不够时不丢弃约束继续操作。"""
        c = self.host()
        c.submit("请核对" + "行" * 3900)
        for _ in range(6):
            c.answer({"type": "clarify", "text": "请补充"})
            c.submit("列" * 3900)
        self.assertIsNone(c.session)
        self.assertFalse(c.tasks)
        self.assertEqual(self.read.call_count, 6)

    def test_pause_keeps_the_question_but_cancel_releases_it(self):
        """暂停可以补充，明确取消结束目标，迟到输入不能复用旧授权。"""
        c = self.host()
        c.submit("看一下进度")
        c.direct("暂停")
        self.assertTrue(c.session.goal.waiting)
        previous = c.commands.snapshot()
        self.assertEqual(command("取消任务"), "hold")
        self.assertEqual(command("取消任务", task=True), "end")
        c.direct("取消")
        self.assertIsNone(c.session)
        self.assertIsNone(c.commands.submit(previous.session_id, "继续", continue_turn=previous.turn_id))
        c.answer({"type": "done", "text": "迟到"}).assert_not_called()
        self.read.assert_not_called()

    def test_ordinary_chat_and_alerts_keep_their_own_reply_formats(self):
        """任务追问协议不能干扰持续共享、工具通道或提醒。"""
        from nowtime.application.conversation import awareness
        for mode in ("act", "chat", "alert"):
            with self.subTest(mode=mode):
                previous, current = replace(frame(1), text="上一版"), frame(2)
                messages = awareness.messages(current, (previous,), "讲解设置", [], [], mode, True)
                self.assertNotIn('"clarify"', messages[0]["content"])
        message = awareness.messages(frame(1), (), "如何核对", [], [], "chat", False, task=True)
        self.assertIn('"clarify"', message[0]["content"])

    def test_read_only_snapshot_needs_current_source(self):
        c = self.host()
        self.read.side_effect = lambda *args: replace(frame(1), snapshot=replace(frame(1).snapshot, pid=99))
        c.submit("读一下这个窗口")
        request = c.answer({"type": "done", "text": "此内容不能发送"})
        request.assert_not_called()
        self.assertIsNone(c.session)
