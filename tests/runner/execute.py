"""在独立进程内发现和执行已选择的工程检查。"""

import os
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from .catalog import ROOT, TESTS, OPT_IN


def isolate(scope):
    """清除父进程的测试开关，隔离未选择的外部服务和设备。"""
    for name in ("NOWTIME_GUI_TEST", "NOWTIME_WATCH_FIXTURE", "NOWTIME_LIVE_DEEPSEEK", "NOWTIME_OCR_TEST"):
        os.environ.pop(name, None)
    for name in ("OPENAI_API_KEY", "DASHSCOPE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "DEEPSEEK_API_KEY"):
        if name != "DEEPSEEK_API_KEY" or scope != "Online":
            os.environ.pop(name, None)
    if scope == "Offline":
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    elif scope == "Desktop":
        os.environ["NOWTIME_WATCH_FIXTURE"] = "1"
    elif scope == "Device":
        os.environ["NOWTIME_OCR_TEST"] = "1"
    elif scope == "Online":
        os.environ["NOWTIME_LIVE_DEEPSEEK"] = "1"


def flatten(suite):
    """递归枚举发现的叶子测试，重复身份必须在执行前暴露。"""
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


def select(plan):
    """独立运行发现并精确比较预期与实际集合，阻止漏测或加载异常。"""
    loader = unittest.TestLoader()
    category = plan["category"]
    if plan["case"]:
        suite = loader.loadTestsFromNames(plan["targets"])
    else:
        start = TESTS if category == "all" else TESTS / category
        suite = loader.discover(str(start), top_level_dir=str(ROOT))
    actual = [item.id() for item in flatten(suite)]
    delta = sorted(set(actual) ^ set(plan["targets"]))
    if loader.errors or not actual or len(actual) != len(set(actual)) or delta:
        for name in loader.errors:
            print(name, file=sys.stderr)
        raise ValueError(f"发现不一致，核对 {delta[:10]}，加载错误 {len(loader.errors)}")
    loaded = sys.modules.get("nowtime")
    if loaded and Path(loaded.__file__).resolve() != ROOT / "nowtime/__init__.py":
        raise ValueError("产品加载路径与当前工程不符")
    return suite


class Result(unittest.TextTestResult):
    """单独记录成功的身份，不能用总数减去失败数伪造未执行结果。"""

    def __init__(self, *args, **kwargs):
        """建立仅属于本次运行的成功列表。"""
        super().__init__(*args, **kwargs)
        self.passed = []

    def addFailure(self, test, err):
        """在 unittest 格式化详细断言前提取可安全保留的定位。"""
        if self.on_failure:
            self.on_failure(test, err)
        super().addFailure(test, err)

    def addError(self, test, err):
        """记录异常位置，保留原运行器的失败统计。"""
        if self.on_failure:
            self.on_failure(test, err)
        super().addError(test, err)

    on_failure = None

    def addSuccess(self, test):
        """保留 unittest 报告的实际成功方法。"""
        self.passed.append(test.id())
        super().addSuccess(test)


def run(plan, on_failure=None):
    """执行当前作用域，设备测试额外核实算子，外部场景只调用声明的流程。"""
    isolate(plan["scope"])
    checks = []
    if plan["blocked"]:
        return 2, checks
    if plan["scope"] == "Device" and plan["case"]["id"] == "VISION-001":
        cmd = [str(ROOT / "build/ocr-venv/Scripts/python.exe"), "-I", "-B", "-X", "utf8",
               str(ROOT / "tools/diagnostics/verify_ocr.py")]
        code = subprocess.run(cmd, cwd=ROOT, check=False).returncode
        checks.append(["ocr-kernels", "failed" if code else "passed"])
        if code:
            return 1, checks
    if plan["scope"] == "RealApps":
        for target in plan["targets"]:
            code = subprocess.run([sys.executable, "-B", "-E", "-X", "utf8", "-m", target], cwd=ROOT).returncode
            checks.append([target, "failed" if code else "passed"])
        return int(any(row[1] == "failed" for row in checks)), checks
    def make_result(*args, **kwargs):
        """定位回调仅属于本次运行。"""
        result = Result(*args, **kwargs)
        result.on_failure = on_failure
        return result

    result = unittest.TextTestRunner(resultclass=make_result, verbosity=1).run(select(plan))
    checks.extend([key, "passed"] for key in result.passed)
    checks.extend([test.id(), "failed"] for test, _ in result.failures + result.errors)
    for test, reason in result.skipped:
        opt_in = plan["scope"] == "Offline" and test.id().startswith(OPT_IN)
        checks.append([test.id(), "skipped" if opt_in else "blocked", reason])
    if not result.wasSuccessful():
        return 1, checks
    if Counter(row[0] for row in checks if row[0] != "ocr-kernels") != Counter(plan["targets"]):
        return 3, checks
    return (2 if any(row[1] == "blocked" for row in checks) else 0), checks
