"""陌生软件的纯像素样例。通过日常入口驱动，模拟界面只接受本机解析出的实际位置。"""

from dataclasses import replace
import json
from threading import Event
from time import monotonic
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import ANY, Mock, patch

from PIL import Image, ImageDraw

from nowtime.adapters.apps import exploration
from nowtime.adapters.vision import visual_regions as regions
from nowtime.adapters.windows import visual_surface as surface
from nowtime.application.actions import daily, online, visual_goal
from nowtime.application.actions.execution import ActionFence
from nowtime.application.modes import standard
from nowtime.application.session import Session, Options
from nowtime.core.observation import Activity, Frame, Snapshot, Source, DesktopError, Takeover


_PROPOSAL = surface.VisualSurface.proposal
_LABEL_CHECK = surface.visual_labels.check


def candidate(role, box, key="goal", **extra):
    """合成模型只看到图片，不能调用测试检查器。"""
    return {"candidates": [dict(role=role, box=box, key=key, **extra)]}


def choose(role, state, key="goal", index=1):
    """独立复核只可选已提出的目标。"""
    return dict(choose=index, role=role, key=key, state=state, unique=True, safe=True)


def effect(state):
    """替身报告实际前后读数，不接收期望值。"""
    before = {"selected":"inactive","hidden":"visible","opened":"closed","down":"scrollable",
              "connected":"free","checked":"unchecked","unchecked":"checked"}
    return dict(before=before[state], after=state, same_target=True, others_intact=True)


def intent(kind, target, result="selected", *, other="", navigate=False, constraints=()):
    """仅为合成输入生成受控语义输出。"""
    return dict(kind=kind, target=target, result=result, other=other,
                navigation=navigate, constraints=[dict(clause=c, scope="no_activation" if kind=="find" else "others", objects=[]) for c in constraints])


def interpretation(words):
    """本组原始回归样例使用独立的定稿解释，未列出的原话不匹配任何执行协议。"""
    return {
        **{s:intent("tool", "裁切") for s in ("选中裁切工具","帮我选中裁切工具","再次选中裁切工具","点击裁切工具")},
        "选中画笔工具":intent("tool","画笔"),
        "找到裁切图标":intent("find","裁切图标","located"),
        "找到导出入口，先别导出":intent("find","导出入口","located",navigate=True,constraints=["先别导出"]),
        "找到编号工具":intent("find","编号工具","located",navigate=True),
        "隐藏草稿层":intent("layer","草稿","hidden"),
        "隐藏草稿一图层":intent("layer","草稿一","hidden"),
        "把颜色输出连接到基础色输入":intent("connect","颜色输出","connected",other="基础色输入"),
        "为什么刚才的红线不见了？":{"mode":"read"},
        "找到上次那个工具":{"mode":"previous"},
    }.get(words)


def highlight(draw, left=20):
    """选中底板变化，图标本身仍然可见。"""
    draw.rectangle((left-6, 96, left+34, 134), fill="#5676aa")
    draw.line([(left+3,103), (left+3,124), (left+25,124)], "white", 3)
    draw.line([(left+1,107), (left+21,107), (left+21,127)], "white", 3)


def scene(selected=False):
    """建立含无文字工具栏、菜单、图层控制和两个节点的合成客户区。"""
    image = Image.new("RGB", (1000, 1000), "#202020")
    paint = ImageDraw.Draw(image)
    if selected:
        paint.rectangle((14, 96, 54, 134), fill="#5676aa")
    for x, y in ((20,20), (20,100), (840,600)):
        paint.line([(x+3,y+3), (x+3,y+24), (x+25,y+24)], "white", 3)
        paint.line([(x+1,y+7), (x+21,y+7), (x+21,y+27)], "white", 3)
    for x in (308,708):
        paint.ellipse((x-5, 493, x+5, 503), fill="orange")
    paint.text((220,21), "View", fill="white")
    paint.text((894,607), "Draft", fill="white")
    return image


