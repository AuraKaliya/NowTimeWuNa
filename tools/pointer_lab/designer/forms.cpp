#include "form_edit.h"
#include <QtXml/QDomDocument>
// 在离屏测试进程嵌入原装 Qt Designer 表单编辑引擎，仅操作内存中的合成 .ui。
#include <QtDesigner/QDesignerComponents>
#include <QtDesigner/QDesignerFormEditorInterface>
#include <QtDesigner/QDesignerFormWindowInterface>
#include <QtDesigner/QDesignerFormWindowCursorInterface>
#include <QtDesigner/QDesignerFormWindowManagerInterface>
#include <QtDesigner/QDesignerIntegration>
#include <QtDesigner/QDesignerPropertyEditorInterface>
#include <QtDesigner/QDesignerObjectInspectorInterface>
#include <QtDesigner/QDesignerActionEditorInterface>
#include <QtWidgets/QApplication>
#include <QtWidgets/QUndoStack>
#include <QtCore/QSettings>
#include <QtCore/QDir>
#include <QtCore/QPointer>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <cstdio>

using Form = QDesignerFormWindowInterface;
using Core = QDesignerFormEditorInterface;

const char fixture[] = R"UI(<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>Lab</class>
 <widget class="QWidget" name="Lab">
  <property name="geometry"><rect><x>0</x><y>0</y><width>580</width><height>340</height></rect></property>
  <widget class="QPushButton" name="one">
   <property name="geometry"><rect><x>40</x><y>40</y><width>108</width><height>38</height></rect></property>
   <property name="text"><string>One</string></property>
  </widget>
  <widget class="QPushButton" name="two">
   <property name="geometry"><rect><x>320</x><y>40</y><width>108</width><height>38</height></rect></property>
   <property name="text"><string>Two</string></property>
  </widget>
  <widget class="QLabel" name="three">
   <property name="geometry"><rect><x>40</x><y>160</y><width>108</width><height>38</height></rect></property>
   <property name="text"><string>Three</string></property>
  </widget>
  <widget class="QLabel" name="four">
   <property name="geometry"><rect><x>320</x><y>160</y><width>108</width><height>38</height></rect></property>
   <property name="text"><string>Four</string></property>
  </widget>
 </widget>
 <resources/>
 <connections/>
</ui>)UI";

// 对照序列化后的 UI、控件几何和原生历史。测试值不会传给编辑工具。
static bool verifyXml(Form *form, QWidget *widget, const QRect &expected, const QString &tip = {}) {
    QDomDocument doc;
    if (!doc.setContent(form->contents())) return false;
    const auto widgets = doc.elementsByTagName("widget");
    for (int i = 0; i < widgets.size(); ++i) {
        const auto item = widgets.at(i).toElement();
        if (item.attribute("name") != widget->objectName()) continue;
        QRect area;
        QString note;
        for (auto p = item.firstChildElement("property"); !p.isNull(); p = p.nextSiblingElement("property")) {
            if (p.attribute("name") == "toolTip") note = p.firstChildElement("string").text();
            if (p.attribute("name") == "geometry") {
                const auto r = p.firstChildElement("rect");
                area = QRect(r.firstChildElement("x").text().toInt(), r.firstChildElement("y").text().toInt(),
                             r.firstChildElement("width").text().toInt(), r.firstChildElement("height").text().toInt());
            }
        }
        return area == expected && widget->geometry() == expected && note == tip;
    }
    return false;
}

