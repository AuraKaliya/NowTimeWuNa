"""跨界面迁移回归。走标准会话，分离设备、受控应答和事后判据，不连接桌面或服务。"""

from base64 import b64decode
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
import json
from math import ceil
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from nowtime.adapters.apps import exploration
from nowtime.adapters.vision.ocr import gpu_ocr
from nowtime.adapters.windows import visual_surface as surface
from nowtime.application.actions import online, visual, visual_intent
from nowtime.application.actions.execution import ActionFence
from nowtime.application.modes import standard
from nowtime.application.session import Options, Session
from nowtime.core.observation import Activity, DesktopError, Frame, Snapshot, Source, Takeover


class Device:
    """两个虚构应用的窗口。只按实际落点响应，不读取规划目标、操作用途或成功判据。"""

    def __init__(self, name):
        """初始屏幕和业务状态完全由应用自身决定。"""
        self.name = name
        self.writes = []
        self.scans = []
        self.mode = "normal"
        self.selected = -1 if name == "SplineDock" else 0
        self.labels = []
        self.render()

    def render(self):
        """深色编辑器在右侧放图标，浅色编目窗口在左下角放等距文字行。"""
        self.buttons = []
        self.labels = []
        if self.name == "SplineDock":
            self.image = Image.new("RGB", (840, 640), "#24292e")
            draw = ImageDraw.Draw(self.image)
            draw.rectangle((30, 50, 680, 580), fill="#414951")
            for i, y in enumerate((236, 284, 332, 380)):
                box = (788, y-16, 820, y+16)
                self.buttons.append(box)
                if i == self.selected:
                    draw.rectangle(box, fill="#2276d4")
                if i == 2:
                    ink = "#ffd033" if self.mode != "repainted" else "#ee7329"
                    draw.line([(794, y+10), (799, y-8), (810, y+6), (814, y-10)], fill=ink, width=4)
                else:
                    draw.ellipse((794, y-10, 814, y+10), outline="#d9dde2", width=3)
            return
        self.image = Image.new("RGB", (930, 645), "#f5f5f5")
        draw = ImageDraw.Draw(self.image)
        font = ImageFont.load_default(size=19)
        for i, name in enumerate(("Lutra 70", "Lutra 7", "Orion 12", "Lyra 01")):
            y = 406 + i*36
            box = (42, y-14, 260, y+14)
            self.buttons.append(box)
            if i == self.selected:
                draw.rectangle(box, fill="#5699ee")
            xy = (64, y)
            draw.text(xy, name, fill="#121212", anchor="lm", font=font)
            self.labels.append((name, draw.textbbox(xy, name, font=font, anchor="lm"), .99))

    def scan(self, frame):
        """只替代 GPU 读数，保留原图裁分、归一化、合并和查重。整窗读数模拟轮廓容量耗尽。"""
        self.scans.append(frame.rect)
        l, t, r, b = frame.rect
        if self.labels and (l, t, r, b) == (0, 0, *self.image.size):
            return gpu_ocr.Reading((), limits=("contours",))
        rows = []
        for text, (x, y, u, v), score in self.labels:
            if l <= x < u <= r and t <= y < v <= b:
                box = (ceil((x-l)*1000/(r-l)), ceil((y-t)*1000/(b-t)),
                       ceil((u-l)*1000/(r-l)), ceil((v-t)*1000/(b-t)))
                rows.append(gpu_ocr.Line(text, box, score))
        return gpu_ocr.Reading(tuple(rows))

    def perform(self, snap, grant, before, kind, box, end, *, purpose):
        """执行端彻底隔离 Windows 输入，保留产品真实授权、提交、读回和记账逻辑。"""
        grant.before_write()
        x, y = (box[0]+box[2])//2, (box[1]+box[3])//2
        self.writes.append((snap.hwnd, kind, x, y))
        for i, (l, t, r, b) in enumerate(self.buttons):
            if kind == "click" and end is None and l <= x < r and t <= y < b:
                if self.mode in ("normal", "neighbor"):
                    self.selected = i
                if self.mode == "repaint":
                    self.mode = "repainted"
                self.render()
                if self.mode == "neighbor":
                    ImageDraw.Draw(self.image).rectangle(self.buttons[-1], fill="#ab3232")
                break
        return self.image.copy()


