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
static bool trial(Form *form, bool swap, bool multi, bool reverse, QJsonArray &trace) {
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
    int checks = 0;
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
        const bool accepted = !step ? edit.moveBy(delta) : edit.replay(step == 2);
        QApplication::processEvents();
        indices.append(history->index());
        if (!accepted || !nestedRefused || !stable || !intact() || history->count() != 2
            || history->index() != (step == 1 ? 1 : 2) || !verifyXml(form, b, step == 1 ? br : br.translated(delta))
            || !verifyXml(form, a, ar, note) || !verifyXml(form, c, cr, multi ? note : QString())
            || !verifyXml(form, d, dr)) return false;
        nestedRefused = false;
    }
    if (checks < 3) return false;
    QObject::disconnect(history, nullptr, &watcher, nullptr);
    // 新用户命令落在第二路之上，严禁重放旧凭据。
    cursor->setProperty("toolTip", QString("later"));
    QApplication::processEvents();
    if (history->index() != 3 || edit.replay(false) || history->index() != 3
        || !verifyXml(form, a, ar, "later") || !verifyXml(form, b, br.translated(delta))) return false;
    indices.append(history->index());
    trace.append(QJsonObject{{"type", b->metaObject()->className()}, {"multi", multi}, {"dx", delta.x()},
                             {"indices", indices}, {"callbacks", checks}});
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
    if (edit.prepared() != reenter || edit.moveBy(QPoint(16, 8))) return false;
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
    if (!peer.moveBy(QPoint(-12,4)) || stack->count() != 2 || !peer.replay(false)
        || !verifyXml(form,b,userLast)) return false;
    stack->undo();
    result["merged_commands"] = 3;
    result["separate_step"] = stack->index() == 0 && verifyXml(form,b,start);
    return result["separate_step"].toBool();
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
    QJsonArray traces, guards;
    QJsonObject boundary;
    for (int i = 0; i <= 11; ++i) {
        auto form = mgr->createFormWindow(&host);
        if (!form || !form->setContents(QString::fromUtf8(fixture))) return 4;
        mgr->addFormWindow(form);
        mgr->setActiveFormWindow(form);
        form->resize(620,380);
        form->show();
        app.processEvents();
        const bool ok = i < 8 ? trial(form, i & 1, i & 2, i & 4, traces) :
                        (i == 8 ? conflicts(form, guards) : i == 11 ? compression(form,boundary) : limits(form, i == 10, boundary));
        mgr->setActiveFormWindow(nullptr);
        mgr->removeFormWindow(form);
        delete form;
        if (!ok) {
            fprintf(stderr, "Designer verification failed on case %d, guards %d\n", i, guards.size());
            return 5;
        }
    }
    const QJsonObject data{{"qt", qVersion()}, {"platform", app.platformName()}, {"scale", app.devicePixelRatio()},
                           {"trials", traces}, {"guards", guards}, {"boundary", boundary}};
    puts(QJsonDocument(data).toJson(QJsonDocument::Compact).constData());
    return 0;
}
