// 自建离屏灯光工作台。仅链接 Qt Widgets 与 Qt Test，不导出业务对象，不调用任何插件。
#include <QApplication>
#include <QDataWidgetMapper>
#include <QDial>
#include <QFormLayout>
#include <QGroupBox>
#include <QIdentityProxyModel>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMainWindow>
#include <QScrollBar>
#include <QScopedValueRollback>
#include <QSlider>
#include <QSortFilterProxyModel>
#include <QSpinBox>
#include <QSplitter>
#include <QStandardItemModel>
#include <QStyleOptionSlider>
#include <QTimer>
#include <QTransposeProxyModel>
#include <QVBoxLayout>
#include <QWindow>
#include <QtTest/QTest>
#include <cstdio>
#include <windows.h>

namespace {
// 原生窗口轨迹的起点由当前样式和实际几何生成。只在独立样本进程中采集目标参考轨迹。
QPoint handle(const QAbstractSlider &w) {
    if (qobject_cast<const QDial *>(&w)) return QPoint(w.width()*3/4,w.height()/4);
    const bool scroll = qobject_cast<const QScrollBar *>(&w);
    QStyleOptionSlider o;
    o.initFrom(&w);
    o.orientation = w.orientation();
    o.minimum = w.minimum();
    o.maximum = w.maximum();
    o.singleStep = w.singleStep();
    o.pageStep = w.pageStep();
    o.sliderValue = w.value();
    o.sliderPosition = w.sliderPosition();
    o.upsideDown = w.invertedAppearance();
    if (!scroll) {
        o.upsideDown ^= w.orientation()==Qt::Vertical || w.layoutDirection()==Qt::RightToLeft;
        o.direction = Qt::LeftToRight;
    }
    return w.style()->subControlRect(scroll ? QStyle::CC_ScrollBar : QStyle::CC_Slider, &o,
        scroll ? QStyle::SC_ScrollBarSlider : QStyle::SC_SliderHandle, &w).center();
}

QJsonArray xy(QPoint p) { return {p.x(),p.y()}; }
QJsonArray state(const QAbstractSlider *w) { return {w->value(),w->sliderPosition(),w->isSliderDown()}; }

// 合成工作台按值保存灯光预设。备用工作表有独立身份，即使原始坐标和数值都相同。
QJsonArray table(const QStandardItemModel &m) {
    QJsonArray out;
    for (int r=0; r<m.rowCount(); ++r) {
        QJsonArray row;
        for (int c=0; c<m.columnCount(); ++c) row.append(m.index(r,c).data().toInt());
        out.append(row);
    }
    return out;
}

// 工作台全局快捷操作只记录真正收到的滑块事件，不订阅模型数据或工具数值。
struct Delivery : QObject {
    int presses=0, releases=0, synthetic=0;
    bool eventFilter(QObject *receiver, QEvent *e) override {
        if (dynamic_cast<QAbstractSlider *>(receiver)) {
            if (e->type()==QEvent::MouseButtonPress) ++presses;
            if (e->type()==QEvent::MouseButtonRelease) ++releases;
            if ((e->type()==QEvent::MouseButtonPress || e->type()==QEvent::MouseButtonRelease
                    || e->type()==QEvent::MouseMove) && !e->spontaneous()) ++synthetic;
        }
        return false;
    }
};

struct Desk {
    QMainWindow root;
    QStandardItemModel live{7,5}, standby{7,5};
    QIdentityProxyModel bridge;
    QSortFilterProxyModel ordered;
    QTransposeProxyModel vertical;
    QDataWidgetMapper main, setup, motion, spare, notes;
    QSlider *master = new QSlider(Qt::Vertical);
    QSlider *fill = new QSlider(Qt::Horizontal);
    QDial *angle = new QDial;
    QScrollBar *travel = new QScrollBar(Qt::Horizontal);
    QSlider *backup = new QSlider(Qt::Horizontal);
    QSpinBox *draft = new QSpinBox;
    const int cue, user, track;