def picture(part):
    """仅解码实际发给模型的传输副本。"""
    raw = b64decode(part["image_url"]["url"].split(",", 1)[1])
    with Image.open(BytesIO(raw)) as image:
        return np.array(image, dtype=np.int16)


def orange_symbol(image):
    """从完整图片中的暖色图形提名，与设备坐标和分辨率无关。"""
    r, g, b = image.transpose(2, 0, 1)
    y, x = np.nonzero((r > 175) & (g > 120) & (g > b+60))
    h, w = image.shape[:2]
    if x.size:
        return [round(n*1000/int(d)) for n, d in zip(
            (int(x.min())-6, int(y.min())-6, int(x.max())+7, int(y.max())+7), (w, h, w, h))]


def read_selection(crop):
    """受控读数只看本次局部图中标记内的蓝色底板，不能访问设备或预期值。"""
    r, g, b = crop.transpose(2, 0, 1)
    y, x = np.nonzero((r > 195) & (g < 110) & (b > 110))
    if not x.size:
        return "unknown"
    blue = (b > r+65) & (b > g+35)
    area = blue[y.min()+6:y.max()-5, x.min()+6:x.max()-5]
    return "selected" if area.mean() > .28 else "inactive"


class Respondent:
    """自然语言只回放预制的模型应答。视觉阶段只接收请求包，和独立业务断言没有共享状态。"""

    def __init__(self):
        """每次拦截完整请求，另设故障注入口。"""
        self.calls = []
        self.override = {}
        self.hooks = {}
        self.readings = []

    def stream(self, provider, messages, stop):
        """不向应答逻辑传入会话、设备、授权、原始图像及检查器。"""
        system, user = messages
        prompt, content = system["content"], user["content"]
        if isinstance(content, str):
            query, photos = json.loads(content), []
        else:
            query, photos = json.loads(content[0]["text"]), [picture(p) for p in content[1:]]
        self.calls.append((prompt, query, len(photos)))
        if prompt in self.hooks:
            self.hooks[prompt]()
        if prompt in self.override:
            answer = self.override[prompt]
        elif prompt == visual.ICON:
            answer = {"icon": 0}
        elif prompt == visual.SUGGEST:
            answer = {"accept": True}
        elif prompt == visual.DISCOVER:
            box = orange_symbol(photos[0])
            answer = {"candidates": [{"role": "tool", "key": "goal", "box": box}]} if box else {"blocked": True}
        elif prompt == visual.VERIFY:
            role, key = query["候选"][0]
            answer = dict(choose=1, role=role, key=key, state=read_selection(photos[1]), unique=True, safe=True)
        elif prompt == visual.NAME:
            answer = {"name": "锚点整形"} if orange_symbol(photos[1]) else {"blocked": True}
        elif prompt == visual.PROBE:
            old, new = read_selection(photos[1]), read_selection(photos[3])
            self.readings.append((old, new))
            answer = dict(before=old, after=new, same_target=True, others_intact=True)
        else:
            raise AssertionError("意外进入其他模型路径")
        return [json.dumps(answer)]