// 使用真实的附属窗口、选择模型和命令栈。载入后才安装定向工具。
static bool trial(Form *form, bool swap, bool multi, bool reverse, QJsonArray &trace, bool sheet = false, bool clean = false) {
    auto find = [&](const char *name) { return form->mainContainer()->findChild<QWidget *>(name); };
    auto *a = find(swap ? "three" : "one"), *b = find(swap ? "four" : "two");
    auto *c = find(swap ? "one" : "three"), *d = find(swap ? "two" : "four");
    if (!a || !b || !c || !d) return false;
    const auto ar = a->geometry(), br = b->geometry(), cr = c->geometry(), dr = d->geometry();
    auto cursor = form->cursor();
    auto history = form->commandHistory();
    form->clearSelection();
    form->selectWidget(a);
    if (multi) form->selectWidget(c);
    QApplication::processEvents();
    const auto first = cursor->current();
    const auto focus = QApplication::focusWidget();
    auto intact = [&] {
        return cursor->current() == first && cursor->selectedWidgetCount() == (multi ? 2 : 1)
            && cursor->isWidgetSelected(a) && cursor->isWidgetSelected(c) == multi
            && !cursor->isWidgetSelected(b) && !cursor->isWidgetSelected(d)
            && QApplication::focusWidget() == focus;
    };
    if (!intact() || history->index() != 0 || history->count() != 0) return false;
    // 对照操作。用当前选区命令只能修改用户所选项。保留这条用户历史作为保护对象。
    const QString note = "selection-control";
    cursor->setProperty("toolTip", note);
    QApplication::processEvents();
    if (history->index() != 1 || !verifyXml(form, a, ar, note) || !verifyXml(form, b, br)
        || !verifyXml(form, c, cr, multi ? note : QString()) || !verifyXml(form, d, dr)) return false;
    QObject watcher;
    bool stable = true, nestedRefused = false;
    // 仅在布置夹具时标记用户刚保存的基点。工具不能调用 setClean 或 setDirty。
    if (clean) history->setClean();
    const int baseline = history->cleanIndex();
    if (history->isClean() != clean || form->isDirty() == clean) return false;
    int checks = 0, formChanges = 0, cleanChanges = 0;
    QObject::connect(form, &Form::changed, &watcher, [&] { ++formChanges; });
    QObject::connect(history, &QUndoStack::cleanChanged, &watcher, [&](bool) { ++cleanChanges; });
    auto observe = [&] { ++checks; stable &= intact(); };
    QObject::connect(form, &Form::selectionChanged, &watcher, observe);
    QObject::connect(history, &QUndoStack::indexChanged, &watcher, observe);
    FormEdit edit(form, b);
    QObject::connect(history, &QUndoStack::indexChanged, &watcher, [&] {
        nestedRefused = !edit.moveBy(QPoint(1,1)) && !edit.replay(false) && !edit.replay(true);
    });
    const QPoint delta = reverse ? QPoint(-22,-12) : QPoint(22,12);
    QJsonArray indices{history->index()};
    for (int step = 0; step < 3; ++step) {
        const int previousChanges = formChanges;
        const auto entry = sheet ? FormEdit::Entry::PropertyCommand : FormEdit::Entry::CursorMacro;
        const bool accepted = !step ? edit.moveBy(delta, entry) : edit.replay(step == 2);
        QApplication::processEvents();
        indices.append(history->index());
        const bool cleanNow = clean && step == 1;
        if (formChanges <= previousChanges || history->isClean() != cleanNow || form->isDirty() == cleanNow
            || history->cleanIndex() != baseline || cleanChanges != (clean ? step+1 : 0)) return false;
        if (!accepted || !nestedRefused || !stable || !intact() || history->count() != 2
            || history->index() != (step == 1 ? 1 : 2) || !verifyXml(form, b, step == 1 ? br : br.translated(delta))
            || !verifyXml(form, a, ar, note) || !verifyXml(form, c, cr, multi ? note : QString())
            || !verifyXml(form, d, dr)) return false;
        nestedRefused = false;
    }
    if (checks < 3) return false;
    QObject::disconnect(history, nullptr, &watcher, nullptr);
    QObject::disconnect(form, nullptr, &watcher, nullptr);
    // 新用户命令落在第二路之上，严禁重放旧凭据。
    cursor->setProperty("toolTip", QString("later"));
    QApplication::processEvents();
    if (history->index() != 3 || edit.replay(false) || history->index() != 3
        || !verifyXml(form, a, ar, "later") || !verifyXml(form, b, br.translated(delta))) return false;
    indices.append(history->index());
    trace.append(QJsonObject{{"type", b->metaObject()->className()}, {"multi", multi}, {"dx", delta.x()},
                             {"indices", indices}, {"callbacks", checks}, {"clean", clean},
                             {"clean_changes", cleanChanges}, {"form_changes", formChanges}});
    return true;
}

