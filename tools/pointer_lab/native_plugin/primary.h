#pragma once

#include <QApplication>
#include <QMouseEvent>
#include <QPointer>
#include <QThread>
#include <QWidget>
#include <QWindow>

namespace discovery {
enum class PrimaryState { Idle, Other, Target, Unknown };

// Qt 按住箭头或页槽时，拖柄标志和显式抓取都可能为空。用窗口和控件的两次原始投递
// 确认隐式持有者。只保留当前按压的证据，不记录移动历史，不接管任何输入。
class PrimaryPress final : public QObject {
    QPointer<QWindow> window;
    QPointer<QWidget> owner;
    Qt::MouseButton button = Qt::NoButton;
    QPoint global;
    ulong stamp = 0;
    bool pending = false;
    bool ambiguous = false;

    // 未显示的工具使用非自发事件，不能登记或释放用户的原生按压。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        const auto kind = event->type();
        if (owner && receiver == owner && (kind == QEvent::Hide || kind == QEvent::ParentChange
                || kind == QEvent::EnabledChange || kind == QEvent::WindowDeactivate))
            ambiguous = true;
        if (!event->spontaneous() || (kind != QEvent::MouseButtonPress
            && kind != QEvent::MouseButtonDblClick && kind != QEvent::MouseButtonRelease)) return false;

        const auto *mouse = static_cast<QMouseEvent *>(event);
        if (auto *w = dynamic_cast<QWindow *>(receiver)) {
            if (kind == QEvent::MouseButtonRelease) {
                // 保留多键歧义，直到最后一个按钮真实释放。
                owner.clear();
                window.clear();
                button = Qt::NoButton;
                pending = false;
                ambiguous = mouse->buttons() != Qt::NoButton;
            } else {
                ambiguous = button != Qt::NoButton || mouse->buttons() != mouse->button();
                owner.clear();
                window = w;
                button = mouse->button();
                stamp = mouse->timestamp();
                global = mouse->globalPos();
                pending = true;
            }
        } else if (pending && kind != QEvent::MouseButtonRelease) {
            auto *widget = dynamic_cast<QWidget *>(receiver);
            if (widget && window && widget->window()->windowHandle() == window
                && mouse->button() == button && mouse->timestamp() == stamp && mouse->globalPos() == global) {
                pending = false;
                owner = widget;
            }
        }
        return false;
    }

public:
    explicit PrimaryPress(QObject *lifetime) : QObject(lifetime) {}

    // 丢失持有者或只收到一层事件时，不能依靠焦点或当前位置推测这次手势属于谁。
    PrimaryState state(const QWidget *target) const {
        const auto held = QApplication::mouseButtons();
        auto *grab = QWidget::mouseGrabber();
        if (!target || ambiguous || pending || held != button) return PrimaryState::Unknown;
        if (held != Qt::NoButton && (!window || !owner || owner->window()->windowHandle() != window
                || (grab && grab != owner))) return PrimaryState::Unknown;
        const auto *active = held != Qt::NoButton ? owner.data() : grab;
        if (!active) return PrimaryState::Idle;
        if (active == target || active->isAncestorOf(target) || target->isAncestorOf(active))
            return PrimaryState::Target;
        return active->window() == target->window() ? PrimaryState::Other : PrimaryState::Unknown;
    }
};

inline QPointer<PrimaryPress> activePress;

// 在正式离屏宿主创建窗口前安装。任何不明确的环境都不提供许可。
inline bool observePrimary(QObject *lifetime) {
    auto *app = QCoreApplication::instance();
    if (!lifetime || !app || activePress || app->thread() != QThread::currentThread()
        || lifetime->thread() != app->thread() || QGuiApplication::platformName() != "offscreen"
        || qgetenv("QT_QPA_PLATFORM") != "offscreen" || qgetenv("NOWTIME_NATIVE_FIXTURE") != "24"
        || qgetenv("NOWTIME_NATIVE_PHASE") != "generic" || QByteArray(qVersion()) != "5.15.2"
        || qgetenv("QSG_RHI_BACKEND") != "software" || qgetenv("QT_QUICK_BACKEND") != "software") return false;
    activePress = new PrimaryPress(lifetime);
    app->installEventFilter(activePress);
    return true;
}

// 仅用于第二路的冲突核实。空闲和已确认的同窗其他对象允许继续，权限仍由调用方复查。
inline bool primaryPermits(const QWidget *target) {
    if (!activePress || activePress->thread() != QThread::currentThread()) return false;
    const auto state = activePress->state(target);
    return state == PrimaryState::Idle || state == PrimaryState::Other;
}
} // namespace discovery
