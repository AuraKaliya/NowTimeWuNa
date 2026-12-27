#include "discovery.h"

#include <QAbstractItemView>
#include <QAbstractProxyModel>
#include <QApplication>
#include <QCheckBox>
#include <QComboBox>
#include <QDataWidgetMapper>
#include <QDial>
#include <QEvent>
#include <QHeaderView>
#include <QIdentityProxyModel>
#include <QItemDelegate>
#include <QItemSelectionModel>
#include <QLabel>
#include <QLineEdit>
#include <QListView>
#include <QPlainTextEdit>
#include <QScrollBar>
#include <QSet>
#include <QScopedValueRollback>
#include <QSlider>
#include <QSortFilterProxyModel>
#include <QSpinBox>
#include <QStandardItemModel>
#include <QStringListModel>
#include <QStyledItemDelegate>
#include <QTableView>
#include <QTextEdit>
#include <QThread>
#include <QTransposeProxyModel>
#include <QTreeView>
#include <QWindow>
#include <algorithm>
#include <typeinfo>

namespace {
using namespace discovery;
constexpr int maxObjects = 16384;
constexpr int maxCells = 256;
constexpr int maxChecks = 65536;
constexpr int maxSelected = 64;
constexpr int maxProxies = 8;

// 只允许本轮明确加载模块的独立软件离屏宿主。模块不检查进程外的任何窗口。
bool withinExperiment() {
    return
#if defined(NOWTIME_NATIVE_PLUGIN)
        qgetenv("NOWTIME_NATIVE_FIXTURE") == "24" && QByteArray(qVersion()) == "5.15.2"
        && qgetenv("NOWTIME_NATIVE_PHASE") == "generic"
#else
        qgetenv("NOWTIME_NATIVE_FIXTURE") == "23" && QByteArray(qVersion()) == "6.12.1"
#endif
        && qgetenv("QT_QPA_PLATFORM") == "offscreen"
        && qgetenv("QSG_RHI_BACKEND") == "software"
        && qgetenv("QT_QUICK_BACKEND") == "software"
        && QCoreApplication::instance() && QThread::currentThread() == QCoreApplication::instance()->thread();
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
    int treeSkipped = 0;
    bool reading = false;
    Snapshot out;

    void prune() {
        const auto expired = [](const Entry &e) { return e.mapper.isNull(); };
        known.erase(std::remove_if(known.begin(), known.end(), expired), known.end());
    }

    void remember(QDataWidgetMapper *mapper, bool witness) {
        for (auto &entry : known) {
            if (entry.mapper == mapper) {
                entry.witness |= witness;
                return;
            }
        }
        if (known.size() == maxObjects) prune();
        if (known.size() == maxObjects) {
            overflow = true;
            return;
        }
        known.append(Entry{mapper, witness});
    }

    // 只看 Qt 定义的父子关系事件。不能从 ChildAdded 的 child() 推断完整类型。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        auto type = event->type();
        if (type == QEvent::ChildAdded || type == QEvent::ChildRemoved || type == QEvent::ParentChange) {
            dirty = true;
            if (type == QEvent::ChildAdded) {
                if (auto *mapper = dynamic_cast<QDataWidgetMapper *>(receiver)) {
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
        treeSkipped = 0;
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
                ++treeSkipped;
                continue;
            }
            ++out.visited;
            if (auto *m = dynamic_cast<QDataWidgetMapper *>(obj)) remember(m, false);
            for (auto *child : obj->children()) add(child);
        }
    }

    // 没有另写 Q_OBJECT 的子类可能沿用基类元对象。先核实整条原生类型链，
    // 再允许 index、rowCount、mapToSource 等虚方法触及下游模型。
    const QAbstractItemModel *terminal(const QAbstractItemModel *model) const {
        for (int depth = 0; model && depth <= maxProxies; ++depth) {
            if (model->thread() != thread() || model->signalsBlocked()) return nullptr;
            const auto &kind = typeid(*model);
            if (kind == typeid(QStandardItemModel) || kind == typeid(QStringListModel)) return model;
            if (kind != typeid(QIdentityProxyModel) && kind != typeid(QSortFilterProxyModel)
                && kind != typeid(QTransposeProxyModel)) return nullptr;
            model = static_cast<const QAbstractProxyModel *>(model)->sourceModel();
        }
        return nullptr;
    }

    bool inspectable(QAbstractItemView *view) const {
        const auto &kind = typeid(*view);
        return (kind == typeid(QTableView) || kind == typeid(QTreeView) || kind == typeid(QListView))
            && terminal(view->model());
    }

    // 使用标准代理提供的双向索引进行逐层核对。源对象和原始行列必须同时成立。
    bool trace(Link &link, QModelIndex index) {
        if (!index.isValid() || !terminal(index.model())) return false;
        link.projected = index;
        while (index.isValid()) {
            auto *model = index.model();
            link.chain.append(model);
            auto *proxy = dynamic_cast<const QAbstractProxyModel *>(model);
            if (!proxy) {
                link.source = index;
                return true;
            }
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

    // 自动属性映射会查询控件的虚 metaObject()。只对已验证的标准部件读取映射属性。
    bool inspectableEditor(QWidget *w) const {
        const auto &kind = typeid(*w);
        return kind == typeid(QSlider) || kind == typeid(QDial) || kind == typeid(QScrollBar)
            || kind == typeid(QSpinBox) || kind == typeid(QDoubleSpinBox) || kind == typeid(QCheckBox)
            || kind == typeid(QComboBox) || kind == typeid(QLineEdit) || kind == typeid(QLabel)
            || kind == typeid(QPlainTextEdit) || kind == typeid(QTextEdit);
    }

    void mappings(QWidget *w, const QList<Entry> &entries, bool outside = false) {
        for (int i = 0; !dirty && i < entries.size(); ++i) {
            if (out.mapperChecks >= maxChecks) {
                out.sawLimit = true;
                return;
            }
            ++out.mapperChecks;
            auto *m = entries.at(i).mapper.data();
            if (!m || m->thread() != thread() || typeid(*m) != typeid(QDataWidgetMapper)) {
                ++out.skippedObjects;
                continue;
            }
            const int section = m->mappedSection(w);
            if (section < 0) continue;
            if (outside || !inspectableEditor(w)) {
                ++out.unresolved;
                continue;
            }
            auto *model = m->model();
            if (m->signalsBlocked() || !terminal(model) || m->currentIndex() < 0) {
                ++out.unresolved;
                continue;
            }
            const int current = m->currentIndex();
            const bool horizontal = m->orientation() == Qt::Horizontal;
            auto index = model->index(horizontal ? current : section, horizontal ? section : current, m->rootIndex());
            record(Mapped, w, m, index, m->mappedPropertyName(w));
        }
    }

    // 只有标准、已选中、手动提交且沿已知单源链到达另一对象的映射器，才可减少交叉检查。
    // 未选中或未知的条目留在逐部件检查中，不能靠当前数值、模型类型或投影坐标判独立。
    bool independent(QDataWidgetMapper *m, const QAbstractItemModel *source) const {
        if (!m || m->thread()!=thread() || typeid(*m)!=typeid(QDataWidgetMapper) || m->signalsBlocked()
            || m->submitPolicy()!=QDataWidgetMapper::ManualSubmit || m->rootIndex().isValid()) return false;
        // Qt 5 映射器可能仍保存已销毁的外置委托地址。只按地址查找直接子对象，
        // 确认仍由当前映射器持有后才通过活对象读取线程与实际类型。
        const QObject *address = m->itemDelegate();
        const auto &children = m->children();
        const auto found = std::find(children.cbegin(),children.cend(),address);
        if (!address || found==children.cend()) return false;
        const auto *delegate = *found;
        if (delegate->thread()!=thread() || (typeid(*delegate)!=typeid(QStyledItemDelegate)
            && typeid(*delegate)!=typeid(QItemDelegate))) return false;
        const auto *other = terminal(m->model());
        return other && other!=source && m->currentIndex()>=0;
    }

    struct Scope {
        QWidget *target = nullptr;
        QList<Entry> required, separate;
    };

    // 先对目标与所有映射器逐项核对，包括来自其它模型的第二条关系。
    // 只在本次同步遍历中持有分组，事件返回后重新从模型对象开始判断。
    bool choose(QWidget *hit, Scope &scope) {
        if (hit) mappings(hit, known);
        if (dirty) out.sawLimit = true;
        if (out.sawLimit || out.skippedObjects || out.unresolved) return false;
        if (out.links.size()!=1 || !out.links.first().source.isValid()) {
            ++out.unresolved;
            return false;
        }
        scope.target = hit;
        const auto *source = out.links.first().source.model();
        for (const auto &entry : known) {
            if (independent(entry.mapper.data(),source)) scope.separate.append(entry);
            else scope.required.append(entry);
        }
        out.independentMappers = int(scope.separate.size());
        out.sourceScoped = true;
        return true;
    }

    void insideRoot(QWidget *w, const Scope &scope) {
        if (w==scope.target) return; // 命中部件已逐一核实，不重复登记。
        if (scope.separate.isEmpty() || !inspectableEditor(w) || dynamic_cast<QComboBox *>(w)) {
            mappings(w,known);
            return;
        }
        const auto before = out.links.size();
        const auto unresolved = out.unresolved;
        const auto checked = out.mapperChecks;
        mappings(w,scope.required);
        if (out.mapperChecks-checked != scope.required.size()) return;
        // 对本源的每一个挂接部件仍须交叉核对，不能丢失其来自另一来源的第二条绑定。
        if (out.links.size()!=before || out.unresolved!=unresolved) mappings(w,scope.separate);
        else out.omittedMapperPairs += scope.separate.size();
    }

    void combo(QComboBox *box) {
        // 借用的模型销毁后，先读 model() 会让 Qt 在原组合框里新建默认模型。
        if (typeid(*box) != typeid(QComboBox) || box->currentIndex() < 0) {
            ++out.unresolved;
            return;
        }
        auto *m = box->model();
        if (!terminal(m)) {
            ++out.unresolved;
            return;
        }
        record(Combo, box, box, m->index(box->currentIndex(), box->modelColumn(), box->rootModelIndex()));
    }

    // 未显示的独立控件也可能持有同源草稿，即使系统窗口清单里只有主窗。
    // 只查有无映射。未映射的独立滑块等不会阻断，根窗口之外的视图不展开。
    void outsideRoot(QWidget *w) {
        mappings(w, known, true);
        if (dynamic_cast<QHeaderView *>(w)) return;
        auto *view = dynamic_cast<QAbstractItemView *>(w);
        if (!view && !dynamic_cast<QComboBox *>(w)) return;
        auto *parent = w->window()->parentWidget();
        // 未显示的组合框弹出列表只记录归属，不探测其内部编辑器，也不假定原生私有类型。
        if (dynamic_cast<QListView *>(view) && parent && typeid(*parent) == typeid(QComboBox)
            && w->window()->windowType() == Qt::Popup && !w->isVisible()) {
            ++out.popupLists;
            return;
        }
        ++out.excludedViews;
        out.sawLimit = true;
    }

    // 普通临时编辑器可能既非当前项也不在选区内。持久标志只是描述，不能用作查询前提。
    void indexWidget(QAbstractItemView *v, const QModelIndex &index) {
        if (!index.isValid()) {
            ++out.unresolved;
            return;
        }
        auto *editor = v->indexWidget(index);
        const bool persistent = v->isPersistentEditorOpen(index);
        if (editor) record(persistent ? Persistent : IndexWidget, editor, v, index);
        else if (persistent) ++out.unresolved;
    }

    // 当前项、选区和正在编辑的单元格是三种不同的证据。只读本层，不触发取回更多数据。
    void view(QAbstractItemView *v) {
        if (!inspectable(v)) {
            ++out.unresolved;
            return;
        }
        auto *model = v->model();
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
        if (root.isValid()) {
            ++out.restrictedRoots;
            out.sawLimit = true;
        }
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
            indexWidget(v, index);
            if (index.isValid() && typeid(*v) == typeid(QTreeView)
                && (model->hasChildren(index) || model->canFetchMore(index))) {
                ++out.omittedBranches;
                out.sawLimit = true;
            }
        }
    }

    void at(QWidget *root, const QPoint &point) {
        QWidget *hit = root->childAt(point);
        if (!hit) return;
        mappings(hit, known);
        for (auto *w = hit; w && w != root; w = w->parentWidget()) {
            if (auto *box = dynamic_cast<QComboBox *>(w)) combo(box);
            if (auto *v = dynamic_cast<QAbstractItemView *>(w); v && !dynamic_cast<QHeaderView *>(w)) {
                if (!inspectable(v)) {
                    ++out.unresolved;
                    continue;
                }
                auto *viewport = v->viewport();
                const QPoint local = viewport->mapFrom(root, point);
                if (!viewport->rect().contains(local)) continue;
                auto index = v->indexAt(local);
                if (index.isValid()) {
                    record(UnderPointer, v, v, index);
                    indexWidget(v, index);
                }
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
        prune();
        out = {};
        out.startup = startup;
        out.childEvents = childEvents;
        out.sawLimit = overflow;
        selected = 0;
        if (dirty || mode != PointReuse) refresh();
        out.sawLimit |= treePartial;
        out.skippedObjects = treeSkipped;
        out.knownMappers = int(known.size());
        for (const auto &entry : known) out.liveWitnesses += entry.witness;
        if (mode == All || mode == SourceScope) {
            Scope scope;
            if (mode == SourceScope) {
                if (!root->rect().contains(x, y)) return nullptr;
                if (!choose(root->childAt(x,y),scope)) return &out;
            }
            int examined = 0;
            for (auto *w : QApplication::allWidgets()) {
                if (dirty || examined++ >= maxObjects) {
                    out.sawLimit = true;
                    break;
                }
                if (w->window() != root) {
                    outsideRoot(w);
                    continue;
                }
                insideRoot(w, scope);
                if (auto *box = dynamic_cast<QComboBox *>(w)) combo(box);
                if (auto *v = dynamic_cast<QAbstractItemView *>(w); v && !dynamic_cast<QHeaderView *>(v)) view(v);
            }
        } else if (mode == PointFresh || mode == PointReuse) {
            if (!root->rect().contains(x, y)) return nullptr;
            at(root, QPoint(x, y));
        } else return nullptr;
        // 枚举过程中发生了父子关系变更，不能把不同时间点的关系作为一次完整观察。
        if (dirty) out.sawLimit = true;
        return &out;
    }
};

QPointer<Observer> observer;

#if !defined(NOWTIME_NATIVE_PLUGIN)
// 启动组先加载已编译扩展，Qt 构造应用时自动登记。晚接入组只能显式调用公开入口。
void startup() {
    if (withinExperiment() && qgetenv("NOWTIME_NATIVE_PHASE") == "startup" && observer.isNull())
        observer = new Observer(true);
}
Q_COREAPP_STARTUP_FUNCTION(startup)
#endif
} // namespace

// Qt 5 通用插件只公开标准插件入口。Qt 6 独立对照模块由宿主按 C 符号显式接入。
#if defined(NOWTIME_NATIVE_PLUGIN)
#  define OBSERVATION_API
#else
#  define OBSERVATION_API Q_DECL_EXPORT
#endif

extern "C" OBSERVATION_API bool attachDiscovery() {
    if (!withinExperiment() || observer || QGuiApplication::platformName() != "offscreen") return false;
#if defined(NOWTIME_NATIVE_PLUGIN)
    // 专用 Qt 5 通用插件在自有窗口和业务模型创建前调用此入口。
    observer = new Observer(true);
#else
    if (qgetenv("NOWTIME_NATIVE_PHASE") != "late") return false;
    observer = new Observer(false);
#endif
    return true;
}

extern "C" OBSERVATION_API const discovery::Snapshot *readDiscovery(int mode, int x, int y) {
    return observer ? observer->query(mode, x, y) : nullptr;
}
#undef OBSERVATION_API
