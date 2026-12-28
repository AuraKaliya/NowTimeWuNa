"""One explicitly authorized window group, never a screenshot of the desktop."""

from __future__ import annotations

import base64
from dataclasses import replace
from io import BytesIO
from time import monotonic

from PIL import Image

from nowtime.adapters.windows import foreground as d

from nowtime.core.observation import Group
from nowtime.core.observation import Source as Source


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
    redactions = tuple((l-s.rect[0], t-s.rect[1]+off, r-s.rect[0], b-s.rect[1]+off)
                       for s, off in zip(clients, offsets, strict=True) for l, t, r, b in s.redactions)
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
        redactions=redactions,
    )


class Windows:
    """Construct each Family once, preserving its original process and birth time."""

    def __init__(self, source):
        from nowtime.adapters.windows.window_tree import Family

        self.source = source
        self.roots = (replace(source, peers=()), *source.peers)
        self.followers = [Family(s.hwnd, s.pid, s.title) if s.follow else None for s in self.roots]

    def sample(self, api, vision, stop):
        start = monotonic()
        snaps = []
        for s, follow in zip(self.roots, self.followers, strict=True):
            d._checkpoint(stop)
            snap = (
                follow.sample(api, vision, stop, observe=d._observe)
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