// 对照各类宿主拒绝条件。每次重新建立用户选择，不用输入名称决定能否进入编辑。
static bool conflicts(Form *form, QJsonArray &guards) {
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    if (!a || !b) return false;
    const auto br = b->geometry();
    auto stack = form->commandHistory();
    const QPoint delta(8, 10);
    auto choose = [&](QWidget *w) {
        form->clearSelection(); form->selectWidget(w);
        QApplication::processEvents();
    };
    choose(a);
    if (FormEdit(form,a).prepared() || FormEdit(form,form->mainContainer()).prepared()) return false;
    guards.append("user_target");
    {
        FormEdit queued(form,b);
        if (!queued.prepared()) return false;
        choose(b); choose(a);
        if (queued.moveBy(delta) || queued.uncertain()) return false;
        guards.append("reselection");
    }
    {
        FormEdit changed(form,b);
        if (!changed.prepared()) return false;
        b->move(br.topLeft() + delta); b->move(br.topLeft());
        if (changed.moveBy(delta)) return false;
        guards.append("same_position");
    }
    {
        FormEdit pending(form,b);
        form->beginCommand("User editing");
        const bool blocked = !pending.moveBy(delta) && !FormEdit(form,b).prepared();
        form->cursor()->setProperty("toolTip", QString("owner"));
        form->endCommand();
        if (!blocked || stack->index() != 1 || !verifyXml(form,b,br)) return false;
        guards.append("open_macro");
    }
    stack->undo();
    QApplication::processEvents();
    if (!stack->canRedo() || FormEdit(form,b).prepared() || !stack->canRedo()) return false;
    stack->redo();
    if (!verifyXml(form,a,a->geometry(),"owner") || !verifyXml(form,b,br)) return false;
    guards.append("redo");
    {
        FormEdit waiting(form, b);
        if (!waiting.prepared()) return false;
        auto mgr = form->core()->formWindowManager();
        mgr->setActiveFormWindow(nullptr);
        mgr->setActiveFormWindow(form);
        if (waiting.moveBy(delta)) return false;
        guards.append("inactive");
    }
    return stack->count() == 1 && stack->index() == 1 && verifyXml(form,b,br);
}

// 栈有容量限制时不能挤掉用户命令。宏开始时发生接管必须阻断，单独记录空宏副作用。
static bool limits(Form *form, bool reenter, QJsonObject &record) {
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    if (!a || !b) return false;
    auto stack = form->commandHistory();
    const auto br = b->geometry();
    form->clearSelection();
    form->selectWidget(a);
    QApplication::processEvents();
    if (!reenter) stack->setUndoLimit(1);
    form->cursor()->setProperty("toolTip", "primary");
    QApplication::processEvents();
    if (stack->count() != 1 || stack->index() != 1) return false;
    const auto prior = stack->command(0);
    FormEdit edit(form, b);
    QObject watcher;
    bool nested = false;
    if (reenter) {
        QObject::connect(stack, &QUndoStack::canUndoChanged, &watcher, [&](bool enabled) {
            if (!enabled && !nested) {
                nested = true;
                form->selectWidget(b);
            }
        });
    }
    if (edit.prepared() != reenter || edit.moveBy(QPoint(16, 8), FormEdit::Entry::CursorMacro)) return false;
    QApplication::processEvents();
    if (stack->command(0) != prior || b->geometry() != br || !verifyXml(form,b,br)
        || !verifyXml(form, a, a->geometry(), "primary")) return false;
    if (!reenter) {
        if (stack->count() != 1 || edit.uncertain()) return false;
        stack->undo();
        const bool kept = verifyXml(form,a,a->geometry());
        stack->redo();
        record["limit_protected"] = kept;
        return kept && verifyXml(form,a,a->geometry(),"primary");
    }
    const bool empty = stack->count() == 2 && stack->command(1)->childCount() == 0;
    record["nested_blocked"] = nested && edit.uncertain();
    record["empty_macro"] = empty;
    return nested && edit.uncertain() && (empty || stack->count() == 1);
}

