"""只用合成状态和开放名称，隔离真实 Blender 与云端。"""

from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from nowtime.adapters.apps.blender import features, handler
from nowtime.adapters.apps.blender.nowtime_blender import feature_geometry
from nowtime.application.actions import worklist
from nowtime.application.conversation import awareness, turns
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, DesktopError
from nowtime.core.profiles import Provider
from tests.apps.test_blender import state
from tests.support.session_frames import frame

BASE = dict(id="卷筒7", kind="revolve", profile=[[0, .41], [.83, .41], [1, .48]], wall=.045, base=.08)
RIB = dict(id="Fin", kind="arc", anchor=BASE["id"], angle=35, lo=.17, hi=.72, radius=.043, reach=.37)


def observed(*specs, version=1, **kw):
    """每次用全新插件采样，身份标识不写入模型。"""
    data = state(writable=False, version=[5, 2], parts=[[20041+i, v] for i, v in enumerate(specs)],
                 revision=version, count=3+len(specs), ready=True, scale=1.)
    cap = handler._decode({**data, **kw})
    f = frame(version)
    snap = replace(f.snapshot, activity=Activity(True), capabilities=(cap,))
    return replace(f, snapshot=snap, autonomous=True)


def item(spec, *refs):
    """仅给出业务目标，不包含执行命令。"""
    feat = dict(spec)
    return dict(id=feat.pop("id"), requires=list(refs), feature=feat)


def plan(*items):
    return dict(type="goals", items=list(items))


