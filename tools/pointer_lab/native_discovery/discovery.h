#pragma once

#include <QAbstractItemModel>
#include <QList>
#include <QPointer>
#include <QWidget>

namespace discovery {

// 保留既有枚举编号。索引控件按 Qt 持久标志分开，任一类都可能持有未提交的草稿。
enum Query { All = 1, PointFresh, PointReuse, SourceScope };
enum Route { Mapped = 1, Current, Selected, Persistent, Combo, UnderPointer, IndexWidget };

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
    // 只计已知未检查的树分支和局部根，不猜测其内含多少编辑器。
    int omittedBranches = 0;
    int restrictedRoots = 0;
    int excludedViews = 0;
    int popupLists = 0;
    // 仅说明本次选中了唯一观察源。其它覆盖、冲突与权限条件仍须独立核验。
    bool sourceScoped = false;
    int independentMappers = 0;
    qint64 omittedMapperPairs = 0;
};

// 两个组件同一 Qt 和 MSVC 配置。只传标量查询请求，结果归观察模块，下一次查询前有效。
using Attach = bool (*)();
using Read = const Snapshot *(*)(int, int, int);

} // namespace discovery
