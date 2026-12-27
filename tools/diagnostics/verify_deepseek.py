"""Exercise the actual Flash text and action adapter on a synthetic, two-state window only."""

from __future__ import annotations

import argparse
import base64
import json
import sys
from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nowtime.adapters.models import tool_calls as deep_model  # noqa: E402
from nowtime.adapters.windows import foreground as desktop, watch  # noqa: E402


def fixture(checked):
    rect = (0, 0, 320, 120)
    image = Image.new("RGB", rect[2:], "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((32, 44, 56, 68), outline="black", width=2)
    draw.text((70, 47), "Word wrap", fill="black", font_size=18)
    if checked:
        draw.line([(36, 56), (43, 63), (52, 50)], fill="green", width=4)
    blob = BytesIO()
    image.save(blob, "JPEG")
    jpeg = base64.b64encode(blob.getvalue()).decode()
    box = desktop.Control(50002, "复选框", "自动换行", (32, 44, 174, 68), (101,), True, False, checked)
    snap = desktop.Snapshot(0, "交互测试", 0, rect, (box,), jpeg, monotonic())
    return watch.Frame(1 + int(checked), snap.created, True, jpeg, snap.text, snap, rect, snap.title)


def verify():
    stats = {}
    steps = []
    prompt = "如果自动换行未勾选，请按控件编号帮我勾选它。若已经勾选，只回复已开启。"

    for checked in (False, True):
        frame = fixture(checked)
        result = []
        start = monotonic()

        def event(kind, value, checked=checked, start=start, result=result):
            if kind == "chunk":
                if checked:
                    stats.setdefault("first_token_ms", round((monotonic() - start) * 1000))
            else:
                result.append((kind, value))

        deep_model.run(frame, (), prompt, [], steps, True, Event(), event)
        if len(result) != 1:
            raise ValueError("incomplete decision")
        kind, value = result[0]
        if not checked:
            if kind != "proposal" or value.action != {"type": "click", "id": 1}:
                raise ValueError("wrong proposal")
            steps.append(value.summary)
            stats["proposal_ms"] = round((monotonic() - start) * 1000)
        else:
            if kind != "finish" or "已开启" not in value:
                raise ValueError("wrong verification")
            stats["verification_ms"] = round((monotonic() - start) * 1000)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        required=True,
        action="store_true",
        help="Billable DeepSeek calls. No desktop or device access.",
    )
    parser.parse_args()
    try:
        print(json.dumps({"ok": True, **verify()}))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": type(exc).__name__,
                    "detail": str(exc)
                    if type(exc) is ValueError or isinstance(exc, deep_model.ProviderError)
                    else "see API and adapter checks",
                }
            )
        )
        sys.exit(1)
