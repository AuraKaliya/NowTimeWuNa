"""Scripted ASR hypotheses only. These tests do not measure microphone accuracy."""

import unittest

from nowtime.application.modes.interruptions import classify


class InterruptionTests(unittest.TestCase):
    def test_short_listener_cue_needs_final_transcript(self):
        for words in (
            "嗯",
            "嗯嗯。",
            "嗯 哼",
            "哦！",
            "对",
            "对，对对",
            "是 的",
            "好的",
            "明白了",
            "你说",
            "你继续",
            "继续",
            "继续说",
            "请继续",
            "嗯，你说吧",
            "嗯嗯，你继续。",
            "UH HUH",
            "Uh-huh.",
            "Mm-hmm",
            "I’m listening",
            "ＯＫ",
            "OK, okay",
            "ok 你继续",
            "Right!",
            "Yeah yeah",
            "I see",
            "Go ahead",
            "yes, go on",
            "Keep going",
        ):
            with self.subTest(words=words):
                self.assertEqual(classify(words, final=False, duration=0.35), "wait")
                self.assertEqual(classify(words, final=True, duration=0.75), "backchannel")

    def test_wait_for_partial_word_or_cue(self):
        for words in ("我", "继", "你继", "嗯你", "嗯你继", "uh h", "ye", "O", "go a", "kee", "ok go"):
            with self.subTest(words=words):
                self.assertEqual(classify(words, final=False, duration=0.25), "wait")
                self.assertEqual(classify(words, final=True, duration=0.5), "interrupt")

    def test_break_on_intent_even_during_a_partial(self):
        for words in (
            "停",
            "别",
            "不",
            "等",
            "换",
            "改",
            "停一下",
            "不要",
            "不对",
            "错了",
            "暂停操作",
            "结束共享",
            "嗯但是",
            "嗯我有个问题",
            "嗯嗯，停一下",
            "对了",
            "好了",
            "对，但是",
            "好，等下",
            "你说错了",
            "继续点击",
            "你继续滚动",
            "不是这个",
            "先别动",
            "现在改",
            "能不能",
            "点击",
            "打开",
            "NO",
            "STOP",
            "Hold on",
            "wait",
            "Cancel",
            "pause",
            "ok but",
            "nope",
            "okay 先停",
            "right now",
            "continue editing",
            "yeah, but",
            "go on and click",
            "what",
            "no thanks",
        ):
            for final in (False, True):
                with self.subTest(words=words, final=final):
                    self.assertEqual(classify(words, final=final, duration=0.21), "interrupt")

    def test_revisions_can_turn_a_cue_into_a_correction(self):
        for text in ("嗯", "嗯，", "嗯，对"):
            self.assertEqual(classify(text, final=False, duration=0.3), "wait")
        self.assertEqual(classify("嗯，对了", final=False, duration=0.52), "interrupt")
        self.assertEqual(classify("嗯，对了，换成蓝色", final=True, duration=1.5), "interrupt")

    def test_questions_are_not_assent(self):
        for words in ("对？", "嗯？", "是的？", "嗯，真的吗", "对吗", "OK?", "right?", "uh-huh?"):
            with self.subTest(words=words):
                self.assertEqual(classify(words, final=True, duration=0.45), "interrupt")

    def test_noise_tags_do_not_mask_speech(self):
        for words in ("", " … ", "。?", "【噪声】", "[NOISE]", "<unk>", "(cough)", "呃", "um"):
            for final in (False, True):
                self.assertEqual(classify(words, final=final, duration=0.5), "wait")
        self.assertEqual(classify("[noise] 别动", final=False, duration=0.2), "interrupt")
        self.assertEqual(classify("对 [noise]", final=True, duration=0.4), "backchannel")
        self.assertEqual(classify("噪声怎么关", final=False, duration=0.5), "interrupt")

    def test_long_or_unreliable_timing_yields(self):
        self.assertEqual(classify("嗯", final=True, duration=1.6), "backchannel")
        for seconds in (1.62, 6, -1, float("inf"), float("nan")):
            for final in (True, False):
                with self.subTest(seconds=seconds, final=final):
                    self.assertEqual(classify("嗯", final=final, duration=seconds), "interrupt")

    def test_increasing_repetitions_never_match_an_arbitrary_prefix(self):
        self.assertEqual(classify("好" * 5000 + "停", final=False, duration=0.5), "interrupt")
        self.assertEqual(classify("对" * 16, final=True, duration=0.5), "interrupt")
