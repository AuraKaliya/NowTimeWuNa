// 独立离屏验收宿主。只创建标准 Qt 控件，既不引用插件接口，也不向它提供根或模型。
#include <QApplication>
#include <QDataWidgetMapper>
#include <QDial>
#include <QEventLoop>
#include <QLabel>
#include <QIdentityProxyModel>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPointer>
#include <QScrollBar>
#include <QRegularExpression>
#include <QSlider>
#include <QSignalBlocker>
#include <QTableView>
#include <QSpinBox>
#include <QSortFilterProxyModel>
#include <QStandardItemModel>
#include <QStyleOptionSlider>
#include <QTimer>
#include <QTransposeProxyModel>
#include <QWindow>
#include <QtTest/QTest>
#include <cstdio>
#include <memory>
#include <windows.h>

namespace {
// 单路原生输入给出基准。部件只根据尺寸与配置生成测试轨迹，不向另一路透露结果。
QPoint handle(QAbstractSlider &w) {
    if (qobject_cast<QDial *>(&w)) return QPoint(w.width()-24, w.height()/2);
    QStyleOptionSlider o;
    o.initFrom(&w);
    o.orientation = w.orientation();
    o.minimum = w.minimum();
    o.maximum = w.maximum();
    o.singleStep = w.singleStep();
    o.pageStep = w.pageStep();
    o.sliderValue = w.value();
    o.sliderPosition = w.sliderPosition();
    o.upsideDown = w.invertedAppearance() != (w.orientation() == Qt::Vertical);
    const bool bar = qobject_cast<QScrollBar *>(&w) != nullptr;
    return w.style()->subControlRect(bar ? QStyle::CC_ScrollBar : QStyle::CC_Slider, &o,
        bar ? QStyle::SC_ScrollBarSlider : QStyle::SC_SliderHandle, &w).center();
}

QJsonArray state(const QAbstractSlider &tool) {
    return {tool.value(), tool.sliderPosition(), tool.isSliderDown()};
}

QJsonArray point(QPoint p) {
    return {p.x(), p.y()};
}

// 宿主内普通的全应用统计器。观察器只计事件种类，不收集用户坐标或文本。
class AppEvents final : public QObject {
public:
    int physical=0, privateEvents=0;
    bool eventFilter(QObject *obj,QEvent *event) override {
        if (dynamic_cast<QAbstractSlider *>(obj) && (event->type()==QEvent::MouseButtonPress
            || event->type()==QEvent::MouseMove || event->type()==QEvent::MouseButtonRelease)) {
            if (event->spontaneous()) ++physical;
            else ++privateEvents;
        }
        return false;
    }
};

// 普通重绘也能引起跨模型行为。该测试不在 dataChanged 或 valueChanged 上增加订阅。
class PaintListener final : public QObject {
public:
    QAbstractSlider *target=nullptr;
    QStandardItemModel *other=nullptr;
    int hits=0;
    bool eventFilter(QObject *,QEvent *event) override {
        if (event->type()==QEvent::Paint && target->value()!=680) {
            ++hits;
            other->setData(other->index(0,0),498);
        }
        return false;
    }
};

// 同一数据结构随机换位，普通值故意重复。右侧工具可经两层代理绑定到底层格。
struct Form {
    int shape, layout, issue, row, col;
    QWidget root;
    QSlider primary{Qt::Horizontal, &root};
    QAbstractSlider *secondary;
    QStandardItemModel source{4,3};
    QSortFilterProxyModel order;
    QStandardItemModel decoy{4,3};
    QTransposeProxyModel turn;
    QIdentityProxyModel identity;
    QIdentityProxyModel sibling;
    QDataWidgetMapper left, right, extra;
    QJsonArray journal;
    QPoint a, from, to;
    bool changed=false, takeoverScheduled=false, replaced=false;
    QJsonArray held;
    QVector<QSlider *> otherControls;
    QVector<QStandardItemModel *> otherTables;
    QVector<QDataWidgetMapper *> otherMappers;
    std::unique_ptr<QSlider> hidden;
    QPointer<QSpinBox> editor;
    QStandardItemModel external{1,1};
    PaintListener paint;

