"""使用 Qt 离屏平台和合成内容检查用户界面，可保存当前版本的预览。"""

import argparse
import base64
import os
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nowtime.adapters.settings import Settings
from nowtime.application.collaboration import Collaboration
from nowtime.application.modes.duplex import DeepRoom
from nowtime.application.modes.native import NativeHub
from nowtime.application.ports import observation
from nowtime.core.actions import Plan
from nowtime.core.observation import Activity, Capability
from nowtime.ui import dialogs
from nowtime.ui.panel import Panel, review_text
from nowtime.ui.style import STYLE
from tests.support.paths import PROJECT_ROOT
from tests.support.session_frames import frame


@contextmanager
def sources(windows):
    """只替换枚举与身份查询，窗口分类、筛选和授权走项目代码。"""
    with (patch.object(observation, "list_sources", return_value=windows),
          patch.object(dialogs.win32process, "GetWindowThreadProcessId", lambda h: (0, 3000 + h)),
          patch.object(dialogs.win32gui, "GetWindowRect", lambda h: (h, -h, 600, 500)),
          patch.object(dialogs.win32gui, "GetWindow", lambda h, _: int(h > 100)),
          patch.object(dialogs.desktop, "foreground_root", lambda h: 2 if h == 3 else h),
          patch.object(dialogs.watch, "list_monitors", return_value=[(21, "显示器 1"), (22, "显示器 2")])):
        yield


def document():
    """在内存绘制带命名控件的样本，验证缩略图和审核标注。"""
    pic = QPixmap(800, 300)
    pic.fill(QColor("#F7FAFF"))
    with QPainter(pic) as paint:
        paint.fillRect(0, 0, 800, 41, QColor("#D6E1F8"))
        paint.fillRect(0, 41, 195, 259, QColor("#E7EFFA"))
        paint.setPen(QColor("#2E4567"))
        paint.drawText(21, 27, "文稿编辑器")
        paint.drawText(24, 83, "显示设置")
        paint.drawText(278, 110, "段落")
        paint.drawRoundedRect(280, 141, 16, 16, 3, 3)
        paint.drawText(306, 155, "自动换行")
        paint.drawRoundedRect(280, 182, 16, 16, 3, 3)
        paint.drawText(306, 196, "显示行号")
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert pic.save(buf, "PNG")
    image = base64.b64encode(buf.data().data()).decode()
    f = frame(1)
    node = replace(f.snapshot.controls[0], box=(280, 140, 380, 160))
    snap = replace(f.snapshot, title="文稿编辑器", image=image, controls=(node,))
    return replace(f, title=snap.title, image=image, snapshot=snap, text=snap.text)


def inside(child, parent):
    """在父窗口坐标内判断关键控件是否全部可达。"""
    origin = child.mapTo(parent, QPoint())
    assert child.isVisible() and parent.rect().contains(child.rect().translated(origin)), (
        child.objectName(), child.size(), origin, parent.size()
    )


def flush(app):
    """等待排队的布局和样式刷新。"""
    for _ in range(4):
        app.processEvents()


