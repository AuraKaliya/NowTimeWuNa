// 只用于 Qt 5.15.2 的自有离屏程序。图元、场景和应用均在本进程内创建。
#include <QtWidgets/QApplication>
#include <QtWidgets/QGraphicsSceneMouseEvent>
#include <QtWidgets/QGraphicsView>
#include <QtWidgets/QGraphicsItem>
#include <QtWidgets/private/qgraphicsscene_p.h>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QCryptographicHash>
#include <QtCore/QFile>
#include <QtCore/QFileInfo>
#include <QtCore/qt_windows.h>
#include <QtGui/QMouseEvent>
#include <QtGui/QPainter>
#include <array>
#include <cstdio>
#include <functional>
#include <memory>
#include "qt5_identity.h"

static_assert(QT_VERSION == QT_VERSION_CHECK(5, 15, 2), "Requires the matching MSVC Qt 5.15.2 SDK");

#include "../qt_scope.h"

namespace {
// 校验实际映射的库均来自编译时指定的 SDK。校验失败不创建场景或接触任何私有字段。
bool matchingSdk() {
    const QString bin = QString::fromUtf8(QByteArray::fromHex(PROBE_QT_BIN_HEX));
    const struct Library { const wchar_t *name; const char *sha; } libraries[] = {
        {L"Qt5Core.dll", PROBE_QT_CORE}, {L"Qt5Gui.dll", PROBE_QT_GUI}, {L"Qt5Widgets.dll", PROBE_QT_WIDGETS}
    };
    for (const auto &lib : libraries) {
        const HMODULE handle = GetModuleHandleW(lib.name);
        std::array<wchar_t, 32768> path;
        if (!handle) return false;
        const auto n = GetModuleFileNameW(handle, path.data(), DWORD(path.size()));
        if (!n || n >= path.size()) return false;
        QFileInfo file(QString::fromWCharArray(path.data(), int(n)));
        QFileInfo expected(bin + "/" + QString::fromWCharArray(lib.name));
        if (!file.isFile() || !expected.isFile() ||
                file.canonicalFilePath().compare(expected.canonicalFilePath(), Qt::CaseInsensitive) != 0)
            return false;
        QFile input(file.filePath());
        QCryptographicHash sha(QCryptographicHash::Sha256);
        if (!input.open(QIODevice::ReadOnly) || !sha.addData(&input) || sha.result().toHex() != lib.sha)
            return false;
    }
    return true;
}

enum Phase { Down, Move, Up };
const QEvent::Type ordinary[]{QEvent::MouseButtonPress, QEvent::MouseMove, QEvent::MouseButtonRelease};
const QEvent::Type directed[]{QEvent::GraphicsSceneMousePress, QEvent::GraphicsSceneMouseMove,
                              QEvent::GraphicsSceneMouseRelease};

// 虚拟手势只在按下时命中。随后沿用原控件、真实坐标和按下锚点，不设置物体位置。
struct VirtualDrag : QObject {
    QGraphicsScene &scene;
    const bool rejectSharedSelection;
    bool frozen = false;
    bool dispatching = false;
    QGraphicsItem *held = nullptr;
    QPointF anchorItem, anchorScene, previousScene;
    QPoint anchorScreen, previousScreen;
    Anchors local;

    // 在 RAII 交换期间 local 临时保存主端表。必须等表归还后才能清空虚拟端。
    bool revoke() {
        frozen = true;
        held = nullptr;
        if (!dispatching) local.clear();
        return false;
    }

    // 夹具中的图元由同一线程持有且寿命覆盖手势。仅负对照允许绕过选择保护。
    explicit VirtualDrag(QGraphicsScene &owner, bool guard = true)
        : scene(owner), rejectSharedSelection(guard) {
        connect(&scene, &QGraphicsScene::selectionChanged, this, [this] {
            if (rejectSharedSelection && held)
                revoke();
        });
    }

