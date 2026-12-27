"""显式教学、审阅、失效、跨授权和两个真实业务模块的契约。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from nowtime.application import coordination
from nowtime.application.session import ActionFence, Session, Options
from nowtime.application.skills import library, options, teaching
from nowtime.core.observation import Capability, DesktopError
from tests.apps.test_modeling import scene
from tests.support.session_frames import SRC, NODE


def browser(*values):
    f = scene()
    nodes = tuple(replace(NODE, name=name, checked=value, box=(i*40+10,20,i*40+26,36), runtime_id=(i+10,))
                  for i, (name, value) in enumerate(zip(("显示网格","自动换行"), values)))
    cap = Capability("协作浏览器","page",hash(values),"本机数据",("app_browser_checklist",), version=(1,0))
    return replace(f, snapshot=replace(f.snapshot, capabilities=(cap,), controls=nodes))


class Teaching(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.s = Session(Options(SRC, operate=True, autonomous=True),Mock(),lambda *_:self.feed)
        self.addCleanup(self.s.close)
        self.owner = Mock(session=self.s, near=False, working=False, busy=False, modal=None, pending=None,
                          action_fence=ActionFence(), deep=None, closing=False)
        self.owner.native.call = None

    def menu(self, text):
        coordination.quick(self.owner,self.s.collaboration,text)

    def test_blender_event_not_transcript(self):
        self.feed.latest.return_value = scene()
        self.menu("我来教你")
        self.assertIsNotNone(self.s.lesson)
        sample = [1,dict(shape="cylinder",radius=3,height=6,segments=48)]
        f = self.feed.latest.return_value = scene(example=sample)
        teaching.tick(self.owner,f)
        teaching.tick(self.owner,f)
        self.assertEqual(len(self.s.lesson.items),1)
        self.menu("结束示范")
        self.assertIsNone(self.s.lesson)
        flow, _, _ = self.owner.open_skills.call_args.args[0]
        self.assertEqual(flow.origin,"示范")
        self.assertEqual(flow.steps[0].action["segments"],48)
        self.assertNotIn(f.snapshot.capabilities[0].identity,str(flow.export()))
        self.owner.start.assert_not_called()

    def test_stale_events_and_unseen_shapes(self):
        old = [2,dict(shape="cube",size=1)]
        lesson = teaching.Lesson(scene(example=old).snapshot)
        lesson.observe(scene(example=old).snapshot)
        with self.assertRaises(DesktopError):
            lesson.draft()
        for f in (scene(example=[4,dict(shape="sphere",radius=1)]), scene(scale=1), scene(identity="e"*24)):
            with self.assertRaises(DesktopError):
                lesson.observe(f.snapshot)
        for forged in ([0,old[1]], [4,dict(shape="cube",size=True)], [1,dict(shape="cube",script="bogus")]):
            with self.assertRaises(DesktopError):
                scene(example=forged)

    def test_expired_or_preexisting_sample(self):
        lesson = teaching.Lesson(scene().snapshot)
        sample = [1, dict(shape="cube", size=2)]
        for f in (scene(example=sample, example_at=lesson.armed - .01),
                  scene(example=sample, example_at=lesson.armed - 3),
                  scene(example=[1, None])):
            with self.assertRaises(DesktopError):
                lesson.observe(f.snapshot)
        self.assertEqual(lesson.items, [])
        # 已过期的样例仅保留序号。新示范仍能从下一次显式动作开始。
        lesson = teaching.Lesson(scene(example=[1, None]).snapshot)
        lesson.observe(scene(example=[2, sample[1]]).snapshot)
        self.assertEqual(lesson.draft().steps[0].action["size"], 2)

    def test_browser_checked_goals_rebind_and_skip_satisfied(self):
        before, middle, after = browser(False,True),browser(True,True),browser(True,False)
        lesson = teaching.Lesson(before.snapshot)
        lesson.observe(middle.snapshot)
        lesson.observe(after.snapshot)
        skill = library.decode(lesson.draft().export())
        self.assertTrue(skill.display)
        self.assertEqual([v.checked for v in skill.steps],[True,False])
        self.assertNotIn("page",str(skill.export()))
        todo = options.goals(skill.steps,before,skill.match(before.snapshot))
        first = todo.choose(before)
        self.assertEqual(first.action,dict(type="set_checked",id=1,checked=True))
        todo.submitted(verified=True)
        second = todo.choose(replace(middle,version=2))
        self.assertEqual(second.action,dict(type="set_checked",id=2,checked=False))
        todo.submitted(verified=True)
        todo.choose(replace(after,version=3))
        self.assertTrue(todo.complete)
        other = options.goals(skill.steps,after,skill.match(after.snapshot))
        self.assertIsNone(other.choose(after))
        self.assertTrue(other.complete)

    def test_menu_ownership_cancellation_and_no_unintended_execution(self):
        self.feed.latest.return_value = browser(False,False)
        coordination.quick(self.owner,Mock(),"我来教你")
        self.assertIsNone(self.s.lesson)
        self.menu("我来教你")
        coordination.direct(self.owner, "帮我改设置")
        self.owner.start.assert_not_called()
        self.owner.open_skills.assert_not_called()
        self.menu("放弃示范")
        self.assertIsNone(self.s.lesson)
        self.menu("我来教你")
        teaching.tick(self.owner,browser(True,True))
        self.assertIsNone(self.s.lesson)
        self.owner.open_skills.assert_not_called()

    def test_unknown_replaced_renamed_or_disappearing(self):
        for change in (browser(False),browser(True,True),browser(None,False)):
            with self.assertRaises(DesktopError):
                teaching.Lesson(browser(False,False).snapshot).observe(change.snapshot)
        lesson = teaching.Lesson(browser(True).snapshot)
        changed = browser(False).snapshot
        with self.assertRaises(DesktopError):
            lesson.observe(replace(changed,controls=(replace(changed.controls[0],runtime_id=(42,)),)))
        self.feed.latest.return_value = browser(False)
        self.menu("我来教你")
        self.s.close()
        self.assertIsNone(self.s.lesson)
