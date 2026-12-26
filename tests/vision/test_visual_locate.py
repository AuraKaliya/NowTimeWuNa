"""合成高清图读图标注。模型传输为本机替身，禁止采集新画面和派发操作。"""

import json
import threading
import unittest
from dataclasses import replace
from time import monotonic
from unittest.mock import patch

from nowtime.adapters.windows import foreground
from nowtime.application.conversation import locate, turns
from nowtime.core.profiles import Provider
from tests.vision.test_scene_understanding import TOOL, decode, sample


_FOUND = '{"matches":[[599,308,631,360]]}'
_OK = '{"unique":true,"matched":true}'


class ReadOnlyLocator(unittest.TestCase):
    def setUp(self):
        """在合成快照生成后拦截所有后续采样与输入。"""
        self.frame = sample()
        self.stop = threading.Event()
        self.provider = Provider("示例", "https://example.invalid", "示例", "NO_KEY", True)
        self.stream = self.enterContext(patch.object(turns.providers, "stream"))
        for name in ("_client_pixels", "execute", "observe", "activate"):
            self.enterContext(patch.object(foreground, name, side_effect=AssertionError(name)))

    def mark(self, *, frame=None, words="帮我标出裁切工具", current=None):
        """默认维持当前帧，只有切换测试提供其它现场。"""
        first = self.frame if frame is None else frame
        return locate.mark(self.provider, first, words, self.stop, current or (lambda: first))

    def test_standard_readonly_entry(self):
        """用户在普通只读会话中直接要求标注时无须授予操作权限。"""
        from types import SimpleNamespace
        from unittest.mock import Mock
        from nowtime.application.modes.standard import LiveLink
        from nowtime.application.session import Options, Session
        from nowtime.application.actions.execution import ActionFence
        from tests.vision.test_scene_understanding import APP

        feed = Mock()
        feed.latest.return_value = self.frame
        feed.history.return_value = []
        session = Session(Options(APP), Mock(), factory=lambda *_: feed)
        session.begin("标出裁切工具")
        post = Mock()
        host = SimpleNamespace(deep=None, question=session.last_user, steps=[], action_fence=ActionFence(),
                               cfg=SimpleNamespace(provider=self.provider), work=lambda f: f(self.stop, post))
        self.stream.side_effect = [[_FOUND], [_OK]]
        LiveLink.request(SimpleNamespace(owner=host, current=session))
        self.assertEqual(post.call_args.args[0], "read_marker")
        self.assertIsNotNone(post.call_args.args[1][1])
        self.assertIs(post.call_args.args[1][2], self.frame)
        self.assertFalse(session.options.operate)

    def test_only_explicit_single_requests(self):
        """询问、否定、组合指令及未指定目标不提交标注请求。"""
        for text in ("标出裁切工具", "帮我标出左上角的灰色图标", "指出取色工具", "指一下 Crop Tool"):
            self.assertTrue(locate.requested(text), text)
        for text in ("标出", "标出来", "标出这个", "指一下", "点击取色工具", "如何标出工具",
                     "不要标出裁切工具", "标出裁切工具，然后点击", "标出裁切工具并选中", "指出它",
                     "指出裁切工具和缩放工具", "标出两个红色按钮"):
            self.assertFalse(locate.requested(text), text)
            self.assertIsNone(self.mark(words=text)[1])
        self.stream.assert_not_called()

    def test_reprojects_original_pixels_without_sending_controls(self):
        """整窗、局部、笔画位置及最终预览均与原始窗口像素对应。"""
        self.stream.side_effect = [iter([_FOUND[:8], _FOUND[8:]]), iter([_OK])]
        text, (x, y) = self.mark()
        self.assertIn("候选", text)
        self.assertAlmostEqual(x, 1180 / 1919, delta=.002)
        self.assertAlmostEqual(y, 360 / 1079, delta=.002)
        self.assertEqual(self.stream.call_count, 2)
        for i, call in enumerate(self.stream.call_args_list):
            _, messages, stop = call.args
            self.assertIs(stop, self.stop)
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            parts = messages[1]["content"]
            self.assertEqual(json.loads(parts[0]["text"]), {"对象": "裁切工具"})
            self.assertEqual(len(parts), 2 + i)
            self.assertTrue(parts[1]["image_url"]["url"].endswith(self.frame.image))
            if i:
                detail = decode(parts[2]["image_url"]["url"].split(",")[1])
                self.assertLess(detail.width, 512)
                self.assertGreater(detail.getpixel((detail.width // 2, detail.height // 2))[0], 210)

    def test_refuses_ambiguous_duplicate_empty_and_action_responses(self):
        """模型无权把标注替换成操作，也不能在空白处指定理想位置。"""
        invalid = (
            '{"matches":[]}', '{"matches":[[30,30,90,90]]}',
            '{"matches":[[599,308,631,360],[40,80,70,90]]}',
            '{"matches":[[599,308,631,360]],"type":"click"}',
            '{"matches":[],"matches":[[599,308,631,360]]}',
            '{"matches":[[599,308,631,1100]]}', '{"matches":[[false,308,631,360]]}',
            '{"matches":[[631,308,599,360]]}', '{"matches":[[600,310,600,310]]}', "X" * 601,
        )
        self.stream.side_effect = [iter([item]) for item in invalid]
        for item in invalid:
            self.assertIsNone(self.mark()[1], item)
        self.assertEqual(self.stream.call_count, len(invalid))
        self.stream.side_effect = [iter([_FOUND]), iter(['{"unique":1,"matched":true}'])]
        self.assertIsNone(self.mark()[1])

    def test_rejects_name_conflicts_and_stale_snapshots(self):
        """同名控件与丢失、过期、来源不一致时不向模型提问。"""
        snap = replace(self.frame.snapshot, controls=(TOOL, TOOL))
        duplicate = replace(self.frame, snapshot=snap, detail=replace(self.frame.detail, source=snap))
        self.assertIsNone(self.mark(frame=duplicate, words="指出取色工具")[1])
        self.assertIsNone(self.mark(current=lambda: None)[1])
        self.assertIsNone(self.mark(frame=replace(self.frame, detail=None))[1])
        self.assertIsNone(self.mark(frame=replace(self.frame, image=None))[1])
        self.assertIsNone(self.mark(current=lambda: replace(self.frame, snapshot=replace(snap, pid=87)))[1])
        with patch.object(locate, "monotonic", return_value=self.frame.created + 2):
            self.assertIsNone(self.mark()[1])
        self.provider = replace(self.provider, vision=False)
        self.assertIsNone(self.mark()[1])
        self.stream.assert_not_called()

    def test_drop_changed_frame_and_late_reply(self):
        """允许内容相同的新版本。复核中改口或画面变化立即撤销。"""
        latest = [self.frame]

        def changed(*args):
            """收到答复时缩图相同但高清帧发生变化。"""
            latest[0] = replace(self.frame, detail=replace(self.frame.detail, jpeg=b"changed"))
            yield _FOUND

        self.stream.side_effect = changed
        self.assertIsNone(self.mark(current=lambda: latest[0])[1])
        self.assertEqual(self.stream.call_count, 1)
        now = monotonic()
        snap = replace(self.frame.snapshot, created=now)
        latest[0] = replace(self.frame, version=4, created=now, snapshot=snap,
                            detail=replace(self.frame.detail, source=snap))
        self.stream.side_effect = [iter([_FOUND]), iter([_OK])]
        self.assertIsNotNone(self.mark(current=lambda: latest[0])[1])

        def stopped():
            """模型输出完整响应后才发生取消，后置检查仍需生效。"""
            yield _OK
            self.stop.set()

        self.stream.side_effect = [iter([_FOUND]), stopped()]
        self.assertIsNone(self.mark()[1])