    explicit Desk(int seed) : cue((3*seed+4)%7), user((cue+1)%7), track((cue+4)%7) {
        // 布局容器持有控件，映射器独立存在。按种子互换分栏位置、尺寸、方向与排序。
        root.layout()->setSizeConstraint(QLayout::SetNoConstraint);
        root.resize(924+(seed%4)*23, 486+(seed%3)*32);
        auto *split = new QSplitter(Qt::Horizontal);
        root.setCentralWidget(split);
        auto *levels = new QGroupBox(QStringLiteral("主照明"));
        auto *column = new QVBoxLayout(levels);
        column->addWidget(master,1,Qt::AlignHCenter);
        auto *bank = new QGroupBox(QStringLiteral("场景灯光"));
        auto *stack = new QVBoxLayout(bank);
        auto *current = new QGroupBox(QStringLiteral("当前预设"));
        auto *controls = new QFormLayout(current);
        auto *staged = new QGroupBox(QStringLiteral("备用预设"));
        auto *options = new QFormLayout(staged);
        controls->addRow(QStringLiteral("补光"),fill);
        controls->addRow(QStringLiteral("转角"),angle);
        controls->addRow(QStringLiteral("灯轨"),travel);
        options->addRow(QStringLiteral("补光"),backup);
        options->addRow(QStringLiteral("编辑草稿"),draft);
        stack->addWidget(seed%2 ? staged : current);
        stack->addWidget(seed%2 ? current : staged);
        split->addWidget(seed%2 ? bank : levels);
        split->addWidget(seed%2 ? levels : bank);
        split->setSizes(seed%2 ? QList<int>{690,200} : QList<int>{200,690});

        master->setFixedWidth(68);
        master->setRange(0,1023);
        master->setInvertedAppearance(seed%2);
        for (auto *w : {fill,backup}) {
            w->setRange(-100,900);
            w->setMinimumHeight(41);
            w->setSingleStep(7);
            w->setInvertedAppearance(seed%2);
            w->setLayoutDirection(seed%3 ? Qt::LeftToRight : Qt::RightToLeft);
        }
        angle->setRange(-180,720);
        angle->setFixedSize(138+(seed%3)*8,138+(seed%3)*8);
        angle->setWrapping(seed%2);
        angle->setNotchesVisible(true);
        travel->setMinimumHeight(32);
        travel->setRange(0,880);
        travel->setSingleStep(11);
        travel->setPageStep(127);
        draft->setRange(0,2000);

        for (auto *model : {&live,&standby}) {
            for (int r=0; r<7; ++r)
                for (int c=0; c<5; ++c)
                    model->setData(model->index(r,c), c ? 430 : (r*17+seed*3)%47);
        }
        bridge.setSourceModel(&live);
        ordered.setSourceModel(&bridge);
        ordered.sort(0,seed%2 ? Qt::DescendingOrder : Qt::AscendingOrder);
        vertical.setSourceModel(&ordered);
        for (auto *mapper : {&main,&setup,&motion,&spare,&notes})
            mapper->setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        main.setModel(&live);
        main.addMapping(master,1);
        main.setCurrentIndex(user);
        setup.setModel(&ordered);
        setup.addMapping(fill,1);
        setup.addMapping(angle,2);
        setup.setCurrentIndex(ordered.mapFromSource(bridge.index(cue,1)).row());
        motion.setModel(&vertical);
        motion.setOrientation(Qt::Vertical);
        motion.addMapping(travel,3);
        motion.setCurrentIndex(ordered.mapFromSource(bridge.index(track,3)).row());
        spare.setModel(&standby);
        spare.addMapping(backup,1);
        spare.setCurrentIndex(cue);
        notes.setModel(&live);
        notes.addMapping(draft,4);
        notes.setCurrentIndex(cue);
        root.show();
        root.activateWindow();
        master->setFocus();
        qApp->processEvents();
        draft->setValue(611+seed);
    }