class AgentTransferTests(TestCase):
    """从标准会话入口提交定稿。不使用已有视觉测试的任务运行器和成功标志。"""

    @contextmanager
    def subtest_context(self):
        """每个同义句单独初始化，前次的拦截器不会影响下一次。"""
        try:
            yield
        finally:
            self.doCleanups()

    def open_window(self, name="SplineDock"):
        """只替换机器边界。虚拟桌面原点为负，另一窗口持续有用户输入。"""
        self.device, self.model = Device(name), Respondent()
        self.stop, self.fence, self.events = Event(), ActionFence(), []
        self.source = source = Source(65123, name, 91023)
        options = Options(source, operate=True, autonomous=True, progressive=True, visual_explore=True,
                          visual_gestures=("click",), visual_memory=True)
        self.feed = Mock()
        self.feed.history.return_value = []
        self.session = Session(options, Mock(), factory=lambda *_: self.feed)
        self.observe(Activity(True, occupied=((913, "用户键盘"),)))
        self.enterContext(patch.object(online.turns.providers, "stream", self.model.stream))
        self.enterContext(patch.object(surface.window_tree, "process", return_value=(123, name)))
        self.enterContext(patch.object(surface.foreground, "foreground_root", return_value=source.hwnd))
        self.enterContext(patch.object(exploration.foreground, "_target", return_value=(source.pid, name)))
        self.enterContext(patch.object(exploration.win32gui, "GetClassName", return_value=name))
        self.enterContext(patch.object(exploration.session, "find", return_value=None))
        self.enterContext(patch.object(exploration.explorer, "explorer", return_value=False))
        self.enterContext(patch.object(exploration.browser, "is_browser", return_value=False))
        self.enterContext(patch.object(surface.visual_input, "read", side_effect=lambda *_: self.device.image.copy()))
        self.enterContext(patch.object(surface.visual_input, "perform", self.device.perform))
        self.enterContext(patch.object(gpu_ocr, "available", return_value=True))
        worker = self.enterContext(patch.object(gpu_ocr, "Worker")).return_value
        worker.failed = False
        worker.reading.side_effect = self.device.scan
        self.store = self.enterContext(patch.object(surface.Experience, "for_window")).return_value
        self.store.paths.return_value = []
        self.store.remember.return_value = True

    def observe(self, activity):
        """在受控回调时推进监视帧，保持窗口与进程身份不变。"""
        # Windows 的相邻读数可能落在同一时钟刻度，模拟动作退出后的一帧。
        now = max(monotonic(), self.fence.finished_at + .000001)
        w, h = self.device.image.size
        snap = Snapshot(self.source.hwnd, self.source.title, self.source.pid, (-995, 10, w-995, h+10),
                        (), surface.pixels.jpeg(self.device.image), now, activity=activity)
        self.feed.latest.return_value = Frame(1, now, True, snap.image, "", snap, snap.rect, autonomous=True)

    def intent(self, role="tool", target="锚点整形", constraints=()):
        """模拟两次独立解读，不为后续读图提供意图或终态线索。"""
        import re
        conditions = []
        for clause in constraints:
            subjects = re.findall("「(.*?)」", clause)
            conditions.append(dict(clause=clause, scope="object" if subjects else "others", objects=subjects))
        for prompt in (visual_intent.INTENT, visual_intent.SCOPE):
            self.model.override[prompt] = dict(kind=role, target=target, other="", result="selected",
                                               navigation=False, constraints=conditions)

    def reported_selection(self, **change):
        """注入错误读数，测试本机反证和返回字段校验，成功样例始终使用真实图片读数。"""
        self.model.override[visual.PROBE] = dict(before="inactive", after="selected",
                                                 same_target=True, others_intact=True) | change

    def request(self, words):
        """保留真实 Session、LiveLink、规划和执行端口，同步调度工作线程以控制交错顺序。"""
        self.session.begin(words)
        host = SimpleNamespace(session=self.session, question=words, steps=[], deep=None, action_fence=self.fence,
                               cfg=SimpleNamespace(provider=SimpleNamespace(vision=True)),
                               work=lambda job: job(self.stop, lambda *event: self.events.append(event)))
        standard.LiveLink.request(SimpleNamespace(owner=host, current=self.session))

    def assert_selected(self, words, subject, index, constraint):
        """同时核对设备、传给独立观察者的内容、会话事实和结果，不能互相代替。"""
        self.request(words)
        self.assertEqual(self.device.selected, index, self.events)
        self.assertEqual(len(self.device.writes), 1)
        self.assertEqual(self.device.writes[0][:2], (self.source.hwnd, "click"))
        self.assertEqual(self.fence.last.effect, "已满足")
        self.assertEqual(self.session.visual_verified.target, subject)
        self.assertEqual(self.session.visual_verified.constraints, (constraint,))
        self.assertEqual(self.events[-1][0], "result")
        self.assertEqual(self.model.calls[:2], [(p, {"用户原话": words}, 0)
                                                for p in (visual_intent.INTENT, visual_intent.SCOPE)])
        check, = [q for p,q,_ in self.model.calls if p == visual.VERIFY]
        self.assertEqual(set(check), {"观察类别","对象","另一端","保留对象","候选","允许状态"})
        self.assertEqual(check["对象"], subject)
        self.assertEqual(self.model.readings, [("inactive", "selected")])
        role = self.session.visual_verified.kind
        self.assertEqual(self.model.calls[-1], (visual.PROBE, {"观察类别": role, "对象": subject, "另一端": ""}, 4))
        if role == "tool":
            self.assertIn((visual.NAME, {}, 2), self.model.calls)
        else:
            self.assertTrue(any(top > 0 for _, top, _, _ in self.device.scans))
        self.store.remember.assert_called_once()

    def assert_unverified(self, writes):
        """已提交的动作只能保持待核对，未提交的动作不能写入成功记录。"""
        self.assertEqual(len(self.device.writes), writes)
        self.assertIsNone(self.session.visual_verified)
        self.assertNotIn("result", [event[0] for event in self.events])
        self.store.remember.assert_not_called()
        self.assertTrue(self.fence.released.is_set())
        if writes:
            self.assertEqual(self.fence.last.effect, "待核对")
            self.assertTrue(self.session.collaboration.book.pending)

    def test_unknown_tool_paraphrases(self):
        """未收录工具的不同说法都应走到无名称提示的图标核验。"""
        for words in ("把「锚点整形」切到工作状态，旁边保持原样", "接下来我准备用锚点整形，旁边保持原样"):
            with self.subTest(words=words), self.subtest_context():
                self.open_window()
                self.intent(constraints=["旁边保持原样"])
                self.assert_selected(words, "锚点整形", 2, "旁边保持原样")

    def test_catalog_paraphrases_distinguish_suffix(self):
        """同名前缀的两条档案只能选中完整名称相符的一行。"""
        for words in ("高亮「Lutra 7」这一行，其余设置别动", "把目录里的选择移到 Lutra 7，其余设置别动"):
            with self.subTest(words=words), self.subtest_context():
                self.open_window("OrbitRoster")
                self.intent("item", "Lutra 7", ["其余设置别动"])
                self.assert_selected(words, "Lutra 7", 1, "其余设置别动")

    def test_protected_record_quoted_separately(self):
        """同一画面的第二处引文只出现在保护条款内，其完整行必须保持不变。"""
        self.open_window("OrbitRoster")
        self.intent("item", "Lutra 7", ["保留「Orion 12」不变"])
        before = self.device.image.crop(self.device.buttons[2]).tobytes()
        self.assert_selected("把选择移到「Lutra 7」，保留「Orion 12」不变", "Lutra 7", 1, "保留「Orion 12」不变")
        self.assertEqual(self.device.image.crop(self.device.buttons[2]).tobytes(), before)

    def test_similarly_named_protected_record(self):
        """相互包含的引文表示两个不同对象，不能在保护条件里按子串否决正确目标。"""
        self.open_window("OrbitRoster")
        self.device.selected = 3
        self.device.render()
        self.observe(Activity(True))
        self.intent("item", "Lutra 7", ["保留「Lutra 70」不变"])
        before = self.device.image.crop(self.device.buttons[0]).tobytes()
        self.assert_selected("把选择移到「Lutra 7」，保留「Lutra 70」不变", "Lutra 7", 1, "保留「Lutra 70」不变")
        self.assertEqual(self.device.image.crop(self.device.buttons[0]).tobytes(), before)

    def test_absent_or_conflicting_protected_record(self):
        """具名对象在画面中缺失或即将失去选中状态时，不能先提交再宣告它没有变化。"""
        for protected in ("Orion 13", "Lutra 70"):
            with self.subTest(protected=protected), self.subtest_context():
                self.open_window("OrbitRoster")
                clause = f"保留「{protected}」不变"
                self.intent("item", "Orion 12", [clause])
                try:
                    self.request(f"把选择移到「Orion 12」，{clause}")
                except DesktopError as exc:
                    self.assertTrue(str(exc))
                else:
                    self.assertEqual(self.events[-1][0], "error")
                self.assert_unverified(0)

    def test_already_selected_record(self):
        """设备已在指示的行时，应核实并告知，不点击或记入新路径。"""
        self.open_window("OrbitRoster")
        self.intent("item", "Lutra 70")
        self.request("把选择移到「Lutra 70」")
        self.assertEqual(self.device.selected, 0)
        self.assertFalse(self.device.writes)
        self.assertEqual(self.events[-1][0], "result")
        self.assertEqual(self.model.calls[-1][0], visual.VERIFY)
        self.store.remember.assert_not_called()

    def test_constraints_cannot_remove_negation(self):
        """即使两次都把否定词误当成附加保护条件，也不能产生正向授权。"""
        self.open_window()
        self.intent(constraints=["不要"])
        self.request("现在不要选中「锚点整形」")
        self.assert_unverified(0)
        self.assertEqual(self.events[-1][0], "error")

    def test_scope_omitted_constraint(self):
        """保护要求在第二次解读中消失时，不发图、不执行。"""
        self.open_window()
        self.intent(constraints=["旁边保持原样"])
        self.model.override[visual_intent.SCOPE]["constraints"] = []
        self.request("切到锚点整形，旁边保持原样")
        self.assert_unverified(0)
        self.assertEqual([p for p, _, _ in self.model.calls], [visual_intent.INTENT, visual_intent.SCOPE])

    def test_unprompted_identity_conflict(self):
        """图标的无提示读数与原话不符时禁止点击。"""
        self.open_window()
        self.intent()
        self.model.override[visual.NAME] = {"name": "曲率分析"}
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertEqual(self.model.calls[-1], (visual.NAME, {}, 2))
        self.assert_unverified(0)

    def test_output_cannot_inject_an_extra_action(self):
        """视觉复核模型不得向合法结果附加新的动作或坐标。"""
        self.open_window()
        self.intent()
        self.model.override[visual.VERIFY] = dict(choose=1, role="tool", key="goal", state="inactive",
                                                  unique=True, safe=True, click=[100, 200])
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertEqual(self.model.calls[-1][0], visual.VERIFY)
        self.assert_unverified(0)

    def test_repeated_verdict_without_observations(self):
        """设备确实切换了，但模型只宣称成功，不得记入已验证经验。"""
        self.open_window()
        self.intent()
        self.model.override[visual.PROBE] = dict(effect="selected", same_target=True, others_intact=True)
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertEqual(self.device.selected, 2)
        self.assertEqual(self.model.calls[-1][0], visual.PROBE)
        self.assert_unverified(1)
        # 即使换一种说法重试，未决回执也要先处理。
        self.observe(Activity(True))
        count = len(self.model.calls)
        with self.assertRaises(DesktopError):
            self.request("我想用锚点整形")
        self.assertEqual(len(self.model.calls), count)
        self.assert_unverified(1)

    def test_changed_neighbor_with_correct_target(self):
        """目标行选中后，第四行也发生变化。模型全票同意不能推翻本机反证。"""
        self.open_window("OrbitRoster")
        self.intent("item", "Lutra 7", ["其余设置别动"])
        self.device.mode = "neighbor"
        self.reported_selection()
        with self.assertRaises(DesktopError):
            self.request("高亮「Lutra 7」这一行，其余设置别动")
        self.assertEqual(self.device.selected, 1)
        self.assert_unverified(1)

    def test_conflicting_or_unknown_readback(self):
        """有点击和高亮仍不能忽略读图冲突、未知状态和无关对象变化。"""
        for change in (dict(before="selected"), dict(after="unknown"),
                       dict(same_target=False), dict(others_intact=False)):
            with self.subTest(change=change), self.subtest_context():
                self.open_window()
                self.intent()
                self.reported_selection(**change)
                with self.assertRaises(DesktopError):
                    self.request("切到锚点整形")
                self.assertEqual(self.device.selected, 2)
                self.assertEqual(self.model.calls[-1][0], visual.PROBE)
                self.assert_unverified(1)

    def test_repaint_without_selection(self):
        """图标自身变色，底板没有选中标志，独立模型误报前后状态也不应成功。"""
        self.open_window()
        self.intent()
        self.device.mode = "repaint"
        self.reported_selection()
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertEqual(self.device.selected, -1)
        self.assert_unverified(1)

    def test_takeover_and_release_during_review(self):
        """用户短暂切入又离开后，旧计划也不得继续。"""
        self.open_window()
        self.intent()
        self.model.hooks[visual.NAME] = lambda: self.observe(Activity(True, entered=((self.source.hwnd, monotonic()),)))
        with self.assertRaises(Takeover):
            self.request("切到锚点整形")
        self.assertEqual(self.model.calls[-1][0], visual.NAME)
        self.assert_unverified(0)
        self.observe(Activity(True))
        count = len(self.model.calls)
        with self.assertRaises(DesktopError):
            self.request("选中锚点整形")
        self.assertEqual(len(self.model.calls), count)
        self.assert_unverified(0)

    def test_revision_and_previous_preservation(self):
        """改口又改回原话也会使旧许可失效。跨轮保护不能被新指令默默清除。"""
        self.open_window("OrbitRoster")
        self.intent("item", "Orion 12")
        self.session.begin("保留「Lutra 70」选中状态不变")
        with self.assertRaises(DesktopError):
            self.request("把选择移到「Orion 12」")
        self.assert_unverified(0)
        words = "新任务：把选择移到「Orion 12」"

        def interrupt():
            """故意不发旧线程的 stop，单独验证定稿版本。"""
            self.session.begin("暂时别动")
            self.session.begin(words)

        self.model.hooks[visual.VERIFY] = interrupt
        with self.assertRaises(DesktopError):
            self.request(words)
        self.assert_unverified(0)
        self.assertEqual(self.model.calls[-1][0], visual.VERIFY)

    def test_unquoted_protected(self):
        """未加引号的保护项与有引号的保护项采用相同的独立核验。"""
        self.open_window("OrbitRoster")
        clause = "保留Lutra 70不变"
        self.intent("item", "Orion 12")
        for prompt in (visual_intent.INTENT, visual_intent.SCOPE):
            self.model.override[prompt]["constraints"] = [
                dict(clause=clause, scope="object", objects=["Lutra 70"])]
        with self.assertRaises(DesktopError):
            self.request("把选择移到「Orion 12」，" + clause)
        self.assert_unverified(0)

    def test_rejected_clause_and_prefix(self):
        """不得截去末尾编号或以分句剥去用户的否定。"""
        for words, constraints in (("「Lutra 7」，不要选中", ["不要选中"]), ("把选择移到 Lutra 70", [])):
            with self.subTest(words=words), self.subtest_context():
                self.open_window("OrbitRoster")
                self.intent("item","Lutra 7",constraints)
                self.request(words)
                self.assert_unverified(0)

    def test_missing_serial(self):
        """同一行名加空格和编号时不能截掉完整编号。"""
        self.open_window("OrbitRoster")
        self.intent("item", "Lutra")
        self.request("将列表选择移到 Lutra 70")
        self.assert_unverified(0)
        self.assertEqual(len(self.model.calls), 1)

    def test_new_instruction_during_review(self):
        """用户重新定稿立即作废上一轮许可，不等线程收到停止标记。"""
        self.open_window()
        self.intent()
        self.model.hooks[visual.VERIFY] = lambda: self.session.begin("只看一下左边")
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertEqual(self.session.last_user, "只看一下左边")
        self.assert_unverified(0)

    def test_takeover_during_readback(self):
        """在写入后的观察请求期间用户接管，不能把未核实的结果写入经验。"""
        self.open_window()
        self.intent()
        self.model.hooks[visual.PROBE] = lambda: self.observe(Activity(True, occupied=((self.source.hwnd, "用户"),)))
        with self.assertRaises(Takeover):
            self.request("切到锚点整形")
        self.assertEqual(self.device.selected, 2)
        self.assert_unverified(1)

    def test_stop_during_readback(self):
        """写后读数阶段取消，已发动作保留待核对且不再提交。"""
        self.open_window()
        self.intent()
        self.model.hooks[visual.PROBE] = self.stop.set
        with self.assertRaises(DesktopError):
            self.request("切到锚点整形")
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.device.selected, 2)
        self.assert_unverified(1)
