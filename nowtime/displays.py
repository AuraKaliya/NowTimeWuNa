"""Map a visible point on one consented display to a single window client.

The model never supplies handles. Captures keep immutable, local-only window
bindings. An unconverted display snapshot cannot be used as an input target.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from io import BytesIO

from PIL import Image

from . import desktop as d
from .workspace import Group

Rect = tuple[int, int, int, int]


def inside(point, box):
    x, y = point
    a, b, c, e = box
    return a <= x < c and b <= y < e


def contained(box, bounds):
    left, t, r, b = box
    return bounds[0] <= left < r <= bounds[2] and bounds[1] <= t < b <= bounds[3]


def intersects(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


@dataclass(frozen=True)
class Region:
    box: Rect
    client: d.Snapshot | None = field(repr=False)


@dataclass(frozen=True)
class Screen(d.Snapshot):
    monitor: int
    regions: tuple[Region, ...] = field(repr=False)
    # (region offset, index within visible controls) for each global control
    owners: tuple[tuple[int, int], ...] = field(repr=False)

    # One bit per pixel, most significant bit first, rows padded to whole bytes.
    denied: bytes = field(repr=False)
    reference: bytes = field(default=b"", repr=False, compare=False)

    @property
    def text(self):
        data = json.loads(super().text)
        data["范围"] = (
            "仅操作此显示器内可见的应用内容。坐标相对整张显示器画面，优先用本帧全局控件 id。深灰遮罩、系统桌面和窗口边框不可用。"
        )
        for obj, (i, _) in zip(data["控件"], self.owners, strict=True):
            obj["窗口"] = self.regions[i].client.title[:90]
        return json.dumps(data, ensure_ascii=False)

    def at(self, point):
        if not inside(point, self.rect):
            raise d.DesktopError("目标在共享范围外。")
        x, y = point[0] - self.rect[0], point[1] - self.rect[1]
        width = self.rect[2] - self.rect[0]
        if self.denied[y * ((width + 7) // 8) + x // 8] & (128 >> (x % 8)):
            raise d.DesktopError("此区域已遮挡，不能操作。")
        for r in self.regions:
            if inside(point, r.box):
                if r.client and inside(point, r.client.rect):
                    return r.client
                break
        raise d.DesktopError("这里被遮挡或不在可操作的应用内。请移开遮挡，或直接选择应用窗口。")

    def resolve(self, action):
        if action["type"] == "key":
            raise d.DesktopError("整屏操作无法确定键盘焦点。请选具体窗口或改用控件。")
        if "id" in action:
            node = d._control(self, action)
            i, j = self.owners[action["id"] - 1]
            snap = self.at(node.center)
            if snap is not self.regions[i].client or snap.controls[j] != node:
                raise d.DesktopError("控件所在窗口已经改变，请重新观察。")
            return snap, dict(action, id=j + 1)
        point = d._point(self, action)
        snap = self.at(point)
        local = action.copy()
        for prefix in ("", "to_") if action["type"] == "drag" else ("",):
            pos = d._point(self, action, prefix)
            if self.at(pos) is not snap:
                raise d.DesktopError("拖动不能跨越两个窗口。")
            for n, key in enumerate(("x", "y")):
                local[prefix + key] = round(
                    (pos[n] - snap.rect[n]) * 1000 / (snap.rect[n + 2] - snap.rect[n] - 1)
                )
            rounded = d._point(snap, local, prefix)
            if self.at(rounded) is not snap:
                raise d.DesktopError("目标处在窗口边界，请改用控件名称。")
        if action["type"] == "drag":
            end = d._point(self, action, "to_")
            path = (
                min(point[0], end[0]),
                min(point[1], end[1]),
                max(point[0], end[0]) + 1,
                max(point[1], end[1]) + 1,
            )
            x, y, right, bottom = self.rect
            protected = Image.frombytes("1", (right - x, bottom - y), self.denied)
            if protected.crop((path[0] - x, path[1] - y, path[2] - x, path[3] - y)).getbbox():
                raise d.DesktopError("拖动路径穿过遮罩区域。")
            for region in self.regions:
                if region.client is snap:
                    break
                if intersects(region.box, path):
                    raise d.DesktopError("拖动路径有遮挡，请先移开遮挡。")
        if not contained(snap.rect, self.rect):
            raise d.DesktopError("窗口跨越了显示器边缘，请用控件编号或单独选择窗口。")
        return snap, local


def catalog(api, monitor, rect, title, created, layers, mask, stop):
    """Only scan visible clients with an existing privacy check and an explicit action grant."""
    nodes = []
    owners = []
    regions = []
    x, y = rect[:2]
    hidden = mask.copy()
    for layer in layers:
        d._checkpoint(stop)
        a, b, c, e = layer.box
        outer = (a + x, b + y, c + x, e + y)
        client = None
        eligible = layer.identity and hidden.crop(layer.box).getextrema()[0] == 0
        if eligible:
            try:
                pid, name = layer.identity
                box = d._rect(layer.hwnd)
                local = []
                for node in d._scan(api, layer.hwnd, box, True):
                    if len(nodes) + len(local) >= 128:
                        break
                    if not contained(node.hit_box, rect) or not contained(node.hit_box, outer):
                        continue
                    left, t, r, h = node.hit_box
                    if hidden.crop((left - x, t - y, r - x, h - y)).getbbox():
                        continue
                    local.append(node)
                if d._target(layer.hwnd) != layer.identity or d._rect(layer.hwnd) != box:
                    raise d.FrameMoved("窗口位置正在变化。")
                client = d.Snapshot(layer.hwnd, name, pid, box, tuple(local), None, created)
                owners.extend((len(regions), index) for index in range(len(local)))
                nodes.extend(local)
            except d.FrameMoved:
                raise
            except Exception:
                # A new secret field, stale identity or unavailable UIA provider.
                # Mask only this layer's actually visible pixels.
                from PIL import ImageChops

                mask.paste(255, layer.box, ImageChops.invert(hidden.crop(layer.box)))
        regions.append(Region(outer, client))
        hidden.paste(255, layer.box)
    return Screen(
        0,
        title,
        0,
        rect,
        tuple(nodes),
        None,
        created,
        monitor,
        tuple(regions),
        tuple(owners),
        mask.convert("1", dither=Image.Dither.NONE).tobytes(),
    )


def stable_regions(bound, mask, stable):
    """只保留两次枚举均稳定且没有被变化区域遮挡的控件，重新编号。"""
    x, y = bound.rect[:2]
    controls, owners, regions = [], [], []
    for index, region in enumerate(bound.regions):
        client = region.client
        if not client or client.hwnd not in stable:
            regions.append(replace(region, client=None))
            continue
        local = []
        for node in client.controls:
            l, t, r, b = node.hit_box
            if mask.crop((l - x, t - y, r - x, b - y)).getbbox():
                continue
            owners.append((index, len(local)))
            local.append(node)
            controls.append(node)
        regions.append(replace(region, client=replace(client, controls=tuple(local))))
    return replace(
        bound, regions=tuple(regions), controls=tuple(controls), owners=tuple(owners),
        denied=mask.convert("1", dither=Image.Dither.NONE).tobytes(),
    )


def present(bound, image):
    """Keep a private, already masked reference at capture scale for the input guard.

    Only the normal 1440-pixel preview goes to the provider. Resizing before
    cropping destroys small text and makes identical targets fail pixel checks.
    """
    reference = BytesIO()
    image.save(reference, format="JPEG", quality=94, subsampling=0)
    return replace(bound, reference=reference.getvalue(), image=d._jpeg(image))


def bind(snap, action):
    if not isinstance(snap, (Screen, Group)):
        return snap, action
    d.describe(snap, action)
    return snap.resolve(action)


def same_binding(old, new, action):
    if type(old) is not type(new):
        return False
    if isinstance(old, Group):
        if old.source != new.source or old.identities != new.identities:
            return False
    elif isinstance(old, Screen):
        if old.monitor != new.monitor:
            return False
    else:
        return True
    try:
        a, left = bind(old, action)
        b, right = bind(new, action)
        return (a.hwnd, a.pid, a.title, a.rect, left) == (b.hwnd, b.pid, b.title, b.rect, right) and (
            "id" not in action or d._control(a, left) == d._control(b, right)
        )
    except (d.DesktopError, IndexError, KeyError, TypeError):
        return False


def materialize(screen, window, action, stop):
    """Worker-side guard. Use only the captured monitor pixels as the reference."""
    if not isinstance(screen, Screen):
        return window
    from . import watch

    d._checkpoint(stop)
    with d._session() as api:
        if watch._monitor(screen.monitor)[0] != screen.rect:
            raise d.DesktopError("显示器位置已改变，请重新选择。")
        if (
            d._target(window.hwnd) != (window.pid, window.title)
            or d._rect(window.hwnd) != window.rect
            or watch._protected(api, window.hwnd)
        ):
            raise d.DesktopError("窗口已改变或包含敏感内容，操作已取消。")
        points = [d._control(window, action).center] if "id" in action else [d._point(window, action)]
        if action["type"] == "drag":
            points.append(d._point(window, action, "to_"))
        for pt in points:
            hit = d.gui.WindowFromPoint(pt)
            if not hit or d.gui.GetAncestor(hit, 2) != window.hwnd or screen.at(pt) is not window:
                raise d.DesktopError("目标位置被遮挡，已取消本步。")
        if "id" in action:
            return window
        x, y, right, bottom = screen.rect
        if not screen.reference:
            raise d.DesktopError("缺少原始画面，请重新观察。")
        with Image.open(BytesIO(screen.reference), formats=["JPEG"]) as img:
            if img.size != (right - x, bottom - y):
                raise d.DesktopError("显示器尺寸已改变。")
            left, top, r, b = window.rect
            crop = img.crop((left - x, top - y, r - x, b - y))
            return replace(window, image=d._jpeg(crop))