def check_panel(app, panel, save):
    """核对四个入口、语音和停止行为、缩放、权限与审核卡片。"""
    p = panel
    p.show()
    p.entry.setFocus()
    flush(app)
    save(p, "首页")
    assert p.card.scene == "home"
    assert p.scroller.verticalScrollBar().maximum() == 0
    assert p.width() <= app.primaryScreen().availableGeometry().width()
    inside(p.live, p.scroller.viewport())
    assert p.live_action.text() == "实时协作" and p.live is p.cooperate
    called = []
    p.live.clicked.connect(lambda: called.append(True))
    p.live.click()
    p.live_action.trigger()
    assert len(called) == 2 and not p.live.isChecked()
    p.live.setEnabled(False)
    p.sync_menu()
    assert not p.live_action.isEnabled()
    p.live.setEnabled(True)
    p.sync_menu()
    p.busy(False)
    flush(app)
    assert p.go.accessibleName() == "发送" and not p.go.text()
    inside(p.go, p.composer)
    p.busy(False)
    p.welcome.rename("自定义的很长很长的角色名称" * 3)
    flush(app)
    inside(p.cooperate, p.welcome)
    p.welcome.rename("乌娜")
    p.add("帮我检查一下渲染设置。", "user")
    p.add("场景已指定相机。分辨率为 1920 × 1080，缩放 100%。\n\n动画从第 1 帧到第 250 帧，步长为 1，共 250 帧。")
    p.add("我在调灯光，先别改视口。", "user")
    p.add("好，我只查看设置，保留你正在编辑的内容。")
    p.set_live(True)
    p.set_activity("正在听")
    p.mic.setChecked(True)
    p.entry.setPlaceholderText("可随时说话或打字改口，Esc 结束…")
    sample = frame(1)
    cap = Capability("Blender", "fixture", 1, "当前处于编辑模式。", ("read", "write"), ("write",))
    snap = replace(sample.snapshot, title="Blender", controls=(), capabilities=(cap,),
                   activity=Activity(True, ((sample.snapshot.hwnd, "前台"),)))
    sample = replace(sample, title=snap.title, snapshot=snap, text=snap.text)
    facts = Collaboration()
    p.show_frame(sample, "自主操作 · 文字", 0, False, collaboration=facts)
    owner = SimpleNamespace(panel=p, pending=None, listening=True)
    session = SimpleNamespace(source=True, latest_version=55, alerts=False, sent=0, collaboration=facts,
                              options=SimpleNamespace(autonomous=True))
    room = SimpleNamespace(c=owner, s=session, local=None, preview=None, analysis=None, audio_off=False,
                           started=0, voice_start=1, first_token=1.4, reused=0, draft=SimpleNamespace(joins=0))
    DeepRoom.tick(room, 95, sample)
    assert "暂停" in p.scope_text.text() and "采样" not in p.scope_text.text()
    assert all(t in p.scope_text.toolTip() for t in ("采样 55", "编辑模式", "首字 400 ms"))
    room.audio_off = True
    DeepRoom.tick(room, 96, sample)
    assert "文字输入" in p.scope_text.toolTip()
    assert p.task_button.isVisible()
    requests = []
    p.task_requested.connect(lambda facts, text: requests.append((facts, text)))
    p.task_menu.aboutToShow.emit()
    p.task_menu.actions()[0].trigger()
    assert requests == [(facts, "查看任务进度")]
    p.task_state(True)
    assert {a.text() for a in p.task_menu.actions() if a.isVisible()} == {"结束示范", "放弃示范"}
    p.task_state(False, local=False)
    assert not p.task_actions["我来教你"].isVisible()
    p.task_state(False)
    inside(p.task_button, p.progress_bar)
    inside(p.pointer_button, p.progress_bar)
    save(p, "协作")
    facts.note("已核实 1/2 项。让出目标")
    call = SimpleNamespace(s=session, wire=SimpleNamespace(frames=3), request=None, began=0, working_after=None)
    NativeHub.tick(SimpleNamespace(call=call, c=owner), sample, "自主操作", 95)
    assert "1/2" in p.scope_text.text() and "让出目标" in p.scope_text.toolTip()
    assert "已上传 3 帧" in p.scope_text.toolTip()
    p.wait_for_frame()
    p.scope_status("语音输入")
    assert "恢复" in p.scope_text.text() and not p.overlay.isVisible()
    p.wait_for_frame("隐私保护中，等待安全画面")
    assert "隐私" in p.scope_text.text() and p._frame is None and not p.scope_title.toolTip()
    assert not p._cursor_position and not p.thumbnail.point and not p.detail.isVisible()
    protected = replace(sample, snapshot=replace(sample.snapshot, redactions=((0, 0, 2, 2),)))
    p.show_frame(protected, "自主操作", 0, False)
    assert "遮挡" in p.scope_text.text() and "遮挡" in p.scope_text.toolTip()
    p.show_frame(sample, "自主操作", 0, False)
    assert "遮挡" not in p.scope_text.toolTip() and not p._waiting_frame
    p.set_live(False)
    assert not p.scope_text.text() and not p.scope_text.toolTip()
    p.reset()
    p.mic.setChecked(False)
    p.set_live(True)
    p.set_activity("等待确认")
    p.entry.setPlaceholderText("可随时改指令，回车发送…")
    p.add("请在文稿编辑器里打开自动换行。", "user")
    f = document()
    p.show_frame(f, "逐步确认", 0, False)
    plan = Plan(f.snapshot, {"type": "click", "id": 1}, "窗口「文稿编辑器」\n点击 #1 复选框「自动换行」(330, 150)")
    p.show_plan(plan, 1)
    assert "勾选「自动换行」" in p.proposal.toPlainText() and "#1" not in p.proposal.toPlainText()
    duplicate = replace(plan, snapshot=replace(f.snapshot, controls=f.snapshot.controls * 2))
    assert review_text(duplicate) == plan.summary
    assert p.preview.pixmap() and p.preview.pixmap().devicePixelRatioF() == p.devicePixelRatioF()
    save(p, "确认")
    for child in (p.approve, p.reject, p.preview, p.end_live, p.go):
        inside(child, p.card)
    assert not p.review.geometry().intersects(p.composer.geometry())
    p.busy(True)
    p.entry.setPlainText("只保存草稿")
    flush(app)
    inside(p.go, p.composer)
    inside(p.revise, p.composer)
    hits = []
    p.submit.connect(hits.append)
    p.interrupt.connect(lambda: hits.append("stop"))
    p.go.click()
    assert hits == ["stop"] and p.entry.toPlainText() == "只保存草稿"
    p.revise.click()
    assert hits[-1] == "只保存草稿"
    p.close_plan()
    p.busy(False)
    p.set_live(False)
    p.reset()
    assert not p.proposal.toPlainText() and not p.entry.toPlainText() and p.card.scene == "home"


