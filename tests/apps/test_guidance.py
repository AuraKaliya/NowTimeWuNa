"""版本化工作流不能扩展权限、执行模型指令或替代现场。"""

from dataclasses import replace
from unittest import TestCase

from nowtime.adapters.apps.blender import handler
from nowtime.application.collaboration import Collaboration
from nowtime.application.ports.registry import resolve
from nowtime.core.observation import Activity, Capability
from tests.apps.test_blender import state
from tests.support.session_frames import frame


class GuidanceTests(TestCase):
    def test_versions(self):
        """两类软件独立检索，未知版本不开启知识。"""
        objects = resolve("actions").objects
        cap = handler._decode(state(version=[5, 2]))
        self.assertIn("渲染", objects.guidance(cap, "渲染帧")["流程参考"][0]["流程"])
        self.assertFalse(objects.guidance(replace(cap, version=(6, 0)), "渲染帧"))
        self.assertFalse(objects.guidance(handler._decode(state()), "建圆柱"))
        web = Capability("协作浏览器", "a", 1, "", ("app_browser_checklist",), version=(1, 0))
        self.assertIn("表单", objects.guidance(web, "输入文字")["流程参考"][0]["流程"])

    def test_readonly(self):
        """即使已有知识也不推断创建权限。"""
        cap = handler._decode(state(version=[5, 2], writable=False))
        snap = replace(frame(1).snapshot, activity=Activity(True), capabilities=(cap,))
        facts = Collaboration()
        facts.begin("请建一个圆柱体")
        info = facts.summary(snap)["专业软件"][0]
        self.assertIn("圆柱", str(info["流程参考"]))
        self.assertEqual(info["可用操作"], [handler.READ])
        self.assertIn("检查 Blender 视口", facts.help(snap))
        self.assertNotIn("开启 Blender", facts.help(snap))
        self.assertNotIn(cap.identity, str(info))