// 单独保留连续属性命令被合并的对照，并检查分组后能精确回到用户最后一次写入。
static bool compression(Form *form, QJsonObject &result) {
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    const auto start = b->geometry();
    auto stack = form->commandHistory();
    form->clearSelection();
    form->selectWidget(a);
    QApplication::processEvents();
    auto cursor = form->cursor();
    for (int i : {1,2,3}) {
        cursor->setWidgetProperty(b, "geometry", start.translated(i * 2, i * 3));
        if (stack->index() != 1 || stack->count() != 1 || b->geometry() != start.translated(i * 2, i * 3))
            return false;
    }
    const auto userLast = b->geometry();
    FormEdit peer(form,b);
    if (!peer.moveBy(QPoint(-12,4), FormEdit::Entry::CursorMacro) || stack->count() != 2 || !peer.replay(false)
        || !verifyXml(form,b,userLast)) return false;
    stack->undo();
    result["merged_commands"] = 3;
    result["separate_step"] = stack->index() == 0 && verifyXml(form,b,start);
    return result["separate_step"].toBool();
}

// 直接命令对照。前后均是同一控件的用户原生属性写入，禁止跨来源合并。
static bool nativeSequence(Form *form, QJsonObject &boundary) {
    const auto useSheet = FormEdit::Entry::PropertyCommand;
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    if (!a || !b) return false;
    auto *stack = form->commandHistory();
    auto *cursor = form->cursor();
    const QRect start = b->geometry();
    const QRect first = start.translated(12, 0);
    const QRect peer = first.translated(0, 8);
    const QRect last = peer.translated(10, 0);
    form->clearSelection();
    form->selectWidget(a);
    QApplication::processEvents();
    cursor->setWidgetProperty(b, "geometry", first);
    if (stack->index() != 1 || !verifyXml(form,b,first)) return false;
    stack->setClean();
    const auto *existing = stack->command(0);
    {
        FormEdit pending(form,b);
        if (!pending.prepared()) return false;
        form->selectWidget(b);
        QApplication::processEvents();
        form->selectWidget(b, false);
        QApplication::processEvents();
        if (pending.moveBy(QPoint(0,8),useSheet) || !stack->isClean() || stack->count() != 1 ||
            stack->command(0) != existing || !verifyXml(form,b,first)) return false;
    }
    int disabled = 0;
    {
        // 与旧路线同一个同步接管入口，单条命令没有开启空宏的阶段。
        QObject watcher;
        QObject::connect(stack, &QUndoStack::canUndoChanged, &watcher, [&](bool enabled) {
            if (!enabled) {
                ++disabled;
                form->selectWidget(b);
            }
        });
        FormEdit command(form,b);
        if (!command.moveBy(QPoint(0,8),useSheet) || disabled || !verifyXml(form,b,peer) ||
            stack->count() != 2 || stack->command(1)->id() != -1 || stack->command(1)->childCount()) return false;
    }
    // 工具对象已经销毁。下面全部由原生栈直接执行，不能依赖请求的生命周期。
    cursor->setWidgetProperty(b,"geometry",last);
    if (stack->count() != 3 || stack->command(0) != existing) return false;
    const QRect states[] = {start, first, peer, last};
    QJsonArray indices;
    for (int i : {3,2,1,0,1,2,3}) {
        if (i < stack->index()) stack->undo();
        else if (i > stack->index()) stack->redo();
        QApplication::processEvents();
        if (stack->index() != i || stack->count() != 3 || !verifyXml(form,b,states[i]) ||
            stack->cleanIndex() != 1 || form->isDirty() != (i != 1) || stack->isClean() != (i == 1)
            || !cursor->isWidgetSelected(a) || cursor->isWidgetSelected(b)) return false;
        indices.append(i);
    }
    boundary["property_sequence"] = indices;
    boundary["property_disabled"] = disabled;
    boundary["takeover_preserved"] = true;
    return true;
}