    // 只在没有插件的样本进程中使用原生窗口鼠标测试。每个控件独立得到真实输入响应。
    QJsonObject reference() {
        QJsonArray paths;
        QJsonObject other;
        for (auto *w : QList<QAbstractSlider *>{fill,angle,travel,backup}) {
            const auto local = handle(*w);
            auto end = local + QPoint((local.x()<w->width()/2 ? 1 : -1)*w->width()/5,0);
            if (w==angle) end = QPoint(w->width()/5,w->height()*2/3);
            const auto a = w->mapTo(&root,local), b = w->mapTo(&root,end);
            auto *win = root.windowHandle();
            const bool hit = root.childAt(a)==w && root.childAt(b)==w;
            QJsonArray frames;
            QTest::mousePress(win,Qt::LeftButton,Qt::NoModifier,a,0);
            frames.append(state(w));
            for (int i=1; i<=12; ++i) {
                auto delta = b-a;
                QTest::mouseMove(win,a+QPoint(i*delta.x()/12,i*delta.y()/12),0);
                frames.append(state(w));
            }
            QTest::mouseRelease(win,Qt::LeftButton,Qt::NoModifier,b,0);
            frames.append(state(w));
            QJsonObject path{{"widget",w->metaObject()->className()},{"start",xy(a)},{"end",xy(b)},
                {"clear",hit},{"cell",QJsonArray{w==travel ? track : cue,w==angle ? 2 : w==travel ? 3 : 1}},
                {"frames",frames}};
            if (w==backup) other=path;
            else paths.append(path);
        }
        return {{"kind","reference"},{"paths",paths},{"backup",other},{"user",QJsonArray{user,1}}};
    }