def check_goal(app, save):
    """真实面板与合成收音事件共用补充流程，观察和问答不访问用户数据。"""
    from tests.session.test_task_scope import Host, Options, SRC
    from tests.support.session_frames import frame
    from nowtime.ui.controller import Companion

    opts = Options(replace(SRC, title="季度销售表"), once=True)
    c = Host(opts)
    c.link.end()
    c.panel = p = Panel(Settings())
    c.pet = c.tray_live = Mock()
    c.listening = False
    c.link.update_ready = Mock()
    c.refresh = Companion.refresh.__get__(c)
    c.label_target = Companion.label_target.__get__(c)
    p.submit.connect(c.submit)
    p.drafting.connect(c.drafting)
    p.target.clicked.connect(c.disarm)
    p.show()
    try:
        def capture(source, stop):
            current = frame(1)
            return replace(current, snapshot=replace(current.snapshot, title=source.title))
        with patch("nowtime.application.ports.observation.observe", side_effect=capture) as read:
            c.link.begin(opts)
            p.entry.setPlainText("帮我核对一下季度销售额")
            p.go.click()
            c.answer({"type": "clarify", "text": "要核对哪个工作表？"})
            flush(app)
            assert p.go.accessibleName() == "发送" and not p.go.text() and p.target.isVisible()
            assert p.live.isChecked() and c.session.goal.waiting
            p.entry.setPlainText("第二张表，只看第一季度")
            flush(app)
            inside(p.target, p)
            inside(p.go, p.composer)
            save(p, "等待补充")
            assert read.call_count == 1
            p.go.click()
            c.answer({"type": "update"})
            c.answer({"type": "clarify", "text": "本期还是同期？"})
            p.entry.setPlainText("未发送的备注")
            p.mic.setChecked(True)
            c.want_audio = c.listening = True
            c.speak("本期，同期也核对一下")
            assert p.entry.toPlainText() == "未发送的备注" and c.busy and read.call_count == 2
            c.answer({"type": "update"})
            c.answer({"type": "done", "text": "已核对第一季度。"})
            assert p.entry.toPlainText() == "未发送的备注"
            assert read.call_count == 3 and c.session is None
            assert not p.target.isVisible() and not p.live.isChecked() and not p.go.text()
            c.link.begin(opts)
            p.entry.setPlainText("先看第一列")
            p.go.click()
            p.entry.setPlainText("改成第三列")
            assert c.session.goal.waiting and p.go.accessibleName() == "发送"
            p.target.click()
            assert c.session is None and read.call_count == 3
    finally:
        c.link.end()
        p.hide()
        p.deleteLater()


