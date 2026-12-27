// 第二路仅在启动者明确选择的自建离屏进程内工作，不查询或修改系统鼠标。
#include "discovery.h"
#include "primary.h"
#include "impact.h"
#include <QApplication>
#include <QDataWidgetMapper>
#include <QDial>
#include <QElapsedTimer>
#include <QItemDelegate>
#include <QIdentityProxyModel>
#include <QTransposeProxyModel>
#include <QHash>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMouseEvent>
#include <QScrollBar>
#include <QSlider>
#include <QSet>
#include <QSortFilterProxyModel>
#include <QStandardItemModel>
#include <QStyledItemDelegate>
#include <QTimer>
#include <QWindow>
#include <cstdio>
#include <functional>
#include <memory>
#include <typeinfo>

namespace discovery {
namespace {
// 映射器的固定节号与其内部持久索引可能因插行、插列而分离。原生完成定位后
// 立即监视该投影的结构。没有这段历史时，不能仅按当前节号推断哪些编辑器将被刷新。
class StructureHistory final : public QObject {
    struct Epoch final : QObject {
        QPointer<QAbstractItemModel> model;
        QVector<QMetaObject::Connection> guards;
        bool moved=false;
        Epoch(QObject *owner,QAbstractItemModel *m) : QObject(owner),model(m) {
            const auto invalidate=[this] { moved=true; };
            guards << connect(m,&QAbstractItemModel::modelAboutToBeReset,this,invalidate)
                   << connect(m,&QAbstractItemModel::layoutAboutToBeChanged,this,invalidate)
                   << connect(m,&QAbstractItemModel::rowsAboutToBeInserted,this,invalidate)
                   << connect(m,&QAbstractItemModel::rowsAboutToBeRemoved,this,invalidate)
                   << connect(m,&QAbstractItemModel::rowsAboutToBeMoved,this,invalidate)
                   << connect(m,&QAbstractItemModel::columnsAboutToBeInserted,this,invalidate)
                   << connect(m,&QAbstractItemModel::columnsAboutToBeRemoved,this,invalidate)
                   << connect(m,&QAbstractItemModel::columnsAboutToBeMoved,this,invalidate);
        }
    };
    QHash<const QDataWidgetMapper *,Epoch *> entries;

    void mark(QDataWidgetMapper *m) {
        if (typeid(*m)!=typeid(QDataWidgetMapper) || m->thread()!=thread()) return;
        auto *model=m->model();
        if (!model || model->thread()!=thread()) return;
        const auto &kind=typeid(*model);
        if (kind!=typeid(QStandardItemModel) && kind!=typeid(QIdentityProxyModel)
            && kind!=typeid(QSortFilterProxyModel) && kind!=typeid(QTransposeProxyModel)) return;
        auto *&epoch=entries[m];
        if (epoch && epoch->model==model) {
            epoch->moved=false;
            return;
        }
        delete epoch;
        epoch=new Epoch(this,model);
    }

