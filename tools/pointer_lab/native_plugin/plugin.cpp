#include "discovery.h"
#include "primary.h"

#include <QApplication>
#include <QFileInfo>
#include <QGenericPlugin>
#include <QRegularExpression>
#include <QThread>
#include <QTimer>

extern "C" bool attachDiscovery();
extern "C" const discovery::Snapshot *readDiscovery(int, int, int);

namespace discovery {
void observeStructure(QObject *);
void onReady(QObject *lifetime, Read read, const QString &spec);
}

namespace {
// 只接入本次构建的自有离屏程序。模式和参数是启动者指定的实验范围，不能由画布提供。
bool permitted(const QString &spec) {
    if (qgetenv("NOWTIME_NATIVE_FIXTURE") != "24" || qgetenv("NOWTIME_NATIVE_PHASE") != "generic"
        || qgetenv("QT_QPA_PLATFORM") != "offscreen" || QGuiApplication::platformName() != "offscreen"
        || !QCoreApplication::instance() || QThread::currentThread() != QCoreApplication::instance()->thread())
        return false;
    const auto file = QFileInfo(QCoreApplication::applicationFilePath()).fileName();
#ifdef NOWTIME_GESTURE
    if ((file!="gesture_host5.exe" && file!="portable_host5.exe") || spec.size()>300) return false;
    // 同一份插件接受完整数值授权，组内每笔均为七字段。启动参数不包含任何完成判据。
    static const QRegularExpression syntax(QStringLiteral(
        "\\A(?:drag(?:-(?:0|[1-9][0-9]{0,5})){7}|series(?:(?:-(?:0|[1-9][0-9]{0,5})){7}){2,6})\\z"));
    return syntax.match(spec).hasMatch();
#else
    return file == "discovery_host5.exe" && spec == "inspect";
#endif
}
} // namespace

class NativeLabPlugin final : public QGenericPlugin {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "keys.json")
public:
    // Qt 持有返回对象并在退出时释放。立即登记关系观察器，只让自己的计时器等待窗口就绪。
    QObject *create(const QString &name, const QString &spec) override {
        if (name != "nowtime-lab" || !permitted(spec) || !attachDiscovery()) return nullptr;
        auto *timer = new QTimer;
        if (!discovery::observePrimary(timer)) {
            delete timer;
            return nullptr;
        }
#ifdef NOWTIME_GESTURE
        discovery::observeStructure(timer);
#endif
        QObject::connect(timer, &QTimer::timeout, timer, [timer, spec, left = 150]() mutable {
            if (!--left) {
                timer->stop();
                return;
            }
            // 排除构造和同步 processEvents 阶段，避免在宿主尚未构建完表单时进入业务操作。
            if (QThread::currentThread()->loopLevel() != 1) return;
#ifdef NOWTIME_GESTURE
            // 手势由处理器在同一轮按授权点定位，等待窗口时不重复枚举全应用。
            auto *root=QApplication::activeWindow();
            if (!root || !root->isVisible() || QGuiApplication::allWindows().size()!=1
                || root->windowHandle()!=QApplication::focusWindow()) return;
#else
            if (!readDiscovery(discovery::All, 0, 0)) return;
#endif
            timer->stop();
            // 同一轮事件内重新核实并绑定对象，不保留跨事件循环的裸定位结果。
            discovery::onReady(timer, &readDiscovery, spec);
        });
        timer->start(5);
        return timer;
    }
};

#include "plugin.moc"
