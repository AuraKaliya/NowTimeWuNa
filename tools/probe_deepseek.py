"""Opt-in capability checks with fixed, non-user fixtures. No playback or device access."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nowtime.adapters.models.live.wire import DirectConnection  # noqa: E402
from nowtime.paths import LIBRARY_ROOT  # noqa: E402

API = "https://api.deepseek.com"
MODEL = "deepseek-flash"
PUBLIC_SAMPLE = "7d93384ca14702cc584a7a33fe2fed92e89e708549161cb12ea38c916882103b"


def fixture():
    audio = (ROOT / "build/voice-asr-test.wav").read_bytes()
    if hashlib.sha256(audio).hexdigest() != PUBLIC_SAMPLE:
        raise ValueError("Unknown fixture")
    return audio


def wav_prefix(data):
    dest = io.BytesIO()
    with wave.open(io.BytesIO(data)) as original, wave.open(dest, "wb") as out:
        out.setparams(original.getparams())
        out.writeframes(original.readframes(64000))
    return base64.b64encode(dest.getvalue()).decode("ascii")


def image_data(color):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), color).save(buf, "PNG")
    return {
        "type": "image_url",
        "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        },
    }


def movie():
    """用本机 FFmpeg 生成纯色测试片段，不读取用户视频。"""
    folder = LIBRARY_ROOT / "ffmpeg"
    executable = next(folder.glob("*/bin/ffmpeg.exe"), None) or shutil.which("ffmpeg.exe")
    if not executable:
        raise FileNotFoundError("请在三方库根目录的 ffmpeg/<版本>/bin 或 PATH 中安装 ffmpeg.exe")
    out = subprocess.run(
        [
            str(executable),
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x96:d=1:r=2",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        timeout=6,
    )
    return "data:video/mp4;base64," + base64.b64encode(out.stdout).decode("ascii")


def payload(content, **params):
    return {
        "model": MODEL,
        "stream": False,
        "max_tokens": 50,
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": content}],
        **params,
    }


def ms(start):
    return round(1000 * (time.monotonic() - start))


def check_sse(client, visual, model=MODEL):
    inputs = "只回复以下短句，不要加解释。实时交互测试成功。"
    extras = {}
    if visual:
        inputs = [
            {
                "type": "text",
                "text": "依次看这两张纯色图片，仅调用 report_colors，根据实际图片返回两个英文颜色名称，均为小写。不输出其他文字。",
            },
            image_data("#00ff00"),
            image_data("#0000ff"),
        ]
        extras["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "report_colors",
                    "description": "Return the first and second color.",
                    "parameters": {
                        "type": "object",
                        "properties": {"first": {"type": "string"}, "second": {"type": "string"}},
                        "required": ["first", "second"],
                    },
                },
            }
        ]
    start = time.monotonic()
    with client.stream(
        "POST",
        "/chat/completions",
        json=payload(inputs, model=model, stream=True, max_tokens=140, **extras),
    ) as r:
        report = {"http": r.status_code}
        if not r.is_success:
            return report
        args = text = name = ""
        count = 0
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            row = line[5:].strip()
            if row == "[DONE]":
                report["done"] = True
                break
            item = json.loads(row)
            if not item.get("choices"):
                continue
            obj = item["choices"][0]
            delta = obj.get("delta") or {}
            if obj.get("finish_reason"):
                report["finish"] = obj["finish_reason"]
            if delta.get("tool_calls") or delta.get("content"):
                if not count:
                    report["first_delta_ms"] = ms(start)
                count += 1
                text += delta.get("content") or ""
                for part in delta.get("tool_calls", []):
                    fn = part.get("function") or {}
                    name += fn.get("name") or ""
                    args += fn.get("arguments") or ""
        report["chunks"] = count
        if visual:
            report["verified"] = name == "report_colors" and json.loads(args or "{}") == {
                "first": "green",
                "second": "blue",
            }
        else:
            report["verified"] = "实时交互测试成功" in text
        return report


async def ws_tts(auth):
    t = time.monotonic()
    uri = "wss://api.deepseek.com/v1/tools/tts?voice_id=stella&format=pcm"
    async with DirectConnection(
        uri, additional_headers=auth, proxy=None, compression=None, open_timeout=10, close_timeout=1
    ) as ws:
        result = {"ws_connected": True, "chunks": 0, "bytes": 0}
        for part in ("测试", "完成。"):
            await ws.send(json.dumps({"event": "text", "text": part}))
        await ws.send(json.dumps({"event": "finish_text"}))
        while True:
            message = await asyncio.wait_for(ws.recv(), timeout=12)
            if isinstance(message, bytes):
                if not result["chunks"]:
                    result["first_pcm_ms"] = ms(t)
                result["chunks"] += 1
                result["bytes"] += len(message)
            else:
                done = json.loads(message)
                result["verified"] = bool(
                    result["bytes"] and done.get("event") == "finish" and done.get("code") == "success"
                )
                return result


def compare_colors(client, model):
    # Reverse the same pair as a control, and score the actual answer instead of an HTTP status.
    results = []
    for pair in [("purple", "yellow"), ("yellow", "purple")]:
        content = [
            {
                "type": "text",
                "text": "这两张纯色图片依次是什么颜色？请只返回两个英文颜色名，以英文逗号分隔。",
            }
        ]
        content.extend(image_data(color) for color in pair)
        r = client.post("/chat/completions", json=payload(content, model=model))
        if not r.is_success:
            return {"http": r.status_code}
        reply = r.json()["choices"][0]["message"].get("content") or ""
        results.append(re.sub(r"[\s。.]", "", reply.lower()) == ",".join(pair))
    return {"http": 200, "matched_order": results, "verified": all(results)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--compare-colors", action="store_true")
    p.add_argument("--model", choices=[MODEL, "deepseek-v4-pro"], default=MODEL)
    args = p.parse_args()
    if not args.live:
        p.error("Explicit --live required; uses fixed fixtures and may incur API charges.")
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not re.fullmatch("[!-~]+", key):
        raise SystemExit("DEEPSEEK_API_KEY missing")
    headers = {"Authorization": "Bearer " + key}
    report = {
        "tested": datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": args.model,
        "checks": {},
    }

    def record(name, fn):
        start = time.monotonic()
        try:
            data = fn()
        except Exception as exc:
            data = {"error": type(exc).__name__}
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status:
                data["http"] = status
        data["elapsed_ms"] = ms(start)
        report["checks"][name] = data
        print(name, json.dumps(data), flush=True)

    with httpx.Client(
        base_url=API, headers=headers, timeout=20, follow_redirects=False, trust_env=False
    ) as client:

        def listing():
            r = client.get("/models")
            return (
                {
                    "http": r.status_code,
                    "models": [
                        i["id"]
                        for i in r.json().get("data", [])
                        if re.fullmatch(r"deepseek[-a-zA-Z0-9.]+", i.get("id", ""))
                    ],
                }
                if r.is_success
                else {"http": r.status_code}
            )

        def asr():
            r = client.post("/v1/tools/asr", files={"file": ("sample.wav", fixture(), "audio/wav")})
            if not r.is_success:
                return {"http": r.status_code}
            data = r.json()
            s = data.get("text", "")
            return {
                "http": r.status_code,
                "duration_ms": data.get("duration_ms"),
                "characters": len(s),
                "verified": ("monday" in s.lower() or "星期一" in s) and ("星期三" in s or "周三" in s),
            }

        def direct(part):
            r = client.post(
                "/chat/completions",
                json=payload([{"type": "text", "text": "简短描述这段媒体。"}, part], model=args.model),
            )
            return {"http": r.status_code, "accepted": r.is_success}

        if args.compare_colors:
            for model in (MODEL, "deepseek-v4-pro"):
                record(model, lambda model=model: compare_colors(client, model))
            report.pop("model")
            out = ROOT / "build" / "deepseek-colors.json"
            out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            return
        record("models", listing)
        record("text_sse", lambda: check_sse(client, False, args.model))
        if report["checks"]["text_sse"].get("http") not in (401, 402, 403, 429):
            record("two_images_and_function_sse", lambda: check_sse(client, True, args.model))
            record(
                "chat_input_audio",
                lambda: direct(
                    {
                        "type": "input_audio",
                        "input_audio": {"format": "wav", "data": wav_prefix(fixture())},
                    }
                ),
            )
            record(
                "chat_video_url", lambda: direct({"type": "video_url", "video_url": {"url": movie()}})
            )
            if args.model == MODEL:
                record("file_asr", asr)
                record("tts_websocket", lambda: asyncio.run(ws_tts(headers)))
            else:
                record("single_image", lambda: direct(image_data("#0044ff")))
    out = (
        ROOT / "build" / ("deepseek-capabilities.json" if args.model == MODEL else "deepseek-pro.json")
    )
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
