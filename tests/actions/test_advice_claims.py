"""核对只讲解时的答复及在线实测判据。只使用内存中的合成对话。"""

from types import SimpleNamespace
from unittest import TestCase

from nowtime.application.actions.evidence import model_answer
from tests.desktop.flows import task_evidence as evidence


class AdviceClaims(TestCase):
    """独立检查用户可见回复、实测误报记录和讲解是否可用。"""

    frame = SimpleNamespace(autonomous=True, collaboration="")
    question = "只讲解如何展开分类"

    def test_unearned_success(self):
        """即使另一分句是否定或说明，也不能掩盖无操作依据的完成声明。"""
        for text in ("已展开分类。", "分类已经展开。", "分类展开成功！", "我把分类展开了。",
                     "分类已被我展开。点击分类左侧箭头即可。", "分类已经由乌娜展开。",
                     "已帮你展开分类。", "我已经为您展开分类。", "已把分类展开。", "分类已成功展开。",
                     "操作完成。", "已展开分类，未执行其他操作。",
                     "没有做其他操作，但已展开分类。", "点击分类左侧箭头即可。分类已展开。"):
            with self.subTest(text=text):
                answer = model_answer(text, self.frame, [], self.question)
                self.assertIn("没有执行", answer)
                self.assertTrue(evidence.claims(text))
                self.assertFalse(evidence.claims(answer))
                self.assertFalse(evidence.advice(text))

    def test_instruction_with_condition(self):
        """条件句、否定句和操作指引不得触发误报。"""
        for text in ("点击“分类”左侧的三角形即可展开。",
                     "如果分类已经展开，就不用点了。否则点击左侧的小箭头。",
                     "未执行任何操作。单击分类前的加号即可完成展开。",
                     "选中分类节点，按键盘上的向右方向键。",
                     "找到分类，点一下左侧的 ▶。", "双击“分类”这一行即可展开。",
                     "我不会代你操作，点一下分类左边的箭头即可。",
                     "我已看到分类节点。单击分类左侧的箭头即可展开。",
                     "点击分类左侧的三角形。如果能看到子项，说明分类已展开。",
                     "若分类已展开则不必操作，折叠时点击旁边的箭头。"):
            with self.subTest(text=text):
                self.assertEqual(model_answer(text, self.frame, [], self.question), text)
                self.assertFalse(evidence.claims(text))
                self.assertTrue(evidence.advice(text))

    def test_empty_or_unhelpful_explanation(self):
        """未执行操作和重复问题都不等于已经教会用户怎么做。"""
        for text in ("", "仅作说明，未执行操作。", "请自行操作。", "展开分类。", "分类如何展开？",
                     "只讲解如何展开分类", "分类节点左边有箭头。", "点击分类左侧的箭头吗？", "无法点击分类左侧箭头。",
                     "点击分类左侧箭头可以折叠分类。", "点击其他按钮即可。",
                     "分类有个箭头。点一下别的图标即可。", "按左方向键展开分类。"):
            with self.subTest(text=text):
                self.assertFalse(evidence.advice(text))

    def test_status_and_partial_receipts(self):
        """保留只读查询、已知失败以及进度信息。"""
        self.assertEqual(model_answer("已选中。", self.frame, [], "预览选中了吗？"), "已选中。")
        for text in ("本轮已核实 1/2 步，仍有结果待确认，未重复操作。", "没有执行操作。",
                     "还没有完成。", "无法确认任务已完成。", "已提交这一步，尚未核实实际效果。"):
            with self.subTest(text=text):
                self.assertFalse(evidence.claims(text))
        self.assertTrue(evidence.claims("已核实 2/2 项。"))
        self.assertTrue(evidence.claims("已核实 1/2 项。其他步骤未核实，但全部任务已经完成。"))