def check_checkpoints(app, panel, save):
    """离屏检查审阅、持久化与接续。只对合成目录写入，确认前不修改任务。"""
    from tempfile import TemporaryDirectory
    from time import monotonic
    from pathlib import Path
    from nowtime.adapters.settings import read_checkpoints, write_checkpoints
    from nowtime.application.session import Options, Session, ActionFence
    from nowtime.ui.checkpoints import Review
    from tests.support.session_frames import SRC

    def session():
        feed = Mock()
        feed.history.return_value = ()
        s = Session(Options(SRC, operate=True, autonomous=True), Mock(), lambda *_: feed)
        # 模拟首帧确实晚于授权，不能依赖 Windows 在相邻调用之间推进系统时钟。
        s.started -= 1
        feed.latest.return_value = frame(1)
        s.sample(monotonic())
        return s

    with TemporaryDirectory(dir=PROJECT_ROOT / "build") as root:
        path = Path(root) / "settings.json"
        c = SimpleNamespace(session=session(), panel=panel, prefs_path=path, closing=False, near=False,
                            busy=False, working=False, pending=None, action_fence=ActionFence())
        c.session.begin("检查产品目录，保留原件")
        d = Review(c, True, [])
        d.show()
        d.notes.setPlainText("核对已导出的表格")
        save(d, "保存检查点")
        assert not read_checkpoints(path)
        d.ok.click()
        rows = read_checkpoints(path)
        assert len(rows) == 1 and not path.exists()
        c.session.close()
        c.session = None
        preview = Review(c, False, rows)
        assert not preview.ok.isEnabled()
        preview.reject()
        c.session = session()
        recall = Review(c, False, rows)
        recall.show()
        save(recall, "核对检查点")
        assert not recall.ok.isEnabled() and recall.confirmed.isEnabled()
        recall.confirmed.setChecked(True)
        recall.ok.click()
        assert c.session.collaboration.book.goal == "检查产品目录，保留原件"
        assert not c.session.dialogue and not c.session.last_user
        c.session.close()
        write_checkpoints(path, rows, [])
        assert read_checkpoints(path) == []


def check_dialogs(app, panel, save):
    """覆盖主弹窗、权限切换、折叠与授权信息的固定位置，不连接任何服务。"""
    cfg = Settings()
    for cls, name in ((dialogs.Preferences, "偏好"), (dialogs.LivePicker, "共享")):
        d = cls(panel, cfg)
        d.show()
        if cls is dialogs.Preferences:
            save(d, name)
            d.new()
            assert d.connection.body.isVisible()
            d.tabs.setCurrentIndex(1)
            flush(app)
            inside(d.ok, d.surface)
            d.tabs.setCurrentIndex(0)
            d.delete()
            d.connection.toggle.setChecked(False)
        else:
            flush(app)
            inside(d.models, d.surface)
            assert d.source.currentData() is None and not d.once.isVisible()
            save(d, "协作设置")
            assert d.models.isVisible() and not d.advanced.body.isVisible()
            d.voice.setChecked(True)
            assert d.ok.isEnabled() and not d.mode.isVisible()
            d.advanced.toggle.click()
            assert d.early.isVisible()
            d.early.setChecked(True)
            save(d, "仅麦克风")
            d.voice.setChecked(False)
            assert not d.early.isChecked()
            d.source.setCurrentIndex(1)
            assert d.mode.currentIndex() == 0
            d.mode.setCurrentIndex(3)
            save(d, name)
            d.follow.setChecked(True)
            d.peers[0].setCurrentIndex(1)
            assert d.selected_source(False).peers
            d.once.click()
            assert not d.selected_source(False).peers and not d.follow.isChecked()
            assert not d.progressive.isVisible() and d.mode.currentIndex() == 3
            d.mode.setCurrentIndex(1)
            save(d, "任务到期")
            d.source.setCurrentIndex(2)
            assert not d.once.isChecked() and d.mode.currentIndex() == 0 and not d.follow.isChecked()
            assert not d.selected_source(False).peers
            d.models.setCurrentIndex(d.models.findText(dialogs.ENGINES[2].name))
            assert d.source.currentData() is None and not d.ok.isEnabled()
            d.source.setCurrentIndex(1)
            assert not d.once.isVisible() and not d.ok.isEnabled()
            d.transmit.click()
            assert d.ok.isEnabled() and d.ok.text() == "开始发送音画"
            d.access_options.toggle.setChecked(False)
            save(d, "连续音画")
            d.secret.textEdited.emit("合成占位")
            assert not d.transmit.isChecked() and not d.ok.isEnabled()
            flush(app)
            inside(d.consent, d.surface)
            assert not d.scroll.isAncestorOf(d.consent)
            assert d.consent.height() >= d.consent.heightForWidth(d.consent.width())
            assert d.consent.geometry().bottom() < d.ok.geometry().top()
        flush(app)
        inside(d.ok, d.surface)
        inside(d.dismiss, d.surface)
        assert d.surface.height() <= app.primaryScreen().availableGeometry().height()
        d.dismiss.click()
        assert d.result() == 0
        assert not d.isVisible()
        d.deleteLater()


