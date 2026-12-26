// Qt 5 公共启动插件。身份核对通过后只消费自有离屏夹具明确合成的双击。
#include <QApplication>
#include <QCryptographicHash>
#include <QFile>
#include <QGenericPlugin>
#include <QMouseEvent>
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
    bool busy = false;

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
        if (event->type() != QEvent::MouseButtonDblClick || event->spontaneous())
            return false;
        auto *mouse = static_cast<QMouseEvent *>(event);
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
    SecondCursor() { qApp->installEventFilter(this); }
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
