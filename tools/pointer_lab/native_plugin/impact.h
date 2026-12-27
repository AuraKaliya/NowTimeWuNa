#pragma once

// 仅限固定 Qt 5.15.2 SDK、自有离屏宿主。连接的创建、删除、发送和核查必须
// 全在同一线程内。Qt 私有连接表不可用于存在异线程 connect/disconnect 的程序。
#include <QtCore/private/qobject_p.h>
#include <QtCore/private/qmetaobject_p.h>
#include <QtCore/private/qtransposeproxymodel_p.h>
#include <QMetaMethod>
#include <QAbstractSlider>
#include <QDataWidgetMapper>
#include <QStandardItemModel>
#include <QThread>
#include <QTransposeProxyModel>
#include <QJsonObject>
#include <QJsonArray>
#include "discovery.h"

static_assert(QT_VERSION == QT_VERSION_CHECK(5,15,2), "Unsupported private Qt connection layout");

namespace discovery::impact {
// 转置代理使用无命名槽的回调。只读 Qt 自身保存的连接票据，不能把一个同名、
// 同接收对象的新函数视作原生转发。用显式实例化绑定此版 SDK 的成员，不猜偏移。
using Handles=QVector<QMetaObject::Connection>;
using Member=Handles QTransposeProxyModelPrivate::*;
struct TransposeLinks { friend Member saved(TransposeLinks); };
template<Member Field> struct ReadLinks {
    friend Member saved(TransposeLinks) { return Field; }
};
template struct ReadLinks<&QTransposeProxyModelPrivate::sourceConnections>;

// 此版 Qt 用指向连接成员的 RestrictedBool 表示一张有效票据。
// 只在当前检查期间比较身份，不缓存节点或访问已经断开的连接。
inline bool owns(const QMetaObject::Connection &handle,const QObjectPrivate::Connection &node) {
    const QMetaObject::Connection::RestrictedBool member=handle;
    return member && (handle.*member)==static_cast<const void *>(&node);
}

// 核对转置代理持有的原始连接，还要确认整组转发未残缺。
inline bool intact(const QObject *receiver,const QObjectPrivate::Connection &node) {
    const auto *proxy=dynamic_cast<const QTransposeProxyModel *>(receiver);
    if (!proxy || typeid(*proxy)!=typeid(QTransposeProxyModel)) return false;
    const auto *d=static_cast<const QTransposeProxyModelPrivate *>(QObjectPrivate::get(proxy));
    const auto &handles=d->*saved(TransposeLinks{});
    int found=0;
    for (const auto &handle:handles) {
        if (!handle) return false;
        if (owns(handle,node)) ++found;
    }
    return found==1;
}

enum class Role { Source, Mapper, Proxy, Transpose, Observer };
using Receivers=QHash<const QObject *,Role>;

// 窗口重绘不会走 dataChanged。检查工具、祖先和本次操作期间的应用过滤器。
// 初次采样之前就已存在的应用级行为只能记为边界，无法由对象身份推断其效果。
class PaintScope {
    QList<QPointer<QObject>> initial;
    bool observed=false;

    static QList<QPointer<QObject>> filters(const QObject *object) {
        const auto *extra=QObjectPrivate::get(object)->extraData;
        QList<QPointer<QObject>> result;
        if (extra) for (const auto &entry:extra->eventFilters) if (entry) result.append(entry);
        return result;
    }
public:
    int applicationCount() const { return initial.size(); }

    bool accept(const QWidget *target,const QObject *delegate,const QObject *observer) {
        if (!observed) {
            initial=filters(qApp);
            observed=true;
        }
        if (filters(qApp)!=initial) return false;
        for (auto *widget=target; widget; widget=widget->parentWidget()) {
            for (const auto &filter:filters(widget)) {
                if (widget!=target || (filter!=delegate && filter!=observer)) return false;
            }
        }
        return true;
    }
};

// 从发现结果重建同源的全部直接关系。图是当前调用的局部值，不能成为下一帧授权。
struct Graph {
    QHash<const QAbstractItemModel *,Receivers> from;
    QHash<const QObject *,QMetaObject::Connection> observers;
    int checked=0;
    int transposes=0;

    bool collect(const Snapshot &all,const QAbstractItemModel *source) {
        from[source].insert(source,Role::Source);
        for (const auto &link:all.links) {
            if (link.path!=Mapped || link.source.model()!=source) continue;
            if (link.chain.isEmpty() || !link.owner || link.chain.last()!=source) return false;
            const QObject *receiver=link.owner.data();
            Role role=Role::Mapper;
            for (const auto &node:link.chain) {
                if (!node) return false;
                from[node.data()].insert(receiver,role);
                receiver=node.data();
                role=typeid(*receiver)==typeid(QTransposeProxyModel) ? Role::Transpose : Role::Proxy;
            }
        }
        return true;
    }

    // 同一对象也能接收不同方法。比较 Qt 原生连接的执行形式和接收槽。
    bool matches(const QObjectPrivate::Connection &node,const QObject *receiver,Role role) {
        if (node.connectionType!=Qt::AutoConnection || receiver->thread()!=QThread::currentThread())
            return false;
        if (role==Role::Observer) return node.isSlotObject && owns(observers.value(receiver),node);
        if (role==Role::Transpose) {
            if (!node.isSlotObject || !intact(receiver,node)) return false;
            ++transposes;
            return true;
        }
        if (node.isSlotObject) return false;
        const auto method=receiver->metaObject()->method(node.method());
        if (!method.isValid() || method.methodType()!=QMetaMethod::Slot) return false;
        const auto signature=method.methodSignature();
        switch (role) {
        case Role::Source: return signature=="_q_emitItemChanged(QModelIndex,QModelIndex)";
        case Role::Mapper: return signature=="_q_dataChanged(QModelIndex,QModelIndex,QVector<int>)";
        case Role::Proxy: return signature=="_q_sourceDataChanged(QModelIndex,QModelIndex,QVector<int>)";
        default: return false;
        }
    }

    // 只对照已在当前线程核实过的对象。未知接收者只比较身份，绝不调用其方法。
    QString inspect(const QObject *sender,int index,Receivers expected) {
        if (!sender || sender->thread()!=QThread::currentThread() || index<0) return "thread";
        const auto *d=QObjectPrivate::get(sender);
        if (d->wasDeleted || d->isDeletingChildren || d->declarativeData) return "unsupported";
        const auto *cd=d->connections.loadAcquire();
        const auto *v=cd ? cd->signalVector.loadAcquire() : nullptr;
        if (!v) return expected.isEmpty() ? QString() : "missing";
        if (v->at(-1).first.loadAcquire()) return "wildcard";
        if (index<v->count()) {
            int visited=0;
            for (auto *c=v->at(index).first.loadAcquire(); c; c=c->nextConnectionList.loadAcquire()) {
                if (++visited>16384) return "limit";
                const auto *who=c->receiver.loadAcquire();
                if (!who) continue;
                if (c->sender!=sender || c->signal_index!=index) return "sender";
                auto found=expected.find(who);
                if (found==expected.end()) return "receiver";
                if (!matches(*c,who,found.value())) return "delivery";
                expected.erase(found);
                ++checked;
            }
        }
        return expected.isEmpty() ? QString() : "missing";
    }
};
} // namespace discovery::impact
