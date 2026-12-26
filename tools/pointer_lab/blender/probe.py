"""专用 Blender 后台原生工具探针。不会连接已有进程、传入用户作品或读取用户设置。"""

import json
import os
from pathlib import Path
import shutil
import subprocess


def _run_host(cold):
    """只向新子进程传递固定参数。超时由 subprocess.run 回收本次子进程。"""
    if os.name != "nt":
        raise RuntimeError("本脚本只在 Windows 无窗口进程下验证")
    script = Path(__file__).resolve().with_name("host.py")
    root = script.parents[3] / "build" / "tmp" / "pointer-lab-blender"
    blender = shutil.which("blender.exe", path=os.environ["PATH"])
    if not blender:
        raise RuntimeError("需要 PATH 内已安装的 Blender 5.2.5")
    if root.resolve() != root:
        raise RuntimeError("实验目录不允许重定向")
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise RuntimeError("要求专用空目录")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "BLENDER_"))}
    for key in ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR",
                "BLENDER_USER_RESOURCES", "BLENDER_USER_CONFIG", "BLENDER_USER_EXTENSIONS",
                "BLENDER_USER_DATAFILES", "BLENDER_USER_SCRIPTS"):
        env[key] = str(root)
    args = [blender, "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
            "-noaudio", "--threads", "1", "--python-exit-code", "2", "--python", str(script)]
    if cold:
        args.extend(["--", "cold-undo"])
    result = subprocess.run(args, env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
                            timeout=45)
    rows = [line.removeprefix("POINTER_HOST ") for line in result.stdout.splitlines()
            if line.startswith("POINTER_HOST ")]
    if result.returncode or len(rows) != 1:
        errors = [line for line in (result.stderr + result.stdout).splitlines() if line.startswith("RuntimeError:")]
        raise RuntimeError(f"后台 Blender 验证中止 {result.returncode} {errors[-1:]}")
    return json.loads(rows[0])


def probe():
    """分开检验已初始化的历史和新进程的首次编辑，避免前一组的基点掩盖缺失。"""
    report = _run_host(False)
    report["cold_history"] = _run_host(True)
    return report


if __name__ == "__main__":
    report = probe()
    print(json.dumps(report))
    if not report["history"]["verified"]:
        raise SystemExit(1)