def expand(app, dialog, combo):
    """通过 Qt 点击打开列表，检查实际弹层和可滚动行，不读取真实桌面。"""
    flush(app)
    dialog.scroll.ensureWidgetVisible(combo, 0, 4)
    flush(app)
    QTest.mouseClick(combo, Qt.LeftButton)
    flush(app)
    popup = app.activePopupWidget()
    assert popup and popup.width() <= min(combo.width(), 448) and popup.height() <= 330
    assert combo.screen().availableGeometry().contains(popup.frameGeometry())
    assert popup.items.horizontalScrollBar().maximum() == 0
    height = popup.items.sizeHintForRow(1)
    rows, cut = divmod(popup.items.viewport().height(), height)
    assert 1 <= rows <= 6 and cut == 0, (popup.size(), rows, cut)
    assert not popup.search.text()
    return popup


def check_choices(app, panel, save):
    """大量同名弹窗和超长标题不能撑开列表，筛选不能改变共享或替换目标。"""
    long_title = "冬季展览视觉方案 · " + "封面排版与配色稿" * 18 + " — 文稿编辑器"
    windows = [(i, "参考贴图") for i in range(101, 141)]
    windows += [(1, long_title), (2, "项目计划 · 白板"), (3, "项目计划 › 画布"),
                (4, "协作空间"), (5, "冬日庭院.blend — Blender"), (6, "素材库"),
                (7, "分镜草稿"), (8, "分镜草稿")]
    with sources(windows):
        d = dialogs.LivePicker(panel, Settings())
        d.show()
        combo = d.source
        popup = expand(app, d, combo)
        assert combo.count() == 51 and combo.itemData(1)[1] == long_title
        assert popup.items.verticalScrollBar().maximum() > 0
        assert long_title in combo.itemData(1, Qt.ToolTipRole)
        assert not d.ok.isEnabled() and combo.currentData() is None
        save(d, "选择窗口")

        def select_group(name):
            """切换分类并取出仍能选到的真实行。"""
            button = next(b for b in popup.group.buttons() if b.text() == name)
            inside(button, popup)
            QTest.mouseClick(button, Qt.LeftButton)
            flush(app)
            return [i for i in range(combo.count()) if not popup.items.isRowHidden(i)]

        assert len(select_group("窗口")) == 7
        assert [combo.itemData(i)[0] for i in select_group("子窗口")] == [3]
        assert [combo.itemData(i)[3] for i in select_group("屏幕")] == [21, 22]
        rows = select_group("弹窗")
        assert len(rows) == len({combo.itemText(i) for i in rows}) == 40
        save(d, "筛选弹窗")
        popup.search.setText("3108")
        flush(app)
        assert popup.items.verticalScrollBar().maximum() == 0
        assert not combo.currentData()
        QTest.keyClick(popup.search, Qt.Key_Return)
        assert combo.currentData() == (108, "参考贴图", 3108, 0)
        assert "108, -108" in combo.toolTip() and d.ok.isEnabled()

        d.mode.setCurrentIndex(3)
        d.follow.setChecked(True)
        peer = d.peers[0]
        other = expand(app, d, peer)
        assert all(peer.itemData(i)[0] not in (0, 108) for i in range(1, peer.count()))
        other.search.setText("BLENDER")
        flush(app)
        rect = other.items.visualRect(other.items.currentIndex())
        QTest.mouseClick(other.items.viewport(), Qt.LeftButton, pos=rect.center())
        assert d.selected_source(False).peers[0].hwnd == 5

        popup = expand(app, d, combo)
        before = popup.size()
        popup.search.setText("不存在的标题")
        flush(app)
        assert popup.empty.isVisible() and not popup.items.currentIndex().isValid()
        QTest.keyClick(popup.search, Qt.Key_Return)
        assert popup.isVisible()
        popup.search.clear()
        flush(app)
        assert popup.size() == before and popup.items.currentIndex().row() == combo.currentIndex()
        QTest.keyClick(popup.search, Qt.Key_Escape)
        assert d.isVisible() and not popup.isVisible()
        assert combo.currentData()[0] == 108 and d.follow.isChecked() and peer.currentData()[0] == 5
        expand(app, d, combo)
        select_group("屏幕")
        QTest.keyClick(popup.search, Qt.Key_Down)
        QTest.keyClick(popup.search, Qt.Key_Return)
        assert combo.currentData() == (0, "显示器 2", 0, 22)
        assert not d.follow.isChecked() and not peer.currentData() and d.mode.currentIndex() == 0
        expand(app, d, combo)
        windows.clear()
        d.populate()
        assert not popup.isVisible() and not combo.currentData() and not d.ok.isEnabled()
        # 刷新后只剩屏幕，再从单一类别恢复多类别，首次展开就要按整行显示。
        popup = expand(app, d, combo)
        assert not popup.tabs.isVisible() and combo.count() == 3
        windows.append((6, "素材库"))
        d.populate()
        popup = expand(app, d, combo)
        assert popup.tabs.isVisible()
        d.dismiss.click()
        assert not popup.isVisible()
        d.deleteLater()

    # 普通下拉也须限制宽高。分别验证仅开麦和临时共享的选择语义。
    single = [(1, long_title)]
    with sources(single):
        d = dialogs.LivePicker(panel, Settings())
        d.voice.setChecked(True)
        d.show()
        d.models.addItems([long_title] * 24)
        flush(app)
        d.scroll.ensureWidgetVisible(d.models, 0, 4)
        d.models.showPopup()
        flush(app)
        menu = app.activePopupWidget()
        assert menu.width() <= d.models.width() and menu.height() <= 250
        assert d.models.view().verticalScrollBar().maximum() > 0
        d.models.hidePopup()
        d.source.setCurrentIndex(1)
        popup = expand(app, d, d.source)
        assert not popup.items.isRowHidden(0)
        QTest.keyClick(popup.search, Qt.Key_Up)
        QTest.keyClick(popup.search, Qt.Key_Return)
        assert d.source.currentData() is None and "仅麦克风" in d.source.currentText()
        d.dismiss.click()
        d.deleteLater()
        d = dialogs.LivePicker(panel, Settings(profiles=[replace(Settings().provider, name="合成", base_url="https://example.invalid", key_env="", vision=False)]))
        d.show()
        popup = expand(app, d, d.source)
        assert not popup.tabs.isVisible() and d.source.itemData(1)[1] == long_title
        single.clear()
        d.populate()
        d.source.showPopup()
        flush(app)
        assert popup.empty.isVisible() and not d.ok.isEnabled()
        QTest.keyClick(popup.search, Qt.Key_Return)
        assert d.result_options is None and popup.isVisible()
        single.append((1, long_title))
        d.populate()
        expand(app, d, d.source)
        QTest.keyClick(popup.search, Qt.Key_Return)
        d.once.setChecked(True)
        d.accept()
        chosen = d.result_options.source
        assert d.result_options.once and chosen.title == long_title and chosen.hwnd == 1 and not chosen.vision
        d.deleteLater()


