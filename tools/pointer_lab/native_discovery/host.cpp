#include "fixture.h"
#include "discovery.h"
#include <QConcatenateTablesProxyModel>
#include <QDir>
#include <QElapsedTimer>
#include <QScreen>
#include <QScrollBar>
#include <QFileInfo>
#include <QJsonArray>
#include <QLabel>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLibrary>
#include <QLineEdit>
#include <QStringListModel>
#include <QTreeView>
#include <QWindow>
#include <algorithm>
#include <cstdio>
#include <stdexcept>
#include <windows.h>

namespace {
using namespace discovery;

// 验收器只在当前独立进程中比较真实对象身份，不向观察模块传入对象、名称或验收答案。
void require(bool ok, const char *why) {
    if (!ok) throw std::runtime_error(why);
}

QString modulePath(const wchar_t *name) {
    auto handle = GetModuleHandleW(name);
    if (!handle) return {};
    wchar_t path[32768];
    auto n = GetModuleFileNameW(handle, path, 32768);
    require(n > 0 && n < 32768, "unresolved module");
    return QFileInfo(QString::fromWCharArray(path, n)).canonicalFilePath();
}

void checkRuntime() {
    const QDir plugins(QString::fromLocal8Bit(qgetenv("QT_PLUGIN_PATH")));
    auto matches = [](const wchar_t *file, const QString &expected) {
        const auto actual = modulePath(file);
        return !actual.isEmpty() && !actual.compare(QFileInfo(expected).canonicalFilePath(), Qt::CaseInsensitive);
    };
    require(matches(L"qoffscreen.dll", plugins.filePath("platforms/qoffscreen.dll"))
            && matches(L"Qt6Core.dll", plugins.filePath("../Qt6Core.dll"))
            && matches(L"Qt6Gui.dll", plugins.filePath("../Qt6Gui.dll"))
            && matches(L"Qt6Widgets.dll", plugins.filePath("../Qt6Widgets.dll")), "wrong Qt module");
    for (auto *file : {L"python3.dll", L"python311.dll", L"pyside6.abi3.dll", L"shiboken6.abi3.dll"})
        require(!GetModuleHandleW(file), "unexpected language runtime");
}

const char *kind(Route path) {
    switch (path) {
    case Mapped: return "mapper";
    case Current: return "current";
    case Selected: return "selected";
    case Persistent: return "editor";
    case Combo: return "combo";
    case UnderPointer: return "point";
    case IndexWidget: return "indexWidget";
    }
    return "unknown";
}

QJsonObject summary(const Snapshot &s) {
    QJsonArray links;
    for (const auto &link : s.links) {
        QJsonArray chain;
        for (const auto &model : link.chain)
            chain.append(QString::fromLatin1(model->metaObject()->className()));
        links.append(QJsonObject{{"path",kind(link.path)}, {"row",link.source.row()},
                     {"column",link.source.column()}, {"viewRow",link.projected.row()},
                     {"viewColumn",link.projected.column()}, {"chain",chain}});
    }
    return {{"startup",s.startup},{"mapperChecks",s.mapperChecks},{"childAdded",s.childEvents},{"liveWitnesses",s.liveWitnesses},
            {"knownMappers",s.knownMappers},{"visited",s.visited},{"unresolved",s.unresolved},
            {"skippedObjects",s.skippedObjects},{"checkedCells",s.checkedCells},{"omittedCells",s.omittedCells},
            {"omittedBranches",s.omittedBranches},{"restrictedRoots",s.restrictedRoots},
            {"excludedViews",s.excludedViews},{"popupLists",s.popupLists},
            {"sourceScoped",s.sourceScoped},{"independentMappers",s.independentMappers},
            {"omittedMapperPairs",s.omittedMapperPairs},
            {"selectionPartial",s.omittedSelections>0},{"bounded",s.sawLimit},
            {"allBindingsKnown",s.allBindingsKnown},{"links",links}};
}

bool has(const Snapshot &s, Route route, QWidget *widget, QObject *owner,
         const QModelIndex &target, int depth) {
    for (const auto &item : s.links)
        if (item.path == route && item.widget == widget && item.owner == owner && item.source == target
            && item.chain.size() == depth && item.chain.last() == target.model()
            && (route != Mapped || item.property == "value"))
            return true;
    return false;
}

// 只在夹具内核对未提交值和源内容，不把值作为发现算法的输入。
QJsonArray state(Fixture &f) {
    auto draft = [&](int r, int c) {
        auto *editor = qobject_cast<QSpinBox *>(f.grid.indexWidget(f.projected(r,c)));
        require(editor && f.grid.isPersistentEditorOpen(f.projected(r,c)), "missing persistent editor");
        return editor->value();
    };
    return {f.first.value(),f.twin.value(),f.dial.value(),f.choice.currentIndex(),
            draft(5,1),draft(7,3),f.order.sourceModel()->index(5,1).data().toInt(),
            f.order.sourceModel()->index(7,3).data().toInt(), f.grid.selectionModel()->selectedIndexes().size(),
            f.root.findChildren<QWidget *>().size()};
}

QPoint center(QWidget &w) {
    return w.mapTo(w.window(),w.rect().center());
}

QPoint cellPoint(QTableView &view, const QModelIndex &index) {
    auto p = view.visualRect(index).center();
    require(view.viewport()->rect().contains(p), "cell is not visible");
    return view.viewport()->mapTo(view.window(),p);
}

// 刻意不加 Q_OBJECT。两者沿用基类的元对象，调用虚方法仍然会进入子类。
struct CustomModel final : QStandardItemModel {
    CustomModel(): QStandardItemModel(3, 2) {}
    mutable int calls = 0;
    QModelIndex index(int row, int col, const QModelIndex &parent = {}) const override {
        ++calls;
        return QStandardItemModel::index(row, col, parent);
    }
    int rowCount(const QModelIndex &parent = {}) const override {
        ++calls;
        return QStandardItemModel::rowCount(parent);
    }
    bool canFetchMore(const QModelIndex &parent) const override {
        ++calls;
        return QStandardItemModel::canFetchMore(parent);
    }
};

struct CustomView final : QTableView {
    using QTableView::QTableView;
    mutable int calls = 0;
    QModelIndex indexAt(const QPoint &point) const override {
        ++calls;
        return QTableView::indexAt(point);
    }
};

struct CustomSlider final : QSlider {
    using QSlider::QSlider;
    mutable int calls = 0;
    const QMetaObject *metaObject() const override {
        ++calls;
        return QSlider::metaObject();
    }
};

// 除了主动的测试时点，本程序与被测表单完全分离，不截取原生信号或输入。
class Experiment {
    Read read;
    bool startup;
    QJsonObject report;
    QJsonArray checkpoints;
    Fixture &f;

