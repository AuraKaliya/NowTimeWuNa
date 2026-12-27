// 一个只依赖 Qt Designer 的离屏宿主。事件源只交付坐标和按键，不向接收端传对象或答案。
#include "form_host.h"
#include <QDomDocument>
#include <QEventLoop>
#include <QKeyEvent>
#include <QMouseEvent>
#include <QSignalBlocker>
#include <QTimer>

namespace Trial {

class Witness final : public QObject {
public:
    int received = 0;
    QPointer<Form> takeover;
    bool intervened = false;
    bool eventFilter(QObject *receiver, QEvent *e) override {
        if (takeover && !intervened && e->type() == QEvent::Move) {
            // 同步接管发生在目标移动通知里。不要重入撤销栈，也不主动补写。
            intervened = true;
            takeover->clearSelection();
            takeover->selectWidget(static_cast<QWidget *>(receiver));
        }
        if ((e->type() == QEvent::MouseButtonPress || e->type() == QEvent::MouseButtonRelease ||
             e->type() == QEvent::MouseMove) &&
            static_cast<QMouseEvent *>(e)->source() == Qt::MouseEventSynthesizedByApplication) ++received;
        return false;
    }
};

// 主端输入交给原生表单工具。第二路在宿主根窗口的坐标系中输入，未登记时不触发子控件拖放。
static void mouse(QWidget *receiver, QPoint p, QEvent::Type type, bool user = false) {
    QMouseEvent event(type, p, receiver->mapTo(receiver->window(),p), receiver->mapToGlobal(p),
        type == QEvent::MouseMove ? Qt::NoButton : Qt::LeftButton,
        type == QEvent::MouseButtonRelease ? Qt::NoButton : Qt::LeftButton, Qt::NoModifier,
        user ? Qt::MouseEventNotSynthesized : Qt::MouseEventSynthesizedByApplication);
    QApplication::sendEvent(receiver, &event);
}

static void key(int code) {
    auto *receiver = QApplication::focusWidget();
    if (!receiver) return;
    for (auto type : {QEvent::KeyPress, QEvent::KeyRelease}) {
        QKeyEvent event(type, code, Qt::ControlModifier);
        QApplication::sendEvent(receiver, &event);
    }
}

static void settle() {
    QEventLoop loop;
    QTimer::singleShot(8, &loop, &QEventLoop::quit);
    loop.exec();
}

// 检查每个组件的真实序列化位置，只归一化本次容许改变的坐标，整份 .ui 其余部分须相同。
static QString structure(Form *form, QWidget *a, QWidget *b, bool note = false) {
    QDomDocument document;
    if (!document.setContent(form->contents())) return {};
    auto widgets = document.elementsByTagName("widget");
    int checked = 0;
    bool sawNote = false;
    for (int i = 1; i < widgets.size(); ++i) {
        auto element = widgets.at(i).toElement();
        auto *item = form->mainContainer()->findChild<QWidget *>(element.attribute("name"));
        if (!item) return {};
        if (note && item == b) {
            for (auto p = element.firstChildElement("property"); !p.isNull(); p = p.nextSiblingElement("property")) {
                if (p.attribute("name") == "toolTip" && p.firstChildElement("string").text() == "primary") {
                    sawNote = true;
                    element.removeChild(p);
                    break;
                }
            }
        }
        for (auto prop = element.firstChildElement("property"); !prop.isNull(); prop = prop.nextSiblingElement("property")) {
            if (prop.attribute("name") != "geometry") continue;
            auto rect = prop.firstChildElement("rect");
            const QRect area(rect.firstChildElement("x").text().toInt(), rect.firstChildElement("y").text().toInt(),
                             rect.firstChildElement("width").text().toInt(), rect.firstChildElement("height").text().toInt());
            if (area != item->geometry()) return {};
            if (item == a || item == b) {
                rect.firstChildElement("x").firstChild().setNodeValue("x");
                rect.firstChildElement("y").firstChild().setNodeValue("y");
            }
            ++checked;
        }
    }
    return sawNote == note && checked == widgets.size()-1 && checked >= 2 ? document.toString(-1) : QString();
}

static QJsonObject observe(QWidget &host, Form *form, const QString &mode, bool reverse) {
    auto *container = form->mainContainer();
    auto *a = container->findChild<QWidget *>(reverse ? "orchard_29" : "one");
    auto *b = container->findChild<QWidget *>(reverse ? "stream_57" : "two");
    auto *mate = container->findChild<QWidget *>(reverse ? "two" : "stream_57");
    const bool press = mode == "press" || mode == "press_control";
    const bool multi = mode == "multi";
    auto *stack = form->commandHistory();
    auto *cursor = form->cursor();
    if (!a || !b || !mate || !stack || !cursor) return {};
    form->move(reverse ? 47 : 10, reverse ? 25 : 5);
    form->clearSelection();
    form->selectWidget(press ? mate : a);
    if (multi) form->selectWidget(mate);
    a->setFocus(Qt::OtherFocusReason);
    settle();
    auto center = [&](QWidget *w) { return w->mapTo(&host, w->rect().center()); };
    const auto primary = center(a);
    const auto start = center(b);
    const auto from = a->geometry(), original = b->geometry();
    const auto content = structure(form, a, b);
    bool ready = !content.isEmpty() && host.childAt(primary) == a && host.childAt(start) == b
        && cursor->isWidgetSelected(press ? mate : a) && !cursor->isWidgetSelected(b)
        && Form::findFormWindow(b) == form && host.isActiveWindow()
        && QApplication::focusWidget() && Form::findFormWindow(QApplication::focusWidget()) == form;
    const bool pair = mode == "merged" || mode == "saved_pair";
    const bool before = pair || mode == "arrows" || mode == "redo" || mode == "rewind" || mode == "save";
    if (before) {
        key(Qt::Key_Right);
        settle();
        if (mode == "redo") stack->undo();
        else if (mode != "save" && mode != "merged") stack->setClean();
    }
    if (press) {
        mouse(a, a->rect().center(), QEvent::MouseButtonPress, true);
        settle();
    }
    ready &= cursor->isWidgetSelected(a) && cursor->isWidgetSelected(mate) == multi;
    const auto base = a->geometry();
    const auto who = cursor->current();
    const auto keyboard = QApplication::focusWidget();
    const auto previous = stack->index(), clean = stack->cleanIndex();
    const auto *priorCommand = stack->count() ? stack->command(0) : nullptr;
    const bool mixed = mode == "mixed" || mode == "mixed_held";
    const bool unlogged = mixed || mode == "empty" || mode == "drift" || mode == "empty_held";
    const auto point = mode == "cover" ? center(a) - start : (reverse ? QPoint(-29, -16) : QPoint(26,19));
    const bool control = mode == "press_control" || mode == "key_control";
    auto intact = [&] {
        return cursor->current() == who && cursor->selectedWidgetCount() == 1 + int(multi)
            && cursor->isWidgetSelected(a) && cursor->isWidgetSelected(mate) == multi
            && !cursor->isWidgetSelected(b) && QApplication::focusWidget() == keyboard;
    };
    bool preserved = intact();
    QJsonArray samples;
    auto sample = [&](const char *phase) {
        samples.append(QJsonObject{{"phase",phase}, {"ax",a->x()}, {"ay",a->y()}, {"bx",b->x()}, {"by",b->y()},
                                  {"index",stack->index()}, {"count",stack->count()}, {"same",intact()},
                                  {"owner",cursor->isWidgetSelected(a)}, {"peer",cursor->isWidgetSelected(b)},
                                  {"selected",cursor->selectedWidgetCount()}, {"focus",keyboard == QApplication::focusWidget()}});
    };
    sample("start");
    QWidget *root = &host;
    Witness spy;
    root->installEventFilter(&spy);
    if (mode == "post") {
        spy.takeover = form;
        b->installEventFilter(&spy);
    }
    int notices = 0;
    QObject::connect(stack, &QUndoStack::indexChanged, &spy, [&] { ++notices; preserved &= intact(); });
    int focusChanges = 0, selections = 0;
    auto focusSignal = QObject::connect(qApp, &QApplication::focusChanged, &spy, [&] { ++focusChanges; });
    auto SelectSignal = QObject::connect(form, &Form::selectionChanged, &spy, [&] { ++selections; preserved &= intact(); });
    if (!control) mouse(root, start, QEvent::MouseButtonPress);
    sample("down");
    if (pair || mode == "during" || mode == "key_control" || mode == "two_keys") key(Qt::Key_Right);
    if (mode == "two_keys") key(Qt::Key_Down);
    if (mode == "key_held" || mode == "empty_held" || mode == "mixed_held") {
        QKeyEvent pressKey(QEvent::KeyPress, mode == "key_held" ? Qt::Key_Right : Qt::Key_Shift, Qt::ControlModifier);
        QApplication::sendEvent(keyboard, &pressKey);
    }
    // 未入栈位移可能恰好伴随目标属性命令、空命令或又一笔原生移动。
    if (unlogged) a->move(a->pos() + QPoint(1,0));
    if (mixed) cursor->setWidgetProperty(b, "toolTip", QString("primary"));
    if (mode == "empty" || mode == "empty_held") stack->push(new QUndoCommand("unrelated"));
    if (mode == "empty_held" || mode == "mixed_held") {
        QKeyEvent up(QEvent::KeyRelease, Qt::Key_Shift, Qt::ControlModifier);
        QApplication::sendEvent(keyboard, &up);
    }
    if (mode == "drift") key(Qt::Key_Right);
    if (!control) mouse(root, start + point/2, QEvent::MouseMove);
    sample("move");
    const bool staged = b->geometry() == original;
    if (!control) mouse(root, start + point, QEvent::MouseButtonRelease);
    sample("up");
    const bool queued = b->geometry() == original;
    if (mode == "late") key(Qt::Key_Right);
    if (mode == "key_held") {
        QKeyEvent up(QEvent::KeyRelease, Qt::Key_Right, Qt::ControlModifier);
        QApplication::sendEvent(keyboard, &up);
    }
    if (mode == "focus_return") {
        b->setFocus(Qt::OtherFocusReason);
        ready &= QApplication::focusWidget() == b;
        a->setFocus(Qt::OtherFocusReason);
        ready &= QApplication::focusWidget() == a;
    }
    if (mode == "returned") {
        b->move(original.x()+1, original.y());
        b->move(original.topLeft());
    }
    if (mode == "renamed") {
        const auto name = b->objectName();
        b->setObjectName("temporary_identity");
        b->setObjectName(name);
    }
    if (mode == "target_press") {
        mouse(b, b->rect().center(), QEvent::MouseButtonPress, true);
        mouse(b, b->rect().center(), QEvent::MouseButtonRelease, true);
    }
    if (mode == "save") stack->setClean();
    if (mode == "switch") {
        auto *mgr = form->core()->formWindowManager();
        mgr->setActiveFormWindow(nullptr);
        ready &= !mgr->activeFormWindow();
        mgr->setActiveFormWindow(form);
    }
    if (mode == "rebind") {
        form->unmanageWidget(b);
        ready &= !form->isManaged(b);
        form->manageWidget(b);
        ready &= form->isManaged(b);
    }
    if (mode == "takeover") {
        form->selectWidget(b);
        ready &= cursor->isWidgetSelected(b);
        form->clearSelection();
        form->selectWidget(a);
    }
    if (mode == "features") {
        const auto old = form->features();
        form->setFeatures(Form::Feature(int(old) & ~int(Form::EditFeature)));
        ready &= !form->hasFeature(Form::EditFeature);
        form->setFeatures(old);
        ready &= form->hasFeature(Form::EditFeature);
    }
    if (mode == "rewind") {
        stack->undo();
        stack->redo();
    }
    if (mode == "escape") {
        QKeyEvent stop(QEvent::KeyPress, Qt::Key_Escape, Qt::NoModifier);
        QApplication::sendEvent(&host, &stop);
    }
    if (mode == "silent") {
        QSignalBlocker signalsOff(stack);
        settle();
    } else settle();
    sample("published");
    QObject::disconnect(focusSignal);
    QObject::disconnect(SelectSignal);
    const auto user = a->geometry(), actual = b->geometry();
    const auto published = stack->index();
    const auto *latest = published ? stack->command(published - 1) : nullptr;
    const int identity = latest ? latest->id() : -2;
    const bool marked = actual == original.translated(point);
    const bool hit = host.childAt(center(a)) == a;
    const bool xml = structure(form, a, b, mixed) == content;
    preserved &= intact();
    const int changes = notices;
    root->removeEventFilter(&spy);
    if (mode == "post") b->removeEventFilter(&spy);
    QObject::disconnect(stack, nullptr, &spy, nullptr);
    if (press) mouse(a, a->rect().center(), QEvent::MouseButtonRelease, true);
    const QPoint extra(8,-8);
    if (mode == "serial") {
        const auto again = center(b);
        mouse(&host, again, QEvent::MouseButtonPress);
        mouse(&host, again + extra/2, QEvent::MouseMove);
        mouse(&host, again + extra, QEvent::MouseButtonRelease);
        settle();
    }
    const bool serial = mode == "serial" && b->geometry() == original.translated(point + extra);
    if (mode == "arrows") key(Qt::Key_Down);
    settle();
    sample("last");
    const auto last = a->geometry();
    const bool kept = intact();
    const bool taken = cursor->isWidgetSelected(b) && cursor->current() == b && !cursor->isWidgetSelected(a);
    const bool dirty = form->isDirty();
    const int index = stack->index(), count = stack->count();
    const int checkpoint = mode == "save" ? 1 : clean;
    // 根据主端实际下达的方向键与观察到的第二路结果重建预期时间线，独立于插件的对象绑定。
    struct Frame { QRect owner, peer; bool note; };
    QVector<Frame> steps;
    Frame frame{from, original, false};
    if (unlogged) frame.owner.translate(1,0);
    steps.append(frame);
    if (before || mode == "during" || mode == "late" || mode == "key_control" || mode == "drift"
        || mode == "key_held" || mode == "two_keys") {
        frame.owner.translate(1,0);
        steps.append(frame);
    }
    if (pair) {
        frame.owner.translate(1,0);
        if (mode == "merged") steps.last() = frame;
        else steps.append(frame);
    }
    if (mode == "two_keys") {
        frame.owner.translate(0,1);
        steps.append(frame);
    }
    if (mixed || mode == "empty" || mode == "empty_held") {
        frame.note = mixed;
        steps.append(frame);
    }
    if (marked) {
        frame.peer.translate(point);
        steps.append(frame);
    }
    if (serial) {
        frame.peer.translate(extra);
        steps.append(frame);
    }
    if (mode == "arrows") {
        frame.owner.translate(0,1);
        steps.append(frame);
    }
    QJsonArray trace;
    bool history = (!priorCommand || stack->command(0) == priorCommand) && count == steps.size()-1 && index == count - int(mode == "redo");
    bool selection = true, exact = true, checkpointOk = true;
    const auto initialCommand = count ? stack->command(0) : nullptr;
    auto verify = [&](int i) {
        QApplication::processEvents();
        trace.append(stack->index());
        history &= stack->index() == i && stack->count() == count && i < steps.size()
            && (!count || stack->command(0) == initialCommand);
        if (i < 0 || i >= steps.size()) return;
        const auto &expected = steps.at(i);
        selection &= (mode == "target_press" || spy.intervened) ? cursor->isWidgetSelected(b) : intact();
        exact &= a->geometry() == expected.owner && b->geometry() == expected.peer
              && structure(form, a, b, expected.note) == content && host.childAt(center(a)) == a;
        checkpointOk &= stack->cleanIndex() == checkpoint && stack->isClean() == (i == checkpoint)
                        && form->isDirty() == (i != checkpoint);
    };
    verify(index);
    // 此时独立手势已经析构，回放完全由宿主自己的命令栈驱动。
    for (int i = index - 1; i >= 0; --i) { stack->undo(); verify(i); }
    for (int i = 1; i <= count; ++i) { stack->redo(); verify(i); }
    if (mode == "redo") { stack->undo(); verify(0); }
    const auto endA = a->geometry(), endB = b->geometry();
    stack->clear();
    const bool cleared = !stack->count() && !stack->canRedo() && !stack->canUndo()
                      && a->geometry() == endA && b->geometry() == endB;
    return {{"mode",mode}, {"reverse",reverse}, {"ready",ready}, {"staged",staged}, {"queued",queued},
            {"received",spy.received}, {"marked",marked}, {"unchanged",actual == original}, {"stable",preserved},
            {"hit",hit}, {"xml",xml}, {"notices",changes}, {"base",previous}, {"published",published},
            {"index",index}, {"count",count}, {"clean",checkpoint}, {"dirty",dirty}, {"serial",serial},
            {"selection",selection}, {"exact",exact}, {"checkpoint",checkpointOk}, {"cleared",cleared},
            {"history",history}, {"trace",trace}, {"targetSelected",taken},
            {"dx",user.x()-from.x()}, {"dy",last.y()-from.y()}, {"prior",base.x()-from.x()},
            {"samples",samples}, {"focusChanges",focusChanges}, {"selections",selections},
            {"intervened",spy.intervened}, {"identity",identity}, {"keyboardOnPrimary",keyboard == a}, {"kept",kept}, {"tool",form->currentTool()}};
}

int collect(QApplication &app, QWidget &host, const FormRunner &run) {
    // 同一根窗口还没有表单时，未登记的三段合成事件仍应进入原窗口。
    Witness foreign;
    host.installEventFilter(&foreign);
    mouse(&host, QPoint(12,14), QEvent::MouseButtonPress);
    mouse(&host, QPoint(15,15), QEvent::MouseMove);
    mouse(&host, QPoint(18,16), QEvent::MouseButtonRelease);
    host.removeEventFilter(&foreign);
    QJsonArray rows;
    // 不同名称、同样的可见文字、不同的控件类和相反的方位。
    QString ui = QString::fromUtf8(fixture);
    ui.replace("three", "stream_57").replace("four", "orchard_29");
    for (const auto caption : {"One", "Two", "Three", "Four"})
        ui.replace(QString(">") + caption + "<", ">Twin<");
    for (const auto mode : {"normal","key_control","during","late","arrows","press_control","press",
                            "takeover","features","rewind","escape","silent","cover","redo",
                            "multi","serial","mixed","save","switch","rebind","target_press","empty","drift",
                            "key_held","two_keys","empty_held","returned","renamed","mixed_held","post",
                            "merged","saved_pair","focus_return"}) {
        for (bool reverse : {false,true}) {
            if (!run([&](Form *form) {
                rows.append(observe(host, form, mode, reverse));
                return true;
            }, ui)) return 4;
        }
    }
    QJsonObject report{{"qt",qVersion()}, {"platform",app.platformName()}, {"scale",app.devicePixelRatio()},
                       {"foreign",foreign.received}, {"cases",rows}};
    puts(QJsonDocument(report).toJson(QJsonDocument::Compact).constData());
    return 0;
}

}

int main(int argc, char **argv) {
    if (!(argc == 1 || (argc == 3 && QByteArray(argv[1]) == "-plugin" && !QByteArray(argv[2]).startsWith('-'))))
        return 2;
    return runDesigner(argc, argv, [](QApplication &app, QWidget &host, const FormRunner &run) {
        return Trial::collect(app, host, run);
    });
}
