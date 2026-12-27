#pragma once
#include <QAbstractSlider>
#include <QDial>
#include <QJsonArray>
#include <QScrollBar>
#include <QStyleOptionSlider>
#include <windows.h>

// 两个进程使用同一台机器的高分辨率计数器，只对比同一轮内的时序。
inline double stampMs() {
    LARGE_INTEGER now,frequency;
    if (!QueryPerformanceFrequency(&frequency) || !QueryPerformanceCounter(&now)) return -1;
    return double(now.QuadPart)*1000.0/double(frequency.QuadPart);
}

// 同一配置的实际几何可能随引擎和样式变化。在公开模型上取样，绝不试写原控件。
inline QJsonArray geometry(const QAbstractSlider &w) {
    QJsonArray result;
    if (auto *d=dynamic_cast<const QDial *>(&w)) {
        result.append(d->notchTarget());
        result.append(d->notchSize());
        return result;
    }
    const bool scroll=dynamic_cast<const QScrollBar *>(&w)!=nullptr;
    QStyleOptionSlider o;
    o.initFrom(&w);
    o.orientation=w.orientation();
    o.minimum=w.minimum();
    o.maximum=w.maximum();
    o.singleStep=w.singleStep();
    o.pageStep=w.pageStep();
    o.upsideDown=w.invertedAppearance();
    if (!scroll) {
        o.upsideDown ^= w.orientation()==Qt::Vertical || w.layoutDirection()==Qt::RightToLeft;
        o.direction=Qt::LeftToRight;
    }
    const auto cc=scroll ? QStyle::CC_ScrollBar : QStyle::CC_Slider;
    const auto handle=scroll ? QStyle::SC_ScrollBarSlider : QStyle::SC_SliderHandle;
    for (int value:{o.minimum,w.value(),o.maximum}) {
        o.sliderValue=o.sliderPosition=value;
        const auto r=w.style()->subControlRect(cc,&o,handle,&w);
        result.append(QJsonArray{r.x(),r.y(),r.width(),r.height()});
    }
    return result;
}
