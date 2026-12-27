"""已安装程序的独立入口。只接受私有解释器与本版本的只读路径快照。"""

import json
import os
import sys
import traceback
from pathlib import Path

APP = Path(__file__).resolve().parent


def prepare():
    """核实运行环境并把缓存、临时文件与 COM 生成物隔离在版本之外。"""
    layout = json.loads((APP / "layout.json").read_bytes())
    main = Path(layout["main"]).resolve()
    if (not sys.flags.isolated or Path(sys.executable).resolve().parent != main
            or any(not Path(p).resolve().is_relative_to(main) for p in sys.path)):
        raise RuntimeError("私有运行环境来源不一致。")
    sys.path.insert(0, str(APP))
    for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "NOWTIME_ASR_MODEL"):
        os.environ.pop(key, None)
    tmp = Path(layout["data"]) / "cache" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TMP"] = os.environ["TEMP"] = str(tmp)
    for channel in ("stdin", "stdout", "stderr"):
        if getattr(sys, channel) is None:
            setattr(sys, channel, open(os.devnull, "r" if channel == "stdin" else "w", encoding="utf-8"))
    import comtypes.client

    comtypes.client.gen_dir = None
    return layout


def check(layout, full):
    """离屏核实真实模块、资源和模型，禁止在自检时使用私人桌面、麦克风或外部服务。"""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    import live2d
    import pythoncom
    import playwright
    import win32api
    import sounddevice
    import onnxruntime
    import PySide6
    import nowtime
    from nowtime.bootstrap import create_application
    from nowtime.adapters import settings
    from nowtime.adapters.windows import foreground
    from nowtime.adapters.vision import local_vision
    from nowtime.adapters.vision.ocr import gpu_ocr
    from nowtime.application.ports import vision
    from nowtime.paths import PATHS, VERSION
    from nowtime.ui.controller import Companion

    app = create_application()
    if app.platformName() != "offscreen" or app.windowIcon().isNull():
        raise RuntimeError("Qt 平台或图标加载失败。")
    settings.validate_rig(settings.DEFAULT_MODEL)
    if Path(nowtime.__file__).resolve().parent.parent != APP or VERSION != layout["version"]:
        raise RuntimeError("应用来源不匹配。")
    with foreground._session():
        pass
    components = vision.capabilities()
    if any(components[name] != (name in layout["features"]) for name in components):
        raise RuntimeError("组件约定与实际不一致。")
    main = Path(layout["main"])
    modules = {module.__name__: str(Path(module.__file__).relative_to(main))
               for module in (PySide6, live2d, pythoncom, win32api, sounddevice, onnxruntime, playwright)}
    report = dict(version=VERSION, build=layout["build"], commit=layout["commit"], components=components,
                  isolated=True, private_modules=modules, python=sys.version.split()[0],
                  interpreter=Path(sys.executable).name, qt=app.platformName(), assets=True,
                  instance=PATHS.instance, ui_automation=True)
    if full:
        from nowtime.adapters.audio import voice, turn_audio

        recognizer = voice._load_model()
        detector = turn_audio.load_detector()
        report["speech"] = [type(recognizer).__name__, type(detector).__name__]
        live2d.enableLog(False)
        live2d.init()
        c = Companion(settings.Settings(), prefs_path=PATHS.cache / "diagnostic.json")
        try:
            c.escape.stop()
            state = c.commands.snapshot()
            c.commands.submit(state.session_id, "暂停")
            report["mode"] = c.commands.snapshot().mode
        finally:
            c.close()
        report["released"] = c.voice.wait_closed(2.0) and all(not worker.is_alive() for worker in c.threads)
        if not report["released"]:
            raise RuntimeError("工作线程尚未关闭。")
    return report


def main():
    """正常运行或执行显式自检，诊断结果不包含用户设置、凭据及画面。"""
    testing = len(sys.argv) == 3 and sys.argv[1] in {"--check", "--diagnose"}
    try:
        layout = prepare()
        if testing:
            result = check(layout, sys.argv[1] == "--diagnose")
            Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            return 0
        from nowtime.bootstrap import run

        return run()
    except Exception as error:
        if testing:
            trace = [(Path(frame.filename).name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)]
            Path(sys.argv[2]).write_text(json.dumps({"error": type(error).__name__, "trace": trace,
                "module": getattr(error, "name", None)}), encoding="utf-8")
        else:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, "启动失败，请检查安装位置并运行修复。", "NowTime", 16)
        return 1


if __name__ == "__main__":
    sys.exit(main())
