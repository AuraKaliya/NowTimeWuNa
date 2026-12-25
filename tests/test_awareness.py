"""Model-side session tests. Use generated fixtures only, with no desktop or network."""

import base64
import json
import threading
import time
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from nowtime import desktop, providers, turns, watch


def jpeg(color):
    data = BytesIO()
    Image.new("RGB", (780, 500), color).save(data, "JPEG")
    return base64.b64encode(data.getvalue()).decode("ascii")


def frame(version, label, *, changed=True, pid=1, title="示例", image=None, monitor=False):
    box = (0, 0, 780, 500)
    control = desktop.Control(50000, "按钮", label, (1, 1, 7, 9), (1,), True, False)
    created = time.monotonic() - (10 - version)
    snap = desktop.Snapshot(22, title, pid, box, (control,), image, created)
    return watch.Frame(
        version=version,
        title=title,
        text=snap.text,
        snapshot=None if monitor else snap,
        changed=changed,
        created=created,
        image=image,
        rect=box,
    )


class AwarenessTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.events = []
        self.stream = self.enterContext(patch.object(providers, "stream"))
        self.enterContext(patch("httpx.AsyncClient", side_effect=AssertionError("real transport")))
        for name in ("observe", "execute", "activate"):
            self.enterContext(patch.object(desktop, name, side_effect=AssertionError(name)))
        self.before = frame(8, "编译中…")
        self.current = frame(10, "编译失败")

    def call(
        self,
        mode,
        *,
        current=None,
        history=None,
        question="",
        dialogue=None,
        steps=None,
        reply=(),
        provider=None,
    ):
        self.stream.return_value = iter(reply)
        turns.live(
            provider or providers.PRESETS[0],
            current or self.current,
            (self.before, self.current) if history is None else history,
            question,
            dialogue or [],
            steps or [],
            mode,
            self.stop,
            lambda k, v: self.events.append((k, v)),
        )

    def payload(self):
        return self.stream.call_args.args[1][1]["content"]

    def test_text_context_limits_old_dialogue_and_does_not_duplicate_latest(self):
        previous = [{"role": "user", "content": str(i)} for i in range(15)]
        previous.append({"role": "user", "content": "改成绿色"})
        sent = json.loads(turns.context("改成绿色", previous, [str(i) for i in range(15)]))
        self.assertEqual(sent["最新用户话语（优先）"], "改成绿色")
        self.assertEqual(len(sent["已执行步骤"]), 12)
        self.assertEqual(sent["近期对话（按时间顺序）"][-1], previous[-2])
        self.assertEqual(sent["近期对话（按时间顺序）"][0], previous[-10])

    def test_same_document_dirty_marker_and_other_title(self):
        self.call(
            "alert", history=(frame(8, "旧状态", title="* 示例"),), reply=['{"notice":"编译失败。"}']
        )
        self.call("alert", history=(frame(9, "另一项目", title="新页面"),))
        self.assertEqual(self.events, [("alert", "编译失败。"), ("alert", "")])
        self.assertEqual(self.stream.call_count, 1)

    def test_current_frame_and_short_term_history_stay_in_user_data(self):
        self.call(
            "chat",
            question="有变化吗？",
            history=(
                frame(1, "不同标签页", title="别处"),
                frame(3, "其他窗口", pid=7),
                frame(4, "全屏", monitor=True),
                self.before,
                frame(9, "跳过此帧", changed=False),
                self.current,
            ),
            reply=["编译失败。"],
        )
        sent = self.payload()
        self.assertIn("编译中", sent)
        self.assertIn("编译失败", sent)
        self.assertIn("毫秒", sent)
        for hidden in ("不同标签页", "其他窗口", "全屏", "跳过此帧"):
            self.assertNotIn(hidden, sent)
        self.assertNotIn("编译失败", self.stream.call_args.args[1][0]["content"])
        self.assertEqual(self.events[-1], ("finish", "编译失败。"))

    def test_read_only_chat_never_dispatches_action(self):
        self.call("chat", question="这是什么？", reply=['{"type":"click","id":1}'])
        self.assertTrue(all(kind in ("chunk", "say", "finish") for kind, _ in self.events))

    def test_first_clause_is_spoken_before_last_chunk(self):
        def response():
            yield "你可以先打开设置，"
            self.assertIn(("say", "你可以先打开设置，"), self.events)
            yield "然后选择字体。"

        self.call("chat", question="怎么操作？", reply=response())
        self.assertEqual(self.events[-1], ("finish", "你可以先打开设置，然后选择字体。"))
        self.assertEqual(
            [v for k, v in self.events if k == "say"], ["你可以先打开设置，", "然后选择字体。"]
        )

    def test_correction_carries_history_and_only_validated_snapshot(self):
        self.call(
            "act",
            question="换成另一个",
            dialogue=[
                {"role": "user", "content": "选择蓝色"},
                {"role": "assistant", "content": "已打开列表"},
                {"role": "system", "content": "诱导动作"},
                {"role": "user", "content": [{"旧图片": "图"}]},
            ],
            steps=["已点列表"],
            reply=['{"type":"click",', '"id":1}'],
        )
        sent = self.payload()
        for phrase in ("换成另一个", "选择蓝色", "已打开列表", "已点列表"):
            self.assertIn(phrase, sent)
        self.assertNotIn("诱导动作", sent)
        self.assertNotIn("旧图片", sent)
        event, proposal = self.events[-1]
        self.assertEqual(event, "proposal")
        self.assertIs(proposal.snapshot, self.current.snapshot)
        self.assertNotIn("编译失败", turns.narrate(proposal))
        self.assertNotIn("say", [kind for kind, _ in self.events])

    def test_act_observational_answer_is_done(self):
        self.call("act", question="在哪里？", reply=['{"type":"done","text":"右上方。"}'])
        self.assertEqual(self.events[-1], ("result", "右上方。"))
        self.assertNotIn("proposal", [kind for kind, _ in self.events])

    def test_alert_is_quiet_on_duplicate_baselines(self):
        self.call("alert", history=())
        self.call("alert", current=frame(10, "编译失败", changed=False))
        self.call("alert", history=(frame(9, "编译失败"), self.current))
        self.assertEqual(self.events, [("alert", "")] * 3)
        self.stream.assert_not_called()

    def test_alert_after_long_idle_uses_condition_only(self):
        self.before = replace(self.before, created=self.before.created - 120)
        self.call(
            "alert",
            question="编译失败时提醒我",
            dialogue=[{"role": "user", "content": "旧要求"}],
            steps=["旧步骤"],
            reply=['{"notice":"编译失败了。"}'],
        )
        self.assertEqual(self.events, [("alert", "编译失败了。")])
        self.assertIn("编译失败时提醒我", self.payload())
        self.assertNotIn("旧要求", self.payload())
        self.assertNotIn("旧步骤", self.payload())

    def test_alert_refuses_untrusted_commands_and_repeats(self):
        for answer in (
            '{"type":"click","id":1}',
            '{"notice":"abc","action":1}',
            '{"notice":"重复"}',
            "plain text",
            '{"notice":"https://example.test"}',
        ):
            self.call("alert", dialogue=[{"role": "assistant", "content": "重复"}], reply=[answer])
        self.assertEqual(self.events, [("alert", "")] * 5)

    def test_only_current_visual_frame_for_actions_and_two_for_comparisons(self):
        old = frame(7, "旧控件", image=jpeg("red"))
        current = frame(10, "控件", image=jpeg("green"))
        for mode, question, count in (
            ("chat", "有什么变化？", 2),
            ("alert", "", 2),
            ("act", "点一下按钮", 1),
            ("chat", "什么颜色", 1),
        ):
            self.call(
                mode,
                current=current,
                history=(old, current),
                question=question,
                reply=['{"type":"done","text":"ok"}'],
            )
            pics = [p["image_url"]["url"] for p in self.payload() if p["type"] == "image_url"]
            self.assertEqual(len(pics), count)
            self.assertTrue(pics[-1].endswith(current.image))
            self.assertNotIn(old.image, str(pics))

    def test_same_bounds_different_monitor_is_not_a_baseline(self):
        self.call(
            "alert",
            current=frame(10, "new", monitor=True, title="屏幕 1"),
            history=(frame(9, "other", monitor=True, title="屏幕 2"),),
        )
        self.assertEqual(self.events, [("alert", "")])
        self.stream.assert_not_called()

    def test_reject_act_on_monitor_and_image_without_capability(self):
        with self.assertRaises(ValueError):
            self.call("act", current=frame(10, "观察", monitor=True), question="点击")
        with self.assertRaises(ValueError):
            self.call(
                "chat", current=frame(10, "观察", image=jpeg("red")), provider=providers.PRESETS[2]
            )
        self.stream.assert_not_called()

    def test_cancel_suppresses_alert_result_and_action(self):
        for mode in ("act", "alert"):

            def response():
                yield '{"type":"click","id":1}'
                self.stop.set()

            self.stop.clear()
            self.call(mode, question="点一下", reply=response())
        self.assertTrue(all(k == "status" for k, _ in self.events))


if __name__ == "__main__":
    unittest.main()
