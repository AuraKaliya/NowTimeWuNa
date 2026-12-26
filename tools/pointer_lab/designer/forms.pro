TEMPLATE = app
CONFIG += console release c++17
CONFIG -= app_bundle debug debug_and_release
QT += widgets designer xml
LIBS += -L$$[QT_INSTALL_LIBS] -lQt5DesignerComponents
TARGET = forms
SOURCES = forms.cpp
QMAKE_CXXFLAGS += /utf-8
