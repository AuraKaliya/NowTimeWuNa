"""经单独授权，从客户区像素定位有明确形状的图形。仅发送派生特征，模型不能给坐标。"""

from dataclasses import dataclass
import re

from PIL import ImageChops
import win32con as wc
import win32gui as gui
import win32process

from nowtime.adapters.vision import shapes
from nowtime.adapters.windows import background, controls, foreground as d, input_focus
from nowtime.core.observation import DesktopError, Takeover


@dataclass(frozen=True)
class Operation:
    """原话允许的图形、相对顺序和有限位移。"""

    color: str
    kind: str
    side: str = ""
    direction: str = ""
    pixels: int = 0

    @property
    def label(self):
        """标签只来自明确的用户参数，不包含控件名。"""
        name = self.side + self.color + "色" + self.kind
        return f"将{name}向{self.direction}拖动{self.pixels}像素" if self.direction else "选中" + name

    def locate(self, found):
        """重复图形只有在能确定唯一极值时才可消歧。"""
        same = [s for s in found if (s.color, s.kind) == (self.color, self.kind)]
        if self.side and same:
            axis = int(self.side[-1] in "上下")
            edge = (min if self.side[-1] in "左上" else max)(s.center[axis] for s in same)
            same = [s for s in same if s.center[axis] == edge]
        return same[0] if len(same) == 1 else None

    @property
    def delta(self):
        """坐标只按本机解析的物理像素偏移，禁止模型自行给定落点。"""
        n = self.pixels
        return {"上": (0, -n), "下": (0, n), "左": (-n, 0), "右": (n, 0), "": (0, 0)}[self.direction]


_TARGET = r"(最[左右上下])?([红橙黄绿青蓝紫粉])色?(圆形|圆|正方形|方块|矩形|长方形|三角形)"
_SHAPE = {"圆": "圆形", "方块": "正方形", "长方形": "矩形"}


def parse(words):
    """只接纳整句肯定式图形操作或明确的颜色查询，拒绝附带动作。"""
    words = re.sub(r"\s+", "", words).rstrip("。！!")
    words = re.sub(r"^(?:请)?(?:帮我)?(?:查看|在)?(?:共享的?)?画布(?:上|中|里)?[，,：:]?", "", words)
    if re.fullmatch(r"从左到右告诉我(?:各|每个|所有)?图形的颜色", words):
        return ()
    parts = re.split(r"[，,、；;](?:然后|接着|再|最后)?|然后|接着|再", words)
    if not 1 <= len(parts) <= 6:
        raise DesktopError("每轮最多指定六个画布操作。")
    result = []
    series = bool(re.match("依次(?:选中|选择|点击)", words))
    for i, part in enumerate(parts):
        select = r"(?:先|依次)?(?:选中|选择|点击)" + ("?" if series and i else "") + _TARGET
        match = re.fullmatch(select, part)
        if not match:
            match = re.fullmatch(r"(?:先)?(?:把|将)?" + _TARGET +
                                 r"向([上下左右])(?:拖动|拖拽|移动)([1-9]\d{1,2})像素", part)
            if not match or not 16 <= int(match[5]) <= 500:
                raise DesktopError("请明确指定画布上的颜色、形状和动作，例如“在画布上选中红色圆形”。")
        side, color, kind, *move = match.groups()
        result.append(Operation(color, _SHAPE.get(kind, kind), side or "",
                                move[0] if move else "", int(move[1]) if move else 0))
    return tuple(result)


def _same(a, b):
    """不将压缩、时间戳或无关区域变化当作动作结果。"""
    return a.size == b.size and ImageChops.difference(a, b).getbbox() is None


def _move_box(target, op):
    """计算平移后完整外接框。"""
    x, y = op.delta
    return tuple(v + k for v, k in zip(target.box, (x, y, x, y)))


