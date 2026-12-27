"""离屏单角色发布验收。只在本进程创建标准 Qt 模型，不使用窗口、设备、文件或全局历史。"""

from concurrent.futures import ThreadPoolExecutor
import json
import os

from PySide6.QtCore import QEvent, QSortFilterProxyModel, qVersion
from PySide6.QtGui import QGuiApplication, QStandardItem, QStandardItemModel
from PySide6.QtTest import QSignalSpy
from shiboken6 import isValid

from .value_publication import ROLE, read_model, workspace


_START = (17, -26, 209)
_INITIAL = tuple((i, 0) for i in _START)


def _check(ok, why):
    """原生回调只取样，在回调外判断，避免用 Qt 吞掉的槽异常作为断言。"""
    if not ok:
        raise RuntimeError(str(why))


def _read(model):
    """只按公开角色独立取值，绕开被测端缓存和解析器。"""
    return tuple(map(tuple, json.loads(model.index(0, 0).data(ROLE))))


class _Observer:
    """观察实际单元格及经标准代理传出的三路原生通知。"""

    def __init__(self, model):
        self.model = model
        self.proxy = QSortFilterProxyModel()
        self.proxy.setSourceModel(model)
        self.samples = []
        self.item = QSignalSpy(model.itemChanged)
        self.data = QSignalSpy(model.dataChanged)
        self.forwarded = QSignalSpy(self.proxy.dataChanged)
        model.itemChanged.connect(lambda *_: self.collect("item"))
        model.dataChanged.connect(lambda *_: self.collect("data"))
        self.proxy.dataChanged.connect(lambda *_: self.collect("proxy"))

    def collect(self, origin):
        """通知发生的当下直接读内容，不等待所有槽处理结束。"""
        self.samples.append((origin, _read(self.model), _read(self.proxy)))

    def verify(self, sequence):
        """核对每次发布的完整取值序列，空序列表示没有发布。"""
        _check(all(spy.isValid() and spy.count() == len(sequence)
                   for spy in (self.item, self.data, self.forwarded)), "原生通知丢失或额外发布")
        for origin in ("item", "data", "proxy"):
            readings = [(m, p) for k, m, p in self.samples if k == origin]
            _check(readings == [(s, s) for s in sequence], ("出现中间状态", origin, readings))
        target = sequence[-1] if sequence else _INITIAL
        _check(_read(self.model) == _read(self.proxy) == target, "最终状态不符")


def _arm(side, index, value):
    """准备一张票，尚不发布。"""
    ticket = side.prepare(index)
    _check(ticket and side.preview(ticket, value), "无法准备草稿")
    return ticket


def _write(side, index, value):
    """一次正常提交应且只应使用一次。"""
    ticket = _arm(side, index, value)
    _check(side.commit(ticket) == "committed" and side.commit(ticket) == "blocked", "单笔提交异常")
    return ticket


def _continuous():
    """交错更新、逆向发布及基于最新快照合成，不允许用户提交被覆盖。"""
    with workspace(_START, single_record=True) as (owner, peer):
        observer = _Observer(owner.model)
        expected = []
        ticket = peer.prepare(1)
        for frame in range(1, 17):
            _check(peer.preview(ticket, 3*frame), "第二路预览失败")
            observer.verify(expected)
            _write(owner, 0, 17+frame)
            expected.append(((17+frame, frame), _INITIAL[1], _INITIAL[2]))
            observer.verify(expected)
        _check(peer.commit(ticket) == "committed", "独立对象提交失败")
        expected.append(((33, 16), (48, 1), _INITIAL[2]))
        later = _write(owner, 2, 310)
        expected.append(((33, 16), (48, 1), (310, 1)))
        _check(peer.undo_last(expected=ticket) == "committed" and peer.undo_last() == "blocked", "重复撤回")
        expected.append(((33, 16), (-26, 2), (310, 1)))
        _check(owner.undo_last(expected=later) == "committed", "主端无法撤回自己最后一笔")
        expected.append(((33, 16), (-26, 2), (209, 2)))
        observer.verify(expected)
        _check(owner.state() == peer.state() == read_model(peer.model) == tuple(zip(*expected[-1])),
               "实际结果与公开接口不一致")
        result = dict(frames=16, changes=observer.data.count(), observations=observer.samples, final=owner.state())
    _check(not isValid(owner.model) and owner.prepare(0) is None, "临时作品未关闭")
    return result


