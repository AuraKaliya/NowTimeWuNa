// Qt 6.12.1 专用离屏测试。只面向本进程唯一窗口，固定两点，不调用系统输入接口。
#include <QtCore/QPointer>
#include <QtCore/QScopedValueRollback>
#include <QtCore/QThread>
#include <QtGui/QGuiApplication>
#include <QtGui/QWindow>
#include <QtGui/qtestsupport_gui.h>
#include <array>
#include <cstring>

static_assert(QT_VERSION == QT_VERSION_CHECK(6, 12, 1));
#define LAB extern "C" __declspec(dllexport)

namespace {
struct Slot {
    bool pressed = false;
    QPoint point;
};
struct Sample {
    int id;
    int phase;
    int x;
    int y;
};
std::array<Slot, 2> previous;
QPointer<QPointingDevice> device;
QPointer<QWindow> owner;
bool sending = false;

// 版本、软件后端和测试平台在每一帧都须一致。
bool allowed() {
    return !std::strcmp(qVersion(), QT_VERSION_STR) && qGuiApp &&
        qGuiApp->thread() == QThread::currentThread() && !sending &&
        qGuiApp->platformName() == QStringLiteral("offscreen") &&
        qgetenv("QT_QPA_PLATFORM") == "offscreen" && qgetenv("QT_QUICK_BACKEND") == "software" &&
        qgetenv("QSG_RHI_BACKEND") == "software" && qgetenv("QML_DISABLE_DISK_CACHE") == "1" &&
        qgetenv("QML_NO_TOUCH_COMPRESSION") == "1";
}
}

// 只能在还没有窗口的专用进程内创建一次测试设备。生命周期归本次 QGuiApplication。
LAB int lab_open_touch() {
    if (!allowed() || device || !QGuiApplication::allWindows().isEmpty())
        return 0;
    device = QTest::createTouchDevice();
    if (device && !device->parent())
        device->setParent(qGuiApp);
    return device ? 1 : 0;
}

// 窗口由 Qt 取得，数字只用于相等性检查。调用方只能交付一个或两个完整样本。
LAB int lab_touch_frame(quintptr identity, int count,
                        int id1, int state1, int x1, int y1, int id2, int state2, int x2, int y2) {
    if (!allowed() || !device || count < 1 || count > 2)
        return -1;
    auto *w = QGuiApplication::focusWindow();
    if (!w || quintptr(w) != identity || !w->isVisible() || !w->inherits("QQuickWindow") ||
        QGuiApplication::allWindows().size() != 1 || w->thread() != QThread::currentThread() ||
        ((previous[0].pressed || previous[1].pressed) && owner != w))
        return -1;

    QScopedValueRollback<bool> guard(sending, true);
    const Sample samples[] = {{id1, state1, x1, y1}, {id2, state2, x2, y2}};
    const QEventPoint::State states[] = {QEventPoint::State::Pressed, QEventPoint::State::Updated,
                                         QEventPoint::State::Stationary, QEventPoint::State::Released};
    QList<QEventPoint> points;
    bool seen[2] = {};
    auto next = previous;
    for (int i = 0; i < count; ++i) {
        const auto &s = samples[i];
        if (s.id < 1 || s.id > 2 || s.phase < 0 || s.phase > 3 || seen[s.id-1] ||
            s.x < 0 || s.x >= w->width() || s.y < 0 || s.y >= w->height())
            return -1;
        const QPoint local(s.x, s.y);
        const auto &old = previous[s.id-1];
        if ((s.phase == 0) == old.pressed || (s.phase == 2 && old.point != local))
            return -1;
        seen[s.id-1] = true;
        points.append(QEventPoint(s.id, states[s.phase], local, w->mapToGlobal(QPointF(local))));
        next[s.id-1] = {s.phase != 3, local};
    }
    for (int i = 0; i < 2; ++i)
        if (previous[i].pressed && !seen[i])
            return -1;
    owner = w;
    // Qt 测试入口即使返回假也不能自动补发。由独立观察器检查实际收件和作品结果。
    const bool accepted = qt_handleTouchEventv2(w, device.data(), points);
    previous = next;
    return accepted ? 1 : 0;
}
