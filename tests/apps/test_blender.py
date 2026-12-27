"""专业插件不依赖 Blender 的离线契约检查。"""

from dataclasses import replace
from threading import Event
from time import perf_counter
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.blender import handler
from nowtime.adapters.models import tool_calls
from nowtime.application.actions import pointer
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.collaboration import Collaboration
from nowtime.application.conversation import turns
from nowtime.application.ports.actions import ActionRequest
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, DesktopError
from tests.support.session_frames import frame


def state(**fields):
    """只使用固定的合成状态。"""
    data = dict(identity="b" * 24, revision=1, at=perf_counter(), count=3, mode="OBJECT",
                stats=False, overlays=True, writable=True)
    return {**data, **fields}


class BlenderTests(TestCase):
    def setUp(self):
        self.router = resolve("actions")
        self.cap = handler._decode(state())
        base = frame(2)
        self.snap = replace(base.snapshot, capabilities=(self.cap,), activity=Activity(True))
        self.frame = replace(base, snapshot=self.snap, autonomous=True,
                             collaboration=Collaboration().encode(self.snap))

    def test_project_coverage_and_old_plugin(self):
        facts = dict(users=2, linked=2, modifiers=1, arrays=1, fixed=5)
        current = state(version=[5, 2], project=facts, writable=False)
        old = handler._decode(dict(current, project=None))
        now = handler._decode(current)
        self.assertEqual(old, now)
        self.assertFalse(now.writes)
        self.assertFalse(old.project)
        for invalid in [dict(users=True), dict(linked=3), dict(linked=None), dict(fixed=True),
                        dict(modifiers=0), dict(arrays=0), dict(name="不能传递自由文本")]:
            with self.assertRaises(DesktopError):
                handler._decode(dict(current, project={**facts, **invalid}))
        partial = handler._decode(dict(current, count=4100, project=dict(facts, linked=None, fixed=None)))
        self.assertIn("未枚举", handler.project_notes(partial)["purpose"])
        self.assertIn("未确定", handler.project_notes(partial)["purpose"])

    def test_no_coordinates_and_same_command_across_modes(self):
        direct = self.router.resolve_local(self.frame, "开启 Blender 视口统计")
        model = turns.proposal(self.snap, {"type": handler.ON}, autonomous=True)
        for p in (direct, model):
            self.assertTrue(p.object_action)
            self.assertEqual(pointer.route(p), (None, None))
            self.assertEqual(self.router.preview(p), (None, ""))
            obj, req = self.router.bind(ActionRequest(p, True), self.snap)
            self.assertIs(obj, self.router.objects)
            self.assertEqual(req.plan.action_id, p.action_id)
        self.assertTrue(direct.direct)
        self.assertFalse(model.direct)
        self.assertIsNone(self.router.resolve_local(self.frame, "不要开启 Blender 视口统计"))
        self.assertIsNone(self.router.resolve_local(self.frame, "如何开启 Blender 视口统计？"))

    def test_unknown_or_unavailable_never_goes_to_input(self):
        for action in ({"type": "app_unsupported"}, {"type": handler.OFF}, {"type": handler.ON, "id": 1},
                       {"type": handler.ON, "script": "ignored"}):
            with self.assertRaises(DesktopError):
                turns.proposal(self.snap, action, autonomous=True)
        with self.assertRaises(DesktopError):
            turns.proposal(self.snap, {"type": handler.ON}, autonomous=False)
        with self.assertRaises(DesktopError):
            turns.proposal(replace(self.snap, capabilities=()), {"type": handler.ON}, autonomous=True)

    def test_revision_and_window_and_revocation(self):
        plan = self.router.resolve_local(self.frame, "开启 Blender 视口统计")
        for fresh in (replace(self.snap, pid=123), replace(self.snap, capabilities=()),
                      replace(self.snap, capabilities=(replace(self.cap, revision=2),))):
            with self.assertRaises(DesktopError):
                self.router.bind(ActionRequest(plan, True), fresh)
        stop = Event()
        stop.set()
        with patch.object(handler.Blender, "apply") as write, self.assertRaises(DesktopError):
            self.router.objects.execute(ActionRequest(plan, True), ExecutionContext(plan.action_id, stop, Mock()))
        write.assert_not_called()

    def test_taken_view_remains_readable_but_not_writable(self):
        snap = replace(self.snap, activity=Activity(True, ((self.snap.hwnd, "前台"),)))
        self.assertEqual(self.cap.available(snap.activity), (handler.READ,))
        self.assertEqual(self.cap.available(None), (handler.READ,))
        plan = self.router.resolve_local(self.frame, "开启 Blender 视口统计")
        with self.assertRaisesRegex(DesktopError, "让出"):
            self.router.bind(ActionRequest(plan, True), snap)
        read = self.router.resolve_local(self.frame, "检查 Blender 视口")
        self.router.bind(ActionRequest(read, True), snap)

    def test_model_sees_only_available_semantics(self):
        body = tool_calls._payload(self.frame, (), "开启 Blender 视口统计", [], [], True)
        names = body["tools"][0]["function"]["parameters"]["properties"]["type"]["enum"]
        self.assertIn(handler.ON, names)
        self.assertIn(handler.READ, names)
        self.assertNotIn(handler.OFF, names)
        self.assertNotIn(self.cap.identity, str(body))
        self.assertIn("3 个物体", str(body))

    def test_yielded_window_stays_read_only_even_after_focus_leaves(self):
        facts = Collaboration()
        write = self.router.resolve_local(self.frame, "开启 Blender 视口统计")
        read = self.router.resolve_local(self.frame, "检查 Blender 视口")
        facts.yield_window(write)
        self.assertTrue(facts.yielded(write))
        with self.assertRaisesRegex(DesktopError, "让出"):
            facts.guard(write)
        facts.guard(read)
        self.assertEqual(facts.summary(self.snap)["专业软件"][0]["可用操作"], [handler.READ])
        scoped = facts.scoped(self.snap)
        body = tool_calls._payload(replace(self.frame, snapshot=scoped, collaboration=facts.encode(scoped)),
                                   (), "检查视口", [], [], True)
        names = body["tools"][0]["function"]["parameters"]["properties"]["type"]["enum"]
        self.assertIn(handler.READ, names)
        self.assertNotIn(handler.ON, names)
        self.router.bind(ActionRequest(replace(read, snapshot=scoped), True), self.snap)
        with self.assertRaisesRegex(DesktopError, "让出"):
            self.router.bind(ActionRequest(replace(write, snapshot=scoped), True), self.snap)
        facts.begin()
        facts.guard(write)

    def test_unknown_fields_expiry_and_permissions(self):
        for fields in ({"at": perf_counter() - 3}, {"stats": 1}, {"count": -1}, {"mode": {}},
                       {"identity": "other"}, {"revision": True}):
            with self.assertRaises(DesktopError):
                handler._decode(state(**fields))
        self.assertNotIn("未授权内容", handler._decode(state(mode="未授权内容")).state)
        for fields in ({"writable": False}, {"overlays": False}):
            self.assertEqual(handler._decode(state(**fields)).commands, (handler.READ,))

    def test_render_check_needs_separate_read_access(self):
        info = dict(camera=False, x=1200, y=800, percent=75, start=10, end=20, step=3)
        cap = handler._decode(state(render=info, writable=False))
        self.assertEqual(cap.available(Activity(True, ((5, "前台"),))), (handler.READ, handler.CHECK))
        self.assertFalse(cap.writes)
        self.assertNotIn(handler.CHECK, handler._decode(state(writable=False)).commands)
        self.assertIn("共 4 帧", handler._render_summary(info))
        with self.assertRaises(DesktopError):
            handler._decode(state(render=info))
        for bad in (dict(camera=1), dict(x=-1), dict(start=21), dict(step=0), dict(end=True)):
            with self.assertRaises(DesktopError):
                handler._decode(state(render={**info, **bad}, writable=False))
