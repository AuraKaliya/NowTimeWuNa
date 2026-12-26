TEMPLATE = app
CONFIG += console release c++17
CONFIG -= app_bundle debug debug_and_release
QT += widgets widgets-private
TARGET = canvas
SOURCES = canvas.cpp
QMAKE_CXXFLAGS += /utf-8
