"""One explicitly authorized window group, never a screenshot of the desktop."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field, replace
from io import BytesIO
from time import monotonic
from typing import TYPE_CHECKING

from PIL import Image

from . import desktop as d

if TYPE_CHECKING:
    from .watch import Source


@dataclass(frozen=True)
class Group(d.Snapshot):
    source: Source = field(repr=False)
    clients: tuple[d.Snapshot, ...] = field(repr=False)
    offsets: tuple[int, ...]
    owners: tuple[tuple[int, int], ...] = field(repr=False)

    @property
    def text(self):
        payload = json.loads(super().text)
        payload["窗口列表"] = [{"窗口": i, "标题": s.title[:96]} for i, s in enumerate(self.clients, 1)]
        payload["范围"] = (
            "仅含用户选择的窗口，按窗口编号从上到下排列。按本帧控件 id 操作，id 跨窗口唯一。资源管理器选中用 click，打开用 open，移动用 move 和目标文件夹 to_id。"
        )
        for node, (i, _) in zip(payload["控件"], self.owners, strict=True):
            node["窗口"] = i + 1
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    @property
    def identities(self):
        return tuple((s.hwnd, s.pid, s.title) for s in self.clients)

    def owner_at(self, point):
        x, y = point
        for i, (offset, snap) in enumerate(zip(self.offsets, self.clients, strict=True)):
            left, top, right, bottom = snap.rect
            if 0 <= x < right - left and offset <= y < offset + bottom - top:
                return i
        raise d.DesktopError("这里是窗口之间的留白。请指定控件。")

    def resolve(self, a):
        if a["type"] == "key":
            raise d.DesktopError("多窗口后台操作不发送全局按键。")
        if "id" in a:
            d._control(self, a)
            i, j = self.owners[a["id"] - 1]
            return self.clients[i], dict(a, id=j + 1)
        i = self.owner_at(d._point(self, a))
        snap = self.clients[i]
        left, top, right, bottom = snap.rect
        out = a.copy()
        for prefix in ("", "to_") if a["type"] == "drag" else ("",):
            x, y = d._point(self, a, prefix)
            if self.owner_at((x, y)) != i:
                raise d.DesktopError("一次拖动只能在同一窗口内进行。")
            out[prefix + "x"] = round(x * 1000 / (right - left - 1))
            out[prefix + "y"] = round((y - self.offsets[i]) * 1000 / (bottom - top - 1))
        return snap, out


def combine(source, clients, started):
    """Map an ordered set of client rectangles into an independent preview plane."""
    if len(clients) != len(source.peers) + 1 or len(set(s.hwnd for s in clients)) != len(clients):
        raise d.DesktopError("两个来源指向了同一窗口，请重新选择共享范围。")
    for root, snap in zip((source, *source.peers), clients, strict=True):
        if not root.follow and (
            (root.hwnd, root.pid) != (snap.hwnd, snap.pid) or not d.same_title(root.title, snap.title)
        ):
            raise d.DesktopError("协作窗口不在授权范围内。")
    nodes = []
    owners = []
    offsets = []
    width = height = 0
    for i, snap in enumerate(clients):
        left, top, right, bottom = snap.rect
        if i:
            height += 12
        offsets.append(height)
        width = max(width, right - left)
        for j, node in enumerate(snap.controls):
            x, y, r, b = node.box
            nodes.append(replace(node, box=(x - left, y - top + height, r - left, b - top + height)))
            owners.append((i, j))
        height += bottom - top
    image = None
    if source.vision:
        scale = min(1.0, 1440 / max(width, height))
        canvas = Image.new(
            "RGB", (max(1, round(width * scale)), max(1, round(height * scale))), (47, 49, 64)
        )
        for s, off in zip(clients, offsets, strict=True):
            if not s.image:
                raise d.DesktopError("部分窗口无法提供图像，已停止组合共享。")
            left, top, right, bottom = s.rect
            size = (max(1, round((right - left) * scale)), max(1, round((bottom - top) * scale)))
            with Image.open(BytesIO(base64.b64decode(s.image)), formats=["JPEG"]) as pic:
                canvas.paste(pic.resize(size, Image.Resampling.BILINEAR), (0, round(off * scale)))
        image = d._jpeg(canvas)
    return Group(
        0,
        f"已共享 {len(clients)} 个窗口",
        0,
        (0, 0, width, height),
        tuple(nodes),
        image,
        started,
        source,
        tuple(clients),
        tuple(offsets),
        tuple(owners),
    )


class Windows:
    """Construct each Family once, preserving its original process and birth time."""

    def __init__(self, source):
        from .window_tree import Family

        self.source = source
        self.roots = (replace(source, peers=()), *source.peers)
        self.followers = [Family(s.hwnd, s.pid, s.title) if s.follow else None for s in self.roots]

    def sample(self, api, vision, stop):
        start = monotonic()
        snaps = []
        for s, follow in zip(self.roots, self.followers, strict=True):
            d._checkpoint(stop)
            snap = (
                follow.sample(api, vision, stop)
                if follow
                else d._observe(api, s.hwnd, vision, expected=s, stop=stop)
            )
            snaps.append(snap)
        # Opening an owned modal can invalidate another window during composite capture.
        for snap, follow in zip(snaps, self.followers, strict=True):
            d._checkpoint(stop)
            if follow and follow.resolve() != (snap.hwnd, snap.pid, snap.title):
                raise d.FrameMoved("子窗口正在切换。")
            if d._target(snap.hwnd) != (snap.pid, snap.title) or d._rect(snap.hwnd) != snap.rect:
                raise d.FrameMoved("窗口布局发生变化。")
        return combine(self.source, snaps, start)
