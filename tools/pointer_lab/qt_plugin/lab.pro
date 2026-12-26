QT += widgets
CONFIG += release c++17
CONFIG -= app_bundle debug debug_and_release
QMAKE_CXXFLAGS += /utf-8

contains(CONFIG, experiment_plugin) {
    TEMPLATE = lib
    CONFIG += plugin
    SOURCES = plugin.cpp
    INCLUDEPATH += $$OUT_PWD
    TARGET = pointer_lab_input
    DESTDIR = ../generic
} else {
    TEMPLATE = app
    CONFIG += console
    SOURCES = host.cpp
    TARGET = pointer_lab_fixture
    DESTDIR = ..
}