    const Snapshot &query(Query mode, QPoint p = {}) const {
        const auto *s = read(int(mode), p.x(), p.y());
        require(s && !s->allBindingsKnown && s->startup == startup, "invalid observer state");
        return *s;
    }

    void checkpoint() {
        auto a = state(f);
        require(a[0]==700 && a[1]==700 && a[2]==700 && a[3]==2 && a[4]==915 && a[5]==414 &&
                a[6]==700 && a[7]==700 && a[8]==2 && QApplication::focusWidget()==&f.first,
                "fixture changed unexpectedly");
        checkpoints.append(a);
    }

    void initial() {
        auto *source = &f.source;
        const auto &s = query(All);
        auto *a = f.grid.indexWidget(f.projected(5,1));
        auto *b = f.grid.indexWidget(f.projected(7,3));
        require(!s.sawLimit && !s.unresolved && !s.skippedObjects, "unexpected coverage failure");
        require(s.links.size() == (startup ? 8 : 7) && s.knownMappers == (startup ? 2 : 1),
                "unexpected startup or late bindings");
        require(has(s, Current, &f.grid, &f.grid, source->index(5,1),4)
                && has(s, Selected, &f.grid, &f.grid, source->index(5,1),4)
                && has(s, Selected, &f.grid, &f.grid, source->index(7,3),4)
                && has(s, Persistent, a, &f.grid, source->index(5,1),4)
                && has(s, Persistent, b, &f.grid, source->index(7,3),4)
                && has(s, Combo, &f.choice, &f.choice, source->index(10,3),2)
                && has(s, Mapped, &f.dial, &f.regular, source->index(8,2),1),
                "source object or projected index mismatch");
        require(has(s, Mapped,&f.first,&*f.freeMapper,source->index(5,1),4) == startup,
                "free mapper incorrectly classified");
        report["initial"] = summary(s);
        const auto &click = query(PointReuse, cellPoint(f.grid,f.projected(5,1)));
        require(has(click,UnderPointer,&f.grid,&f.grid,source->index(5,1),4),
                "cannot resolve cell behind persistent editor");
        require(query(PointReuse,center(f.twin)).links.isEmpty(), "inferred binding from equal value");
    }

