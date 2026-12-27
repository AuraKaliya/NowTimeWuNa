#pragma once

#include <QAbstractItemModel>
#include <QList>
#include <QPointer>
#include <QWidget>

namespace discovery {

// 点查只报告该控件的映射。全量查询另查可观察的视图、组合框与持久编辑器。
enum Query { All = 1, PointFresh, PointReuse };
enum Route { Mapped = 1, Current, Selected, Persistent, Combo, UnderPointer };

struct Link {
    Route path;
    QPointer<const QWidget> widget;
    QPointer<const QObject> owner;
    QByteArray property;
    QPersistentModelIndex projected;
    QPersistentModelIndex source;
    QList<QPointer<const QAbstractItemModel>> chain;
};

struct Snapshot {
    QList<Link> links;
    int knownMappers = 0;
    int liveWitnesses = 0;
    int childEvents = 0;
    int skippedObjects = 0;
    int unresolved = 0;
    int resolutions = 0;
    int mapperChecks = 0;
    int visited = 0;
    int checkedCells = 0;
    qint64 omittedCells = 0;
    int omittedSelections = 0;
    bool startup = false;
    bool rebuilt = false;
    bool sawLimit = false;
    // 即使从启动时观察，也不把本次清单当作应用内部所有关联的证明。
    bool allBindingsKnown = false;
};

// 两个组件同一 Qt 和 MSVC 配置。只传标量查询请求，结果归观察模块，下一次查询前有效。
using Attach = bool (*)();
using Read = const Snapshot *(*)(int, int, int);

} // namespace discovery
