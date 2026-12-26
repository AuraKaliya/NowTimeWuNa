"""每轮共享的观察额度。只有新增视野或已核验导航才增加预算。"""

from time import monotonic

from nowtime.core.observation import DesktopError


class ObservationBudget:
    """限制费用和总时长，观察没有进展时不得借重复提问续期。"""

    maximum_calls = 36
    maximum_seconds = 180
    review_seconds = 5

    def __init__(self, grant):
        """短任务优先快速返回。所有上限从本轮第一次解释开始计算。"""
        self.grant = grant
        self.began = monotonic()
        self.intake = 0
        self.allowance = 10
        self.deadline = grant.deadline = self.began + 54
        self.seen = set()

    def check(self, used, *, reserve=False):
        """到上限时仍能完成已返回的最后一次读数，不能再发新请求。"""
        if self.intake + used >= self.allowance or monotonic() >= self.deadline:
            raise DesktopError("已达到本轮观察上限。请缩小范围或说明目标所在区域。")
        if reserve and monotonic() + self.review_seconds >= self.deadline:
            raise DesktopError("剩余时间不足以核对结果，未提交。")

    def progress(self, token, *, navigation=False):
        """同一画面或页面不能重复续期；局部补看只增加一次推理，导航增加下一次动作所需额度。"""
        if token in self.seen:
            raise DesktopError("观察范围和内容未变化，已停止重复探索。")
        if monotonic() >= self.deadline or self.grant.is_set():
            raise DesktopError("本轮已停止或超时。")
        self.seen.add(token)
        self.allowance = min(self.maximum_calls, self.allowance + (4 if navigation else 1))
        self.deadline = self.grant.deadline = min(self.began + self.maximum_seconds,
                                                  self.deadline + (18 if navigation else 6))