    bool eventFilter(QObject *object,QEvent *event) override {
        if (event->type()!=QEvent::ChildAdded) return false;
        auto *m=dynamic_cast<QDataWidgetMapper *>(object);
        if (!m || entries.contains(m) || entries.size()>=16384 || m->thread()!=thread()) return false;
        // 此处可能仍在构造，只挂接公开通知，不调用模型或部件访问器。
        entries.insert(m,nullptr);
        connect(m,&QDataWidgetMapper::currentIndexChanged,this,[this,m] { mark(m); });
        connect(m,&QObject::destroyed,this,[this,m] { delete entries.take(m); });
        return false;
    }

public:
    explicit StructureHistory(QObject *parent): QObject(parent) { qApp->installEventFilter(this); }
    bool stable(const QDataWidgetMapper *m) const {
        const auto *e=entries.value(m);
        if (!e || e->moved || !e->model || e->model!=m->model()) return false;
        for (const auto &c:e->guards)
            if (!c) return false;
        return true;
    }
};

QPointer<StructureHistory> history;

// Qt 5 的委托引用可能来自外部。只在当前仍存活的子对象中匹配，不解引用借入的地址。
bool ownedDelegate(const QDataWidgetMapper *m) {
    if (!m) return false;
    const QObject *address=m->itemDelegate();
    for (QObject *child:m->children())
        if (child==address) return child->thread()==m->thread()
            && (typeid(*child)==typeid(QItemDelegate) || typeid(*child)==typeid(QStyledItemDelegate));
    return false;
}

enum Outcome { Commit, Reverse, Cancel };

struct Permit {
    QPoint from, to;
    int row, column;
    Outcome outcome;
};

// 仅承认当前命令行授予的起点、终点、真实源格和处置方式。拒绝错列、歧义及不可核实关系。
bool parse(const QString &spec, Permit &permit) {
    const auto fields = spec.split('-');
    if (fields.size()!=8 || fields[0]!="drag") return false;
    int values[7];
    for (int i=0; i<7; ++i) {
        bool ok=false;
        values[i]=fields[i+1].toInt(&ok);
        if (!ok || values[i]<0 || values[i]>16384) return false;
    }
    if (values[4]>=512 || values[5]>=32 || values[6]>Cancel) return false;
    permit={{values[0],values[1]}, {values[2],values[3]}, values[4],values[5],Outcome(values[6])};
    return permit.from!=permit.to;
}

// 比较交互两侧真实状态。并行时允许原生用户手势在两次调用之间自然变化。
struct Primary {
    QWidget *focus = QApplication::focusWidget();
    QWindow *window = QApplication::focusWindow();
    QWidget *grabber = QWidget::mouseGrabber();
    Qt::MouseButtons buttons = QApplication::mouseButtons();
    Qt::KeyboardModifiers modifiers = QApplication::keyboardModifiers();
    QAbstractSlider *tool = dynamic_cast<QAbstractSlider *>(focus);
    int value = tool ? tool->value() : 0;
    int position = tool ? tool->sliderPosition() : 0;
    bool held = tool && tool->isSliderDown();
    bool same() const {
        const Primary now;
        return focus==now.focus && window==now.window && grabber==now.grabber && buttons==now.buttons
            && modifiers==now.modifiers && value==now.value && position==now.position && held==now.held;
    }
};

// 第二路在自己拥有的控件上调用 Qt 的原生鼠标处理方法。若把它发给应用，
// 宿主的全局观察器会在放弃预演时仍然收到合成按压。这里不更改宿主的事件过滤器。
template<class Base> class Local final : public Base {
public:
    void advance(QMouseEvent &event) {
        switch (event.type()) {
        case QEvent::MouseButtonPress: this->mousePressEvent(&event); break;
        case QEvent::MouseMove: this->mouseMoveEvent(&event); break;
        case QEvent::MouseButtonRelease: this->mouseReleaseEvent(&event); break;
        default: event.ignore(); break;
        }
    }
};

bool dispatch(QAbstractSlider *w, QMouseEvent &event) {
    if (auto *slider=dynamic_cast<Local<QSlider> *>(w)) slider->advance(event);
    else if (auto *dial=dynamic_cast<Local<QDial> *>(w)) dial->advance(event);
    else if (auto *bar=dynamic_cast<Local<QScrollBar> *>(w)) bar->advance(event);
    else return false;
    return event.isAccepted();
}

// 复用现有 Qt 控件类自己的按下、连续移动、释放实现。未显示的临时工具不挂到宿主窗口。
std::unique_ptr<QAbstractSlider> privateTool(const QAbstractSlider &source) {
    std::unique_ptr<QAbstractSlider> copy;
    if (typeid(source)==typeid(QSlider)) copy.reset(new Local<QSlider>);
    else if (typeid(source)==typeid(QScrollBar)) copy.reset(new Local<QScrollBar>);
    else if (typeid(source)==typeid(QDial)) {
        const auto &dial=static_cast<const QDial &>(source);
        auto *peer=new Local<QDial>;
        copy.reset(peer);
        peer->setWrapping(dial.wrapping());
        peer->setNotchesVisible(dial.notchesVisible());
        peer->setNotchTarget(dial.notchTarget());
    } else return {};
    copy->setAttribute(Qt::WA_DontShowOnScreen);
    copy->setFocusPolicy(Qt::NoFocus);
    copy->resize(source.size());
    copy->setLayoutDirection(source.layoutDirection());
    copy->setOrientation(source.orientation());
    copy->setRange(source.minimum(),source.maximum());
    copy->setInvertedAppearance(source.invertedAppearance());
    copy->setInvertedControls(source.invertedControls());
    copy->setPageStep(source.pageStep());
    copy->setSingleStep(source.singleStep());
    copy->setValue(source.value());
    return copy;
}

bool matches(const QAbstractSlider *a, const QAbstractSlider *b) {
    if (!a || !b || a->metaObject()!=b->metaObject() || a->size()!=b->size() || a->style()!=b->style()
        || a->layoutDirection()!=b->layoutDirection() || a->orientation()!=b->orientation()
        || a->invertedAppearance()!=b->invertedAppearance() || a->invertedControls()!=b->invertedControls()
        || a->minimum()!=b->minimum() || a->maximum()!=b->maximum()
        || a->singleStep()!=b->singleStep() || a->pageStep()!=b->pageStep()) return false;
    auto *da=dynamic_cast<const QDial *>(a);
    auto *db=dynamic_cast<const QDial *>(b);
    return !da || (db && da->wrapping()==db->wrapping() && da->notchesVisible()==db->notchesVisible()
        && da->notchTarget()==db->notchTarget());
}

// 本试验只接收小型平坦的整数原件。不把缺行、额外角色或子树当作已覆盖。
bool snapshot(QStandardItemModel *model, QVector<int> &values) {
    if (!model || model->rowCount()<1 || model->columnCount()<1 || model->rowCount()>512
        || model->columnCount()>32 || model->rowCount()*model->columnCount()>4096) return false;
    for (int row=0; row<model->rowCount(); ++row) {
        for (int col=0; col<model->columnCount(); ++col) {
            auto *item=model->item(row,col);
            if (!item || typeid(*item)!=typeid(QStandardItem) || item->hasChildren()) return false;
            auto data=model->itemData(model->index(row,col));
            if (data.size()!=1 || data.value(Qt::DisplayRole).userType()!=QMetaType::Int) return false;
            values.append(data.value(Qt::DisplayRole).toInt());
        }
    }
    return true;
}

// Qt 的受保护只读计数接口。按标准 C++ 成员函数指针调用，不把对象转换成派生类。
// 计数不匹配能否决操作，计数相同不能单独证明没有其它写入途径。
struct Connections : QObject {
    static int count(const QObject *object, const char *signal) {
        const auto measure=&Connections::receivers;
        return (object->*measure)(signal);
    }
};

// 批次只登记自己真正建立的通知，不能靠观察到的总数反推授权。
struct Subscriptions {
    struct Watch {
        QPointer<QStandardItemModel> model;
        QPointer<QObject> owner;
        QMetaObject::Connection link;
    };
    QList<Watch> items;
};

// 从原始数据向每条已知同源分支核对实际投递。计数是快速否决条件，不能证明接收者。
bool scoped(const Snapshot &all, const Link &link, const QAbstractSlider *target, const QObject *watcher,
            const QMetaObject::Connection &shown,
            QJsonArray &counts,const Subscriptions &ours,QJsonArray &checks,const QString &phase) {
    counts={};
    impact::Graph graph;
    const auto record=[&](QString reason) {
        checks.append(QJsonObject{{"phase",phase},{"models",graph.from.size()},{"checked",graph.checked},
                                  {"transpose",graph.transposes},{"reason",reason}});
        return reason.isEmpty();
    };
    const auto *source=link.source.model();
    if (!source || !graph.collect(all,source)) return record("scope");
    // 只登记本批次仍存活的真实连接。取消、结束或已被断开的观察器不能抵扣额外回调。
    for (const auto &w:ours.items) {
        if (!w.link) continue;
        if (!w.owner || !w.model) return record("watch");
        if (w.model==source) {
            graph.from[source].insert(w.owner.data(),impact::Role::Observer);
            graph.observers.insert(w.owner.data(),w.link);
        }
    }
    static const int changed=QMetaObjectPrivate::signalIndex(QMetaMethod::fromSignal(&QAbstractItemModel::dataChanged));
    static const int value=QMetaObjectPrivate::signalIndex(QMetaMethod::fromSignal(&QAbstractSlider::valueChanged));
    for (auto it=graph.from.cbegin(); it!=graph.from.cend(); ++it) {
        const int actual=Connections::count(it.key(),SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)));
        counts.append(QJsonArray{actual,it.value().size()});
        if (actual!=it.value().size()) return record("count");
        const QString reason=graph.inspect(it.key(),changed,it.value());
        if (!reason.isEmpty()) return record(reason);
    }
    if (Connections::count(source,SIGNAL(itemChanged(QStandardItem*)))) return record("item");
    const int controls=Connections::count(target,SIGNAL(valueChanged(int)));
    counts.append(QJsonArray{controls,int(watcher!=nullptr)});
    if (controls!=int(watcher!=nullptr)) return record("control");
    impact::Receivers expected;
    if (watcher) {
        expected.insert(watcher,impact::Role::Observer);
        graph.observers.insert(watcher,shown);
    }
    return record(graph.inspect(target,value,expected));
}

