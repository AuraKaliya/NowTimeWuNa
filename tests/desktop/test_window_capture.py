"""独立工作端单窗取景。测试仅用合成字节和模拟管道，不接触任何真实窗口。"""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

from PIL import Image

from nowtime.adapters.windows import foreground, input_focus, window, window_capture as cap, workspace_pipe, workspace_vm
from nowtime.adapters.windows.workspace_input import Binding
from nowtime.core.observation import DesktopError, FrameMoved


_RECT = (-930, 22, -890, 44)
_SOLID = bytes((255, 255, 255, 255)) * (40 * 22)
_MARKED = bytes((13, 23, 85, 255)) + _SOLID[4:]
_VM = UUID("b0cd9c67-4d19-4443-9c88-01ecd46e4ab5")


class Component(TestCase):
    """只检查内存中的构建工件，测试无需 SDK 或任何已编译程序。"""

    def setUp(self):
        """模拟本地文件及脚本生成的固定摘要顺序。"""
        self.exe = cap.ROOT / "build" / "NowTimeCapture.exe"
        self.stamp = self.exe.with_suffix(".sha256")
        self.source = cap.ROOT / "tools" / "capture" / "Capture.cpp"
        self.script = self.source.with_suffix(".ps1")
        files = self.files = {self.exe: b"exe", self.source: b"cpp", self.script: b"ps"}
        files[self.stamp] = " ".join(sha256(data).hexdigest() for data in files.values()).encode("ascii")
        self.enterContext(patch.object(Path, "is_file", lambda path: path in files))
        self.enterContext(patch.object(Path, "resolve", lambda path, **_: path))
        self.enterContext(patch.object(Path, "stat", lambda path: SimpleNamespace(st_size=len(files[path]))))
        self.enterContext(patch.object(Path, "open", lambda path, *args, **kwargs: BytesIO(files[path])))
        self.enterContext(patch.object(cap.subprocess, "Popen", side_effect=AssertionError("不得启动程序")))

    def test_verified(self):
        """仅自测通过且源码、脚本和程序仍一致时可用。"""
        self.assertTrue(cap.available())
        for path in tuple(self.files):
            original = self.files.pop(path)
            with self.subTest(name=path.name):
                self.assertFalse(cap.available())
                self.files[path] = b""
                self.assertFalse(cap.available())
                self.files[path] = b"x" * len(original)
                self.assertFalse(cap.available())
            self.files[path] = original
        self.assertTrue(cap.available())

    def test_unsafe_origin(self):
        """安装版本、重解析及不可访问的文件均不可用。"""
        with patch.object(cap, "PATHS", replace(cap.PATHS, installed=True)):
            self.assertFalse(cap.available())
        with patch.object(Path, "resolve", return_value=Path("other.exe")):
            self.assertFalse(cap.available())
        with patch.object(Path, "stat", side_effect=OSError("不可用")):
            self.assertFalse(cap.available())