// 同步写入已经生效时，后到接管只能停止旧请求。不得把未知结果回滚或再次提交。
static bool lateTakeover(Form *form, bool duringMove, QJsonObject &boundary) {
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    if (!a || !b) return false;
    auto *stack = form->commandHistory();
    form->clearSelection();
    form->selectWidget(a);
    QApplication::processEvents();
    const auto br = b->geometry();
    struct Take final : QObject {
        Form *owner = nullptr;
        QWidget *item = nullptr;
        QRect observed;
        int index = -1;
        void once() {
            if (index >= 0) return;
            index = owner->commandHistory()->index();
            observed = item->geometry();
            owner->selectWidget(item);
        }
        bool eventFilter(QObject *, QEvent *event) override {
            if (event->type() == QEvent::Move) once();
            return false;
        }
    } user;
    user.owner = form;
    user.item = b;
    FormEdit pending(form,b);
    if (duringMove) b->installEventFilter(&user);
    else QObject::connect(stack, &QUndoStack::indexChanged, &user, [&] { user.once(); });
    const QPoint step(14,16);
    const auto entry = FormEdit::Entry::PropertyCommand;
    if (pending.moveBy(step,entry) || !pending.uncertain()) return false;
    QApplication::processEvents();
    if (user.index != (duringMove ? 0 : 1) || user.observed != br.translated(step)
        || !form->cursor()->isWidgetSelected(b) || pending.moveBy(step,entry) || pending.replay(false)
        || stack->index() != 1 || stack->count() != 1 || !verifyXml(form,b,user.observed)) return false;
    boundary[duringMove ? "takeover_during_move" : "takeover_after_publish"] = "applied_once";
    return true;
}

// 跨请求测试覆盖第一次 push，以及请求对象析构后由原生栈直接 undo、redo。
static bool separateRequests(Form *form, QJsonObject &boundary) {
    auto *a = form->mainContainer()->findChild<QWidget *>("one");
    auto *b = form->mainContainer()->findChild<QWidget *>("two");
    auto *c = form->mainContainer()->findChild<QWidget *>("three");
    if (!a || !b || !c) return false;
    auto *stack = form->commandHistory();
    form->clearSelection();
    form->selectWidget(a);
    QApplication::processEvents();
    struct Observer : QObject {
        Form *form = nullptr;
        QWidget *target = nullptr;
        FormEdit *queued = nullptr;
        int attempts = 0;
        bool blocked = true;
        bool eventFilter(QObject *, QEvent *event) override {
            if (event->type() == QEvent::Move) {
                ++attempts;
                // 未上锁时绝不真正进入 Qt 禁止的嵌套 push。
                if (!StackScope::busy(form->commandHistory()) || !queued)
                    blocked = false;
                else if (FormEdit(form,target).prepared() || queued->moveBy(QPoint(3,0)))
                    blocked = false;
            }
            return false;
        }
    } observer;
    observer.form = form;
    observer.target = c;
    b->installEventFilter(&observer);
    const auto br = b->geometry(), cr = c->geometry();
    for (int i = 0; i < 3; ++i) {
        FormEdit queued(form,c);
        // 重做前已有历史分支，第二笔写入在预备阶段就应被拒绝。
        if (queued.prepared() != (i != 2)) return false;
        observer.queued = &queued;
        if (i == 0) {
            FormEdit edit(form,b);
            if (!edit.moveBy(QPoint(14,8))) return false;
        } else if (i == 1) stack->undo();
        else stack->redo();
        observer.queued = nullptr;
        QApplication::processEvents();
        if (!observer.blocked || observer.attempts != i+1 || stack->index() != (i == 1 ? 0 : 1)
            || stack->count() != 1 || !verifyXml(form,b,i == 1 ? br : br.translated(14,8))
            || !verifyXml(form,c,cr) || StackScope::busy(stack)) return false;
    }
    boundary["reentry_blocked"] = observer.attempts;
    return true;
}