// 每次全查时从真实目标格反向映射到所有同源代理，包括当前选择在别行的兄弟分支。
// 代理的筛选条件可在原行集不变时被替换，只有下一次写入才会暴露影响。
bool stablePath(const Link &other, const QModelIndex &source) {
    if (other.chain.isEmpty() || !other.source.isValid()) return false;
    if (other.source.model()!=source.model()) return true;
    QModelIndex index=source;
    for (int i=other.chain.size()-2; i>=0; --i) {
        auto *proxy=dynamic_cast<const QAbstractProxyModel *>(other.chain.at(i).data());
        if (!proxy || proxy->sourceModel()!=index.model()) return false;
        if (auto *sort=dynamic_cast<const QSortFilterProxyModel *>(proxy)) {
            if (!sort->filterRegularExpression().pattern().isEmpty()
                || !sort->filterRegExp().pattern().isEmpty()) return false;
        }
        auto projected=proxy->mapFromSource(index);
        if (!projected.isValid() || proxy->mapToSource(projected)!=index) return false;
        if (auto *sort=dynamic_cast<const QSortFilterProxyModel *>(proxy)) {
            if (sort->sortColumn()==projected.column()) return false;
        }
        index=projected;
    }
    return true;
}

// 当前操作只持有弱目标和原生持续索引，任何身份变化都不能靠同名或等值恢复资格。
class Gesture final : public QObject {
    Read read;
    Subscriptions &ours;
    std::function<void(const QJsonObject &)> complete;
    Permit permit{};
    QPointer<QWidget> root;
    QPointer<QAbstractSlider> target;
    QPointer<QStandardItemModel> model;
    Link bound{};
    std::unique_ptr<QAbstractSlider> tool;
    QTimer timer;
    QJsonArray frames;
    QJsonArray observations;
    QJsonArray activity, counts, coverage, impact;
    impact::PaintScope paintScope;
    QMetaObject::Connection shown, notified;
    bool validatingWrite=false, observedAfterCall=false;
    int attempts=0;
    qint64 setupUs=0,movePeakUs=0,writePeakUs=0;
    QString failure;
    QString phase="prepare";
    bool done=false, writing=false, published=false;
    int initial=0, current=0, tick=0, ownChanges=0, visibleChanges=0, overlap=0;
    QPoint origin;
    QPersistentModelIndex approved;
    quintptr itemIdentity=0;

