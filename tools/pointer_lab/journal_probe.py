"""用文稿和标签复验共享事务。只通过公开接口观察发布内容、预览、占用和历史。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import combinations
import json

from .journal import Journal


_ORIGINAL = {"title": "序", "body": "甲", "tags": ("冬",)}
_EDIT = {"title": "尾声", "body": "乙"}


def _check(ok, where):
    """在优化模式下也保留所有验收条件。"""
    if not ok:
        raise RuntimeError(f"文档事务校验失败 {where}")


def _write(doc, owner, change):
    """一次输入只提交一笔完整修改。"""
    edit = doc.begin(owner, change)
    _check(edit and doc.preview(edit, change) and doc.commit(edit), "提交")


def _schedules():
    """从各路进度直接推导整幅文稿，不用事务层返回的值生成期望。"""
    frames = [
        [{}, {}, {"tags": ("冬", "初")}, {"tags": ("冬", "初雪")}, {"tags": ("冬", "初雪")}],
        [{}, {}, {"title": "尾", "body": "甲乙"}, _EDIT, _EDIT],
    ]
    total = overlap = 0
    for slots in combinations(range(8), 4):
        doc = Journal(_ORIGINAL, 0, 1)
        edits, progress = [None, None], [0, 0]
        together = False
        for step in range(8):
            owner = int(step not in slots)
            progress[owner] += 1
            phase = progress[owner]
            mark = slots, step
            if phase == 1:
                edits[owner] = doc.begin(owner, frames[owner][-1])
                _check(edits[owner] is not None, mark)
            elif phase == 4:
                _check(doc.commit(edits[owner]), mark)
            else:
                _check(doc.preview(edits[owner], frames[owner][phase]), mark)
            visible, published = _ORIGINAL.copy(), _ORIGINAL.copy()
            for actor, count in enumerate(progress):
                visible.update(frames[actor][count])
                if count == 4:
                    published.update(frames[actor][-1])
                _check(doc.depth(actor) == (int(count == 4), 0), mark)
                _check(doc.active(actor) is (edits[actor] if 0 < count < 4 else None), mark)
            _check(doc.snapshot() == published and doc.snapshot(preview=True) == visible, mark)
            together |= all(0 < count < 4 for count in progress)
        _check(doc.replay(1) and doc.snapshot() == _ORIGINAL | frames[0][-1], slots)
        _check(doc.replay(0) and doc.snapshot() == _ORIGINAL, slots)
        total += 1
        overlap += together
    return total, overlap


def _branch(doc):
    """空提交与取消保留重做分支。新提交只截断本人的分支。"""
    _write(doc, 1, _EDIT)
    _write(doc, 1, {"body": "丙"})
    _write(doc, 0, {"tags": ()})
    _check(doc.replay(0) and doc.replay(1) and doc.replay(1), "连续撤销")
    _check(doc.snapshot() == _ORIGINAL and doc.replay(1, redo=True), "回到前驱")
    _write(doc, 1, _EDIT)
    _check(doc.cancel(doc.begin(1, _EDIT)) and doc.replay(1, redo=True), "保留重做")
    _check(doc.snapshot() == _ORIGINAL | _EDIT | {"body": "丙"} and doc.replay(1), "重做内容")
    _write(doc, 1, {"body": "丁"})
    _check(not doc.replay(1, redo=True) and doc.depth(1) == (2, 0), "截断旧分支")
    _check(doc.replay(0, redo=True) and doc.snapshot() == _EDIT | {"body": "丁", "tags": ()}, "分支独立")


def _lineage(doc):
    """用户改回相同内容不能解锁旧历史，只有撤销用户两笔修改才恢复前驱。"""
    _write(doc, 1, _EDIT)
    _write(doc, 0, {"body": "丙"})
    _write(doc, 0, {"body": "乙"})
    _check(not doc.replay(1) and doc.depth(1) == (1, 0) and doc.snapshot() == _ORIGINAL | _EDIT, "同值冲突")
    _check(doc.replay(0) and doc.replay(0) and doc.replay(1) and doc.snapshot() == _ORIGINAL, "可信前驱")
    _check(not doc.replay(0, redo=True) and doc.depth(0) == (0, 2), "重做依赖")
    _check(doc.replay(1, redo=True) and doc.replay(0, redo=True) and doc.snapshot()["body"] == "丙", "按序恢复")


def _rebuild(doc):
    """同名同值重建须同时使旧预览和涉及该成员的整笔历史失效。"""
    _write(doc, 1, _EDIT)
    old = doc.begin(1, _EDIT)
    _check(doc.preview(old, {"title": "序", "body": "后记"}), "重建前预览")
    user = doc.begin(0, {"tags"})
    _check(doc.preview(user, {"tags": ()}), "无关预览")
    doc.replace({"body": "乙"})
    _check(not doc.commit(old) and not doc.replay(1) and doc.depth(1) == (1, 0), "外部重建")
    _check(doc.snapshot(preview=True) == _EDIT | {"tags": ()} and doc.commit(user), "保留无关手势")
    _check(doc.snapshot() == _EDIT | {"tags": ()}, "无部分回退")
    _nested_replace()
    _nested_preview()


def _nested_preview():
    """应用提供的映射可能在转换成普通字典时触发接管，旧预览不能重新登记。"""
    from collections import UserDict

    class Incoming(UserDict):
        def __getitem__(self, key):
            """读取期间由用户取得一项。"""
            doc.protect({key})
            return super().__getitem__(key)

    doc = Journal(_ORIGINAL, 0, 1)
    old = doc.begin(1, _EDIT)
    _check(not doc.preview(old, Incoming(_EDIT)) and not doc.commit(old), "预览重入")
    _check(doc.snapshot() == _ORIGINAL and doc.active(1) is None, "旧凭据复活")


def _nested_replace():
    """即使在空提交判定期间发生同对象外部写入，也必须保留新版本。"""
    @dataclass(frozen=True)
    class Label:
        value: int

        def __eq__(self, other):
            """模拟宿主在比较两个不可变值时触发同步回调。"""
            doc.replace({"body": "用户"})
            return isinstance(other, Label) and self.value == other.value

    doc = Journal({"body": Label(1)}, 0, 1)
    edit = doc.begin(1, {"body"})
    _check(doc.preview(edit, {"body": Label(2)}) and not doc.commit(edit), "提交期间重入")
    _check(doc.snapshot()["body"] == "用户" and doc.active(1) is None and doc.depth(1) == (0, 0), "保留重入写入")


def _takeover(doc):
    """保护一个成员就撤掉整组。用户结束后迟到帧不得借用新凭据。"""
    old = doc.begin(1, _EDIT)
    _check(doc.preview(old, _EDIT) and not doc.begin(0, {"title", "missing"}), "预检")
    _check(doc.active(1) is old, "无效请求不抢占")
    doc.protect({"body"})
    _check(doc.active(1) is None and not doc.begin(1, _EDIT) and doc.snapshot(preview=True) == _ORIGINAL, "改选")
    doc.protect(())
    live = doc.begin(1, _EDIT)
    _check(not doc.preview(old, _EDIT) and not doc.cancel(old) and not doc.commit(old), "迟到手势")
    _check(doc.preview(live, _EDIT), "新手势")
    _write(doc, 0, {"body": "用户"})
    _check(not doc.commit(live) and doc.snapshot(preview=True) == _ORIGINAL | {"body": "用户"}, "优先提交")


def _group(doc):
    """部分结果和越界结果都撤销整个预览。回退也要遵循用户保护。"""
    for bad in ({"title": "缺项"}, _EDIT | {"tags": ()}):
        edit = doc.begin(1, _EDIT)
        _check(doc.preview(edit, _EDIT) and not doc.preview(edit, bad) and not doc.commit(edit), "集合变更")
        _check(doc.snapshot(preview=True) == _ORIGINAL and doc.depth(1) == (0, 0), "未泄露部分写入")
    _write(doc, 1, _EDIT)
    doc.protect({"title"})
    _check(not doc.replay(1) and doc.snapshot() == _ORIGINAL | _EDIT, "保护下禁止撤销")
    doc.protect(())
    user = doc.begin(0, {"body"})
    _check(not doc.replay(1) and not doc.begin(1, _EDIT), "按住期间禁止抢占")
    _check(doc.cancel(user) and doc.replay(1) and doc.snapshot() == _ORIGINAL, "用户释放")


def _thread(doc):
    """跨线程读取、取消及发布都必须拒绝，原线程仍可继续。"""
    edit = doc.begin(1, _EDIT)
    _check(doc.preview(edit, _EDIT), "并发前预览")
    with ThreadPoolExecutor(max_workers=1) as worker:
        for call, args in ((doc.snapshot, ()), (doc.cancel, (edit,)), (doc.commit, (edit,)),
                           (doc.replace, (_EDIT,)), (doc.protect, (_EDIT,)), (doc.replay, (1,))):
            error = worker.submit(call, *args).exception(timeout=3)
            _check(isinstance(error, RuntimeError), call.__name__)
    _check(doc.snapshot() == _ORIGINAL and doc.commit(edit) and doc.snapshot() == _ORIGINAL | _EDIT, "线程归属")


def probe():
    """保持正文样本与画布业务分离。仅在所有检查通过后报告实际覆盖范围。"""
    schedules, overlap = _schedules()
    cases = (_branch, _lineage, _rebuild, _takeover, _group, _thread)
    for case in cases:
        case(Journal(_ORIGINAL, 0, 1))
    return {"schedules": schedules, "overlap": overlap, "cases": [case.__name__[1:] for case in cases]}


if __name__ == "__main__":
    print(json.dumps(probe()))