    void remap() {
        const auto &empty = query(PointReuse, center(f.first));
        require(empty.links.isEmpty(), "old widget retained after remap");
        const auto &fresh = query(PointReuse, center(f.twin));
        require(has(fresh,Mapped,&f.twin,&*f.freeMapper,f.source.index(5,2),4) == startup,
                "same-value relationship did not switch");
        report["movedWithoutChildEvent"] = QJsonObject{{"discovered",!fresh.links.isEmpty()},
                                                        {"treeRebuilt",fresh.rebuilt}};
    }

    void revealed() {
        auto *source = &f.source;
        const auto &s = query(PointReuse, center(f.twin));
        require(has(s, Mapped,&f.twin,&*f.freeMapper,source->index(5,2),4)
                && s.knownMappers == 2 && s.liveWitnesses > 0, "new child did not reveal existing mapper");
        report["afterDelegate"] = summary(s);
        {
            QDataWidgetMapper second;
            second.setModel(&f.alternative);
            second.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            second.addMapping(&f.twin,2);
            second.setCurrentIndex(5);
            const auto &overlap = query(PointReuse,center(f.twin));
            require(overlap.links.size()==2 &&
                    has(overlap,Mapped,&f.twin,&*f.freeMapper,source->index(5,2),4) &&
                    has(overlap,Mapped,&f.twin,&second,f.alternative.index(5,2),1),
                    "multiple mappers silently collapsed");
            report["ambiguous"] = summary(overlap);
        }
        require(query(PointReuse,center(f.twin)).links.size()==1,"forgot to release destroyed mapper");
    }

    void benchmark() {
        QJsonArray results;
        for (int n : {0, 128, 768}) {
            QList<QWidget *> extras;
            for (int i=0; i<n; ++i) extras.append(new QWidget(&f.root));
            auto p = center(f.first);
            auto source = f.alternative.index(5,1);
            require(has(query(PointFresh,p), Mapped,&f.first,&*f.freeMapper,source,4), "benchmark first hit");
            auto measure = [&](Query mode) {
                QList<double> samples;
                qint64 visits = 0;
                for (int i=0; i<120; ++i) {
                    QElapsedTimer timer;
                    timer.start();
                    const auto &s = query(mode,p);
                    samples.append(timer.nsecsElapsed()/1000.0);
                    visits += s.visited;
                    require(s.links.size()==1 && has(s,Mapped,&f.first,&*f.freeMapper,source,4),
                            "cache hit resolved a different cell");
                }
                std::sort(samples.begin(),samples.end());
                return QJsonObject{{"p50us",samples.at(59)},{"p95us",samples.at(113)},
                                   {"treeVisits",visits},{"samples",samples.size()}};
            };
            auto fresh = measure(PointFresh), reused = measure(PointReuse);
            require(fresh["treeVisits"].toDouble()>0 && reused["treeVisits"].toDouble()==0,
                    "not exercising distinct query paths");
            results.append(QJsonObject{{"extraWidgets",n},{"fresh",fresh},{"reuse",reused}});
            qDeleteAll(extras);
        }
        report["timings"] = results;
    }

    void transientEditor() {
        // 普通编辑器可打开在当前项与选区以外。另一同源控件恰好映射到它的草稿。
        QStandardItemModel model(3,2);
        const auto cell = model.index(1,1);
        model.setData(cell,111);
        QIdentityProxyModel proxy;
        proxy.setSourceModel(&model);
        QSlider slider(Qt::Horizontal, &f.root);
        slider.setRange(0,999);
        QDataWidgetMapper mapper;
        mapper.setModel(&model);
        mapper.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        mapper.addMapping(&slider,1);
        mapper.setCurrentIndex(1);
        QTableView table(&f.root);
        table.setGeometry(24,30,365,194);
        table.setModel(&proxy);
        table.show();
        table.setCurrentIndex(proxy.index(2,0));
        table.clearSelection();
        const auto projected = proxy.mapFromSource(cell);
        table.edit(projected);
        QApplication::processEvents();
        auto *draft = qobject_cast<QSpinBox *>(table.indexWidget(projected));
        require(draft && draft->hasFocus() && !table.isPersistentEditorOpen(projected)
                && table.currentIndex()!=projected && !table.selectionModel()->hasSelection(), "no ordinary editor");
        draft->setValue(851);
        int changed = 0;
        QObject::connect(&model,&QAbstractItemModel::dataChanged,&table,[&changed]{++changed;});
        const auto &all = query(All);
        require(has(all,IndexWidget,draft,&table,cell,2) && has(all,Mapped,&slider,&mapper,cell,1)
                && !has(all,Persistent,draft,&table,cell,2), "ordinary editor missing");
        const auto &point = query(PointReuse,center(*draft));
        require(has(point,UnderPointer,&table,&table,cell,2) && has(point,IndexWidget,draft,&table,cell,2)
                && !changed && draft->hasFocus() && draft->value()==851 && slider.value()==111
                && cell.data().toInt()==111, "ordinary draft changed or not detected");
        // 单独的反向对照。只在此临时模型主动改一次，展示若漏检会怎样覆盖仍持焦的用户草稿。
        require(model.setData(cell,543) && changed==1 && draft->hasFocus() && draft->value()==543
                && slider.value()==543, "source write did not reproduce interference");
        report["ordinaryEditor"] = QJsonObject{{"transient",true},{"sameSource",true},{"observerChanges",0},
            {"focusPreserved",true},{"unsubmitted",851},{"controlAfterSourceEdit",draft->value()}};
    }

