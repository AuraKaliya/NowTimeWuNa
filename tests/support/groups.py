"""合成一组有独立窗口身份的观察源。"""

from __future__ import annotations

from dataclasses import replace
from time import monotonic
from PIL import Image
from nowtime.adapters.windows import foreground as d
from nowtime.adapters.windows import watch


NAME = "同名窗口"
FIRST = watch.Source(11, NAME, 101, False)
SECOND = watch.Source(22, NAME, 202, False)
THIRD = watch.Source(33, NAME, 303, False)
CLICK = {"type": "click", "id": 3}


def _group_source(*members):
    return replace(members[0], peers=members[1:])


def _client(src, rect, *, rgb="red", selected=False):
    left, top, right, bottom = rect
    # Both applications happen to return the same runtime IDs for their controls.
    nodes = (
        d.Control(
            50007,
            "列表项",
            "星期三",
            (left + 20, top + 30, left + 90, top + 65),
            (1, 8),
            True,
            False,
            selected=selected,
        ),
        d.Control(
            50004, "编辑框", "备注", (left + 15, top + 90, left + 170, top + 125), (1, 9), True, False
        ),
    )
    image = None
    if src.vision:
        image = d._jpeg(Image.new("RGB", (right - left, bottom - top), rgb))
    return d.Snapshot(src.hwnd, src.title, src.pid, rect, nodes, image, monotonic())


def _pair(images=False):
    a, b = replace(FIRST, vision=images), replace(SECOND, vision=images)
    return (
        _group_source(a, b),
        _client(a, (-600, -25, -199, 176)),
        _client(b, (200, 100, 401, 401), rgb="blue"),
    )