    void invalidate(QString reason) {
        if (failure.isEmpty()) failure=writing ? "uncertain" : reason;
    }

    // 用户的按下、焦点、键盘接管和布局变化一律原样送达。不屏蔽任何输入。
    bool eventFilter(QObject *obj, QEvent *ev) override {
        if (obj==target && !done) {
            switch (ev->type()) {
            case QEvent::MouseButtonPress: case QEvent::MouseButtonDblClick: case QEvent::TouchBegin:
            case QEvent::Wheel: case QEvent::FocusIn: case QEvent::KeyPress:
            case QEvent::Hide: case QEvent::ParentChange: case QEvent::Move: case QEvent::Resize:
            case QEvent::StyleChange: case QEvent::EnabledChange:
                invalidate("takeover");
                break;
            default: break;
            }
        }
        return false;
    }

    // 停止只释放自己的上下文。写入后的未知情况独立报告，绝不尝试用旧值覆盖用户接管。
    bool finish(const QString &status) {
        if (done) return false;
        done=true;
        timer.stop();
        if (target) target->removeEventFilter(this);
        QJsonObject result{{"kind","gesture"},{"status",validatingWrite ? "uncertain" : status},
                           {"phase",phase},{"frames",frames},{"writes",observations},{"counts",counts},{"attempts",attempts},
                           {"observedAfterCall",observedAfterCall},{"coverage",coverage},{"impact",impact},
                           {"applicationFilters",paintScope.applicationCount()},{"wholeWorkVerified",false},
                           {"overlap",overlap},{"published",published},{"primary",activity},
                           {"setupUs",double(setupUs)},{"movePeakUs",double(movePeakUs)},
                           {"writePeakUs",double(writePeakUs)}};
        if (shown) QObject::disconnect(shown);
        if (notified) QObject::disconnect(notified);
        complete(result);
        tool.reset();
        deleteLater();
        return false;
    }

