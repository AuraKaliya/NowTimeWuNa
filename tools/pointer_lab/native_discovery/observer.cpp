#include "discovery.h"

#include <QAbstractItemView>
#include <QAbstractProxyModel>
#include <QApplication>
#include <QComboBox>
#include <QDataWidgetMapper>
#include <QEvent>
#include <QHeaderView>
#include <QIdentityProxyModel>
#include <QItemSelectionModel>
#include <QSet>
#include <QScopedValueRollback>
#include <QSortFilterProxyModel>
#include <QStandardItemModel>
#include <QStringListModel>
#include <QThread>
#include <QTransposeProxyModel>
#include <QWindow>

namespace {
using namespace discovery;
constexpr int maxObjects = 16384;
constexpr int maxCells = 256;
constexpr int maxChecks = 65536;
constexpr int maxSelected = 64;
constexpr int maxProxies = 8;

// 只允许本轮明确加载模块的独立软件离屏宿主。模块不检查进程外的任何窗口。
bool withinExperiment() {
    return qgetenv("NOWTIME_NATIVE_FIXTURE") == "23"
        && qgetenv("QT_QPA_PLATFORM") == "offscreen"
        && qgetenv("QSG_RHI_BACKEND") == "software"
        && qgetenv("QT_QUICK_BACKEND") == "software"
        && QByteArray(qVersion()) == "6.12.1"
        && QThread::isMainThread() && QCoreApplication::instance();
}

// 保留见证，不在构造期间调用模型、委托或映射查询。
struct Entry {
    QPointer<QDataWidgetMapper> mapper;
    bool witness = false;
};

class Observer final : public QObject {
    QList<Entry> known;
    bool dirty = true;
    const bool startup;
    int childEvents = 0;
    bool overflow = false;
    bool treePartial = false;
    bool reading = false;
    Snapshot out;

    void remember(QDataWidgetMapper *mapper, bool witness) {
        for (auto &entry : known) {
            if (entry.mapper == mapper) {
                entry.witness |= witness;
                return;
            }
        }
        if (known.size() == maxObjects) known.removeIf([](const Entry &e){ return e.mapper.isNull(); });
        if (known.size() == maxObjects) {
            overflow = true;
            return;
        }
        known.append({mapper, witness});
    }

    // 只看 Qt 定义的父子关系事件。不能从 ChildAdded 的 child() 推断完整类型。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        auto type = event->type();
        if (type == QEvent::ChildAdded || type == QEvent::ChildRemoved || type == QEvent::ParentChange) {
            dirty = true;
            if (type == QEvent::ChildAdded) {
                if (auto *mapper = qobject_cast<QDataWidgetMapper *>(receiver)) {
                    ++childEvents;
                    remember(mapper, true);
                }
            }
        }
        return false;
    }

    // 无父级对象可能已经离开树。弱指针仍存活时保留其曾经出现过的证据。
    void refresh() {
        dirty = false;
        out.rebuilt = true;
        treePartial = false;
        QList<QObject *> stack;
        QSet<QObject *> seen;
        auto add = [&](QObject *object) {
            if (!object || seen.contains(object)) return;
            if (seen.size() >= maxObjects) {
                treePartial = out.sawLimit = true;
                return;
            }
            seen.insert(object);
            stack.append(object);
        };
        add(QCoreApplication::instance());
        for (auto *w : QApplication::allWidgets()) add(w);
        for (auto *w : QGuiApplication::allWindows()) add(w);
        while (!stack.isEmpty()) {
            auto *obj = stack.takeLast();
            if (obj->thread() != thread()) {
                ++out.skippedObjects;
                continue;
            }
            ++out.visited;
            if (auto *m = qobject_cast<QDataWidgetMapper *>(obj)) remember(m, false);
            for (auto *child : obj->children()) add(child);
        }
    }

