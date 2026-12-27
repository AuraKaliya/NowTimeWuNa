"""独立软件的当前来源、接口证据和可见范围。"""

from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import experience
from nowtime.application import coordination
from nowtime.application.session import Session, Options
from nowtime.application.skills import controls, discovery, library, references, teaching
from nowtime.core.observation import Activity, DesktopError, Software
from tests.support.session_frames import NODE, SRC, frame


def canvas(number=1, **kwargs):
    """仅提供可读控件，没有软件插件。"""
    f = frame(number)
    software = Software("画纸", (2, 1), "a" * 64, (SRC.hwnd, SRC.pid, 33), True)
    snap = replace(f.snapshot, software=software, coverage="可见范围", activity=Activity(True))
    return replace(f, snapshot=replace(snap, **kwargs))


class Discovery(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.s = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: self.feed)
        self.addCleanup(self.s.close)
        note = references.Reference("样例 SDK", "画纸", "2", steps="教程里写着 API")
        self.cfg = SimpleNamespace(skills=[], references=[asdict(note), asdict(replace(note, version="3"))])
        self.owner = Mock(session=self.s, cfg=self.cfg)

    def test_offline_clues_never_enable_a_command(self):
        self.feed.latest.return_value = f = canvas()
        report = coordination.local_answer(self.owner, "查看软件能力")
        for word in ("画纸", "2.1", "通用控件", "1 项", "资料 1 条", "API", "SDK", "仅供查阅"):
            self.assertIn(word, report)
        self.assertNotIn("a" * 64, report + str(f.snapshot) + f.snapshot.text)
        self.assertEqual(f.snapshot.capabilities, ())
        self.assertNotIn("SDK", self.s.collaboration.encode(f.snapshot))

    def test_missing_partial_unknown_and_busy(self):
        f = canvas(coverage="部分", activity=None)
        unknown = replace(f.snapshot.software, version=())
        report = discovery.profile(self.owner, replace(f.snapshot, software=unknown))
        for word in ("版本未知", "资料 0 条", "遗漏", "暂缓写入"):
            self.assertIn(word, report)
        self.assertIn("未核实", discovery.profile(self.owner, replace(f.snapshot, software=None)))

    def test_shared_project_and_generic_notes_are_drafts_only(self):
        from tests.apps.test_modeling import scene
        numbers = dict(linked=5, users=5, arrays=1, fixed=7, modifiers=2)
        self.feed.latest.return_value = f = scene(project=numbers, count=5)
        self.owner.action_fence.released.is_set.return_value = True
        self.owner.action_fence.finished_at = 0
        self.owner.closing = False
        self.assertIn("5 个物体直接引用", discovery.profile(self.owner, f.snapshot))
        coordination.quick(self.owner, self.s.collaboration, "整理工程经验")
        note = self.owner.open_references.call_args.kwargs["suggested"]
        self.assertIn("固定数量 7", note.purpose)
        self.assertEqual(note.source, "工程观察")
        self.assertIn("共享网格", note.steps)
        self.assertEqual(self.s.collaboration.encode(f.snapshot),
                         self.s.collaboration.encode(scene(count=5).snapshot))
        self.assertEqual(len(self.cfg.references), 2)
        self.owner.start.assert_not_called()
        other = discovery.notes(palette().snapshot)
        self.assertIn("涟漪强度", other.purpose)
        self.assertNotIn("保留边缘", other.text())
        self.assertNotIn("fixture", other.text())
        with self.assertRaises(DesktopError):
            discovery.notes(scene().snapshot)

    def test_binding_only_for_fixed_programs(self):
        snap = canvas().snapshot
        with patch.object(experience, "_binding", return_value=None):
            self.assertIsNone(experience.identify(snap))
        for name, allowed in (("画纸", True), ("Blender", False)):
            with patch.object(experience, "_binding", return_value=((33, name), (2, 1), "b"*64)), \
                 patch("nowtime.adapters.apps.browser.controls.is_browser", return_value=False), \
                 patch("nowtime.adapters.apps.explorer.controls.explorer", return_value=False):
                self.assertEqual(experience.identify(snap).generic, allowed)


def palette(number=1, value=12, checked=False, *, fresh=False, **kw):
    """改变顺序、对象、几何位置和运行编号。保留一项不可修改的状态。"""
    slider = replace(NODE, name="涟漪强度", role=50015, checked=None, range_value=value, runtime_id=(97,),
                     box=(22, 6, 93, 24))
    protected = replace(NODE, name="保留边缘", enabled=False, runtime_id=(34,), box=(100, 6, 125, 30))
    nodes = (slider, replace(NODE, checked=checked), protected)
    if fresh:
        nodes = tuple(replace(n, runtime_id=(i+407,), box=(30*i, 62, 30*i+23, 80))
                      for i, n in enumerate(reversed(nodes)))
    return replace(canvas(number, controls=nodes, **kw), autonomous=True)


def learn():
    lesson = teaching.Lesson(palette().snapshot)
    for i, value in enumerate((20, 45, 65), 2):
        lesson.observe(palette(i, value).snapshot)
    lesson.observe(palette(5, 65, True).snapshot)
    return lesson.draft()


