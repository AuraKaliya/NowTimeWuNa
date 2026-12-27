// 自建离屏进程中的只读观察端。只发出已授权的工具参数和推进许可，不收取回写命令。
#include "discovery.h"
#include "primary.h"
#include "geometry.h"
#include <memory>
#include <QDataWidgetMapper>
#include <QDial>
#include <QFileInfo>
#include <QGenericPlugin>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QRegularExpression>
#include <QScrollBar>
#include <QSlider>
#include <QStandardItemModel>
#include <QTimer>
#include <cstdio>
#include <typeinfo>

extern "C" bool attachDiscovery();
extern "C" const discovery::Snapshot *readDiscovery(int,int,int);

namespace {
using namespace discovery;

struct Target {
    QPoint from,to;
    int row,column;
    QPointer<QAbstractSlider> editor;
    Link binding;
    QJsonArray profile,measure;
    quintptr item=0;
};

// 发送局部运动需要的公开数值。不发送对象地址、表内容、窗口标题或桌面位置。
QJsonArray describe(QAbstractSlider *w,QWidget *root,const Target &t) {
    const int kind=typeid(*w)==typeid(QSlider) ? 0 : typeid(*w)==typeid(QDial) ? 1 :
                   typeid(*w)==typeid(QScrollBar) ? 2 : -1;
    if (kind<0 || w->width()>2048 || w->height()>2048 || w->minimum()>=w->maximum()
        || w->minimum()< -1000000 || w->maximum()>1000000 || !w->hasTracking()
        || w->style()!=qApp->style() || !w->styleSheet().isEmpty()) return {};
    if (const auto *s=dynamic_cast<const QSlider *>(w))
        if (s->tickPosition()!=QSlider::NoTicks || s->tickInterval()!=0) return {};
    auto *dial=dynamic_cast<QDial *>(w);
    const auto a=w->mapFrom(root,t.from),b=w->mapFrom(root,t.to);
    return {kind,w->width(),w->height(),int(w->orientation()),int(w->layoutDirection()),
            w->minimum(),w->maximum(),w->value(),w->singleStep(),w->pageStep(),
            int(w->invertedAppearance()),int(w->invertedControls()),int(dial && dial->wrapping()),
            int(dial && dial->notchesVisible()),a.x(),a.y(),b.x(),b.y()};
}

class Observation final : public QObject {
    QVector<Target> plan;
    QPointer<QWidget> root;
    QPointer<const QAbstractItemModel> source;
    QString action,invalid;
    QTimer timer;
    QVector<QMetaObject::Connection> links;

    // 即使用户在相邻两帧之间已经移走焦点，原授权也不能继续。绝不吸收原事件。
    bool eventFilter(QObject *,QEvent *event) override {
        switch (event->type()) {
        case QEvent::MouseButtonPress: case QEvent::MouseButtonDblClick: case QEvent::TouchBegin:
        case QEvent::Wheel: case QEvent::KeyPress: case QEvent::FocusIn: case QEvent::Move:
        case QEvent::Resize: case QEvent::EnabledChange: case QEvent::StyleChange:
        case QEvent::ParentChange: case QEvent::Hide:
            if (!closed && invalid.isEmpty()) invalid="takeover";
            break;
        default: break;
        }
        return false;
    }
    std::unique_ptr<QObject> guards{new QObject};
    bool started=false,closed=false;
    int emitted=0,tries=0;

    // 使用本机单调参考时钟，便于和单独工作的工具进程对照时序。
    void send(QJsonObject packet) {
        packet["at"]=stampMs();
        packet["kind"]="scope";
        std::puts(QJsonDocument(packet).toJson(QJsonDocument::Compact).constData());
        std::fflush(stdout);
    }

    // 发现同源不等于找到原子发布接口。普通内存模型的多格提交能力仍为未知。
    void close(const QString &why) {
        if (closed) return;
        closed=true;
        timer.stop();
        for (const auto &t:plan) if (t.editor) t.editor->removeEventFilter(this);
        guards.reset();
        links.clear();
        send({{"event","end"},{"reason",why},{"steps",emitted},{"writes",0},
              {"transaction","unknown"},{"sameSource",started}});
    }

