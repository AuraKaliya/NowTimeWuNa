"""多应用任务只允许从本轮真实匹配的详情取数，不使用夹具验收值。"""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.application.actions.workflow import Choice
from tests.desktop.fixtures import workflow_guard as guard


def detail(trail, *, order=False, title=None):
    """独立构造控件已实际打开的资料页。"""
    action = "交付清单" if order else "附件与交付码"
    title = title or ("项目交付清单" if order else "正式版 v2.1 附件")
    return {"应用": "资料", "操作": "按钮 " + action,
            "回读": {"text": [trail, title, "交付码 QX-1122", "附件 清单.txt"]}}


class ScopeTests(TestCase):
    """全程只用进程与界面的内存替身。"""

    def setUp(self):
        self.enterContext(patch.object(guard.input_focus, "require_background"))
        self.ports = {k: Mock(hwnd=n) for n, k in enumerate(("资料", "文件", "写字板"), 1)}
        self.states = {"资料": {}, "文件": {"root": list(guard.atlas.FILES), "复核": [], "归档": []},
                       "写字板": {"lines": [], "selected": ""}}

    def scope(self, key):
        """从登记的原话初始化，不提供任何验收真值。"""
        auth = guard.Scope(key, self.ports, Mock(closed=Event()), Mock())
        auth.session.last_user = auth.words
        return auth

    def test_wrong_project_refused_before_use(self):
        """即便位于同一分类，同形状的他项附件也不允许复制或传给文档。"""
        auth = self.scope("FLOW-02")
        copy = Choice("文件", "copy:清单.txt:复核", "复制")
        append = Choice("写字板", "append", "追加")
        for history in ([], [detail("空间设计 / 山谷")], [detail("品牌视觉 / 灯塔")],
                        [detail("空间设计 / 灯塔", title="草稿版 v2.2 附件")]):
            with self.assertRaises(ValueError):
                auth.authorize(copy, "", self.states, history)
            with self.assertRaises(ValueError):
                auth.authorize(append, "QX-1122", self.states, history)
        self.states["资料"] = {"text": ["项目分类", "空间设计"]}
        with self.assertRaises(ValueError):
            auth.authorize(Choice("资料", "b2_4", "按钮 山谷"), "", self.states, [])
        auth.authorize(Choice("资料", "b2_1", "按钮 灯塔"), "", self.states, [])

    def test_matching_order_only(self):
        """相邻工单即使已显示也不能作为当前工单的交付码。"""
        auth = self.scope("LOOK-01")
        with self.assertRaises(ValueError):
            auth.answer(["QX-1122"], self.states, [detail("工单中心 / SY-5268", order=True)])
        auth.answer(["QX-1122"], self.states, [detail("工单中心 / SY-4312", order=True)])

    def test_copy_then_move(self):
        """先复制后移动依赖同源回执和当前两端仍然存在。"""
        auth = self.scope("FLOW-07")
        source = [detail("品牌视觉 / 白桦")]
        copy = Choice("文件", "copy:清单.txt:复核", "复制")
        move = Choice("文件", "move:清单.txt:归档", "移动")
        auth.authorize(copy, "", self.states, source)
        with self.assertRaises(ValueError):
            auth.authorize(move, "", self.states, source)
        self.states["文件"]["复核"] = ["清单.txt"]
        with self.assertRaises(ValueError):
            auth.authorize(move, "", self.states, source)
        source.append({"应用": "文件", "标识": copy.key, "回读": dict(self.states["文件"])})
        auth.authorize(move, "", self.states, source)
        self.states["文件"]["复核"] = []
        with self.assertRaises(ValueError):
            auth.authorize(move, "", self.states, source)

    def test_skip_existing_without_overwrite(self):
        """跳过同名原件，其他复制完成后方可执行用户要求的最后移动。"""
        auth = self.scope("SORT-03")
        del auth.ports["资料"]
        self.states["文件"]["复核"] = ["预算.txt"]
        move = Choice("文件", "move:预算.txt:归档", "移动")
        with self.assertRaises(ValueError):
            auth.authorize(Choice("文件", "copy:预算.txt:复核", "复制"), "", self.states, [])
        with self.assertRaises(ValueError):
            auth.authorize(move, "", self.states, [])
        self.states["文件"]["复核"] = list(guard.atlas.FILES)
        auth.authorize(move, "", self.states, [])

    def test_final_selection_requires_all_lines(self):
        """选择指定行前要读回完整行数，不能提前选中又追加再重复选。"""
        auth = self.scope("FLOW-08")
        trace = [{"应用": "资料", "操作": title, "回读": {"当前详情": [title], "错误编号": code}}
                 for title, code in (("北区发票", "ER-86279"), ("南区结算", "ER-27547"))]
        lines = self.states["写字板"]["lines"]
        lines.extend(["故障交接", "北区发票", "ER-86279", "南区结算", "ER-27547"])
        choose = Choice("写字板", "select", "选中")
        with self.assertRaises(ValueError):
            auth.authorize(choose, lines[4], self.states, trace)
        lines.append("清单已复制")
        auth.authorize(choose, lines[4], self.states, trace)
        trace.append({"应用": "写字板", "标识": "select", "值": "ER-27547"})
        with self.assertRaises(ValueError):
            auth.authorize(choose, lines[4], self.states, trace)

    def test_wait_for_all_sources(self):
        """即使用户给了要写的标签，多份报告要求先查齐，不能边读边改。"""
        auth = self.scope("FLOW-05")
        row = {"应用": "资料", "操作": "南区结算", "回读": {"当前详情": ["南区结算"], "错误编号": "ER-12345"}}
        with self.assertRaises(ValueError):
            auth.authorize(Choice("写字板", "append", "追加"), "南区结算", self.states, [row])

    def test_report_detail_and_visible_code(self):
        """标题必须在请求范围，且须在同一详情实际读到该编号。"""
        auth = self.scope("READ-01")
        south = Choice("资料", "南区结算", "南区结算")
        north = Choice("资料", "北区发票", "北区发票")
        with self.assertRaises(ValueError):
            auth.authorize(south, "", self.states, [])
        self.states["资料"]["筛选失败项"] = True
        with self.assertRaises(ValueError):
            auth.authorize(north, "", self.states, [])
        auth.authorize(south, "", self.states, [])
        reading = {"当前详情": ["北区发票"], "错误编号": "ER-12345"}
        trace = [{"应用": "资料", "操作": "南区结算", "回读": reading}]
        with self.assertRaises(ValueError):
            auth.answer(["ER-12345"], self.states, trace)
        reading["当前详情"] = ["南区结算"]
        auth.answer(["ER-12345"], self.states, trace)
        transfer = self.scope("FLOW-08")
        trace.insert(0, {"应用": "资料", "操作": "北区发票",
                         "回读": {"当前详情": ["北区发票"], "错误编号": "ER-32456"}})
        transfer.authorize(Choice("写字板", "append", "追加"), "ER-12345", self.states, trace)
        transfer.authorize(Choice("文件", "copy:清单.txt:复核", "复制"), "", self.states, trace)
