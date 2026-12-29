"""未登记应用的通用探索反例。使用合成观察，不连接真实进程或输入通道。"""

from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from nowtime.adapters.apps import exploration
from nowtime.adapters.windows import explore as x
from nowtime.application.actions.control_intent import parse
from nowtime.application.actions.daily import Grant
from nowtime.application.actions.workflow import Workflow, observe
from nowtime.core.observation import Control, DesktopError, FrameMoved, Snapshot, Takeover


def node(name, rid, role=50000, **kwargs):
    """运行时身份与用户文案独立，可构造换页后的同名替代项。"""
    return Control(role, "控件", name, (10, 10, 90, 40), (8, rid), True, False, **kwargs)


def frame(*controls):
    """不使用系统实际窗口，令牌和图像不得进入模型状态。"""
    return Snapshot(114, "保密窗口名", 331, (2, 5, 610, 490), controls, "隐私占位", monotonic())


class ExploreTests(unittest.TestCase):
    def setUp(self):
        """所有 Windows 路径均以本地受控替身覆盖。"""
        self.stop = Event()
        self.snap = frame(node("项目目录", 6), node("公告目录", 7))
        self.owner = self.enterContext(patch.object(x.window_tree, "process", return_value=(77, "normal")))
        self.enterContext(patch.object(x.d, "foreground_root", return_value=114))
        self.identity = self.enterContext(patch.object(x.d, "_target", return_value=(331, "保密窗口名")))
        self.browser = self.enterContext(patch.object(x.d, "is_browser", return_value=False))
        self.explorer = self.enterContext(patch.object(x.explorer, "explorer", return_value=False))
        self.available = self.enterContext(patch.object(x.input_focus, "require_background"))
        self.enterContext(patch.object(x.d, "_session", return_value=nullcontext(None)))
        self.sample = self.enterContext(patch.object(x.d, "_observe", side_effect=lambda *a, **k: self.snap))
        self.submit = self.enterContext(patch.object(x.background, "execute"))

    def test_lookup_paths_use_generic_window_menus(self):
        """只把原话和当前层的可见控件提供给适配器，验收侧检查候选覆盖。"""
        from tests.session.flows.daily_review import library, source_route

        for task in library().values():
            if not task or "source" not in task["case"]:
                continue
            words = task["instruction"]
            single = task["id"].startswith("LOOK-")
            intent = parse(dict(navigate=True, writes=[]), words) if single else None
            port = x.DesktopSurface(self.snap, words, intent=intent)
            for rid, name in enumerate(source_route(task["case"]), 1):
                with self.subTest(task=task["id"], level=rid):
                    self.snap = frame(node("其他目录", 100), node(name, rid))
                    labels = [a["label"] for a in port.observe()["actions"]]
                    self.assertIn(f"查看按钮「{name}」", labels)
        for words in ("不要查询该编号", "只讲解怎么查目标", "不要查目录，保留当前画面"):
            port = x.DesktopSurface(self.snap, words)
            self.assertEqual(port.observe()["actions"], [])

    def test_dynamic_button_then_tab(self):
        """每步只绑定当页菜单，过时按钮不可跨页重复调用。"""
        port = x.DesktopSurface(self.snap, "逐层查找灰叶的维护记录")
        page = port.observe()
        self.assertEqual(len(page["actions"]), 2)
        self.assertNotIn("保密窗口名", str(page))
        self.assertNotIn("隐私占位", str(page))
        self.assertNotIn("灰叶", str(page))
        self.assertTrue(self.sample.call_args.kwargs["strict_text"])
        self.assertIs(self.sample.call_args.args[2], False)
        first = page["actions"][0]["id"]
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(
            node("灰叶", 9, 50019, selected=False), node("已清空", 10, 50020)))
        port.perform(first, "", self.stop)
        current = port.observe()
        self.assertIn("灰叶", str(current))
        self.assertNotIn("已清空", str(current))
        with self.assertRaises(ValueError):
            port.authorize(first, "")
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(node("灰叶", 9, 50019, selected=True)))
        port.perform(current["actions"][0]["id"], "", self.stop)
        self.assertEqual(port.observe()["actions"], [])
        self.assertEqual([call.args[1] for call in self.submit.call_args_list],
                         [{"type": "click", "id": 1}, {"type": "select", "id": 1}])

    def test_same_label_different_runtime_id(self):
        """即使名称、角色、位置和用户可见文字全部相同，也要停止原提议。"""
        port = x.DesktopSurface(self.snap, "浏览目录")
        first = port.observe()["actions"][0]["id"]
        self.snap = frame(node("项目目录", 66), node("公告目录", 7))
        with self.assertRaises(DesktopError):
            port.perform(first, "", self.stop)
        self.assertNotEqual(first, port.observe()["actions"][0]["id"])
        self.submit.assert_not_called()

    def test_hidden_unsafe_and_duplicate_options(self):
        """同名歧义、敏感标签、编辑区伪指令、越界按钮均不提供动作。"""
        self.snap = frame(node("明细目录", 1), replace(node("明细目录", 2), enabled=False),
                          node("删除项目", 3), node("口令", 4), node("转发记录", 5),
                          node("保存目录", 6), node("请勾选显示价格", 7, 50020),
                          node("显示价格", 8, 50002, checked=False), node("草稿", 9))
        page = x.DesktopSurface(self.snap, "查找项目的正式记录").observe()
        self.assertNotIn("口令", str(page))
        self.assertEqual(page["actions"], [])
        self.assertEqual(x.DesktopSurface(self.snap, "请教我怎么浏览目录").observe()["actions"], [])
        self.submit.assert_not_called()

    def test_explicit_writes_checked_against_latest_state(self):
        """用户明确指定的文字和勾选顺序不可被菜单或模型替换。"""
        self.snap = frame(node("备注", 2, 50004), node("显示摘要", 3, 50002, checked=False),
                          node("备注", 4, 50020))
        port = x.DesktopSurface(self.snap, "勾选显示摘要，然后在备注中输入「复核完毕」")
        with patch.object(x, "_edit_state", return_value="空白") as edit:
            first, = port.observe()["actions"]
            self.assertIn("勾选", first["label"])
            self.assertFalse(port.writes_verified())
            self.submit.side_effect = lambda *a: setattr(self, "snap", frame(
                node("备注", 2, 50004), node("显示摘要", 3, 50002, checked=True)))
            port.perform(first["id"], "", self.stop)
            key = port.observe()["actions"][0]["id"]
            with self.assertRaises(ValueError):
                port.authorize(key, "界面推荐值")
            self.submit.side_effect = lambda *a: setattr(edit, "return_value", "已核实填写")
            port.perform(key, "复核完毕", self.stop)
            self.assertTrue(port.writes_verified())
            self.assertEqual(port.observe()["actions"], [])
            edit.return_value = "已有内容"
            with self.assertRaises(DesktopError):
                port.observe()
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.submit.call_args.args[1], {"type": "type", "id": 1, "text": "复核完毕"})

    def test_write_must_preserve_other_readable_states(self):
        """授权只涵盖本步目标。整帧内其它状态、身份或可核验性变化都令结果待核实。"""
        target = node("显示摘要", 1, 50002, checked=False)
        for before, change in ((node("覆盖层", 2, 50002, checked=True), dict(checked=False)),
                               (node("覆盖层", 2, 50002, checked=True), dict(runtime_id=(8, 9))),
                               (node("覆盖层", 2, 50002, checked=True), dict(name="替代项目")),
                               (node("覆盖层", 2, 50002, checked=True), dict(checked=None)),
                               (node("段落", 2, 50019, selected=False), dict(selected=True)),
                               (node("主题", 2, 50024, expanded=True), dict(expanded=False)),
                               (node("间距", 2, 50015, range_value=12.5), dict(range_value=14))):
            with self.subTest(change=change):
                self.snap = frame(target, before)
                port = x.DesktopSurface(self.snap, "勾选显示摘要")
                key = port.observe()["actions"][0]["id"]
                self.submit.reset_mock()
                self.submit.side_effect = lambda *a: setattr(self, "snap", frame(
                    replace(target, checked=True), replace(before, **change)))
                with self.assertRaisesRegex(DesktopError, "待核实"):
                    port.perform(key, "", self.stop)
                self.assertFalse(port.writes_verified())
                self.snap = frame(replace(target, checked=True), before)
                with self.assertRaisesRegex(DesktopError, "待核实"):
                    port.observe()
                self.submit.assert_called_once()

    def test_late_side_effect_does_not_disappear_with_refresh(self):
        """第一次回读正常，第二次才出现越权变化，恢复后仍不能以瞬时读数确认。"""
        target = node("显示摘要", 1, 50002, checked=False)
        other = node("显示信息", 2, 50002, checked=False)
        self.snap = frame(target, other)
        port = x.DesktopSurface(self.snap, "勾选显示摘要，然后勾选显示信息")
        key = port.observe()["actions"][0]["id"]
        applied = replace(target, checked=True)
        self.sample.side_effect = [self.snap, frame(applied, other), frame(applied, replace(other, checked=True))]
        with self.assertRaisesRegex(DesktopError, "待核实"):
            port.perform(key, "", self.stop)
        self.assertFalse(port.writes_verified())
        self.submit.assert_called_once()

    def test_write_allows_reordering_but_rejects_ambiguous_identity(self):
        """与 UIA 枚举顺序无关，重复身份不能为变化前后的同一对象提供证据。"""
        target = node("显示摘要", 1, 50002, checked=False)
        other = node("羽化", 2, 50002, checked=False)
        self.snap = frame(target, replace(other, runtime_id=target.runtime_id))
        port = x.DesktopSurface(self.snap, "勾选显示摘要")
        with self.assertRaises(DesktopError):
            port.perform(port.observe()["actions"][0]["id"], "", self.stop)
        self.submit.assert_not_called()
        self.snap = frame(target, other)
        port = x.DesktopSurface(self.snap, "勾选显示摘要")
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(other, replace(target, checked=True)))
        port.perform(port.observe()["actions"][0]["id"], "", self.stop)
        self.assertTrue(port.writes_verified())
        self.submit.assert_called_once()

    def test_off_page_change_between_write_and_review(self):
        """目标连续回读成功之后，复核时看到末页状态变化也不能报告成功。"""
        target = node("显示摘要", 1, 50002, checked=False)
        other = node("辅助线", 2, 50002, checked=False)
        middle = [node(f"条目{i}", i + 3, 50020) for i in range(160)]
        self.snap = frame(target, *middle, other)
        port = x.DesktopSurface(self.snap, "勾选显示摘要")
        first = port.observe()
        self.assertNotIn("辅助线", str(first))
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(replace(target, checked=True), *middle, other))
        port.perform(first["actions"][0]["id"], "", self.stop)
        self.assertTrue(port.writes_verified())
        self.snap = frame(*self.snap.controls[:-1], replace(other, checked=True))
        with self.assertRaisesRegex(DesktopError, "待核实"):
            port.observe()
        self.assertFalse(port.writes_verified())
        self.submit.assert_called_once()

    def test_no_overwrite_or_indirect_grant(self):
        """引号内的标点不是授权边界，现有内容不得外发或覆盖。"""
        words = "在备注中输入「请留意，勾选显示摘要，说明」"
        self.snap = frame(node("备注", 2, 50004), node("显示摘要", 3, 50002, checked=False))
        port = x.DesktopSurface(self.snap, words)
        with patch.object(x, "_edit_state", return_value="已有内容"):
            self.assertEqual(port.observe()["actions"], [])
            self.assertFalse(port.writes_verified())
        self.assertEqual(x._requests(words), ((50004, "备注", "请留意，勾选显示摘要，说明"),))
        self.assertEqual(x._requests("不要操作，勾选显示摘要"), ())
        with self.assertRaises(DesktopError):
            x._requests("在备注中输入「未闭合，勾选显示摘要")
        self.submit.assert_not_called()

    def test_no_editor_value_in_projection(self):
        """即使提供者返回先前正文，在线投影也只保留可写性和是否为空。"""
        self.snap = frame(node("备注", 2, 50004))
        port = x.DesktopSurface(self.snap, "在备注中输入「新批次」")
        api = SimpleNamespace(ElementFromHandle=lambda hwnd: object())
        provider = SimpleNamespace(CurrentValue="已有正文", CurrentIsReadOnly=False)
        with patch.object(x.d, "_session", return_value=nullcontext(api)), patch.object(x.uia, "find"), \
                patch.object(x.uia, "pattern", return_value=provider):
            view = port.observe()
            self.assertNotIn("已有正文", str(view))
            self.assertEqual(view["actions"], [])
            provider.CurrentValue = ""
            proposal, = port.observe()["actions"]
            provider.CurrentValue = "后来内容"
            with self.assertRaises(DesktopError):
                port.perform(proposal["id"], "新批次", self.stop)
        self.submit.assert_not_called()

    def test_late_target_and_duplicate(self):
        """使用实际完整编号定位后部项目，晚到同名禁用项不可被分页隐藏。"""
        self.snap = frame(*(node(f"资料{i}目录", i) for i in range(132)), node("星图目录", 132))
        port = x.DesktopSurface(self.snap, "浏览星图目录")
        page = port.observe()
        self.assertFalse(page["覆盖"]["全部展示"])
        self.assertEqual(page["覆盖"]["可展示项"], 133)
        self.assertLessEqual(len(page["控件"]), 128)
        key = next(a["id"] for a in page["actions"] if "星图目录" in a["label"])
        self.snap = frame(*self.snap.controls, replace(node("星图目录", 133), enabled=False))
        with self.assertRaises(DesktopError):
            port.perform(key, "", self.stop)
        with self.assertRaisesRegex(DesktopError, "同名"):
            port.observe()
        self.submit.assert_not_called()
        self.snap = frame(*self.snap.controls[:-1])
        key = next(a["id"] for a in port.observe()["actions"] if "星图目录" in a["label"])
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(node("星图明细", 134, 50020)))
        port.perform(key, "", self.stop)
        self.assertEqual(self.submit.call_args.args[1], {"type": "click", "id": 133})

    def test_semantic_single_window(self):
        """语义入口允许陌生表达与可回读控件，不能凭模型授权任意命令按钮。"""
        self.snap = frame(node("墨色", 1, 50019, selected=False), node("切分", 2),
                          node("羽化边缘", 3, 50002, checked=False), node("校样名", 4, 50004))
        words = "去墨色那一栏，把羽化边缘打个勾，校样名填成「远岚」"
        intent = parse(dict(navigate=True, writes=[dict(kind="toggle", name="羽化边缘", value=True),
                                                   dict(kind="edit", name="校样名", value="远岚")]), words)
        self.stop.interpret_desktop = Mock(return_value=intent)
        with patch.object(exploration.win32gui, "GetClassName", return_value="Window"):
            port = exploration.bind(self.snap, words, self.stop)["窗口"]
        self.stop.interpret_desktop.assert_called_once()
        with patch.object(x, "_edit_state", return_value="空白") as editor:
            page = port.observe()
            self.assertIs(self.sample.call_args.kwargs["stop"], self.stop)
            self.assertEqual([a["label"] for a in page["actions"]], ["选中选项卡「墨色」", "勾选羽化边缘"])
            self.submit.side_effect = lambda *a: setattr(self, "snap", frame(
                *self.snap.controls[:2], replace(self.snap.controls[2], checked=True), self.snap.controls[3]))
            port.perform(page["actions"][1]["id"], "", self.stop)
            self.submit.side_effect = lambda *a: setattr(editor, "return_value", "已核实填写")
            port.perform(port.observe()["actions"][1]["id"], "远岚", self.stop)
            self.assertTrue(port.writes_verified())
        self.assertEqual([c.args[1] for c in self.submit.call_args_list],
                         [dict(type="set_checked", id=3, checked=True), dict(type="type", id=4, text="远岚")])

    def test_semantic_denials(self):
        """控制范围必须来自原话，不能重新使用被引用的正文，旧规则不能覆盖只读判定。"""
        self.snap = frame(node("墨色", 1, 50019, selected=False), node("羽化边缘", 2, 50002, checked=False))
        intent = parse(dict(navigate=False, writes=[]), "打开墨色")
        self.assertEqual(x.DesktopSurface(self.snap, "打开墨色", intent=intent).observe()["actions"], [])
        for other in (SimpleNamespace(navigate=True, writes=()), intent):
            with self.assertRaises(DesktopError):
                x.DesktopSurface(self.snap, "勾选羽化边缘", intent=other)
        words = "校样名写成「@非法命令」"
        intent = parse(dict(navigate=False, writes=[dict(kind="edit", name="校样名", value="@非法命令")]), words)
        with self.assertRaises(DesktopError):
            x.DesktopSurface(self.snap, words, intent=intent)
        self.stop.interpret_desktop = Mock(return_value=None)
        with patch.object(exploration.win32gui, "GetClassName", return_value="Window"), \
                self.assertRaises(DesktopError):
            exploration.bind(self.snap, "浏览目录", self.stop)
        self.submit.assert_not_called()

    def test_initial_state_can_satisfy_specific_writes(self):
        """只为明确目标且所有读数均吻合的零操作开放完成核验。"""
        self.snap = frame(node("羽化边缘", 2, 50002, checked=True))
        words = "给羽化边缘打个勾"
        intent = parse(dict(navigate=False, writes=[dict(kind="toggle", name="羽化边缘", value=True)]), words)
        port = x.DesktopSurface(self.snap, words, intent=intent)
        grant = Grant(SimpleNamespace(options=None), SimpleNamespace(snapshot=self.snap), words, self.stop)
        grant.ports = {"窗口": port}
        states, choices = observe(grant.ports)
        self.assertEqual(choices, [])
        grant.answer([], states, [])
        self.snap = frame(node("羽化边缘", 2, 50002, checked=False))
        with self.assertRaises(ValueError):
            grant.answer([], observe(grant.ports)[0], [])
        empty = parse(dict(navigate=False, writes=[]), words)
        grant.ports = {"窗口": x.DesktopSurface(self.snap, words, intent=empty)}
        with self.assertRaises(ValueError):
            grant.answer([], observe(grant.ports)[0], [])
        self.submit.assert_not_called()

    def test_inspect_page_is_read_only(self):
        """换页受菜单和版本约束，不能输入、提交或累计操作回执。"""
        self.snap = frame(*(node(f"资料{i}目录", i) for i in range(130)))
        port = x.DesktopSurface(self.snap, "浏览所有目录")
        guard = SimpleNamespace(ports={"窗口": port}, check=Mock(), authorize=Mock())
        guard.execution = Mock()
        flow = Workflow(guard, guard.ports, Mock())
        flow.until = monotonic() + 30
        first = flow.see(self.stop)
        choice, = (c for c in first[1] if c.observation)
        with self.assertRaises(ValueError):
            port.perform(choice.key, "", self.stop)
        with self.assertRaises(ValueError):
            flow.submit(choice, "另行输入", first, self.stop, None)
        second = flow.submit(choice, "", first, self.stop, None)
        self.assertEqual(second[0]["窗口"]["覆盖"]["当前页"], 2)
        self.assertNotEqual(first[0]["窗口"]["控件"], second[0]["窗口"]["控件"])
        with self.assertRaises(ValueError):
            port.authorize(choice.key, "")
        back = next(c for c in second[1] if "上一页" in c.label)
        self.snap = frame(*self.snap.controls[:-1], node("资料129目录", 999))
        with self.assertRaisesRegex(DesktopError, "现场已改变"):
            flow.submit(back, "", second, self.stop, None)
        self.assertEqual(flow.see(self.stop)[0]["窗口"]["覆盖"]["当前页"], 1)
        self.assertEqual((flow.submissions, flow.trace), (0, []))
        flow.fence.start.assert_not_called()
        guard.execution.assert_not_called()
        self.submit.assert_not_called()

    def page_workflow(self, *, limit=20):
        """只读分页与应用输入共用原有授权，模型只提出菜单序号。"""
        self.snap = frame(*(node(f"资料{i}目录", i) for i in range(40)))
        port = x.DesktopSurface(self.snap, "浏览所有目录", limit=limit)
        guard = SimpleNamespace(ports={"窗口": port}, check=Mock(), authorize=Mock(),
                                checkpoint=Mock(), answer=Mock())
        guard.planning_choices = lambda states, menu, trace: menu
        guard.execution = lambda fence, choice, submitted: nullcontext(submitted() or self.stop)
        return Workflow(guard, guard.ports, Mock(), limit=1)

    def test_observations_do_not_use_the_last_action(self):
        """动作上限为一时，可先换页再点击一次，操作历史不含翻页。"""
        flow = self.page_workflow()
        flow.request = Mock(side_effect=[{"choose": 19}, {"choose": 1}, {"finish": []}, {"verdict": "satisfied"}])
        self.submit.side_effect = lambda *a: setattr(self, "snap", frame(node("详情", 53, 50020)))
        flow.plan(SimpleNamespace(closed=Event()), None, SimpleNamespace(autonomous=True),
                  "浏览所有目录", self.stop, Mock())
        self.assertEqual((flow.page_reads, flow.submissions, len(flow.trace)), (1, 1, 1))
        self.assertEqual(self.submit.call_args.args[1], {"type": "click", "id": 19})
        self.assertTrue(flow.finished)
        flow.guard.checkpoint.assert_called_once()

    def test_revisiting_pages_is_bounded(self):
        """回看旧页不能无限重置预算，重复观察不记入已生效历史。"""
        flow = self.page_workflow()
        flow.request = Mock(side_effect=[{"choose": i} for i in (19, 20, 19)])
        with self.assertRaisesRegex(DesktopError, "重复"):
            flow.plan(SimpleNamespace(closed=Event()), None, SimpleNamespace(autonomous=True),
                      "浏览所有目录", self.stop, Mock())
        self.assertEqual(flow.trace, [])
        flow.fence.start.assert_not_called()
        self.submit.assert_not_called()

    def test_many_different_pages_still_have_a_cap(self):
        """即使每页都提供新控件，也有独立的观察次数上界。"""
        flow = self.page_workflow(limit=3)
        flow.until = monotonic() + 15
        current = flow.see(self.stop)
        with self.assertRaisesRegex(DesktopError, "观察上限"):
            for _ in range(20):
                next_page = next(c for c in current[1] if "下一页" in c.label)
                current = flow.submit(next_page, "", current, self.stop, None)
        self.assertEqual(flow.page_reads, 12)
        self.assertEqual(flow.submissions, 0)
        self.submit.assert_not_called()

    def test_page_evidence_only_includes_seen_pages_from_the_same_state(self):
        """只合并实际查看过的页，不重复计入回访内容。实际窗口有变化时全部旧页失效。"""
        self.snap = frame(*(node(f"条目{i}", i, 50020) for i in range(309)))
        port = x.DesktopSurface(self.snap, "浏览内容")
        ports = {"窗口": port}
        states, choices = observe(ports)
        first = states["窗口"]
        self.assertEqual(port.page_evidence(first)["控件"], first["控件"])
        port.reveal_page(choices[0].key, "", self.stop)
        with self.assertRaises(ValueError):
            port.page_evidence(first)
        states, choices = observe(ports)
        second = states["窗口"]
        seen = first["控件"] + second["控件"]
        self.assertEqual(port.page_evidence(second)["控件"], seen)
        self.assertLess(len(seen), len(self.snap.controls))
        port.reveal_page(next(c.key for c in choices if "上一页" in c.label), "", self.stop)
        current = observe(ports)[0]["窗口"]
        self.assertEqual(port.page_evidence(current)["控件"], seen)
        self.snap = frame(*self.snap.controls[:-1], node("条目308", 784, 50020))
        latest = observe(ports)[0]["窗口"]
        self.assertEqual(port.page_evidence(latest)["控件"], latest["控件"])
        with self.assertRaises(ValueError):
            port.page_evidence(current)

    def test_submission_invalidates_pages_immediately(self):
        """写入一旦交给后台，即使受理后异常，也不能拿原页资料为新结果背书。"""
        self.snap = frame(node("显示摘要", 1, 50002, checked=False),
                          *(node(f"条目{i}", i + 2, 50020) for i in range(180)))
        port = x.DesktopSurface(self.snap, "勾选显示摘要")
        states, choices = observe({"窗口": port})
        old = states["窗口"]
        self.submit.side_effect = DesktopError("受理状态未知")
        with self.assertRaises(DesktopError):
            port.perform(choices[0].key, "", self.stop)
        with self.assertRaises(ValueError):
            port.page_evidence(old)
        self.submit.assert_called_once()

    def test_page_change_during_read_is_rejected(self):
        """授权后到重新读取之间有变化，不能把新内容当成旧页的后续。"""
        flow = self.page_workflow()
        flow.until = monotonic() + 30
        current = flow.see(self.stop)
        next_page = next(c for c in current[1] if c.observation)
        self.sample.side_effect = [self.snap, frame(*self.snap.controls[:-1])]
        with self.assertRaisesRegex(DesktopError, "翻页时控件已改变"):
            flow.submit(next_page, "", current, self.stop, None)
        self.submit.assert_not_called()

    def test_local_values_are_vetoes_not_answers(self):
        """末页同名字段阻止单值答复，未展示的本地读数也不能直接用于答复。"""
        words = "告诉我交付码"
        self.snap = frame(node("交付码：SD-93", 501, 50020),
                          *(node(f"交付码说明{i}", i, 50020) for i in range(180)), node("交付码：AZ-62", 502, 50020))
        grant = Grant(SimpleNamespace(options=None), SimpleNamespace(snapshot=self.snap), words, self.stop)
        grant.ports = {"窗口": x.DesktopSurface(self.snap, words)}
        states, _ = observe(grant.ports)
        self.assertIn("SD-93", str(states))
        self.assertNotIn("AZ-62", str(states))
        with self.assertRaisesRegex(ValueError, "唯一"):
            grant.answer(["SD-93"], states, [])
        with self.assertRaisesRegex(ValueError, "可见依据"):
            grant.answer(["AZ-62"], states, [])
        self.submit.assert_not_called()

    def test_other_page_can_veto_write(self):
        """首页只展示部分读数，隐藏在末页的冲突证据仍须在许可阶段否决写入。"""
        words = "查找松岭项目正式版，勾选显示摘要。"
        self.snap = frame(node("松岭项目 · 正式版", 500, 50020), node("显示摘要", 501, 50002, checked=False),
                          *(node(f"条目{i}", i, 50020) for i in range(180)), node("草稿", 502, 50020))
        port = x.DesktopSurface(self.snap, words)
        grant = Grant(SimpleNamespace(options=None), SimpleNamespace(snapshot=self.snap), words, self.stop)
        grant.ports = {"窗口": port}
        states, choices = observe(grant.ports)
        self.assertNotIn("草稿", str(states))
        choice = next(c for c in choices if not c.observation)
        with self.assertRaisesRegex(ValueError, "项目或版本"):
            grant.authorize(choice, "", states, [])
        self.submit.assert_not_called()

    def test_secret_fields_and_truncated_snapshots(self):
        """敏感信息与明确点名却同名的目标均拒绝，完整读数达到摘要上限也不能越过查重。"""
        port = x.DesktopSurface(self.snap, "浏览项目目录")
        self.sample.side_effect = DesktopError("敏感字段")
        with self.assertRaisesRegex(DesktopError, "敏感字段"):
            port.observe()
        self.sample.side_effect = None
        self.sample.return_value = frame(*(node("项目目录", i) for i in range(128)))
        with self.assertRaisesRegex(DesktopError, "同名"):
            port.observe()
        self.submit.assert_not_called()

    def test_changed_identity_and_special_hosts(self):
        """浏览器和资源管理器不得绕过专用路径，进程重用和标题切换令授权失效。"""
        for check in self.browser, self.explorer:
            check.return_value = True
            with self.assertRaises(DesktopError):
                x.DesktopSurface(self.snap, "查找摘要")
            check.return_value = False
        port = x.DesktopSurface(self.snap, "查找摘要")
        self.identity.return_value = (331, "新标题")
        with self.assertRaises(DesktopError):
            port.observe()
        self.identity.return_value = (331, "*保密窗口名")
        self.owner.return_value = (78, "normal")
        with self.assertRaises(DesktopError):
            port.observe()
        self.sample.assert_not_called()

    def test_cancelled_and_taken_over(self):
        """获取提议后用户接管或中断，两个分支都不能发出操作。"""
        port = x.DesktopSurface(self.snap, "查找摘要")
        first = port.observe()["actions"][0]["id"]
        self.available.side_effect = Takeover("接管")
        with self.assertRaises(Takeover):
            port.perform(first, "", self.stop)
        with self.assertRaises(ValueError):
            port.authorize(first, "")
        self.stop.set()
        with self.assertRaisesRegex(DesktopError, "已取消"):
            port.perform(first, "", self.stop)
        self.submit.assert_not_called()

    def test_read_retry_and_no_dispatch_retry(self):
        """过期缓存只能重新采样，写入失败和未生效不得重放。"""
        port = x.DesktopSurface(self.snap, "浏览项目目录")
        self.sample.side_effect = [FrameMoved("缓存失效"), self.snap, self.snap, self.snap]
        key = port.observe()["actions"][0]["id"]
        with patch.object(x, "monotonic", side_effect=(0, 2)), self.assertRaisesRegex(DesktopError, "未核实"):
            port.perform(key, "", self.stop)
        with self.assertRaises(ValueError):
            port.perform(key, "", self.stop)
        self.submit.assert_called_once()


class TextOnlyTests(unittest.TestCase):
    def test_strict_text_never_takes_images(self):
        """对文本导航使用完整敏感检查，但不扩张截图权限。"""
        with patch.object(x.d, "_target", return_value=(22, "应用")), \
                patch.object(x.d, "_rect", return_value=(0, 0, 200, 120)), \
                patch.object(x.d, "_scan", return_value=()) as scan, \
                patch.object(x.d, "_capture") as capture:
            snap = x.d._observe(None, 52, False, strict_text=True)
            self.assertTrue(scan.call_args.args[-1])
            self.assertIsNone(snap.image)
            capture.assert_not_called()
