#pragma once
#include <QtCore/QtGlobal>
#include <functional>
#ifdef Q_OS_WIN
#include <qt_windows.h>
#endif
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

struct FormRunner {
    QWidget &host;
    QDesignerFormWindowManagerInterface *mgr;
    // 每条用例重建宿主表单和栈，避免其它试验形成的历史影响本次结果。
    bool operator()(const std::function<bool(Form *)> &check, const QString &contents = QString::fromUtf8(fixture)) const {
        auto form = mgr->createFormWindow(&host);
        if (!form || !form->setContents(contents)) return false;
        mgr->addFormWindow(form);
        mgr->setActiveFormWindow(form);
        form->resize(620,380);
        form->show();
        QApplication::processEvents();
        const bool ok = check(form);
        mgr->setActiveFormWindow(nullptr);
        mgr->removeFormWindow(form);
        delete form;
        return ok;
    }
};

// 两类离屏夹具共用原生编辑器的创建、隔离和退出。宿主不向插件传递参与者、对象或选择。
template<class Check>
int runDesigner(int argc, char **argv, Check checkHost) {
    if (!qgetenv("QT_QPA_GENERIC_PLUGINS").isEmpty() || qgetenv("QT_QPA_PLATFORM") != "offscreen" ||
        QByteArray(qVersion()) != QT_VERSION_STR || qgetenv("QT_OPENGL") != "software")
        return 2;
#ifdef Q_OS_WIN
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
#endif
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
    FormRunner run{host, mgr};
    return checkHost(app, host, run);
}
