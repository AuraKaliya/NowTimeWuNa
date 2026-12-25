"""提供受控的原生协议回环端点与报文。"""

import json
import queue
import threading
import time
from contextlib import contextmanager
from unittest.mock import patch
from websockets.sync.server import serve
from nowtime.adapters.models.live import protocol as native_protocol
from nowtime.adapters.models.live.protocol import Engine


FAKE = "wire-fixture-only"


MEDIA = {
    "input.audio.append",
    "input.video.append",
    "input_audio_buffer.append",
    "input_image_buffer.append",
}


def kind(packet):
    return packet.get("type") or packet.get("event_type")


def send(ws, packet):
    ws.send(json.dumps(packet, ensure_ascii=False))


def take(ws, *, skip_media=False):
    deadline = time.monotonic() + 3
    while True:
        packet = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
        if not skip_media or kind(packet) not in MEDIA:
            return packet


@contextmanager
def loopback(process_request=None):
    peers = queue.Queue()

    def handler(ws):
        peers.put(ws)
        ws.wait_closed()

    with serve(
        handler, "127.0.0.1", 0, process_request=process_request, compression=None, close_timeout=1
    ) as server:
        host, port = server.socket.getsockname()
        assert host == "127.0.0.1"
        address = f"ws://127.0.0.1:{port}/test"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with (
            patch.object(Engine, "endpoint", return_value=address),
            patch.object(native_protocol, "setting", return_value=FAKE),
        ):
            yield peers
    thread.join(2)
    assert not thread.is_alive()