    // 核验与执行共用一条离散路径，避免终点或中间落点被新控件覆盖后沿用旧目标。
    QPoint sample(int step) const {
        const QPoint d=permit.to-permit.from;
        return permit.from+QPoint(d.x()*step/12,d.y()*step/12);
    }

    // 每帧只刷新位于授权点的关系。创建、写入、写后核验和逆向写入时全部重新枚举。
    bool verify(bool full, bool first=false) {
        if (!failure.isEmpty()) return finish(failure);
        if (QThread::currentThread()->loopLevel()!=1) return finish("nested");
        if (!primaryPermits(target)) return finish("primary");
        if (!root || !target || QApplication::activeWindow()!=root || QApplication::focusWindow()!=root->windowHandle()
            || root->childAt(permit.from)!=target || target->mapTo(root,QPoint())!=origin
            || !target->isVisible() || !target->isEnabled() || !target->hasTracking()
            || target->hasFocus() || target->signalsBlocked() || target->isSliderDown()
            || target->value()!=current || target->sliderPosition()!=current || !matches(target,tool.get())
            || target->style()!=QApplication::style() || !qApp->styleSheet().isEmpty()
            || QWidget::mouseGrabber()==target) return finish("state");
        for (int i=1; i<=12; ++i)
            if (root->childAt(sample(i))!=target) return finish("occluded");
        const auto *s=read(full ? SourceScope : PointReuse,permit.from.x(),permit.from.y());
        if (full && s) {
            coverage.append(QJsonObject{{"phase",phase},{"checks",s->mapperChecks},
                {"otherSources",s->independentMappers},{"omittedPairs",double(s->omittedMapperPairs)},
                {"scoped",s->sourceScoped},{"limited",s->sawLimit}});
        }
        if (!s || (full && !s->sourceScoped) || !s->startup || s->sawLimit || s->unresolved || s->skippedObjects
            || s->popupLists || s->restrictedRoots || s->liveWitnesses!=s->knownMappers) return finish("coverage");
        const Link *link=nullptr;
        for (const auto &x:s->links) {
            if (x.widget!=target.data()) continue;
            if (link || x.path!=Mapped || x.property!="value") return finish("ambiguous");
            link=&x;
        }
        if (!link || !link->source.isValid() || link->source.parent().isValid()
            || link->source.row()!=permit.row || link->source.column()!=permit.column)
            return finish("scope");
        auto *mapper=dynamic_cast<const QDataWidgetMapper *>(link->owner.data());
        // Qt 5 默认使用 QItemDelegate，Qt 6 常见 QStyledItemDelegate，只接受标准委托。
        if (!ownedDelegate(mapper) || mapper->submitPolicy()!=QDataWidgetMapper::ManualSubmit
            || mapper->mappedWidgetAt(mapper->mappedSection(target))!=target)
            return finish("mapping");
        if (first) {
            bound=*link;
            approved=bound.source;
            // 从同一公开可写映射逐层追溯，取得原始的可写对象，观察结果本身不包含写通道。
            auto *m=mapper->model();
            QModelIndex at=bound.projected;
            for (int depth=0; depth<bound.chain.size(); ++depth) {
                if (!m || m!=bound.chain[depth] || at.model()!=m) return finish("mapping");
                if (auto *proxy=dynamic_cast<QAbstractProxyModel *>(m)) {
                    at=proxy->mapToSource(at);
                    m=proxy->sourceModel();
                }
            }
            model=dynamic_cast<QStandardItemModel *>(m);
            if (!model || typeid(*model)!=typeid(QStandardItemModel) || model!=approved.model()
                || at!=approved) return finish("source");
        }
        if (!model || !approved.isValid()) return finish("rebound");
        auto *item=model->item(permit.row,permit.column);
        if (!item || typeid(*item)!=typeid(QStandardItem)) return finish("unsupported");
        // 只比较当前地址，不解引用旧项；静默销毁并在原地址重建仍无法单凭地址排除。
        if (first) itemIdentity=quintptr(item);
        if (itemIdentity!=quintptr(item)) return finish("item_changed");
        if (approved.model()!=model || link->source!=approved
            || link->projected!=bound.projected || link->owner!=bound.owner || link->chain!=bound.chain
            || !(approved.flags() & Qt::ItemIsEditable) || !(approved.flags() & Qt::ItemIsEnabled)
            || approved.data(Qt::EditRole).userType()!=QMetaType::Int
            || approved.data(Qt::EditRole).toInt()!=current || link->projected.data(Qt::EditRole).toInt()!=current)
            return finish("rebound");
        if (full) {
            for (const auto &other:s->links) {
                if (&other!=link && other.source==approved) return finish("shared");
                if (other.path==Mapped && other.source.model()==model) {
                    auto *peer=dynamic_cast<const QDataWidgetMapper *>(other.owner.data());
                    if (!ownedDelegate(peer) || !history || !history->stable(peer)) return finish("structure");
                }
                if (!stablePath(other,approved)) return finish("dynamic");
            }
            if ((!first && (!shown || !notified))
                || !scoped(*s,*link,target,first ? nullptr : this,shown,counts,ours,impact,phase))
                return finish("listener");
            if (!paintScope.accept(target,mapper->itemDelegate(),this)) return finish("filter");
        }
        return true;
    }

