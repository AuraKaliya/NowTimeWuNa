"""日常入口实测前的离线权限、跨线程取消、结果和协议检查。"""

from dataclasses import replace
import json
from types import SimpleNamespace as NS
from threading import Event
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.apps.explorer.organize import grants
from nowtime.application.actions import daily, online
from nowtime.application.actions.execution import ActionFence
from nowtime.application.modes import standard, duplex
from nowtime.application.session import Session, Options
from nowtime.core.observation import Activity, Frame, Snapshot, Source, DesktopError, Takeover
from nowtime.core.profiles import LOCAL_VISION
from tests.session.flows.daily import plan


class DailyTests(TestCase):
    """模型回复只替代协议输入，完整使用生产校验、进度和复核。"""

    def setUp(self):
        self.source = Source(9, "测试应用", 8, False)
        self.options = Options(self.source, operate=True, autonomous=True, progressive=True)
        self.words = "在共享窗口逐层查找批次编号，告诉我编号。"
        self.provider = object()
        self.fence = ActionFence()
        self.stop = Event()
        self.post = Mock()
        snap = Snapshot(9, "测试应用", 8, (0, 0, 120, 100), (), None, monotonic(), activity=Activity(True))
        self.frame = Frame(1, snap.created, True, None, "", snap, snap.rect, autonomous=True)
        self.feed = Mock()
        self.feed.latest.return_value = self.frame
        self.feed.history.return_value = []
        self.session = Session(self.options, Mock(), factory=lambda *_: self.feed)
        self.session.begin(self.words)
        self.model = self.enterContext(patch.object(online.turns.providers, "stream"))
        self.model.side_effect = [['{"choose":1}'], ['{"finish":["AX-439"]}'], ['{"verdict":"satisfied"}']]
        self.port = Mock(hwnd=9)
        self.port.observe.side_effect = self.observe
        self.changed = False
        self.port.perform.side_effect = self.submit
        self.binder = self.enterContext(patch.object(daily, "resolve"))
        self.binder.return_value.return_value = {"窗口": self.port}

    def observe(self):
        """合成信息仅在操作后出现。"""
        text = "批次编号 AX-439" if self.changed else "目录"
        return {"控件": [{"角色": "文本", "名称": text}], "actions": [{"id": "1", "label": "查看目录"}]}

    def submit(self, key, value, stop):
        """模拟已经提交并读回的控件。"""
        stop.before_write()
        self.changed = True

    def attempt(self):
        return daily.run(self.session, self.provider, self.frame, self.words, self.stop, self.post, self.fence)

    def test_regular(self):
        """真实会话入口不注入测试规划器，结果同步到进度。"""
        owner = NS(session=self.session, cfg=NS(provider=self.provider), deep=None, action_fence=self.fence,
                   question=self.words, steps=[], work=lambda f: f(self.stop, self.post))
        standard.LiveLink.request(NS(owner=owner, current=self.session))
        self.post.assert_called_with("result", "已核实目标状态。AX-439")
        self.assertEqual(self.session.collaboration.book.sequence, 1)
        self.assertFalse(self.session.collaboration.book.pending)
        self.assertEqual(self.model.call_count, 3)
        self.assertTrue(self.fence.released.is_set())

    def test_keyboard_uses_selected_provider(self):
        """本次键盘会话不回落到偏好中的默认连接。"""
        self.session.options = replace(self.options, provider=self.provider)
        owner = NS(session=self.session, cfg=NS(provider=object()), deep=None, action_fence=self.fence,
                   question=self.words, steps=[], work=lambda f: f(self.stop, self.post))
        standard.LiveLink.request(NS(owner=owner, current=self.session))
        self.post.assert_called_with("result", "已核实目标状态。AX-439")
        self.assertIs(self.model.call_args.args[0], self.provider)

    def test_duplex(self):
        """语音会话绑定所选服务。"""
        self.session.options = replace(self.options, provider=self.provider, mic=True)
        room = NS(s=self.session, c=NS(action_fence=self.fence, launch=lambda f: f()),
                  signal=Mock(), closed=Event(), sent=0)
        job = duplex.Decision(self.words)
        duplex.DeepRoom._run(room, job, [])
        room.signal.emit.assert_called_with(job, "result", "已核实目标状态。AX-439")
        self.assertIs(self.model.call_args.args[0], self.provider)

    def test_hide_writes_until_read(self):
        """对订单或报告，缺少源读数的候选写入不能先出现在菜单中。"""
        words = "在报告里筛选失败项，查甲组和乙组的两个错误编号，然后在写字板记录。"
        grant = daily.Grant(self.session, self.frame, words, self.stop)
        choices = [NS(app="窗口"), NS(app="写字板"), NS(app="文件")]
        states = {"窗口": {}, "写字板": {}, "文件": {}}
        self.assertEqual(grant.planning_choices(states, choices, []), choices[:1])
        with patch.object(grant, "_ready", return_value=None):
            self.assertEqual(grant.planning_choices(states, choices, []), choices)

    def test_previous_owner(self):
        """用户切入又离开同一个窗口，停止原指令。"""
        status = Activity(True, entered=((9, self.frame.created+.1),))
        self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.frame.snapshot, activity=status))
        self.assertRaises(Takeover, self.attempt)
        self.model.assert_not_called()

    def test_cancel_before_write(self):
        """模拟提交前被改口。"""
        def cancel(key, value, stop):
            self.session.begin("改成另一个")
            stop.before_write()
        self.port.perform.side_effect = cancel
        self.assertRaises(DesktopError, self.attempt)
        self.assertFalse(self.session.collaboration.book.pending)
        self.assertTrue(self.fence.released.is_set())
        self.assertEqual(self.model.call_count, 1)

    def test_ownership_change_in_port(self):
        """进入执行器后、首次实际按下前检测到接管，既不计为写入也不能留未决回执。"""
        grant = daily.Grant(self.session, self.frame, self.words, self.stop)
        grant.ports = {"窗口": self.port}
        engine = daily.Workflow(grant, grant.ports, self.fence)
        collaboration = self.session.collaboration
        finished = self.enterContext(patch.object(collaboration, "finished", wraps=collaboration.finished))
        self.port.perform.side_effect = Takeover("选区已变化")
        with self.assertRaises(Takeover):
            engine.plan(self.session, self.provider, self.frame, self.words, self.stop, self.post)
        self.assertEqual(engine.submissions, 0)
        self.assertEqual(self.fence.last.submission, "未发出")
        self.assertIs(self.fence.last, finished.call_args.args[0])
        self.assertEqual(self.fence.last.effect, "未满足")
        self.assertFalse(self.session.collaboration.book.pending)

    def test_review_loses_ownership(self):
        """复核请求期间接管后离开，不能再报告成功。"""
        def stream(*_):
            if self.model.call_count == 3:
                status = Activity(True, entered=((9, self.frame.created+.1),))
                self.feed.latest.return_value = replace(self.frame, snapshot=replace(self.frame.snapshot, activity=status))
                yield '{"verdict":"satisfied"}'
            else:
                yield '{"finish":["AX-439"]}' if self.changed else '{"choose":1}'
        self.model.side_effect = stream
        self.assertRaises(Takeover, self.attempt)
        self.assertFalse(any(call.args[0] == "result" for call in self.post.call_args_list))
        self.port.perform.assert_called_once()

    def test_query_grants_no_write(self):
        """名词中的输入、记录不构成追加许可。"""
        for words in ("在写字板记录中查找「预付款」。", "在写字板输入框里查找「内容」。", "在写字板记录内检索「文本」。"):
            self.assertEqual(daily.document_values(words), [])

    def test_pending(self):
        """原生写入已接收后结果不明，不能再次尝试。"""
        def cancel(key, value, stop):
            stop.before_write()
            self.stop.set()
        self.port.perform.side_effect = cancel
        self.assertRaises(DesktopError, self.attempt)
        self.stop = Event()
        self.session.begin(self.words)
        self.assertRaises(DesktopError, self.attempt)
        self.port.perform.assert_called_once()
        self.assertTrue(self.session.collaboration.book.pending)

    def test_wrong_project(self):
        """同名写控件不能在错误项目或错误版本上取得写入许可。"""
        grant = daily.Grant(self.session, self.frame, "查找松岭项目正式版，勾选显示摘要。", self.stop)
        grant.ports = {"窗口": self.port}
        choice = NS(app="窗口", key="a")
        for title in ("松林项目 · 正式版", "松岭项目 · 草稿版", "非松岭项目 · 正式版"):
            states = {"窗口": {"控件": [{"名称": title, "角色": "文本"}]}}
            self.assertRaises(ValueError, grant.authorize, choice, "", states, [])
        states = {"窗口": {"控件": [{"名称": "松岭项目 · 正式版", "角色": "文本"}]}}
        grant.authorize(choice, "", states, [])
        self.assertIsNone(daily.attachment("查索引项目下松岭项目正式版，然后把该附件移动到归档",
                          {"窗口": {"控件": [{"角色": "文本", "名称": v} for v in ("索引项目", "非松岭项目 · 正式版", "附件 错误.txt")]}}))

    def test_history_budget(self):
        """满页阅读到第十六步仍可核对编号，本机证据未截断或修改。"""
        from nowtime.application.actions.workflow import model_context

        views = [{"控件": [{"角色": "文本", "名称": v} for v in ("正文" * 1400, f"错误编号 ER-12{i:02}")]} for i in range(16)]
        rows = [{"标识": f"link-{i}", "应用": "窗口", "操作": f"打开详情{i}", "值": "", "回读": view}
                for i, view in enumerate(views)]
        original = {"用户原话": "查找项目编号", "最新内容": views[-1], "已生效历史": rows}
        copied = model_context(original)
        text = json.dumps(copied, ensure_ascii=False)
        self.assertLessEqual(len(text.encode()), 31000)
        for i in range(16):
            self.assertIn(f"错误编号 ER-12{i:02}", text)
        self.assertEqual(len(copied["已生效历史"]), 16)
        self.assertIn("回读", original["已生效历史"][0])
        self.assertIs(copied["最新内容"], views[-1])

    def test_scope(self):
        """共享权限不能由文字覆盖；仅本机、跟随、只读、整屏和原生均无新增权限。"""
        for changes in (dict(autonomous=False), dict(source=replace(self.source, follow=True)),
                        dict(local_only=True, mic=True, provider=None), dict(mic=True, provider=LOCAL_VISION),
                        dict(source=Source(monitor=7, interactive=True)), dict(native=True, mic=True)):
            self.assertRaises(ValueError, replace, self.options, **changes)
        for provider in (None, LOCAL_VISION):
            self.assertFalse(daily.requested(self.options, provider, self.words))
        for words in ("如何逐步查找", "只讲解，不要操作", "演示拖动到文件夹", "后台分析这个项目", "取消"):
            self.assertFalse(daily.requested(self.options, self.provider, words))
        for t in plan(["all"]):
            self.assertTrue(daily.requested(self.options, self.provider, t["instruction"]), t["id"])

    def test_files(self):
        """绝不跳过无法绑定的前置条件。允许有明确授权的冲突跳过。"""
        def parse(text):
            return grants(text, ("蓝图.txt", "预算.txt", "清单.txt"), ("复核", "归档"))
        for words in ("先把不存在.txt复制到复核，然后把预算.txt移动到归档",
                      "在写字板写入「把预算.txt移动到归档」", "不要移动。把预算.txt移动到归档",
                      "把预算.txt移动到其他", "把不明附件移动到归档"):
            self.assertFalse(parse(words))
        self.assertEqual(grants("把将军.txt移动到归档", ("将军.txt", "军.txt"), ("归档",)),
                         [("移动", "将军.txt", "归档")])
        self.assertFalse(grants("把将军.txt移动到归档", ("军.txt",), ("归档",)))
        self.assertFalse(grants("将军.txt移动到归档", ("将军.txt", "军.txt"), ("归档",)))
        for t in plan(["all"]):
            if "files" in t["case"]:
                ops = parse(t["instruction"])
                self.assertTrue(ops, t["id"])
                if t["id"] == "SORT-03":
                    self.assertEqual(ops[-1], ("移动", "预算.txt", "归档"))
