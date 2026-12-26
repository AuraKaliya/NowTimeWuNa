"""延迟装配各业务使用的具体实现，查询目录不创建会话和设备。"""


def actions():
    """登记两种应用和通用窗口，确定目标认领顺序。"""
    from nowtime.application.actions.execution import ActionDispatcher
    from nowtime.adapters.apps.explorer.handler import ExplorerHandler
    from nowtime.adapters.apps.browser.handler import BrowserChecklist, BrowserHandler
    from nowtime.adapters.apps.blender.handler import Blender
    from nowtime.adapters.windows.handler import WindowHandler, preview, prepare
    from nowtime.adapters.windows import foreground

    return ActionDispatcher(
        (ExplorerHandler(), BrowserHandler(), WindowHandler()),
        lambda snapshot, action: foreground.describe(snapshot, action), preview, prepare,
        plugins=(Blender(), BrowserChecklist()),
    )


def observation():
    """按需加载 foreground，保持原模块和类型身份。"""
    from nowtime.adapters.windows import foreground

    return foreground


def feed():
    """按需加载 Watch，保持原模块和类型身份。"""
    from nowtime.adapters.windows.watch import Watch

    return Watch


def browser():
    """按需加载 Browser，保持原模块和类型身份。"""
    from nowtime.adapters.apps.browser.session import Browser

    return Browser


def displays():
    """按需加载 displays，保持原模块和类型身份。"""
    from nowtime.adapters.windows import displays

    return displays


def models():
    """按需加载 compatible，保持原模块和类型身份。"""
    from nowtime.adapters.models import compatible

    return compatible


def tool_calls():
    """按需加载 tool_calls，保持原模块和类型身份。"""
    from nowtime.adapters.models import tool_calls

    return tool_calls


def wire():
    """按需加载 Wire，保持原模块和类型身份。"""
    from nowtime.adapters.models.live.wire import Wire

    return Wire


def settings():
    """按需加载 settings，保持原模块和类型身份。"""
    from nowtime.adapters import settings

    return settings


def events():
    """按需加载 qt_events，保持原模块和类型身份。"""
    from nowtime.ui import qt_events

    return qt_events


def native_audio():
    """按需加载 NativeAudio，保持原模块和类型身份。"""
    from nowtime.adapters.audio.pcm import NativeAudio

    return NativeAudio


def deep_audio():
    """按需加载 DeepAudio，保持原模块和类型身份。"""
    from nowtime.adapters.audio.streaming_asr import DeepAudio

    return DeepAudio


def turn_audio():
    """按需加载 TurnAudio，保持原模块和类型身份。"""
    from nowtime.adapters.audio.turn_audio import TurnAudio

    return TurnAudio


def speaker():
    """按需加载 DeepSpeaker，保持原模块和类型身份。"""
    from nowtime.adapters.models.deepseek.speech import DeepSpeaker

    return DeepSpeaker


def vision():
    """按需加载 local_vision，保持原模块和类型身份。"""
    from nowtime.adapters.vision import local_vision

    return local_vision


def ocr():
    """按需加载 gpu_ocr，保持原模块和类型身份。"""
    from nowtime.adapters.vision.ocr import gpu_ocr

    return gpu_ocr


def snapshot():
    """按需加载 observe_target，保持原模块和类型身份。"""
    from nowtime.adapters.windows.watch import observe_target

    return observe_target


def visual_regions():
    """只读定位与受限操作共享本机区域算法，本接口不暴露窗口输入。"""
    from nowtime.adapters.vision import visual_regions as regions

    return regions


def clear_visual_experience():
    """仅在用户给出清除指令时解析当前应用的经验库。"""
    from nowtime.adapters.windows.experience import Experience

    def clear(snapshot, active):
        """清除同一安装的各版本经验，不影响其它软件。"""
        return Experience.for_window(snapshot.hwnd, pid=snapshot.pid).clear(active=active)

    return clear


def exploration():
    """为本次授权的窗口组选择可核验的后台操作。"""
    from nowtime.adapters.apps.exploration import bind

    return bind


def configure():
    """登记惰性工厂。导入核心类型时无需加载 Windows、Qt 或设备驱动。"""
    from nowtime.application.ports.registry import configure as install

    install(
        actions=actions,
        exploration=exploration,
        visual_regions=visual_regions,
        clear_visual_experience=clear_visual_experience,
        observation=observation,
        feed=feed,
        browser=browser,
        displays=displays,
        models=models,
        tool_calls=tool_calls,
        wire=wire,
        settings=settings,
        events=events,
        native_audio=native_audio,
        deep_audio=deep_audio,
        turn_audio=turn_audio,
        speaker=speaker,
        vision=vision,
        ocr=ocr,
        snapshot=snapshot,
    )