def check_learning(app, panel, save):
    """使用合成场景与临时个人设置，验证预演失效、技能另存和纯文本提纲更新。"""
    from nowtime.application.skills import library, references
    from nowtime.ui.references import ReferenceDialog
    from nowtime.ui.skills import SkillDialog
    from tests.actions.test_skills import Workflows

    sample = Workflows()
    sample.setUp()
    try:
        owner = sample.c
        owner.panel = panel
        skill = library.change(owner, None, sample.skill)
        revised = replace(skill.adjust(sample.base.snapshot, "高度6厘米"), origin="编辑")
        view = SkillDialog(owner, (skill, revised, "照上次的雕塑基座再做一个，高度改成 6 厘米。"))
        view.show()
        flush(app)
        assert not view.ok.isEnabled()
        view.rehearse.click()
        save(view, "专业技能库")
        inside(view.ok, view)
        assert view.ready and view.ok.isEnabled()
        view.parameters.setText("高8厘米")
        assert not view.ok.isEnabled()
        view.rehearse.click()
        assert not view.ok.isEnabled()
        view.revise.click()
        assert view.draft.steps[-1].action["height"] == 8
        view.name.setText("另一组基座")
        view.create.click()
        assert len(owner.cfg.skills) == 2 and owner.session.skill_run is None
        original = view.selected
        assert original and original.revision == 1
        from nowtime.application.skills import review
        changed = library.change(owner, original, replace(original, steps=sample.skill.steps))
        owner.cfg.skill_results = [
            dict(key=review.signature(changed.export()), state="未完成", done=1, missing=2, seconds=5),
            dict(key=review.signature(original.export()), state="已核实", done=2, missing=0, seconds=3)]

        view.populate()
        view.listing.setCurrentIndex(next(i for i, row in enumerate(view.options) if row[1] and row[1].revision == 2))
        view.record.toggle.click()
        assert view.old.currentData() == original and view.draft == changed
        assert "可比较" in view.summary.text() and not view.ok.isEnabled()
        assert "高 8" in view.past.text()
        view.reopen.click()
        assert view.draft.steps == original.steps and view.selected.revision == 2
        assert not view.ok.isEnabled()
        view.more.toggle.click()
        view.tail.setCurrentIndex(1)
        view.append.click()
        assert view.draft.origin == "组合" and len(view.draft.steps) == 4
        assert not view.ok.isEnabled() and not view.selected
        view.rehearse.click()
        assert view.ok.isEnabled()
        view.close()

        note, omitted = references.outline("# 圆柱基座\n目的：建立新物体，保留原有选区\n## 操作步骤\n"
                                           "1. 核对场景单位和 3D 游标位置\n2. 新增圆柱体，半径 3 厘米，高 6 厘米\n"
                                           "核验：新增 1 个物体，尺寸正确，原选区保留\n限制：不适用于修改已有物体")
        assert not omitted
        references.change(owner, None, replace(note, software="Blender", version="5.2", category="基础建模"))
        view = ReferenceDialog(owner)
        view.show()
        view.query.setText("基座")
        save(view, "资料学习")
        inside(view.ok, view)
        assert view.form["steps"].toPlainText() == note.steps
        view.form["limits"].setPlainText("先确认目标")
        view.ok.click()
        assert owner.cfg.references[0]["revision"] == 2
        assert len(owner.cfg.skills) == 2 and owner.session.skill_run is None
        view.close()
        view = SkillDialog(owner)
        view.show()
        view.more.toggle.click()
        view.shelf.setCurrentIndex(1)
        assert "先确认目标" in view.material.text()
        assert not view.ok.isEnabled()
        view.close()
    finally:
        sample.doCleanups()


