"""按会话创建和回收语音设备，工厂之间不共享话轮。"""

from nowtime.application.ports.registry import resolve


class FinalText(str):
    """普通文字定稿附带本机时序证据。按字符串交付时只保留用户原话。"""

    covers_onset: bool

    def __new__(cls, text, *, covers_onset):
        """标明识别结果是否包含最后一次起声后的词元。"""
        value = super().__new__(cls, text)
        value.covers_onset = covers_onset
        return value


def NativeAudio(*args, **kwargs):
    """建立原生模式麦克风输入。"""
    return resolve("native_audio")(*args, **kwargs)


def DeepAudio(*args, **kwargs):
    """建立双工模式的流式语音输入。"""
    return resolve("deep_audio")(*args, **kwargs)


def TurnAudio(*args, **kwargs):
    """在启用停顿预判时创建独立检测器。"""
    return resolve("turn_audio")(*args, **kwargs)