    void lostComboModel() {
        QComboBox box(&f.root);
        box.setGeometry(26,35,190,45);
        {
            QStandardItemModel external(1,1);
            box.setModel(&external);
            box.show();
        }
        auto models = [&box] { return int(box.findChildren<QStandardItemModel *>().size()); };
        require(box.currentIndex()<0 && !models(), "external combo model still present");
        require(query(All).unresolved>0 && query(PointReuse,center(box)).unresolved>0 && !models(),
                "observation created a replacement model");
        // 只在观察结束后由验收器显式调用有副作用的 getter。
        require(box.model() && models()==1, "combo lazy creation control missing");
        report["comboLostModel"] = QJsonObject{{"afterObserver",0},{"afterDirectGetter",models()}};
    }

    void unknownVirtuals() {
        CustomSlider field(&f.root);
        QDataWidgetMapper editor;
        editor.setModel(&f.alternative);
        editor.addMapping(&field,1);
        editor.toFirst();
        CustomModel foreign;
        QIdentityProxyModel proxy;
        proxy.setSourceModel(&foreign);
        QSlider slider(&f.root);
        QDataWidgetMapper mapper;
        mapper.setModel(&proxy);
        mapper.addMapping(&slider,1);
        mapper.toFirst();
        QComboBox box(&f.root);
        box.setModel(&foreign);
        QTableView table(&f.root);
        table.setModel(&foreign);
        CustomView custom(&f.root);
        custom.setModel(&f.alternative);
        custom.setGeometry(16,22,417,193);
        custom.show();
        QApplication::processEvents();
        require(foreign.metaObject()==&QStandardItemModel::staticMetaObject
                && custom.metaObject()==&QTableView::staticMetaObject, "meta-object control missing");
        const auto point = center(*custom.viewport());
        foreign.calls = custom.calls = field.calls = 0;
        const int unresolved = query(All).unresolved;
        require(unresolved>=5 && query(PointFresh,point).unresolved>0
                && !foreign.calls && !custom.calls && !field.calls,
                "unknown virtual dispatch during discovery");
        foreign.index(0,0);
        custom.indexAt(QPoint(2,2));
        editor.mappedPropertyName(&field);
        require(foreign.calls && custom.calls && field.calls, "virtual method controls inactive");
        report["customVirtuals"] = QJsonObject{{"observerCalls",0},{"unresolved",unresolved},
            {"modelControl",foreign.calls},{"viewControl",custom.calls},{"widgetControl",field.calls}};
    }

    void hiddenUsers() {
        // 没有原生窗口的滑块也可能持有未提交草稿。无绑定的私有工具仍可独立存在。
        QSlider hidden;
        QDial dial;
        QScrollBar bar;
        hidden.setRange(0,999);
        const auto &idle = query(All);
        require(!idle.sawLimit && !idle.unresolved && QGuiApplication::allWindows().size()==1,
                "an unbound hidden tool blocked observation");
        QDataWidgetMapper mapper;
        mapper.setModel(&f.alternative);
        mapper.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        mapper.addMapping(&hidden,1);
        mapper.setCurrentIndex(5);
        hidden.setValue(870);
        require(query(All).unresolved>0 && hidden.value()==870
                && f.alternative.index(5,1).data().toInt()==700, "hidden mapping not protected");
        mapper.clearMapping();
        require(!query(All).unresolved, "silent unmap retained");
        QTableView table;
        table.setModel(&f.alternative);
        const auto &outside = query(All);
        require(outside.sawLimit && outside.excludedViews>0 && QGuiApplication::allWindows().size()==1,
                "hidden view omitted silently");
        report["hiddenUsers"] = QJsonObject{{"unboundAllowed",true},{"mappedUnresolved",true},
            {"draft",hidden.value()},{"excludedViews",outside.excludedViews}};
    }

