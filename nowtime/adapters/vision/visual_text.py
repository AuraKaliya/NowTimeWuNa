"""只读本地文字和结构证据。候选生成与冲突复查共同依赖该层。"""

import re
from time import monotonic

from nowtime.adapters.vision import visual_regions as pixels
from nowtime.adapters.vision.ocr import coverage, gpu_ocr
from nowtime.adapters.vision.ocr.coverage import require_coverage
from nowtime.core.observation import DesktopError, Frame, contained


UNSAFE = re.compile(
    r"删除|清空|授权|付款|支付|购买|执行|运行|发送|提交|保存|导出|确认|重置|覆盖|移除|安装|"
    r"密码|验证码|登录|上传|下载|分享|退出|注销|脚本|命令|转账|同意|审批|发布|充值|订阅|"
    r"\b(delete|remove|clear|reset|confirm|approve|allow|save|export|submit|pay|buy|send|transfer|sign in|"
    r"login|password|publish|download|upload|install|run|execute|quit|overwrite|share|accept|subscribe)\b", re.I)


def read(image, region, grant):
    """同一原图的所有分区共享一个本机进程和截止时间。每次补采前后检查原授权。"""
    if not contained(region, (0, 0, *image.size)):
        raise DesktopError("识字范围超出本次授权图像。")
    if not gpu_ocr.available():
        raise DesktopError("核实此类入口需要本机 GPU 识字组件，未执行操作。")
    until = monotonic() + 10
    version = 0
    worker = gpu_ocr.Worker()

    def scan(area, scale):
        """按分区身份和物理像素收取结果，空白回执也算完成该页。"""
        nonlocal version
        grant.check(grant.frame)
        if not grant.options.visual_explore or not grant.options.source.vision:
            raise DesktopError("视觉探索权限已失效。")
        encoded = pixels.jpeg(image, area, limit=1600, scale=scale)
        now = monotonic()
        if now >= until or worker.failed:
            raise DesktopError("未能在本机核实标签，请先核对目标。")
        version += 1
        frame = Frame(version, now, True, encoded, "", None, area)
        grant.check(grant.frame)
        worker.submit(frame)
        while monotonic() < until and not worker.failed:
            grant.check(grant.frame)
            result = worker.reading(frame)
            if result is not None:
                return result
            if grant.wait(.05):
                raise DesktopError("视觉探索已停止。")
        raise DesktopError("未能在本机核实标签，请先核对目标。")

    try:
        lines = coverage.collect(region, scan)
        grant.check(grant.frame)
        if monotonic() >= until:
            raise DesktopError("本机识字覆盖检查超时。")
        return lines
    finally:
        worker.close()
        if not worker.wait_closed():
            raise DesktopError("本机识字尚未退出，已停止探索。")


def near(box, other):
    """要求文字与候选的垂直中心落在同一行，不按最短距离猜测。"""
    return abs(pixels.center(box)[1] - pixels.center(other)[1]) <= max(4, (other[3]-other[1])*.36)
