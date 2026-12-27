// 已登记视口中的一次独立手势。输入归属、取消与发布时机统一由启动插件管理。
#pragma once
#include <QWidget>

class ViewportGesture : public QObject {
public:
    virtual bool detached() const = 0;
    // 移动和释放都必须属于原来的视口。无法核实任一采样就放弃整段。
    virtual bool sample(QWidget *view, QPoint position) = 0;
    // 释放后不再接受基线变化。只有显式允许跟随主端历史的工具需要收口。
    virtual void seal() {}
    // 异步等待结束后仍须复核对象、用户接管及宿主历史。
    virtual bool commit() = 0;
};