    void nestedView() {
        // 树的下一层即使已经展开也不属于本次全量扫描。局部点查可以独立恢复这条关系。
        QStandardItemModel model(2,1);
        auto *parent = new QStandardItem("parent");
        auto *child = new QStandardItem;
        child->setData(17, Qt::EditRole);
        parent->appendRow(child);
        model.setItem(0,0,parent);
        QTreeView tree(&f.root);
        tree.setGeometry(25,20,367,192);
        tree.setModel(&model);
        tree.show();
        tree.expand(parent->index());
        tree.openPersistentEditor(child->index());
        QApplication::processEvents();
        auto *draft = tree.indexWidget(child->index());
        require(draft && !model.item(1,0), "tree fixture not sparse");
        const auto &partial = query(All);
        require(partial.sawLimit && partial.omittedBranches==1 && !model.item(1,0)
                && !has(partial,Persistent,draft,&tree,child->index(),1), "tree omission hidden");
        const auto &point = query(PointReuse,center(*draft));
        require(has(point,UnderPointer,&tree,&tree,child->index(),1)
                && has(point,Persistent,draft,&tree,child->index(),1), "nested point missed");
        tree.setRootIndex(parent->index());
        const auto &local = query(All);
        require(local.sawLimit && local.restrictedRoots==1, "restricted root hidden");
        report["nestedView"] = QJsonObject{{"omittedBranches",1},{"pointRecovered",true},
            {"restrictedRoots",local.restrictedRoots},{"sparsePreserved",!model.item(1,0)}};
    }

