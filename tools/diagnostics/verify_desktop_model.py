"""Check synthetic display routing offline, or run two billable Flash decisions with --live.

No device, desktop capture, saved conversation, speech service or input executor is used.
The second frame is independently constructed, never produced by executing a proposal.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from threading import Event
from time import monotonic

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from nowtime.adapters.models import tool_calls as deep_model  # noqa: E402
from nowtime.adapters.windows import foreground as desktop, displays, watch  # noqa: E402

TASK = (
    "请按当前帧的全局控件编号，帮我勾选“画布设置”窗口的“显示网格”。"
    "不要更改“阅读设置”窗口。若画布的网格已勾选，请停止操作，"
    "只回复“已开启”和画布窗口当前显示的校验词。"
)
MARKER = "潮汐蓝"


def fixture(checked):
    """Two simulated clients have identically named checkboxes. Global IDs change on refresh."""
    rect = (0, 0, 384, 152)
    jpeg = desktop._jpeg(Image.new("RGB", rect[2:], "white"))
    now = monotonic()

    def option(name, left, y, rid, state):
        return desktop.Control(
            50002, "复选框", name, (left, y, left + 142, y + 28), (rid,), True, False, state
        )

    decoy = option("显示网格", 12, 12, 101, False)
    grid = option("显示网格", 204, 56, 202, checked)
    ruler = option("显示标尺", 204, 12, 201, False)
    marker = desktop.Control(
        50020, "文本", "校验词 " + MARKER, (204, 94, 346, 122), (203,), False, True
    )
    # Zero handles make both clients invalid targets for any actual window input.
    reader = desktop.Snapshot(0, "阅读设置", 0, (0, 0, 192, 152), (decoy,), None, now)
    canvas = desktop.Snapshot(
        0,
        "画布设置",
        0,
        (192, 0, 384, 152),
        (grid, ruler, marker) if checked else (ruler, grid),
        None,
        now,
    )
    clients = (canvas, reader) if checked else (reader, canvas)
    owners = tuple((i, j) for i, w in enumerate(clients) for j in range(len(w.controls)))
    screen = displays.Screen(
        0,
        "模拟显示器",
        0,
        rect,
        tuple(clients[i].controls[j] for i, j in owners),
        jpeg,
        now,
        0,
        tuple(displays.Region(w.rect, w) for w in clients),
        owners,
        denied=Image.new("1", rect[2:], 0).tobytes(),
    )
    return watch.Frame(
        1 + int(checked), now, True, jpeg, screen.text, screen, rect, screen.title, autonomous=True
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Allow up to two paid calls to the official DeepSeek service.",
    )
    args = parser.parse_args()
    stats = {"live": args.live, "requests": 0, "executed": 0}
    steps, history = [], []
    try:
        for checked, target, local_id in [(False, 3, 2), (True, 1, 1)]:
            frame = fixture(checked)
            expected = {"type": "click", "id": target}
            canvas, local = displays.bind(frame.snapshot, expected)
            if (
                canvas.title != "画布设置"
                or local != {"type": "click", "id": local_id}
                or desktop._control(canvas, local).checked is not checked
                or (MARKER in frame.text) != checked
            ):
                raise ValueError("invalid fixture")
            if not args.live:
                continue
            events = []

            def collect(kind, value, results=events):
                if kind != "chunk":
                    results.append((kind, value))

            start = monotonic()
            stats["requests"] += 1
            deep_model.run(frame, history, TASK, [], steps, True, Event(), collect)
            elapsed = round((monotonic() - start) * 1000)
            if len(events) != 1:
                raise ValueError("missing decision")
            kind, value = events[0]
            if not checked:
                if (
                    kind != "proposal"
                    or value.snapshot is not frame.snapshot
                    or value.action != expected
                ):
                    raise ValueError("wrong target")
                stats.update(proposal_ms=elapsed, global_id=target, local_id=local_id)
                # Never pass generated text back to the model. This step is a simulated receipt.
                steps.append(desktop.describe(frame.snapshot, expected))
                history.append(frame)
            else:
                if kind != "finish" or "已开启" not in value or MARKER not in value:
                    raise ValueError("wrong verification")
                stats.update(verification_ms=elapsed, refreshed_id=target, fresh_state_verified=True)
    except Exception as exc:
        # Strip request/response bodies, authorization and provider-supplied free text.
        code = re.match(r"DeepSeek 返回 HTTP ([0-9]{3})。", str(exc))
        if code:
            stats["http_status"] = int(code.group(1))
        print(json.dumps({"ok": False, "error": type(exc).__name__, **stats}))
        return 1
    print(json.dumps({"ok": True, **stats}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
