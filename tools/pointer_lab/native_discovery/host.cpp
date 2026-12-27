#include "fixture.h"
#include "discovery.h"
#include <QConcatenateTablesProxyModel>
#include <QDir>
#include <QElapsedTimer>
#include <QScreen>
#include <QFileInfo>
#include <QJsonArray>
#include <QLabel>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLibrary>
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
        if (read) boundaries();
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