class Scope(TestCase):
    """分别模拟持续观察和手势前核查使用同一份单窗授权。"""

    def setUp(self):
        """仅登记假目标和无输入效果的读取端，误入真实系统路径即失败。"""
        self.enterContext(patch.object(sys, "argv", ["nowtime", "--workspace-agent"]))
        self.enterContext(patch.object(cap, "PATHS", replace(cap.PATHS, work_session=8)))
        self.enterContext(patch.object(cap, "_active", None))
        self.helper = self.enterContext(patch.object(cap, "_helper", return_value=Path("sample.exe")))
        self.read = self.enterContext(patch.object(cap, "_read", return_value=_MARKED))
        self.guest_id = self.enterContext(patch.object(workspace_vm, "guest_console", return_value=_VM))
        self.route = self.enterContext(patch.object(input_focus, "current", return_value=input_focus.Routing(2, 2, 0)))
        self.rect = self.enterContext(patch.object(window, "_rect", return_value=_RECT))
        self.legacy = self.enterContext(patch.object(foreground, "_print_pixels",
                                                      side_effect=AssertionError("不能回退到工作进程取图")))
        b = self.binding = object.__new__(Binding)
        b.child, b.foreground, b.permit = 8, True, Event()
        b.source = SimpleNamespace(hwnd=17, pid=23, vision=True)
        b.options = SimpleNamespace(source=b.source)
        b.owner = (7000000000, "test")
        b.check_observation = Mock()

    def arm(self):
        """单独持有和释放本例许可。"""
        grant = cap.authorize(self.binding)
        self.addCleanup(grant.close)
        return grant

    def test_workspace_only(self):
        """普通桌面和独立调试程序都不启用辅助取景。"""
        self.legacy.side_effect = None
        for args in (["nowtime"], ["nowtime", "--work-session", "8"]):
            with self.subTest(args=args), patch.object(sys, "argv", args):
                self.assertIsNone(cap.authorize(self.binding))
                self.assertIs(foreground._client_pixels(17, _RECT), self.legacy.return_value)
        self.helper.assert_not_called()
        self.read.assert_not_called()

    def test_authorization(self):
        """不接收普通控件授权、不同会话及已安装版本的开发辅助程序。"""
        for installed, session, visual in ((True, 8, True), (False, None, True),
                                             (False, 9, True), (False, 8, False)):
            with (self.subTest(installed=installed, session=session, visual=visual),
                  patch.object(cap, "PATHS", replace(cap.PATHS, work_session=session, installed=installed)),
                  patch.object(self.binding, "foreground", visual), self.assertRaises(DesktopError)):
                cap.authorize(self.binding)
        with self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        self.helper.assert_not_called()
        self.read.assert_not_called()

    def test_guest(self):
        """来宾单窗打印超时也只走隔离进程。读图前后确认配对、授权及窗口。"""
        paths = SimpleNamespace(work_session=8, guest=True, installed=False)
        with patch.object(cap, "PATHS", paths), patch.object(sys, "argv", ["nowtime", "--vm-agent"]):
            with self.assertRaises(DesktopError):
                foreground._client_pixels(17, _RECT)
            self.arm()
            self.read.side_effect = [None, _MARKED]
            self.assertIsInstance(foreground._client_pixels(17, _RECT), Image.Image)
            self.assertEqual(self.binding.check_observation.call_count, 3)
            self.assertEqual(self.guest_id.call_count, 3)
            for mode, call in enumerate(self.read.call_args_list):
                packet = cap._REQUEST.unpack(call.args[1])
                self.assertEqual(packet, (b"NTW2", 8, 23, mode, 17, 7000000000, *_RECT, cap.os.getpid(),
                                          1, _VM.bytes_le))
            self.read.side_effect = None
            self.binding.check_observation.side_effect = [None, DesktopError("配对结束")]
            with self.assertRaises(DesktopError):
                foreground._client_pixels(17, _RECT)
            with self.assertRaises(DesktopError):
                foreground._client_pixels(18, _RECT)
            self.assertEqual(self.read.call_count, 3)
        self.legacy.assert_not_called()

    def test_guest_not_paired(self):
        """真实来宾路径未配对时，即使有工作端入口、会话号和本机标识也不得采集。"""
        paths = SimpleNamespace(work_session=8, guest=True, installed=False)
        with (patch.object(cap, "PATHS", paths), patch.object(sys, "argv", ["nowtime", "--vm-agent"]),
              patch.object(workspace_pipe, "PATHS", paths), patch.object(workspace_vm, "_live", None)):
            self.arm()
            self.binding.check_observation.side_effect = lambda: workspace_pipe.assert_child(8)
            with self.assertRaises(DesktopError):
                foreground._client_pixels(17, _RECT)
        self.read.assert_not_called()
        self.legacy.assert_not_called()

    def test_guest_id(self):
        """KVP 未提供、为空或采集期间改变，均拒绝且不尝试其它来源。"""
        paths = SimpleNamespace(work_session=8, guest=True, installed=False)
        with patch.object(cap, "PATHS", paths), patch.object(sys, "argv", ["nowtime", "--vm-agent"]):
            self.arm()
            self.guest_id.side_effect = [DesktopError("无法识别"), UUID(int=0), _VM, UUID(int=77)]
            for count in (0, 0, 1):
                with self.assertRaises(DesktopError):
                    foreground._client_pixels(17, _RECT)
                self.assertEqual(self.read.call_count, count)
        self.legacy.assert_not_called()

    def test_agent_mismatch(self):
        """工作端不能更换入口或环境借用另一种取景。"""
        for guest, args in ((False, ["--vm-agent"]), (True, ["--workspace-agent"]), (True, []),
                            (False, ["--workspace-agent", "--vm-agent"])):
            paths = SimpleNamespace(work_session=8, guest=guest, installed=False)
            with (self.subTest(args=args), patch.object(cap, "PATHS", paths),
                  patch.object(sys, "argv", ["nowtime", *args])):
                with self.assertRaises(DesktopError):
                    cap.authorize(self.binding)
                with self.assertRaises(DesktopError):
                    foreground._client_pixels(17, _RECT)
        self.arm()
        with patch.object(sys, "argv", ["nowtime"]), self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        self.legacy.assert_not_called()
        self.read.assert_not_called()

    def test_scope_changed(self):
        """不读其他窗口，选窗、配对和坐标变化均失效。"""
        self.arm()
        with self.assertRaises(DesktopError):
            foreground._client_pixels(18, _RECT)
        with patch.object(self.binding.options, "source", Mock()), self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        with patch.object(self.binding.source, "vision", False), self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        with self.assertRaises(FrameMoved):
            foreground._client_pixels(17, (0, 0, 40, 22))
        self.binding.check_observation.side_effect = DesktopError("断开")
        with self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        self.read.assert_not_called()

    def test_existing_capture(self):
        """采样遇到鼠标捕获时不认领输入，也不发布手势中间帧。"""
        self.arm()
        self.route.return_value = input_focus.Routing(17, 17, 17)
        with self.assertRaises(FrameMoved):
            foreground._client_pixels(17, _RECT)
        self.read.assert_not_called()

    def test_cross_turn(self):
        """关闭旧指令不能影响新指令，旧采样也不可用于新任务。"""
        first = self.arm()
        with self.assertRaises(DesktopError):
            cap.authorize(self.binding)
        first.close()
        second = self.arm()
        first.close()
        with self.assertRaises(DesktopError):
            first.sample(17, _RECT)
        self.assertIs(cap._active, second)
        self.read.assert_not_called()

    def test_same_client(self):
        """验证物理坐标、进程出生时间、消息尺寸及 BGR 顺序。"""
        self.arm()
        image = foreground._client_pixels(17, _RECT)
        self.assertEqual(image.size, (40, 22))
        self.assertEqual(image.getpixel((0, 0)), (85, 23, 13))
        self.assertEqual(image.getpixel((39, 21)), (255, 255, 255))
        packet = self.read.call_args.args[1]
        self.assertEqual(len(packet), 72)
        self.assertEqual(cap._REQUEST.unpack(packet), (b"NTW2", 8, 23, 0, 17, 7000000000, *_RECT,
                                                      cap.os.getpid(), 0, bytes(16)))
        self.assertEqual(self.binding.check_observation.call_count, 2)
        self.guest_id.assert_not_called()

    def test_private_change_during_graphics(self):
        """改用同窗图形采集后仍须通过图后敏感区检查才能编码。"""
        self.arm()
        self.read.side_effect = [None, _MARKED]
        with (patch.object(foreground, "_target", return_value=(23, "窗口")),
              patch.object(foreground, "_rect", return_value=_RECT),
              patch.object(foreground, "_scan", side_effect=[(), DesktopError("出现敏感字段")]) as scan,
              patch.object(foreground, "_jpeg") as encode, self.assertRaisesRegex(DesktopError, "敏感字段")):
            foreground._observe(Mock(), 17, True)
        self.assertEqual(scan.call_count, 2)
        self.assertEqual(self.read.call_count, 2)
        encode.assert_not_called()

    def test_move_during_print(self):
        """跨坐标系的帧不能被当作打印失败再读一次。"""
        self.arm()
        self.rect.side_effect = [_RECT, (-929, 22, -889, 44)]
        self.read.return_value = None
        with self.assertRaises(FrameMoved):
            foreground._client_pixels(17, _RECT)
        self.read.assert_called_once()

    def test_graphics_after_failure_black_or_uniform(self):
        """首选取景超时、纯黑或单色需换方法核对，成功后不来回切换。"""
        for first in (None, bytes(len(_SOLID)), _SOLID):
            with self.subTest(unavailable=first is None):
                grant = self.arm()
                self.read.reset_mock()
                self.read.side_effect = [first, _MARKED, _SOLID]
                self.assertEqual(foreground._client_pixels(17, _RECT).getpixel((0, 0)), (85, 23, 13))
                self.assertEqual(foreground._client_pixels(17, _RECT).getpixel((0, 0)), (255, 255, 255))
                self.assertEqual([cap._REQUEST.unpack(x.args[1])[3] for x in self.read.call_args_list], [0, 1, 1])
                grant.close()

    def test_empty_image_can_recover_in_same_grant(self):
        """无画面时丢弃整帧，同一授权恢复后再取有效图像。损坏报文仍须终止。"""
        self.arm()
        self.read.side_effect = [None, None, None, bytes(len(_SOLID)), _MARKED, _MARKED[:-1]]
        for _ in range(2):
            with self.assertRaises(FrameMoved):
                foreground._client_pixels(17, _RECT)
        self.assertEqual(foreground._client_pixels(17, _RECT).getpixel((0, 0)), (85, 23, 13))
        with self.assertRaises(DesktopError) as caught:
            foreground._client_pixels(17, _RECT)
        self.assertNotIsInstance(caught.exception, FrameMoved)
        self.legacy.assert_not_called()

    def test_missing_helper(self):
        """两类工作端均不允许在没有隔离进程时借用不可取消的主线程打印。"""
        self.helper.return_value = None
        for guest, arg in ((False, "--workspace-agent"), (True, "--vm-agent")):
            paths = SimpleNamespace(work_session=8, guest=guest, installed=False)
            with patch.object(cap, "PATHS", paths), patch.object(sys, "argv", ["nowtime", arg]):
                self.assertFalse(cap.available())
                with self.assertRaises(DesktopError):
                    cap.authorize(self.binding)
                with self.assertRaises(DesktopError):
                    foreground._client_pixels(17, _RECT)
        self.legacy.assert_not_called()
        self.read.assert_not_called()

    def test_agent_and_serial_deadline(self):
        """进程变化或观察线程长期占用时不继续等待，也不再启动采集。"""
        grant = self.arm()
        with patch.object(cap.os, "getpid", return_value=grant.agent + 1), self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        grant.serial = Mock()
        grant.serial.acquire.return_value = False
        with self.assertRaises(FrameMoved):
            foreground._client_pixels(17, _RECT)
        grant.serial.acquire.assert_called_once_with(timeout=cap._LIMIT)
        grant.serial.release.assert_not_called()
        self.read.assert_not_called()

    def test_no_image(self):
        """不完整图像、超长图像、双路径失败都不可作为图像证据。"""
        self.arm()
        for results in ([_MARKED[:-1]], [_MARKED + b"x"], [None, None], [None, bytes(len(_SOLID))]):
            self.read.side_effect = results
            with self.subTest(length=len(results)), self.assertRaises(DesktopError):
                foreground._client_pixels(17, _RECT)

    def test_late(self):
        """跨过任务期限的有效像素也不能发布。"""
        self.arm()
        with patch.object(cap, "monotonic", side_effect=[0, 0, 0, 2]), self.assertRaises(FrameMoved):
            foreground._client_pixels(17, _RECT)

    def test_cancelled_in_flight(self):
        """旧进程退出时的有效图像仍须检查授权，失败后禁止第二次采集。"""
        grant = self.arm()

        def cancelled(*_):
            grant.close()
            return _MARKED

        self.read.side_effect = cancelled
        with self.assertRaises(DesktopError):
            foreground._client_pixels(17, _RECT)
        self.read.assert_called_once()


