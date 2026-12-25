"""构造分片事件与模型流式应答。"""

import asyncio
import json
import httpx


def event(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\r\n\r\n").encode()


def token(text):
    return event({"choices": [{"delta": {"content": text}}]})


DONE = b"data: [DONE]\n\n"


class Pieces(httpx.AsyncByteStream):
    closed = False

    def __init__(self, *pieces):
        self.pieces = pieces

    async def __aiter__(self):
        for part in self.pieces:
            if part is None:
                await asyncio.sleep(4)
            else:
                yield part

    async def aclose(self):
        self.closed = True