    Form(int scene, bool reference) :
        shape(scene%10), layout((scene/10)%10), issue(reference ? 0 : scene/100),
        row((shape+layout)%3), col(1+(shape+2*layout)%2) {
        root.resize(928, 452);
        primary.setGeometry(40+layout*8, 30, 340, 56);
        primary.setRange(0,1000);
        primary.setValue(240);
        if (shape == 1) secondary = new QDial(&root);
        else if (shape == 2) secondary = new QScrollBar(Qt::Horizontal, &root);
        else secondary = new QSlider(shape == 3 ? Qt::Vertical : Qt::Horizontal, &root);
        secondary->setGeometry(470+layout*7, 48, shape == 1 ? 194 : shape == 3 ? 64 : 350,
                               shape == 1 ? 194 : shape == 3 ? 350 : 56);
        secondary->setRange(0,1000);
        secondary->setSingleStep(3);
        secondary->setPageStep(71);
        secondary->setInvertedAppearance(shape == 4);
        for (int r=0; r<4; ++r) {
            for (int c=0; c<3; ++c)
                source.setData(source.index(r,c), c==0 ? 11+r*7 : r==3 ? 240 : 680);
        }
        external.setData(external.index(0,0),293);
        if (scene/100==18) source.setData(source.index(row,col),1000);
        // 已有映射后再插行或列。内部持久索引会随结构移动，固定节号可能没变。
        if (issue==35 || issue==36) {
            hidden.reset(new QSlider(Qt::Horizontal,&root));
            hidden->setRange(0,1000);
            hidden->setGeometry(20,180,300,36);
            extra.setModel(&source);
            extra.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            if (issue==35) {
                source.removeColumn(0);
                extra.addMapping(hidden.get(),col-1);
                extra.setCurrentIndex(row);
                source.insertColumn(0);
                for (int r=0; r<4; ++r) source.setData(source.index(r,0),11+r*7);
            } else {
                source.removeRow(0);
                extra.setOrientation(Qt::Vertical);
                extra.addMapping(hidden.get(),row-1);
                extra.setCurrentIndex(col);
                source.insertRow(0);
                for (int c=0; c<3; ++c) source.setData(source.index(0,c),c==0 ? 11 : 680);
            }
            hidden->setValue(909);
        }
        // 只在宿主侧设置原生映射，测试过程中不向扩展传递任何对象。
        left.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        left.setModel(&source);
        left.addMapping(&primary,1);
        left.setCurrentIndex(3);
        auto dest = source.index(row,col);
        if (layout) {
            order.setSourceModel(&source);
            order.sort(0, Qt::DescendingOrder);
            dest = order.mapFromSource(dest);
            auto *last = layout == 1 ? static_cast<QAbstractProxyModel *>(&identity)
                                     : static_cast<QAbstractProxyModel *>(&turn);
            if (issue==52) {
                // 保留另一来源的整套有效票据，当前投影则改由同上下文的其它函数转发。
                turn.setSourceModel(&decoy);
                turn.QAbstractProxyModel::setSourceModel(&order);
                QObject::connect(&order,&QAbstractItemModel::dataChanged,&turn,
                    [this](const QModelIndex &a,const QModelIndex &b,const QVector<int> &roles) {
                        const auto at=order.mapToSource(a);
                        if (at.row()==row && at.column()==col)
                            external.setData(external.index(0,0),488);
                        emit turn.dataChanged(turn.mapFromSource(a),turn.mapFromSource(b),roles);
                    });
            } else last->setSourceModel(&order);
            dest = last->mapFromSource(dest);
        }
        right.setModel(const_cast<QAbstractItemModel *>(dest.model()));
        right.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
        if (layout==2) right.setOrientation(Qt::Vertical);
        right.addMapping(secondary,layout == 2 ? dest.row() : dest.column());
        right.setCurrentIndex(layout == 2 ? dest.column() : dest.row());
        if (issue==40 || issue==41 || issue==45) {
            // 另一组编辑器显示不同的一格，但它所在的代理仍然收到原件所有变化。
            hidden.reset(new QSlider(Qt::Horizontal,&root));
            hidden->setRange(0,1000);
            sibling.setSourceModel(&source);
            extra.setModel(&sibling);
            extra.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            extra.addMapping(hidden.get(),3-col);
            extra.setCurrentIndex(row);
            hidden->setValue(912);
        }
        if (issue>=30 && issue<=34) buildPeers();
        if (issue==46)
            QObject::connect(&external,&QStandardItemModel::dataChanged,&root,[] {});
        if (issue==47)
            replaced=QObject::disconnect(&order,SIGNAL(headerDataChanged(Qt::Orientation,int,int)),&turn,nullptr);
        if (issue==48) {
            replaced=QObject::disconnect(&source,SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)),&left,nullptr);
            QObject::connect(&source,SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)),&left,SLOT(toLast()));
        }
        paint.target=secondary;
        paint.other=&external;
        if (issue==49) secondary->installEventFilter(&paint);
        if (issue==50) root.installEventFilter(&paint);
        root.show();
        root.activateWindow();
        primary.setFocus();
        qApp->processEvents();
        a = primary.mapTo(&root,handle(primary));
        from = secondary->mapTo(&root,handle(*secondary));
        to = shape==1 ? secondary->mapTo(&root,QPoint(32,62))
                       : from + (shape==3 ? QPoint(0,92) : QPoint(shape==4 ? 78 : -84,0));
    }

    // 同一界面中大量现有控件，大部分处理另外的原件。所有测试数据都由宿主生成。
    void buildPeers() {
        const int count=issue==30 ? 60 : 128;
        for (int i=0; i<620; ++i) {
            auto *other=new QSlider(Qt::Horizontal,&root);
            other->hide();
            other->setRange(0,1000);
            otherControls.append(other);
            if (i>=count) continue;
            auto *data=new QStandardItemModel(1,1,&root);
            data->setData(data->index(0,0),680);
            auto *map=new QDataWidgetMapper(&root);
            map->setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            map->setModel(data);
            map->addMapping(other,0);
            map->setCurrentIndex(0);
            other->setValue(850+i%100);
            otherTables.append(data);
            otherMappers.append(map);
        }
    }

    QJsonArray peerState() const {
        QJsonArray rows;
        for (int i=0; i<otherTables.size(); ++i)
            rows.append(QJsonArray{otherTables[i]->index(0,0).data().toInt(),otherControls[i]->value()});
        return rows;
    }

    QJsonArray grid() const {
        QJsonArray result;
        for (int i=0; i<source.rowCount(); ++i) {
            QJsonArray cells;
            for (int j=0; j<source.columnCount(); ++j)
                cells.append(source.index(i,j).data(Qt::EditRole).toInt());
            result.append(cells);
        }
        return result;
    }

    // 单路真控件从窗口接收按下、移动和释放。测试结果只交给外部核验程序。
    QJsonArray standalone() {
        QJsonArray result;
        auto *win = root.windowHandle();
        QTest::mousePress(win,Qt::LeftButton,Qt::NoModifier,from,0);
        result.append(state(*secondary));
        for (int i=1; i<=12; ++i) {
            QPoint p = from + QPoint((to.x()-from.x())*i/12,(to.y()-from.y())*i/12);
            QTest::mouseMove(win,p,0);
            result.append(state(*secondary));
        }
        QTest::mouseRelease(win,Qt::LeftButton,Qt::NoModifier,to,0);
        result.append(state(*secondary));
        return result;
    }

    void cover(QPoint spot) {
        auto *label=new QLabel(&root);
        label->setGeometry(spot.x()-6,spot.y()-6,12,12);
        label->show();
        label->raise();
    }

    // 仅验收端刻意模拟没有信号的同值替换，旧索引仍然有效。
    void replaceItem() {
        auto *item=new QStandardItem;
        item->setData(source.index(row,col).data(),Qt::EditRole);
        QSignalBlocker blocked(&source);
        source.setItem(row,col,item);
    }

    // 新规则在设置时接纳所有现有值，写入新值后才会改变行集合。
    void restrictExisting() {
        QStringList literals;
        for (int r=0; r<source.rowCount(); ++r)
            literals.append(QRegularExpression::escape(source.index(r,col).data().toString()));
        order.setFilterKeyColumn(col);
        order.setFilterRegularExpression("^(?:"+literals.join('|')+")$");
    }

    // 只改变宿主的订阅，不把新订阅或外部模型注册到插件。接收对象可以完全相同。
    void substitute() {
        QAbstractItemModel *sender=&source;
        QObject *receiver=&left;
        if (issue==40 || issue==45) { sender=&sibling; receiver=&extra; }
        if (issue==43) { sender=&order; receiver=&turn; }
        if (issue==44) receiver=&source;
        if (issue!=40)
            replaced=QObject::disconnect(sender,SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)),receiver,nullptr);
        QObject::connect(sender,&QAbstractItemModel::dataChanged,receiver,
            [this](const QModelIndex &at) {
                const auto original=at.model()==&order ? order.mapToSource(at) : at;
                if (original.row()==row && original.column()==col)
                    external.setData(external.index(0,0),463);
            },issue==42 ? Qt::QueuedConnection : Qt::AutoConnection);
    }

    // 所有注入的冲突仅由验收端制造，不传入观察器，用户自己的动作也可在禁用插件时复验。
    void interrupt() {
        if (changed) return;
        changed = true;
        auto index = source.index(row,col);
        if (issue==51) {
            qApp->installEventFilter(&paint);
        } else if (issue==38) {
            substitute();
        } else if (issue==1) {
            source.setData(index,409);
            source.setData(index,680);
        } else if (issue==2) {
            right.addMapping(secondary,layout==2 ? (right.mappedSection(secondary)+1)%3 : 3-col);
        } else if (issue==3) {
            secondary->setRange(0,900);
            secondary->setRange(0,1000);
        } else if (issue==4) {
            auto *other = new QSlider(Qt::Horizontal,&root);
            other->setRange(0,1000);
            other->setGeometry(12,190,287,48);
            other->show();
            extra.setModel(&source);
            extra.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            extra.addMapping(other,col);
            extra.setCurrentIndex(row);
            other->setValue(217);
        } else if (issue==5) {
            source.setData(source.index(row,3-col),517);
        } else if (issue==6) {
            secondary->setFocus();
            primary.setFocus();
        } else if (issue==7) {
            source.setData(index,337);
        } else if (issue==8) {
            source.item(row,col)->setEditable(false);
        } else if (issue==10) {
            hidden.reset(new QSlider);
            hidden->setRange(0,1000);
            extra.setModel(&source);
            extra.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
            extra.addMapping(hidden.get(),col);
            extra.setCurrentIndex(row);
            hidden->setValue(870);
        } else if (issue==11) {
            right.clearMapping();
            right.addMapping(secondary,right.orientation()==Qt::Horizontal ? 3-col : (col+1)%3);
        } else if (issue==12) {
            auto *v=new QTableView(&root);
            v->setModel(&source);
            v->setGeometry(20,110,406,292);
            v->show();
            v->setCurrentIndex(source.index(3,0));
            v->clearSelection();
            v->edit(index);
            editor=qobject_cast<QSpinBox *>(v->indexWidget(index));
            if (editor) editor->setValue(851);
        } else if (issue==32) {
            auto *m=otherMappers.last();
            m->setModel(&source);
            m->addMapping(otherControls[0],col);
            m->setCurrentIndex(row);
            otherControls[0]->setValue(909);
        } else if (issue==33) {
            otherMappers.last()->addMapping(secondary,0);
        } else if (issue==34) {
            otherMappers.last()->setCurrentIndex(-1);
            otherMappers.last()->setSubmitPolicy(QDataWidgetMapper::AutoSubmit);
            for (auto *m:otherMappers) m->setSubmitPolicy(QDataWidgetMapper::AutoSubmit);
        } else if (issue==25 || issue==26) {
            cover(issue==25 ? to : (from+to)/2);
        } else if (issue==28) {
            QEventLoop nested;
            QTimer::singleShot(165,&nested,&QEventLoop::quit);
            nested.exec();
        } else if (issue==23) {
            replaceItem();
        } else if (issue==21) {
            restrictExisting();
        } else if (issue==16) {
            QObject::connect(secondary,&QAbstractSlider::valueChanged,&root,[this] {
                external.setData(external.index(0,0),451);
            });
        } else if (issue==17) {
            QObject::connect(&source,&QStandardItemModel::itemChanged,&root,[this](QStandardItem *i) {
                if (i->row()==row && i->column()==col) external.setData(external.index(0,0),453);
            });
        }
    }

    // 用户持续按住并提交，逐帧记录鼠标状态、焦点和用户数据。插件未启用时也走同一路径。
    void drive(QApplication &app, const QJsonArray &reference) {
        AppEvents events;
        app.installEventFilter(&events);
        QJsonArray samples;
        int tick = 0;
        bool nested = false;
        const auto original = grid();
        // 直接读原件生成验收轨迹。正常组不额外订阅模型信号，不给接入器加例外。
        // 一条既有订阅换成另一条，其数量不变。检验监听计数无法证明的作用域。
        if (issue==37 || issue==40 || (issue>=42 && issue<=45)) substitute();
        if (issue==19 || issue==20) {
            replaced=QObject::disconnect(&source,SIGNAL(dataChanged(QModelIndex,QModelIndex,QVector<int>)),&left,nullptr);
            QObject::connect(&source,&QStandardItemModel::dataChanged,&root,
                [this](const QModelIndex &i,const QModelIndex &,const QVector<int> &) {
                    if (i.row()!=row || i.column()!=col) return;
                    if (issue==19) {
                        external.setData(external.index(0,0),455);
                    } else if (!hidden) {
                        hidden.reset(new QSlider);
                        hidden->setRange(0,1000);
                        extra.setModel(&source);
                        extra.setSubmitPolicy(QDataWidgetMapper::ManualSubmit);
                        extra.addMapping(hidden.get(),col);
                        extra.setCurrentIndex(row);
                        hidden->setValue(887);
                    }
                });
        }
        if (issue==13 || issue==14) {
            QObject::connect(&source,&QStandardItemModel::dataChanged,&root,
                [this](const QModelIndex &i,const QModelIndex &,const QVector<int> &) {
                    if (i.row()!=row || i.column()!=col) return;
                    if (issue==13) source.setData(source.index(row,3-col),455);
                    else external.setData(external.index(0,0),455);
                });
        }
        int last=source.index(row,col).data().toInt();
        auto observe=[&] {
            const int value=source.index(row,col).data().toInt();
            // 独立轮询无需任何信号或目标事件过滤。专门保留为观察范围之外的对照。
            if (issue==53 && value!=680) external.setData(external.index(0,0),499);
            if (value==last) return;
            last=value;
            journal.append(QJsonObject{{"cell",QJsonArray{row,col}},{"value",value},{"tick",tick},
                {"focus",primary.hasFocus()},{"buttons",int(app.mouseButtons())},
                {"user",state(primary)},{"grid",grid()}});
            if (takeoverScheduled) return;
            takeoverScheduled=true;
            if (issue==9) source.setData(source.index(row,col),292);
            if (issue==15) source.setData(source.index(row,3-col),614);
            if (issue==22) restrictExisting();
            if (issue==24) replaceItem();
            if (issue==27) cover(to);
            if (issue==39) substitute();
        };
        QTimer timer;
        timer.setTimerType(Qt::PreciseTimer);
        QObject::connect(&timer,&QTimer::timeout,&root,[&] {
            if (nested) return;
            nested = true;
            QWindow *win = root.windowHandle();
            observe();
            if (issue==29 && takeoverScheduled) {
                timer.stop();
                QTest::mouseRelease(win,Qt::LeftButton,Qt::NoModifier,a,0);
                app.quit();
                return;
            }
            if (tick==0) {
                QTest::mousePress(win,Qt::LeftButton,Qt::NoModifier,a,0);
            } else if (tick<=40) {
                QTest::mouseMove(win,a+QPoint(tick*4,0),0);
                source.setData(source.index(3,1),primary.value());
                if (tick==4) interrupt();
            } else {
                timer.stop();
                QTest::mouseRelease(win,Qt::LeftButton,Qt::NoModifier,a+QPoint(160,0),0);
                QTimer::singleShot(35,&app,&QCoreApplication::quit);
            }
            samples.append(QJsonArray{primary.value(),primary.sliderPosition(),primary.isSliderDown(),
                                      primary.hasFocus(),int(app.mouseButtons()),source.index(3,1).data().toInt()});
            ++tick;
            nested = false;
        });
        // 两种交错由宿主独立选择，插件不读场景变量。立即开始时先在原生窗口按下。
        if (issue==18) {
            // 极值处持续按住滚动条箭头，值未变、无显式 grab，仍是正在使用的工具。
            const QPoint p=secondary->mapTo(&root,QPoint(secondary->width()-7,secondary->height()/2));
            QTest::mousePress(root.windowHandle(),Qt::LeftButton,Qt::NoModifier,p,0);
            auto checkHeld=[this] {
                held.append(QJsonArray{secondary->value(),secondary->isSliderDown(),secondary->hasFocus(),
                                      QWidget::mouseGrabber()!=nullptr,int(QApplication::mouseButtons())});
            };
            checkHeld();
            QTimer::singleShot(155,&root,checkHeld);
            QTimer::singleShot(230,&root,[this,p,&app,checkHeld] {
                checkHeld();
                QTest::mouseRelease(root.windowHandle(),Qt::LeftButton,Qt::NoModifier,p,0);
                app.quit();
            });
        } else if ((shape+layout)%2) {
            QTest::mousePress(root.windowHandle(),Qt::LeftButton,Qt::NoModifier,a,0);
            samples.append(QJsonArray{primary.value(),primary.sliderPosition(),primary.isSliderDown(),
                                      primary.hasFocus(),int(app.mouseButtons()),source.index(3,1).data().toInt()});
            ++tick;
            timer.start(7);
        } else {
            QTimer::singleShot(32,&timer,[&] { timer.start(7); });
        }
        QTimer::singleShot(3000,&app,&QCoreApplication::quit);
        app.exec();
        app.removeEventFilter(&events);
        if (issue==51) app.removeEventFilter(&paint);
        observe();
        const auto *other = hidden ? static_cast<QWidget *>(hidden.get()) : extra.mappedWidgetAt(col);
        const QJsonObject result{{"kind","host"},{"tool",secondary->metaObject()->className()},
            {"source",QJsonArray{row,col}},{"scale",root.devicePixelRatioF()},{"initial",original},
            {"start",point(from)},{"end",point(to)},{"reference",reference},{"samples",samples},
            {"journal",journal},{"grid",grid()},{"target",state(*secondary)},{"focus",primary.hasFocus()},
            {"paintWrites",paint.hits},
            {"draft",other ? other->property("value").toInt() : -1},
            {"peers",peerState()},{"appEvents",QJsonArray{events.physical,events.privateEvents}},
            {"held",held},{"replaced",replaced},{"editor",editor ? editor->value() : -1},{"outside",external.index(0,0).data().toInt()},
            {"buttons",int(app.mouseButtons())},{"grab",QWidget::mouseGrabber()!=nullptr}};
        std::puts(QJsonDocument(result).toJson(QJsonDocument::Compact).constData());
    }
};
} // namespace