    // 真实写入之前保存当下原件，允许此前用户已经确认的其它格变化。写后不盲目回滚未知修改。
    bool publish(int value) {
        phase=published ? "undo" : "publish";
        QElapsedTimer elapsed;
        elapsed.start();
        if (!verify(true)) return false;
        if (current==value || value<target->minimum() || value>target->maximum()) return finish("unchanged");
        QVector<int> expected, observed;
        if (!snapshot(model,expected)) return finish("unsupported");
        const int offset=permit.row*model->columnCount()+permit.column;
        if (offset>=expected.size() || expected[offset]!=current) return finish("conflict");
        expected[offset]=value;
        Primary before;
        ownChanges=visibleChanges=0;
        ++attempts;
        validatingWrite=writing=true;
        current=value;
        const bool ok=model->setData(approved,value,Qt::EditRole);
        writing=false;
        observedAfterCall=model && approved.isValid() && approved.data(Qt::EditRole).toInt()==value;
        if (!ok || !failure.isEmpty() || !model || !target || ownChanges!=1 || visibleChanges!=1
            || !before.same() || !snapshot(model,observed) || expected!=observed || !approved.isValid()
            || approved.data(Qt::EditRole).toInt()!=value || target->value()!=value)
            return finish("uncertain");
        if (!verify(true)) return false;
        validatingWrite=false;
        observations.append(QJsonArray{value,before.held,before.value});
        writePeakUs=qMax(writePeakUs,elapsed.nsecsElapsed()/1000);
        return true;
    }

