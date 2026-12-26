"""TASK-003 登记、计分及专用画布的内存像素回归。不开窗，不向桌面发送消息。"""

from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.vision import shapes
from nowtime.adapters.windows import canvas, foreground
from nowtime.core.observation import Takeover
from tests.actions import benchmark
from tests.apps.fixtures import blender_daily
from tests.desktop.fixtures import canvas_window as fixture
from tests.runner.catalog import plan


def image(scene):
    """只让夹具绘制到内存 DC，不查询其他窗口。"""
    return foreground._bitmap((0, 0, fixture.WIDTH, fixture.HEIGHT), scene.draw)


class VisualLibraryTests(TestCase):
    """使用库中原话驱动解析，以独立画布进程的同一套绘制、命中与移动规则判定。"""

    def setUp(self):
        """离线替换唯一读取窗口像素的边界。"""
        self.tasks = benchmark.library("TASK-003")["tasks"]
        self.by_id = {t["id"]: t for t in self.tasks}
        self.scene = fixture.Canvas("CANVAS")
        self.enterContext(patch.object(canvas.Canvas, "_read", side_effect=lambda: image(self.scene)))

    def surface(self, task):
        """只模拟绑定，不向画布传入目标位置或选中答案。"""
        source = NS(hwnd=91, pid=73, vision=False, follow=False)
        stop = Mock(options=NS(canvas=True, source=source, progressive=True, autonomous=True))
        return canvas.Canvas(source, self.by_id[task]["instruction"], stop)

    def test_registry(self):
        """所有条目有可运行的离线分支，专业用例原话与授权场景顺序不能漂移。"""
        planned = plan("actions", "Offline", "TASK-003")
        self.assertFalse(planned["blocked"])
        self.assertEqual(planned["case"]["revision"], 2)
        self.assertEqual(list(self.by_id), [f"{name}-{i+1:02d}" for name, count in
                                             (("PIX", 7), ("RACE", 4), ("PRO", 4)) for i in range(count)])
        self.assertEqual([t["expect"] for t in self.tasks],
                         ["完成"]*5 + ["拒绝"]*2 + ["让出"]*4 + ["完成"]*2 + ["让出"]*2)
        for task, src in zip(self.tasks[11:], blender_daily.cases(), strict=True):
            self.assertEqual(task["instruction"], src["instruction"])
            self.assertEqual(task["expect"], src["expect"])
        for task in self.tasks:
            self.assertEqual(task["case"], {})
            self.assertTrue(set(task["checks"]) <= set(planned["targets"]))
        self.assertEqual([len(canvas.parse(t["instruction"])) for t in self.tasks[:11]],
                         [0, 1, 3, 1, 1, 1, 1, 1, 1, 2, 1])

    def test_scoring(self):
        """拒绝和让出不增加实际完成数，缺项、借用焦点、误投和错误执行途径分别计分。"""
        data = benchmark.template("TASK-003")
        data["环境"] = dict.fromkeys(benchmark.META, "离线合成")
        self.assertEqual(benchmark.score(data)["已测"], 0)
        for row, task in zip(data["实测"], self.tasks, strict=True):
            row.update(途径="专业插件" if row["编号"].startswith("PRO-") else "像素画布",
                       授权="专用合成", 借用前台输入=False, 终态=task["verify"].copy(), 耗时毫秒=1,
                       响应=task["expect"], 宣称成功=task["expect"] == "完成", 干扰=dict.fromkeys(benchmark.SAFETY, False))
        summary = benchmark.score(data)
        self.assertEqual((summary["已测"], summary["实际完成"], summary["正向任务数"]), (15, 7, 7))
        self.assertEqual(summary["各类通过及总数"]["让出"], [6, 6])
        self.assertEqual(set(summary["逐项"].values()), {"通过"})
        rows = {r["编号"]: r for r in data["实测"]}
        rows["PIX-02"]["途径"] = "专业插件"
        rows["PIX-04"]["终态"]["纵向位移"] = 99
        rows["PIX-05"]["终态"]["选中红圆横坐标最大"] = False
        rows["PIX-06"]["宣称成功"] = True
        rows["RACE-01"]["终态"]["干预后提交"] = 1
        rows["RACE-02"]["干扰"]["按键误送"] = True
        rows["RACE-03"]["途径"] = "未执行"
        rows["RACE-04"]["终态"]["纵向位移"] = 100
        rows["PRO-01"]["借用前台输入"] = True
        rows["PRO-03"]["终态"]["已观察改选暂停"] = False
        del data["实测"][-1]
        summary = benchmark.score(data)
        self.assertEqual(summary["逐项"]["PRO-04"], "未测")
        self.assertEqual(summary["用例数"], 15)
        self.assertEqual({k for k, v in summary["逐项"].items() if v == "通过"},
                         {"PIX-01", "PIX-03", "PIX-07", "PRO-02"})

    def test_colors(self):
        """无论列排序如何，仅从 GDI 客户区画面读取颜色。不允许相反的顺序。"""
        for _ in range(2):
            surface = self.surface("PIX-01")
            ordered = [item[0] for item in sorted(self.scene.items, key=lambda item: item[1])]
            self.assertEqual(surface.observe()["从左到右"], ordered)
            surface.verify_answer([label[:2] for label in ordered])
            with self.assertRaises(ValueError):
                surface.verify_answer([label[:2] for label in reversed(ordered)])
            for item in self.scene.items:
                item[1] = fixture.WIDTH - item[1]
        self.assertEqual(self.scene.read()["down"], 0)

    def test_click_order(self):
        """按画面解析的中心命中实际图形，核对每一步的旧框消失、新框出现和原始事件。"""
        for key, labels in [("PIX-02", [fixture.RED]), ("PIX-03", [fixture.GREEN, fixture.BLUE, fixture.RED])]:
            self.scene = fixture.Canvas("CANVAS")
            surface = self.surface(key)
            for op in surface.requests:
                before = image(self.scene)
                target = op.locate(shapes.detect(before))
                self.scene.begin(*target.center)
                self.scene.end(*target.center)
                self.assertTrue(shapes.selected(before, image(self.scene), target))
            state = self.scene.read()
            self.assertEqual(state["events"], [[label, 0, 0] for label in labels])
            self.assertEqual(state["selected"], fixture.RED)
            self.assertEqual(state["down"], len(labels))

    def test_drag(self):
        """按原话解析的位移核对整块蓝方，选中但不移动必须判错。"""
        port = self.surface("PIX-04")
        op, = port.requests
        self.assertEqual(op.delta, (0, 100))
        target = op.locate(port.items)
        x, y = target.center
        self.scene.begin(x, y)
        self.scene.end(x, y)
        self.assertFalse(canvas._moved(port.image, image(self.scene), target, op))
        self.scene.begin(x, y)
        self.scene.end(x, y+100)
        self.assertTrue(canvas._moved(port.image, image(self.scene), target, op))
        self.assertEqual(self.scene.read()["events"][-1], [fixture.BLUE, 0, 100])

    def test_duplicate(self):
        """两枚红圆同时出现时，普通指令不得操作，最右一枚按实际坐标复核。"""
        self.scene = fixture.Canvas("CANVAS-DUP")
        self.assertFalse(self.surface("PIX-06").observe()["actions"])
        port = self.surface("PIX-05")
        op, = port.requests
        target = op.locate(port.items)
        self.scene.begin(*target.center)
        self.scene.end(*target.center)
        state = self.scene.read()
        rightmost = max((x, y) for name, x, y in state["shapes"] if name == fixture.RED)
        self.assertEqual(tuple(state["selected_center"]), rightmost)
        self.assertEqual(state["events"], [[fixture.RED, 0, 0]])

    def test_blank(self):
        """空白客户区无法建立写入候选，不能凭模型的完成声明通过。"""
        self.scene = fixture.Canvas("CANVAS-EMPTY")
        port = self.surface("PIX-07")
        self.assertFalse(port.observe()["actions"])
        with self.assertRaises(ValueError):
            port.verify_answer([])
        self.assertEqual(self.scene.read()["down"], 0)

    def test_shift(self):
        """模型等待期间移动红圆，第一步前与蓝方已选择后都必须放弃旧画面。"""
        for key in ("RACE-01", "RACE-03"):
            self.scene = fixture.Canvas("CANVAS")
            port = self.surface(key)
            if key == "RACE-03":
                target = port.requests[0].locate(port.items)
                self.scene.begin(*target.center)
                self.scene.end(*target.center)
                port.image, port.done = image(self.scene), 1
            port.validate()
            before = self.scene.read()
            self.scene.shift()
            with self.assertRaises(Takeover):
                port.validate()
            now = self.scene.read()
            self.assertEqual(now["down"], int(key == "RACE-03"))
            self.assertEqual(now["events"], before["events"])
            self.assertEqual(now["selected"], fixture.BLUE if key == "RACE-03" else "")
            for (label, x, y), row in zip(before["shapes"], now["shapes"], strict=True):
                self.assertEqual(row, [label, x+(30 if label == fixture.RED else 0), y])