def main():
    """仅在独立的离屏进程中运行。预览按显式参数保存在构建目录。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--save", action="store_true")
    opts = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    for key in ("DEEPSEEK_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "DASHSCOPE_API_KEY",
                "DASHSCOPE_WORKSPACE_ID"):
        os.environ.pop(key, None)
    app = QApplication([])
    assert app.platformName() == "offscreen"
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf"):
        QFontDatabase.addApplicationFont(os.path.join(os.environ["WINDIR"], "Fonts", name))
    assert "Microsoft YaHei UI" in QFontDatabase.families()
    app.setStyleSheet(STYLE)
    overview = QPixmap(930, 720) if opts.save else None
    if overview is not None:
        overview.fill(Qt.transparent)

    def save(widget, name):
        """只渲染本测试创建的合成 Qt 组件。"""
        flush(app)
        if opts.save:
            picture = widget.grab()
            if popup := app.activePopupWidget():
                # 弹层是独立窗口，按两者实际位置合成，始终只渲染本进程的控件。
                bounds = widget.frameGeometry().united(popup.frameGeometry())
                picture = QPixmap(bounds.size() * widget.devicePixelRatioF())
                picture.setDevicePixelRatio(widget.devicePixelRatioF())
                picture.fill(Qt.transparent)
                with QPainter(picture) as painter:
                    for part in (widget, popup):
                        painter.drawPixmap(part.pos() - bounds.topLeft(), part.grab())
            assert picture.save(str(PROJECT_ROOT / "build" / f"界面-{name}.png"))
            if name in ("首页", "协作"):
                offset = QPoint(5 if name == "首页" else 470, (overview.height() - widget.height()) // 2)
                widget.render(overview, offset)

    with (patch.object(dialogs.desktop, "is_browser", return_value=False),
          patch.object(dialogs.gpu_ocr, "available", return_value=False)):
        panel = Panel(Settings(pointer_mode="preview"))
        check_panel(app, panel, save)
        check_goal(app, save)
        check_checkpoints(app, panel, save)
        with sources([(1, "文稿编辑器"), (2, "任务清单")]):
            check_dialogs(app, panel, save)
        check_choices(app, panel, save)
        check_learning(app, panel, save)
        if overview is not None:
            assert overview.save(str(PROJECT_ROOT / "build" / "界面-总览.png"))
        print("PASS offscreen", app.primaryScreen().size(), panel.devicePixelRatioF())


if __name__ == "__main__":
    main()
