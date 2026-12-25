"""Opt-in end-to-end test. No microphone, screen access, user data or network."""

import base64
import io
import os
import statistics
import time
import unittest
from threading import Event
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

from nowtime import gpu_ocr, interaction


def fixture(version):
    image = Image.new("RGB", (960, 540), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("msyh.ttc", 34)
    draw.text((70, 68), "自动换行", font=font, fill="black")
    draw.text((485, 310), f"Project {version:02d}", font=font, fill="#112244")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=84)
    return SimpleNamespace(
        title="Synthetic",
        rect=(0, 0, 960, 540),
        version=version,
        image=base64.b64encode(buf.getvalue()).decode("ascii"),
    )


@unittest.skipUnless(os.environ.get("NOWTIME_OCR_TEST") == "1", "local GPU opt-in")
class GPUDeviceTest(unittest.TestCase):
    def test_real_cuda_worker(self):
        self.assertTrue(gpu_ocr.available())
        session = SimpleNamespace(closed=Event(), options=SimpleNamespace(ocr=True, operate=True))
        local = interaction.Interaction(session)
        worker = local.reader
        timings = []
        frame = None
        try:
            for version in range(1, 12):
                frame = fixture(version)
                frame.snapshot = None
                start = time.monotonic()
                worker.submit(frame)
                while not (lines := worker.latest(frame)):
                    self.assertFalse(worker.failed, "CUDA worker unavailable")
                    self.assertLess(time.monotonic() - start, 100 if version == 1 else 12)
                    time.sleep(0.002)
                timings.append(1000 * (time.monotonic() - start))
                marker = local.resolve("标出自动换行", frame, final=True)
                self.assertIsNotNone(marker)
                self.assertIsNone(marker.plan)
                self.assertLess(marker.position[0], 0.3)
                self.assertIn("自动换行", local.resolve("本机 识字。", frame, final=True).text)
                self.assertIsNone(local.resolve("勾选自动换行", frame, final=True))
                self.assertTrue(
                    any(
                        x.text == "自动换行" and x.box[0] < 120 < x.box[2] and x.box[1] < 170 < x.box[3]
                        for x in lines
                    )
                )
                self.assertTrue(
                    any(
                        x.text.replace(" ", "") == f"Project{version:02d}" and x.box[0] > 450
                        for x in lines
                    )
                )
            print(f"Frame ms, first={timings[0]:.1f} warm median={statistics.median(timings[1:]):.1f}")
        finally:
            local.close()
            self.assertTrue(worker.wait_closed(5))
            self.assertFalse(worker.latest(frame))
