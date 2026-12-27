// 第二路仅在启动者明确选择的自建离屏进程内工作，不查询或修改系统鼠标。
#include "discovery.h"
#include "primary.h"
#include <QApplication>
#include <QDataWidgetMapper>
#include <QDial>
#include <QElapsedTimer>
#include <QItemDelegate>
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
#include <memory>
#include <typeinfo>

namespace discovery {
namespace {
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

// 每个已发现映射器和直接代理各订阅一次。视图或未知回调不能加入这份允许集合。
bool scoped(const Snapshot &all, const Link &link, const QAbstractSlider *target, bool watching,
            QJsonArray &counts) {
    counts={};
    for (int i=0; i<link.chain.size(); ++i) {
        const auto *m=link.chain.at(i).data();
        if (!m) return false;
        QSet<const QObject *> users;
        for (const auto &x:all.links) {
            if (x.path!=Mapped || x.chain.isEmpty()) continue;
            if (x.chain.first()==m) users.insert(x.owner.data());
            for (int j=1; j<x.chain.size(); ++j) {
                if (x.chain.at(j)==m) users.insert(x.chain.at(j-1).data());
            }
        }
        const bool source = i==link.chain.size()-1;
        const int expected=users.size()+int(source)+int(source && watching);
        const int actual=Connections::count(m,SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)));
        counts.append(QJsonArray{actual,expected});
        if (actual!=expected) return false;
        if (source && Connections::count(m,SIGNAL(itemChanged(QStandardItem*)))) return false;
    }
    const int controls=Connections::count(target,SIGNAL(valueChanged(int)));
    counts.append(QJsonArray{controls,int(watching)});
    return controls==int(watching);
}

// 当前操作只持有弱目标和原生持续索引，任何身份变化都不能靠同名或等值恢复资格。
class Gesture final : public QObject {
    Read read;
    Permit permit{};
    QPointer<QWidget> root;
    QPointer<QAbstractSlider> target;
    QPointer<QStandardItemModel> model;
    Link bound{};
    std::unique_ptr<QAbstractSlider> tool;
    QTimer timer;
    QJsonArray frames;
    QJsonArray observations;
    QJsonArray activity, counts;
    QMetaObject::Connection shown, notified;
    bool validatingWrite=false, observedAfterCall=false;
    int attempts=0;
    qint64 setupUs=0,movePeakUs=0,writePeakUs=0;
    QString failure;
    bool done=false, writing=false, published=false;
    int initial=0, current=0, tick=0, ownChanges=0, visibleChanges=0, overlap=0;
    QPoint origin;
    QPersistentModelIndex approved;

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
                           {"frames",frames},{"writes",observations},{"counts",counts},{"attempts",attempts},
                           {"observedAfterCall",observedAfterCall},
                           {"overlap",overlap},{"published",published},{"primary",activity},
                           {"setupUs",double(setupUs)},{"movePeakUs",double(movePeakUs)},
                           {"writePeakUs",double(writePeakUs)}};
        std::puts(QJsonDocument(result).toJson(QJsonDocument::Compact).constData());
        tool.reset();
        deleteLater();
        return false;
    }

    // 每帧只刷新位于授权点的关系。创建、写入、写后核验和逆向写入时全部重新枚举。
    bool verify(bool full, bool first=false) {
        if (!failure.isEmpty()) return finish(failure);
        if (!primaryPermits(target)) return finish("primary");
        if (!root || !target || QApplication::activeWindow()!=root || QApplication::focusWindow()!=root->windowHandle()
            || root->childAt(permit.from)!=target || target->mapTo(root,QPoint())!=origin
            || !target->isVisible() || !target->isEnabled() || !target->hasTracking()
            || target->hasFocus() || target->signalsBlocked() || target->isSliderDown()
            || target->value()!=current || target->sliderPosition()!=current || !matches(target,tool.get())
            || target->style()!=QApplication::style() || !qApp->styleSheet().isEmpty()
            || QWidget::mouseGrabber()==target) return finish("state");
        const auto *s=read(full ? All : PointReuse,permit.from.x(),permit.from.y());
        if (!s || !s->startup || s->sawLimit || s->unresolved || s->skippedObjects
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
        if (!mapper || mapper->submitPolicy()!=QDataWidgetMapper::ManualSubmit || !mapper->itemDelegate()
            || (typeid(*mapper->itemDelegate())!=typeid(QStyledItemDelegate)
                && typeid(*mapper->itemDelegate())!=typeid(QItemDelegate))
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
                    if (auto *sort=dynamic_cast<QSortFilterProxyModel *>(m)) {
                        if (sort->sortColumn()==at.column() || !sort->filterRegularExpression().pattern().isEmpty())
                            return finish("dynamic");
                    }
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
        if (approved.model()!=model || link->source!=approved
            || link->projected!=bound.projected || link->owner!=bound.owner || link->chain!=bound.chain
            || !(approved.flags() & Qt::ItemIsEditable) || !(approved.flags() & Qt::ItemIsEnabled)
            || approved.data(Qt::EditRole).userType()!=QMetaType::Int
            || approved.data(Qt::EditRole).toInt()!=current || link->projected.data(Qt::EditRole).toInt()!=current)
            return finish("rebound");
        if (full) {
            for (const auto &other:s->links) {
                if (&other!=link && other.source==approved) return finish("shared");
            }
            if ((!first && (!shown || !notified)) || !scoped(*s,*link,target,!first,counts))
                return finish("listener");
        }
        return true;
    }

    // 真实写入之前保存当下原件，允许此前用户已经确认的其它格变化。写后不盲目回滚未知修改。
    bool publish(int value) {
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
        const int n=qMin(tick,12);
        const QPoint delta=permit.to-permit.from;
        const QPoint local=permit.from-origin+QPoint(delta.x()*n/12,delta.y()*n/12);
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
    Gesture(QObject *parent, Read discover) : QObject(parent), read(discover) {}

    void begin(const QString &spec) {
        QElapsedTimer elapsed;
        elapsed.start();
        root=QApplication::activeWindow();
        if (!parse(spec,permit) || !root || !root->rect().contains(permit.from)
            || !root->rect().contains(permit.to)) return finishVoid("permission");
        target=dynamic_cast<QAbstractSlider *>(root->childAt(permit.from));
        if (!target || root->childAt(permit.to)!=target || !target->styleSheet().isEmpty())
            return finishVoid("miss");
        origin=target->mapTo(root,QPoint());
        initial=current=target->value();
        tool=privateTool(*target);
        if (!verify(true,true)) return;
        watch();
        timer.setTimerType(Qt::PreciseTimer);
        connect(&timer,&QTimer::timeout,this,&Gesture::advance);
        timer.start(8);
        setupUs=elapsed.nsecsElapsed()/1000;
    }
};
} // namespace

// 通用插件提供的惟一回调。无宿主数据导出，不按测试名或最终数值选择执行分支。
void onReady(QObject *lifetime, Read read, const QString &spec) {
    auto *gesture=new Gesture(lifetime,read);
    gesture->begin(spec);
}
} // namespace discovery
