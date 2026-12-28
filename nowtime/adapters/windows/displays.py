"""Map a visible point on one consented display to a single window client.

The model never supplies handles. Captures keep immutable, local-only window
bindings. An unconverted display snapshot cannot be used as an input target.
"""

from __future__ import annotations

from nowtime.adapters.windows import monitors
from dataclasses import replace
from io import BytesIO

from PIL import Image

from nowtime.adapters.windows import foreground as d
from nowtime.core.observation import Group

from nowtime.core.observation import (
    Region,
    inside as inside,
    contained,
    intersects as intersects,
    Screen,
)
from nowtime.core.observation import Rect as Rect


def catalog(api, monitor, rect, title, created, layers, mask, stop, *, inspected=None):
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
                existing = (inspected or {}).get(layer.hwnd)
                if existing is not None and existing.rect != box:
                    raise d.FrameMoved("客户区正在变化。")
                candidates = existing.controls if existing is not None else d._scan(api, layer.hwnd, box, True)
                for node in candidates:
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
                client = d.Snapshot(layer.hwnd, name, pid, box, tuple(local), None, created,
                                    redactions=existing.boxes if existing is not None else ())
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
        return old.redactions == new.redactions
    try:
        a, left = bind(old, action)
        b, right = bind(new, action)
        return a.redactions == b.redactions and (a.hwnd, a.pid, a.title, a.rect, left) == (b.hwnd, b.pid, b.title, b.rect, right) and (
            "id" not in action or d._control(a, left) == d._control(b, right)
        )
    except (d.DesktopError, IndexError, KeyError, TypeError):
        return False


def materialize(screen, window, action, stop):
    """Worker-side guard. Use only the captured monitor pixels as the reference."""
    if not isinstance(screen, Screen):
        return window

    d._checkpoint(stop)
    with d._session() as api:
        if monitors.monitor(screen.monitor)[0] != screen.rect:
            raise d.DesktopError("显示器位置已改变，请重新选择。")
        if (
            d._target(window.hwnd) != (window.pid, window.title)
            or d._rect(window.hwnd) != window.rect
            or monitors.protected(api, window.hwnd)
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
