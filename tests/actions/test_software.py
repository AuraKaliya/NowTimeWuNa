"""独立软件的当前来源、接口证据和可见范围。"""

from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nowtime.adapters.windows import experience
from nowtime.application import coordination
from nowtime.application.session import Session, Options
from nowtime.application.skills import discovery, references
from nowtime.core.observation import Activity, Software
from tests.support.session_frames import SRC, frame


def canvas(number=1, **kwargs):
    """仅提供可读控件，没有软件插件。"""
    f = frame(number)
    software = Software("画纸", (2, 1), "a" * 64, (SRC.hwnd, SRC.pid, 33), True)
    snap = replace(f.snapshot, software=software, coverage="可见范围", activity=Activity(True))
    return replace(f, snapshot=replace(snap, **kwargs))


class Discovery(TestCase):
    def setUp(self):
        self.feed = Mock()
        self.s = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: self.feed)
        self.addCleanup(self.s.close)
        note = references.Reference("样例 SDK", "画纸", "2", steps="教程里写着 API")
        self.cfg = SimpleNamespace(skills=[], references=[asdict(note), asdict(replace(note, version="3"))])
        self.owner = Mock(session=self.s, cfg=self.cfg)

    def test_offline_clues_never_enable_a_command(self):
        self.feed.latest.return_value = f = canvas()
        report = coordination.local_answer(self.owner, "查看软件能力")
        for word in ("画纸", "2.1", "通用控件", "1 项", "资料 1 条", "API", "SDK", "仅供查阅"):
            self.assertIn(word, report)
        self.assertNotIn("a" * 64, report + str(f.snapshot) + f.snapshot.text)
        self.assertEqual(f.snapshot.capabilities, ())
        self.assertNotIn("SDK", self.s.collaboration.encode(f.snapshot))

    def test_missing_partial_unknown_and_busy(self):
        f = canvas(coverage="部分", activity=None)
        unknown = replace(f.snapshot.software, version=())
        report = discovery.profile(self.owner, replace(f.snapshot, software=unknown))
        for word in ("版本未知", "资料 0 条", "遗漏", "暂缓写入"):
            self.assertIn(word, report)
        self.assertIn("未核实", discovery.profile(self.owner, replace(f.snapshot, software=None)))

    def test_binding_only_for_fixed_programs(self):
        snap = canvas().snapshot
        with patch.object(experience, "_binding", return_value=None):
            self.assertIsNone(experience.identify(snap))
        for name, allowed in (("画纸", True), ("Blender", False)):
            with patch.object(experience, "_binding", return_value=((33, name), (2, 1), "b"*64)), \
                 patch("nowtime.adapters.apps.browser.controls.is_browser", return_value=False), \
                 patch("nowtime.adapters.apps.explorer.controls.explorer", return_value=False):
                self.assertEqual(experience.identify(snap).generic, allowed)