class GenericLessons(TestCase):
    def test_coalesce_rebind_and_skip(self):
        skill = library.decode(learn().export())
        self.assertTrue(skill.generic)
        self.assertEqual([x.value for x in skill.steps], [65, True])
        for term in ("fixture", "runtime_id", "保留边缘", "pid", "hwnd", "box"):
            self.assertNotIn(term, str(skill.export()))
        f = palette(fresh=True)
        app = replace(f.snapshot.software, instance=(8, 55, 99))
        other = replace(f.snapshot, hwnd=8, pid=55, software=app)
        self.assertEqual(skill.match(other).software, app)
        self.assertEqual(skill.adjust(other, "61.5").steps[0].value, 61.5)
        with self.assertRaises(DesktopError):
            skill.adjust(other, "NaN")
        f = palette(value=65, checked=True, fresh=True)
        task = controls.goals(skill.steps, f, skill.match(f.snapshot))
        self.assertIsNone(task.choose(f))
        self.assertTrue(task.complete)

    def test_unique_expansion_and_no_ambiguous_source(self):
        node = replace(NODE, role=50024, name="小组乙", expanded=False, checked=None)
        original = canvas(controls=(node,)).snapshot
        lesson = teaching.Lesson(original)
        lesson.observe(canvas(controls=(replace(node, expanded=True),)).snapshot)
        self.assertEqual(lesson.draft().steps[0].intent()["type"], "expand")
        for controls_ in ((node, node), (replace(node, name="API_key=xyz"),), (replace(node, blocked=True),),
                          (replace(node, runtime_id=()),), (replace(node, enabled=False),)):
            with self.assertRaises(DesktopError):
                teaching.Lesson(replace(original, controls=controls_))

    def test_must_not_infer_multiple_changes_or_forge_authority(self):
        f = palette()
        skill = learn()
        for row in (dict(coverage="未知"), dict(coverage="部分"), dict(software=None),
                    dict(software=replace(f.snapshot.software, generic=False)),
                    dict(software=replace(f.snapshot.software, build="f"*64)), dict(activity=Activity(False)),
                    dict(controls=f.snapshot.controls * 2)):
            with self.assertRaises(DesktopError):
                skill.match(replace(f.snapshot, **row))
        for candidate in (palette(2, 33, True), palette(2, 33, fresh=True), palette(2, title="另一个窗口")):
            with self.assertRaises(DesktopError):
                teaching.Lesson(f.snapshot).observe(candidate.snapshot)
        for forgery in (dict(role=50030), dict(value=False), dict(value=float("inf")), dict(command="type"),
                        dict(label="密码"), dict(version=[True, 1]), dict(build="")):
            entry = skill.export()
            entry["steps"][0].update(forgery)
            with self.assertRaises(DesktopError):
                library.decode(entry)
        with self.assertRaises(DesktopError):
            library.decode(dict(skill.export(), origin="操作"))

    def test_missing_receipt_takeover_and_collateral_change(self):
        s, f = learn(), palette()
        for change in ("丢回执", "已接管", "副作用", "换实例"):
            task = controls.goals(s.steps, f, s.match(f.snapshot))
            self.assertEqual(task.choose(f).action["value"], 65)
            task.submitted()
            g = palette(2, 12 if change == "丢回执" else 65)
            snap = g.snapshot
            if change == "副作用":
                snap = replace(snap, controls=(*snap.controls[:2], replace(snap.controls[2], checked=True)))
            if change == "已接管":
                snap = replace(snap, activity=Activity(True, entered=((SRC.hwnd, g.created),)))
            if change == "换实例":
                snap = replace(snap, software=replace(snap.software, instance=(SRC.hwnd, SRC.pid, 77)))
            self.assertIsNone(task.choose(replace(g, snapshot=snap)))
            self.assertFalse(task.complete)

    def test_reviewed_substitution_and_composition(self):
        s = learn()
        one = replace(s, steps=s.steps[:1])
        two = replace(s, steps=s.steps[1:])
        joint = library.combine(one, two)
        f = palette()
        snap = replace(f.snapshot, controls=(replace(f.snapshot.controls[0], name="柔化程度"), *f.snapshot.controls[1:]))
        revised = joint.retarget(snap, 0, "柔化程度")
        self.assertEqual(revised.steps[0].label, "柔化程度")
        self.assertEqual(joint.steps[0].label, "涟漪强度")
        revised.match(snap)
        with self.assertRaises(DesktopError):
            joint.retarget(snap, 0, "自动换行")
        with self.assertRaises(DesktopError):
            library.combine(one, one)
        with self.assertRaises(DesktopError):
            library.combine(one, replace(two, steps=(replace(two.steps[0], build="0"*64),)))

    def test_unknown_sibling_blocks_whole_group_in_both_directions(self):
        """即使目标标识、数目和布局一样，未读到状态也不能视为保留成功。"""
        f = palette()
        slider, toggle, other = f.snapshot.controls
        missing = replace(f.snapshot, controls=(slider, replace(toggle, checked=None), other))
        for before, after in ((f.snapshot, missing), (missing, f.snapshot)):
            with self.assertRaises(DesktopError):
                teaching.Lesson(before).observe(after)
        skill = learn()
        task = controls.goals(skill.steps, f, skill.match(f.snapshot))
        self.assertIsNone(task.choose(replace(f, version=2, snapshot=missing)))
        self.assertIsNone(task.choose(replace(f, version=3)))
        self.assertFalse(task.complete)

    def test_recheck_partial_or_newly_unknown_before_write(self):
        f = palette()
        skill = learn()
        task = controls.goals(skill.steps, f, skill.match(f.snapshot))
        planned = task.choose(f)
        self.assertIsNotNone(planned)
        session = Mock(worklist=task)
        session.closed.is_set.return_value = False
        slider, toggle, other = f.snapshot.controls
        for change in (dict(coverage="部分"), dict(controls=(slider, replace(toggle, checked=None), other))):
            session.feed.latest.return_value = replace(f, version=2, snapshot=replace(f.snapshot, **change))
            with self.assertRaises(DesktopError):
                task.validate(session, planned)
