CONFIG += release c++17
CONFIG -= app_bundle debug debug_and_release
QT += widgets designer
QMAKE_CXXFLAGS += /utf-8

contains(CONFIG, experiment_plugin) {
    TEMPLATE = lib
    CONFIG += plugin
    SOURCES = ../qt_plugin/plugin.cpp
    INCLUDEPATH += $$OUT_PWD
    DEFINES += POINTER_LAB_DESIGNER
    TARGET = pointer_lab_form_input
    DESTDIR = ../generic
} else {
    TEMPLATE = app
    CONFIG += console
    QT += xml
    LIBS += -L$$[QT_INSTALL_LIBS] -lQt5DesignerComponents
    SOURCES = form_input.cpp
    TARGET = form_input
    DESTDIR = ..
}