    void sourceScope() {
        // 目标与额外表单使用相同数值和字段位置，任何筛除都必须依据真实模型身份。
        QStandardItemModel source(2,1), other(2,1);
        for (auto *model : {&source,&other})
            for (int i=0; i<2; ++i) model->setData(model->index(i,0),700);
        QSlider target(Qt::Horizontal,&f.root);
        target.setGeometry(380,52,238,42);
        target.show();
        auto bind = [](QDataWidgetMapper &m, QAbstractItemModel &model, QSlider &w, int column=0) {
            w.setRange(0,1000);
            m.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            m.setModel(&model);
            m.addMapping(&w,column);
        };
        QDataWidgetMapper main;
        bind(main,source,target);
        main.setCurrentIndex(1);
        const auto cell=source.index(1,0);
        const auto point=center(target);
        auto scoped = [&]() -> const Snapshot & { return query(SourceScope,point); };
        auto clear = [&](const Snapshot &s) {
            require(s.sourceScoped && s.rebuilt && !s.sawLimit && !s.skippedObjects && !s.unresolved
                    && has(s,Mapped,&target,&main,cell,1), "missing unique source");
        };
        clear(scoped());
        QJsonObject guards;
        {
            // 同一个映射器和单源代理原地换源。另一路转置映射始终追到真正的源格。
            QIdentityProxyModel identity;
            identity.setSourceModel(&other);
            QTransposeProxyModel transposed;
            transposed.setSourceModel(&identity);
            QSlider peer(&f.root);
            QDataWidgetMapper second;
            bind(second,transposed,peer,1);
            second.setCurrentIndex(0);
            const auto &apart=scoped();
            clear(apart);
            const int before=apart.independentMappers;
            require(!has(apart,Mapped,&peer,&second,other.index(1,0),3),"independent source not filtered");
            identity.setSourceModel(&source);
            second.setCurrentIndex(0);
            QApplication::processEvents();
            const auto &same=scoped();
            clear(same);
            require(same.independentMappers==before-1 && has(same,Mapped,&peer,&second,cell,3),
                    "same-source alias missed after rebind");
            QDataWidgetMapper extra;
            bind(extra,other,peer);
            extra.setCurrentIndex(1);
            const auto &cross=scoped();
            require(has(cross,Mapped,&peer,&second,cell,3)
                    && has(cross,Mapped,&peer,&extra,other.index(1,0),1),"cross-source editor missed");
            guards["sameSourceViaTranspose"]=true;
            guards["peerWithTwoSources"]=true;
            extra.clearMapping();
            extra.addMapping(&target,0);
            const auto &ambiguous=scoped();
            require(!ambiguous.sourceScoped && ambiguous.unresolved && ambiguous.links.size()==2
                    && has(ambiguous,Mapped,&target,&extra,other.index(1,0),1),"second target source missed");
            guards["targetWithTwoSources"]=true;
        }
        {
            QSlider idle(&f.root), detached;
            QDataWidgetMapper m;
            bind(m,other,idle);
            require(m.currentIndex()<0 && scoped().unresolved,"unselected relation was dropped");
            m.setCurrentIndex(1);
            clear(scoped());
            other.blockSignals(true);
            const int blocked=scoped().unresolved;
            other.blockSignals(false);
            require(blocked>0,"muted relation was dropped");
            m.clearMapping();
            m.addMapping(&detached,0);
            require(scoped().unresolved>0,"outside mapping was dropped");
            guards["unselected"]=true;
            guards["blocked"]=true;
            guards["outside"]=true;
        }
        {
            CustomModel unknown;
            QIdentityProxyModel proxy;
            proxy.setSourceModel(&unknown);
            QSlider w(&f.root);
            QDataWidgetMapper m;
            bind(m,proxy,w);
            m.toFirst();
            unknown.calls=0;
            require(scoped().unresolved && !unknown.calls,"unknown virtual called or hidden");
            guards["unknown"]=true;
        }
        {
            QTableView external;
            external.setModel(&other);
            const auto &s=scoped();
            require(s.sawLimit && s.excludedViews,"unseen view accepted by source scope");
            guards["outsideView"]=true;
        }
        {
            QSlider automatic(&f.root), hidden;
            QDataWidgetMapper m;
            m.setModel(&other);
            m.addMapping(&automatic,0);
            m.toFirst();
            require(has(scoped(),Mapped,&automatic,&m,other.index(0,0),1),"automatic submission skipped");
            m.clearMapping();
            m.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            QWidget ordinary(&f.root);
            m.addMapping(&ordinary,0,"enabled");
            require(scoped().unresolved>0,"unverified widget property skipped");
            m.clearMapping();
            bind(m,source,hidden);
            m.setCurrentIndex(1);
            require(scoped().unresolved>0,"hidden same-source editor skipped");
            guards["autoSubmit"]=true;
            guards["unsupportedWidget"]=true;
            guards["hiddenAlias"]=true;
        }
        {
            // 委托的类型完全相同。仅更换所有者就应保留逐部件核验，不需要制造悬空指针。
            QSlider editor(&f.root);
            QStyledItemDelegate external(&f.root);
            QDataWidgetMapper m;
            bind(m,other,editor);
            m.toFirst();
            auto *owned=new QStyledItemDelegate(&m);
            m.setItemDelegate(owned);
            const auto &direct=scoped();
            clear(direct);
            const int original=direct.independentMappers;
            require(original>0 && !has(direct,Mapped,&editor,&m,other.index(0,0),1),
                    "owned standard delegate not classified");
            m.setItemDelegate(&external);
            const auto &borrowed=scoped();
            clear(borrowed);
            require(borrowed.independentMappers==original-1
                    && has(borrowed,Mapped,&editor,&m,other.index(0,0),1),
                    "externally owned delegate classified as independent");
            m.setItemDelegate(owned);
            require(scoped().independentMappers==original,"delegate ownership was cached");
            guards["externalDelegate"]=true;
        }
        {
            QStringListModel strings(QStringList{"700"});
            QLineEdit editor(&f.root);
            QDataWidgetMapper m;
            m.setModel(&strings);
            m.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            m.addMapping(&editor,0);
            m.toFirst();
            const auto &s=scoped();
            clear(s);
            require(!has(s,Mapped,&editor,&m,strings.index(0,0),1),"independent list retained");
            guards["stringList"]=true;
        }

        QWidget panels(&f.root);
        QList<QSlider *> tools;
        QList<QDataWidgetMapper *> forms;
        auto measure = [&](int size) {
            while (forms.size()<size) {
                auto *model=new QStandardItemModel(1,1,&panels);
                model->setData(model->index(0,0),700);
                auto *proxy=new QIdentityProxyModel(&panels);
                proxy->setSourceModel(model);
                auto *m=new QDataWidgetMapper(&panels);
                auto *w=new QSlider(&panels);
                bind(*m,*proxy,*w);
                m->toFirst();
                forms.append(m);
                tools.append(w);
                for (int j=0; j<4; ++j) new QLabel(&panels);
            }
            const int widgets=int(QApplication::allWidgets().size());
            QList<double> fullTimes, scopeTimes;
            int fullChecks=0, scopedChecks=0, separate=0;
            qint64 omitted=0;
            bool clipped=false;
            for (int turn=0; turn<48; ++turn) {
                const bool limit=turn%4==1 || turn%4==2;
                QElapsedTimer timer;
                timer.start();
                const auto &s=query(limit ? SourceScope : All,point);
                (limit ? scopeTimes : fullTimes).append(timer.nsecsElapsed()/1000.0);
                if (limit) {
                    clear(s);
                    separate=s.independentMappers;
                    scopedChecks=s.mapperChecks;
                    omitted=s.omittedMapperPairs;
                    require(separate>=size && qint64(scopedChecks)+omitted==qint64(widgets)*s.knownMappers,
                            "scope budget accounting mismatch");
                } else {
                    fullChecks=s.mapperChecks;
                    clipped=s.sawLimit;
                    require(!s.sourceScoped && !s.independentMappers && !s.omittedMapperPairs
                            && (clipped || has(s,Mapped,&target,&main,cell,1)),"All no longer independent");
                }
            }
            std::sort(fullTimes.begin(),fullTimes.end());
            std::sort(scopeTimes.begin(),scopeTimes.end());
            require(scopedChecks<fullChecks,"no reduction in mapping checks");
            return QJsonObject{{"forms",size},{"widgets",widgets},{"allChecks",fullChecks},
                {"allLimited",clipped},{"scopeChecks",scopedChecks},{"independentMappers",separate},
                {"omittedPairs",omitted},{"samples",int(scopeTimes.size())},
                {"allMedianUs",fullTimes[11]},{"scopeMedianUs",scopeTimes[11]}};
        };
        const auto compact=measure(20);
        const auto crowded=measure(128);
        require(!compact["allLimited"].toBool() && crowded["allLimited"].toBool(),"cross product not exercised");
        for (int i=0; i<forms.size(); ++i) {
            bind(*forms[i],source,*tools[i]);
            forms[i]->toFirst();
        }
        const auto &dense=scoped();
        require(dense.sourceScoped && dense.sawLimit && dense.mapperChecks==65536,
                "same-source limits relaxed");
        guards["sameSourceLimit"]=dense.mapperChecks;
        report["sourceScope"]=QJsonObject{{"guards",guards},{"small",compact},{"large",crowded}};
    }