    // 每个定时器时隙推进一次原生按键状态，期间用户原有的窗口事件继续正常处理。
    void advance() {
        QElapsedTimer elapsed;
        elapsed.start();
        if (done || !verify(false)) return;
        const Primary before;
        const QPoint local=sample(qMin(tick,12))-origin;
        const auto event=tick==0 ? QEvent::MouseButtonPress :
                         tick<=12 ? QEvent::MouseMove : QEvent::MouseButtonRelease;
        const bool down=event!=QEvent::MouseButtonRelease;
        QMouseEvent input(event,local,local,tool->mapToGlobal(local),
                          event==QEvent::MouseMove ? Qt::NoButton : Qt::LeftButton,
                          down ? Qt::LeftButton : Qt::NoButton, Qt::NoModifier);
        if (!dispatch(tool.get(),input) || !before.same() || tool->isSliderDown()!=down)
            return finishVoid("input");
        frames.append(QJsonArray{tool->value(),tool->sliderPosition(),tool->isSliderDown()});
        activity.append(QJsonArray{before.value,before.position,before.held,int(before.buttons)});
        if (before.held && before.buttons==Qt::LeftButton) ++overlap;
        movePeakUs=qMax(movePeakUs,elapsed.nsecsElapsed()/1000);
        if (++tick<=13) return;
        timer.stop();
        if (permit.outcome==Cancel) return finishVoid("cancelled");
        if (!publish(tool->value())) return;
        published=true;
        phase="committed";
        if (permit.outcome==Commit) return finishVoid("observed");
        QTimer::singleShot(22,this,[this] {
            if (!done && publish(initial)) finish("reversed");
        });
    }

    void finishVoid(const QString &result) {
        finish(result);
    }

    // 目标出现过外部变化即放弃旧票，即使稍后恢复原值也不恢复资格。
    void watch() {
        target->installEventFilter(this);
        shown=connect(target,&QAbstractSlider::valueChanged,this,[this](int value) {
            if (!writing || value!=current || ++visibleChanges!=1) invalidate("takeover");
        });
        connect(target,&QAbstractSlider::rangeChanged,this,[this] { invalidate("range"); });
        connect(target,&QAbstractSlider::sliderPressed,this,[this] { invalidate("takeover"); });
        notified=connect(model,&QAbstractItemModel::dataChanged,this,
            [this](const QModelIndex &first,const QModelIndex &last) {
                if (writing) {
                    if (first!=approved || last!=approved || ++ownChanges!=1) invalidate("unexpected");
                } else if (first.row()<=permit.row && permit.row<=last.row()
                           && first.column()<=permit.column && permit.column<=last.column())
                    invalidate("conflict");
            });
        ours.items.append({model,this,notified});
        const auto structure=[this] { invalidate("structure"); };
        for (const auto &node:bound.chain) {
            const auto *m=node.data();
            connect(m,&QObject::destroyed,this,structure);
            connect(m,&QAbstractItemModel::modelAboutToBeReset,this,structure);
            connect(m,&QAbstractItemModel::layoutAboutToBeChanged,this,structure);
            connect(m,&QAbstractItemModel::rowsAboutToBeInserted,this,structure);
            connect(m,&QAbstractItemModel::rowsAboutToBeRemoved,this,structure);
            connect(m,&QAbstractItemModel::rowsAboutToBeMoved,this,structure);
            connect(m,&QAbstractItemModel::columnsAboutToBeInserted,this,structure);
            connect(m,&QAbstractItemModel::columnsAboutToBeRemoved,this,structure);
            connect(m,&QAbstractItemModel::columnsAboutToBeMoved,this,structure);
        }
        auto *m=dynamic_cast<const QDataWidgetMapper *>(bound.owner.data());
        connect(m,&QDataWidgetMapper::currentIndexChanged,this,structure);
        connect(m,&QObject::destroyed,this,structure);
    }

public:
    Gesture(QObject *parent, Read discover, Subscriptions &links,
            std::function<void(const QJsonObject &)> completed)
        : QObject(parent), read(discover), ours(links), complete(std::move(completed)) {}

    const QWidget *widget() const { return target.data(); }
    const QPersistentModelIndex &cell() const { return approved; }
    void reject(const QString &reason) { finish(reason); }

