"""One GPU vision process per explicitly selected local session, with no global endpoint reuse."""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import threading
from pathlib import Path
from time import monotonic

import httpx
import win32api
import win32con
import win32job

from nowtime.paths import PATHS
from nowtime.paths import LIBRARY_ROOT
from nowtime.adapters.models.compatible import LOCAL_VISION
from nowtime.core.profiles import ProviderError

HOST, PORT = "127.0.0.1", 18327
ALIAS = LOCAL_VISION.model
URL = f"http://{HOST}:{PORT}"
_room_slot = threading.Lock()


def _paths(library, model_root):
    """分开定位 llama.cpp 运行库、模型权重和视觉投影文件。"""
    bin_dir = library / "llama.cpp" / "b13693-cuda13.5"
    model_dir = model_root / "Qwen3-VL" / "2B-Instruct-GGUF-52d6c8ff"
    exe = bin_dir / "llama-server.exe"
    model = model_dir / "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
    projector = model_dir / "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
    return exe, model, projector, bin_dir / "ggml-cuda.dll", bin_dir / "cudart64_13.dll"


def available(library=LIBRARY_ROOT, model_root=PATHS.vision_models):
    """仅检查本地文件是否齐全，不启动服务。"""
    if PATHS.installed and "vision" not in PATHS.features:
        return False
    return all(path.is_file() for path in _paths(library, model_root))


def command(library=LIBRARY_ROOT, check=False, *, model_root=PATHS.vision_models):
    """核实文件和监听端口后生成本机视觉服务启动参数。"""
    exe, model, projector, *_ = _paths(library, model_root)
    if not available(library, model_root):
        raise RuntimeError("请在安装程序中安装或修复本机视觉。" if PATHS.installed else "Run tools/install_local_vision.ps1 first.")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind((HOST, PORT))
        except OSError:
            raise RuntimeError(f"Port {PORT} unavailable. No existing service was contacted.") from None
    return [
        str(exe),
        "--model",
        str(model),
        "--mmproj",
        str(projector),
        "--alias",
        ALIAS,
        "--host",
        HOST,
        "--port",
        str(PORT),
        "--device",
        "CUDA0",
        "--gpu-layers",
        "all",
        "--mmproj-device",
        "CUDA0",
        "--ctx-size",
        "8192",
        "--parallel",
        "1",
        "--threads",
        "4",
        "--fit",
        "off",
        "--image-max-tokens",
        "1024",
        "--cache-ram",
        "0",
        "--no-cache-prompt",
        "--no-ui",
        "--no-slots",
        "--offline",
        "--cors-origins",
        URL,
        "--timeout",
        "45",
        "--jinja",
        "--reasoning",
        "off",
        *(["--seed", "42", "--verbosity", "4"] if check else ["--log-disable"]),
    ]


def environment():
    # No inherited API keys, llama argument overrides or unrelated CUDA DLLs.
    keys = ("SystemRoot", "WINDIR", "USERPROFILE", "ProgramData", "ComSpec", "SystemDrive")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
    tmp = PATHS.cache / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env["TMP"] = env["TEMP"] = str(tmp)
    env["CUDA_CACHE_PATH"] = str(tmp / "nowtime-vlm-cuda")
    return env


def _owns_listener(pid):
    """Check the Windows IPv4 listener table before contacting even the health endpoint."""
    # MIB_TCPTABLE_OWNER_PID is a DWORD count and six DWORDs per row.
    size = ctypes.c_uint32()
    table = ctypes.windll.iphlpapi.GetExtendedTcpTable
    buf = None
    for _ in range(3):
        status = table(buf, ctypes.byref(size), 0, socket.AF_INET, 3, 0)
        if status == 122:  # ERROR_INSUFFICIENT_BUFFER, including concurrent listener changes
            buf = (ctypes.c_uint32 * (size.value // 4 + 1))()
            continue
        if status or buf is None or 1 + 6 * buf[0] > len(buf):
            break
        address = int.from_bytes(socket.inet_aton(HOST), "little")
        return any(
            buf[i + 1] == address and buf[i + 2] & 0xFFFF == socket.htons(PORT) and buf[i + 5] == pid
            for i in range(1, 1 + 6 * buf[0], 6)
        )
    return False


def _attach(job, pid):
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
    try:
        win32job.AssignProcessToJobObject(job, handle)
    finally:
        handle.Close()


class Managed:
    """Warm a single room asynchronously. Never attach to an existing server or auto-restart."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error = "本机视觉服务已停止，请重新开启会话。"
        self._thread = None
        self._pid = None

    def start(self):
        with self._lock:
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._run, daemon=True, name="NowTime Qwen3-VL")
                self._thread.start()

    def ensure(self, stop: threading.Event):
        """Only called by decision workers. A cancelled wait may not dispatch a request."""
        if stop.is_set() or self._stop.is_set():
            raise ProviderError(self._error)
        self.start()
        while not self._ready.wait(0.025):
            if stop.is_set() or self._stop.is_set():
                break
        pid = self._pid
        if not pid or not _owns_listener(pid) or stop.is_set() or self._stop.is_set():
            raise ProviderError(self._error)

    def close(self):
        self._stop.set()
        self._ready.set()

    def wait_closed(self, timeout=2.0):
        with self._lock:
            worker = self._thread
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    def _run(self):
        # A replacement room may open before the previous room's asynchronous close
        # releases the port. Only wait on our own worker, never another port owner.
        if not _room_slot.acquire(timeout=1.2):
            self._error = "前一个本机视觉会话还在运行，请稍后重试。"
            self._ready.set()
            return
        try:
            if not self._stop.is_set():
                self._serve()
        finally:
            _room_slot.release()

    def _serve(self):
        job = server = None
        try:
            if LOCAL_VISION.base_url != URL + "/v1" or LOCAL_VISION.key_env:
                raise RuntimeError("Invalid local endpoint")
            if not available():
                self._error = "请先运行 tools/install_local_vision.ps1 安装本机视觉模型。"
                return
            # Winsock can briefly retain a binding after a job has fully exited.
            for attempt in range(9):
                try:
                    cmd = command()
                    break
                except RuntimeError:
                    if attempt == 8 or self._stop.wait(0.05):
                        self._error = "本机视觉端口不可用。请关闭独立服务后重新打开会话。"
                        return
            if self._stop.is_set():
                return
            job = win32job.CreateJobObject(None, "")
            server = subprocess.Popen(
                cmd,
                cwd=Path(cmd[0]).parent,
                env=environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            _attach(job, server.pid)
            deadline = monotonic() + 60
            with httpx.Client(
                base_url=URL, timeout=0.5, trust_env=False, follow_redirects=False
            ) as client:
                while not self._stop.wait(0.08):
                    if server.poll() is not None or monotonic() > deadline:
                        raise RuntimeError("Not ready")
                    if not _owns_listener(server.pid):
                        continue
                    try:
                        if not client.get("/health").is_success:
                            continue
                        models = client.get("/v1/models").json()["data"]
                    except httpx.HTTPError:
                        continue
                    if not any(row["id"] == ALIAS for row in models):
                        raise RuntimeError("Unexpected model")
                    self._pid = server.pid
                    self._ready.set()
                    break
            while not self._stop.wait(0.1) and server.poll() is None:
                pass
        except Exception:
            self._error = "本机视觉启动失败，请检查 CUDA、显存和模型安装。"
        finally:
            self._pid = None
            self._ready.set()
            if job is not None:
                job.Close()
            if server is not None:
                if server.poll() is None:
                    server.terminate()
                server.wait(2)
