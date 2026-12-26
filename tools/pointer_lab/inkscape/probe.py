"""运行 Inkscape 自带的无窗 Python 解释器。只在内存里传递合成 SVG。"""
import json
import os
from pathlib import Path
import subprocess
import sys


def probe(root):
    """使用显式指定的安装目录，避免搜索 PATH 或连接已经打开的编辑器。"""
    if os.name != "nt":
        raise RuntimeError("该启动器只核验 Windows 安装")
    worker = Path(__file__).resolve().with_name("effect.py")
    python = Path(root).resolve(strict=True) / "bin" / "python.exe"
    temp = worker.parents[3] / "build" / "tmp" / "pointer-lab-inkex"
    if temp.resolve() != temp:
        raise RuntimeError("实验目录不能重定向")
    temp.mkdir(parents=True, exist_ok=True)
    if any(temp.iterdir()):
        raise RuntimeError("实验要求专用空目录")
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC")}
    env["PATH"] = str(python.parent) + ";" + os.environ["SYSTEMROOT"] + r"\System32"
    for key in ("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA",
                "INKSCAPE_PROFILE_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        env[key] = str(temp)
    child = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(worker)], cwd=temp, env=env,
                           capture_output=True, stdin=subprocess.DEVNULL, encoding="utf8", timeout=30,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    if child.returncode != 0:
        raise RuntimeError(f"inkex 探针失败 {child.returncode} {child.stderr[-550:]}")
    result = json.loads(child.stdout)
    if result["inkex"] != "1.4.0" or result["extension"] != "EffectExtension":
        raise RuntimeError("随附扩展运行时与已验证版本不符")
    return result


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("请提供 Inkscape 安装目录")
    print(json.dumps(probe(sys.argv[1])))
