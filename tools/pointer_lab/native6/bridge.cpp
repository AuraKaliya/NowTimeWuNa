// 仅由自有离屏实验进程加载。通过 Qt 类型取得所属场景，拒绝外部对象地址。
#include "../qt_scope.h"
#include <QtCore/QThread>
#include <QtWidgets/QApplication>
#include <QtWidgets/QGraphicsView>
#include <array>
#include <cstring>

static_assert(QT_VERSION == QT_VERSION_CHECK(6, 12, 1));
#define LAB extern "C" __declspec(dllexport)

namespace {
using Operation = int (__cdecl *)();
struct Context {
    QPointer<QGraphicsScene> scene;
    std::array<Anchors, 2> states;
    int active = 0;
    bool suspended = false;
};
Context *current = nullptr;

// 限定到本进程自己的 GUI 线程和离屏平台。测试进程由独立启动器创建。
bool valid() {
    return qApp && qApp->thread() == QThread::currentThread() &&
        qApp->platformName() == QStringLiteral("offscreen") &&
        !std::strcmp(qVersion(), QT_VERSION_STR);
}
}

// 从已注册视图取得唯一场景，调用端只提供身份值作相等性检查，不将传入数字解引用。
LAB int lab_start(quintptr identity) {
    if (!valid() || current)
        return 0;
    QGraphicsScene *scene = nullptr;
    for (auto *w : qApp->topLevelWidgets()) {
        auto *view = qobject_cast<QGraphicsView *>(w);
        if (!view || !view->isVisible() || !view->scene())
            continue;
        if (scene && scene != view->scene())
            return 0;
        scene = view->scene();
    }
    if (!scene || quintptr(scene) != identity || !sceneAnchors(*scene).isEmpty())
        return 0;
    current = new Context;
    current->scene = scene;
    return 1;
}

// 只在调用同步派发函数时换入该来源的工具状态。回调结束时即使失败也恢复原表。
LAB int lab_call(int source, Operation call) {
    if (!valid() || !current || !current->scene || !call || source < 0 || source > 2)
        return 0;
    auto &ctx = *current;
    if (!source) {
        // 由应用原入口重入的主流只使用自己的状态，不能操作虚拟端的按下基准。
        if (!ctx.active || ctx.suspended)
            return call();
        ctx.suspended = true;
        int result;
        {
            LocalAnchors restore(*ctx.scene, ctx.states[ctx.active - 1]);
            result = call();
        }
        ctx.suspended = false;
        return ctx.scene ? result : 0;
    }
    if (ctx.active)
        return 0;
    ctx.active = source;
    int result;
    {
        LocalAnchors scoped(*ctx.scene, ctx.states[source - 1]);
        result = call();
    }
    ctx.active = 0;
    return ctx.scene ? result : 0;
}

// 独立读回原生表及实验槽。只提供计数，不向外传递对象或图像。
LAB int lab_count(int source) {
    if (!valid() || !current || !current->scene || current->active || source < 0 || source > 2)
        return -1;
    return int((source ? current->states[source - 1] : sceneAnchors(*current->scene)).size());
}

// 取消只清理本受控设备的状态，不修改主端的抓取或已生效的业务结果。
LAB int lab_cancel(int source) {
    if (!valid() || !current || current->active || source < 1 || source > 2)
        return 0;
    current->states[source - 1].clear();
    return 1;
}

// 不能提前销毁仍在派发中的上下文。图元的生命期由自有测试宿主管理。
LAB int lab_finish() {
    if (!valid() || !current || current->active)
        return 0;
    delete current;
    current = nullptr;
    return 1;
}
