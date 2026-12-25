"""Windows entry point for both python -m nowtime and the bundled launcher."""

import os
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from .settings import Settings
from .style import STYLE


def main():
    root = Path(__file__).resolve().parents[1]
    tmp = root / "build" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)

    app = QApplication(sys.argv)
    app.setApplicationName("NowTime")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(str(root / "assets" / "nowtime.ico")))
    app.setQuitOnLastWindowClosed(False)
    name = "NowTime.DesktopCompanion.1"
    lock = QLockFile(str(tmp / "nowtime.lock"))
    if not lock.tryLock(100):
        peer = QLocalSocket()
        peer.connectToServer(name)
        if peer.waitForConnected(1000):
            peer.disconnectFromServer()
        return 0
    from .controller import Companion
    from .pet import live2d

    try:
        cfg = Settings.load()
    except ValueError as exc:
        QMessageBox.warning(None, "NowTime", str(exc) + "\n本次以默认偏好启动。")
        cfg = Settings()
    live2d.enableLog(False)
    live2d.init()
    companion = Companion(cfg)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)

    def activate():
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
        from .web_session import close_all

        close_all()
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())