    // 只记失效，避免在原端通知堆栈中重入。改后恢复也使本次计划失效。
    void watch(const Target &t) {
        t.editor->installEventFilter(this);
        auto revoke=[this] { if (invalid.isEmpty()) invalid="rebound"; };
        auto touch=[this] { if (invalid.isEmpty()) invalid="takeover"; };
        links << connect(t.editor,&QAbstractSlider::valueChanged,guards.get(),touch);
        links << connect(t.editor,&QAbstractSlider::rangeChanged,guards.get(),touch);
        links << connect(t.editor,&QAbstractSlider::sliderPressed,guards.get(),touch);
        links << connect(dynamic_cast<const QDataWidgetMapper *>(t.binding.owner.data()),
                &QDataWidgetMapper::currentIndexChanged,guards.get(),revoke);
        for (const auto &m:t.binding.chain) {
            links << connect(m,&QObject::destroyed,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::modelAboutToBeReset,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::layoutAboutToBeChanged,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::rowsAboutToBeRemoved,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::columnsAboutToBeRemoved,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::rowsAboutToBeMoved,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::columnsAboutToBeMoved,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::rowsAboutToBeInserted,guards.get(),revoke);
            links << connect(m,&QAbstractItemModel::columnsAboutToBeInserted,guards.get(),revoke);
        }
        const int row=t.row,col=t.column;
        links << connect(source,&QAbstractItemModel::dataChanged,guards.get(),
            [touch,row,col](const QModelIndex &a,const QModelIndex &b) {
                if (a.row()<=row && b.row()>=row && a.column()<=col && b.column()>=col) touch();
            });
    }

    // 只在已选窗口和局部授权点查询。每一帧都核对所有目标，包含尚未开始的后续工具。
    QString inspect(Target &t,bool first) {
        auto *w=dynamic_cast<QAbstractSlider *>(root->childAt(t.from));
        if (!w || !w->isEnabled() || !w->isVisible() || w->signalsBlocked() || w->hasFocus()
            || w->isSliderDown() || !primaryPermits(w) || w->sliderPosition()!=w->value()) return "busy";
        for (int k=1;k<=12;++k) {
            const auto delta=t.to-t.from;
            if (root->childAt(t.from+QPoint(delta.x()*k/12,delta.y()*k/12))!=w) return "covered";
        }
        auto info=describe(w,root,t);
        if (info.isEmpty()) return "unsupported";
        const auto *s=readDiscovery(first || emitted==plan.size()*14 ? SourceScope : PointReuse,t.from.x(),t.from.y());
        if (!s || !s->startup || s->sawLimit || s->unresolved || s->skippedObjects
            || (first && !s->sourceScoped) || s->knownMappers!=s->liveWitnesses) return "incomplete";
        const Link *link=nullptr;
        for (const auto &x:s->links) if (x.widget==w) {
            if (link || x.path!=Mapped || x.property!="value") return "ambiguous";
            link=&x;
        }
        if (!link || !link->owner || !dynamic_cast<const QDataWidgetMapper *>(link->owner.data()) ||
            !link->source.isValid() || link->source.parent().isValid() || link->source.row()!=t.row
            || link->source.column()!=t.column) return "scope";
        const auto *model=link->source.model();
        if (typeid(*model)!=typeid(QStandardItemModel)) return "unsupported";
        const auto *item=static_cast<const QStandardItemModel *>(model)->item(t.row,t.column);
        if (!item || typeid(*item)!=typeid(QStandardItem)) return "unsupported";
        // 旧地址只比较，不解引用。静默销毁后同址重建仍须额外身份依据。
        if (first) t.item=quintptr(item);
        if (t.item!=quintptr(item)) return "replaced";
        if (link->source.data().userType()!=QMetaType::Int
            || link->source.data().toInt()!=w->value()) return "source";
        if (first) {
            if (source && source!=model) return "different_source";
            source=model;
            for (const auto &prior:plan)
                if (prior.editor==w || prior.binding.source==link->source) return "duplicate";
            t.binding=*link;
            t.editor=w;
            t.profile=info;
            t.measure=geometry(*w);
            watch(t);
        } else if (source!=model || t.editor!=w || t.profile!=info || t.measure!=geometry(*w) || t.binding.owner!=link->owner
            || t.binding.source!=link->source || t.binding.projected!=link->projected
            || t.binding.chain!=link->chain) return "rebound";
        return {};
    }

