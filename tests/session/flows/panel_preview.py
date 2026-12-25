"""使用 Qt 离屏平台和合成内容检查用户界面，可保存当前版本的预览。"""

import argparse
import base64
import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from nowtime.adapters.settings import Settings
from nowtime.application.collaboration import Collaboration
from nowtime.application.modes.duplex import DeepRoom
from nowtime.application.modes.native import NativeHub
from nowtime.core.actions import Plan
from nowtime.core.observation import Activity, Capability
from nowtime.ui import dialogs
from nowtime.ui.panel import Panel, review_text
from nowtime.ui.style import STYLE
from tests.support.paths import PROJECT_ROOT
from tests.support.session_frames import frame


def sources(combo, screens, single):
    """只产生两个虚构窗口和一块虚构屏幕，不枚举桌面。"""
    combo.blockSignals(True)
    combo.clear()
    combo.addItem("请选择窗口或显示器" if screens else "请选择窗口", None)
    for ident, name in enumerate(("文稿编辑器", "任务清单"), 1):
        combo.addItem(name, (ident, name, 300 + ident, 0))
    if screens:
        combo.addItem("屏幕 1", (0, "屏幕 1", 0, 3))
    combo.blockSignals(False)
    combo.filter("")
    combo.hint()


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
    for (caption, _, target, home), (item, actual) in zip(p.entries, p.routes, strict=True):
        assert item.text() == caption and actual is target
        inside(home, p.scroller.viewport())
        called = []
        target.clicked.connect(lambda _=False, record=called: record.append(True))
        home.click()
        item.trigger()
        assert len(called) == 2
        target.setEnabled(False)
        p.sync_menu()
        p.sync_entries()
        assert not home.isEnabled() and not item.isEnabled()
        target.setEnabled(True)
    p.sync_entries()
    p.sync_menu()
    p.welcome.rename("自定义的很长很长的角色名称" * 3)
    flush(app)
    inside(p.duplex, p.welcome)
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
    room = SimpleNamespace(c=owner, s=session, local=None, preview=None, analysis=None, text_reply=True,
                           floor=SimpleNamespace(waiting=False), started=0, voice_start=1, first_token=1.4, reused=0)
    DeepRoom.tick(room, 95, sample)
    assert "暂停" in p.scope_text.text() and "采样" not in p.scope_text.text()
    assert all(t in p.scope_text.toolTip() for t in ("采样 55", "编辑模式", "首字 400 ms"))
    save(p, "协作")
    facts.note("已核实 1/2 项。让出目标")
    call = SimpleNamespace(s=session, wire=SimpleNamespace(frames=3), request=None, began=0, working_after=None)
    NativeHub.tick(SimpleNamespace(call=call, c=owner), sample, "自主操作", 95)
    assert "1/2" in p.scope_text.text() and "让出目标" in p.scope_text.toolTip()
    assert "已上传 3 帧" in p.scope_text.toolTip()
    p.wait_for_frame()
    p.scope_status("语音对话")
    assert "恢复" in p.scope_text.text() and not p.overlay.isVisible()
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


def check_dialogs(app, panel, save):
    """覆盖主弹窗、权限切换、折叠与授权信息的固定位置，不连接任何服务。"""
    cfg = Settings()
    for cls, name in ((dialogs.Preferences, "偏好"), (dialogs.DeepPicker, "语音"),
                      (dialogs.LivePicker, "共享"), (dialogs.NativePicker, "通话"), (dialogs.PickWindow, "单次")):
        d = cls(panel, cfg.provider if cls is dialogs.PickWindow else cfg)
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
            assert d.source.currentData() is None
            if cls is dialogs.DeepPicker:
                save(d, name)
                assert d.text_reply.isChecked() and not d.advanced.body.isVisible()
                d.spoken_reply.click()
                assert d.spoken_reply.isChecked() and d.voices.isVisible() and not d.text_reply.isChecked()
                assert "计费" in d.notice.text()
                d.advanced.toggle.click()
                assert d.early.isVisible()
                d.text_reply.click()
                assert d.models.isVisible() and not d.spoken_reply.isChecked()
            d.source.setCurrentIndex(1)
            if cls is not dialogs.PickWindow:
                assert d.mode.currentIndex() == 0
                d.mode.setCurrentIndex(3)
                if cls is dialogs.LivePicker:
                    save(d, name)
                d.follow.setChecked(True)
                d.peers[0].setCurrentIndex(1)
                assert d.selected_source(False).peers
                d.browser.toggle.click()
                assert all(b.isVisible() for b in d.web_buttons)
                d.source.setCurrentIndex(2)
                assert d.mode.currentIndex() == 0 and not d.follow.isChecked()
                assert not d.selected_source(False).peers
                d.browser.toggle.click()
            if cls in (dialogs.PickWindow, dialogs.NativePicker):
                save(d, name)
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
        assert not d.isVisible()
        d.deleteLater()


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
            assert widget.grab().save(str(PROJECT_ROOT / "build" / f"界面-{name}.png"))
            if name in ("首页", "协作"):
                offset = QPoint(5 if name == "首页" else 470, (overview.height() - widget.height()) // 2)
                widget.render(overview, offset)

    with (patch.object(dialogs.Sources, "fill", sources),
          patch.object(dialogs.browser_controls, "is_browser", return_value=False),
          patch.object(dialogs.web_session, "find", return_value=None),
          patch.object(dialogs.gpu_ocr, "available", return_value=False),
          patch.object(dialogs, "check_credentials", side_effect=AssertionError("不访问服务"))):
        panel = Panel(Settings(pointer_mode="preview"))
        check_panel(app, panel, save)
        check_dialogs(app, panel, save)
        if overview is not None:
            assert overview.save(str(PROJECT_ROOT / "build" / "界面-总览.png"))
        print("PASS offscreen", app.primaryScreen().size(), panel.devicePixelRatioF())


if __name__ == "__main__":
    main()
