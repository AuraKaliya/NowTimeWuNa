"""共享来源、画面、控件及纯坐标换算。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from nowtime.core.operations import FILES

Rect = tuple[int, int, int, int]
_EDIT, _DOCUMENT = 50004, 50030
_EDITABLE = (_EDIT, _DOCUMENT)


def mask_intersects(mask: bytes, width: int, rect: Rect) -> bool:
    """按每行高位在前的位图格式核对本地矩形，右边和下边均为开边界。"""
    left, top, right, bottom = rect
    stride = (width + 7) // 8
    if not (0 <= left < right <= width and 0 <= top < bottom and stride * bottom <= len(mask)):
        raise ValueError("遮罩数据不足或检查范围无效。")
    first, end = left // 8, (right + 7) // 8
    # 只比较矩形内的位，避开同一字节中的相邻像素和行末补位。
    selected = ((1 << (right - left)) - 1) << (end * 8 - right)
    for y in range(top, bottom):
        offset = y * stride
        if int.from_bytes(mask[offset + first:offset + end], "big") & selected:
            return True
    return False


class DesktopError(RuntimeError):
    pass


class Reobserve(DesktopError):
    """目标定位失效，仅在未发出任何输入时允许请求新观察。"""

    def __init__(self, message, *, reason):
        """原因码仅供调度，不将外部窗口文字带入重规划。"""
        super().__init__(message)
        self.reason = reason


class Takeover(DesktopError):
    """目标的输入权限有冲突，不能作普通定位失败重新尝试。"""

    def __init__(self, message, *, windows=()):
        """跨窗口动作只交还实际受影响的窗口，单窗口由原提议定位。"""
        super().__init__(message)
        self.windows = tuple(windows)


class FrameMoved(DesktopError):
    """Discard a moving or partially updated window frame and sample again."""


class ActionParameterError(DesktopError):
    """动作尚未提交时，将可修正的字段错误反馈给规划者。"""


@dataclass(frozen=True)
class Control:
    role: int
    kind: str
    name: str
    box: tuple[int, int, int, int]
    runtime_id: tuple[int, ...]
    enabled: bool
    blocked: bool
    checked: bool | None = None
    selected: bool | None = None
    # 资源管理器名称单元格相对整行的位置，拼接多个窗口时保留偏移量。
    name_cell: tuple[int, int, int, int] | None = None
    expanded: bool | None = field(default=None, kw_only=True)
    range_value: float | None = field(default=None, kw_only=True)
    focused: bool = field(default=False, kw_only=True, repr=False, compare=False)

    @property
    def hit_box(self):
        """文件按名称区域定位，保留原始边界供执行前复核控件身份。"""
        if self.name_cell is None:
            return self.box
        x, y = self.box[:2]
        left, top, right, bottom = self.name_cell
        return x + left, y + top, x + right, y + bottom

    @property
    def center(self):
        """返回实际可定位区域的中心。"""
        x, y, x1, y1 = self.hit_box
        return (x + x1) // 2, (y + y1) // 2


@dataclass(frozen=True)
class Activity:
    """授权窗口内的输入迹象。句柄只用于本机匹配，不代表操作者身份。"""

    known: bool
    occupied: tuple[tuple[int, str], ...] = field(default=(), repr=False)
    controls: tuple[int, ...] = ()
    # 记录曾发生的接管，防止用户切回又离开后旧计划意外生效。
    entered: tuple[tuple[int, float], ...] = field(default=(), repr=False)

    def blocks(self, hwnd, since):
        """未知路由、当前占用或计划之后曾接管这个窗口均须让出。"""
        return (not self.known or any(h == hwnd for h, _ in self.occupied)
                or any(h == hwnd and at >= since for h, at in self.entered))


@dataclass(frozen=True)
class Capability:
    """软件专用对象的一次授权观察。实例标识和版本只参与本机重绑。"""

    provider: str
    identity: str = field(repr=False)
    revision: int
    state: str
    commands: tuple[str, ...]
    writes: tuple[str, ...] = ()
    paused: bool = field(default=False, kw_only=True)
    unit_scale: float | None = field(default=None, kw_only=True)
    version: tuple[int, int] = field(default=(0, 0), kw_only=True)
    yielded: bool = field(default=False, kw_only=True, compare=False)
    # 用户经软件端明确提供的本机示范，仅包含序号与封闭参数，不能作为动作许可。
    example: tuple = field(default=(), kw_only=True, compare=False, repr=False)

    # 专用适配器验证过的本机研究数据，不进入模型和执行权限。
    project: tuple = field(default=(), kw_only=True, compare=False, repr=False)
    # 有产物的插件可在新现场回传原请求、产物身份与核验结果。仅供本次流程绑定。
    output: tuple = field(default=(), kw_only=True, repr=False)

    def available(self, activity):
        """工具声明、协作状态和面板统一按现场过滤，执行时仍须完整复核。"""
        if not self.yielded and activity and activity.known and not activity.occupied:
            return self.commands
        return tuple(key for key in self.commands if key not in self.writes)


@dataclass(frozen=True)
class Software:
    """固定窗口的本机观察。安装与版本摘要用于重新绑定，实例只在本次授权有效。"""

    provider: str
    version: tuple[int, ...]
    build: str = field(repr=False)
    instance: tuple[int, int, int] = field(repr=False)
    generic: bool = False


@dataclass(frozen=True)
class Snapshot:
    hwnd: int
    title: str
    pid: int
    rect: tuple[int, int, int, int]
    controls: tuple[Control, ...] = field(repr=False)
    image: str | None = field(repr=False)
    created: float
    activity: Activity | None = field(default=None, kw_only=True, repr=False, compare=False)
    capabilities: tuple[Capability, ...] = field(default=(), kw_only=True, repr=False)
    software: Software | None = field(default=None, kw_only=True, repr=False, compare=False)
    # 仅指本帧可见 UIA 控件。不能推断未展开、屏幕外或自绘的内容。
    coverage: str = field(default="未知", kw_only=True, repr=False, compare=False)
    # 仅供本机预览状态、现场核对和动作边界使用。不可复原的已遮挡区域不参与模型定位。
    redactions: tuple[Rect, ...] = field(default=(), kw_only=True, repr=False)

    @property
    def text(self):
        """生成本帧对应的控件说明。"""
        x, y, x1, y1 = self.rect
        items = []
        for index, node in enumerate(self.controls, 1):
            px, py = node.center
            item = {
                "id": index,
                "控件": node.kind,
                "名称": node.name,
                "中心": [round((px - x) * 1000 / (x1 - x)), round((py - y) * 1000 / (y1 - y))],
            }
            if node.blocked or not node.enabled:
                item["不可操作"] = True
            elif node.role in _EDITABLE:
                item["可尝试输入"] = True
            if node.checked is not None:
                item["已勾选"] = node.checked
            if node.selected is not None:
                item["已选中"] = node.selected
            if node.expanded is not None:
                item["已展开"] = node.expanded
            if node.range_value is not None:
                item["当前数值"] = node.range_value
            items.append(item)
        payload = {"标题": self.title, "控件": items}
        if self.redactions:
            payload["观察范围"] = "敏感区域已遮挡，对应控件已省略，不可操作。"
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _integer(obj, field, lo, hi):
    """拒绝非整数和超出当前范围的动作字段。"""
    value = obj.get(field)
    if type(value) is not int or not lo <= value <= hi:
        if hi < lo:
            raise ActionParameterError("当前画面没有可用的控件编号，请重新观察。")
        raise ActionParameterError(f"动作参数无效，{field} 需要 {lo} 到 {hi} 之间的整数。")
    return value


def _point(snap, obj, prefix=""):
    """从归一化坐标还原帧内的有效像素。"""
    x, y, right, bottom = snap.rect
    px = _integer(obj, prefix + "x", 0, 1000)
    py = _integer(obj, prefix + "y", 0, 1000)
    return (x + round(px * (right - x - 1) / 1000), y + round(py * (bottom - y - 1) / 1000))


def _control(snap, obj):
    """按本帧的控件编号读取可用目标。"""
    node = snap.controls[_integer(obj, "id", 1, len(snap.controls)) - 1]
    # 提交前复核映射后的控件，旧编号或重新组合的目标不能跨过当前遮罩。
    if any(intersects(node.box, area) for area in getattr(snap, "redactions", ())):
        raise DesktopError("目标控件已被遮挡，请重新观察。")
    # 文件名中的“提交”等文字并非按钮操作。文件任务还要在 Shell 视图内核实真实对象。
    file_item = obj.get("type") in FILES and node.role in (50007, 50029)
    if not node.enabled or (node.blocked and not file_item):
        raise DesktopError("该控件不可用或需手动操作。")
    return node


@dataclass(frozen=True)
class Source:
    hwnd: int = 0
    title: str = field(default="", repr=False)
    pid: int = 0
    vision: bool = True
    monitor: int = 0
    follow: bool = False
    interactive: bool = False
    peers: tuple[Source, ...] = field(default=(), repr=False)

    def __post_init__(self):
        """保证窗口组或单显示器的来源描述有效。"""
        if (
            type(self.peers) is not tuple
            or self.peers
            and (
                not self.hwnd
                or len(self.peers) > 2
                or any(
                    not isinstance(s, Source) or not s.hwnd or s.peers or s.vision != self.vision
                    for s in self.peers
                )
                or len({self.hwnd, *(s.hwnd for s in self.peers)}) != 1 + len(self.peers)
            )
        ):
            raise DesktopError("请选择最多三个不同的窗口，且使用相同的画面设置。")
        if (
            bool(self.hwnd) == bool(self.monitor)
            or (self.follow and not self.hwnd)
            or (self.interactive and not self.monitor)
            or (self.hwnd and (not self.title or not self.pid))
            or (self.monitor and (self.pid or not self.vision))
        ):
            raise DesktopError("请选择一个有效的窗口或启用视觉后选择一块显示器。")


@dataclass(frozen=True, repr=False)
class WindowDetail:
    """仅供只读问答裁切的单窗原尺寸 JPEG。与采样快照一起在观察历史内过期。"""

    source: Snapshot
    jpeg: bytes


@dataclass(frozen=True)
class Frame:
    version: int
    created: float
    changed: bool
    image: str | None = field(repr=False)
    text: str = field(repr=False)
    snapshot: Snapshot | None = field(repr=False)
    rect: Rect
    title: str = field(default="", repr=False)
    autonomous: bool = False
    collaboration: str = field(default="", repr=False, compare=False)
    foreground_control: bool = field(default=False, kw_only=True, compare=False)
    detail: WindowDetail | None = field(default=None, kw_only=True, repr=False, compare=False)
    # 同一次共享内的连续观察段。缺帧或保护范围改变后旧缓存不能补入新段。
    continuity: int = field(default=0, kw_only=True, repr=False, compare=False)
    screen_mask: bytes = field(default=b"", kw_only=True, repr=False, compare=False)

    @property
    def protection(self):
        """整屏按可见遮罩比较，单窗和组合按局部范围比较，仅用于本机缓存失效。"""
        return self.screen_mask or getattr(self.snapshot, "redactions", ())


def inside(point, box):
    """判断点是否位于左闭右开的矩形内。"""
    x, y = point
    a, b, c, e = box
    return a <= x < c and b <= y < e


def contained(box, bounds):
    """检查整个矩形是否落在指定范围内。"""
    left, t, r, b = box
    return bounds[0] <= left < r <= bounds[2] and bounds[1] <= t < b <= bounds[3]


def intersects(a, b):
    """判断两个矩形是否有面积重叠。"""
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


@dataclass(frozen=True)
class Region:
    box: Rect
    client: Snapshot | None = field(repr=False)


@dataclass(frozen=True)
class Screen(Snapshot):
    monitor: int
    regions: tuple[Region, ...] = field(repr=False)
    # (region offset, index within visible controls) for each global control
    owners: tuple[tuple[int, int], ...] = field(repr=False)

    # One bit per pixel, most significant bit first, rows padded to whole bytes.
    denied: bytes = field(repr=False)
    reference: bytes = field(default=b"", repr=False, compare=False)

    @property
    def text(self):
        """生成本帧对应的控件说明。"""
        data = json.loads(super().text)
        data["范围"] = (
            "仅操作此显示器内可见的应用内容。坐标相对整张显示器画面，优先用本帧全局控件 id。深灰遮罩、系统桌面和窗口边框不可用。"
        )
        for obj, (i, _) in zip(data["控件"], self.owners, strict=True):
            obj["窗口"] = self.regions[i].client.title[:90]
        return json.dumps(data, ensure_ascii=False)

    def at(self, point):
        """按遮罩和可见顺序定位目标窗口。"""
        if not inside(point, self.rect):
            raise DesktopError("目标在共享范围外。")
        x, y = point[0] - self.rect[0], point[1] - self.rect[1]
        width = self.rect[2] - self.rect[0]
        if self.denied[y * ((width + 7) // 8) + x // 8] & (128 >> (x % 8)):
            raise DesktopError("此区域已遮挡，不能操作。")
        for r in self.regions:
            if inside(point, r.box):
                if r.client and inside(point, r.client.rect):
                    return r.client
                break
        raise DesktopError("这里被遮挡或不在可操作的应用内。请移开遮挡，或直接选择应用窗口。")

    def resolve(self, action):
        """将共享画面中的动作换算为所属窗口的局部动作。"""
        if action["type"] == "key" and "id" not in action:
            raise DesktopError("整屏操作无法确定键盘焦点。请选具体窗口或改用控件。")
        if "id" in action:
            node = _control(self, action)
            i, j = self.owners[action["id"] - 1]
            snap = self.at(node.center)
            if snap is not self.regions[i].client or snap.controls[j] != node:
                raise DesktopError("控件所在窗口已经改变，请重新观察。")
            return snap, dict(action, id=j + 1)
        point = _point(self, action)
        snap = self.at(point)
        local = action.copy()
        for prefix in ("", "to_") if action["type"] == "drag" else ("",):
            pos = _point(self, action, prefix)
            if self.at(pos) is not snap:
                raise DesktopError("拖动不能跨越两个窗口。")
            for n, key in enumerate(("x", "y")):
                local[prefix + key] = round(
                    (pos[n] - snap.rect[n]) * 1000 / (snap.rect[n + 2] - snap.rect[n] - 1)
                )
            rounded = _point(snap, local, prefix)
            if self.at(rounded) is not snap:
                raise DesktopError("目标处在窗口边界，请改用控件名称。")
        if action["type"] == "drag":
            end = _point(self, action, "to_")
            path = (
                min(point[0], end[0]),
                min(point[1], end[1]),
                max(point[0], end[0]) + 1,
                max(point[1], end[1]) + 1,
            )
            x, y, right, bottom = self.rect
            relative = (path[0] - x, path[1] - y, path[2] - x, path[3] - y)
            if mask_intersects(self.denied, right - x, relative):
                raise DesktopError("拖动路径穿过遮罩区域。")
            for region in self.regions:
                if region.client is snap:
                    break
                if intersects(region.box, path):
                    raise DesktopError("拖动路径有遮挡，请先移开遮挡。")
        if not contained(snap.rect, self.rect):
            raise DesktopError("窗口跨越了显示器边缘，请用控件编号或单独选择窗口。")
        return snap, local


@dataclass(frozen=True)
class Group(Snapshot):
    source: Source = field(repr=False)
    clients: tuple[Snapshot, ...] = field(repr=False)
    offsets: tuple[int, ...]
    owners: tuple[tuple[int, int], ...] = field(repr=False)

    @property
    def text(self):
        """生成本帧对应的控件说明。"""
        payload = json.loads(super().text)
        payload["窗口列表"] = [{"窗口": i, "标题": s.title[:96]} for i, s in enumerate(self.clients, 1)]
        payload["范围"] = (
            "仅含用户选择的窗口，按窗口编号从上到下排列。按本帧控件 id 操作，id 跨窗口唯一。资源管理器选中用 click，打开用 open，移动或复制用 move 或 copy 和目标文件夹 to_id。"
        )
        for node, (i, _) in zip(payload["控件"], self.owners, strict=True):
            node["窗口"] = i + 1
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    @property
    def identities(self):
        """按显示顺序返回已授权窗口的身份。"""
        return tuple((s.hwnd, s.pid, s.title) for s in self.clients)

    def owner_at(self, point):
        """根据组合画面的垂直偏移定位窗口。"""
        x, y = point
        for i, (offset, snap) in enumerate(zip(self.offsets, self.clients, strict=True)):
            left, top, right, bottom = snap.rect
            if 0 <= x < right - left and offset <= y < offset + bottom - top:
                return i
        raise DesktopError("这里是窗口之间的留白。请指定控件。")

    def resolve(self, a):
        """将共享画面中的动作换算为所属窗口的局部动作。"""
        if a["type"] == "key" and "id" not in a:
            raise DesktopError("多窗口后台操作不发送全局按键。")
        if "id" in a:
            _control(self, a)
            i, j = self.owners[a["id"] - 1]
            return self.clients[i], dict(a, id=j + 1)
        i = self.owner_at(_point(self, a))
        snap = self.clients[i]
        if snap.redactions:
            raise DesktopError("该窗口有隐私遮罩，请使用未遮挡的具名控件。")
        left, top, right, bottom = snap.rect
        out = a.copy()
        for prefix in ("", "to_") if a["type"] == "drag" else ("",):
            x, y = _point(self, a, prefix)
            if self.owner_at((x, y)) != i:
                raise DesktopError("一次拖动只能在同一窗口内进行。")
            out[prefix + "x"] = round(x * 1000 / (right - left - 1))
            out[prefix + "y"] = round((y - self.offsets[i]) * 1000 / (bottom - top - 1))
        return snap, out