class Rules(TestCase):
    """定稿范围、局部坐标、纯像素判据及反例。"""

    def test_reselect_named_tool(self):
        """重复选工具必须重新点名。旧坐标、指代、组合请求不能被当成单项授权。"""
        for words, name, category in (
                ("再次选中裁切工具", "裁切", "crop"), ("请帮我再选中裁剪图标。", "裁剪", "crop"),
                ("重新选择右侧工具栏的矩形工具", "矩形", "rectangle"),
                ("再次找到并选中笔刷工具", "笔刷", "brush")):
            with self.subTest(words=words):
                goal = visual_goal.decode(intent("tool", name), words)
                self.assertEqual(goal, visual_goal.Goal("tool", name, "selected"))
                self.assertEqual(goal.category, category)
        for words in ("再次选中它", "再选中上次那个工具", "再次按上次位置选中裁切工具", "不要再次选中裁切工具",
                      "如果需要再次选中裁切工具", "是否再次选中裁切工具", "再次选中裁切工具吗",
                      "再次选中裁切工具并将草稿图层隐藏", "找到裁切工具再选中画笔工具",
                      "先找到图层面板再次选中裁切工具", "找到裁切工具并点击它"):
            with self.subTest(words=words), self.assertRaises(ValueError):
                visual_goal.decode(intent("tool", "裁切" if "裁切" in words else "上次那个工具"), words)

    def test_tool_lookup_shares_category_only(self):
        """同一工具的别名可查询同一类别，查找目标与权限仍按当轮原话保留。"""
        for name in ("裁剪图标", "裁切工具", "剪裁"):
            lookup = visual_goal.decode(intent("find", name, "located"), "找到" + name)
            self.assertEqual(lookup, visual_goal.Goal("find", name, "located"))
            self.assertEqual(lookup.category, "crop")
        self.assertEqual(visual_goal.decode(intent("find","自定义裁切图标","located"), "找到自定义裁切图标").category, "find")

    def test_intent_and_negatives(self):
        """找入口不激活，疑问、复合风险与否定不增加许可。"""
        for words, kind, goal in (
                ("找到并选中裁切工具", "tool", "裁切"), ("请找到导出入口，先别导出", "find", "导出入口"),
                ("把草稿那一层藏起来，别动其他层", "layer", "草稿"), ("打开图层面板", "panel", "图层"),
                ("将左边的颜色输出连接到右边的基础色输入", "connect", "左边的颜色输出")):
            with self.subTest(words=words):
                raw = intent(kind, goal, "hidden" if kind=="layer" else visual_goal.RESULTS[kind][0],
                             other="右边的基础色输入" if kind=="connect" else "",
                             constraints=["别动其他层"] if "别动其他层" in words else [])
                parsed = visual_goal.decode(raw, words)
                self.assertEqual((parsed.kind, parsed.target), (kind, goal))
        for words in ("请勿选中橡皮工具", "怎么选中裁切工具", "点击下载", "别隐藏图层", "能否帮我打开图层面板",
                      "删除草稿层", "隐藏草稿图层再把文件保存", "选中画笔工具？", "找到导出按钮并点击删除"):
            with self.subTest(words=words), self.assertRaises(ValueError):
                visual_goal.decode(intent("tool", "裁切" if "裁切" in words else "上次那个工具"), words)

    def test_permissions(self):
        """无画面、跟随、多窗、只读、没有单独授权的经验均拒绝。"""
        src = Source(9, "样本", 8)
        opts = Options(src, operate=True, autonomous=True, progressive=True, visual_explore=True)
        for attrs in (dict(visual_explore=False, visual_memory=True), dict(operate=False),
                      dict(progressive=False), dict(source=replace(src, vision=False)),
                      dict(source=replace(src, follow=True)), dict(source=replace(src, peers=(Source(7,"乙",7),)))):
            with self.assertRaises(ValueError):
                replace(opts, **attrs)

    def test_crop_and_ink(self):
        """高分辨率细节须按当前裁切映射，禁止越界、退化、空白和多个对象。"""
        self.assertEqual(regions.mapped((200,600,800,1000), [250,0,750,1000]), (350,600,650,1000))
        im = scene()
        for invalid in ([-1,0,5,50], [True,0,40,40], [300,200,200,300], [2,5,2,60],
                        [100,100,130,130], [20,20,50,130]):
            with self.assertRaises(ValueError):
                regions.locate(im, (0,0,*im.size), invalid, "tool")

    def test_connection(self):
        """只点亮两个端口不算连线。"""
        a = scene()
        b = a.copy()
        draw = ImageDraw.Draw(b)
        target = regions.Target("connect", "goal", (302,492,314,504), (702,492,714,504))
        draw.line((308,498,339,498), fill="white", width=2)
        draw.line((688,498,708,498), fill="white", width=2)
        self.assertFalse(target.changed(a, b))
        draw.line((339,498,688,498), fill="white", width=2)
        self.assertTrue(target.changed(a, b))


    def test_layer_names(self):
        """图层的实际名字不能被量词规则截短。"""
        for words, target in (("隐藏名为草稿一图层", "草稿一"), ("显示出草稿图层", "草稿"),
                              ("隐藏名为“草稿一个”的图层", "草稿一个"), ("显示草稿个图层", "草稿个")):
            self.assertEqual(visual_goal.decode(intent("layer",target,"hidden" if "隐藏" in words else "visible"), words).target, target)
        for words,name in (("隐藏第一个图层","第一个"),("隐藏图层",""),("隐藏那一层","那一层"),
                           ("如果需要将颜色输出连接到基础色输入","颜色"),("隐藏「雾一」图层","雾")):
            with self.subTest(words=words), self.assertRaises(ValueError):
                visual_goal.decode(intent("layer",name,"hidden"), words)
        previous = visual_goal.Goal("tool","裁切","selected")
        self.assertEqual(visual_goal.decode({"mode":"previous"}, "找到上次那个工具", previous),
                         visual_goal.Goal("find","裁切","located"))

    def test_intermediate_port(self):
        """按下前拒绝沿途可能误接的第三个端口。"""
        image = scene()
        target = regions.Target("connect","goal",(303,493,314,504),(703,493,714,504))
        regions.confirm_shape(image, target)
        for offset in range(6):
            image = scene()
            ImageDraw.Draw(image).ellipse((503+offset,493,513+offset,503), fill="orange")
            with self.assertRaises(ValueError):
                regions.confirm_shape(image, target)

    def test_delete_line_and_partial_labels(self):
        """已有线消失不能当成新连线，截断的菜单文字不能伪装成工具图标。"""
        old = scene()
        ImageDraw.Draw(old).line((308,498,708,498), "orange", 2)
        target = regions.Target("connect","goal",(303,493,314,504),(703,493,714,504))
        self.assertFalse(target.changed(old, scene()))
        with self.assertRaises(ValueError):
            regions.confirm_shape(old, target)
        im = Image.new("RGB", (1000,1000), "#202020")
        for y, text in ((15,"Export"), (41,"Delete"), (67,"Save")):
            ImageDraw.Draw(im).text((20,y), text, fill="white")
        with self.assertRaises(ValueError):
            box = regions.locate(im, (0,0,*im.size), [17,12,35,30], "tool")
            regions.confirm_shape(im, regions.Target("tool","goal",box))

    def test_occupied_input(self):
        """从上方或斜向连入的旧线也不能被替换，本机判据与语义复核分离。"""
        target = regions.Target("connect","goal",(303,493,314,504),(703,493,714,504))
        new = scene()
        ImageDraw.Draw(new).line((308,498,708,498), "orange", 2)
        for start in ((708,125),(920,280),(930,800),(708,850)):
            old = scene()
            ImageDraw.Draw(old).line((*start,708,498), "orange", 2)
            with self.assertRaises(ValueError):
                regions.confirm_shape(old, target)
            self.assertFalse(target.changed(old, new))

    def test_small_marker_and_remote_row(self):
        """小面积指示点和远处同列其它眼睛变化不能成为此图层操作成功的证据。"""
        old = scene()
        after = old.copy()
        ImageDraw.Draw(after).rectangle((850,610,856,616), fill="red")
        for role in ("layer", "tool"):
            self.assertFalse(regions.Target(role, "goal",(840,600,870,630)).changed(old,after))
        for y in (600,670):
            ImageDraw.Draw(after).rectangle((840,y,870,y+30), fill="red")
        self.assertFalse(regions.Target("layer","goal",(840,600,870,630)).changed(old,after))


