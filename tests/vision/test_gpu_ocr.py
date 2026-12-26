"""Offline queue, bounds, subprocess protocol and lifetime checks for local OCR."""


from __future__ import annotations

import json
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nowtime.adapters.vision.ocr import gpu_ocr


def frame(version=1, image="QQ==", title="Synthetic", hwnd=8):
    return SimpleNamespace(
        version=version,
        image=image,
        title=title,
        rect=(0, 0, 800, 600),
        snapshot=SimpleNamespace(hwnd=hwnd, pid=99),
    )


def process(script):
    return subprocess.Popen(
        [sys.executable, "-I", "-X", "utf8", "-u", "-c", "import sys,json,time\n" + script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


_ECHO = """
print("ready")
for idx, line in enumerate(sys.stdin, 1):
    print(json.dumps([[str(idx) + line.strip(), [1, 2, 3, 4], 0.92]]))
"""


class GPUOCRTest(unittest.TestCase):
    def test_label_allows_leading_checkbox_only(self):
        for text in ("自动换行", "□ 自动换行", "☐自动换行", "☑自动换行", "☒ 自动换行"):
            line = gpu_ocr.Line(text, (0, 0, 100, 50), 0.9)
            self.assertEqual(line.label, "自动换行")
            self.assertEqual(line.text, text)
        for text in ("取消自动换行", "打开自动换行", "选项□自动换行"):
            self.assertEqual(gpu_ocr.Line(text, (0, 0, 100, 50), 0.9).label, text)

    def wait(self, fn):
        deadline = time.monotonic() + 3
        while not (value := fn()):
            if time.monotonic() > deadline:
                self.fail("Timed out waiting for the local fixture process")
            time.sleep(0.003)
        return value

    def start(self, script):
        stub = patch.object(gpu_ocr, "_launch", side_effect=lambda: process(script))
        stub.start()
        self.addCleanup(stub.stop)
        w = gpu_ocr.Worker()
        self.addCleanup(lambda: self.assertTrue(w.wait_closed()))
        self.addCleanup(w.close)
        return w

    def test_missing_frame_never_starts(self):
        with patch.object(gpu_ocr, "_launch") as launch:
            w = gpu_ocr.Worker()
            w.submit(None)
            w.submit(frame(image=None))
            w.submit(frame(image="A" * (gpu_ocr._MAX_IMAGE + 1)))
            w.close()
            w.submit(frame(2))
            self.assertTrue(w.wait_closed())
            launch.assert_not_called()

    def test_missing_installation_is_offline(self):
        with patch.object(gpu_ocr, "_DLL_FILE") as source, patch.object(subprocess, "Popen") as launch:
            source.read_text.side_effect = FileNotFoundError
            self.assertFalse(gpu_ocr.available())
            worker = gpu_ocr.Worker()
            worker.submit(frame())
            self.assertTrue(worker.wait_closed())
            self.assertTrue(worker.failed)
            self.assertFalse(worker.latest(frame()))
            launch.assert_not_called()

    def test_dedup_requires_same_scope_and_pixels(self):
        w = self.start(_ECHO)
        initial = frame()
        w.submit(initial)
        lines = self.wait(lambda: w.latest(initial))
        self.assertEqual(lines[0].text, "1QQ==")
        self.assertNotIn("QQ==", repr(lines))
        w.submit(frame(2))
        self.assertEqual(w.latest(frame(2)), lines)
        for mismatch in (frame(title="other"), frame(hwnd=9), frame(image="Qg==")):
            self.assertFalse(w.latest(mismatch))
        newer = frame(3, image="Qg==")
        w.submit(newer)
        w.submit(initial)
        self.assertEqual(self.wait(lambda: w.latest(newer))[0].text, "2Qg==")
        self.assertFalse(w.latest(initial))
        w.submit(frame(4, image=None))
        self.assertFalse(w.latest(newer))
        w.close()
        self.assertTrue(w.wait_closed())
        self.assertFalse(w.failed)

    def test_warmup_coalesces_requests(self):
        w = self.start("time.sleep(0.12)\n" + _ECHO)
        for idx in range(1, 101):
            w.submit(frame(idx, image=f"frame{idx}"))
        last = frame(100, image="frame100")
        self.assertEqual(self.wait(lambda: w.latest(last))[0].text, "1frame100")

    def test_process_exit_does_not_publish_results(self):
        w = self.start("print('ready')\ninput()\nprint('malformed')")
        w.submit(frame())
        self.wait(lambda: w.failed)
        self.assertFalse(w.latest(frame()))
        self.assertTrue(w.wait_closed())

    def test_truncation_survives_score_filter(self):
        """第 97 个框未被处理。即使前 96 个中一条被过滤，也不能宣称读完。"""
        raw = {"lines": [["同行", [10, 5*y, 40, 5*y+3], .94] for y in range(95)],
               "limits": ["boxes"], "unread": [[5, 600, 80, 700]]}
        worker = self.start("print('ready')\ninput()\nprint(" + repr(json.dumps(raw)) + ")\ninput()")
        worker.submit(frame())
        batch = self.wait(lambda: worker.reading(frame()))
        self.assertEqual(len(batch.lines), 95)
        self.assertEqual(batch.lines, worker.latest(frame()))
        self.assertEqual(batch.limits, ("boxes",))
        self.assertEqual(batch.unread, ((5, 600, 80, 700),))
        self.assertNotIn("同行", repr(batch))
        self.assertIsNone(worker.reading(frame(hwnd=12)))
        worker.close()
        self.assertIsNone(worker.reading(frame()))

    def test_unknown_coverage_only_supports_legacy_reader(self):
        """旧版管道中的数组仍能供本机标注，但无法证明范围完整。"""
        worker = self.start(_ECHO)
        worker.submit(frame())
        batch = self.wait(lambda: worker.reading(frame()))
        self.assertEqual(batch.limits, ("legacy",))
        self.assertEqual(batch.lines, worker.latest(frame()))

    def test_empty_reading_and_invalid_coverage(self):
        """已读空白区域与尚未收到消息分开；拒绝不完整或畸形的覆盖声明。"""
        blank = {"lines": [], "unread": [], "limits": []}
        self.assertEqual(gpu_ocr._decode_reading(json.dumps(blank).encode()).lines, ())
        for change in ({"limits": ["unknown"]}, {"limits": ["boxes", "boxes"]},
                       {"limits": ["boxes"]}, {"unread": [[1, 2, True, 4]]},
                       {"unread": [[1, 2, 3, 4]] * 97}, {"unread": [[1, 2, 3, 1001]]},
                       {"scope": "other"}, {"lines": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                gpu_ocr._decode_reading(json.dumps(blank | change).encode())

    def test_stop_inflight_before_callback(self):
        w = self.start("print('ready')\ninput()\ntime.sleep(15)")
        w.submit(frame())
        self.wait(lambda: w._process is not None and w._pending is None)
        w.close()
        self.assertTrue(w.wait_closed())
        self.assertFalse(w.latest(frame()))
        self.assertFalse(w.failed)

    def test_old_result_dropped_even_after_a_b_a(self):
        w = self.start(_ECHO.replace("    print", "    time.sleep(0.15)\n    print"))
        w.submit(frame())
        self.wait(lambda: w._process is not None and w._pending is None)
        w.submit(frame(2, image="Qg=="))
        newest = frame(3)
        w.submit(newest)
        self.assertEqual(self.wait(lambda: w.latest(newest))[0].text, "2QQ==")
        self.assertFalse(w.latest(frame(1)))

    def test_reject_malformed_records(self):
        valid = ["ok", [0, 0, 1, 1], 0.9]
        for bad in (
            ["\n", [0, 0, 1, 1], 1],
            ["ok", [0, 0, 1, 1], float("nan")],
            ["ok", [0, 0, 1, 1], True],
            ["ok", [-1, 0, 1, 1], 0.9],
            ["ok", [1, 0, 1, 1], 0.9],
            ["ok", [1, 0, 1001, 1], 0.9],
            ["ok", [True, 0, 2, 1], 0.9],
        ):
            with self.assertRaises(ValueError):
                gpu_ocr._decode(json.dumps([valid, bad]).encode())
        with self.assertRaises(ValueError):
            gpu_ocr._decode(json.dumps([valid] * 97).encode())
