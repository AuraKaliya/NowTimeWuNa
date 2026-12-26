"""离线复查 OCR 覆盖范围，使用合成检测图与受控识字进程，不采集真实画面。"""

import json
import runpy
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from nowtime.adapters.vision import visual_labels
from nowtime.adapters.vision.ocr import coverage, gpu_ocr
from nowtime.adapters.vision.visual_regions import Target
from nowtime.core.observation import DesktopError, Takeover


class DetectorCoverage(TestCase):
    """保留真实检测后处理与打包，替换隔离环境中的原生库和推理。"""

    def setUp(self):
        """返回可控的轮廓数量，单个轮廓按几何决定是否入选。"""
        image = np.full((200, 250, 3), 180, np.uint8)
        self.shapes = []
        cv = SimpleNamespace(
            IMREAD_COLOR=1, RETR_EXTERNAL=1, CHAIN_APPROX_SIMPLE=1,
            imdecode=lambda *_: image, resize=lambda a, _: np.repeat(np.repeat(a, 2, axis=0), 2, axis=1),
            dilate=lambda mask, _: mask, findContours=lambda *_: (self.shapes, None),
            contourArea=lambda c: c[2]*c[3], boundingRect=lambda c: c,
        )
        with patch.dict(sys.modules, cv2=cv, onnxruntime=SimpleNamespace()):
            engine = runpy.run_path(str(gpu_ocr._ENGINE))["Engine"]
        self.reader = engine.__new__(engine)
        self.reader.previous = {}
        self.reader.det_image = np.zeros((1, 3, 400, 500), np.float32)
        self.reader.det = Mock()
        self.reader.det.run.return_value = [np.ones((1, 1, 400, 500), np.float32)]

    def test_extra_box_then_weak_result(self):
        """第 97 框截断且前 96 框丢失一个低分项，仍有明确的未决证据。"""
        self.shapes[:] = [(15 + (i % 10)*40, 15 + (i // 10)*38, 20, 12) for i in range(96)]
        self.assertFalse(self.reader._regions(np.empty((200, 250, 3)))[1])
        self.shapes.append((3, 3, 12, 10))
        self.shapes[0] = (15, 15, 26, 12)
        self.reader._recognize = lambda crops: (("低分", .45) if crop.shape[1] > 16
                                               else ("普通行", .98) for crop in crops)
        raw = json.dumps(self.reader.scan(b"\xff\xd8"))
        batch = gpu_ocr._decode_reading(raw.encode())
        self.assertNotIn("低分", str(json.loads(raw)["lines"]))
        self.assertEqual((len(batch.lines), len(batch.unread), batch.limits), (95, 1, ("boxes",)))
        self.assertEqual(len(self.reader.read(b"\xff\xd8")), 95)

    def test_contour_limit_is_independent_of_returned_boxes(self):
        """即使检测器将候选全部过滤，也必须报告仍有未经检查的原始轮廓。"""
        self.shapes[:] = [(0, 0, 1, 1)] * 384
        self.assertFalse(self.reader.scan(b"\xff\xd8")["limits"])
        self.shapes.append((0, 0, 1, 1))
        result = self.reader.scan(b"\xff\xd8")
        self.assertEqual(result, {"lines": [], "limits": ["contours"], "unread": []})


def reading(area, entries=(), limits=(), unread=()):
    """将测试用物理框转换为本页归一化坐标。"""
    def relative(box):
        l, t, r, b = area
        return tuple(round((x-a)*1000/w) for x, a, w in zip(box, (l,t,l,t), (r-l,b-t,r-l,b-t)))

    return gpu_ocr.Reading(tuple(gpu_ocr.Line(text, relative(box), score) for text, box, score in entries),
                           limits, tuple(map(relative, unread)))


class LocalCoverage(TestCase):
    """在同一原图内提供有界补读，保留跨区重名，区分无结果与空白页。"""

    def setUp(self):
        """本地识字替身只读经过授权的输入图区域。"""
        self.region = (100, 100, 1100, 1100)
        self.image = Image.new("RGB", (1200, 1200), "#242424")
        self.grant = Mock()
        self.grant.wait.return_value = False
        self.enterContext(patch.object(gpu_ocr, "available", return_value=True))
        self.worker = self.enterContext(patch.object(gpu_ocr, "Worker")).return_value
        self.worker.failed = False
        self.worker.wait_closed.return_value = True
        self.name = ("亮部", (240, 588, 330, 611), .98)
        self.target = Target("layer", "goal", (195, 590, 214, 610))

    def test_complete_children_keep_both_names(self):
        """中心行在交叠页被重复看见，底部另一行同名必须保留。"""
        def page(frame):
            self.assertEqual((frame.title, frame.snapshot, frame.text), ("", None, ""))
            if frame.version == 1:
                return reading(frame.rect, [self.name], ("boxes",))
            if frame.version == 2:
                return reading(frame.rect, [self.name])
            later = ("亮部", (240, 808, 330, 830), .92)
            return reading(frame.rect, [self.name, later])

        self.worker.reading.side_effect = page
        labels = visual_labels._read(self.image, self.region, self.grant)
        self.assertEqual([line[0] for line in labels], ["亮部", "亮部"])
        self.assertFalse(labels.unread)
        self.assertGreater(labels[1][1][1] - labels[0][1][1], 200)
        calls = [call.args[0] for call in self.worker.submit.call_args_list]
        self.assertEqual([f.version for f in calls], [1, 2, 3])
        self.assertEqual([f.rect for f in calls], [self.region, (100,100,1100,648), (100,552,1100,1100)])
        self.worker.close.assert_called_once()
        self.worker.wait_closed.assert_called_once()

    def test_limits_cannot_be_explained_away(self):
        """容量始终不足、旧版未知和重叠页文字冲突都不允许只用第一份结果。"""
        for limits in (("legacy",), ("contours",), ("geometry",)):
            scan = Mock(return_value=gpu_ocr.Reading((), limits))
            with self.subTest(limits=limits), self.assertRaises(DesktopError):
                coverage.collect(self.region, scan)
            self.assertLessEqual(scan.call_count, 15)
        conflict = Mock(side_effect=[reading(self.region, limits=("contours",)),
                                     reading((100,100,1100,648), [self.name]),
                                     reading((100,552,1100,1100), [("阴影", self.name[1], .91)])])
        with self.assertRaisesRegex(DesktopError, "不一致"):
            coverage.collect(self.region, conflict)

    def test_truncated_parent_alone_cannot_prove_unique(self):
        """完整子页和补读都没有复现父页的目标，保留未决提示且禁止整列放行。"""
        scan = Mock(side_effect=[reading(self.region, [self.name], ("contours",)),
                                 gpu_ocr.Reading(()), gpu_ocr.Reading(()), gpu_ocr.Reading(())])
        labels = coverage.collect(self.region, scan)
        self.assertEqual(labels.unread, (self.name[1],))
        with self.assertRaises(DesktopError):
            visual_labels.require_coverage(labels, self.target)

    def test_same_column_unread_is_rechecked_and_preserved(self):
        """低分信息只触发授权图内的局部重读，仍看不清时禁止宣称唯一。"""
        low = (240, 825, 330, 845)
        candidate = reading(self.region, [self.name], unread=[low])
        self.worker.reading.side_effect = [candidate, gpu_ocr.Reading(())]
        labels = visual_labels._read(self.image, self.region, self.grant)
        self.assertEqual(self.worker.submit.call_args.args[0].rect, (220,805,350,865))
        self.assertEqual(labels.unread, (low,))
        with self.assertRaises(DesktopError):
            visual_labels.require_coverage(labels, self.target)

        def retry(area, scale):
            return candidate if scale == 1 else reading(area, [("亮部", low, .91)])
        confirmed = coverage.collect(self.region, retry)
        self.assertEqual([line[0] for line in confirmed], ["亮部", "亮部"])
        self.assertFalse(confirmed.unread)

    def test_weak_transcription_cannot_hide_a_second_match(self):
        """识字进程已返回文字并不等于高置信。整列同名与别列相似字框均需复查。"""
        for score, box in ((.70, (240, 825, 276, 845)), (.89, (715, 825, 805, 845))):
            with self.subTest(score=score, box=box):
                weak = ("亮郁", box, score)
                first = reading(self.region, [self.name, weak])
                scan = Mock(side_effect=[first, gpu_ocr.Reading(())])
                labels = coverage.collect(self.region, scan)
                self.assertEqual(scan.call_count, 2)
                self.assertEqual(scan.call_args.args[1], 2)
                self.assertIn(weak, labels)
                self.assertEqual(labels.unread, (box,))
                with self.assertRaises(DesktopError):
                    visual_labels.require_coverage(labels, self.target)
                for source in ([self.name, weak], coverage.Labels([self.name, weak], [], self.region)):
                    with self.assertRaises(DesktopError):
                        visual_labels.require_coverage(source, self.target)

    def test_weak_transcription_must_agree_with_the_reread(self):
        """同框补读取到不同名称不得覆盖旧证据。确认一致才可排除不同名的邻行。"""
        box = (240, 825, 330, 845)
        weak = ("亮郁", box, .84)
        first = reading(self.region, [self.name, weak])

        def scan(area, scale):
            return first if scale == 1 else reading(area, [(spelling, box, score)])

        for spelling, score in (("亮部", .98), ("亮郁", .89)):
            with self.subTest(spelling=spelling, score=score), self.assertRaises(DesktopError):
                visual_labels.require_coverage(coverage.collect(self.region, scan), self.target)
        spelling, score = "亮郁", .90
        result = coverage.collect(self.region, scan)
        self.assertIn(weak, result)
        self.assertFalse(result.unread)
        visual_labels.require_coverage(result, self.target)

    def test_weak_label_retries_are_bounded_and_unrelated_noise_is_local(self):
        """补读预算用完后保留未决框。无关的低分噪声不阻止其它区域操作。"""
        noise = [("·", (710, y, 725, y+15), .73) for y in range(100, 300, 40)]
        strong = ("阴影", (240, 825, 330, 845), .90)
        first = reading(self.region, [self.name, strong, *noise])
        scan = Mock(side_effect=[first] + [gpu_ocr.Reading(())]*3)
        labels = coverage.collect(self.region, scan)
        self.assertEqual(scan.call_count, 4)
        self.assertEqual(labels.unread, tuple(row[1] for row in noise))
        visual_labels.require_coverage(labels, self.target)

    def test_unrelated_noise_and_weak_target(self):
        """远处噪声与目标无关，目标或同排状态模糊则必须停止。"""
        for box, allowed in (((710, 220, 725, 239), True), ((200, 591, 213, 608), False),
                             ((258, 710, 335, 725), False), ((285, 589, 325, 612), False)):
            labels = coverage.Labels([self.name], [box], self.region)
            if allowed:
                visual_labels.require_coverage(labels, self.target)
            else:
                with self.subTest(box=box), self.assertRaises(DesktopError):
                    visual_labels.require_coverage(labels, self.target)
        with self.assertRaises(DesktopError):
            visual_labels.require_coverage(coverage.Labels([], [(240, 820, 330, 846)], self.region), self.target)

    def test_takeover_before_subdivision_releases_worker(self):
        """接管后禁止再排队下一页。"""
        def taking(frame):
            self.grant.check.side_effect = Takeover("接管")
            return gpu_ocr.Reading((), ("contours",))

        self.worker.reading.side_effect = taking
        with self.assertRaises(Takeover):
            visual_labels._read(self.image, self.region, self.grant)
        self.worker.submit.assert_called_once()
        self.worker.close.assert_called_once()
        self.worker.wait_closed.assert_called_once()
