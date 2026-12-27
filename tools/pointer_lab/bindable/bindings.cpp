// 自有 Qt 离屏测试进程的只读查询。不链接 Qt Quick，不接收可解引用的外部对象。
#include <QtCore/QMetaProperty>
#include <QtCore/QProperty>
#include <QtCore/QThread>
#include <QtGui/QGuiApplication>
#include <QtGui/QWindow>
#include <cstring>

static_assert(QT_VERSION == QT_VERSION_CHECK(6, 12, 1));

namespace {
// 只支持启动时核准的离屏软件进程和同一条应用主线程。
bool allowed() {
    return !std::strcmp(qVersion(), QT_VERSION_STR) && qGuiApp &&
        qGuiApp->thread() == QThread::currentThread() &&
        qGuiApp->platformName() == QStringLiteral("offscreen") &&
        qgetenv("QT_QPA_PLATFORM") == "offscreen" && qgetenv("QT_QUICK_BACKEND") == "software" &&
        qgetenv("QSG_RHI_BACKEND") == "software" && qgetenv("QML_DISABLE_DISK_CACHE") == "1";
}

// 只问当前可见的属性绑定。不取走绑定，不写入值，也不触发试探性位移。
int binding(QObject *node, const char *axis) {
    const auto *meta = node->metaObject();
    const int index = meta->indexOfProperty(axis);
    if (index < 0)
        return -1;
    const auto property = meta->property(index);
    if (!property.isValid() || !property.isBindable() || property.metaType() != QMetaType::fromType<qreal>())
        return -1;
    const auto handle = property.bindable(node);
    if (!handle.isValid() || !handle.isBindable())
        return -1;
    return handle.hasBinding() ? 1 : 0;
}
}

// identity 只用于和框架自己找到的对象比较。负数表示未知，低两位分别报告 x 和 y。
extern "C" __declspec(dllexport) int lab_position_bindings(quintptr identity) noexcept {
    if (!identity || !allowed())
        return -1;
    auto *window = QGuiApplication::focusWindow();
    if (!window || !window->isVisible() || !window->inherits("QQuickWindow"))
        return -1;
    for (auto *other : QGuiApplication::allWindows())
        if (other != window && other->isVisible())
            return -1;
    for (auto *node : window->findChildren<QObject *>()) {
        if (quintptr(node) != identity || !node->inherits("QQuickItem") ||
            node->thread() != window->thread() || node->signalsBlocked())
            continue;
        const int x = binding(node, "x");
        const int y = binding(node, "y");
        return (x < 0 || y < 0) ? -1 : x + 2 * y;
    }
    return -1;
}
