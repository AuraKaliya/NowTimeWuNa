"""仅用合成语音事件、可控窗口和模拟页面回执验收收音期间的操作边界。"""

from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application import coordination
from nowtime.application.ports.actions import ActionResult
from nowtime.application.conversation.listening import ListeningPreview, VoiceTurns
from nowtime.application.ports.registry import resolve
from nowtime.application.session import ActionFence, Options, Session
from nowtime.core.observation import Activity, Capability
from tests.apps.test_modeling import scene
from tests.support.session_frames import SRC


class FirstStep(TestCase):
    words = "页面向下滚动，然后检查勾选状态"

    def setUp(self):
        self.feed, self.post = Mock(), Mock()
        self.s = Session(Options(SRC, operate=True, mic=True, autonomous=True), self.post, lambda *_: self.feed)
        self.addCleanup(self.s.close)
        self.owner = Mock(session=self.s, busy=False, pending=None, working=False, deep=None, near=True,
                          listening=True, modal=None, action_fence=ActionFence(), voice_turns=VoiceTurns())
        self.owner.native.call = None
        self.s.latest_version = 1
        self.cap = Capability("协作浏览器", "page", 1, "已勾选 4 个", ("app_browser_checklist",), version=(1, 0))
        self.plugin = resolve("actions").objects.commands["app_browser_checklist"]
        self.nav = self.s.navigation
        self.show()

    def show(self, **fields):
        """不连接浏览器，只变更独立窗口的采样。"""
        base = scene()
        snap = replace(base.snapshot, image="synthetic", capabilities=(self.cap,), **fields)
        self.feed.latest.return_value = replace(base, snapshot=snap)

    def test_gap_does_not_replay_first_step(self):
        """缺帧时终止提前动作，保留已处理的前缀直到定稿到达。"""
        self.nav.attempt = job = Mock()
        job.stop.is_set.side_effect = lambda: job.stop.set.called
        self.feed.latest.return_value = None
        self.feed.wait_reason = "画面暂时不可用"
        self.s.sample(monotonic())
        self.assertTrue(job.stop.is_set())
        self.assertEqual(self.nav.finish(self.owner, self.words), "")
        self.assertIsNone(self.nav.attempt)

    def test_dynamic_read(self):
        live = ListeningPreview(self.s)
        live.revise(self.owner, self.words)
        self.owner.panel.preview_text.assert_called_with("已勾选 4 个")
        self.feed.latest.return_value = scene()
        live.revise(self.owner, "看一下现在是什么模式再建个")
        self.assertIn("当前模式", self.owner.panel.preview_text.call_args.args[0])
        self.feed.latest.return_value = scene(mode="EDIT", ready=False)
        live.tick(self.owner, monotonic())
        self.owner.panel.preview_text.assert_called_with("")
        self.owner.launch.assert_not_called()
        self.assertEqual(self.s.dialogue, [])

    def test_live_evidence_and_candidate_are_withdrawn_on_correction(self):
        from tests.actions.test_software import learn, palette
        from nowtime.adapters.settings import Settings
        live = ListeningPreview(self.s)
        self.owner.cfg = Settings()
        self.feed.latest.return_value = scene(project=dict(users=4, linked=3, modifiers=1, arrays=1, fixed=5))
        live.revise(self.owner, "如果我改一下这里的网格")
        self.assertIn("场景内引用 3 个", live.summary)
        self.assertIn("阵列设置 5", live.summary)
        self.feed.latest.return_value = scene()
        live.tick(self.owner, monotonic())
        self.assertNotIn("场景内引用", live.summary)
        self.assertNotIn("阵列设置", live.summary)
        self.feed.latest.return_value = palette()
        self.owner.cfg.skills = [replace(learn(), name="素描").export()]
        live.revise(self.owner, "沿用素描")
        self.assertIn("待定稿", live.summary)
        live.revise(self.owner, "不，先停下")
        self.assertFalse(live.summary)
        self.owner.launch.assert_not_called()
        self.owner.open_skills.assert_not_called()
        self.assertFalse(self.s.dialogue)
        self.assertFalse(self.s.skill_run)

    def listen(self, words):
        """模拟两份先后到达的采样和稳定前缀。"""
        self.owner.voice_turns.stamp("partial", words)
        self.nav.listen(self.owner, words, monotonic() - .4)
        self.nav.listen(self.owner, words, monotonic())

    def test_explicit_scope_and_stable_prefix(self):
        self.listen(self.words)
        self.owner.launch.assert_not_called()
        self.nav.toggle(self.s)
        for text in ("页面向下滚动", "向上滚动页面，然后", "请不要" + self.words, "他说" + self.words,
                     "页面向下滚动，然后先别动", "页面向下滚动两格，然后检查", "如果" + self.words):
            self.listen(text)
        self.owner.launch.assert_not_called()
        for text in ("页面向下滚动，然后只告诉我步骤", self.words + "怎么做", self.words + "吗"):
            self.listen(text)
        self.owner.launch.assert_not_called()
        self.show(activity=Activity(False))
        self.listen(self.words)
        self.owner.launch.assert_not_called()
        self.show()
        self.listen(self.words)
        self.listen(self.words)
        self.owner.launch.assert_called_once()
        self.owner.voice_turns.stamp("partial", "页面向上滚动，然后检查")
        self.assertTrue(self.nav.attempt.stop.is_set())
        self.assertFalse(self.nav.finish(self.owner, self.words))

    def test_complete_once_and_wait_for_receipt(self):
        """用真实栅栏和协作账本，模拟后台浏览器确认滚动偏移的时点。"""
        self.nav.toggle(self.s)
        self.listen(self.words)
        worker, = self.owner.launch.call_args.args
        self.assertFalse(self.owner.action_fence.released.is_set())
        self.owner.voice_turns.stamp("final", self.words)
        self.assertFalse(self.nav.finish(self.owner, self.words))
        router = resolve("actions")
        handler = Mock(supports_early_scroll=True)

        def execute(request, context):
            context.before_write()
            return context.accepted("滚动", verified=True)

        handler.execute.side_effect = execute
        with (patch.object(self.plugin, "prepare_scroll", return_value=dict(type="scroll", steps=-1,x=500,y=600)),
              patch.object(self.plugin, "inspect", return_value=self.cap),
              patch.object(router, "select", return_value=handler),
              patch.object(router, "prepare"), patch.object(router, "describe", return_value="滚动")):
            worker()
        self.assertTrue(self.owner.action_fence.released.is_set())
        handler.execute.assert_called_once()
        job, receipt = self.post.call_args.args[-1]
        self.assertFalse(receipt.error, receipt.error)
        self.nav.deliver(self.owner, job, receipt)
        self.nav.deliver(self.owner, job, receipt)
        self.owner.direct.assert_called_once_with("检查勾选状态")

    def test_hold_after_submission_before_receipt(self):
        self.nav.toggle(self.s)
        self.listen(self.words)
        job = self.nav.attempt
        self.assertFalse(self.nav.finish(self.owner, self.words))
        coordination.direct(self.owner, "暂停")
        self.assertTrue(job.stop.is_set())
        self.assertIsNone(self.nav.attempt)
        result = ActionResult(job.action_id, "已受理", "已满足")
        self.owner.action_fence.finish(result)
        self.nav.deliver(self.owner, job, result)
        self.owner.direct.assert_not_called()
        self.owner.hold.assert_called_once()
        self.owner.panel.add.assert_called_with("已核实页面滚动了一次。", "hint")

    def test_late_stop_and_replaced_scope(self):
        self.nav.toggle(self.s)
        self.listen(self.words)
        worker, = self.owner.launch.call_args.args
        self.owner.voice_turns.supersede()
        with patch.object(self.plugin, "prepare_scroll") as prepare:
            worker()
        prepare.assert_not_called()
        self.assertTrue(self.owner.action_fence.released.is_set())
        self.assertFalse(self.nav.finish(self.owner, self.words))
        self.owner.direct.assert_not_called()