class FeatureGoals(TestCase):
    def test_joint_decision_uses_one_call_and_binds_by_new_frame(self):
        first = observed()
        question = "按刚才的说明继续，加一个支撑。"
        task = awareness.TaskContext("自主操作", question)
        answer = dict(relation="update", next=plan(item(BASE), item(RIB, BASE["id"])))
        events = []
        with patch.object(turns.providers, "stream", return_value=[json.dumps(answer)]) as send:
            turns.live(Provider("固定", "", "", ""), first, (), question, [], [], "act", Event(),
                       lambda *p: events.append(p), task=task)
        send.assert_called_once()
        self.assertIn("revolve", send.call_args.args[1][0]["content"])
        decision = events[-1][1]
        self.assertEqual(decision.kind, "update")
        kind, goals = decision.outcome
        self.assertEqual(kind, "proposal")
        start = goals.choose(first)
        self.assertEqual(features.unpack(start.action), BASE)
        router = resolve("actions")
        router.bind(ActionRequest(start, True), first.snapshot)
        goals.submitted()
        self.assertIsNone(goals.choose(observed(version=2)))
        self.assertFalse(goals.complete)
        second = goals.choose(observed(BASE, version=3))
        self.assertEqual(features.unpack(second.action), RIB)
        goals.submitted(verified=True)
        self.assertIsNone(goals.choose(observed(BASE, RIB, version=4)))
        self.assertTrue(goals.complete)
        self.assertIn("腔深", goals.status())

    def test_preflight_all_goals_or_none(self):
        for proposal in (plan(item(BASE), item(RIB)), plan(item(BASE, RIB["id"]), item(RIB)),
                         plan(item(BASE), item(BASE)), plan(item(BASE), item(dict(RIB, lo=True), BASE["id"])),
                         plan(item(BASE), item(dict(RIB, radius=.33), BASE["id"])),
                         plan(item(dict(BASE, profile=[[0, 1], [0, .6]]))),
                         plan(item(dict(BASE, wall=float("nan")))), plan(item(dict(BASE, script="bad"))),
                         plan(item(BASE), item(dict(RIB, anchor="外部对象"), BASE["id"])),
                         plan(item(BASE), item(dict(RIB, angle=float("inf")), BASE["id"])),
                         plan(item(BASE), item(dict(RIB, hi=.99), BASE["id"])),
                         plan(dict(item(BASE), extra=True)), plan(*[item(BASE)]*5)):
            with self.subTest(proposal=proposal), self.assertRaises(DesktopError):
                worklist.from_model(observed(), proposal)

    def test_grant_and_identity_cannot_be_forged(self):
        f = observed()
        proposed = plan(item(BASE))
        for absent in (replace(f, autonomous=False), observed(ready=False), observed(parts=None, modeling=True),
                       replace(f, snapshot=replace(f.snapshot, activity=Activity(False)))):
            with self.assertRaises(DesktopError):
                worklist.from_model(absent, proposed)
        with self.assertRaises(DesktopError):
            turns.proposal(f.snapshot, dict(type=features.COMMAND, feature=features._encode(BASE)), autonomous=True)
        for state_now in (observed(identity="d"*24, version=2), observed(scale=.01, version=2),
                          observed(ready=False, version=2)):
            task = worklist.from_model(f, proposed)
            self.assertIsNone(task.choose(state_now))
        with self.assertRaises(DesktopError):
            observed(BASE, RIB, parts=[[12, BASE], [12, RIB]])

    def test_adjust_protects_other_parameters_and_existing_ids(self):
        f = observed(BASE, RIB)
        guide, facts = worklist.guidance(f, False)
        self.assertNotIn("20041", guide + str(facts))
        self.assertEqual(facts, [BASE, RIB])
        change = dict(id="Fin", kind="adjust", fields=dict(reach=.44))
        task = worklist.from_model(f, plan(item(change)))
        bound = task.choose(f)
        self.assertEqual(features.unpack(bound.action), change)
        before = f.snapshot.capabilities[0]
        adjusted = dict(RIB, reach=.44)
        for other in (observed(BASE, dict(adjusted, angle=33), version=2),
                      observed(BASE, adjusted, version=2, parts=[[234, BASE], [20042, adjusted]])):
            self.assertFalse(features.confirmed(before, other.snapshot.capabilities[0], change))
        task.submitted()
        task.choose(observed(BASE, adjusted, version=2))
        self.assertTrue(task.complete)
        for bad in (dict(anchor="x"), dict(reach=.37), dict(reach=False), dict(profile=[[0, 1], [1, .2]])):
            with self.assertRaises(DesktopError):
                worklist.from_model(f, plan(item(dict(change, fields=bad))))

    def test_closed_surface_winding_and_depth(self):
        for spec in (BASE, RIB, dict(RIB, kind="branch", hi=.85, reach=.74, tip=.036)):
            vertices, faces = feature_geometry(spec, BASE)
            edges = [(i, face[(j+1) % len(face)]) for face in faces for j, i in enumerate(face)]
            self.assertEqual(len(edges), len(set(edges)))
            self.assertEqual(set(edges), {(j, i) for i, j in edges})
            self.assertEqual(len(vertices), len(set(vertices)))
            if spec == BASE:
                self.assertAlmostEqual(vertices[-1][2], BASE["base"])
                self.assertGreater(max(p[2] for p in vertices)-vertices[-1][2], .9)

    def test_taper_to_small_positive_outlet_and_minimum(self):
        branch = dict(RIB, kind="branch", radius=.09, hi=.95, reach=.75, tip=.027)
        f = observed(BASE, branch)
        for size in (.0243, .005):
            task = worklist.from_model(f, plan(item(dict(id="Fin", kind="adjust", fields=dict(tip=size)))))
            self.assertEqual(features.unpack(task.choose(f).action)["fields"], dict(tip=size))
        for size in (0, .001, .5):
            with self.assertRaises(DesktopError):
                worklist.from_model(f, plan(item(dict(id="Fin", kind="adjust", fields=dict(tip=size)))))

    def test_appearance_strictly_read_only(self):
        provider = Provider("固定", "", "", "", True)
        with patch.object(turns.providers, "stream", return_value=['{"verdict":"unclear","evidence":"遮挡"}']) as send:
            self.assertEqual(turns.review_appearance(provider, "检查", ("A", "B"), Event())["verdict"], "unclear")
            send.assert_called_once()
            with self.assertRaises(ValueError):
                turns.review_appearance(provider, "检查", (), Event())
            stop = Event()
            stop.set()
            self.assertIsNone(turns.review_appearance(provider, "检查", ("A",), stop))
            send.assert_called_once()
            send.return_value = ['{"verdict":"consistent","evidence":"良好","action":{"type":"click","id":1}}']
            with self.assertRaises(ValueError):
                turns.review_appearance(provider, "检查", ("A",), Event())
        self.assertRaises(DesktopError, worklist.from_model, observed(), dict(plan(item(BASE)), review=True))

    def test_final_view_can_only_finish_and_late_evidence_cannot_replace_new_state(self):
        from nowtime.application import coordination
        owner = Mock(question="查看整体外观", stop=Event())
        owner.session.closed = Event()
        owner.session.owns.return_value = True
        owner.session.options.provider = Provider("固定", "", "", "", True)
        f = replace(observed(BASE), image="合成证据")
        owner.session.feed.latest.return_value = f
        owner.work.side_effect = lambda run: run(owner.stop, owner.post)
        with patch.object(turns.providers, "stream", return_value=['{"verdict":"mismatch","evidence":"朝向相反"}']):
            coordination._review_appearance(owner, f, "已核实")
            owner.post.assert_called_once_with("result", "已核实外观有偏差。朝向相反")
            owner.session.feed.latest.return_value = observed(BASE, revision=3)
            coordination._review_appearance(owner, f, "已核实")
            self.assertIn("现场有变化", owner.post.call_args.args[1])
            owner.stop.set()
            coordination._review_appearance(owner, f, "已核实")
            self.assertEqual(owner.post.call_count, 2)

    def test_partial_does_not_commit_after_ownership_change(self):
        f = observed()
        task = worklist.from_model(f, plan(item(BASE), item(RIB, BASE["id"])))
        task.choose(f)
        task.submitted()
        new = observed(BASE, version=2, identity="8"*24)
        self.assertIsNone(task.choose(new))
        self.assertFalse(task.complete)

    def test_no_leaking_to_read_only_or_tools(self):
        f = observed()
        for mode, tool in (("chat", False), ("act", True)):
            messages = awareness.messages(f, (), "观察", [], [], mode, False, tool=tool)
            self.assertNotIn("revolve", str(messages))
        with self.assertRaises(DesktopError):
            turns._step(plan(item(BASE)), f.snapshot, [], f, "试试", autonomous=True, task=None, read_only=True)