class DailyVisual(TestCase):
    """使用真实 session、权限、逐步调度、候选协议与动作回执。替换模型流及专窗设备。"""

    def setUp(self):
        """所有画面由本测试生成。无系统输入，禁止请求真实服务。"""
        self.pixels = scene()
        self.source = Source(9, "样本", 8)
        self.opts = Options(self.source, operate=True, autonomous=True, progressive=True, visual_explore=True,
                            visual_gestures=("click", "drag", "scroll"))
        self.provider = NS(vision=True)
        self.events = []
        self.post = lambda *args: self.events.append(args)
        self.stop, self.fence = Event(), ActionFence()
        self.snap = Snapshot(9, "样本", 8, (-40, 10, 960, 1010), (), "test", monotonic(), activity=Activity(True))
        self.frame = Frame(1, self.snap.created, True, "test", "", self.snap, self.snap.rect, autonomous=True)
        self.feed = Mock()
        self.feed.latest.return_value = self.frame
        self.feed.history.return_value = []
        self.session = Session(self.opts, Mock(), factory=lambda *_: self.feed)
        self.model = self.enterContext(patch.object(online.turns.providers, "stream"))
        self.inputs = self.enterContext(patch.object(surface.visual_input, "perform", side_effect=self.perform))
        self.enterContext(patch.object(surface.visual_input, "read", side_effect=lambda *_: self.pixels.copy()))
        self.enterContext(patch.object(surface.window_tree, "process", return_value=(73, "Draw")))
        self.enterContext(patch.object(surface.foreground, "foreground_root", return_value=9))
        self.store = self.enterContext(patch.object(surface.Experience, "for_window")).return_value
        self.store.paths.return_value = [("view", "top", "crop", "left")]
        self.enterContext(patch.object(exploration.foreground, "_target", return_value=(8, "样本")))
        self.enterContext(patch.object(exploration.session, "find", return_value=None))
        self.enterContext(patch.object(exploration.explorer, "explorer", return_value=False))
        self.enterContext(patch.object(exploration.win32gui, "GetClassName", return_value="Draw"))
        self.suggestion = self.enterContext(patch.object(surface.VisualSurface, "proposal", return_value=None))
        self.labels = self.enterContext(patch.object(surface.visual_labels, "check"))
        self.mutate = None

    def perform(self, snap, grant, image, kind, box, end, *, purpose=None):
        """模拟控件独立按实际点位响应。"""
        grant.before_write()
        self.mutate(ImageDraw.Draw(self.pixels), kind, regions.center(box), end)
        return self.pixels.copy()

    def run_task(self, words, replies, *, semantic=None):
        """经正式入口发送原话。每次模型调用只能消耗一项受控回复。"""
        self.session.begin(words)
        first = interpretation(words)
        if semantic is None:
            semantic = ([first] * (2 if first.get("kind") and (first["kind"] != "find" or first["navigation"]) else 1)
                        if first else [])
        stream = iter([*semantic, *replies])

        def model(provider, messages, stop):
            """记录消息结构，仅合成新画面。"""
            answer = next(stream)
            if callable(answer):
                answer = answer()
            return [json.dumps(answer) if not isinstance(answer, str) else answer]

        self.model.side_effect = model
        c = NS(session=self.session, cfg=NS(provider=self.provider), deep=None, action_fence=self.fence,
               question=words, steps=[], work=lambda f: f(self.stop, self.post))
        standard.LiveLink.request(NS(owner=c, current=self.session))

    def test_paged_and_blind(self):
        """第二页有真实候选，末次回读不能见到原话、期望值、经验或指定动作。"""
        from nowtime.adapters.vision.tool_grid import IconPage

        pages = [IconPage((box,),box,i,2) for i,box in enumerate(((20,20,50,50),(20,100,50,130)), 1)]
        self.mutate = lambda draw, *_: highlight(draw)
        with patch.object(regions, "icon_pages", return_value=pages):
            self.run_task("选中裁切工具", [{"icon":0}, {"icon":1}, choose("tool","inactive"), {"name":"裁切"}, effect("selected")])
        self.inputs.assert_called_once()
        check = json.loads(self.model.call_args_list[-1].args[1][1]["content"][0]["text"])
        self.assertEqual(check, {"观察类别":"tool", "对象":"裁切", "另一端":""})

    def test_duplicate_paged(self):
        """第二页又有目标时不采用第一页的唯一结论。"""
        from nowtime.adapters.vision.tool_grid import IconPage

        pages = [IconPage((box,),box,i,2) for i,box in enumerate(((20,20,50,50),(20,100,50,130)), 1)]
        with patch.object(regions, "icon_pages", return_value=pages), self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [{"icon":1}, {"icon":1}])
        self.inputs.assert_not_called()

    def test_partial_after_zoom(self):
        """过载后切回总览不能抹掉缺页信息，仍然不能点击。"""
        with patch.object(regions, "icon_pages", side_effect=ValueError), self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [{"look":[0,0,500,500]}, {"overview":True},
                          candidate("tool",[20,100,50,130]), choose("tool","inactive")])
        self.inputs.assert_not_called()

    def test_multiple_views(self):
        """补看次数由新视野决定，第三次仍可回投原图。"""
        self.mutate = lambda draw, *_: highlight(draw)
        self.run_task("选中裁切工具", [{"look":[0,0,800,800]}, {"look":[0,0,500,500]}, {"look":[0,0,500,500]},
                      candidate("tool",[100,500,250,650]), choose("tool","inactive"), effect("selected")])
        self.inputs.assert_called_once()

    def test_visual_checkbox(self):
        """从未出现的复选行经原图、实际开关读数和无提示核验三者确认。"""
        from tests.vision.test_visual_rows import scene as switches

        self.pixels, lines, boxes = switches(switch=True, selected=None)
        updated, _, _ = switches(switch=True, selected=None, checked=(2,))
        self.mutate = lambda *_: self.pixels.paste(updated)
        self.labels.side_effect = _LABEL_CHECK
        with (patch.object(surface.VisualSurface, "proposal", _PROPOSAL),
              patch.object(surface.visual_labels.gpu_ocr, "available", return_value=True),
              patch.object(surface.visual_labels.visual_text, "read", return_value=lines)):
            self.run_task("让 Tide 处于打钩状态", [{"accept":True}, choose("toggle","unchecked"), effect("checked")],
                          semantic=[intent("toggle","Tide","checked")]*2)
        self.assertEqual(self.inputs.call_args.args[4], boxes[2])
        self.assertEqual(self.events[-1][0], "result")

    def test_zoom_tool_and_history(self):
        """从原图裁切重新定位。经历通道和终态复核后才写入经验。"""
        self.session.options = replace(self.opts, visual_memory=True)

        def clicked(draw, kind, point, end):
            self.assertEqual(kind, "click")
            self.assertTrue(20 < point[0] < 50 and 100 < point[1] < 130)
            highlight(draw)

        self.mutate = clicked
        self.run_task("帮我选中裁切工具", [
            {"look":[0,0,200,200]}, candidate("tool",[100,500,250,650]),
            choose("tool","inactive"), effect("selected")])
        self.assertEqual(self.events[-1][0], "result")
        self.store.remember.assert_called_once_with("crop", ["crop","top_left"], active=ANY)
        self.assertEqual(self.inputs.call_count, 1)
        self.assertEqual(self.fence.last.effect, "已满足")
        self.assertEqual(self.model.call_count, 6)
        first = self.model.call_args_list[2].args[1][1]["content"]
        self.assertIn("view", first[0]["text"])
        self.assertTrue(first[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("样本", first[0]["text"])

    def test_reselect_after_layout_change(self):
        """左上方的经验仅给出线索，实际提交和新记录均须来自右上方的现有工具栏。"""
        self.session.options = replace(self.opts, visual_memory=True)
        self.store.paths.return_value = [("crop", "top_left")]
        self.pixels.paste(self.pixels.crop((0, 0, 70, 150)), (900, 0))
        ImageDraw.Draw(self.pixels).rectangle((0, 0, 70, 150), fill="#202020")

        def clicked(draw, kind, point, end):
            self.assertEqual(kind, "click")
            self.assertTrue(920 < point[0] < 950 and 100 < point[1] < 130)
            highlight(draw, 920)

        self.mutate = clicked
        self.run_task("再次选中裁切工具", [
            candidate("tool", [920, 100, 950, 130]), choose("tool", "inactive"), effect("selected")])
        self.store.paths.assert_called_once_with("crop")
        first = json.loads(self.model.call_args_list[2].args[1][1]["content"][0]["text"])
        self.assertEqual(first["经验"], [["crop", "top_left"]])
        self.assertEqual(self.inputs.call_count, 1)
        self.store.remember.assert_called_once_with("crop", ["crop", "top_right"], active=ANY)

    def test_find_tool_never_replays_selection(self):
        """查找工具图标时可以参考选择经验，不能因此点击或更新经验。"""
        self.session.options = replace(self.opts, visual_memory=True)
        self.store.paths.return_value = [("crop", "top_left")]
        self.run_task("找到裁切图标", [candidate("find", [20, 100, 50, 130]), choose("find", "located")])
        self.assertEqual(self.events[-1][0], "visual_result")
        self.store.paths.assert_called_once_with("crop")
        self.inputs.assert_not_called()
        self.store.remember.assert_not_called()

    def test_reselect_memory_disabled_or_already_selected(self):
        """关闭经验后再次点名工具，只在当前画面核对和操作，不能读取或保存历史。"""
        self.session.options = replace(self.opts, visual_memory=True)
        self.pixels = scene(selected=True)
        self.run_task("再次选中裁切工具", [candidate("tool", [20, 100, 50, 130]), choose("tool", "selected")])
        self.store.paths.assert_called_once_with("crop")
        self.assertIn("没有重复操作", self.events[-1][1])
        self.inputs.assert_not_called()
        self.store.remember.assert_not_called()

        self.session.options = self.opts
        self.pixels = scene()
        self.store.reset_mock()
        self.model.reset_mock()
        self.mutate = lambda draw, *_: highlight(draw)
        self.run_task("再次选中裁切工具", [
            candidate("tool", [20, 100, 50, 130]), choose("tool", "inactive"), effect("selected")])
        self.assertEqual(self.inputs.call_count, 1)
        self.store.paths.assert_not_called()
        self.store.remember.assert_not_called()
        first = json.loads(self.model.call_args_list[2].args[1][1]["content"][0]["text"])
        self.assertEqual(first["经验"], [])

    def test_explore_then_locate(self):
        """允许打开已核实的导航菜单，禁止为找功能触发最后的业务操作。"""
        def open_menu(draw, kind, point, end):
            self.assertTrue(210 <= point[0] <= 270)
            draw.rectangle((211,42,401,200), fill="#555555")
            draw.text((224,65), "Export", fill="white")
        self.mutate = open_menu
        self.run_task("找到导出入口，先别导出", [
            candidate("menu",[211,15,259,39],"view"), choose("menu","closed","view"), effect("opened"),
            candidate("find",[216,59,275,82]), choose("find","located")])
        self.assertEqual(self.inputs.call_count, 1)
        self.assertEqual(self.events[-1][0], "visual_result")
        self.store.remember.assert_not_called()

    def test_already_hidden(self):
        """已满足时零动作。"""
        self.run_task("隐藏草稿层", [candidate("layer",[840,600,870,630]), choose("layer","hidden")])
        self.inputs.assert_not_called()
        self.assertIn("没有重复操作", self.events[-1][1])

    def test_connect(self):
        """按两端的实际像素命中连线。"""
        def link(draw, kind, point, end):
            self.assertEqual(kind, "drag")
            draw.line([point, regions.center(end)], "orange", 3)
        self.mutate = link
        self.run_task("把颜色输出连接到基础色输入", [
            candidate("connect",[300,490,316,506],end=[700,490,716,506]),
            choose("connect","free"), effect("connected")])
        self.assertEqual(self.fence.last.effect, "已满足")
        self.assertEqual(len(self.model.call_args.args[1][1]["content"]), 7)

    def test_read_only(self):
        """操作模式中的明确提问也不能触发输入。"""
        self.run_task("为什么刚才的红线不见了？", ["当前图层可能隐藏。"])
        self.assertEqual(self.events[-1], ("result", "当前图层可能隐藏。"))
        self.inputs.assert_not_called()

    def test_unverified_write(self):
        """操作后只出现无关动画，记录未核实，禁止重试和经验写入。"""
        self.session.options = replace(self.opts, visual_memory=True)
        self.mutate = lambda draw, *_: draw.rectangle((300,100,400,160), fill="blue")
        with self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [candidate("tool",[20,100,50,130]), choose("tool","inactive")])
        self.assertEqual(self.inputs.call_count, 1)
        self.assertEqual(self.fence.last.effect, "待核对")
        self.store.remember.assert_not_called()
        self.feed.latest.return_value = replace(self.frame, created=self.fence.finished_at + .2)
        with self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [])
        self.assertEqual(self.inputs.call_count, 1)

    def test_takeover_and_return(self):
        """同窗口已发生接管又离开，未提交旧坐标。"""
        def late():
            snap = replace(self.snap, activity=Activity(True, entered=((9,monotonic()),)))
            self.feed.latest.return_value = replace(self.frame, snapshot=snap)
            return choose("tool","inactive")
        with self.assertRaises(Takeover):
            self.run_task("选中裁切工具", [candidate("tool",[20,100,50,130]), late])
        self.inputs.assert_not_called()

    def test_no_fallthrough(self):
        """无标点问题、否定和条件不应被桌面工具提案覆盖。"""
        for words in ("左上角这个工具是什么", "对比刚才哪根连线消失了", "请勿选中橡皮工具",
                      "不准把草稿图层隐藏", "无需把草稿图层隐藏", "如果需要将颜色输出连接到基础色输入",
                      "暂时不把颜色输出连接到基础色输入", "暂停把草稿图层隐藏",
                      "把它显示回来，别动旁边那层", "找裁切工具但别点", "隐藏第一个图层"):
            with self.subTest(words=words):
                self.events.clear()
                self.run_task(words, [{"type":"set_checked", "id":1, "checked":True}])
                self.assertNotIn("proposal", [kind for kind, _ in self.events])
        self.inputs.assert_not_called()

    def test_unsupported_channel(self):
        """没有该手势的授权时只标记，先前被识别成普通按钮也不能绕过。"""
        self.session.options = replace(self.opts, visual_gestures=("drag",))
        with patch.object(self.session, "resolve_local") as legacy:
            self.run_task("点击裁切工具", [candidate("tool",[20,100,50,130]), choose("tool","inactive")])
            legacy.assert_not_called()
        self.inputs.assert_not_called()
        self.assertIn("没有执行", self.events[-1][1][0])

    def test_takeover_persists(self):
        """跨轮持续让出，直到用户明确交还。"""
        self.feed.latest.return_value = replace(
            self.frame, snapshot=replace(self.snap, activity=Activity(True, occupied=((9, "用户"),))))
        with self.assertRaises(Takeover):
            self.run_task("选中画笔工具", [])
        self.feed.latest.return_value = self.frame
        with self.assertRaisesRegex(DesktopError, "让出"):
            self.run_task("选中画笔工具", [])
        self.session.collaboration.begin("交还操作")
        self.pixels = scene(selected=True)
        self.run_task("选中画笔工具", [candidate("tool",[20,100,50,130]), choose("tool","selected")])
        self.inputs.assert_not_called()

    def test_sparse_toolbar_wrong_shape(self):
        """三枚关闭叉号不足以生成编号图，模型自由框选也不能把叉号当成裁切。"""
        self.pixels = Image.new("RGB", (1000, 1000), "#202020")
        draw = ImageDraw.Draw(self.pixels)
        for y in (100, 136, 172):
            draw.line((33,y-7,47,y+7), "white", 2)
            draw.line((33,y+7,47,y-7), "white", 2)
        with self.assertRaisesRegex(DesktopError, "图标轮廓"):
            self.run_task("选中裁切工具", [candidate("tool",[24,120,57,152]), choose("tool","inactive")])
        self.inputs.assert_not_called()

    def test_sparse_toolbar_false_selection(self):
        """模型声称已选中时仍须校验实际高亮。"""
        with self.assertRaisesRegex(DesktopError, "选中标记"):
            self.run_task("再次选中裁切工具", [candidate("tool",[20,100,50,130]), choose("tool","selected")])
        self.inputs.assert_not_called()

    def test_dual_model_errors(self):
        """两个模型请求都把导出文字当工具，仍要被本机布局拦下。"""
        ImageDraw.Draw(self.pixels).text((225,607), "Export", fill="white")
        with self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [candidate("tool",[215,599,266,624]), choose("tool","inactive")])
        self.inputs.assert_not_called()

    def test_reference_and_clear(self):
        """缺少已核实的上轮对象时询问，清理口令不调用模型。"""
        with self.assertRaisesRegex(DesktopError, "上轮目标"):
            self.run_task("找到上次那个工具", [])
        with patch.object(daily, "resolve") as registry:
            registry.return_value.return_value = True
            self.run_task("请清除当前软件的探索经验！", [])
            registry.assert_called_once_with("clear_visual_experience")
            self.assertEqual(self.events[-1][0], "result")
        self.assertEqual(self.model.call_count, 1)  # 只有前一轮只读指代，清除不联系模型

    def test_no_write_on_ambiguous_link(self):
        """模型误判现有连线不能成为已达成的依据。"""
        with self.assertRaisesRegex(DesktopError, "未核实两个端口"):
            self.run_task("把颜色输出连接到基础色输入", [
                candidate("connect",[300,490,316,506],end=[700,490,716,506]),
                choose("connect","connected")])
        self.inputs.assert_not_called()
        self.store.remember.assert_not_called()

    def test_timeout_interrupts_stream(self):
        """序列中止时连同实际流式提供方查询到的取消状态一起改变。"""
        def response():
            grant = self.model.call_args.args[2]
            self.assertFalse(grant.is_set())
            grant.deadline = monotonic()-1
            self.assertTrue(grant.is_set())
            return candidate("tool",[20,100,50,130])

        with self.assertRaisesRegex(DesktopError, "超时"):
            self.run_task("选中画笔工具", [response])
        self.inputs.assert_not_called()

    def test_late_review_and_cleanup(self):
        """动作后审查失败保留未核实状态，清理像素和反向引用。"""
        self.session.options = replace(self.opts, visual_memory=True)
        captured = []
        self.mutate = lambda draw, *_: highlight(draw)
        original = surface.VisualSurface.close

        def close(port):
            original(port)
            captured.append(port)

        with patch.object(surface.VisualSurface, "close", close), self.assertRaises(DesktopError):
            self.run_task("选中裁切工具", [candidate("tool",[20,100,50,130]),
                                         choose("tool","inactive"), {"blocked":True}])
        self.assertIsNone(captured[0].image)
        self.assertIsNone(captured[0].grant)
        self.assertIsNone(captured[0].probe)
        self.store.remember.assert_not_called()
        self.assertEqual(self.fence.last.effect, "待核对")

    def test_budget_before_write(self):
        """两次识别正好耗尽预算时，不能再发出一个无法核验的动作。"""
        from nowtime.application.actions.visual import VisualWorkflow

        def verify():
            workflow = self.model.call_args.args[2].reserve_review.__self__
            self.assertIsInstance(workflow, VisualWorkflow)
            workflow.calls.extend([{}]*(workflow.guard.budget.allowance - workflow.guard.budget.intake - 2))
            return choose("tool", "inactive")

        with self.assertRaisesRegex(DesktopError, "观察上限"):
            self.run_task("选中裁切工具", [candidate("tool",[20,100,50,130]), verify])
        self.inputs.assert_not_called()

    def test_suggested_goal_still_needs_independent_confirmation(self):
        """本机提名不能授权自己，不认领伪编号或把寻找改成点击。"""
        self.suggestion.return_value = regions.Target("layer", "goal", (840,600,870,630))
        self.mutate = lambda draw, *_: draw.rectangle((841,602,868,628), fill="#202020")
        self.run_task("隐藏草稿一图层", [{"accept": True}, choose("layer", "visible"), effect("hidden")])
        self.assertEqual(self.events[-1][0], "result")
        self.inputs.assert_called_once()
        self.assertEqual(self.inputs.call_args.kwargs["purpose"], "layer")
        self.assertEqual(self.model.call_count, 5)

    def test_observation_only_is_not_clickable(self):
        """空心轮廓只可核实隐藏，复核误认为可见也不能反向切换。"""
        self.suggestion.return_value = regions.Target("layer", "goal", (840,600,870,630), observation_only=True)
        with self.assertRaisesRegex(DesktopError, "未确认图层已经隐藏"):
            self.run_task("隐藏草稿一图层", [{"accept": True}, choose("layer", "visible")])
        self.inputs.assert_not_called()

    def test_cannot_redirect_proposal(self):
        """即使提名来自本机，也不能偏离找入口的原始意图。"""
        self.suggestion.return_value = regions.Target("tool", "goal", (20,100,50,130))
        with self.assertRaises(DesktopError):
            self.run_task("找到导出入口，先别导出", [{"accept": True}])
        self.inputs.assert_not_called()
        self.assertEqual(self.model.call_count, 2)  # 拒绝越界提名，不发送图像
        self.assertTrue(all(type(call.args[1][1]["content"]) is str for call in self.model.call_args_list))

    def test_active_layer(self):
        """实际切换眼睛并核对邻行和复核时原话中的名称。"""
        self.mutate = lambda draw, *_: draw.rectangle((841,602,868,628), fill="#202020")
        self.run_task("隐藏草稿一图层", [candidate("layer",[840,600,870,630]), choose("layer","visible"),
                                         effect("hidden")])
        self.assertEqual(self.events[-1][0], "result")
        self.assertEqual(json.loads(self.model.call_args.args[1][1]["content"][0]["text"])["对象"], "草稿一")
        self.labels.assert_called_once()

    def test_two_scrolls(self):
        """真实内容按预期方向连续滚动两次，同一列表同一落点可重用，旧内容不可重放。"""
        def repaint(offset):
            draw = ImageDraw.Draw(self.pixels)
            draw.rectangle((300,300,520,560), fill="#202020")
            for n in range(6):
                draw.text((350,315+41*n), "Project " + str(n+offset), fill="white")
        repaint(0)

        def scroll(draw, kind, point, end):
            self.assertEqual(kind, "scroll_down")
            repaint(self.inputs.call_count)
        self.mutate = scroll
        self.run_task("找到编号工具", 2*[candidate("scroll_down",[300,300,520,560],"list"),
                                         choose("scroll_down","scrollable","list"), effect("down")]
                      + [candidate("find",[342,306,430,332]), choose("find","located")])
        self.assertEqual(self.inputs.call_count, 2)
        self.assertEqual(self.events[-1][0], "visual_result")

    def test_reject_changed_or_unsafe(self):
        """编号、状态、未知候选或用户目标不一致都不产生输入。"""
        for review in (dict(choose("tool","inactive"), safe=False), choose("tool","inactive",index=True),
                       choose("layer","hidden"), choose("tool","unknown"), {"blocked":True}):
            with self.subTest(review=review), self.assertRaises(DesktopError):
                self.run_task("选中裁切工具", [candidate("tool",[20,100,50,130]), review])
        self.inputs.assert_not_called()
