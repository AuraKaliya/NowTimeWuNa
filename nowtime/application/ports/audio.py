"""按会话创建和回收语音设备，工厂之间不共享话轮。"""

from nowtime.application.ports.registry import resolve


def NativeAudio(*args, **kwargs):
    """建立原生模式音频输入输出。"""
    return resolve("native_audio")(*args, **kwargs)


def DeepAudio(*args, **kwargs):
    """建立双工模式的流式语音输入。"""
    return resolve("deep_audio")(*args, **kwargs)


def TurnAudio(*args, **kwargs):
    """在启用停顿预判时创建独立检测器。"""
    return resolve("turn_audio")(*args, **kwargs)


def DeepSpeaker(*args, **kwargs):
    """按本轮语音偏好建立朗读队列。"""
    return resolve("speaker")(*args, **kwargs)