def _clear(image, target, op):
    """要求整块图形的移动通道没有其他像素内容。"""
    left, top, right, bottom = target.box
    x, y = op.delta
    corridor = (left + min(x, 0)-12, top + min(y, 0)-12, right + max(x, 0)+12, bottom + max(y, 0)+12)
    if not (0 < corridor[0] and 0 < corridor[1] and corridor[2] < image.width and corridor[3] < image.height):
        return False
    return shapes.is_blank(shapes.erase(image, target), corridor)


def _moved(before, after, target, op):
    """平移前后图形像素必须一致，原位置清空，其他内容不能被改写。"""
    if before.size != after.size or not _clear(before, target, op):
        return False
    expected = _move_box(target, op)
    hits = [s for s in shapes.detect(after) if s.label == target.label and s.box == expected]
    if len(hits) != 1 or not _same(before.crop(target.box), after.crop(expected)):
        return False
    return shapes.unchanged_or_deselected(shapes.erase(before, target), shapes.erase(after, hits[0]))


def _recipient(api, snap, nodes, target, op, stop):
    """核实起点、终点和经过的每个区域，不能跨入可访问控件或其它进程。"""
    dx, dy = op.delta
    start = tuple(a+b for a, b in zip(snap.rect, target.center))
    end = (start[0]+dx, start[1]+dy)
    hwnd = controls.recipient(snap, start, stop)
    root = api.ElementFromHandle(hwnd)
    controls.safe(root)
    if (root.CurrentControlType not in d._CONTAINERS
            or win32process.GetWindowThreadProcessId(hwnd)[1] != snap.pid):
        raise DesktopError("此区域不是可核对的独立画布。")
    for node in nodes:
        x, y, r, b = node.box
        if (min(start[0], end[0]) < r and max(start[0], end[0]) >= x
                and min(start[1], end[1]) < b and max(start[1], end[1]) >= y
                and (node.role not in d._CONTAINERS or node.blocked or not node.enabled
                     or controls.HIGH_IMPACT.search(node.name))):
            raise DesktopError("图形位置存在其它控件，已停止。")
    return hwnd, start, end


def _select(snap, hwnd, point, stop, *, progress=None):
    """只向核实过的窗口发送单次按下、抬起。不会激活窗口或移动系统指针。"""
    packed = background._packed(*gui.ScreenToClient(hwnd, point))
    controls.guard(snap, stop, hwnd)
    if controls.recipient(snap, point, stop) != hwnd:
        raise Takeover("图形接收窗口已改变。")
    d.begin_input(stop)
    try:
        background._message(hwnd, wc.WM_LBUTTONDOWN, wc.MK_LBUTTON, packed)
        if progress is not None:
            progress(0, True)
    finally:
        if (gui.IsWindow(hwnd) and d.within(snap.hwnd, hwnd)
                and win32process.GetWindowThreadProcessId(hwnd)[1] == snap.pid):
            background._message(hwnd, wc.WM_LBUTTONUP, 0, packed)
            if progress is not None:
                progress(0, False)