int main(int argc, char **argv) {
    if (argc != 1 || qgetenv("QT_QPA_PLATFORM") != "offscreen" ||
        QByteArray(qVersion()) != QT_VERSION_STR || qgetenv("QT_OPENGL") != "software")
        return 2;
    QApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc, argv);
    if (app.platformName() != "offscreen") return 2;
    app.setOrganizationName("PointerLab");
    app.setApplicationName("FormProbe");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, QDir::current().filePath("profile"));
    QCoreApplication::setLibraryPaths({QCoreApplication::applicationDirPath()});
    QDesignerComponents::initializeResources();
    QScopedPointer<Core> core(QDesignerComponents::createFormEditor(nullptr));
    if (!core || !core->formWindowManager()) return 3;
    QWidget host;
    core->setPropertyEditor(QDesignerComponents::createPropertyEditor(core.data(), &host));
    core->setObjectInspector(QDesignerComponents::createObjectInspector(core.data(), &host));
    core->setActionEditor(QDesignerComponents::createActionEditor(core.data(), &host));
    QDesignerIntegration integration(core.data());
    const auto mgr = core->formWindowManager();
    host.resize(720,440);
    host.show();
    QJsonArray traces, guards, direct;
    QJsonObject boundary;
    // 每条用例重建宿主表单和栈，避免其它试验形成的历史影响本次结果。
    auto run = [&](auto check) {
        auto form = mgr->createFormWindow(&host);
        if (!form || !form->setContents(QString::fromUtf8(fixture))) return false;
        mgr->addFormWindow(form);
        mgr->setActiveFormWindow(form);
        form->resize(620,380);
        form->show();
        app.processEvents();
        const bool ok = check(form);
        mgr->setActiveFormWindow(nullptr);
        mgr->removeFormWindow(form);
        delete form;
        return ok;
    };
    for (bool swap : {false,true}) for (bool multi : {false,true}) for (bool reverse : {false,true}) {
        if (!run([&](Form *f) { return trial(f,swap,multi,reverse,traces); })) return 5;
        for (bool clean : {false,true})
            if (!run([&](Form *f) { return trial(f,swap,multi,reverse,direct,true,clean); })) return 6;
    }
    if (!run([&](Form *f) { return separateRequests(f,boundary); })) return 12;
    if (!run([&](Form *f) { return conflicts(f,guards); })) return 7;
    if (!run([&](Form *f) { return compression(f,boundary); })) return 8;
    if (!run([&](Form *f) { return nativeSequence(f,boundary); })) return 9;
    for (bool flag : {false,true}) {
        if (!run([&](Form *f) { return limits(f,flag,boundary); })) return 10;
        if (!run([&](Form *f) { return lateTakeover(f,flag,boundary); })) return 11;
    }
    const QJsonObject data{{"qt", qVersion()}, {"platform", app.platformName()}, {"scale", app.devicePixelRatio()},
                           {"trials", traces}, {"property_commands", direct}, {"guards", guards}, {"boundary", boundary}};
    puts(QJsonDocument(data).toJson(QJsonDocument::Compact).constData());
    return 0;
}