    void tick() {
        if (closed) return;
        if (++tries>260) return close("timeout");
        if (!invalid.isEmpty()) return close(invalid);
        if (QThread::currentThread()->loopLevel()!=1) {
            if (started) close("nested");
            return;
        }
        if (!started) {
            root=QApplication::activeWindow();
            if (!root || QApplication::mouseButtons()!=Qt::LeftButton) return;
        }
        if (!root || root!=QApplication::activeWindow() || root->windowHandle()!=QApplication::focusWindow()
            || QApplication::mouseButtons()!=Qt::LeftButton || !qApp->styleSheet().isEmpty()) return close("focus");
        for (auto &t:plan) {
            const QString error=inspect(t,!started);
            if (!error.isEmpty()) return close(error);
        }
        if (!invalid.isEmpty()) return close(invalid);
        for (const auto &link:links) if (!link) return close("unobserved");
        if (!started) {
            started=true;
            QJsonArray tools,depths,measure;
            for (const auto &t:plan) {
                tools.append(t.profile);
                measure.append(t.measure);
                depths.append(t.binding.chain.size());
            }
            send({{"event","begin"},{"profiles",tools},{"depths",depths},{"measure",measure},
                  {"qt",qVersion()},{"style",qApp->style()->objectName()},{"scale",root->devicePixelRatioF()}});
        }
        if (emitted==plan.size()*14)
            return close(action=="apply" ? "no_transaction" : action=="drop" ? "discarded" : "preview");
        auto *primary=dynamic_cast<QAbstractSlider *>(QApplication::focusWidget());
        if (!primary || !primary->isSliderDown()) return close("primary");
        send({{"event","advance"},{"number",emitted++},{"held",primary && primary->isSliderDown()}});
    }

public:
    // 预演、丢弃或申请发布。授权仅给局部起终点及原始行列，不提供预期结果。
    explicit Observation(const QStringList &parts):action(parts[0]) {
        for (int i=1;i<parts.size();i+=6) {
            const QPoint a(parts[i].toInt(),parts[i+1].toInt()),b(parts[i+2].toInt(),parts[i+3].toInt());
            plan.append(Target{a,b,parts[i+4].toInt(),parts[i+5].toInt(),{},{},{},{}});
        }
        connect(qApp,&QCoreApplication::aboutToQuit,this,[this] { close("exited"); });
        connect(&timer,&QTimer::timeout,this,&Observation::tick);
        timer.setTimerType(Qt::PreciseTimer);
        timer.start(7);
    }
};
} // namespace

class DraftPlugin final : public QGenericPlugin {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "draft.json")
public:
    QObject *create(const QString &name,const QString &spec) override {
        // 以下只限定获准的自建实验二进制，关系算法不使用宿主名和场景号。
        const auto file=QFileInfo(QCoreApplication::applicationFilePath()).fileName();
        if (name!="nowtime-draft" || (file!="gesture_host5.exe" && file!="portable_host5.exe")
            || qgetenv("NOWTIME_NATIVE_FIXTURE")!="24" || qgetenv("NOWTIME_NATIVE_PHASE")!="generic"
            || qgetenv("QT_QPA_PLATFORM")!="offscreen" || QGuiApplication::platformName()!="offscreen"
            || QByteArray(qVersion())!="5.15.2" || spec.size()>165) return nullptr;
        static const QRegularExpression grammar(QStringLiteral(
            "\\A(?:view|apply|drop)(?:(?:-(?:0|[1-9][0-9]{0,4})){6}){1,3}\\z"));
        if (!grammar.match(spec).hasMatch()) return nullptr;
        auto parts=spec.split('-');
        for (int i=1;i<parts.size();i++) if (parts[i].toInt()>16384) return nullptr;
        if (!attachDiscovery()) return nullptr;
        auto *job=new Observation(parts);
        if (!discovery::observePrimary(job)) { delete job; return nullptr; }
        return job;
    }
};
#include "draft.moc"