def _collision(case):
    """主端取消前接管、过期提交和撤回，包括相同值的不同版本。"""
    with workspace(_START, single_record=True) as (owner, peer):
        watch = _Observer(peer.model)
        reverse = case.startswith("undo")
        expected = []
        ticket = _arm(peer, 1, 38)
        if reverse:
            _check(peer.commit(ticket) == "committed", "未准备逆操作")
            expected.append((_INITIAL[0], (38, 1), _INITIAL[2]))
        original = _read(peer.model)
        other = _write(owner, 1, -14)
        expected.append((_INITIAL[0], (-14, 1+int(reverse)), _INITIAL[2]))
        if case.endswith("restore"):
            _check(owner.undo_last(expected=other) == "committed", "需要改后还原")
            expected.append((_INITIAL[0], (original[1][0], 2+int(reverse)), _INITIAL[2]))
        before = _read(peer.model)
        if case == "cancel":
            _check(peer.cancel(ticket) and peer.commit(ticket) == "blocked", "取消后旧票仍可操作")
            status = "cancelled"
        else:
            status = peer.undo_last(expected=ticket) if reverse else peer.commit(ticket)
            _check(status == "conflict", "仍接受过期版本")
        watch.verify(expected)
        return dict(case=case, status=status, original=original, before=before, after=_read(owner.model))


def _nested():
    """原生同步槽在发布内请求主端读值、继续提交、尝试新建。拒绝重入后新的普通笔仍可用。"""
    with workspace(_START, single_record=True) as (owner, peer):
        watch = _Observer(owner.model)
        held = _arm(owner, 0, 65)
        reports = []

        def nested(*_):
            """读实际模型，在同一调用栈上发起另一路操作。"""
            reports.append((owner.state(), owner.commit(held), owner.prepare(0) is None, peer.prepare(2) is None))

        owner.model.dataChanged.connect(nested)
        _write(peer, 1, 77)
        owner.model.dataChanged.disconnect(nested)
        first = (_INITIAL[0], (77, 1), _INITIAL[2])
        _check(reports == [(tuple(zip(*first)), "busy", True, True)] and owner.commit(held) == "blocked",
               "重入未被准确识别")
        _write(owner, 0, 52)
        watch.verify([first, ((52, 1), (77, 1), _INITIAL[2])])
        return dict(reentrant=reports, notifications=watch.samples)


def _admission():
    """授权、线程、参数校验、旧撤回与空变更。"""
    for permission in (False, 1, "true"):
        with workspace(_START, single_record=permission) as (owner, peer):
            _check(owner.prepare(0) is peer.prepare(1) is None and owner.snapshot() == _START, "未授权写入")
    with workspace(_START, single_record=True) as (owner, peer):
        watch = _Observer(owner.model)
        _check(all(peer.prepare(i) is None for i in (-1, 3, True, 1.0)), "接受无效序号")
        ticket = peer.prepare(0)
        for value in (True, 3.5, None, "7", 2**31, -(2**31)-1):
            _check(not peer.preview(ticket, value), "接受非标量或范围错误")
        with ThreadPoolExecutor(max_workers=1) as pool:
            _check(pool.submit(peer.commit, ticket).result() == "blocked", "工作线程提交了模型")
        _check(owner.commit(ticket) == "blocked" and peer.commit(ticket) == "unchanged", "无效提交")
        watch.verify([])
        quiet = watch.data.count()
        t1 = _write(peer, 0, -(2**31))
        t2 = _write(peer, 1, 2**31-1)
        _check(peer.undo_last(expected=t1) == "blocked" and peer.undo_last(expected=t2) == "committed",
               "撤回覆盖其它笔")
        watch.verify([((-(2**31), 1), _INITIAL[1], _INITIAL[2]),
                      ((-(2**31), 1), (2**31-1, 1), _INITIAL[2]),
                      ((-(2**31), 1), (-26, 2), _INITIAL[2])])
        return dict(noopNotifications=quiet, last=owner.state())