    // 使用标准代理提供的双向索引进行逐层核对。源对象和原始行列必须同时成立。
    bool trace(Link &link, QModelIndex index) {
        QSet<const QAbstractItemModel *> visited;
        if (!index.isValid()) return false;
        link.projected = index;
        while (index.isValid()) {
            auto *model = index.model();
            if (!model || model->thread() != thread() || model->signalsBlocked()
                || visited.contains(model) || visited.size() > maxProxies) return false;
            visited.insert(model);
            link.chain.append(model);
            auto *meta = model->metaObject();
            if (meta == &QStandardItemModel::staticMetaObject || meta == &QStringListModel::staticMetaObject) {
                link.source = index;
                return true;
            }
            if (meta != &QIdentityProxyModel::staticMetaObject && meta != &QSortFilterProxyModel::staticMetaObject
                && meta != &QTransposeProxyModel::staticMetaObject) return false;
            auto *proxy = qobject_cast<const QAbstractProxyModel *>(model);
            if (!proxy || !proxy->sourceModel()) return false;
            auto previous = proxy->mapToSource(index);
            if (!previous.isValid() || previous.model() != proxy->sourceModel()
                || proxy->mapFromSource(previous) != index) return false;
            index = previous;
        }
        return false;
    }

    void record(Route route, QWidget *widget, QObject *via, const QModelIndex &index,
                const QByteArray &property = {}) {
        Link link{route, widget, via, property, {}, {}, {}};
        ++out.resolutions;
        if (!trace(link, index)) {
            ++out.unresolved;
            return;
        }
        out.links.append(std::move(link));
    }

    void mappings(QWidget *w) {
        for (const auto &entry : known) {
            if (out.mapperChecks >= maxChecks) {
                out.sawLimit = true;
                return;
            }
            ++out.mapperChecks;
            auto *m = entry.mapper.data();
            if (!m || m->thread() != thread() || m->metaObject() != &QDataWidgetMapper::staticMetaObject) {
                ++out.skippedObjects;
                continue;
            }
            const int section = m->mappedSection(w);
            if (section < 0) continue;
            const int current = m->currentIndex();
            auto *model = m->model();
            if (m->signalsBlocked() || !model || model->thread() != thread() || current < 0) {
                ++out.unresolved;
                continue;
            }
            const bool horizontal = m->orientation() == Qt::Horizontal;
            auto index = model->index(horizontal ? current : section, horizontal ? section : current, m->rootIndex());
            record(Mapped, w, m, index, m->mappedPropertyName(w));
        }
    }

    void combo(QComboBox *box) {
        auto *m = box->model();
        if (!m || m->thread() != thread() || box->currentIndex() < 0) {
            ++out.unresolved;
            return;
        }
        record(Combo, box, box, m->index(box->currentIndex(), box->modelColumn(), box->rootModelIndex()));
    }

    // 当前项、选区和正在编辑的单元格是三种不同的证据。只读本层，不触发取回更多数据。
    void view(QAbstractItemView *v) {
        auto *model = v->model();
        if (!model || model->thread() != thread()) {
            ++out.skippedObjects;
            return;
        }
        const auto current = v->currentIndex();
        if (current.isValid()) record(Current, v, v, current);
        if (auto *selection = v->selectionModel()) {
            for (const auto &range : selection->selection()) {
                if (!range.isValid() || range.model() != model) {
                    ++out.unresolved;
                    continue;
                }
                for (int r = range.top(); r <= range.bottom(); ++r) {
                    for (int c = range.left(); c <= range.right(); ++c) {
                        if (selected >= maxSelected) {
                            ++out.omittedSelections;
                            out.sawLimit = true;
                            break;
                        }
                        ++selected;
                        record(Selected, v, v, model->index(r, c, range.parent()));
                    }
                    if (out.omittedSelections) break;
                }
            }
        }
        auto root = v->rootIndex();
        const int rows = model->rowCount(root), cols = model->columnCount(root);
        const qint64 count = qint64(rows) * cols;
        const int n = int(qMin<qint64>(count, maxCells - out.checkedCells));
        if (count > n) {
            out.omittedCells += count - n;
            out.sawLimit = true;
        }
        if (model->canFetchMore(root)) out.sawLimit = true;
        for (int i = 0; i < n; ++i) {
            ++out.checkedCells;
            auto index = model->index(i / cols, i % cols, root);
            if (!v->isPersistentEditorOpen(index)) continue;
            if (auto *editor = v->indexWidget(index)) record(Persistent, editor, v, index);
            else ++out.unresolved;
        }
    }