    void boundaries() {
        // 有持久索引控件不等于正处在可编辑事务中。不要把 Qt 的 open 标志当成写许可。
        auto decoration = f.projected(3,0);
        auto *label = new QLabel(&f.grid);
        f.grid.setIndexWidget(decoration,label);
        bool persistent = f.grid.isPersistentEditorOpen(decoration);
        const auto &staticItem = query(All);
        bool listed = has(staticItem,Persistent,label,&f.grid,f.alternative.index(3,0),4);
        require(persistent == listed, "static index widget discrepancy");
        report["staticLabel"] = QJsonObject{{"reportedOpenByQt",persistent},{"indexWidgetListed",listed}};

        // 超过扫描额度时不能说未列出的编辑器不存在。单点查询仍需沿实际视图定位。
        QStandardItemModel large(650,2);
        auto last = large.index(420,0);
        large.setData(last,700);
        f.grid.setModel(&large);
        f.grid.setCurrentIndex(last);
        f.grid.selectionModel()->select(QItemSelection(large.index(0,0),large.index(130,1)),
                                        QItemSelectionModel::ClearAndSelect);
        f.grid.openPersistentEditor(last);
        f.grid.scrollTo(last,QAbstractItemView::PositionAtCenter);
        QApplication::processEvents();
        require(f.grid.indexWidget(last) && f.grid.isPersistentEditorOpen(last), "missing omitted editor");
        const auto &limited = query(All);
        require(limited.sawLimit && limited.omittedCells==1044 && limited.omittedSelections &&
                !has(limited,Persistent,f.grid.indexWidget(last),&f.grid,last,1), "coverage status incorrect");
        const auto omitted = limited.omittedCells;
        auto point = cellPoint(f.grid,last);
        const auto &hit = query(PointReuse,point);
        require(has(hit,UnderPointer,&f.grid,&f.grid,last,1),"point lookup failed outside enumeration budget");
        report["limited"] = QJsonObject{{"cells",1300},{"omitted",omitted},{"editorMissed",true},
                                         {"selectionPartial",true},{"pointRecovered",hit.links.constFirst().source.row()}};
        // 合并代理可能有多个源。拒绝把它当作已经验证的单源索引。
        QConcatenateTablesProxyModel multi;
        multi.addSourceModel(&f.source);
        multi.addSourceModel(&f.alternative);
        QComboBox box(&f.root);
        box.setGeometry(18,405,135,40);
        box.setModel(&multi);
        box.setCurrentIndex(1);
        box.show();
        const auto &unsupported = query(PointReuse,center(box));
        require(unsupported.links.isEmpty() && unsupported.unresolved>0,"ambiguous proxy was treated as source");
        report["unsupportedMultiSource"] = unsupported.unresolved;
        f.grid.setModel(&f.mirror);
    }

public:
    Experiment(Read api, bool early, Fixture &form): read(api), startup(early), f(form) {}

