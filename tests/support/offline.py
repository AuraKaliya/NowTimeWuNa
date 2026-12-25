"""为独立测试替换模型输出并阻止实际 HTTP 请求。"""

import os
from contextlib import contextmanager
from unittest.mock import patch
from nowtime.adapters.windows import foreground as desktop
from nowtime.adapters.models import compatible as providers


def mock(provider, messages, stop):
    if messages[0]["content"] == desktop.ACTION_PROMPT:
        content = messages[-1]["content"]
        text = content[0]["text"] if isinstance(content, list) else content
        if '"名称":"clicked"' in text.split("本次观察数据：")[-1]:
            yield '{"type":"done","text":"测试按钮已点击。"}'
        else:
            yield '{"type":"click","id":1}'
    else:
        yield "你好，"
        yield "NowTime。"


@contextmanager
def offline():
    # Fail closed even if the application changes how it imports stream().
    with (
        patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
        patch.object(providers, "stream", mock),
        patch(
            "httpx.AsyncClient.send", side_effect=AssertionError("offline HTTP forbidden")
        ) as transport,
    ):
        yield
        transport.assert_not_called()
