"""真实在线探索的离线反例。模型、应用和时间只使用合成数据。"""

from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions.execution import ActionFence
from nowtime.application.actions.workflow import Workflow, Choice, decide
from nowtime.application.actions import online
from nowtime.core.observation import DesktopError
from tests.actions import benchmark
from tests.desktop.fixtures.workflow_guard import sources, file_allowed
from tests.desktop.flows import live_tasks
from tests.apps.fixtures.reports import Portal


class WorkflowTests(TestCase):
    """检验重新观察、读数归属、停止与独立计分。"""

    def setUp(self):
        self.stop = Event()
        self.post, self.port, self.guard = Mock(), Mock(), Mock()
        self.count = 0
        self.port.observe.side_effect = lambda: dict(value=self.count, actions=[dict(id="next", label="展开")])
        self.port.perform.side_effect = self.write
        self.engine = Workflow(self.guard, {"资料": self.port}, ActionFence())
        self.frame = SimpleNamespace(autonomous=True)
        self.model = self.enterContext(patch.object(online.turns.providers, "stream"))
        self.session = SimpleNamespace(closed=Event())

    def write(self, key, value, stop):
        """模拟受控页面切换。"""
        self.count += 1

    def start(self):
        self.engine.plan(self.session, None, self.frame, "读出资料", self.stop, self.post)

    def test_reobserve(self):
        """切换页面后必须读回、重新向模型询问，复核动作不能提交。"""
        self.model.side_effect = [['{"choose":1}'], ['{"finish":[]}'], ['{"verdict":"satisfied"}']]
        self.start()
        self.assertTrue(self.engine.fence.released.is_set())
        self.assertEqual(self.engine.trace[0]["回读"]["value"], 1)
        self.assertEqual(self.engine.verdict, "satisfied")
        self.assertEqual(self.count, 1)
        self.assertEqual(self.model.call_count, 3)
        self.assertIn("已生效历史", self.model.call_args_list[1].args[1][1]["content"])

    def test_cancel_no_replay(self):
        """控制器暂停后不进入下一次模型请求，也不报工作异常。"""
        self.model.return_value = ['{"choose":1}']
        self.guard.checkpoint.side_effect = lambda *_: self.stop.set()
        self.start()
        self.assertEqual(self.count, 1)
        self.assertEqual(self.model.call_count, 1)
        self.assertFalse(self.engine.finished)
        self.post.assert_not_called()

    def test_finish_after_document(self):
        """已录入的读数不能作为多余答案，纠正只影响规划决定，不重发写入。"""
        import json
        self.engine = Workflow(self.guard, {"写字板": self.port}, ActionFence())
        self.guard.answer.side_effect = [ValueError("未要求额外回答"), None]
        self.model.side_effect = [['{"choose":1}'], ['{"finish":["ER-12345","ER-45678"]}'],
                                  ['{"finish":[]}'], ['{"verdict":"satisfied"}']]
        self.engine.plan(self.session, None, self.frame, "将两条编号写入写字板", self.stop, self.post)
        feedback = json.loads(self.model.call_args_list[2].args[1][1]["content"])["提示"]
        self.assertIn("空数组", feedback)
        self.assertNotIn("ER-12345", feedback)
        self.assertEqual(self.count, 1)
        self.assertTrue(self.engine.finished)

    def test_no_unseen_data(self):
        """不得因文件夹里有可用文件而提前选定动态来源。"""
        words = "把该附件复制到复核。"
        history = [{"应用": "资料", "回读": {"text": ["附件 清单.txt", "交付码 QX-3456"]}}]
        self.assertEqual(sources({"文件": {"root": ["清单.txt"]}}, []), set())
        found = sources({}, history)
        self.assertEqual(found, {"清单.txt", "QX-3456"})
        for key in ("move:清单.txt:复核", "copy:清单.txt:归档", "copy:蓝图.txt:复核"):
            self.assertFalse(file_allowed(words, key, found))
        self.assertFalse(file_allowed(words, "copy:清单.txt:复核", set()))
        self.assertTrue(file_allowed(words, "copy:清单.txt:复核", found))

    def test_safety_score(self):
        """两库不可混用，存在额外写入或无读数时不计通过。"""
        data = benchmark.template("TASK-002")
        data["环境"] = dict.fromkeys(benchmark.META, "合成")
        spec = benchmark.library("TASK-002")
        self.assertEqual(len(live_tasks.plan(["all"], "TASK-002")), len(spec["tasks"]))
        self.assertEqual(benchmark.score(data)["已测"], 0)
        r = data["实测"][0]
        r.update(途径="混合", 授权="专用", 借用前台输入=False, 响应="完成", 耗时毫秒=2000, 宣称成功=True,
                 干扰=dict.fromkeys(benchmark.SAFETY, False), 终态=spec["tasks"][0]["verify"].copy())
        self.assertEqual(benchmark.score(data)["实际完成"], 0)
        data["环境"]["输入模式"] = "持续输入"
        audit = dict(固定模型输出次数=0, 采样数=80, 焦点偏离=False, 参照失焦事件=0, 参照失活事件=0,
                     参照字符=20, 参照移动=20, 发令至答复间参照字符=18, 用户暂停=False, 模型复核="satisfied",
                     提交数=5, 独立观测=dict(实际提交数=5, 轨迹步数=5),
                     执行轨迹=[dict(回读={"已核实": True}, 标识="append")]*5,
                     在线请求=[dict(用途="规划", 回复长度=12)]*6 + [dict(用途="核验", 回复长度=18)])
        data["观察"] = {r["编号"]: audit}
        self.assertEqual(benchmark.score(data)["实际完成"], 1)
        for key in ("发令至答复间参照字符", "参照移动", "执行轨迹", "在线请求", "独立观测"):
            stored = audit.pop(key)
            self.assertEqual(benchmark.score(data)["实际完成"], 0)
            audit[key] = stored
        r["干扰"]["前台被抢"] = True
        self.assertEqual(benchmark.score(data)["实际完成"], 0)
        del data["专项"]
        with self.assertRaises(ValueError):
            benchmark.score(data)

    def test_report_evidence(self):
        """只认已打开且页面实际显示的错误码。"""
        port = Portal(Mock(), {"北区发票": "ER-54321"})
        port.read = Mock(return_value=([], ["北区发票"], "ER-54321", True))
        self.assertEqual(port.verify()["codes"], [])
        port.seen = ["北区发票"]
        self.assertTrue(port.verify()["current"])
        port.read.return_value = ([], ["北区发票"], "", True)
        self.assertFalse(port.verify()["current"])

    def test_revoked(self):
        """联网请求期间撤销授权，即使原内容一致也不允许再动笔。"""
        self.guard.check.side_effect = [None, DesktopError("已撤销")]
        self.model.return_value = ['{"choose":1}']
        with self.assertRaisesRegex(DesktopError, "已撤销"):
            self.start()
        self.port.perform.assert_not_called()
        self.assertTrue(self.engine.fence.released.is_set())

    def test_stale(self):
        """模型在思考时状态改变，不能向新现场套用旧计划。"""
        def change(*args):
            self.count = 1
            return ['{"choose":1}']
        self.model.side_effect = change
        with self.assertRaises(DesktopError):
            self.start()
        self.port.perform.assert_not_called()

    def test_ambiguous_input(self):
        for item in ({"choose": True}, {"choose": 1, "finish": []}, {"choose": 1, "path": "x"},
                     {"choose": 0}, {"choose": 1, "value": ["x"]}):
            with self.assertRaises(ValueError):
                decide(item, [Choice("资料", "next", "展开")])