    // 真实原端在同一表单持续调光、松开和重新按下。采样按工作台自己的时钟进行。
    QJsonObject perform(QApplication &app) {
        const auto initial = table(live), reserve = table(standby);
        auto previous = initial;
        QJsonArray samples, changes, interruption;
        const auto adjustment = qgetenv("NOWTIME_LAB_CHANGE");
        bool otherChanged = false, inconsistent = false, nested = false;
        const int pending = draft->value();
        int tick = 0;
        auto observe = [&] {
            const auto now = table(live);
            otherChanged |= table(standby)!=reserve || backup->value()!=430 || draft->value()!=pending;
            inconsistent |= fill->value()!=now[cue].toArray()[1].toInt()
                || angle->value()!=now[cue].toArray()[2].toInt() || travel->value()!=now[track].toArray()[3].toInt();
            if (now==previous) return;
            for (int r=0; r<7; ++r) {
                for (int c=0; c<5; ++c) {
                    if (r==user && c==1) continue;
                    const int a = previous[r].toArray()[c].toInt(), b = now[r].toArray()[c].toInt();
                    if (a!=b) changes.append(QJsonArray{r,c,a,b,tick,master->isSliderDown(),master->hasFocus(),
                                                      int(app.mouseButtons())});
                }
            }
            previous=now;
        };
        Delivery events;
        app.installEventFilter(&events);
        QTimer poll, timer;
        poll.setTimerType(Qt::PreciseTimer);
        timer.setTimerType(Qt::PreciseTimer);
        QObject::connect(&poll,&QTimer::timeout,&root,observe);
        QPoint origin;
        auto frame = [&] {
            if (nested) return;
            QScopedValueRollback<bool> guard(nested,true);
            auto *w = root.windowHandle();
            if (tick==0 || tick==110) {
                origin = master->mapTo(&root,handle(*master));
                QTest::mousePress(w,Qt::LeftButton,Qt::NoModifier,origin,0);
            } else if (tick==109 || tick==173) {
                auto p = master->mapTo(&root,handle(*master));
                QTest::mouseRelease(w,Qt::LeftButton,Qt::NoModifier,p,0);
            } else {
                // 两笔反向折线，独立保存主端所在格。
                const int n = tick<109 ? tick : tick-110;
                const int y = n<=28 ? n*3 : n<=74 ? 84-(n-28)*4 : -100+(n-74)*3;
                QTest::mouseMove(w,origin+QPoint(n%9-4,tick<109 ? y : -y),0);
                main.submit();
                // 主照明已有可见调整时，操作方会修改待用的灯轨预设。无需知道另一方是否正在工作。
                if (interruption.isEmpty() && qAbs(master->value()-430)>=42 && adjustment!="none") {
                    const auto index = live.index(track,3);
                    const int before=index.data().toInt();
                    int during=before;
                    if (adjustment=="restore") {
                        live.setData(index,before+87);
                        during=travel->value();
                        live.setData(index,before);
                    } else if (adjustment=="rebind") {
                        const auto row = ordered.mapFromSource(bridge.index((track+1)%7,3)).row();
                        motion.setCurrentIndex(row);
                    }
                    const int actual=ordered.mapToSource(ordered.index(motion.currentIndex(),3)).row();
                    interruption = {tick,track,actual,before,during,travel->value(),index.data().toInt()};
                }
            }
            samples.append(QJsonArray{master->value(),master->sliderPosition(),master->isSliderDown(),
                master->hasFocus(),int(app.mouseButtons()),live.index(user,1).data().toInt(),
                QWidget::mouseGrabber()!=nullptr});
            if (++tick==174) {
                timer.stop();
                app.quit();
            }
        };
        QObject::connect(&timer,&QTimer::timeout,&root,frame);
        frame();
        poll.start(4);
        timer.start(8);
        QTimer::singleShot(4500,&app,&QCoreApplication::quit);
        app.exec();
        poll.stop();
        observe();
        return {{"kind","portable"},{"delivery",QJsonArray{events.presses,events.releases,events.synthetic}},
                {"initial",initial},{"final",table(live)},{"samples",samples},
                {"changes",changes},{"interruption",interruption},{"reserve",reserve},{"reserveEnd",table(standby)},{"pending",pending},
                {"draft",draft->value()},{"otherChanged",otherChanged},{"inconsistent",inconsistent},
                {"levels",QJsonArray{fill->value(),angle->value(),travel->value(),backup->value()}},
                {"focus",master->hasFocus()},{"held",int(app.mouseButtons())},{"grab",QWidget::mouseGrabber()!=nullptr}};
    }
};
} // namespace

int main(int argc, char **argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    if (qgetenv("NOWTIME_NATIVE_FIXTURE")!="24" || qgetenv("QT_QPA_PLATFORM")!="offscreen"
        || qgetenv("QT_QUICK_BACKEND")!="software" || qgetenv("QSG_RHI_BACKEND")!="software"
        || !qgetenv("QT_QPA_GENERIC_PLUGINS").isEmpty() || QByteArray(qVersion())!="5.15.2") return 2;
    bool ok=false;
    const int seed=qgetenv("NOWTIME_LAB_SCENE").toInt(&ok);
    if (!ok || seed<0 || seed>99) return 3;
    const auto pass=qgetenv("NOWTIME_LAB_PASS"), change=qgetenv("NOWTIME_LAB_CHANGE");
    if ((pass!="sample" && pass!="operate") || (change!="none" && change!="restore" && change!="rebind")) return 5;
    QCoreApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc,argv);
    if (argc!=1 || app.platformName()!="offscreen") return 4;
    app.setQuitOnLastWindowClosed(false);
    Desk desk(seed);
    auto record = pass=="sample" ? desk.reference() : desk.perform(app);
    record["scale"]=desk.root.devicePixelRatioF();
    record["scene"]=seed;
    record["qt"]=qVersion();
    std::puts(QJsonDocument(record).toJson(QJsonDocument::Compact).constData());
    return 0;
}
