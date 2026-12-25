"""文本流、工具推理及双向模型连接。"""

from nowtime.application.ports.registry import resolve


def stream(provider, messages, stop):
    """只把请求和本次停止信号交给服务实现。"""
    return resolve("models").stream(provider, messages, stop)


def Wire(*args, **kwargs):
    """为当前原生会话创建独立连接。"""
    return resolve("wire")(*args, **kwargs)


def probe(provider, messages, stop):
    """显式请求时检查目标服务，不把临时凭证放入会话。"""
    return "".join(stream(provider, messages, stop))
