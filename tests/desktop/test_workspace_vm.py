"""不接触真实会话或 Hyper-V 的独立工作端测试。"""
from threading import Event
from unittest.mock import MagicMock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

from nowtime.adapters.windows import workspace_vm as vm
from nowtime.core.observation import DesktopError
from nowtime.paths import PATHS, active_paths, guest_paths

_ID = UUID("dc5540b2-9a1e-47f5-91ba-14a347f2c29a")


class EnvironmentTests(TestCase):
    def test_explicit_console(self):
        """主桌面和来宾配置隔离，空编号、远程会话及混合模式均不得建立来宾。"""
        guest = guest_paths(PATHS, 7, 7)
        self.assertTrue(guest.guest)
        self.assertEqual(guest.work_session, 7)
        self.assertNotEqual(guest.data, PATHS.data)
        self.assertNotEqual(guest.instance, PATHS.instance)
        for a,b in ((0,0),(1,2),(0xffffffff,0xffffffff),(True,True)):
            with self.assertRaises(ValueError):
                guest_paths(PATHS, a, b)
        for args in (["--vm-agent", "--workspace-agent"], ["--vm-agent=1"], ["--vm-agent","--work-session","2"]):
            with self.assertRaises(ValueError):
                active_paths(PATHS, args)

    def test_target(self):
        """只认明确指定的 VM，禁止匿名监听、回环、父分区以及 GUID 模板。"""
        for item in ("", 1, "127.0.0.1", _ID.hex, str(_ID)+" ", "36bd0c5c-7276-4223-88ba-7d03b654c568",
                     "00000001-facb-11e6-bd58-64006a7986d3", *map(str,vm.RESERVED)):
            with self.subTest(item=item), self.assertRaises(DesktopError):
                vm.target_id(item)
        self.assertEqual(vm.target_id(str(_ID).upper()), _ID)
        addr = vm._address(_ID)
        self.assertEqual(len(addr), 36)
        self.assertEqual(addr[4:20], _ID.bytes_le)
        self.assertEqual(addr[20:], vm.SERVICE.bytes_le)
        vm._verify_remote(addr, _ID)
        for bad in (addr[:35],b"abcd"+addr[4:],vm._address(vm.PARENT),vm._address(vm.CHILDREN)):
            with self.assertRaises(DesktopError):
                vm._verify_remote(bad, _ID)

    def test_guest_requires_live_pair(self):
        """系统报告在来宾内也不足以取得输入授权，断联直接撤销。"""
        with patch.object(vm, "guest_console", return_value=_ID), patch.object(vm,"_live",None):
            with self.assertRaises(DesktopError):
                vm.assert_guest(3)
            link=Mock()
            bound=vm._Guest(link, _ID, 3, Event())
            vm.assert_guest(3)
            with self.assertRaises(DesktopError):
                vm.assert_guest(2)
            with self.assertRaises(DesktopError):
                vm._Guest(Mock(), _ID, 3, Event())
            with patch.object(vm,"guest_console",return_value=vm.SERVICE):
                with self.assertRaises(DesktopError):
                    vm.assert_guest(3)
            bound.stop.set()
            with self.assertRaises(DesktopError):
                vm.assert_guest(3)
            bound.close()
            link.close.assert_called_once()
            with self.assertRaises(DesktopError):
                vm.assert_guest(3)

    def test_no_downgrade(self):
        """当专用环境不符时不能回到普通 WTS 或本机通信。"""
        with patch.object(vm,"PATHS",SimpleNamespace(guest=False,installed=False,work_session=None)), \
                patch.object(vm,"_connect") as start, self.assertRaises(DesktopError):
            vm.connect("A"*32,Event())
        start.assert_not_called()

    def test_buffered_bytes_cannot_mask_disconnect(self):
        """后续心跳尚未消费时对端断开，检查仍要先看到 EOF。"""
        socket = Mock()
        socket.recv.side_effect = [b"previous", BlockingIOError(), b"more", b""]
        stream = vm._Stream(socket, Mock())
        stream.check()
        self.assertEqual(stream.recv(3), b"pre")
        with self.assertRaises(DesktopError):
            stream.check()

    def test_inbox_capacity(self):
        """有界读到暂不可用，过量尾包不占用无界内存。"""
        sock = Mock()
        sock.recv.return_value = bytes(65536)
        stream = vm._Stream(sock, Mock())
        with self.assertRaises(DesktopError):
            stream.check()
        self.assertEqual(len(stream._pending), 2**21)

    def test_host_only_accepts_selected_child(self):
        """来宾的服务源端口不固定，另一个来宾即便先连也拿不到挑战。"""
        other = UUID("9eb96af8-3225-4f05-8c35-8f861634338d")
        listener, accepted = MagicMock(), Mock()
        attempts = iter(((104, other), (105, _ID)))
        calls = []

        def native(name, sock, addr, length):
            """模拟内核的来宾来源信息。"""
            if name == "bind":
                calls.append((name, addr, length))
                return 0
            fd, peer = next(attempts)
            addr.raw = vm._address(peer)[:20] + other.bytes_le
            return fd

        listener.__enter__.return_value = listener
        with patch.object(vm, "_native", side_effect=native), patch.object(vm, "_wait"), \
                patch.object(vm, "_socket", side_effect=[listener, accepted]) as sockets, \
                patch.object(vm.socket, "close") as close:
            stream = vm._accept(_ID, Event())
        self.assertEqual(calls, [("bind", vm._address(vm.CHILDREN), 36)])
        self.assertIs(stream.socket, accepted)
        sockets.assert_called_with(105)
        close.assert_called_once_with(104)

    def test_guest_only_dials_parent(self):
        """连接可写仍须确认套接字错误状态，不能变更为另一个目标。"""
        for error in (0, 10061):
            pending = OSError()
            pending.winerror = 10035
            sock = Mock()
            sock.getsockopt.return_value = error
            with patch.object(vm, "_socket", return_value=sock), patch.object(vm, "_wait"), \
                    patch.object(vm, "_native", side_effect=pending) as native:
                if error:
                    with self.assertRaises(DesktopError):
                        vm._connect(Event(), _ID, 8)
                    sock.close.assert_called_once()
                else:
                    self.assertIs(vm._connect(Event(), _ID, 8).socket, sock)
                native.assert_called_once_with("connect", sock, vm._address(vm.PARENT), 36)

    def test_host_role_and_registration(self):
        """服务仅在活动主控使用。名称不匹配时禁止监听。"""
        with patch.object(vm, "_console", return_value=2), patch.object(vm, "_read") as read:
            read.return_value = "other"
            with self.assertRaises(DesktopError):
                vm.host_ready()
            read.return_value = "NowTime Workspace"
            vm.host_ready()
            with patch.object(vm, "PATHS", SimpleNamespace(guest=True, installed=False, work_session=2)), \
                    self.assertRaises(DesktopError):
                vm.host_ready()

    def test_pair_failure_closes_stream(self):
        """未配对的传输立即释放，主界面可以安全再次发起。"""
        stream=Mock()
        with patch.object(vm,"host_ready"),patch.object(vm,"_accept",return_value=stream), \
                patch.object(vm,"_pair",side_effect=DesktopError("failed")),self.assertRaises(DesktopError):
            vm.accept("B"*32,_ID,Event())
        stream.close.assert_called_once()