def _linked(case):
    """故意违反单发布者约定。通过回调前、后登记的同步读者检查泄露，不能把停止误报为回滚。"""
    with workspace(_START, single_record=True) as (owner, peer):
        model = owner.model
        if case == "undo":
            old = _write(peer, 1, 98)
        before = _read(model)
        early = _Observer(model)
        touched = []
        outside = QStandardItemModel(1, 1)

        def side_effect(*_):
            """联动只发生一次，可改变同一记录、改后还原，或改写另一份独立信息。"""
            if touched:
                return
            index = model.index(0, 0)
            snapshot = index.data(ROLE)
            touched.append(snapshot)
            if case == "outside":
                outside.setData(outside.index(0, 0), 94, ROLE)
                return
            edited = json.loads(snapshot)
            edited[0] = [700, 1]
            model.setData(index, json.dumps(edited, separators=(",", ":")), ROLE)
            if case == "restore":
                model.setData(index, snapshot, ROLE)

        model.dataChanged.connect(side_effect)
        late = _Observer(model)
        status = peer.undo_last(expected=old) if case == "undo" else peer.commit(_arm(peer, 1, 98))
        after = _read(model)
        external = outside.index(0, 0).data(ROLE)
        published = (_INITIAL[0], (-26, 2) if case == "undo" else (98, 1), _INITIAL[2])
        _check(touched and early.samples[0][1] == published, "没有实际读到第一次发布")
        if case == "outside":
            _check(status == "committed" and external == 94, "未复现实验范围外联动")
            early.verify([published])
            late.verify([published])
        else:
            leaked = ((700, 1), *published[1:])
            _check(status == "unknown" and owner.prepare(0) is peer.prepare(1) is None,
                   "越权写入未使两个端口停止")
            _check(all(any(row == leaked for _, row, _ in client.samples) for client in (early, late))
                   and after == (published if case == "restore" else leaked), "联动效果证据不足")
        return dict(case=case, status=status, before=before, early=early.samples, late=late.samples,
                    after=after, outside=external)


def _changed_host(case):
    """登记后替换相同内容的单元格或改变模型结构，旧草稿不得继续。"""
    with workspace(_START, single_record=True) as (owner, peer):
        ticket = _arm(peer, 1, 84)
        model = owner.model
        if case == "replace":
            cell = QStandardItem()
            cell.setData(model.index(0, 0).data(ROLE), ROLE)
            model.setItem(0, 0, cell)
        elif case == "resize":
            model.insertRow(1)
            model.removeRow(1)
        else:
            model.deleteLater()
            QGuiApplication.sendPostedEvents(model, QEvent.DeferredDelete)
        status = peer.commit(ticket)
        _check(status == "blocked" and owner.prepare(0) is None and (not isValid(model) or _read(model) == _INITIAL),
               "旧票写入另一现场")
        return dict(case=case, status=status)


def _split():
    """普通分行宿主按值、修订分两次 setData，读者实际看见中间态。"""
    model = QStandardItemModel(2, 1)
    for row, v in enumerate((17, 0)):
        model.setData(model.index(row, 0), v, ROLE)
    seen = []
    model.dataChanged.connect(lambda *_: seen.append(tuple(model.index(n, 0).data(ROLE) for n in range(2))))
    for row, v in enumerate((43, 1)):
        model.setData(model.index(row, 0), v, ROLE)
    _check(seen == [(43, 0), (43, 1)], "原生分行对照未暴露中间态")
    try:
        read_model(model)
    except ValueError:
        return seen
    raise RuntimeError("误接入分行宿主")


def main():
    """只执行合成对照，禁止启动任何实际界面。"""
    if QGuiApplication.instance() or os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("需要独立离屏进程")
    app = QGuiApplication([])
    _check(app.platformName() == "offscreen", "拒绝其它平台")
    result = dict(platform=app.platformName(), qt=qVersion(), role=ROLE, initial=_INITIAL,
                  continuous=_continuous(), guards=_admission(), nested=_nested(), split=_split(),
                  conflicts=[_collision(i) for i in ("cancel", "change", "restore", "undo_change", "undo_restore")],
                  links=[_linked(i) for i in ("overwrite", "restore", "undo", "outside")],
                  invalidated=[_changed_host(i) for i in ("replace", "resize", "deleted")])
    _check(not app.allWindows(), "不允许创建平台窗口")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