    // 选区共享时，Qt 移动一个不可选图元也可能带动无关的选中项。
    // 一旦发生争用，整次手势失效。不能在用户选回原状态后继续投递。
    bool deliver(QGraphicsView &view, const QMouseEvent &source, Phase phase, bool isolate,
                 QGraphicsItem *member = nullptr, bool moveOnly = false) {
        if (frozen || dispatching || view.scene() != &scene)
            return revoke();
        const auto p = view.mapToScene(source.pos());
        const auto screen = source.globalPos();
        // 已命中虚拟选区时，由工具对显式成员分发同一手势，不偏移输入坐标。
        auto *target = phase == Down ? (member ? member : view.itemAt(source.pos())) : held;
        if ((phase == Down && (held || !local.empty())) || !target || target->scene() != &scene ||
            !target->isEnabled() || !target->isVisible() || target->parentItem() ||
            !(target->flags() & QGraphicsItem::ItemIsMovable) || scene.mouseGrabberItem() == target ||
            (rejectSharedSelection && (target->flags() & QGraphicsItem::ItemIsSelectable ||
                                       !scene.selectedItems().isEmpty())))
            return revoke();
        if (phase == Down) {
            held = target;
            anchorItem = target->mapFromScene(p);
            anchorScene = previousScene = p;
            anchorScreen = previousScreen = screen;
        }
        // 混合对照由工具自己管理按下和结束，只有移动交给 Qt 图元。
        if (moveOnly && phase != Move) {
            if (phase == Up) { held = nullptr; local.clear(); }
            return true;
        }
        QGraphicsSceneMouseEvent event(directed[phase]);
        event.setWidget(view.viewport());
        event.setButton(source.button());
        event.setButtons(source.buttons());
        event.setModifiers(source.modifiers());
        event.setScenePos(p);
        event.setPos(held->mapFromScene(p));
        event.setScreenPos(screen);
        event.setButtonDownPos(Qt::LeftButton, anchorItem);
        event.setButtonDownScenePos(Qt::LeftButton, anchorScene);
        event.setButtonDownScreenPos(Qt::LeftButton, anchorScreen);
        event.setLastPos(held->mapFromScene(previousScene));
        event.setLastScenePos(previousScene);
        event.setLastScreenPos(previousScreen);
        dispatching = true;
        if (isolate) {
            LocalAnchors swap(scene, local);
            scene.sendEvent(held, &event);
        } else {
            scene.sendEvent(held, &event);
        }
        dispatching = false;
        if (frozen) return revoke();
        previousScene = p;
        previousScreen = screen;
        if (phase == Up)
            held = nullptr;
        return true;
    }
};

// 旁观者只记录到达图元的事件，不改变默认分发或图元的移动算法。
struct Witness : QGraphicsRectItem {
    QGraphicsItem *receiver = nullptr;
    QPointF scenePos, press;
    QEvent::Type phase = QEvent::None;
    Qt::MouseButton button = Qt::NoButton;
    Qt::MouseButtons buttons;
    Qt::KeyboardModifiers modifiers;
    int count = 0;
    bool sceneEventFilter(QGraphicsItem *item, QEvent *event) override {
        if (event->type() == directed[Down] || event->type() == directed[Move] || event->type() == directed[Up]) {
            auto *mouse = static_cast<QGraphicsSceneMouseEvent *>(event);
            ++count;
            phase = mouse->type();
            receiver = item;
            scenePos = mouse->scenePos();
            press = mouse->buttonDownScenePos(Qt::LeftButton);
            button = mouse->button();
            buttons = mouse->buttons();
            modifiers = mouse->modifiers();
        }
        return false;
    }
};

// 读取场景自身的渲染结果。两块形状在本组测试中始终分离。
bool rendered(QGraphicsScene &scene, const std::array<QPointF, 2> &positions) {
    QImage frame(360, 210, QImage::Format_RGB32);
    frame.fill(Qt::white);
    QPainter painter(&frame);
    scene.render(&painter);
    painter.end();
    return frame.pixelColor((positions[0] + QPointF(30, 30)).toPoint()) == QColor(Qt::red)
        && frame.pixelColor((positions[1] + QPointF(30, 30)).toPoint()) == QColor(Qt::blue);
}

// 单次实验的通过条件由实际接收者、两套捕获、两张起点表、坐标和渲染共同决定。
struct Result {
    bool events = true, grabs = true, geometry = true, pixels = true, anchors = true, cleared = false;
    QJsonArray trace;
    bool ok() const { return events && grabs && geometry && pixels && anchors && cleared; }
};
struct Step { int actor; Phase phase; int distance; };

// 对照原实验的九步轨迹，交换主次与释放顺序。两种原生图形的事件不使用自定义移动处理。
Result trial(bool isolate, int views, int first, int release, int shape, int solo) {
    QGraphicsScene scene(0, 0, 360, 210);
    QGraphicsView primary(&scene);
    std::unique_ptr<QGraphicsView> second;
    auto *witness = new Witness;
    scene.addItem(witness);
    const std::array<QPointF, 2> origins{QPointF(50, 70), QPointF(230, 70)};
    const QPointF steps[]{QPointF(20, 0), QPointF(0, 20)};
    const QPointF offset(20, 20);
    QGraphicsItem *items[2];
    for (int i = 0; i != 2; ++i) {
        auto brush = QBrush(i ? Qt::blue : Qt::red);
        if (shape & (1 << i))
            items[i] = scene.addEllipse(0, 0, 60, 60, Qt::NoPen, brush);
        else
            items[i] = scene.addRect(0, 0, 60, 60, Qt::NoPen, brush);
        items[i]->setPos(origins[i]);  // 仅布置初始场景。
        items[i]->setFlag(QGraphicsItem::ItemIsMovable);
        items[i]->installSceneEventFilter(witness);
    }
    primary.resize(400, 250);
    primary.show();
    if (views == 2) {
        second.reset(new QGraphicsView(&scene));
        second->resize(400, 250);
        second->scale(1.5, 1.5);
        second->show();
    }
    QApplication::processEvents();
    VirtualDrag drag(scene);
    Result result;
    auto expected = origins;
    bool held[2]{}, moved[2]{};
    int other = 1 - first;
    int last = 1 - release;
    const Step actions[] = {
        {first, Down, 0}, {first, Move, 1}, {other, Down, 0}, {other, Move, 1},
        {first, Move, 2}, {other, Move, 2}, {release, Up, 2}, {last, Move, 3}, {last, Up, 3}
    };
    for (auto step : actions) {
        const int i = step.actor;
        if (solo >= 0 && solo != i)
            continue;
        QGraphicsView &view = i && second ? *second : primary;
        const QPointF scenePoint = origins[i] + steps[i] * step.distance + offset;
        const QPoint point = view.mapFromScene(scenePoint);
        const QPoint screen = view.viewport()->mapToGlobal(point);
        const auto button = step.phase == Move ? Qt::NoButton : Qt::LeftButton;
        const auto buttons = step.phase == Up ? Qt::NoButton : Qt::LeftButton;
        const auto mods = i ? Qt::AltModifier : Qt::ShiftModifier;
        QMouseEvent event(ordinary[step.phase], point, screen, button, buttons, mods);
        witness->count = 0;
        if (i == 0)
            QApplication::sendEvent(view.viewport(), &event);
        else if (!drag.deliver(view, event, step.phase, isolate))
            result.events = false;
        QApplication::processEvents();
        expected[i] = scenePoint - offset;
        held[i] = step.phase != Up;
        moved[i] = step.phase == Move;
        result.events &= witness->count == 1 && witness->receiver == items[i]
            && witness->phase == directed[step.phase] && witness->modifiers == mods
            && witness->button == button && witness->buttons == buttons
            && witness->scenePos == scenePoint && witness->press == origins[i] + offset;
        result.grabs &= scene.mouseGrabberItem() == (held[0] ? items[0] : nullptr)
                     && drag.held == (held[1] ? items[1] : nullptr);
        result.geometry &= items[0]->pos() == expected[0] && items[1]->pos() == expected[1];
        result.pixels &= rendered(scene, expected);
        auto &main = sceneAnchors(scene);
        if (isolate) {
            for (int lane = 0; lane < 2; ++lane) {
                const auto &table = lane ? drag.local : main;
                result.anchors &= table.size() == (moved[lane] ? 1 : 0)
                    && (!moved[lane] || (table.contains(items[lane]) && table[items[lane]] == origins[lane]));
            }
        }
        auto xy = [](QPointF p) { return QJsonArray{p.x(), p.y()}; };
        result.trace.append(QJsonObject{{"actor", i}, {"phase", int(step.phase)},
            {"expected", QJsonArray{xy(expected[0]), xy(expected[1])}},
            {"actual", QJsonArray{xy(items[0]->pos()), xy(items[1]->pos())}},
            {"primary_map", main.size()}, {"virtual_map", drag.local.size()}});
    }
    result.cleared = !drag.held && !scene.mouseGrabberItem() && drag.local.empty() && sceneAnchors(scene).empty();
    for (auto *item : items)
        item->removeSceneEventFilter(witness);
    return result;
}

// 单独实测第三个对象出现在原选区中的影响。虚拟目标从未加入选区。
QJsonObject selectionProbe(bool guard, bool during) {
    QGraphicsScene scene(0, 0, 360, 210);
    QGraphicsView view(&scene);
    auto *target = scene.addRect(0, 0, 60, 60);
    auto *other = scene.addEllipse(0, 0, 60, 60);
    target->setFlag(QGraphicsItem::ItemIsMovable);
    other->setFlags(QGraphicsItem::ItemIsSelectable | QGraphicsItem::ItemIsMovable);
    target->setPos(50, 70);
    other->setPos(230, 70);
    const auto start = target->pos();
    const auto untouched = other->pos();
    view.resize(400, 250);
    view.show();
    QApplication::processEvents();
    VirtualDrag drag(scene, guard);
    auto send = [&](Phase phase, int dx) {
        auto p = view.mapFromScene(start + QPointF(20 + dx, 20));
        QMouseEvent e(ordinary[phase], p, view.viewport()->mapToGlobal(p),
                      phase == Move ? Qt::NoButton : Qt::LeftButton,
                      phase == Up ? Qt::NoButton : Qt::LeftButton, Qt::NoModifier);
        return drag.deliver(view, e, phase, true);
    };
    if (!during) other->setSelected(true);
    const bool down = send(Down, 0);
    if (during) {
        other->setSelected(true);
        other->setSelected(false);
    }
    const bool move = send(Move, 20);
    const bool up = send(Up, 20);
    const bool intact = other->pos() == untouched;
    const bool selection = other->isSelected() == !during &&
        scene.selectedItems().size() == int(!during) && !target->isSelected();
    const bool cleared = !drag.held && drag.local.empty() && sceneAnchors(scene).empty();
    const bool correct = selection && cleared && (guard
        ? (drag.frozen && down == during && !move && !up && intact && target->pos() == start)
        : (down && move && up && !intact && target->pos() == start + QPointF(20, 0)));
    return QJsonObject{{"guard", guard}, {"change_during", during}, {"frozen", drag.frozen}, {"cleared", cleared},
                       {"selection_preserved", selection}, {"target_dx", target->x() - start.x()},
                       {"other_dx", other->x() - untouched.x()}, {"expected_observed", correct}};
}

// 两端都已经开始拖动时改变选区。即使选区恢复，旧轨迹也不能碰到主端的捕获和拖动起点。
QJsonObject lateSelection() {
    QGraphicsScene scene(0, 0, 360, 210);
    QGraphicsView view(&scene);
    auto *user = scene.addRect(0, 0, 60, 60);
    auto *target = scene.addRect(0, 0, 60, 60);
    auto *other = scene.addEllipse(0, 0, 30, 30);
    user->setFlag(QGraphicsItem::ItemIsMovable);
    target->setFlag(QGraphicsItem::ItemIsMovable);
    other->setFlags(QGraphicsItem::ItemIsSelectable | QGraphicsItem::ItemIsMovable);
    user->setPos(50, 70);
    target->setPos(230, 70);
    other->setPos(160, 10);
    const QPointF primary = user->pos(), secondary = target->pos(), untouched = other->pos();
    view.resize(400, 250);
    view.show();
    QApplication::processEvents();
    VirtualDrag drag(scene);
    auto send = [&](bool isUser, Phase phase, int dx) {
        auto p = view.mapFromScene((isUser ? primary : secondary) + QPointF(20 + dx, 20));
        QMouseEvent e(ordinary[phase], p, view.viewport()->mapToGlobal(p),
                      phase == Move ? Qt::NoButton : Qt::LeftButton,
                      phase == Up ? Qt::NoButton : Qt::LeftButton, Qt::NoModifier);
        if (isUser) return QApplication::sendEvent(view.viewport(), &e);
        return drag.deliver(view, e, phase, true);
    };
    auto original = [&] {
        const auto &table = sceneAnchors(scene);
        return scene.mouseGrabberItem() == user && table.size() == 1 &&
               table.contains(user) && table.value(user) == primary;
    };
    send(true, Down, 0);
    send(true, Move, 20);
    const bool primed = send(false, Down, 0) && send(false, Move, 20) && drag.held == target &&
        drag.local.size() == 1 && drag.local.value(target) == secondary && original();
    const auto stop = secondary + QPointF(20, 0);
    other->setSelected(true);
    const bool revoked = drag.frozen && !drag.held && drag.local.empty() && original();
    other->setSelected(false);
    const bool stale = !send(false, Move, 40) && !send(false, Up, 40) && original()
                       && user->pos() == primary + QPointF(20, 0) && target->pos() == stop;
    send(true, Move, 40);
    const bool resumed = original() && user->pos() == primary + QPointF(40, 0);
    send(true, Up, 40);
    const bool cleared = !scene.mouseGrabberItem() && sceneAnchors(scene).empty() &&
        !drag.held && drag.local.empty() && user->pos() == primary + QPointF(40, 0) &&
        target->pos() == stop && other->pos() == untouched && scene.selectedItems().empty();
    return QJsonObject{{"primed", primed}, {"revoked", revoked}, {"stale_rejected", stale},
                       {"primary_continued", resumed}, {"cleared", cleared}};
}

#include "selection.h"

// 单路对照必须有效。双路负对照必须出现位置错误，不能将投递正确当成拖动成功。
QJsonObject probe() {
    QJsonArray sets;
    bool valid = true;
    for (bool isolate : {false, true}) {
        int solo = 0, dual = 0, events = 0, grabs = 0, geometry = 0, pixels = 0, tables = 0, released = 0;
        QJsonArray example;
        for (int shape = 0; shape != 4; ++shape) {
            for (int views : {1, 2}) {
                for (int actor : {0, 1})
                    solo += trial(isolate, views, 0, 0, shape, actor).ok();
                for (int first : {0, 1}) {
                    for (int release : {0, 1}) {
                        auto result = trial(isolate, views, first, release, shape, -1);
                        if (example.empty()) example = result.trace;
                        dual += result.ok();
                        events += result.events;
                        grabs += result.grabs;
                        geometry += result.geometry;
                        pixels += result.pixels;
                        tables += result.anchors;
                        released += result.cleared;
                    }
                }
            }
        }
        valid &= solo == 16 && events == 32 && grabs == 32 && released == 32 &&
                 (isolate ? dual == 32 : geometry == 0);
        sets.append(QJsonObject{{"isolate", isolate}, {"solo_passed", solo}, {"solo_total", 16},
                  {"dual_passed", dual}, {"dual_total", 32}, {"delivery", events}, {"grabs", grabs},
                  {"geometry", geometry}, {"pixels", pixels}, {"released", released},
                  {"tables", isolate ? QJsonValue(tables) : QJsonValue(QJsonValue::Null)}, {"example", example}});
    }
    QJsonArray selection{selectionProbe(false, false), selectionProbe(true, false), selectionProbe(true, true)};
    for (const auto &item : selection)
        valid &= item.toObject().value("expected_observed").toBool();
    auto late = lateSelection();
    for (auto field = late.constBegin(); field != late.constEnd(); ++field)
        valid &= field.value().toBool();
    const auto independent = selectionCases(valid);
    return QJsonObject{{"qt", qVersion()}, {"platform", QApplication::platformName()},
                       {"scale", qApp->devicePixelRatio()}, {"selection", selection},
                       {"late_selection", late}, {"independent_selection", independent}, {"sdk_verified", true},
                       {"groups", sets}, {"verified", valid}};
}
} // namespace

// 不接受其它平台插件或外部命令行。构造 QApplication 前先核对运行条件。
int main(int argc, char **argv) {
    if (argc != 1 || qgetenv("QT_QPA_PLATFORM") != "offscreen" ||
        qgetenv("QT_OPENGL") != "software" || QByteArray(qVersion()) != QT_VERSION_STR ||
        !matchingSdk())
        return 2;
    QCoreApplication::setAttribute(Qt::AA_UseSoftwareOpenGL);
    QApplication app(argc, argv);
    if (app.platformName() != QStringLiteral("offscreen")) return 2;
    app.setQuitOnLastWindowClosed(false);
    auto report = probe();
    puts(QJsonDocument(report).toJson(QJsonDocument::Compact).constData());
    return report.value("verified").toBool() ? 0 : 1;
}
