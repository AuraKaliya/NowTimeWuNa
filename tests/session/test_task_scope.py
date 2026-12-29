"""按用户提交、模型追问、撤销、再次授权的顺序验证同一个目标。"""

import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions.execution import ActionFence
from nowtime.application.api import SessionCommands
from nowtime.application.conversation import awareness, turns
from nowtime.application.conversation.listening import VoiceTurns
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
    on_audio = Companion.on_audio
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
        self.voice_turns = VoiceTurns()
        self.mic_epoch = 0
        self.audio = Mock()
        self.audio.emit.side_effect = lambda *args: Companion.checked_audio(self, *args)
        self.listening = options.mic
        self.closing = self.near = self.busy = self.working = False
        self.want_audio = options.mic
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

    def update(self, step, relation="update"):
        """一次回复同时给出关系和下一步。"""
        return self.answer({"relation": relation, "next": step})

    def speak(self, text):
        """走实际起声、暂定与定稿入口，不打开设备。"""
        for kind, value in (("onset", True), ("partial", text[:2]), ("final", text)):
            Companion.receive_audio(self, kind, value)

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

    def test_joint_prompt_only_shows_complete_relation_objects(self):
        """各权限和暂停状态用同一解析器核对完整示例，只有可操作的更新能出现动作。"""
        kinds = {"new", "end", "pause", "progress", "ignore", "aside", "clarify", "update", "readonly"}
        decoder = json.JSONDecoder()
        for mode, autonomous in (("chat", False), ("act", False), ("act", True), ("paused", False)):
            with self.subTest(mode=mode, autonomous=autonomous):
                paused = mode == "paused"
                task = awareness.TaskContext("只读" if mode == "chat" else "自主操作" if autonomous else "逐步确认", "哪个？")
                if paused:
                    messages = awareness.paused_messages("先别动", [], task)
                else:
                    f = replace(frame(3), autonomous=autonomous)
                    messages = awareness.messages(f, (), "最下面一项", [], [], mode, True, task=task)
                prompt = messages[0]["content"]
                seen, actions = set(), set()
                while "{" in prompt:
                    start = prompt.index("{")
                    item, end = decoder.raw_decode(prompt, start)
                    prompt = prompt[end:]
                    self.assertEqual(set(item), {"relation", "next"})
                    reply, step = turns._decision(item, paused=paused)
                    seen.add(reply.kind)
                    if paused:
                        self.assertIsNone(step)
                    if step and step["type"] not in {"done", "clarify"}:
                        actions.add(reply.kind)
                self.assertEqual(seen, kinds | {"resume"} if paused else kinds)
                self.assertEqual(actions, {"update"} if mode == "act" else set())

    def test_local_relations_have_no_model_step_or_generated_progress(self):
        """本机判断进度、暂停和换目标，空下一步不能当作操作授权。"""
        for kind in ("pause", "new", "end", "progress", "ignore"):
            for paused in (True, False):
                with self.subTest(kind=kind, paused=paused):
                    result = turns._decision({"relation": kind, "next": None}, paused=paused)
                    self.assertEqual(result, (turns.Followup(kind), None))
                    for extra in ("已完成", {}, [], False, 0, {"type": "done", "text": "成功"},
                                  {"type": "click", "id": 1}):
                        with self.subTest(extra=extra), self.assertRaises(ValueError):
                            turns._decision({"relation": kind, "next": extra}, paused=paused)

    def test_reply_shape_and_phase_are_checked_before_dispatch(self):
        """区分原生空值、文字、恢复原话和操作对象，字段完整且拒绝跨状态重放。"""
        for kind in ("aside", "clarify"):
            for paused in (True, False):
                payload = {"relation": kind, "next": "  还有哪些例外？  "}
                self.assertEqual(turns._decision(payload, paused=paused),
                                 (turns.Followup(kind, "还有哪些例外？"), None))
                for bad in (" ", "文" * 601, None, 1, {"type": "click", "id": 2}):
                    with self.subTest(kind=kind, bad=bad, paused=paused), self.assertRaises(ValueError):
                        turns._decision(dict(payload, next=bad), paused=paused)
        for kind in ("update", "readonly"):
            with self.assertRaises(ValueError):
                turns._decision({"relation": kind, "next": None}, paused=False)
            self.assertEqual(turns._decision({"relation": kind, "next": None}, paused=True),
                             (turns.Followup(kind), None))
            with self.assertRaises(ValueError):
                turns._decision({"relation": kind, "next": {"type": "done", "text": "完成"}}, paused=True)
        for invalid in ({"relation": "progress", "text": "已全部完成"},
                        {"relation": "progress", "next": None, "text": "已全部完成"},
                        {"relation": "new"}, {"relation": "new", "next": "null"},
                        {"relation": "ignore", "next": None, "action": {}},
                        {"relation": "resume", "next": "请继续"},
                        {"relation": "resume", "next": {"quote": "请继续", "type": "click"}},
                        {"relation": "resume", "next": {"quote": ""}}):
            for paused in (True, False):
                with self.subTest(invalid=invalid, paused=paused), self.assertRaises(ValueError):
                    turns._decision(invalid, paused=paused)
        with self.assertRaises(ValueError):
            turns._decision({"relation": "resume", "next": {"quote": "请继续"}}, paused=False)

    def test_followup_separates_user_constraints_from_suggestions_and_receipts(self):
        """插问或追问不能改写原目标。相同原话重复出现时按轮次保留。"""
        original = "调整海报的标注，封面上的图层保持原样。"
        pending = "要用哪套配色？"
        latest = "不是第一套，改用旁边那套，描边也要"
        dialogue = [
            {"role": "user", "content": original},
            {"role": "user", "content": "保留左栏，先试第一套"},
            {"role": "assistant", "content": pending + " 已执行：打开调色板"},
            {"role": "user", "content": "另一套对比度如何？"},
            {"role": "assistant", "content": "封面也可以重配。"},
            {"role": "user", "content": latest},
        ]
        task = awareness.TaskContext("逐步确认", pending)
        active = awareness.messages(frame(1), (), latest, dialogue, [], "act", False, task=task)
        paused = awareness.paused_messages(latest, dialogue, task)
        for messages in (active, paused):
            facts = json.loads(messages[1]["content"].splitlines()[0])
            self.assertEqual(facts["初始目标与限制（用户原话）"], original)
            self.assertEqual(facts["待答问题"], pending)
            self.assertEqual(facts["本轮用户原话"], latest)
            self.assertEqual(facts["近期对话（按时间顺序）"], [
                dialogue[1], {"role": "assistant", "content": "已执行：打开调色板"}, *dialogue[3:5]])
            self.assertEqual(messages[1]["content"].count(original), 1)
        self.assertEqual(dialogue[2]["content"], pending + " 已执行：打开调色板")
        repeated = json.loads(awareness.context(original, [dialogue[0], dialogue[0]], [], task=task))
        self.assertEqual(repeated["初始目标与限制（用户原话）"], original)
        self.assertEqual(repeated["本轮用户原话"], original)
        for history in ([dialogue[0]], [dialogue[4], dialogue[0]]):
            first = json.loads(awareness.context(original, history, [], task=task))
            self.assertNotIn("初始目标与限制（用户原话）", first)

    def test_joint_reply_never_guesses_permission_from_a_naked_step(self):
        """首轮在线失败形态和混合输出均不得绕过授权校验。"""
        for raw in ('{"type":"set_checked","id":1,"checked":true}', '{"type":"done","text":"完成"}',
                    '{"type":"click","id":1}', '{"relation":"progress","next":{"type":"click","id":1}}',
                    '{"relation":"new","relation":"update","next":{"type":"click","id":1}}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                turns._decision(turns._object(raw), paused=False)

    def test_one_request_for_final_speech_and_next_action(self):
        """用户尚未说完不读屏，定稿后首个请求带最新证据，回复可直接生成待批动作。"""
        c = self.host(operate=True, mic=True)
        c.submit("在选定窗口调整显示设置，保留缩进")
        c.answer({"type": "clarify", "text": "要改哪项？"})
        c.on_audio("onset", True)
        c.on_audio("partial", "自动")
        self.assertFalse(c.tasks)
        self.assertEqual(self.read.call_count, 1)
        self.read.side_effect = lambda *_: replace(frame(2), text="新现场，自动换行未开启")
        c.on_audio("final", "打开自动换行")
        self.assertTrue(c.session.goal.deciding)
        self.assertFalse(c.session.owns(frame(2).snapshot))
        c.on_message(c.generation, "proposal", Mock())
        self.assertIsNone(c.pending)
        request = c.answer({"relation": "update", "next": {"type": "click", "id": 1}})
        request.assert_called_once()
        body = request.call_args.args[1][1]["content"]
        self.assertIn("新现场，自动换行未开启", body)
        self.assertEqual(json.loads(body.splitlines()[0])["原操作权限"], "逐步确认")
        self.assertIn("保留缩进", body)
        self.assertEqual(body.count("打开自动换行"), 1)
        self.assertEqual(body.count("要改哪项？"), 1)
        self.assertFalse(c.tasks)
        self.assertIsNotNone(c.pending)
        self.assertEqual(self.read.call_count, 2)
        c.execute.assert_not_called()

    def test_short_pause_and_final_correction_use_exactly_one_request(self):
        """同一个待答问题经历多次停顿，最终只发出一次原话，不丢最后几个字。"""
        from nowtime.application.ports.audio import FinalText

        c = self.host(operate=True, mic=True)
        c.submit("更改外观设置")
        c.answer({"type": "clarify", "text": "选什么？"})
        for kind, value in (("onset", True), ("partial", "换成浅色"), ("quiet", True),
                            ("onset", True), ("partial", "换成浅色但"), ("quiet", True)):
            Companion.receive_audio(c, kind, value)
            self.assertFalse(c.tasks)
        words = "换成浅色但先停"
        Companion.receive_audio(c, "final", FinalText(words, covers_onset=True))
        req = c.answer({"relation": "pause", "next": None})
        req.assert_called_once()
        self.assertEqual(req.call_args.args[1][-1]["content"].count(words), 1)
        self.assertTrue(c.session.goal.paused)
        self.assertFalse(c.tasks)
        c.execute.assert_not_called()

    def test_single_http_request_with_split_decision(self):
        """通过离线 HTTP 传输复核图文请求，分片中的半个动作不产生提议。"""
        import httpx
        from tests.providers.fixtures.stream import DONE, Pieces, token
        from tests.support.frames import jpeg

        c = self.host(operate=True, mic=True)
        c.submit("调整窗口显示设置")
        c.answer({"type": "clarify", "text": "具体哪项？"})
        image = jpeg("white")
        self.read.side_effect = lambda *_: replace(frame(2), image=image)
        c.speak("请开启自动换行")
        sent = []

        def receive(req):
            """只检查指定接收方、最新输入、上下文和一张已授权图片。"""
            sent.append(req)
            return httpx.Response(200, stream=Pieces(
                token('{"relation":"update","next":{"type":"click",'), token('"id":1}}'), DONE))

        client = httpx.AsyncClient
        with patch.object(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(receive), **kw)):
            run, stop, post = c.tasks.pop()
            run(stop, post)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].url.host, "example.invalid")
        body = json.loads(sent[0].content)
        self.assertEqual(body["model"], "choice")
        text, _, picture = body["messages"][-1]["content"]
        for words in ("调整窗口显示设置", "具体哪项？", "请开启自动换行"):
            self.assertEqual(text["text"].count(words), 1)
        self.assertEqual(picture["image_url"]["url"], "data:image/jpeg;base64," + image)
        self.assertIsNotNone(c.pending)
        c.execute.assert_not_called()
        self.assertFalse(c.tasks)

    def test_text_grant_rejects_unexpected_visual_capture(self):
        """模型的视觉能力不扩大用户只选控件文字的共享范围。"""
        c = Host(Options(replace(SRC, vision=False), once=True, provider=self.selected))
        self.addCleanup(c.link.end)
        c.submit("请检查选项")
        c.answer({"type": "clarify", "text": "哪一项？"})
        self.read.side_effect = lambda *_: replace(frame(2), image="unexpected")
        c.submit("换行")
        c.update({"type": "done", "text": "不应发送"}).assert_not_called()
        self.assertIsNone(c.session)

    def test_authorized_visual_followup_has_one_new_image_and_one_decision(self):
        """当前图像只随这句定稿发送，不传上次截图，不另发归属判断。"""
        from tests.support.frames import jpeg

        first, second = jpeg("red"), jpeg("blue")
        self.read.side_effect = lambda *_: replace(frame(1), image=first)
        c = self.host(mic=True)
        c.submit("说明弹窗含义")
        c.answer({"type": "clarify", "text": "想了解哪一处？"})
        self.read.side_effect = lambda *_: replace(frame(2), image=second)
        c.speak("右边那一项")
        request = c.update({"type": "done", "text": "显示未同步"})
        request.assert_called_once()
        parts = request.call_args.args[1][-1]["content"]
        self.assertEqual([p["image_url"]["url"] for p in parts if p["type"] == "image_url"],
                         ["data:image/jpeg;base64," + second])
        self.assertEqual(parts[0]["text"].count("右边那一项"), 1)
        self.assertIsNone(c.session)
        self.assertFalse(c.tasks)

    def test_continuous_input_plans_from_latest_sample_without_an_extra_read(self):
        """持续共享复用本机最新变化，定稿不再启动第二个观察或独立分类。"""
        feed = Mock()
        feed.history.return_value = (replace(frame(1), text="上一版"),)
        feed.latest.return_value = replace(frame(2), text="最新版本")
        c = Host(Options(SRC, mic=True, operate=True), lambda *_: feed)
        self.addCleanup(c.link.end)
        c.speak("勾选当前设置")
        request = c.answer({"type": "click", "id": 1})
        request.assert_called_once()
        prompt, data = request.call_args.args[1]
        self.assertNotIn('"relation"', prompt["content"])
        self.assertIn("上一版", data["content"])
        self.assertIn("最新版本", data["content"])
        self.assertIsNotNone(c.pending)
        feed.start.assert_called_once()
        feed.refresh.assert_not_called()
        self.read.assert_not_called()
        self.assertFalse(c.tasks)

    def test_clarify_twice_and_release_the_original_target(self):
        """每次补充用同一个请求核对归属和新帧。原话和追问保留到目标结束。"""
        c = self.host(mic=True)
        original = c.session
        self.assertEqual(c.commands.snapshot().observation, "等待任务")
        self.read.assert_not_called()
        c.submit("请查一下总额")
        request = c.answer({"type": "clarify", "text": "哪张表？"})
        for index, (question, supplement, step) in enumerate((
            ("哪张表？", "第二张", {"type": "clarify", "text": "哪个季度？"}),
            ("哪个季度？", "改成第三张的一季度", {"type": "done", "text": "合计 217 元"}),
        ), 1):
            self.assertEqual(request.call_args.args[0], self.selected)
            self.assertEqual(c.commands.snapshot().observation, "等待补充")
            self.assertIs(c.session, original)
            self.assertFalse(c.busy)
            with self.assertRaises(DesktopError):
                original.frame_for_turn(Event(), 0)
            self.assertEqual(self.read.call_count, index)
            self.assertIsNone(c.commands.submit(original.session_id, supplement))
            self.assertIsNone(c.commands.submit(original.session_id, supplement, expected_turn=c.generation-1))
            self.assertFalse(c.tasks)
            c.submit(supplement)
            request = c.update(step)
            request.assert_called_once()
            body = request.call_args.args[1][1]["content"]
            self.assertEqual(body.count(question), 1)
            self.assertIn("待答问题", body)
            self.assertIn("当前帧 #", body)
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
        original = c.session
        c.update({"type": "done", "text": "按宽度换行。"}, "readonly")
        self.assertTrue(original.goal.read_only)
        self.assertIsNone(c.session)
        c.execute.assert_not_called()

    def test_spoken_expansion_needs_no_click_and_does_not_consume_typing(self):
        """改口、回答与追加同类对象直接进入原目标，未发送的打字保持原样。"""
        c = self.host(operate=True, mic=True)
        c.speak("核对雾松的尺寸，保留注释")
        c.answer({"type": "clarify", "text": "选哪一层？"})
        c.panel.entry.toPlainText.return_value = "还没写完的备注"
        c.panel.entry.reset_mock()
        c.session.goal.attempts = 2
        c.speak("第二层，第三层也一起核对")
        self.assertTrue(c.busy)
        self.assertEqual(self.read.call_count, 1)
        original = c.session
        check = c.update({"type": "done", "text": "两层尺寸相同。"})
        check.assert_called_once()
        self.assertEqual(check.call_args.args[0], self.selected)
        body = check.call_args.args[1][1]["content"]
        self.assertIn("选哪一层", body)
        self.assertIn("保留注释", body)
        self.assertIn("当前帧 #", body)
        self.assertNotIn("还没写完", body)
        self.assertEqual(original.goal.attempts, 2)
        c.panel.entry.clear.assert_not_called()
        c.panel.entry.setPlainText.assert_not_called()
        self.assertIn("第三层也一起核对", check.call_args.args[1][1]["content"])
        self.assertEqual(self.read.call_count, 2)
        self.assertIsNone(c.session)

    def test_voice_correction_retires_inflight_request(self):
        """起声阻止旧观察，定稿直接驱动重新判断和取帧。"""
        c = self.host(operate=True, mic=True)
        c.direct("调整当前文档")
        c.speak("改为第二章")
        c.answer({"type": "done", "text": "过期"}).assert_not_called()
        self.read.assert_not_called()
        c.update({"type": "clarify", "text": "要读标题吗？"})
        self.assertTrue(c.session.goal.waiting)
        c.direct("结束任务")
        self.assertIsNone(c.session)
        self.assertEqual(self.read.call_count, 1)

    def test_explicit_pause_survives_answers_and_needs_a_real_resume(self):
        """已答复问题也不能解除暂停。恢复必须能在本轮原话中找到依据。"""
        c = self.host(operate=True, mic=True)
        c.submit("把片段裁到十五秒")
        c.answer({"type": "clarify", "text": "保留哪一段？"})
        c.speak("先别动")
        self.assertTrue(c.session.goal.paused)
        c.speak("保留最后一段")
        check = c.answer({"relation": "update", "next": None})
        facts = json.loads(check.call_args.args[1][1]["content"])
        self.assertTrue(facts["用户明确暂停"])
        self.assertEqual(facts["待答问题"], "保留哪一段？")
        self.assertTrue(c.session.goal.paused)
        self.assertFalse(c.session.goal.question)
        c.speak("再把旁白保留")
        c.answer({"relation": "resume", "next": {"quote": "现在恢复"}})
        self.assertTrue(c.session.goal.paused)
        self.assertFalse(c.tasks)
        self.assertEqual(self.read.call_count, 1)
        c.speak("可以按刚才说的做了")
        c.answer({"relation": "resume", "next": {"quote": "可以按刚才说的做了"}})
        self.assertTrue(c.session.goal.active)
        request = c.answer({"type": "clarify", "text": "片尾字幕保留吗？"})
        self.assertEqual(self.read.call_count, 2)
        context = request.call_args.args[1][1]["content"]
        self.assertIn("保留最后一段", context)
        self.assertIn("再把旁白保留", context)

    def test_aside_and_conflict_do_not_reactivate_or_rewrite_permission(self):
        """等待对象时插问进度、询问影响和处理冲突可以读当前现场，不能执行或永久收窄主目标。"""
        c = self.host(operate=True, mic=True)
        c.submit("整理周报，别动归档页")
        c.answer({"type": "clarify", "text": "要整理哪些页？"})
        for utterance, reply in [
            ("进展怎么样了", {"relation": "progress", "next": None}),
            ("这会改变颜色吗？", {"relation": "aside", "next": "样式暂时无法核实。"}),
            ("唔", {"relation": "ignore", "next": None}),
        ]:
            c.speak(utterance)
            c.answer(reply)
            self.assertFalse(c.session.goal.read_only)
            self.assertEqual(c.session.goal.question, "要整理哪些页？")
            self.assertFalse(c.tasks)
        c.speak("归档页也整理")
        c.answer({"relation": "clarify", "next": "原来要求保留归档页，现在也要改吗？"})
        self.assertEqual(self.read.call_count, 5)
        self.assertFalse(c.session.goal.active)
        c.speak("不动归档，只整理当月的")
        check = c.update({"type": "click", "id": 1})
        self.assertIn("原来要求保留归档页", check.call_args.args[1][1]["content"])
        self.assertIsNotNone(c.pending)
        self.assertEqual(self.read.call_count, 6)
        c.execute.assert_not_called()

    def test_spoken_change_cannot_approve_old_or_new_step(self):
        """声音立即拦下旧候选。新候选仍按原设置独立批准。"""
        c = self.host(operate=True, mic=True)
        c.submit("调整当前样式")
        c.answer({"type": "click", "id": 1})
        old = c.pending.action_id
        c.on_audio("onset", True)
        self.assertIsNone(c.pending)
        self.assertFalse(c.commands.approve(old))
        c.on_audio("final", "把相邻的样式一起调整")
        c.update({"type": "click", "id": 1})
        self.assertIsNotNone(c.pending)
        self.assertNotEqual(c.pending.action_id, old)
        self.assertFalse(c.commands.approve(old))
        c.execute.assert_not_called()
        self.assertTrue(c.commands.approve(c.pending.action_id))
        c.execute.assert_called_once()

    def test_late_decision_cannot_replace_more_recent_correction_or_pause(self):
        """上一句的回复晚到，不能唤醒旧目标或覆盖最新要求。"""
        c = self.host(mic=True)
        c.submit("核对包装上的编号")
        c.answer({"type": "clarify", "text": "哪一组？"})
        c.speak("蓝色组，保留前缀")
        old = c.generation
        c.speak("换成绿色组")
        c.on_message(old, "followup", turns.Followup("update"))
        c.answer({}).assert_not_called()
        self.assertEqual(self.read.call_count, 1)
        request = c.update({"type": "clarify", "text": "还要核对后缀吗？"})
        body = request.call_args.args[1][1]["content"]
        self.assertIn("保留前缀", body)
        self.assertIn("换成绿色组", body)
        c.on_message(old, "followup", turns.Followup("new"))
        self.assertTrue(c.session.goal.waiting)
        c.speak("停一下，后缀也保留，先别动")
        c.answer({"relation": "pause", "next": None})
        self.assertTrue(c.session.goal.paused)
        self.assertFalse(c.tasks)
        self.assertEqual(self.read.call_count, 3)

    def test_local_progress_and_new_goal_are_applied_once(self):
        """进度从本机回答，换目标要真正释放原授权并给出重新选择范围的提示。"""
        c = self.host(operate=True, mic=True)
        c.submit("整理这批插图，保留原文件")
        c.answer({"type": "clarify", "text": "需要哪种格式？"})
        original = c.session
        c.speak("已经完成多少了")
        c.answer({"relation": "progress", "next": None}).assert_called_once()
        self.assertIs(c.session, original)
        self.assertEqual(original.goal.question, "需要哪种格式？")
        self.assertIn("还没有发起操作", c.panel.add.call_args.args[0])
        self.assertFalse(c.tasks)
        c.speak("先换个事情，帮我统计这段文字的字数")
        c.answer({"relation": "new", "next": None}).assert_called_once()
        self.assertIsNone(c.session)
        self.assertTrue(original.closed.is_set())
        self.assertFalse(original.dialogue)
        self.assertEqual(self.read.call_count, 3)
        self.assertIn("重新选择范围", c.panel.add.call_args.args[0])
        self.assertFalse(c.tasks)
        c.execute.assert_not_called()

    def test_new_goal_and_malformed_routes_cannot_use_original_source(self):
        """已授权现场可读，换目标和不合法回复不能执行、转移范围或批准动作。"""
        action = {"type": "click", "id": 1}
        for reply in ({"relation": "end", "next": None}, action,
                      {"relation": "update"}, {"relation": "update", "next": action, "window": 999},
                      {"relation": "resume", "next": {"quote": []}}, {"relation": "aside", "next": ""},
                      {"relation": "update", "next": [action]}, {"relation": "readonly", "next": action},
                      *({"relation": kind, "next": action} for kind in ("pause", "new", "end", "aside", "ignore"))):
            with self.subTest(reply=reply):
                self.read.reset_mock()
                c = self.host(operate=True, mic=True)
                c.submit("校对文档")
                c.answer({"type": "clarify", "text": "哪一段？"})
                original = c.session
                c.speak("算了，查一下明天的日程")
                c.answer(reply)
                self.assertIsNone(c.session)
                self.assertTrue(original.closed.is_set())
                self.assertFalse(original.dialogue)
                self.assertFalse(c.tasks)
                self.assertEqual(self.read.call_count, 2)
                c.execute.assert_not_called()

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
        self.assertTrue(c.session.goal.deciding)
        self.assertFalse(c.session.owns(frame(1).snapshot))
        self.assertEqual(len(feeds), 1)
        feeds[0].wait_closed.return_value = True
        c.answer({}).assert_not_called()
        feeds[0].wait_closed.assert_any_call(1.5)
        feeds[1].start.assert_called_once()
        c.link.deliver(c.session, "task_feed_error", (feeds[0], "过时故障"))
        self.assertIs(c.session.feed, feeds[1])
        # 多轮约束不能被仅解析末句的本机捷径跳过。
        with patch("nowtime.application.actions.daily.first_step", return_value=False) as shortcut:
            request = c.update({"type": "clarify", "text": "是否保留公式？"})
        shortcut.assert_not_called()
        body = request.call_args.args[1][1]["content"]
        self.assertIn("帮我调整这份表", body)
        self.assertIn("前两列", body)
        c.disarm()
        feeds[1].close.assert_called_once()

    def test_read_only_aside_can_observe_once_without_rearming_autonomy(self):
        """临时讲解只取一帧，答完保留待答问题和之前的操作范围。"""
        feed = Mock()
        feed.wait_closed.return_value = True
        feed.latest.side_effect = lambda **kw: frame(1)
        feed.history.return_value = ()
        host = Host(Options(SRC, once=True, operate=True, autonomous=True), lambda *_: feed)
        self.addCleanup(host.link.end)
        host.submit("帮我调整这份文档")
        with patch("nowtime.application.actions.daily.first_step", return_value=False):
            host.answer({"type": "clarify", "text": "要调整哪里？"})
        host.submit("只讲解如何调整设置")
        self.assertIsNone(host.session.feed)
        request = host.answer({"relation": "aside", "next": "在格式菜单里调整。"})
        self.read.assert_called_once()
        self.assertIn("只读", request.call_args.args[1][0]["content"])
        self.assertFalse(host.session.goal.read_only)
        self.assertEqual(host.session.goal.question, "要调整哪里？")
        feed.start.assert_called_once()
        host.execute.assert_not_called()

    def test_autonomous_followup_rejects_replaced_source_and_invalid_step_without_retry(self):
        """观察流与单帧同样复核窗口身份，格式错误不能启动第二轮模型修复。"""
        for changed in (True, False):
            with self.subTest(changed=changed):
                def factory(source, notify):
                    feed = Mock()
                    feed.wait_closed.return_value = True
                    feed.history.return_value = ()
                    feed.latest.side_effect = lambda **kw: frame(1)
                    return feed

                host = Host(Options(SRC, once=True, operate=True, autonomous=True), factory)
                self.addCleanup(host.link.end)
                host.submit("设置图层可见性")
                with patch("nowtime.application.actions.daily.first_step", return_value=False):
                    host.answer({"type": "clarify", "text": "哪一层？"})
                host.submit("第三层")
                if changed:
                    host.session.feed.latest.side_effect = lambda **kw: replace(
                        frame(2), snapshot=replace(frame(2).snapshot, pid=91))
                request = host.update({"type": "key", "key": "home"})
                self.assertEqual(request.call_count, 0 if changed else 1)
                self.assertIsNone(host.session)
                self.assertFalse(host.tasks)
                host.execute.assert_not_called()

    def test_no_new_capture_if_old_observer_has_not_exited(self):
        """改成只读也要等旧观察退出，不能重叠读屏或复用旧帧。"""
        feed = Mock()
        feed.wait_closed.return_value = False
        host = Host(Options(SRC, once=True, operate=True, autonomous=True), lambda *_: feed)
        self.addCleanup(host.link.end)
        host.submit("把新列补齐")
        host.on_message(host.generation, "clarify", "哪一列？")
        host.submit("只讲一下右边那列")
        host.answer({"type": "done", "text": "过时"}).assert_not_called()
        host.answer({}).assert_not_called()
        self.assertIsNone(host.session)
        feed.wait_closed.assert_any_call(1.5)
        self.read.assert_not_called()
        self.assertFalse(host.tasks)

    def test_followup_rechecks_source_before_disclosing_the_new_frame(self):
        """同一窗口句柄被替换时，禁止发出整个请求。"""
        c = self.host(mic=True)
        c.submit("核对两个样品")
        c.answer({"type": "clarify", "text": "哪些样品？"})
        self.read.side_effect = lambda *_: replace(frame(2), snapshot=replace(frame(2).snapshot, pid=74))
        c.speak("最左边和中间的")
        c.answer({"type": "done", "text": "不应触发"}).assert_not_called()
        self.assertIsNone(c.session)
        self.assertEqual(self.read.call_count, 2)
        c.execute.assert_not_called()

    def test_input_constraints_survive_many_clarifications(self):
        c = self.host()
        c.submit("检查归档目录，保留所有原件")
        for i in range(8):
            (c.answer if i == 0 else c.update)({"type": "clarify", "text": "需要补充范围"})
            c.submit(f"第 {i} 项")
        self.assertEqual(len(c.session.dialogue), 17)
        request = c.update({"type": "done", "text": "已核对。"})
        context = request.call_args.args[1][1]["content"]
        self.assertIn("保留所有原件", context)
        self.assertIn("第 0 项", context)

    def test_read_only_request_survives_a_short_supplement(self):
        """最初的只读意图在补充指代后仍由程序独立执行。"""
        c = self.host(operate=True)
        c.submit("只讲解如何调整设置")
        c.answer({"type": "clarify", "text": "哪一项？"})
        c.submit("自动换行")
        request = c.update({"type": "click", "id": 1})
        self.assertIn("只读", request.call_args.args[1][0]["content"])
        self.assertIsNone(c.session)
        c.execute.assert_not_called()

    def test_context_limit_ends_instead_of_losing_a_condition(self):
        """上下文不够时不丢弃约束继续操作。"""
        c = self.host()
        c.submit("请核对" + "行" * 3900)
        for i in range(6):
            (c.answer if i == 0 else c.update)({"type": "clarify", "text": "请补充"})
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
        self.assertIsNone(c.commands.submit(previous.session_id, "继续", expected_turn=previous.turn_id))
        c.answer({"type": "done", "text": "迟到"}).assert_not_called()
        self.read.assert_not_called()

    def test_ordinary_chat_and_alerts_keep_their_own_reply_formats(self):
        """任务追问协议不能干扰持续共享、工具通道或提醒。"""
        for mode in ("act", "chat", "alert"):
            with self.subTest(mode=mode):
                previous, current = replace(frame(1), text="上一版"), frame(2)
                messages = awareness.messages(current, (previous,), "讲解设置", [], [], mode, True)
                self.assertNotIn('"clarify"', messages[0]["content"])
        message = awareness.messages(frame(1), (), "如何核对", [], [], "chat", False, task=awareness.TaskContext("只读"))
        self.assertIn('"clarify"', message[0]["content"])

    def test_read_only_snapshot_needs_current_source(self):
        c = self.host()
        self.read.side_effect = lambda *args: replace(frame(1), snapshot=replace(frame(1).snapshot, pid=99))
        c.submit("读一下这个窗口")
        request = c.answer({"type": "done", "text": "此内容不能发送"})
        request.assert_not_called()
        self.assertIsNone(c.session)
