"""合成同桌面用户接管和独立指针状态。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from nowtime.adapters.windows import input_focus as focus
from nowtime.application.collaboration import Collaboration
from nowtime.core.actions import Plan
from nowtime.application.ports.actions import ActionResult
from nowtime.core.observation import Activity, DesktopError
from tests.support.session_frames import frame


class InputStateTests(TestCase):
    def test_auxiliary_owners_block_only_their_window(self):
        """菜单、移动和插入符三者也可能在另一窗口。"""
        snap = frame(1).snapshot
        base = focus.Routing(91, 92, 0)
        self.enterContext(patch.object(focus.d, "within", side_effect=lambda a, b: a == b))
        self.enterContext(patch.object(focus.d, "foreground_root", side_effect=lambda h: h))
        for key in ("menu", "move", "caret"):
            active = replace(base, **{key: snap.hwnd})
            with patch.object(focus, "current", return_value=active):
                self.assertTrue(focus.activity(snap).blocks(snap.hwnd, snap.created))
                focus.require_background(77)
                with self.assertRaises(DesktopError):
                    focus.require_background(snap.hwnd)
                with self.assertRaises(DesktopError):
                    focus.verify(base, active, snap.hwnd)

    def test_virtual_target_and_handover(self):
        """只重定位同一控件，过期编号、问答和焦点移开均不恢复权限。"""
        snap = replace(frame(1).snapshot, activity=Activity(True))
        node = replace(snap.controls[0], runtime_id=(12, 1))
        snap = replace(snap, controls=(node,))
        item = Plan(snap, {"type": "click", "id": 1}, "")
        facts = Collaboration()
        facts.preparing(item)
        self.assertNotIn("虚拟焦点", facts.summary(snap))
        facts.submitted(item.action_id)
        self.assertEqual(facts.summary(snap)["虚拟焦点"], 1)
        unknown = replace(node, runtime_id=(12, 2))
        self.assertEqual(facts.summary(replace(snap, controls=(unknown, node)))["虚拟焦点"], 2)
        self.assertNotIn("虚拟焦点", facts.summary(replace(snap, controls=(unknown,))))
        facts.yield_window(item)
        facts.begin("刚才做到了哪一步？")
        with self.assertRaises(DesktopError):
            facts.guard(item)
        facts.finished(ActionResult(item.action_id, "已受理", "已满足"))
        facts.begin("交还操作")
        facts.guard(item)
        self.assertNotIn("虚拟焦点", facts.summary(snap))
        facts.close()
        self.assertFalse(facts.summary(snap))
