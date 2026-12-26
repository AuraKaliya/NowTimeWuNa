"""装配桌面应用、唯一实例与退出顺序。"""

import os
import sys

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from nowtime.paths import PATHS
from nowtime.paths import ROOT
from nowtime.adapters.settings import Settings
from nowtime.application.ports import settings
from nowtime.ui.style import STYLE


def create_application():
    """在初始化桌面组件前固定临时目录与项目资源。"""
    tmp = PATHS.cache / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)

    app = QApplication(sys.argv)
    app.setApplicationName("NowTime")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "nowtime.ico")))
    app.setQuitOnLastWindowClosed(False)
    return app


def run():
    """唤回已有实例，或为新的会话装配界面并回收资源。"""
    agent = sys.argv[1:] in (["--workspace-agent"], ["--vm-agent"])
    app = create_application()
    tmp = PATHS.cache / "tmp"
    name = PATHS.instance
    lock = QLockFile(str(tmp / "nowtime.lock"))
    if not lock.tryLock(100):
        if agent:
            # 子端配对不唤回桌宠，也不改变当前工作窗口的焦点。
            return 0
        peer = QLocalSocket()
        peer.connectToServer(name)
        if peer.waitForConnected(1000):
            peer.disconnectFromServer()
        return 0
    if agent:
        try:
            from nowtime.ui import workspace_worker

            return workspace_worker.run(app)
        finally:
            lock.unlock()

    from nowtime.ui.controller import Companion
    from nowtime.ui.pet import live2d

    try:
        cfg = settings.load()
    except ValueError as exc:
        QMessageBox.warning(None, "NowTime", str(exc) + "\n本次以默认偏好启动。")
        cfg = Settings()
    live2d.enableLog(False)
    live2d.init()
    companion = Companion(cfg)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)

    def activate():
        """收到同一用户的唤回请求后显示当前面板。"""
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        companion.open()

    server.newConnection.connect(activate)
    server.listen(name)
    try:
        return app.exec()
    finally:
        server.close()
        companion.close()
        from nowtime.adapters.apps.browser.session import close_all

        close_all()
        lock.unlock()
