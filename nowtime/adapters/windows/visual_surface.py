"""固定窗口的视觉操作端口。将提议区域收敛到原图对象，动作编号只活到下一次取景。"""

from dataclasses import replace

from nowtime.adapters.vision import visual_labels, visual_regions as pixels
from nowtime.adapters.windows import canvas, foreground, visual_input, window_tree
from nowtime.application.actions import pointer
from nowtime.adapters.windows.experience import Experience
from nowtime.application.actions.visual_goal import AREAS, NAVIGATION, Goal
from nowtime.core.observation import DesktopError


class VisualSurface:
    """由授权端持有原图和未提交的候选。模型接触不到窗口身份和输入接口。"""

    def __init__(self, snap, goal, grant):
        """留存本轮专属证据，跨轮只允许读取明确选择的匿名步骤。"""
        self.snap, self.hwnd, self.goal, self.grant = snap, snap.hwnd, goal, grant
        self.owner = window_tree.process(snap.pid)
        if grant.session.visual_owner not in (None, self.owner):
            raise DesktopError("已授权的软件实例已改变，请重新选择。")
        grant.session.visual_owner = self.owner
        self.root = foreground.foreground_root(snap.hwnd)
        self.image = visual_input.read(snap, grant)
        self.store = (Experience.for_window(snap.hwnd, pid=snap.pid)
                      if grant.options.visual_memory else None)
        self.route = []
        self.seen = set()
        self.count = 0
        self.target = self.probe = None
        self.partial_icons = False
        self.protected = ()
        self.done = False
        self.refresh()

    def refresh(self):
        """每步回到完整视图，旧局部坐标和候选同时失效。"""
        self.view = (0, 0, *self.image.size)
        self.indexed = False
        self.candidates = []
        self.target = self.probe = None

    def validate(self, satisfied=None):
        """以新观察验证引用，不发布采集时钟或置信度到业务状态。"""
        self.grant.check(self.grant.frame)
        if (window_tree.process(self.snap.pid) != self.owner or foreground.foreground_root(self.hwnd) != self.root
                or not canvas._same(self.image, visual_input.read(self.snap, self.grant, satisfied))):
            raise DesktopError("观察期间窗口内容发生变化，已停止旧计划。请核对后重新发令。")

    def hints(self):
        """仅当用户主动选择时提供相同版本的已验证步骤。"""
        return self.store.paths(self.goal.category) if self.store else []

    def area(self, target):
        """只记九宫格方向，不保存坐标。"""
        x, y = pixels.center(target.box)
        return tuple(AREAS)[(3*y//self.image.height)*3 + 3*x//self.image.width]

    def points(self, target):
        """将本人选定的窗口映射到虚拟指针与本机预览。"""
        def point(box):
            """客户区坐标允许显示器原点为负。"""
            x, y = pixels.center(box)
            return pointer.position(self.snap, (self.snap.rect[0] + x, self.snap.rect[1] + y))

        return point(target.box), point(target.end or target.box)

    def marker_frame(self):
        """将标记绑定到与本机核验原图一致的监控帧，监控落后时不发布坐标。"""
        current = self.grant.session.feed.latest(max_age=1.5)
        self.grant.check(self.grant.frame)
        if not current or not current.detail or current.image != foreground._jpeg(self.image.copy()):
            return None
        if current.detail.jpeg:
            from io import BytesIO
            data = BytesIO()
            self.image.save(data, "JPEG", quality=90)
            if current.detail.jpeg != data.getvalue():
                return None
        return current

    def picture(self):
        """一次只发送一种坐标系，局部定位仍映射至原始画面。"""
        return pixels.jpeg(self.image, self.view)

    def full_view(self):
        """检查是否位于本帧总览，应用层不访问原始像素。"""
        return self.view == (0, 0, *self.image.size)

    def sheet(self, page):
        """按当前帧生成编号对照。"""
        return page.sheet(self.image)

    def evidence(self, target):
        """只向只读核对提供当前候选所需的受限证据。"""
        return target.evidence(self.image)

    def proposal(self):
        """从授权帧提名有文字和图形共同支持的对象。没有模型确认时没有动作。"""
        if self.goal.kind == "connect":
            from nowtime.adapters.vision import ports
            found = ports.pair(self.image)
            return pixels.Target("connect", "goal", *found) if found else None
        if not visual_labels.gpu_ocr.available():
            return None
        if self.goal.kind == "layer":
            from nowtime.adapters.vision import visual_layers, visual_switches
            eye = visual_layers.proposal(self.image, self.goal, self.grant)
            if eye:
                return eye
            # 另一类软件以行首复选框表示可见性。仍以显隐语义和原文核对，不接受其它列的开关。
            mark = visual_switches.proposal(self.image, self._visibility(), self.grant)
            return replace(mark, role="layer") if mark else None
        if self.goal.kind in ("item", "toggle"):
            from nowtime.adapters.vision import visual_items, visual_switches
            source = visual_items if self.goal.kind == "item" else visual_switches
            found = source.proposal(self.image, self.goal, self.grant)
            if found:
                return found
        if self.goal.kind == "find":
            from nowtime.adapters.vision import menu_view
            if menu_view.requested(self.goal):
                target = menu_view.proposal(self.image, self.goal, self.grant)
                if target and (target.role == "find" or self.goal.navigation):
                    return target
        if self.goal.kind in ("find", "item", "toggle") and self.goal.navigation:
            from nowtime.adapters.vision import list_view
            direction = {"scroll_up": "up", "scroll_down": "down"}.get(self.route[-2], "auto") if self.route else "auto"
            return list_view.proposal(self.image, self.goal, self.grant, direction=direction)
        return None

    def _visibility(self):
        """把可见性作为开关状态交叉检查，不修改原有显隐许可。"""
        return replace(self.goal, kind="toggle", result="checked" if self.goal.result == "visible" else "unchecked")

    def accepts(self, role, key):
        """导航权限和目标权限分开，不允许建议或补看改变操作范围。"""
        return (role == self.goal.kind and key == "goal"
                or self.goal.navigation and key in NAVIGATION.get(role, ()))

    def suggest(self):
        """候选归端口持有，外层只读其类型和当前帧证据。"""
        target = self.proposal()
        if not target:
            return None
        if not self.accepts(target.role, target.key):
            raise ValueError("提名不属于本次目标")
        self.candidates = [target]
        return [target.role, target.key], target.evidence(self.image)

    def pages(self):
        """候选覆盖率与单页容量分离。过载仍可观察局部，但不能用不完整的编号作唯一证据。"""
        if self.goal.kind != "tool":
            return ()
        try:
            return pixels.icon_pages(self.image, self.goal.category)
        except ValueError:
            self.partial_icons = True
            return ()

    def fingerprint(self):
        """仅在任务内比较导航结果，避免反复滚回同一现场。"""
        return self.image.resize((96, 96)).tobytes()

    def needs_identity(self, target):
        """对未见工具、外观不吻合或候选过载的情况，另取不带名称的语义证据。"""
        return (target.role == "tool" and (self.partial_icons or self.goal.category == "tool"
                or not pixels.compatible_icon(self.image, target.box, self.goal.category)))

    def identity_matches(self, name):
        """未经提示的独立识别要与用户点名一致。识别器有明确反证时不能据此放行。"""
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            return False
        return (name.strip().casefold() == self.goal.target.casefold()
                or self.goal.category != "tool" and Goal("tool", name, "selected").category == self.goal.category)

    def identify(self, choices, index):
        """编号转换为本帧候选，不能影响权限、动作类型或省略独立复核。"""
        box = pixels.icon_at(choices, index)
        target = pixels.Target("tool", "goal", box)
        self.candidates = [target]
        self.indexed = True
        photos = target.evidence(self.image)
        photos.append(pixels.jpeg(self.image, pixels.neighborhood(self.image.size, box, 38), scale=4))
        return photos

    def zoom(self, raw):
        """只读放大从同一原图裁切，不操作软件滚轮。"""
        view = pixels.mapped(self.view, raw)
        l, t, r, b = view
        left, top, right, bottom = self.view
        if (r-l)*(b-t) > .85*(right-left)*(bottom-top) or min(r-l, b-t) < 32:
            raise ValueError("局部区域无效")
        self.view = view

    def propose(self, items):
        """名称和类型由原话限定，最多三个候选。端口拖动必须同时可见。"""
        if not isinstance(items, list) or not 1 <= len(items) <= 3:
            raise ValueError("候选数无效")
        candidates = []
        for row in items:
            if (not isinstance(row, dict) or type(row.get("role")) != str or type(row.get("key")) != str):
                raise ValueError("需要明确候选类型")
            role, key = row["role"], row["key"]
            ports = role == "connect"
            if (set(row) != ({"role", "key", "box", "end"} if ports else {"role", "key", "box"})
                    or not self.accepts(role, key)):
                raise ValueError("候选不能增加目标或改变操作类型")
            shape = "port" if ports else "list" if role.startswith("scroll_") else role
            start = pixels.locate(self.image, self.view, row["box"], shape)
            end = pixels.locate(self.image, self.view, row["end"], shape) if ports else None
            if end and max(abs(a-b) for a,b in zip(pixels.center(start), pixels.center(end))) < 36:
                raise ValueError("端口太近")
            if any(pixels.center(start) == pixels.center(c.box) for c in candidates):
                raise ValueError("同一位置存在冲突候选")
            candidates.append(pixels.Target(role, key, start, end))
        if sum(1 + bool(c.end) for c in candidates) > 5:
            raise ValueError("需要缩小连线候选范围")
        self.candidates = candidates
        # 独立复查看原图与候选局部，不使用规划理由或屏幕中的指令。
        return [pixels.jpeg(self.image)] + [
            pic for target in candidates for pic in target.evidence(self.image, overview=False)]

    def select(self, index):
        """本次复核只可挑选候选编号。"""
        if type(index) != int or not 1 <= index <= len(self.candidates):
            raise ValueError("没有唯一候选")
        return self.candidates[index-1]

    def pointer_limit(self, target):
        """应用专属限制只影响对应手势，定位和读图仍然可用。"""
        from nowtime.adapters.apps.blender.input import pointer_limit
        if visual_input.workspace_input.channel(self.grant):
            return ""
        return pointer_limit(foreground.gui.GetClassName(self.root), target.kind)

    def confirm(self, target, state):
        """复查文字与布局。对象和权限只能来自本轮，识字结果不进入模型或记忆。"""
        if target.observation_only and state != "hidden":
            raise DesktopError("未确认图层已经隐藏，没有点击。")
        try:
            if target.role == "tool":
                if self.partial_icons:
                    raise ValueError("图标候选尚未看全，无法排除同名工具。请缩小窗口范围。")
                if pixels.unsafe_icon(self.image, target.box):
                    raise ValueError("图标轮廓与目标工具不一致，没有点击。")
                if pixels.highlighted(self.image, target.box) != (state == "selected"):
                    raise ValueError("选中标记与识别结果不一致，没有点击。")
            if not self.indexed or state != "selected":
                pixels.confirm_shape(self.image, target)
        except ValueError as exc:
            raise DesktopError(str(exc)) from exc
        self.check_state(target, state)
        if self.goal.protected:
            self.protected = visual_labels.protection(self.image, self.goal.protected, self.grant, target)
        self.validate()

    def check_state(self, target, state):
        """核实具名行、对应开关及其真实状态；同一条件也用于操作后回读。"""
        from nowtime.adapters.vision import visual_items, visual_switches
        goal = self.goal
        if target.role == "layer" and not target.observation_only and visual_switches.state(self.image, target.box):
            target = replace(target, role="toggle")
            goal = self._visibility()
            state = {"visible": "checked", "hidden": "unchecked"}[state]
        visual_labels.check(self.image, target, goal, self.grant)
        if target.role in ("item", "toggle"):
            source = visual_items if target.role == "item" else visual_switches
            if source.state(self.image, target.box) != state:
                raise DesktopError("条目或开关的实际状态与判断不一致。")

    def _visit(self, target):
        """滚动同一个列表可继续，回到同一内容和方向才算循环。"""
        if target.kind.startswith("scroll"):
            return target, self.image.crop(target.box).resize((64, 80)).tobytes()
        return target.role, target.key

    def arm(self, target, probe):
        """只为当前唯一候选授予一次提交机会，已通过的导航不能循环触发。"""
        if (not self.accepts(target.role, target.key) or self.done or self.target or target.observation_only or not any(c is target for c in self.candidates)
                or target.role == "find" or self._visit(target) in self.seen):
            raise DesktopError("没有新的安全操作，已停止探索。")
        self.target, self.probe = target, probe

    def observe(self):
        """沿用逐步规划的稳定状态比较，画面由 validate 在本地重新核对。"""
        actions = []
        if self.target:
            actions.append({"id": str(self.count), "label": self.target.role})
        return {"已核对步骤": self.count, "到达目标": self.done, "actions": actions}

    def authorize(self, key, value):
        """模型不能传额外参数，不能重放编号。"""
        if not self.target or value or key != str(self.count) or self.done:
            raise ValueError("本轮视觉目标已失效")

    def perform(self, key, value, stop):
        """真实提交后先检查像素，再独立复看语义。失败由原会话保留待核实记录。"""
        self.authorize(key, value)
        if stop is not self.grant:
            raise DesktopError("视觉操作权限已更改。")
        target = self.target
        before = self.image
        visited = self._visit(target)
        self.target = None
        after = visual_input.perform(self.snap, stop, before, target.kind, target.box, target.end,
                                     purpose=target.role)
        self.image = after
        try:
            if not target.changed(before, after):
                raise DesktopError("未看到目标位置的预期变化，请核对，本步不会重发。")
            stop.check(stop.frame)
            if target.role in ("item", "toggle"):
                self.check_state(target, self.goal.result)
            if target.role == "layer":
                from nowtime.adapters.vision import visual_switches
                if visual_switches.state(before, target.box):
                    if not visual_switches.state(after, target.box):
                        raise DesktopError("未核实原开关的状态，禁止重发。")
                    self.check_state(target, self.goal.result)
            if self.protected and visual_labels.protection(after, self.goal.protected, stop, target) != self.protected:
                raise DesktopError("需要保留的对象已变化，已停止。请核对现场。")
            self.probe(target, target.evidence(before) + target.evidence(after))
        finally:
            before.close()
        self.validate()
        self.done = target.role == self.goal.kind
        self.count += 1
        self.route.extend([target.role if target.kind.startswith("scroll_") else
                           self.goal.category if self.done else target.role if target.key == "peer" else target.key, self.area(target)])
        self.seen.add(visited)
        self.partial_icons = False
        self.protected = ()
        self.refresh()

    def remember(self):
        """仅在全任务完成、授权仍然有效时积累经验，未决提交永远不能进入历史。"""
        if not self.store or not self.done:
            return ""
        self.validate()
        def authorized():
            """锁内等待后再确认当前用户和窗口，避免把接管后的结果写入经验。"""
            self.grant.check(self.grant.frame)
            return not self.grant.is_set()

        if self.store.remember(self.goal.category, self.route, active=authorized):
            return " 已记住这款软件的操作经验。"
        return " 本次未保存经验。"

    def close(self):
        """工作线程退出时主动释放原图及授权引用，停止和失败也必须清理。"""
        self.image.close()
        self.image = self.target = self.probe = self.grant = self.snap = None
        self.candidates.clear()
        self.seen.clear()
