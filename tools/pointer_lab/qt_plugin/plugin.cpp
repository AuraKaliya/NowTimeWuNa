// Qt 5 公共启动插件。身份核对通过后只消费自有离屏夹具明确合成的输入。
#include <QApplication>
#include <QAbstractItemView>
#include <QTimer>
#include <QThread>
#include <QAbstractEventDispatcher>
#include "model_tool.h"
#include <QCryptographicHash>
#include <QFile>
#include <QGenericPlugin>
#include <QMouseEvent>
#include <QKeyEvent>
#include <QPlainTextEdit>
#include <QScopedValueRollback>
#include <QTextEdit>
#include <QTextBlock>
#include <QTextLayout>
#include "fixture.h"

static_assert(QT_VERSION == QT_VERSION_CHECK(5, 15, 2));

// 限制宿主构建和位置。没有注册到系统，也不接受外部对象标识和输入内容。
static bool matchesFixture() {
    if (!qApp || qgetenv("QT_QPA_PLATFORM") != "offscreen" ||
        QGuiApplication::platformName() != "offscreen" || QByteArray(qVersion()) != QT_VERSION_STR)
        return false;
    QFile file(QCoreApplication::applicationFilePath());
    if (file.fileName().compare(QString::fromUtf8(QByteArray::fromHex(FIXTURE_PATH)), Qt::CaseInsensitive))
        return false;
    QCryptographicHash sha(QCryptographicHash::Sha256);
    return file.open(QIODevice::ReadOnly) && sha.addData(&file) && sha.result().toHex() == FIXTURE_SHA;
}

class SecondCursor final : public QObject {
    bool busy = false, waiting = false;
    std::unique_ptr<CellGesture> gesture;
    QMetaObject::Connection idle, turn;
    QTimer expiry;
    QPointer<QObject> capturedPort;
    quint64 cancellation = 0;

    void disarm() {
        disconnect(idle);
        idle = {};
        disconnect(turn);
        turn = {};
        expiry.stop();
        waiting = false;
    }

    void cancel() {
        ++cancellation;
        disarm();
        gesture.reset();
    }

    // 普通零延时回调可能在用户的 undo、redo 或 push 尚未返回时执行。
    // 手动推进 WaitForMoreEvents 也会在原循环深度发出 aboutToBlock，所以再等一次
    // Qt 的延迟销毁。只销毁插件自己的空对象，绝不主动冲刷宿主事件或删除队列。
    void defer() {
        auto *dispatcher = QAbstractEventDispatcher::instance();
        if (!dispatcher) return cancel();
        waiting = true;
        expiry.start(1000);
        idle = connect(dispatcher, &QAbstractEventDispatcher::aboutToBlock, this, [this] {
            if (QThread::currentThread()->loopLevel() != 1) return cancel();
            disconnect(idle);
            idle = {};
            auto *boundary = new QObject(this);
            turn = connect(boundary, &QObject::destroyed, this, [this] {
                const bool inTime = expiry.remainingTime() > 0;
                disarm();
                QScopedValueRollback<bool> guard(busy, true);
                auto pending = std::move(gesture);
                if (pending && inTime && !QCoreApplication::closingDown()
                    && QThread::currentThread()->loopLevel() == 1)
                    pending->commit();
            });
            boundary->deleteLater();
        });
    }

    // 使用内置文本引擎校正用户选区的偏移。拒绝改写用户已选范围和已有重做分支。
    template<typename Editor> bool mark(Editor *editor, QMouseEvent *event) {
        if (busy || editor->isReadOnly() || !editor->isEnabled() || !editor->isUndoRedoEnabled()
                || editor->document()->isRedoAvailable()
                || !editor->textCursor().block().layout()->preeditAreaText().isEmpty())
            return true;
        // 未注册第二视口时只验证单控件应用，禁止覆盖另一视口中的用户选区。
        for (auto *view : QApplication::allWidgets()) {
            if (view == editor) continue;
            if (auto *text = qobject_cast<QTextEdit *>(view))
                if (text->textCursor().document() == editor->document()) return true;
            if (auto *plain = qobject_cast<QPlainTextEdit *>(view))
                if (plain->textCursor().document() == editor->document()) return true;
        }
        QScopedValueRollback<bool> guard(busy, true);
        auto peer = editor->cursorForPosition(event->pos());
        peer.select(QTextCursor::WordUnderCursor);
        auto user = editor->textCursor();
        if (!peer.hasSelection() || !(user.selectionEnd() < peer.selectionStart()
                                      || peer.selectionEnd() < user.selectionStart()))
            return true;
        // 从右至左插入两枚标记，保留原来的文字和格式，一次原生撤销应能移除两枚。
        const int start = peer.selectionStart();
        peer.beginEditBlock();
        peer.setPosition(peer.selectionEnd());
        peer.insertText("]");
        peer.setPosition(start);
        peer.insertText("[");
        peer.endEditBlock();
        return true;
    }