    QJsonObject execute() {
        int changes = 0;
        QObject audit;
        for (auto *model : {&f.source,&f.alternative})
            QObject::connect(model,&QAbstractItemModel::dataChanged,&audit,[&changes]{++changes;});
        checkpoint();
        if (read) initial();
        checkpoint();
        f.bind(f.twin,5,2);
        if (read) remap();
        checkpoint();
        auto *delegate = new QStyledItemDelegate(&*f.freeMapper);
        f.freeMapper->setItemDelegate(delegate);
        if (read) revealed();
        checkpoint();

        // 同一 optional 地址重新构造新映射器。旧弱引用必须先变空，地址不能作为永久身份。
        QPointer<QDataWidgetMapper> old(&*f.freeMapper);
        auto oldAddress = quintptr(&*f.freeMapper);
        f.freeMapper.reset();
        require(!old,"the old mapper is still alive");
        if (read) require(query(PointReuse,center(f.twin)).links.isEmpty(),"stale mapping survived destruction");
        f.freeMapper.emplace();
        require(quintptr(&*f.freeMapper)==oldAddress, "address reuse fixture failed");
        f.freeMapper->setModel(&f.mirror);
        f.freeMapper->setOrientation(Qt::Vertical);
        f.freeMapper->setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        f.bind(f.first,5,1);
        if (read) {
            require(has(query(PointReuse,center(f.first)),Mapped,&f.first,&*f.freeMapper,
                        f.source.index(5,1),4), "same-address replacement not tracked");
            report["sameAddressReplacement"] = true;
        }
        checkpoint();
        QPersistentModelIndex saved = f.source.index(5,1);
        f.replaceSource();
        if (read) {
            const auto &swapped = query(PointReuse,center(f.first));
            require(saved.isValid() && !has(swapped,Mapped,&f.first,&*f.freeMapper,saved,4)
                    && has(swapped,Mapped,&f.first,&*f.freeMapper,f.alternative.index(5,1),4),
                    "wrong source reused");
            report["changedSource"] = summary(swapped);
            benchmark();
        }
        checkpoint();
        report["checkpoints"] = checkpoints;
        if (read) {
            boundaries();
            transientEditor();
            lostComboModel();
            unknownVirtuals();
            nestedView();
            hiddenUsers();
            sourceScope();
        }
        require(!changes,"source edited");
        report["sourceSignals"] = changes;
        return report;
    }
};
}

int main(int argc, char **argv) {
    try {
        const auto phase = qgetenv("NOWTIME_NATIVE_PHASE");
        require(argc==1 && qgetenv("NOWTIME_NATIVE_FIXTURE")=="23" && qgetenv("QT_QPA_PLATFORM")=="offscreen"
                && qgetenv("QSG_RHI_BACKEND")=="software" && qgetenv("QT_QUICK_BACKEND")=="software"
                && qgetenv("QML_DISABLE_DISK_CACHE")=="1" && QByteArray(qVersion())=="6.12.1"
                && (phase=="plain" || phase=="startup" || phase=="late"), "offscreen only");
        const auto path = QDir::current().absoluteFilePath("discovery_observer.dll");
        QLibrary module(path);
        module.setLoadHints(QLibrary::PreventUnloadHint);
        if (phase=="startup") require(module.load(),"startup module not loaded");
        QApplication app(argc,argv);
        require(app.platformName()=="offscreen","bad platform");
        checkRuntime();
        QJsonObject report;
        {
            Fixture host;
            if (phase=="late") {
                require(module.load(),"late module not loaded");
                auto attach = reinterpret_cast<Attach>(module.resolve("attachDiscovery"));
                require(attach && attach(),"late attach failed");
            }
            Read read = nullptr;
            if (phase!="plain") {
                read = reinterpret_cast<Read>(module.resolve("readDiscovery"));
                require(read,"observer query not found");
            }
            require(module.isLoaded()==(phase!="plain"),"unexpected extension state");
            report = Experiment(read,phase=="startup",host).execute();
        }
        app.sendPostedEvents(nullptr,QEvent::DeferredDelete);
        require(app.allWindows().isEmpty() && app.allWidgets().isEmpty(),"test window leaked");
        report["qt"] = qVersion();
        report["platform"] = app.platformName();
        report["scale"] = app.primaryScreen()->devicePixelRatio();
        report["phase"] = QString::fromLatin1(phase);
        report["nativeOnly"] = true;
        const auto doc = QJsonDocument(report).toJson(QJsonDocument::Compact);
        std::fwrite(doc.constData(),1,doc.size(),stdout);
        std::fputc(10,stdout);
    } catch (const std::exception &e) {
        std::fprintf(stderr,"%s\n",e.what());
        return 7;
    }
    return 0;
}