class Canvas:
    """本轮独占图像。任何未预期的变化或冲突都让旧计划失效。"""

    def __init__(self, snap, words, stop):
        """只从已勾选本机识别的单一固定窗口取图。"""
        if (not stop.options.canvas or stop.options.source.hwnd != snap.hwnd
                or stop.options.source.pid != snap.pid or not stop.options.progressive
                or not stop.options.autonomous or stop.options.source.vision or stop.options.source.follow):
            raise DesktopError("请先单独授权本机识别画布。")
        self.snap, self.hwnd, self.stop = snap, snap.hwnd, stop
        self.requests = parse(words)
        self.done = 0
        self.uncertain = False
        self.image = self._read()
        self.items = shapes.detect(self.image)
        if len(self.items) > 32:
            raise DesktopError("画面中的候选过多，请缩小范围。")

    def _capture(self, api):
        """不允许桌面截图回退，先检查窗口完整可见树中的敏感字段。"""
        s = self.snap
        controls.guard(s, self.stop)
        nodes = d._scan(api, s.hwnd, s.rect, True, complete=True, stop=self.stop)
        frame = d._client_pixels(s.hwnd, s.rect)
        latest = d._scan(api, s.hwnd, s.rect, True, complete=True, stop=self.stop)
        if latest != nodes or any(a.focused != b.focused for a, b in zip(nodes, latest)):
            raise Takeover("画布取景期间控件发生变化，未继续输入。")
        controls.guard(s, self.stop)
        return frame, nodes

    def _read(self):
        """原始像素只在本轮有效，不写入记忆或模型载荷。"""
        with d._session() as api:
            return self._capture(api)[0]

    def validate(self):
        """模型等待期间发生任何内容变化均先检查接管。"""
        self.stop.check(self.stop.frame)
        if not _same(self.image, self._read()):
            raise Takeover("画布在操作前发生变化，已让出窗口，请核对后重新发令。")

    def observe(self):
        """列出可见图形及与原话匹配的候选，隐藏真实坐标和窗口信息。"""
        if self.uncertain:
            raise DesktopError("前一次画布操作尚未核实，请先确认结果。")
        self.menu = {}
        for i in range(self.done, len(self.requests)):
            op = self.requests[i]
            target = op.locate(self.items)
            if target and (not op.pixels or _clear(self.image, target, op)):
                self.menu[str(i)] = (op, target)
        sorted_items = sorted(self.items, key=lambda s: (s.center[0], s.center[1]))
        return {"从左到右": [s.label for s in sorted_items],
                "选中": [s.label for s in sorted_items if shapes.has_outline(self.image, s)],
                "已核实": [op.label for op in self.requests[:self.done]],
                "actions": [{"id": k, "label": op.label} for k, (op, _) in self.menu.items()]}

    def authorize(self, key, value):
        """模型不能重排、传值、猜测落点或更改距离。"""
        if self.uncertain or value or key != str(self.done) or key not in self.menu:
            raise ValueError("未得出唯一且符合原话的画布目标。")

    def perform(self, key, value, stop):
        """提交前再取一次像素，动作后独立核实选框或实际位移。"""
        self.authorize(key, value)
        op, target = self.menu[key]
        if not op.pixels and shapes.has_outline(self.image, target):
            raise DesktopError("图形已选中，未重复点击。")
        if not d._actions.acquire(blocking=False):
            raise DesktopError("上一动作尚未结束。")
        try:
            before = input_focus.require_background(d.foreground_root(self.hwnd))
            with d._session() as api:
                # 合成器可能暂时仍返回上一帧。隔开两次采样，任一变化都阻止写入。
                if not _same(self.image, self._capture(api)[0]):
                    raise Takeover("画布已改变，未发出操作。")
                d._checkpoint(stop, .04)
                image, nodes = self._capture(api)
                if not _same(image, self.image):
                    raise Takeover("画布已改变，未发出操作。")
                h, start, end = _recipient(api, self.snap, nodes, target, op, stop)
                self.uncertain = True
                if op.pixels:
                    background._drag(self.snap, h, start, end, nodes, stop, check=lambda: stop.check(stop.frame))
                else:
                    _select(self.snap, h, start, stop)
            input_focus.verify(before, input_focus.current(), d.foreground_root(self.hwnd))
            for _ in range(8):
                d._checkpoint(stop, .04)
                after = self._read()
                if not _same(after, image):
                    break
            if not (_moved(image, after, target, op) if op.pixels else shapes.selected(image, after, target)):
                raise DesktopError("未核实图形选择或位移，已停止，不会重发。")
            self.image, self.items = after, shapes.detect(after)
            self.done += 1
            self.uncertain = False
        finally:
            d._actions.release()

    def verify_answer(self, values):
        """不能把一次点击或背景变化当成完成，颜色查询按空间顺序逐项核对。"""
        expected = [] if self.requests else [s.color+"色" for s in sorted(self.items, key=lambda s: s.center)]
        if (self.done != len(self.requests) or not self.items or values != expected
                or not self.requests and len({s.center[0] for s in self.items}) != len(self.items)):
            raise ValueError("画布结果不完整或顺序有歧义。")