    // 只在自有封闭夹具里识别测试来源和获准视口，其他事件一律交还原生分发。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        const auto type = event->type();
        if (type == QEvent::KeyPress && static_cast<QKeyEvent *>(event)->key() == Qt::Key_Escape) {
            cancel();
            return false;
        }
        if (event->spontaneous()) return false;
        if (type == QEvent::MouseButtonPress || type == QEvent::MouseButtonRelease
            || type == QEvent::MouseMove || type == QEvent::MouseButtonDblClick) {
            auto *mouse = static_cast<QMouseEvent *>(event);
            // 本插件已经消费过按下时，视口中途注销也不能把剩余的移动与释放交给主端。
            // 只跟踪夹具中唯一的第二路鼠标。未标记的主端输入仍按原路径分发。
            const bool secondary = mouse->source() == Qt::MouseEventSynthesizedByApplication;
            const bool left = mouse->button() == Qt::LeftButton;
            auto *view = qobject_cast<QAbstractItemView *>(receiver->parent());
            const bool registered = view && view->viewport() == receiver && view->objectName() == "trial";
            if (secondary && capturedPort && (type == QEvent::MouseMove ||
                    (left && type == QEvent::MouseButtonRelease))) {
                const bool abandoned = receiver != capturedPort || !registered;
                if (type == QEvent::MouseButtonRelease) capturedPort.clear();
                if (abandoned) {
                    cancel();
                    return true;
                }
            }
            if (secondary && left && type == QEvent::MouseButtonPress) {
                if (capturedPort && !registered) cancel();
                capturedPort = registered ? receiver : nullptr;
            }
            if (!registered || !secondary) {
                if (type != QEvent::MouseButtonDblClick) return false;
                return textClick(receiver, mouse);
            }
            // 只支持单击。移动出起点后即使又回到原格，也不得提交，或把拖选漏给用户视口。
            if (type == QEvent::MouseMove) {
                if (gesture && !gesture->matches(view, mouse->pos())) cancel();
                return true;
            }
            if (mouse->button() != Qt::LeftButton) return false;
            if (type == QEvent::MouseButtonDblClick) {
                cancel();
                return true;
            }
            if (busy || waiting) return true;
            if (mouse->modifiers() != Qt::NoModifier || (type == QEvent::MouseButtonPress
                    ? mouse->buttons() != Qt::LeftButton : mouse->buttons() != Qt::NoButton)) {
                gesture.reset();
                return true;
            }
            if (type == QEvent::MouseButtonPress) {
                // 重复按下没有配对释放时放弃两段，不把上一手势的释放绑定到新对象。
                QScopedValueRollback<bool> guard(busy, true);
                if (gesture && gesture->detached()) gesture.reset();
                if (gesture) gesture.reset();
                else gesture = std::make_unique<CellGesture>(view, mouse->pos(), cancellation);
            } else if (gesture) {
                if (!gesture->matches(view, mouse->pos())) {
                    gesture.reset();
                    return true;
                }
                defer();
            }
            return true;
        }
        return false;
    }

    bool textClick(QObject *receiver, QMouseEvent *mouse) {
        if (mouse->source() != Qt::MouseEventSynthesizedByApplication ||
                mouse->button() != Qt::LeftButton || mouse->buttons() != Qt::LeftButton ||
                mouse->modifiers() != Qt::NoModifier)
            return false;
        auto *owner = receiver->parent();
        if (!owner || owner->objectName() != "trial")
            return false;
        if (auto *editor = qobject_cast<QPlainTextEdit *>(owner))
            return editor->viewport() == receiver && mark(editor, mouse);
        if (auto *editor = qobject_cast<QTextEdit *>(owner))
            return editor->viewport() == receiver && mark(editor, mouse);
        return false;
    }

public:
    SecondCursor() {
        expiry.setSingleShot(true);
        connect(&expiry, &QTimer::timeout, this, [this] { cancel(); });
        qApp->installEventFilter(this);
    }
};

class InputPlugin final : public QGenericPlugin {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "metadata.json")
public:
    // 启动参数、构建身份和实际平台三者都匹配时才注册，生命周期归 Qt 管理。
    QObject *create(const QString &key, const QString &spec) override {
        if (key != "nowtime-lab5" || spec != "trial" || !matchesFixture())
            return nullptr;
        return new SecondCursor;
    }
};

#include "plugin.moc"
