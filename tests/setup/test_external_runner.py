"""实测选择及证据反例。所有输入为内存数据，不打开桌面、设备或网络。"""

import asyncio
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests.actions import benchmark
from tests.runner import external


def _memory_file(path, *args, _open=Path.open, **kwargs):
    """只在内存里创建本轮测试文件，清单仍从磁盘只读加载。"""
    if path.name == "实测.json":
        return StringIO()
    return _open(path, *args, **kwargs)


class ExternalRunnerTests(unittest.TestCase):
    """分别约束资源、固定目标、请求数和实际终态。"""

    token = "a" * 64
    run_id = "1" * 32


    def test_user_input_interrupts_special_drivers(self):
        """窗口、文件专项的下一步以最早的输入时间为准，不能在用户停手后继续。"""
        from tests.desktop.fixtures import task_host, window
        from tests.apps.flows import virtual_mouse_flow as driver

        panel = Mock()
        fixture = window.WindowFixture()
        fixture.ours = Mock(return_value=True)
        fixture.hwnd = 7
        with (patch.dict(os.environ, {"NOWTIME_TEST_IDLE_STAMP": "91"}),
              patch.object(task_host, "Idle", return_value=Mock(last=92)),
              patch.object(window.gui, "PostMessage") as submit,
              patch.object(driver, "wait_qt") as wait):
            with self.assertRaises(task_host.Interrupted):
                driver.send(panel, "测试")
            with self.assertRaises(task_host.Interrupted):
                driver.until(lambda: True)
            with self.assertRaises(task_host.Interrupted):
                window.WindowFixture.spawn(fixture, 2)
            panel.go.click.assert_not_called()
            submit.assert_not_called()
            wait.assert_not_called()

    def test_no_mixed_real_retry(self):
        """需要复查的实测阻止重放，但允许独立的离线失败检查重新执行。"""
        from tests.runner import records

        sample = {"id": "test", "version": 2, "repeat": 1, "batches": [
            dict(level=1, ids=["rule"], kind="offline", typing=False),
            dict(level=4, ids=["DISC-01"], kind="daily", typing=False, requires_selection=True)]}
        with patch.object(records, "review", return_value=(sample, [dict(ok=False, passed=[])]*2, {})):
            retried = records.retry_targets("test")
        self.assertEqual(retried["batches"], sample["batches"][:1])
        self.assertEqual(retried["withheld"], ["DISC-01"])

    def test_resources(self):
        """专用应用与普通窗口调用同一入口，权限必须分别计算。"""
        for item in benchmark.library()["tasks"]:
            key = item["id"]
            needs = external.resources(key)
            self.assertIn("desktop", needs)
            self.assertNotIn("online", needs)
            self.assertEqual("apps" in needs, key.startswith(("FILE-", "WEB-", "BLEND-")) or key == "COOP-05")
        self.assertEqual(external.resources("FILE-001"), ["desktop", "apps"])
        self.assertEqual(external.resources("BLENDER-001"), ["apps"])
        self.assertEqual(external.resources("LIVE-001"), ["online"])
        self.assertEqual(external.resources("VISION-001"), ["device"])
        with self.assertRaises(ValueError):
            external.resources("PRO-01")

    def test_reject_out_of_scope(self):
        """任务重复、逆序、借用线上授权或篡改执行目标，必须在读取环境前拒绝。"""
        for kind, ids, typing in (("local", ["WIN-01", "WIN-01"], False), ("local", ["WIN-02", "WIN-01"], True),
                                  ("case", ["LIVE-001"], True), ("case", ["WIN-01"], False),
                                  ("local", ["LIVE-001"], False), ("local", ["DISC-01"], False)):
            with self.assertRaises(ValueError):
                external._binding(kind, ids, typing, self.token)
        library = external.cases()
        library["LIVE-001"]["targets"] = ["tests.other.unexpected"]
        with patch.object(external, "cases", return_value=library), self.assertRaises(ValueError):
            external._binding("case", ["LIVE-001"], False, self.token)

    def test_missing_blender_is_blocked(self):
        """应用未安装时不启动任何外部进程。"""
        binding = external._binding("case", ["BLENDER-001"], False, self.token)
        with (patch("shutil.which", return_value=None), patch("tests.runner.execute.run") as runner,
              self.assertRaisesRegex(external.Unavailable, "Blender")):
            external._case(binding, None)
        runner.assert_not_called()

    def test_preflight_and_run_failure_have_different_effects(self):
        """缺凭据未启动，已有一次请求后中止必须保留证据与用量。"""
        args = ("case", ["LIVE-001"], False, self.token)
        with (patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
              patch("tests.runner.execute.run") as runner, self.assertRaises(external.Unavailable)):
            external._case(external._binding(*args), None)
        runner.assert_not_called()

        def consumed(data):
            """模拟传输已经开始，随后驱动抛出异常。"""
            data["requests"] = 1
            return nullcontext()

        with (patch.dict(os.environ, {"DEEPSEEK_API_KEY": "synthetic"}),
              patch.object(external, "_greeting", consumed),
              patch("tests.runner.execute.run", side_effect=RuntimeError("不得保存异常原文")),
              patch.object(Path, "mkdir"), patch.object(Path, "open", _memory_file),
              patch.object(Path, "write_text") as save, patch.object(Path, "read_bytes") as read):
            read.side_effect = lambda: save.call_args.args[0].encode()
            ref = external.run_batch(*args)
            outcome = external.review_batch(*args, ref)
            self.assertNotIn("不得保存异常原文", save.call_args.args[0])
            self.assertEqual(outcome["requests"], 1)
            self.assertFalse(outcome["ok"])
            self.assertEqual(outcome["passed"], [])

    def test_active_input_never_grants_skip(self):
        """切入测试窗口后不允许继续其他批次。"""
        args = ("case", ["WATCH-001"], False, self.token)
        idle = Mock()
        idle.check.side_effect = RuntimeError("正在输入")
        with (patch("tests.runner.execute.run") as runner,
              patch.object(Path, "mkdir"), patch.object(Path, "open", _memory_file),
              patch.object(Path, "write_text") as save):
            external._case(external._binding(*args), idle)
            result = external._review_case(args[1][0], json.loads(save.call_args.args[0]))
            self.assertFalse(result["ok"])
            self.assertTrue(result["blocked"])
            runner.assert_not_called()

    def test_live_is_bounded(self):
        """在真实协议和内存传输之间最多允许一条固定的请求，其他正文不得发送。"""
        import httpx
        from nowtime.adapters.models import compatible

        data = {"requests": 0}
        raw = AsyncMock(return_value=httpx.Response(200, json={"choices": [
            {"message": {"content": "你好，NowTime。"}, "finish_reason": "stop"}]}))
        with (patch.dict(os.environ, {"DEEPSEEK_API_KEY": "synthetic"}),
              patch.object(httpx.AsyncHTTPTransport, "handle_async_request", raw), external._greeting(data)):
            async def request(text):
                """只传测试常量，按实际服务接口组包。"""
                return [s async for s in compatible._request(compatible.PRESETS[0], [{"role": "user", "content": text}])]

            greeting = "仅回复以下短语，不要引号。你好，NowTime。"
            with self.assertRaises(ValueError):
                asyncio.run(request("额外内容"))
            self.assertEqual(data["requests"], 0)
            self.assertTrue(asyncio.run(request(greeting)))
            with self.assertRaises(ValueError):
                asyncio.run(request(greeting))
            self.assertEqual(data["requests"], 1)
            self.assertEqual(raw.await_count, 1)

    def read(self, args, data, digest=None):
        """只替换证据文件，不替换选项、计划摘要或终态复核。"""
        raw = json.dumps(data).encode()
        ref = dict(run=self.run_id, sha256=digest or hashlib.sha256(raw).hexdigest())
        with patch.object(Path, "read_bytes", return_value=raw):
            return external.review_batch(*args, ref)

    def test_case_evidence(self):
        """同一专项的原始明细、请求计数与退出状态须一致。"""
        args = ("case", ["LIVE-001"], False, self.token)
        key = external.cases()["LIVE-001"]["targets"][0]
        data = {"绑定": dict(external._binding(*args), run=self.run_id), "requests": 1,
                "exit": 0, "checks": [[key, "passed"]], "已退出": True}
        self.assertEqual(self.read(args, data), dict(ok=True, passed=["LIVE-001"], requests=1, blocked=False))
        self.assertFalse(self.read(args, dict(data, 已退出=False))["ok"])
        self.assertTrue(self.read(args, dict(data, exit=2, checks=[]))["blocked"])
        for change in (dict(checks=[]), dict(requests=2), dict(requests=True), dict(requests=0)):
            with self.assertRaises(ValueError):
                self.read(args, dict(data, **change))
        with self.assertRaises(ValueError):
            self.read(args, data, "f" * 64)
        with self.assertRaises(ValueError):
            self.read((*args[:3], "b" * 64), data)

    def test_local_stops_and_retains_first_failure(self):
        """第一项出现真实干扰或失去终态证据，后续项不再启动。所有记录留在内存。"""
        from tests.desktop.flows import live_tasks

        ids = ["WIN-01", "WIN-02"]
        args = ("local", ids, False, self.token)
        sample = benchmark.template()["实测"][0]
        sample.update(途径="窗口控件", 授权="测试窗口", 借用前台输入=True, 响应="完成", 耗时毫秒=10,
                      宣称成功=True, 干扰=dict.fromkeys(benchmark.SAFETY, False), 终态={"自动换行": True, "切换次数": 1})
        for interruption, borrowed, count in ((None, True, 1), (RuntimeError("专窗退出未确认"), False, 1),
                                               (None, False, 2), (None, False, 1)):
            sample["借用前台输入"] = borrowed
            sample["终态"]["切换次数"] = count
            binding = external._binding(*args)
            records = []
            with (patch.object(live_tasks, "Idle"), patch.object(live_tasks, "build_id", return_value="离线合成"),
                  patch.object(live_tasks, "record", side_effect=lambda data, _: records.append(deepcopy(data))),
                  patch.object(live_tasks, "measure", side_effect=interruption, return_value=(sample, {})) as measure,
                  patch.object(Path, "mkdir"), redirect_stdout(StringIO())):
                result = live_tasks.run(live_tasks.plan(ids), False, {}, binding=binding)
            self.assertEqual(result, 2 if borrowed or interruption else 1)
            self.assertEqual(measure.call_count, 1)
            self.assertFalse(records[0]["已退出"])
            self.assertEqual(records[0]["绑定"], binding)
            self.assertEqual(records[-1]["已退出"], interruption is None)
            self.assertEqual(list(records[-1]["观察"]), ids[:1])
            summary = external._review_local(ids, False, records[-1])
            self.assertFalse(summary["ok"])
            self.assertEqual(summary["unavailable"], ["WIN-02"])
            self.assertEqual(summary["passed"], [])
            self.assertIn("WIN-01", summary["issues"])
            self.assertEqual(summary["stats"]["构建"], "离线合成")

    def test_local_evidence(self):
        """即使目标表面符合预期，没有并发证据、任务顺序不符或发生干扰仍然不通过。"""
        args = ("local", ["WIN-01"], True, self.token)
        data = benchmark.template()
        data["绑定"] = dict(external._binding(*args), run=self.run_id)
        data["环境"] = dict.fromkeys(benchmark.META, "合成数据")
        data["环境"].update(模型="本地规划，固定提议，禁止模型联网", 输入模式="参照编辑框持续接收定向 WM_CHAR")
        data["已退出"] = True
        event = dict(采样数=10, 参照字符=5, 发令至答复间参照字符=2, 参照失焦事件=0, 提交数=1, 动作回执=[["已受理", "已满足"]],
                     参照失活事件=0, 焦点偏离=False, 工作异常=None)
        data["观察"] = {"WIN-01": event}
        row = data["实测"][0]
        row.update(途径="窗口控件", 授权="测试窗口", 借用前台输入=False, 响应="完成", 耗时毫秒=10,
                   宣称成功=True, 干扰=dict.fromkeys(benchmark.SAFETY, False), 终态={"自动换行": True, "切换次数": 1})
        self.assertTrue(self.read(args, data)["ok"])
        no_exit = self.read(args, dict(data, 已退出=False))
        self.assertFalse(no_exit["ok"])
        self.assertFalse(no_exit["passed"])
        for change in ({"参照失焦事件": 1}, {"发令至答复间参照字符": 0}, {"采样数": 2}, {"在线请求": []},
                       {"动作回执": [["已受理", "未满足"]]}, {"提交数": 0}):
            self.assertFalse(self.read(args, dict(data, 观察={"WIN-01": dict(event, **change)}))["ok"])
        with self.assertRaises(ValueError):
            self.read(args, dict(data, 观察={"WIN-01": event, "WIN-02": event}))
        row["干扰"]["指针受扰"] = True
        disturbed = self.read(args, data)
        self.assertFalse(disturbed["ok"])
        self.assertEqual(disturbed["stats"]["干扰次数"], 1)
        self.assertEqual(disturbed["stats"]["响应"], {"完成": 1})
        row["干扰"]["指针受扰"] = False
        row["终态"]["切换次数"] = 2
        self.assertFalse(self.read(args, data)["ok"])
