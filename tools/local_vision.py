"""Start a foreground-only CUDA server or verify it with synthetic images."""

import argparse
import base64
import io
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nowtime.adapters.models import compatible as providers  # noqa: E402
from nowtime.adapters.vision.local_vision import ALIAS, URL, command, environment  # noqa: E402
from nowtime.paths import LIBRARY_ROOT, MODEL_ROOT  # noqa: E402


def synthetic_question(left, right):
    image = Image.new("RGB", (512, 256), left)
    image.paste(right, (256, 0, 512, 256))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Which color is on the left? Reply RED or BLUE, one word."},
                {"type": "image_url", "image_url": {"url": url}},
            ],
        }
    ]


def probe_server(server):
    # Suppress llama.cpp logs. Keep anonymous counters, never record model inputs or replies.
    gpu = threading.Event()

    def inspect_startup():
        layers = vision = False
        for line in server.stdout:
            if re.search(rb"offloaded ([1-9]\d*)/\1 layers to GPU", line):
                layers = True
            if b"mtmd_backends: using CUDA0 backend" in line:
                vision = True
            if layers and vision:
                gpu.set()

    monitor = threading.Thread(target=inspect_startup, daemon=True)
    monitor.start()
    started = time.monotonic()
    with httpx.Client(base_url=URL, timeout=1.0, trust_env=False, follow_redirects=False) as client:
        while time.monotonic() - started < 90:
            if server.poll() is not None:
                raise RuntimeError(f"llama-server failed to start (exit {server.returncode}).")
            try:
                response = client.get("/health")
                if response.is_success:
                    if not gpu.wait(3):
                        raise RuntimeError("Incomplete CUDA offload. Check the NVIDIA driver.")
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        else:
            raise RuntimeError("CUDA offload or local health check failed.")
        models = client.get("/v1/models").json()["data"]
        if not any(item["id"] == ALIAS for item in models):
            raise RuntimeError("Unexpected model ID.")
    print(f"CUDA offload verified. Ready after {time.monotonic() - started:.2f}s.")
    provider = providers.LOCAL_VISION
    if provider.base_url != URL + "/v1" or provider.key_env:
        raise RuntimeError("Unexpected local provider configuration.")
    for index, (a, b) in enumerate([("red", "blue"), ("blue", "red")], 1):
        messages = synthetic_question(a, b)
        start = time.monotonic()
        chunks = providers.stream(provider, messages, threading.Event())
        first = next(chunks, "")
        first_ms = (time.monotonic() - start) * 1000
        answer = first + "".join(chunks)
        if answer.strip().rstrip(".").lower() != a:
            raise RuntimeError(f"Unexpected answer on synthetic image {index}.")
        print(f"Image {index} passed. First chunk {first_ms:.0f} ms.")


def main():
    """使用项目路径或本次指定的目录启动服务并按需自检。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--library-root", type=Path, default=LIBRARY_ROOT)
    parser.add_argument("--model-root", type=Path, default=MODEL_ROOT)
    args = parser.parse_args()
    cmd = command(args.library_root.resolve(), args.check, model_root=args.model_root.resolve())
    with subprocess.Popen(
        cmd,
        cwd=Path(cmd[0]).parent,
        env=environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if args.check else subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if args.check else 0,
    ) as server:
        try:
            if args.check:
                probe_server(server)
            else:
                print(f"Starting {ALIAS} on {URL}/v1. Press Ctrl+C to stop.", flush=True)
                if server.wait():
                    raise RuntimeError("Check CUDA support and run with --check.")
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(10)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, providers.ProviderError) as exc:
        raise SystemExit(str(exc)) from None
