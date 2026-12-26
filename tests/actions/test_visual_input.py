"""只用内存中的合成画面和窗口替身，检查纯视觉输入的权限和真实提交边界。"""

from contextlib import nullcontext
from dataclasses import replace
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from PIL import Image

from nowtime.adapters.vision.visual_regions import Target
from nowtime.adapters.windows import visual_input as vi
from nowtime.application.actions.daily import Grant
from nowtime.application.actions.execution import ExecutionContext
from nowtime.application.actions.visual_goal import Goal
from nowtime.core.observation import Activity, Control, DesktopError, Frame, Snapshot, Source, Takeover


class VisualInputTests(TestCase):
    """使用生产授权、定向消息编码和拖动释放逻辑，系统调用全部由当前测试替代。"""

    def setUp(self):
        """创建负坐标窗口和不占用该窗口的合成输入路由。"""
        self.original = Image.new("RGB", (160, 100), "#205093")
        self.changed = self.original.copy()
        self.changed.putpixel((10, 10), (237, 190, 140))
        self.snap = Snapshot(41, "绘图应用", 85, (-80, 50, 80, 150), (), "图", 1, activity=Activity(True))
        self.frame = Frame(1, 1, True, "图", "", self.snap, self.snap.rect, autonomous=True)
        self.source = Source(41, self.snap.title, 85)
        self.options = SimpleNamespace(source=self.source, autonomous=True, operate=True,
                                       progressive=True, visual_explore=True, visual_gestures=("click", "scroll", "drag"))
        self.feed = Mock()
        self.feed.latest.return_value = self.frame
        session = SimpleNamespace(source=self.source, options=self.options, closed=Event(), interrupted=False,
                                  last_user="选择工具", feed=self.feed, collaboration=Mock(), owns=lambda _: True)
        self.grant = Grant(session, self.frame, session.last_user, Event())
        self.grant.wait = lambda delay: self.grant.is_set()
        self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
        self.host = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentIsPassword=False,
                                    CurrentControlType=50032, CurrentNativeWindowHandle=41, CurrentName="绘图应用",
                                    CurrentClassName="SyntheticWindow", GetRuntimeId=Mock(return_value=(41, 5)))
        self.api = api = Mock()
        api.ElementFromHandle.return_value = self.host
        self.enterContext(patch.object(vi.d, "_session", return_value=nullcontext(api)))
        self.enterContext(patch.object(vi.d, "_actions", Lock()))
        self.title = self.enterContext(patch.object(vi.d, "_target", return_value=(85, self.snap.title)))
        self.process = self.enterContext(patch.object(vi.window_tree, "process", return_value=(3, "Drawing")))
        self.enterContext(patch.object(vi.d, "_rect", return_value=self.snap.rect))
        self.root = self.enterContext(patch.object(vi.d, "foreground_root", return_value=41))
        self.recipient = self.enterContext(patch.object(vi.controls, "recipient", return_value=41))
        self.enterContext(patch.object(vi.win32process, "GetWindowThreadProcessId", return_value=(2, 85)))
        self.enterContext(patch.object(vi.d.win32api, "GetSystemMetrics", return_value=4))
        self.enterContext(patch.object(vi.gui, "ScreenToClient", side_effect=lambda h, p: (p[0]+80, p[1]-50)))
        self.enterContext(patch.object(vi.gui, "IsWindow", return_value=True))
        self.enterContext(patch.object(vi.gui, "IsWindowVisible", return_value=True))
        self.kind = self.enterContext(patch.object(vi.gui, "GetClassName", return_value="SyntheticWindow"))
        self.popup = self.enterContext(patch.object(vi.gui, "GetWindow", return_value=41))
        self.hit = self.enterContext(patch.object(vi.gui, "WindowFromPoint", return_value=41))
        route = vi.input_focus.Routing(73, 74, 0)
        self.focus = self.enterContext(patch.object(vi.input_focus, "current", return_value=route))
        self.enterContext(patch.object(vi.input_focus, "belongs", side_effect=lambda root, hwnd: root == hwnd))
        self.thread_info = self.enterContext(patch.object(vi.input_focus, "_info", return_value=True))
        self.stamp = self.enterContext(patch.object(vi.input_focus.win32api, "GetLastInputInfo", return_value=123))
        self.enterContext(patch.object(vi.input_focus.win32api, "GetTickCount", return_value=900))
        self.enterContext(patch.object(vi.input_focus.win32api, "GetAsyncKeyState", return_value=0))
        self.enterContext(patch.object(vi.input_focus.gui, "GetCursorPos", return_value=(410, 311)))
        self.pixels = self.enterContext(patch.object(vi.d, "_client_pixels", return_value=self.original))
        self.scan = self.enterContext(patch.object(vi.d, "_scan", return_value=()))
        self.sent = self.enterContext(patch.object(vi.background, "_message"))
        self.posted = self.enterContext(patch.object(vi.gui, "PostMessage", side_effect=AssertionError("禁止实机投递")))
        self.probed = self.enterContext(patch.object(vi.gui, "SendMessageTimeout", side_effect=AssertionError("禁止实机探活")))
        for module, name in ((vi.d, "_send"), (vi.gui, "SetForegroundWindow"), (vi.d.win32api, "SetCursorPos")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("不得使用真人输入通道")))

    def action(self, kind="click", first=(5, 5, 15, 15), end=None, *, purpose=None):
        """用同一真实许可调用一步。"""
        return vi.perform(self.snap, self.grant, self.original, kind, first, end, purpose=purpose)

    def icon(self, purpose):
        """在负坐标客户区模拟工具箱、跨栏的列表边界与图层树。只对视觉提名的位置复核。"""
        self.enterContext(patch.object(vi.d, "_UI", SimpleNamespace(
            tagPOINT=lambda x, y: (x, y), UIA_ToggleToggleStatePropertyId=23, UIA_SelectionItemIsSelectedPropertyId=24)))
        if purpose == "tool":
            self.grant.visual_goal = Goal("tool", "裁切", "selected")
            pane = Control(50032, "面板", "工具箱", (-80, 50, -31, 150), (1,), True, False)
            hit = Control(50002, "勾选框", "", (-80, 50, -54, 76), (2,), True, False, checked=False)
            item = Control(50007, "列表项", "分类", (-80, 52, 77, 68), (3,), True, False)
            self.scan.return_value = (pane, hit, item, replace(item, box=(-80, 60, 77, 77), runtime_id=(4,)))
            box = (5, 5, 21, 21)
        else:
            self.grant.visual_goal = Goal("layer", "草稿一", "hidden")
            pane = Control(50032, "面板", "图层", (-80, 50, 79, 149), (1,), True, False)
            hit = Control(50023, "树", "", (-79, 50, 71, 148), (2,), True, False)
            row = Control(50024, "节点", "草稿一", (-78, 51, -56, 78), (3,), True, False)
            self.scan.return_value = (pane, hit, row)
            box = (6, 8, 20, 21)
        left, top, right, bottom = hit.box
        current = SimpleNamespace(**vars(self.host))
        current.CurrentControlType = hit.role
        current.CurrentProcessId = self.snap.pid
        current.CurrentName = hit.name
        current.CurrentBoundingRectangle = SimpleNamespace(left=left, top=top, right=right, bottom=bottom)
        current.GetRuntimeId = Mock(return_value=hit.runtime_id)
        current.GetCurrentPropertyValueEx = Mock(return_value=0)
        self.api.ElementFromPoint.return_value = current
        return box

    def test_tree_runtime_is_not_visual_identity(self):
        """树单元格每次重建时保留全部可见属性校验，普通控件和焦点仍要求完全一致。"""
        row = Control(50024, "节点", "图层", (-60, 110, -38, 135), (1,), True, False)
        self.scan.side_effect = [(row,), (replace(row, runtime_id=(2,)),)]
        self.assertIs(vi.read(self.snap, self.grant), self.original)
        for change in (dict(name="其它"), dict(focused=True), dict(box=(-61, 110, -38, 135)),
                       dict(selected=True), dict(enabled=False), dict(blocked=True), dict(role=50007)):
            self.scan.side_effect = [(row,), (replace(row, runtime_id=(2,), **change),)]
            with self.subTest(change=change), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        ordinary = replace(row, role=50002)
        self.scan.side_effect = [(ordinary,), (replace(ordinary, runtime_id=(2,)),)]
        with self.assertRaises(DesktopError):
            vi.read(self.snap, self.grant)
        self.sent.assert_not_called()

    def test_tool_icon_checks_current_hit_twice(self):
        """命中单个工具图标且两次检查均一致时，仍按视觉原点发送，不能使用列表或控件中心。"""
        self.icon("tool")
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(first=(6, 4, 22, 20), purpose="tool"), self.changed)
        self.assertEqual(self.api.ElementFromPoint.call_args_list, [call((-66, 62))]*2)
        self.assertEqual(self.sent.call_args.args[-1], vi.background._packed(14, 12))
        self.assertEqual(self.sent.call_count, 2)

    def test_eye_icon_allows_only_tree_row_id_churn(self):
        """图层树容器的身份与真实位置固定，行节点刷新不影响逐次像素复核。"""
        box = self.icon("layer")
        pane, tree, row = self.scan.return_value
        self.scan.side_effect = [(pane, tree, replace(row, runtime_id=(9, n))) for n in range(8)]
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(first=box, purpose="layer"), self.changed)
        self.assertEqual(self.api.ElementFromPoint.call_args_list, [call((-67, 64))]*2)
        self.assertEqual(self.sent.call_args.args[-1], vi.background._packed(13, 14))
        self.assertEqual(self.sent.call_count, 2)

    def named_row(self, purpose):
        """将独立视觉提名的文字或方框置于同名列表项或开关上。"""
        box = self.icon("tool")
        item = purpose == "item"
        self.grant.visual_goal = Goal(purpose, "夜雾", "selected" if item else "checked")
        pane, button, *_ = self.scan.return_value
        node = replace(button, role=50007 if item else 50002, name="夜雾",
                       checked=None if item else False, selected=False if item else None)
        self.scan.return_value = (pane, node)
        current = self.api.ElementFromPoint.return_value
        current.GetCurrentPattern = Mock(side_effect=AssertionError("禁止用语义动作替代纯视觉点击"))
        current.CurrentName, current.CurrentControlType = node.name, node.role
        current.GetCurrentPropertyValueEx.return_value = False if item else 0
        return box

    def test_already_satisfied_checks_live_state_without_dispatch(self):
        """已满足只读取同帧完整控件。允许纯像素，无须查投递路由或获得输入提交权。"""
        for role, result, state in (("item", "selected", True), ("toggle", "checked", True),
                                    ("toggle", "unchecked", False)):
            target = Target(role, "goal", self.named_row(role))
            self.grant.visual_goal = Goal(role, "夜雾", result)
            pane, node = self.scan.return_value
            expected = replace(node, selected=state) if role == "item" else replace(node, checked=state)
            for nodes in ((), (pane,), (pane, expected)):
                self.scan.reset_mock()
                self.scan.return_value = nodes
                self.assertIs(vi.read(self.snap, self.grant, target), self.original)
                self.assertEqual(self.scan.call_count, 2)
                self.assertTrue(all(entry.kwargs.get("complete") is True for entry in self.scan.call_args_list))
        self.api.ElementFromPoint.assert_not_called()
        self.recipient.assert_not_called()
        self.sent.assert_not_called()
        self.assertEqual(self.grant.ctx.submission, "未发出")

    def test_satisfied_rejects_selection_and_identity_conflicts(self):
        """零输入也不能忽略相反状态、禁用、错位、重名和身份不唯一，按本帧物理坐标核对。"""
        for role, result, state in (("item", "selected", True), ("toggle", "checked", True),
                                    ("toggle", "unchecked", False)):
            target = Target(role, "goal", self.named_row(role))
            self.grant.visual_goal = Goal(role, "夜雾", result)
            pane, node = self.scan.return_value
            field = "selected" if role == "item" else "checked"
            expected = replace(node, **{field: state})
            other = replace(expected, box=(-80, 98, -54, 124), runtime_id=(4,))
            for nodes in ((replace(expected, **{field: not state}),),
                          (replace(expected, **{field: None}),), (other,), (expected, other),
                          (expected, replace(other, name="另一个", runtime_id=expected.runtime_id)),
                          (replace(expected, enabled=False),), (replace(expected, blocked=True),),
                          (expected, replace(pane, enabled=False)), (replace(expected, name="其它"),),
                          (replace(expected, runtime_id=()),), (replace(expected, role=50000),)):
                self.scan.return_value = nodes
                with self.subTest(role=role, result=result, nodes=nodes), self.assertRaises(DesktopError):
                    vi.read(self.snap, self.grant, target)
            self.scan.return_value = ()
            for invalid in (replace(target, role="tool"), replace(target, box=(150,0,161,12))):
                with self.assertRaises(DesktopError):
                    vi.read(self.snap, self.grant, invalid)
        self.sent.assert_not_called()
        self.recipient.assert_not_called()
        self.assertEqual(self.grant.ctx.submission, "未发出")

    def test_item_context_veto_only(self):
        """命中原文字的同一未选列表项才可定向点击，读回对象与新画面一致。"""
        box = self.named_row("item")
        pane, item = self.scan.return_value
        group = replace(pane, role=50008, runtime_id=(3,), name="分类")
        self.scan.side_effect = [(pane, group, item)]*4 + [(pane, group, replace(item, selected=True))]*4
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(first=box, purpose="item"), self.changed)
        self.assertEqual(self.api.ElementFromPoint.call_args_list, [call((-67, 63))]*2)
        self.assertEqual(self.sent.call_args.args[-1], vi.background._packed(13, 13))
        self.assertEqual(self.sent.call_count, 2)
        self.api.ElementFromPoint.return_value.GetCurrentPattern.assert_not_called()

    def test_toggle_readback_is_mandatory(self):
        """图像发生变化，原控件未勾选，不能把相邻区域变化作为成功证据。"""
        box = self.named_row("toggle")
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        with self.assertRaisesRegex(DesktopError, "核实"):
            self.action(first=box, purpose="toggle")
        self.assertEqual(self.sent.call_count, 2)

    def test_checking_named_toggle(self):
        """存在同名可访问开关时，前置和后置状态须与视觉结论一致。"""
        box = self.named_row("toggle")
        pane, node = self.scan.return_value
        self.scan.side_effect = [(pane, node)]*4 + [(pane, replace(node, checked=True))]*4
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(first=box, purpose="toggle"), self.changed)
        self.assertEqual(self.sent.call_count, 2)

    def test_row_vetoes_before_input(self):
        """同名异处、状态未知、重叠、身份变化及命中不符不允许透传像素动作。"""
        box = self.named_row("item")
        pane, item = self.scan.return_value
        other = replace(item, box=(-80, 98, -54, 124), runtime_id=(4,))
        for rows in ((other,), (item, other), (replace(item, name="午夜"),), (replace(item, selected=None),),
                     (replace(item, selected=True),), (item, replace(item, name="选择", role=50000))):
            self.scan.return_value = (pane, *rows)
            with self.subTest(rows=rows), self.assertRaises(DesktopError):
                self.action(first=box, purpose="item")
        self.scan.return_value = (pane, item)
        self.api.ElementFromPoint.return_value.GetCurrentPropertyValueEx.side_effect = [False, True]
        with self.assertRaises(DesktopError):
            self.action(first=box, purpose="item")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_icon_does_not_grant_other_operations(self):
        """无本轮授权、非对应业务和手势不能借视觉图标覆盖控件。"""
        box = self.icon("tool")
        for purpose in (None, "menu", "layer", "find"):
            with self.subTest(purpose=purpose), self.assertRaises(DesktopError):
                self.action(first=box, purpose=purpose)
        for kind, end in (("scroll_down", None), ("drag", (125, 5, 141, 21))):
            with self.subTest(kind=kind), self.assertRaises(DesktopError):
                self.action(kind, box, end, purpose="tool")
        del self.grant.visual_goal
        with self.assertRaises(DesktopError):
            self.action(first=box, purpose="tool")
        self.api.ElementFromPoint.assert_not_called()
        self.sent.assert_not_called()

    def test_tool_icon_rejects_arbitrary_control_and_overlap(self):
        """普通复选框、状态不明、风险项、真实列表或另一个控件均应否决点击。"""
        box = self.icon("tool")
        pane, button, item, _ = self.scan.return_value
        for change in (dict(name="常驻"), dict(role=50000), dict(checked=None), dict(checked=True),
                       dict(enabled=False), dict(blocked=True), dict(runtime_id=()), dict(box=pane.box)):
            self.scan.return_value = (pane, replace(button, **change))
            with self.subTest(change=change), self.assertRaises(DesktopError):
                self.action(first=box, purpose="tool")
        for extra in (button, replace(item, role=50004), replace(item, name="批准"), replace(item, name="删除"),
                      replace(item, enabled=False), replace(item, box=button.box)):
            self.scan.return_value = (pane, button, extra)
            with self.subTest(extra=extra), self.assertRaises(DesktopError):
                self.action(first=box, purpose="tool")
        self.scan.return_value = (pane, button)
        for wrong in ((1, 1, 10, 10), (15, 5, 29, 21), (12, 12, 15, 15)):
            with self.subTest(box=wrong), self.assertRaises(DesktopError):
                self.action(first=wrong, purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_eye_requires_matching_small_leading_cell(self):
        """只允许图层树内与用户明确名称一致的首列小图标，不能点击其它列或任意树节点。"""
        box = self.icon("layer")
        pane, tree, cell = self.scan.return_value
        duplicate = replace(cell, box=(-78, 78, -56, 105), runtime_id=(4,))
        for rows in ((tree, cell), (pane, cell), (pane, tree), (pane, tree, cell, cell), (pane, tree, cell, duplicate),
                     (pane, tree, replace(cell, name="草稿")), (pane, tree, replace(cell, enabled=False)),
                     (pane, tree, replace(cell, box=(-78, 51, 70, 78))), (pane, replace(tree, name="其它"), cell)):
            self.scan.return_value = rows
            with self.subTest(rows=rows), self.assertRaises(DesktopError):
                self.action(first=box, purpose="layer")
        self.scan.return_value = (pane, tree, replace(cell, box=(-56, 51, -34, 78)))
        with self.assertRaises(DesktopError):
            self.action(first=(28, 8, 42, 21), purpose="layer")
        self.sent.assert_not_called()

    def test_tool_rechecks_exact_hit_before_write(self):
        """即使命中首次有效，复查发现实际接收对象或原图不同，也不能发出按下。"""
        box = self.icon("tool")
        current = self.api.ElementFromPoint.return_value
        for changes in (dict(CurrentControlType=50007), dict(CurrentProcessId=94), dict(CurrentNativeWindowHandle=101),
                        dict(CurrentIsOffscreen=True), dict(CurrentIsEnabled=False), dict(CurrentIsPassword=True),
                        dict(CurrentName="确认"), dict(CurrentClassName="终端"), dict(GetRuntimeId=lambda: (92,)),
                        dict(CurrentBoundingRectangle=SimpleNamespace(left=-79, top=50, right=-54, bottom=76)),
                        dict(GetCurrentPropertyValueEx=lambda *_: 1)):
            changed = SimpleNamespace(**(vars(current) | changes))
            self.api.ElementFromPoint.side_effect = [current, changed]
            with self.subTest(change=tuple(changes)), self.assertRaises(DesktopError):
                self.action(first=box, purpose="tool")
        self.api.ElementFromPoint.side_effect = None
        self.pixels.side_effect = [self.original, self.changed]
        with self.assertRaisesRegex(DesktopError, "改变"):
            self.action(first=box, purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_daily_to_tool_in_accessible_panel(self):
        """日常入口保留视觉目标类别，控件复核不能替换模型提名的像素点。"""
        self.icon("tool")
        pane, button, *_ = self.scan.return_value
        self.scan.return_value = (replace(pane, box=(-80, 50, -14, 1050)),
                                  replace(button, box=(-62, 148, -28, 182)))
        self.api.ElementFromPoint.return_value.CurrentBoundingRectangle = SimpleNamespace(
            left=-62, top=148, right=-28, bottom=182)
        self._daily_tool()
        self.assertEqual(self.api.ElementFromPoint.call_count, 2)

    def test_daily_to_window_messages(self):
        """没有控件的纯视觉接收者继续走原来的定向消息路径。"""
        self._daily_tool()
        self.api.ElementFromPoint.assert_not_called()

    def _daily_tool(self):
        """从真实日常入口走到定向消息，只有消息命中模拟应用中正确工具才改变实际像素。"""
        from time import monotonic
        from nowtime.application.actions import online
        from nowtime.application.actions.execution import ActionFence
        from nowtime.application.modes import standard
        from nowtime.application.session import Session, Options
        from tests.actions.test_visual import scene, candidate, choose, effect, highlight, intent
        from PIL import ImageDraw
        import json

        original = scene()
        snap = replace(self.snap, created=monotonic(), rect=(-80,50,920,1050))
        self.feed.latest.return_value = replace(self.frame, snapshot=snap, created=snap.created, rect=snap.rect)
        self.feed.history.return_value = []
        self.enterContext(patch.object(vi.d, "_rect", return_value=snap.rect))
        self.pixels.side_effect = lambda *_: original.copy()

        def response(h, msg, wp, lp):
            """确认软件只在正确图标抬起后才切换。"""
            self.assertEqual(h, 41)
            x, y = lp & 65535, (lp >> 16) & 65535
            self.assertTrue(20 <= x < 50 and 100 <= y < 130)
            if msg == vi.wc.WM_LBUTTONUP:
                highlight(ImageDraw.Draw(original))

        self.sent.side_effect = response
        opts = Options(self.source, operate=True, autonomous=True, progressive=True,
                       visual_explore=True, visual_gestures=("click",))
        s = Session(opts, Mock(), factory=lambda *_: self.feed)
        words = "选中裁切工具"
        s.begin(words)
        stream = self.enterContext(patch.object(online.turns.providers, "stream"))
        goal = intent("tool", "裁切")
        stream.side_effect = [[json.dumps(row)] for row in (goal, goal, candidate("tool", [20,100,50,130]),
                                                           choose("tool", "inactive"), effect("selected"))]
        post = Mock()
        host = SimpleNamespace(deep=None, question=words, steps=[], action_fence=ActionFence(),
                               cfg=SimpleNamespace(provider=SimpleNamespace(vision=True)),
                               work=lambda f: f(Event(), post))
        standard.LiveLink.request(SimpleNamespace(owner=host, current=s))
        self.assertEqual(self.sent.call_count, 2)
        self.assertEqual(original.getpixel((32,115)), (86,118,170))
        self.assertEqual(original.getpixel((23,115)), (255,255,255))
        self.assertEqual(host.action_fence.last.effect, "已满足")
        self.assertEqual(post.call_args.args[0], "result")
        self.assertEqual([c.args[1].pressed for c in post.call_args_list
                          if c.args[0] == "visual_pointer" and c.args[1]], [False,True,False])
        self.assertEqual(self.focus.return_value, vi.input_focus.Routing(73,74,0))

    def test_read_private_pixels(self):
        """从原客户区取图。截图前后的敏感检查缺一不可。"""
        self.assertIs(vi.read(self.snap, self.grant), self.original)
        self.pixels.assert_called_once_with(41, self.snap.rect)
        self.assertEqual(self.scan.call_count, 2)
        self.assertTrue(all(c.args[-1] is True for c in self.scan.call_args_list))
        self.scan.side_effect = [(), DesktopError("新密码框")]
        with self.assertRaisesRegex(DesktopError, "新密码框"):
            vi.read(self.snap, self.grant)
        self.sent.assert_not_called()

    def test_invalid_scope(self):
        """未授权、多窗、跟随、专业权限变化、原窗口身份失效和接管均不能读取。"""
        for key in ("visual_explore", "autonomous", "progressive", "operate"):
            with self.subTest(key=key), patch.object(self.options, key, False), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        for change in (dict(vision=False), dict(follow=True), dict(pid=76), dict(hwnd=76),
                       dict(title="另一个文档"), dict(peers=(Source(32, "其他", 94),))):
            source = replace(self.source, **change)
            with self.subTest(change=change), patch.object(self.options, "source", source), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        for change in (dict(capabilities=(object(),)), dict(rect=(0, 0, 160, 100)),
                       dict(activity=Activity(True, entered=((41, 2),))), dict(activity=Activity(False))):
            self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, **change))
            with self.subTest(change=change), self.assertRaises(DesktopError):
                vi.read(self.snap, self.grant)
        self.pixels.assert_not_called()

    def test_no_host_fallback(self):
        """专用宿主、独立弹窗和敏感标题在取景前停止。"""
        for name in ("CabinetWClass", "Chrome_WidgetWin_1", "WordPadClass", "#32770", "MozillaWindowClass"):
            self.kind.return_value = name
            with self.subTest(name=name), self.assertRaises(DesktopError):
                self.action()
        self.kind.return_value = "SyntheticWindow"
        self.process.return_value = (3, "Firefox")
        with self.assertRaisesRegex(DesktopError, "浏览器"):
            self.action()
        self.process.return_value = (3, "Drawing")
        self.popup.return_value = 82
        with self.assertRaisesRegex(DesktopError, "弹出"):
            self.action()
        self.popup.return_value = 41
        with patch.object(vi.d, "_target", return_value=(85, "密钥")), self.assertRaises(DesktopError):
            self.action()
        self.pixels.assert_not_called()
        self.sent.assert_not_called()

    def test_unsaved_marker(self):
        """仅在手势结束后允许新出现的未保存标志，其他窗口标题始终拒绝。"""
        def unsaved(hwnd, msg, wp, lp):
            """模拟编辑作品后的新标题。"""
            if msg == vi.wc.WM_LBUTTONUP:
                self.title.return_value = (85, "* 绘图应用")
                self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, title="* 绘图应用"))

        self.sent.side_effect = unsaved
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.assertIs(self.action(), self.changed)
        self.title.return_value = (85, "绘图应用 · 其他作品")
        with self.assertRaises(DesktopError):
            vi.read(self.snap, self.grant)
        self.assertEqual(self.pixels.call_count, 4)

    def test_invalid_geometry_and_operation(self):
        """拒绝非法手势、非物理整数坐标、越界和会退化为点击的拖动。"""
        for args in (("press",), ("click", (0, 0, 30, 20), (0, 0, 10, 12)), ("drag",),
                     ("click", (-1, 0, 10, 10)), ("scroll_down", (3, 5, 83, 101)),
                     ("click", (True, 0, 10, 10)), ("click", (0, 0, 2, 10)),
                     ("drag", (5, 5, 15, 15), (5, 5, 16, 16))):
            with self.subTest(args=args), self.assertRaises(DesktopError):
                self.action(*args)
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_large_window_keeps_late_vetoes(self):
        """完整扫描可以超过展示上限，最后一个危险控件也必须阻止提交。"""
        node = Control(50032, "容器", "绘图", (-78, 50, -20, 90), (), True, False)
        self.scan.return_value = (node,) * 128 + (replace(node, blocked=True),)
        self.assertIs(vi.read(self.snap, self.grant), self.original)
        self.assertTrue(all(c.kwargs.get("complete") for c in self.scan.call_args_list))
        with self.assertRaisesRegex(DesktopError, "受限区域"):
            self.action()
        self.sent.assert_not_called()

    def test_blocked_corridor(self):
        """禁止穿过控件、不可用区域、受保护操作或被外部窗口遮挡的手势。"""
        node = Control(50032, "容器", "容器", (-30, 60, -28, 69), (), True, False)
        for change in (dict(role=50000), dict(blocked=True), dict(enabled=False), dict(name="批准")):
            self.scan.return_value = (replace(node, **change),)
            with self.subTest(change=change), self.assertRaises(DesktopError):
                self.action("drag", end=(125, 5, 135, 15))
        self.scan.return_value = ()
        self.hit.side_effect = lambda point: 77 if point == (-20, 60) else 41
        with self.assertRaisesRegex(DesktopError, "遮挡"):
            self.action("drag", end=(125, 5, 135, 15))
        self.hit.side_effect = None
        self.recipient.side_effect = [41, 99]
        with self.assertRaises(DesktopError):
            self.action("drag", end=(125, 5, 135, 15))
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()

    def test_recheck_at_first_message(self):
        """首次提交前出现一像素变化、接管、隐藏控件、弹窗或撤权，均为未发出。"""
        self.pixels.side_effect = [self.original, self.changed]
        with self.assertRaisesRegex(DesktopError, "改变") as stopped:
            self.action()
        self.assertNotIsInstance(stopped.exception, Takeover)
        self.pixels.side_effect = None
        self.host.CurrentIsOffscreen = True
        with self.assertRaises(DesktopError):
            self.action()
        self.host.CurrentIsOffscreen = False
        self.grant.wait = lambda delay: setattr(self.popup, "return_value", 90)
        with self.assertRaisesRegex(DesktopError, "弹出"):
            self.action()
        self.popup.return_value = 41
        self.grant.wait = lambda delay: self.grant.stop.set()
        with self.assertRaises(DesktopError):
            self.action()
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.sent.assert_not_called()
        self.assertFalse(vi.d._actions.locked())

    def test_click_waits_for_stable_change_and_disallows_replay(self):
        """原帧滞后、短暂闪动后只返回连续相同的新帧，同一步不能再提交。"""
        transient = Image.new("RGB", self.original.size, "#116020")
        self.pixels.side_effect = [self.original]*3 + [transient, self.original, self.changed, self.changed]
        self.assertIs(self.action(), self.changed)
        self.assertEqual(self.pixels.call_count, 7)
        point = vi.background._packed(10, 10)
        self.assertEqual(self.sent.call_args_list,
                         [call(41, vi.wc.WM_LBUTTONDOWN, vi.wc.MK_LBUTTON, point),
                          call(41, vi.wc.WM_LBUTTONUP, 0, point)])
        self.pixels.side_effect = None
        with self.assertRaises(DesktopError):
            self.action()
        self.assertEqual(self.sent.call_count, 2)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")

    def _click_listener(self):
        """用真实 _select 和许可检查，替换 WinEvent 监听器及后台窗口线程读数。"""
        focus = vi.input_focus
        self.tracker = Mock()
        self.watch = self.enterContext(patch.object(focus, "listener", return_value=self.tracker))

    def test_takeover_while_sampling_before_down(self):
        """点击前最后一次独立采样发现真正接管、已有捕获、取消或短暂切回，许可仍须未发出。"""
        self._click_listener()
        origin = self.focus.return_value
        for scenario in ("foreground", "capture", "unknown", "unreadable", "history", "cancel"):
            self.grant.stop.clear()
            self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
            self.focus.return_value = origin
            self.feed.latest.return_value = self.frame
            self.sent.reset_mock()
            self.tracker.reset_mock()

            def sample(thread, ptr):
                """模拟已通过授权画面复核，但采样过程中输入归属发生变化。"""
                if scenario == "foreground":
                    self.focus.return_value = vi.input_focus.Routing(41, 41, 0)
                elif scenario == "capture":
                    ptr._obj.capture = 41
                elif scenario == "unknown":
                    self.focus.return_value = replace(origin, known=False)
                elif scenario == "history":
                    active = Activity(True, entered=((41, 2),))
                    self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, activity=active))
                elif scenario == "cancel":
                    self.grant.stop.set()
                return scenario != "unreadable"

            self.thread_info.side_effect = sample
            with self.subTest(scenario=scenario):
                with self.assertRaises(DesktopError):
                    self.action()
                self.assertEqual(self.grant.ctx.submission, "未发出")
                self.sent.assert_not_called()
                self.tracker.begin_capture.assert_not_called()

    def test_takeover_between_down_and_up_without_event(self):
        """系统通知未到达，按下后直接读到的前台、捕获或未知路由仍须中止，且恰好释放一次。"""
        self._click_listener()
        origin = self.focus.return_value
        for active in (replace(origin, foreground=41), replace(origin, capture=41), replace(origin, known=False)):
            self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
            self.sent.reset_mock()
            self.tracker.reset_mock()
            self.pixels.side_effect = [self.original]*3 + [self.changed]*2

            def deliver(hwnd, msg, *args):
                """抬起前切入，抬起后真实路由已经恢复，不能依赖最后一次 verify。"""
                self.focus.return_value = active if msg == vi.wc.WM_LBUTTONDOWN else origin

            self.sent.side_effect = deliver
            with self.subTest(active=active):
                with self.assertRaises(Takeover):
                    self.action()
                self.assertEqual(self.grant.ctx.submission, "可能已发出")
                self.assertEqual([c.args[1] for c in self.sent.call_args_list],
                                 [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
                self.assertEqual(self.focus.return_value, origin)
                self.tracker.conflict.assert_called_once_with()

    def test_other_window_input_cannot_claim_a_capture(self):
        """参照窗口持有捕获时，目标仍可响应后台点击，但不能为它抵消捕获通知。"""
        self._click_listener()
        other = self.focus.return_value = replace(self.focus.return_value, capture=74)
        self.pixels.side_effect = [self.original]*3 + [self.changed]*2
        self.assertIs(self.action(), self.changed)
        self.assertEqual([c.args[1] for c in self.sent.call_args_list],
                         [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        self.assertEqual(self.focus.return_value, other)
        self.tracker.begin_capture.assert_not_called()
        self.tracker.conflict.assert_not_called()

    def test_thread_must_release_even_when_capture_cannot_be_claimed(self):
        """通知未到、另窗忙碌、输入同刻或监听不唯一，均需独立检查接收线程的最终状态。"""
        self._click_listener()
        origin = self.focus.return_value
        for mode in ("busy", "same_tick", "no_listener"):
            self.watch.return_value = None if mode == "no_listener" else self.tracker
            self.stamp.return_value = 900 if mode == "same_tick" else 123
            self.focus.return_value = replace(origin, capture=74) if mode == "busy" else origin
            for owner in ("capture", "menu", "move"):
                self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
                self.sent.reset_mock()
                self.tracker.reset_mock()
                self.pixels.side_effect = [self.original]*3 + [self.changed]*2

                def read(thread, ptr):
                    """释放消息已经发送，后台接收线程真实持有者仍未消失。"""
                    self.assertEqual(thread, 2)
                    if self.sent.call_count == 2:
                        setattr(ptr._obj, owner, 41)
                    return True

                self.thread_info.side_effect = read
                with self.subTest(mode=mode, owner=owner):
                    with self.assertRaises(Takeover):
                        self.action()
                    self.tracker.begin_capture.assert_not_called()
                    self.assertEqual(self.grant.ctx.submission, "可能已发出")
                    self.assertEqual([c.args[1] for c in self.sent.call_args_list],
                                     [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])

    def test_unknown_receiver_without_listener_stops_before_input(self):
        """没有唯一监听器时仍要核实接收线程已有的输入归属。"""
        self._click_listener()
        self.watch.return_value = None
        self.thread_info.return_value = False
        with self.assertRaises(Takeover):
            self.action()
        self.sent.assert_not_called()
        self.assertEqual(self.grant.ctx.submission, "未发出")

    def test_receiver_rechecked_after_release_callback(self):
        """抬起时读数已清空，虚拟指针发布期间又取得捕获，返回前仍须拦截。"""
        self._click_listener()
        self.watch.return_value = None
        self.pixels.side_effect = [self.original]*3 + [self.changed]*2

        def occupied(thread, ptr):
            """后台线程重新取得了捕获，但系统尚未通知监听器。"""
            ptr._obj.capture = 41
            return True

        def publish(fraction, pressed):
            """在最后一次抬起回执和真实结果核验之间切换状态。"""
            if not pressed:
                self.thread_info.side_effect = occupied

        with patch.object(vi.pointer, "progress", side_effect=publish), self.assertRaises(Takeover):
            self.action()
        self.stamp.assert_not_called()
        self.assertEqual([c.args[1] for c in self.sent.call_args_list],
                         [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])

    def test_single_wheel_step(self):
        """定向滚轮每次一格，使用负坐标所在显示器的物理屏幕坐标。"""
        for kind, delta in (("scroll_up", 120), ("scroll_down", -120)):
            self.sent.reset_mock()
            self.grant.ctx = ExecutionContext("滚动", self.grant.stop, None)
            self.pixels.side_effect = [self.original]*2 + [self.changed]*2
            self.assertIs(self.action(kind), self.changed)
            self.sent.assert_called_once_with(41, vi.wc.WM_MOUSEWHEEL, (delta & 65535) << 16,
                                              vi.background._packed(-70, 60))
        self.pixels.side_effect = None
        self.grant.ctx = ExecutionContext("子窗口", self.grant.stop, None)
        self.root.return_value = 71
        self.popup.return_value = 71
        with self.assertRaisesRegex(DesktopError, "子窗口"):
            self.action("scroll_down")
        self.assertEqual(self.grant.ctx.submission, "未发出")

    def test_marker_and_real_obstruction(self):
        """只有登记、进程、透明样式和下方窗口同时匹配，才允许指针覆盖目标。"""
        self.hit.return_value = 100
        self.enterContext(patch.object(vi.pointer, "is_overlay", return_value=True))
        self.enterContext(patch.object(vi.gui, "GetWindowLong", return_value=vi.wc.WS_EX_TRANSPARENT))
        self.enterContext(patch.object(vi.gui, "GetWindowRect", return_value=self.snap.rect))
        self.enterContext(patch.object(vi.gui, "IsIconic", return_value=False))
        self.enterContext(patch.object(vi.win32process, "GetWindowThreadProcessId",
                                       side_effect=lambda h: (2, vi.os.getpid() if h == 100 else 85)))
        self.popup.side_effect = lambda h, flag: 89 if h == 100 else 41
        with self.assertRaisesRegex(DesktopError, "遮挡"):
            self.action()
        self.sent.assert_not_called()
        self.popup.side_effect = None
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        progress = self.enterContext(patch.object(vi.pointer, "progress"))
        events = Mock()
        events.attach_mock(self.sent, "send")
        events.attach_mock(progress, "progress")
        self.assertIs(self.action(), self.changed)
        point = vi.background._packed(10, 10)
        self.assertEqual(events.mock_calls, [
            call.send(41, vi.wc.WM_LBUTTONDOWN, vi.wc.MK_LBUTTON, point), call.progress(0, True),
            call.send(41, vi.wc.WM_LBUTTONUP, 0, point), call.progress(0, False)])

    def test_unknown_after_submit(self):
        """无响应或点击超时都保留待核对，禁止补发，超时同样抬起。"""
        with self.assertRaisesRegex(DesktopError, "结果待核实"):
            self.action("scroll_down")
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.sent.reset_mock()
        self.grant.ctx = ExecutionContext("点击", self.grant.stop, None)
        self.sent.side_effect = [DesktopError("超时"), None]
        with self.assertRaisesRegex(DesktopError, "超时"):
            self.action()
        self.assertEqual([c.args[1] for c in self.sent.call_args_list], [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertFalse(vi.d._actions.locked())

    def test_pointer_dependent_host(self):
        """用户勾选手势仍不能使读取系统指针的窗口获得定向按键。"""
        self.kind.return_value = "GHOST_WindowClass"
        for kind, end in (("click", None), ("drag", (125, 5, 135, 15))):
            with self.assertRaisesRegex(DesktopError, "系统鼠标"):
                self.action(kind, end=end)
        self.sent.assert_not_called()

    def test_channel_binding(self):
        """后台点击授权不能扩展到滚动和拖动。"""
        with patch.object(self.options, "visual_gestures", ("click",)):
            for kind in ("drag", "scroll_down", "scroll_up"):
                with self.assertRaisesRegex(DesktopError, "手势"):
                    self.action(kind)
        self.sent.assert_not_called()

    def test_drag_and_takeover(self):
        """正常拖到终点。用户切入又切走后按最后一处成功移动位置松开，不跳到终点。"""
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        with patch.object(vi.pointer, "progress") as progress:
            self.assertIs(self.action("drag", end=(125, 5, 135, 15)), self.changed)
            progress.assert_called_with(1, False)
        self.assertEqual(self.sent.call_count, 14)
        self.assertEqual(self.sent.call_args.args, (41, vi.wc.WM_LBUTTONUP, 0, vi.background._packed(130, 10)))

        def interrupt(hwnd, msg, wp, lp):
            """记录一度进入目标后恢复其他窗口的事件。"""
            if msg == vi.wc.WM_MOUSEMOVE:
                activity = Activity(True, entered=((41, 2),))
                self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.snap, activity=activity))

        self.sent.reset_mock()
        self.sent.side_effect = interrupt
        self.pixels.side_effect = None
        self.grant.ctx = ExecutionContext("中断", self.grant.stop, None)
        with self.assertRaises(Takeover):
            self.action("drag", end=(125, 5, 135, 15))
        self.assertEqual(self.sent.call_count, 3)
        self.assertEqual(self.sent.call_args.args, (41, vi.wc.WM_LBUTTONUP, 0, vi.background._packed(20, 10)))
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertFalse(vi.d._actions.locked())

    def test_capture_after_submission(self):
        """应用收到消息后夺取真人鼠标捕获时，回读不能报成功。"""
        self.pixels.side_effect = [self.original]*2 + [self.changed]*2
        self.sent.side_effect = lambda *_: setattr(self.focus, "return_value", vi.input_focus.Routing(73, 74, 41))
        with self.assertRaises(Takeover):
            self.action("scroll_down")
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(self.grant.ctx.submission, "可能已发出")

    def _inkscape(self):
        """构造独立 GTK 主窗。使用生产事件配对逻辑，禁止注册真实系统钩子。"""
        from nowtime.adapters.apps import inkscape
        from nowtime.adapters.windows import input_events
        self.ink_pending = self.enterContext(patch.object(inkscape, "_pending", {}))
        self.kind.return_value = "gdkWindowToplevel"
        vi.win32process.GetWindowThreadProcessId.return_value = [2, 85]
        self.grant.session.visual_owner = self.process.return_value = (3, "inkscape")
        self.grant.visual_goal = Goal("tool", "矩形", "selected")
        # 终止单次任务不等于停止共享，事件订阅由独立的观察线程持有。
        self.tracker = input_events.Visits(self.source, Event(), vi.input_focus.current)
        self.addCleanup(self.tracker._wake.Close)
        self.watch = self.enterContext(patch.object(vi.input_focus, "listener", return_value=self.tracker))
        self.probed.side_effect = None
        self.probed.return_value = (1, 0)
        self.owner = 0

        def sample(thread, ptr):
            """读取假线程的实际持有者，独立于队列是否已接收点击。"""
            self.assertEqual(thread, 2)
            ptr._obj.capture = self.owner
            return True

        self.thread_info.side_effect = sample
        self.posted.side_effect = self._deliver
        self.pixels.side_effect = [self.original]*3 + [self.changed]*2

    def _deliver(self, hwnd, msg, keys, point):
        """只在已提交后接受一对定向消息，同时模拟真实捕获归属与 WinEvent。"""
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertEqual(hwnd, 41)
        self.assertEqual(point, vi.background._packed(10, 10))
        self.assertIn(msg, (vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP))
        down = msg == vi.wc.WM_LBUTTONDOWN
        self.assertEqual(keys, vi.wc.MK_LBUTTON if down else 0)
        self.owner = hwnd if down else 0
        event = vi.wc.EVENT_SYSTEM_CAPTURESTART if down else vi.wc.EVENT_SYSTEM_CAPTUREEND
        self.tracker._receive(1, event, hwnd, 0, 0, 2, 900)

    def test_inkscape_queue_only_accepts_real_capture_and_effect(self):
        """入队后等待实际持有捕获，释放和画面结果单独校验。"""
        self._inkscape()
        waiting = []

        def queue(*msg):
            """按下稍后才被处理。"""
            if msg[1] == vi.wc.WM_LBUTTONDOWN:
                waiting.append(msg)
            else:
                self._deliver(*msg)

        def wait(delay):
            """仅在异步等候时消费先前的按下。"""
            if waiting:
                self._deliver(*waiting.pop())
            return False

        self.grant.wait = wait
        self.posted.side_effect = queue
        with patch.object(vi.pointer, "progress") as progress:
            self.assertIs(self.action(purpose="tool"), self.changed)
            self.assertEqual(progress.mock_calls, [call(0, True), call(0, False)])
        self.assertEqual(self.probed.call_args.args[:2], (41, vi.wc.WM_NULL))
        self.assertEqual(self.posted.call_count, 2)
        self.assertFalse(self.tracker._entered)
        self.assertEqual(self.owner, 0)
        self.sent.assert_not_called()

    def test_inkscape_no_other_gestures_or_permissions(self):
        """不能从工具入口扩展到菜单、滚动、连线、无监听、同刻真人按下或不响应的窗口。"""
        self._inkscape()
        self.pixels.side_effect = None
        for kind, purpose, end in (("click", "menu", None), ("scroll_down", None, None),
                                   ("drag", None, (125, 5, 135, 15))):
            with self.assertRaises(DesktopError):
                self.action(kind, end=end, purpose=purpose)
        self.watch.return_value = None
        with self.assertRaises(Takeover):
            self.action(purpose="tool")
        self.watch.return_value = self.tracker
        self.stamp.return_value = 900
        with self.assertRaises(Takeover):
            self.action(purpose="tool")
        self.stamp.return_value = 123
        self.probed.return_value = (0, 0)
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.posted.assert_not_called()
        self.sent.assert_not_called()

    def test_inkscape_unknown_class_or_child_does_not_use_sync_fallback(self):
        """同进程不同窗口类、独立子窗及不同接收者不能回退到同步输入。"""
        self._inkscape()
        self.pixels.side_effect = None
        self.kind.return_value = "OtherGtkWindow"
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.kind.return_value = "gdkWindowToplevel"
        self.root.return_value = self.popup.return_value = 71
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.root.return_value = self.popup.return_value = 41
        self.recipient.return_value = self.hit.return_value = 42
        self.host.CurrentNativeWindowHandle = 42
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.posted.assert_not_called()
        self.sent.assert_not_called()

    def test_inkscape_other_application_same_class_stays_synchronous(self):
        """同类名的其它 GTK 软件不能冒用已核实的队列路径。"""
        self._inkscape()
        self.grant.session.visual_owner = self.process.return_value = (4, "drawing")
        self.assertIs(self.action(purpose="tool"), self.changed)
        self.assertEqual(self.sent.call_count, 2)
        self.posted.assert_not_called()
        self.probed.assert_not_called()

    def test_inkscape_down_ignored_or_late_gets_one_ordered_release(self):
        """目标未处理按下，不能凭入队成功报告进度，超时只配对释放。"""
        from nowtime.adapters.apps import inkscape
        self._inkscape()
        self.posted.side_effect = None
        self.posted.return_value = None
        with (patch.object(inkscape, "perf_counter", side_effect=[0, .01, .3]),
              patch.object(vi.pointer, "progress") as progress, self.assertRaises(DesktopError)):
            self.action(purpose="tool")
        self.assertEqual([c.args[1] for c in self.posted.call_args_list], [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        progress.assert_not_called()
        self.sent.assert_not_called()
        self.assertEqual(self.grant.ctx.submission, "可能已发出")
        self.assertIn((85, 41), self.ink_pending)
        self.pixels.side_effect = None
        self.grant.ctx = ExecutionContext("另一轮", self.grant.stop, None)
        for kind, end in (("click", None), ("drag", (125, 5, 135, 15)), ("scroll_down", None)):
            with self.assertRaisesRegex(Takeover, "重新启动"):
                self.action(kind, end=end, purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.assertEqual(self.posted.call_count, 2)
        # 只有进程确实更换，才允许同 PID 同 HWND 重新共享后发起新任务。
        self.process.return_value = self.grant.session.visual_owner = (4, "inkscape")
        self.posted.side_effect = self._deliver
        self.pixels.side_effect = [self.original]*3 + [self.changed]*2
        self.assertIs(self.action(purpose="tool"), self.changed)
        self.assertFalse(self.ink_pending)

    def test_inkscape_release_even_if_pair_clock_fails(self):
        """按下已受理后归因记录异常，原接收者仍必须获得一次抬起，不能宣称成功。"""
        from nowtime.adapters.windows.input_events import Capture
        self._inkscape()
        with patch.object(Capture, "before_up", side_effect=RuntimeError), self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertEqual([c.args[1] for c in self.posted.call_args_list],
                         [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        self.assertEqual(self.owner, 0)
        self.assertTrue(self.ink_pending)

    def test_inkscape_missing_end_blocks_even_if_capture_clears(self):
        """接收者已释放，但缺少系统配对事件，不可回读为成功。"""
        self._inkscape()
        def unpaired(*msg):
            """仅返回按下的捕获事件。"""
            if msg[1] == vi.wc.WM_LBUTTONDOWN:
                self._deliver(*msg)
            else:
                self.owner = 0
        self.posted.side_effect = unpaired
        with self.assertRaises(Takeover):
            self.action(purpose="tool")
        self.assertIn(41, self.tracker._entered)
        self.assertEqual(self.posted.call_count, 2)

    def test_inkscape_cancel_releases_only_original_queue(self):
        """用户中断不得遗留按下，也不能向被替换线程补发抬起。"""
        self._inkscape()
        def cancel(*msg):
            """在按下接受后立即中断。"""
            self._deliver(*msg)
            self.grant.stop.set()
        self.posted.side_effect = cancel
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertEqual(self.posted.call_count, 2)
        self.assertEqual(self.owner, 0)
        self.assertFalse(self.ink_pending)
        self.sent.assert_not_called()

    def test_inkscape_cancel_before_down_observed_requires_settlement(self):
        """即使按下、释放都未处理就中断，也必须在原锁内等完整配对，否则保留未决状态。"""
        self._inkscape()
        self.posted.side_effect = lambda *_: self.grant.stop.set()
        self.pixels.side_effect = None
        with self.assertRaisesRegex(Takeover, "重新启动"):
            self.action(purpose="tool")
        self.assertEqual([c.args[1] for c in self.posted.call_args_list], [vi.wc.WM_LBUTTONDOWN, vi.wc.WM_LBUTTONUP])
        self.assertIn((85, 41), self.ink_pending)
        self.grant.stop.clear()
        self.grant.ctx = ExecutionContext("重新发令", self.grant.stop, None)
        with self.assertRaisesRegex(Takeover, "重新启动"):
            self.action(purpose="tool")
        self.assertEqual(self.grant.ctx.submission, "未发出")
        self.assertEqual(self.posted.call_count, 2)

    def test_inkscape_cancel_waits_for_delayed_pair_inside_lock(self):
        """退出时两条消息仍在队列，实际处理发生在收尾等待中，不能当作本步成功。"""
        self._inkscape()
        queued = []
        def enqueue(*msg):
            """异步队列在收到按下后进入取消状态。"""
            queued.append(msg)
            self.grant.stop.set()
            if len(queued) == 2:
                self.tracker._capture.ready.wait = consume

        def consume(timeout):
            """消息处理前不会提前释放执行权。"""
            self.assertTrue(vi.d._actions.locked())
            self.assertLessEqual(timeout, .18)
            for msg in queued:
                self._deliver(*msg)
            queued.clear()
            return True

        self.posted.side_effect = enqueue
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertFalse(queued)
        self.assertFalse(self.ink_pending)
        self.assertEqual(self.owner, 0)
        self.assertEqual(self.posted.call_count, 2)

    def test_inkscape_earlier_release_is_not_the_queued_up(self):
        """无关捕获在真正 UP 之前结束，提前收到或延迟回调都不得解除未决标记。"""
        self._inkscape()
        for delayed in (False, True):
            self.ink_pending.clear()
            self.posted.reset_mock()
            self.grant.stop.clear()
            self.grant.ctx = ExecutionContext("本轮", self.grant.stop, None)
            self.pixels.side_effect = None
            vi.input_focus.win32api.GetTickCount.return_value = 900

            def enqueue(hwnd, msg, *_):
                """模拟另一项捕获的时间戳早于本次 UP，或同一时刻已收到了别的 END。"""
                if msg == vi.wc.WM_LBUTTONDOWN:
                    self.tracker._receive(1, vi.wc.EVENT_SYSTEM_CAPTURESTART, hwnd, 0, 0, 2, 900)
                    if delayed:
                        vi.input_focus.win32api.GetTickCount.return_value = 915
                    else:
                        self.tracker._receive(1, vi.wc.EVENT_SYSTEM_CAPTUREEND, hwnd, 0, 0, 2, 900)
                    self.grant.stop.set()
                elif delayed:
                    self.tracker._receive(1, vi.wc.EVENT_SYSTEM_CAPTUREEND, hwnd, 0, 0, 2, 901)
            self.posted.side_effect = enqueue
            with self.subTest(delayed=delayed), self.assertRaisesRegex(Takeover, "重新启动"):
                self.action(purpose="tool")
            self.assertIn((85, 41), self.ink_pending)
            self.assertEqual(self.posted.call_count, 2)

    def test_inkscape_unknown_up_never_resends(self):
        """无法判断抬起是否已经受理时，不能再次投递或尝试同步按钮消息。"""
        self._inkscape()
        def unknown(*msg):
            """按下已确认，抬起状态未知。"""
            if msg[1] == vi.wc.WM_LBUTTONUP:
                raise TimeoutError
            self._deliver(*msg)
        self.posted.side_effect = unknown
        with self.assertRaisesRegex(Takeover, "重新启动"):
            self.action(purpose="tool")
        self.sent.assert_not_called()
        self.assertEqual(self.posted.call_count, 2)
        self.assertIn((85, 41), self.ink_pending)

    def test_inkscape_reused_handle_receives_no_release(self):
        """即使 PID 未变，线程改变也禁止将释放投给新接收者。"""
        self._inkscape()
        def replace_thread(*msg):
            """接收按下后让同一 HWND 属于其它线程。"""
            self._deliver(*msg)
            vi.win32process.GetWindowThreadProcessId.return_value = (3, 85)
        self.posted.side_effect = replace_thread
        with self.assertRaises(Takeover):
            self.action(purpose="tool")
        self.posted.assert_called_once()
        self.sent.assert_not_called()

    def test_inkscape_explicit_refusal_only_allows_release(self):
        """已经由实际捕获核实的按下，仅当队列明确拒绝 UP 时才尝试同窗同步释放。"""
        self._inkscape()
        def reject(*msg):
            """只拒绝抬起。"""
            if msg[1] == vi.wc.WM_LBUTTONUP:
                return False
            self._deliver(*msg)
        self.posted.side_effect = reject
        self.sent.side_effect = self._deliver
        with self.assertRaises(DesktopError):
            self.action(purpose="tool")
        self.assertEqual(self.posted.call_count, 2)
        self.sent.assert_called_once_with(41, vi.wc.WM_LBUTTONUP, 0, vi.background._packed(10, 10))
        self.assertEqual(self.owner, 0)