class Process(TestCase):
    """独立验证固定路径、退出协议、取消和迟到进程的清理。"""

    def setUp(self):
        """不启动真实程序，替换所有平台操作。"""
        self.path = Path("build/NowTimeCapture.exe")
        self.helper = self.enterContext(patch.object(cap, "_helper", return_value=self.path))
        self.spawn = self.enterContext(patch.object(cap.subprocess, "Popen"))
        self.proc = MagicMock(returncode=0)
        self.spawn.return_value.__enter__.return_value = self.proc
        self.proc.poll.return_value = 0
        self.proc.communicate.return_value = (_MARKED, None)
        self.time = 0
        self.enterContext(patch.object(cap, "monotonic", lambda: self.time))

    def test_request(self):
        """不在进程参数中传图像、密钥或操作目标。"""
        with patch.dict(cap.os.environ, {"TEST_PRIVATE_KEY": "fake"}):
            self.assertEqual(cap._read(self.path, b"request", 1, Mock()), _MARKED)
        arguments, options = self.spawn.call_args
        self.assertEqual(arguments, ([str(self.path)],))
        self.assertNotIn("TEST_PRIVATE_KEY", options["env"])
        self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertIs(options["stderr"], subprocess.DEVNULL)
        self.proc.kill.assert_not_called()

    def test_invalid(self):
        """运行中程序路径改变，或出现无法理解的退出情况，一概不再采集。"""
        self.helper.return_value = None
        with self.assertRaises(DesktopError):
            cap._read(self.path, b"request", 1, Mock())
        self.spawn.assert_not_called()
        self.helper.return_value = self.path
        for status, raw, error in ((4, b"", FrameMoved), (3, b"unexpected", DesktopError),
                                   (2, b"", DesktopError), (-1, b"", DesktopError)):
            self.proc.returncode = status
            self.proc.communicate.return_value = (raw, None)
            with self.subTest(status=status), self.assertRaises(error):
                cap._read(self.path, b"request", 1, Mock())
        self.proc.returncode = 3
        self.assertIsNone(cap._read(self.path, b"request", 1, Mock()))

    def test_timeout(self):
        """无响应时终止本次辅助进程，并等待管道释放。"""
        self.proc.poll.return_value = None

        def delayed(*args, **kwargs):
            if args:
                self.time = 1.5
                raise subprocess.TimeoutExpired("capture", .04)
            return b"", None

        self.proc.communicate.side_effect = delayed
        self.assertIsNone(cap._read(self.path, b"request", 1, Mock()))
        self.proc.kill.assert_called_once()
        self.assertEqual(self.proc.communicate.call_count, 2)

    def test_waits_for_same_request(self):
        """分段轮询不会再次写入请求，多轮等待后只接收同一份结果。"""
        self.proc.communicate.side_effect = [subprocess.TimeoutExpired("capture", .04), (_MARKED, None)]
        self.assertEqual(cap._read(self.path, b"request", 1, Mock()), _MARKED)
        self.assertEqual([x.args for x in self.proc.communicate.call_args_list], [(b"request",), (None,)])
        self.proc.kill.assert_not_called()

    def test_cancellation(self):
        """心跳失效后只清理，等待中的命令不能再写一次请求。"""
        self.proc.poll.return_value = None
        self.proc.communicate.side_effect = [subprocess.TimeoutExpired("capture", .04), (b"", None)]
        revoked = Mock(side_effect=[None, None, DesktopError("撤销")])
        with self.assertRaises(DesktopError):
            cap._read(self.path, b"request", 1, revoked)
        self.proc.kill.assert_called_once()
        self.proc.communicate.assert_called_with(timeout=.25)