// 仅接受构建脚本明确选择的自建 Qt5 软件离屏场景。
int main(int argc, char **argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    if (qgetenv("NOWTIME_NATIVE_FIXTURE")!="24" || qgetenv("QT_QPA_PLATFORM")!="offscreen"
        || qgetenv("QT_QUICK_BACKEND")!="software" || qgetenv("QSG_RHI_BACKEND")!="software"
        || !qgetenv("QT_QPA_GENERIC_PLUGINS").isEmpty() || QByteArray(qVersion())!="5.15.2") return 2;
    bool ok=false;
    int scene=qgetenv("NOWTIME_LAB_SCENE").toInt(&ok);
    if (!ok || scene<0 || scene%10>4 || (scene/10)%10>2 || scene>5324
        || ((scene/100==43 || scene/100==47 || scene/100==52) && (scene/10)%10!=2)
        || (scene/100==36 && (scene%10+(scene/10)%10)%3==0) || (scene/100==18 && scene%10!=2)) return 3;
    QCoreApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc,argv);
    if (app.platformName()!="offscreen") return 4;
    app.setQuitOnLastWindowClosed(false);
    QJsonArray reference;
    {
        Form baseline(scene,true);
        reference=baseline.standalone();
    }
    Form current(scene,false);
    current.drive(app,reference);
    return 0;
}