    void at(QWidget *root, const QPoint &point) {
        QWidget *hit = root->childAt(point);
        if (!hit) return;
        mappings(hit);
        for (auto *w = hit; w && w != root; w = w->parentWidget()) {
            if (auto *box = qobject_cast<QComboBox *>(w)) combo(box);
            if (auto *v = qobject_cast<QAbstractItemView *>(w); v && !qobject_cast<QHeaderView *>(w)) {
                auto *viewport = v->viewport();
                const QPoint local = viewport->mapFrom(root, point);
                if (!viewport->rect().contains(local)) continue;
                auto index = v->indexAt(local);
                if (index.isValid()) record(UnderPointer, v, v, index);
            }
        }
    }

    int selected = 0;

public:
    explicit Observer(bool early): QObject(QCoreApplication::instance()), startup(early) {
        QCoreApplication::instance()->installEventFilter(this);
    }

    const Snapshot *query(int mode, int x, int y) {
        if (reading || !withinExperiment() || QGuiApplication::platformName() != "offscreen"
            || QGuiApplication::allWindows().size() != 1) return nullptr;
        QWidget *root = QApplication::activeWindow();
        if (!root || !root->isVisible() || root->windowHandle() != QApplication::focusWindow()) return nullptr;
        QScopedValueRollback<bool> lock(reading, true);
        known.removeIf([](const Entry &e){ return e.mapper.isNull(); });
        out = {};
        out.startup = startup;
        out.childEvents = childEvents;
        out.sawLimit = overflow;
        selected = 0;
        if (dirty || mode != PointReuse) refresh();
        out.sawLimit |= treePartial;
        out.knownMappers = int(known.size());
        for (const auto &entry : known) out.liveWitnesses += entry.witness;
        if (mode == All) {
            int examined = 0;
            for (auto *w : QApplication::allWidgets()) {
                if (examined++ >= maxObjects) {
                    out.sawLimit = true;
                    break;
                }
                if (w->window() != root) continue;
                mappings(w);
                if (auto *box = qobject_cast<QComboBox *>(w)) combo(box);
                if (auto *v = qobject_cast<QAbstractItemView *>(w); v && !qobject_cast<QHeaderView *>(v)) view(v);
            }
        } else if (mode == PointFresh || mode == PointReuse) {
            if (!root->rect().contains(x, y)) return nullptr;
            at(root, QPoint(x, y));
        } else return nullptr;
        return &out;
    }
};

QPointer<Observer> observer;

// 启动组先加载已编译扩展，Qt 构造应用时自动登记。晚接入组只能显式调用公开入口。
void startup() {
    if (withinExperiment() && qgetenv("NOWTIME_NATIVE_PHASE") == "startup" && observer.isNull())
        observer = new Observer(true);
}
Q_COREAPP_STARTUP_FUNCTION(startup)
} // namespace

extern "C" Q_DECL_EXPORT bool attachDiscovery() {
    if (!withinExperiment() || qgetenv("NOWTIME_NATIVE_PHASE") != "late" || observer
        || QGuiApplication::platformName() != "offscreen") return false;
    observer = new Observer(false);
    return true;
}

extern "C" Q_DECL_EXPORT const discovery::Snapshot *readDiscovery(int mode, int x, int y) {
    return observer ? observer->query(mode, x, y) : nullptr;
}