    // 未轮到的目标也必须立即监听。用户修改后复原时，只重读最终值不足以判断资格。
    bool prepare(const QString &spec, const QSet<const QWidget *> &claimed) {
        QElapsedTimer elapsed;
        elapsed.start();
        root=QApplication::activeWindow();
        if (!parse(spec,permit) || !root || !root->rect().contains(permit.from)
            || !root->rect().contains(permit.to)) return finish("permission");
        target=dynamic_cast<QAbstractSlider *>(root->childAt(permit.from));
        if (!target || root->childAt(permit.to)!=target || !target->styleSheet().isEmpty())
            return finish("miss");
        if (claimed.contains(target)) return finish("overlap");
        origin=target->mapTo(root,QPoint());
        initial=current=target->value();
        tool=privateTool(*target);
        if (!verify(true,true)) return false;
        watch();
        timer.setTimerType(Qt::PreciseTimer);
        connect(&timer,&QTimer::timeout,this,&Gesture::advance);
        setupUs=elapsed.nsecsElapsed()/1000;
        return true;
    }

    bool ready() {
        phase="recheck";
        return verify(true);
    }

    void start() {
        phase="input";
        timer.start(8);
    }
};

// 一次性锚定整组目标。已确认的前一笔不会被后面的失败覆盖，未执行的笔不自动重试。
class Series final : public QObject {
    Read discover;
    Subscriptions observers;
    QVector<QPointer<Gesture>> queue;
    QJsonArray results;
    bool standalone=false, done=false;
    int requested=0, started=0;

    void stop(const QString &status) {
        if (done) return;
        done=true;
        QJsonObject data{{"kind","series"},{"status",status},{"requested",requested},
                         {"started",started},{"segments",results}};
        if (standalone && !results.isEmpty()) data=results.first().toObject();
        std::puts(QJsonDocument(data).toJson(QJsonDocument::Compact).constData());
        deleteLater();
    }

    void next() {
        if (done) return;
        if (started==queue.size()) return stop("complete");
        auto *gesture=queue.at(started).data();
        if (!gesture) return stop("stopped");
        if (!gesture->ready()) return;
        ++started;
        gesture->start();
    }

    void completed(int index, QJsonObject report) {
        if (done) return;
        report.insert("index",index);
        results.append(report);
        const QString status=report["status"].toString();
        if (status!="observed" && status!="reversed" && status!="cancelled")
            return stop("stopped");
        if (started==requested) return stop("complete");
        QTimer::singleShot(0,this,[this]{ next(); });
    }

public:
    Series(QObject *parent, Read read) : QObject(parent), discover(read) {
        // 正常退出也要交代已经做过的动作，不能因下一笔或待撤回尚未运行就丢掉凭据。
        connect(qApp,&QCoreApplication::aboutToQuit,this,[this] {
            if (done) return;
            if (started>results.size() && queue.value(started-1)) queue.at(started-1)->reject("exiting");
            else stop("stopped");
        });
    }

    void begin(const QString &spec) {
        const auto parts=spec.split('-');
        standalone=parts.first()=="drag";
        requested=(parts.size()-1)/7;
        if ((!standalone && parts.first()!="series") || (parts.size()-1)%7
            || (standalone ? requested!=1 : requested<2 || requested>6))
            return stop("stopped");
        QSet<const QWidget *> tools;
        QSet<QPersistentModelIndex> cells;
        QPointer<const QAbstractItemModel> work;
        for (int i=0; i<requested; ++i) {
            auto *g=new Gesture(this,discover,observers,[this,i](const auto &report) { completed(i,report); });
            queue.append(g);
            if (!g->prepare("drag-"+parts.mid(i*7+1,7).join('-'),tools)) return;
            if (!i) work=g->cell().model();
            if (!work || g->cell().model()!=work) {
                g->reject("different_source");
                return;
            }
            if (cells.contains(g->cell())) {
                g->reject("overlap");
                return;
            }
            tools.insert(g->widget());
            cells.insert(g->cell());
        }
        next();
    }
};
} // namespace

// 先于业务表单开始观察。仅监听构造及已确认的标准投影，不修改用户的映射。
void observeStructure(QObject *lifetime) {
    if (!history) history=new StructureHistory(lifetime);
}

// 通用插件提供的惟一回调。无宿主数据导出，不按测试名或最终数值选择执行分支。
void onReady(QObject *lifetime, Read read, const QString &spec) {
    auto *series=new Series(lifetime,read);
    series->begin(spec);
}
} // namespace discovery
