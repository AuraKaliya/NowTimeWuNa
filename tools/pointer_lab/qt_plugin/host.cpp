// 通用测试宿主，不引用插件类型、工厂或注册函数。只向自建控件投递离屏测试事件。
#include <QApplication>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLineEdit>
#include <QMouseEvent>
#include <QPlainTextEdit>
#include <QTextEdit>
#include <QTextBlock>
#include <QTextLayout>
#include <QInputMethodEvent>
#include <cstdio>
#ifdef Q_OS_WIN
#include <qt_windows.h>
#endif
#include "model_cases.h"
#include "canvas_cases.h"

// 根据原生文档光标查询测试位置，避免依赖字体宽度或固定像素。
template<typename Editor>
void click(Editor &edit, const QString &word, Qt::MouseEventSource source) {
    auto location = edit.document()->find(word);
    location.setPosition(location.selectionStart() + 1);
    const auto p = edit.cursorRect(location).center();
    QMouseEvent event(QEvent::MouseButtonDblClick, p, p, edit.viewport()->mapToGlobal(p),
                      Qt::LeftButton, Qt::LeftButton, Qt::NoModifier, source);
    QApplication::sendEvent(edit.viewport(), &event);
}

// 每次销毁上一实例后重建，跟踪文档、选区两个端点、编辑通知、焦点及历史。
template<typename Editor>
QJsonObject observe(const QString &mode) {
    QWidget surface;
    surface.resize(420, 140);
    Editor edit(&surface);
    QLineEdit other(&surface);
    other.setGeometry(0, 110, 400, 24);
    edit.setObjectName(mode == "outside" ? "elsewhere" : "trial");
    edit.resize(420, 100);
    const QString initial("left peer other right");
    edit.setPlainText(initial);
    surface.show();
    // 嵌套案例的键盘焦点留在另一控件，接入端不得为投递切回编辑器。
    QWidget *keyboard = mode == "nested" ? static_cast<QWidget *>(&other) : &edit;
    keyboard->setFocus();
    QApplication::processEvents();
    auto *doc = edit.document();
    if (mode == "redo") {
        QTextCursor temp(doc);
        temp.movePosition(QTextCursor::End);
        temp.insertText(" tail");
        doc->undo();
    }
    if (mode == "readonly") edit.setReadOnly(true);
    const bool after = mode == "reverse";
    auto user = doc->find(after ? "right" : "left");
    if (after) {
        const int first = user.selectionStart();
        user.setPosition(user.selectionEnd());
        user.setPosition(first, QTextCursor::KeepAnchor);
    }
    if (mode == "overlap") user.setPosition(doc->find("peer").selectionStart() + 1);
    if (mode == "preedit") user.movePosition(QTextCursor::End);
    edit.setTextCursor(user);
    Editor linked(&surface);
    linked.hide();
    if (mode == "linked") {
        linked.setDocument(doc);
        linked.setTextCursor(doc->find("peer"));
    }
    if (mode == "preedit") {
        QInputMethodEvent ime(QStringLiteral("pin"), {});
        QApplication::sendEvent(&edit, &ime);
    }
    auto composition = [&] { return edit.textCursor().block().layout()->preeditAreaText() == "pin"; };
    const int anchor = user.anchor(), position = user.position();
    const auto selected = user.selectedText();
    const bool ready = (mode != "preedit" || composition()) && keyboard->hasFocus() && doc->isRedoAvailable() == (mode == "redo")
                       && !doc->isUndoAvailable() && edit.toPlainText() == initial;

    int notices = 0, focusChanges = 0;
    bool stable = true, nested = false;
    const auto focus = QObject::connect(qApp, &QApplication::focusChanged, &edit,
                                        [&] { ++focusChanges; });
    const auto notice = QObject::connect(doc, &QTextDocument::contentsChanged, &edit, [&] {
        const auto c = edit.textCursor();
        stable &= c.selectedText() == selected && keyboard->hasFocus();
        if (++notices == 1 && mode == "nested") {
            nested = true;
            click(edit, "other", Qt::MouseEventSynthesizedByApplication);
        }
    });
    click(edit, "peer", mode == "ordinary" ? Qt::MouseEventNotSynthesized : Qt::MouseEventSynthesizedByApplication);
    QApplication::processEvents();
    QObject::disconnect(notice);
    QObject::disconnect(focus);
    const auto now = edit.textCursor();
    const QString result = edit.toPlainText();
    const bool changed = result == "left [peer] other right";
    const int delta = after && changed ? 2 : 0;
    const bool preserved = (mode != "preedit" || composition())
                           && (mode != "linked" || linked.textCursor().selectedText() == "peer") && stable && now.selectedText() == selected && now.anchor() == anchor + delta
                           && now.position() == position + delta;
    const bool native = now.selectedText().trimmed() == "peer";
    const bool focused = keyboard->hasFocus() && !focusChanges;
    bool history = false;
    if (changed && doc->isUndoAvailable()) {
        doc->undo();
        history = edit.toPlainText() == initial && !doc->isUndoAvailable() && doc->isRedoAvailable();
        doc->redo();
        history &= edit.toPlainText() == result && !doc->isRedoAvailable();
    } else if (!doc->isUndoAvailable() && result == initial) {
        history = !doc->isRedoAvailable();
        if (mode == "redo" && doc->isRedoAvailable()) {
            doc->redo();
            history = edit.toPlainText() == initial + " tail";
        }
    }
    return {{"editor", edit.metaObject()->className()}, {"mode", mode}, {"ready", ready},
            {"marked", changed}, {"untouched", result == initial}, {"notices", notices},
            {"native", native}, {"preserved", preserved}, {"focus", focused}, {"history", history},
            {"nested", nested}};
}

// 主进程仅运行合成试验，不连接文件、剪贴板、真实输入或外部程序。
int main(int argc, char **argv) {
    if (qgetenv("QT_QPA_PLATFORM") != "offscreen" || qgetenv("QT_OPENGL") != "software" ||
        !qgetenv("QT_QPA_GENERIC_PLUGINS").isEmpty() || QByteArray(qVersion()) != "5.15.2" ||
        !(argc == 1 || (argc == 3 && QByteArray(argv[1]) == "-plugin" && !QByteArray(argv[2]).startsWith('-'))))
        return 2;
#ifdef Q_OS_WIN
    // 故障只以进程退出码上报，禁止本离屏夹具弹出系统错误对话框。
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
#endif
    QCoreApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc, argv);
    if (app.platformName() != "offscreen") return 3;
    app.setQuitOnLastWindowClosed(false);
    QJsonArray cases;
    for (const auto mode : {"normal","reverse","nested","overlap","readonly","redo","outside","ordinary","linked","preedit"}) {
        cases.append(observe<QTextEdit>(mode));
        cases.append(observe<QPlainTextEdit>(mode));
    }
    QJsonObject output{{"qt", qVersion()}, {"platform", app.platformName()},
                       {"scale", app.devicePixelRatio()}, {"cases", cases}, {"models", Models::trials()},
                       {"reversals", Models::reversals()}, {"refreshes", Models::refreshes()},
                       {"drags", Models::drags()}, {"lifetimes", Models::lifetimes()},
                       {"canvas", Canvas::trials()}};
    puts(QJsonDocument(output).toJson(QJsonDocument::Compact).constData());
    return 0;
}
