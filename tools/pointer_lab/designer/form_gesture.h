// 仅供显式启用的 Designer 离屏插件使用。根据宿主局部位置绑定表单与受管控件。
#pragma once
#include "../qt_plugin/viewport_gesture.h"
#include "form_edit.h"
#include <QMoveEvent>
#include <QKeyEvent>
#include <QXmlStreamReader>
#include <QXmlStreamWriter>
#include <QCryptographicHash>
#include <memory>

class FormGesture final : public ViewportGesture {
    using Form = QDesignerFormWindowInterface;
    QPointer<QWidget> root, container, target;
    QPointer<Form> form;
    QPoint down, end, origin;
    const quint64 &epoch;
    const quint64 request;
    std::unique_ptr<FormEdit> edit;
    int saved = -1;
    bool revoked = false;

    QPointer<QWidget> primary;
    QRect pressBox, acceptedBox;
    QByteArray baseline;
    int historyStart = -1;

    // 将主端位移限定在同一焦点对象的一对原生按键事件内。只观察归属、顺序与几何，
    // 不按具体按键决定业务动作。转交原生工具后仍要核对序列化结果和原命令栈。
    bool held = false, moved = false, advanced = false, paired = false, sealed = false;
    int activeKey = 0;
    bool eventFilter(QObject *receiver, QEvent *event) override {
        if (revoked) return false;
        const auto type = event->type();
        if (receiver == root && (type == QEvent::WindowDeactivate || type == QEvent::Hide
            || type == QEvent::Close || type == QEvent::DeferredDelete)) revoked = true;
        if (receiver == target && (type == QEvent::MouseButtonPress || type == QEvent::MouseButtonDblClick
            || type == QEvent::FocusIn || type == QEvent::GrabMouse || type == QEvent::GrabKeyboard))
            revoked = true;
        if (!primary || receiver != primary) return false;
        if (type == QEvent::KeyPress) {
            if (held || paired || sealed || QApplication::focusWidget() != primary) revoked = true;
            held = true;
            activeKey = static_cast<QKeyEvent *>(event)->key();
        } else if (type == QEvent::Move) {
            auto *motion = static_cast<QMoveEvent *>(event);
            if (!held || moved || sealed || motion->oldPos() != pressBox.topLeft()) revoked = true;
            moved = true;
        } else if (type == QEvent::KeyRelease && held) {
            paired = advanced && moved && !sealed && static_cast<QKeyEvent *>(event)->key() == activeKey;
            held = false;
            if (moved && !paired) revoked = true;
        }
        return false;
    }

    // 命令次数不能证明改动属于谁。只忽略唯一主端控件的两个位置值，其余序列化内容逐项参与比对。
    // 选择与命中始终绑定原对象，XML 名称仅用于对应已经绑定的主端控件。
    QByteArray stamp() const {
        QXmlStreamReader reader(form->contents());
        QByteArray normalized;
        QXmlStreamWriter writer(&normalized);
        int depth = 0, widget = -1, geometry = -1, rect = -1, fields = 0;
        while (!reader.atEnd()) {
            reader.readNext();
            if (reader.isStartElement()) {
                ++depth;
                const auto name = reader.name();
                if (primary && name == "widget" && reader.attributes().value("name") == primary->objectName())
                    widget = depth;
                else if (widget > 0 && depth == widget + 1 && name == "property"
                         && reader.attributes().value("name") == "geometry") geometry = depth;
                else if (geometry > 0 && depth == geometry + 1 && name == "rect") rect = depth;
                else if (rect > 0 && depth == rect + 1 && (name == "x" || name == "y")) {
                    const auto axis = name.toString();
                    bool ok = false;
                    const int value = reader.readElementText().toInt(&ok);
                    if (!ok || !primary || value != (axis == "x" ? primary->x() : primary->y())) return {};
                    writer.writeTextElement(axis, QString());
                    ++fields;
                    --depth;
                    continue;
                }
            } else if (reader.isEndElement()) {
                if (rect == depth) rect = -1;
                if (geometry == depth) geometry = -1;
                if (widget == depth) widget = -1;
                --depth;
            }
            writer.writeCurrentToken(reader);
        }
        if (reader.hasError() || writer.hasError() || fields != (primary ? 2 : 0)) return {};
        return QCryptographicHash::hash(normalized, QCryptographicHash::Sha256);
    }

    bool unchanged() const {
        if (baseline.isEmpty() || stamp() != baseline || !bound()) return false;
        if (!primary) return historyStart == form->commandHistory()->index();
        const bool progressed = historyStart + 1 == form->commandHistory()->index();
        return !held && progressed == paired && primary->geometry() == (progressed ? acceptedBox : pressBox)
            && form->cursor()->current() == primary && form->cursor()->isWidgetSelected(primary);
    }

    // 即使没有修改另一控件的几何，盖住它也会改变下一次命中。
    bool clearDestination() const {
        const auto destination = target->geometry().translated(end - down);
        if (!container->rect().contains(destination)) return false;
        for (auto *w : container->findChildren<QWidget *>(QString(), Qt::FindDirectChildrenOnly))
            if (w != target && w->isVisible() && w->geometry().intersects(destination)) return false;
        return true;
    }

    // 只允许本次按下命中的直接受管子项，不能在释放处重新挑选同名或同位置的对象。
    bool bound() const {
        return !revoked && epoch == request && root && target && form && container && accepts(root, down)
            && root->isActiveWindow() && root->childAt(down) == target && target->window() == root
            && form->mainContainer() == container && target->parentWidget() == container
            && container->mapTo(root, QPoint()) == origin && Form::findFormWindow(target.data()) == form
            && form->currentTool() == 0 && form->isManaged(target) && !QApplication::activePopupWidget();
    }

public:
    static bool accepts(QObject *receiver, QPoint point) {
        auto *window = qobject_cast<QWidget *>(receiver);
        if (!window || !window->isWindow() || window->windowType() != Qt::Window || !window->isVisible()) return false;
        auto *hit = window->childAt(point);
        auto *owner = hit ? Form::findFormWindow(hit) : nullptr;
        return owner && owner->window() == window;
    }

    FormGesture(QWidget *window, QPoint start, const quint64 &cancellation)
        : root(window), down(start), end(start), epoch(cancellation), request(cancellation) {
        target = root->childAt(start);
        if (!target) return;
        form = Form::findFormWindow(target.data());
        if (!form || !form->mainContainer()) return;
        container = form->mainContainer();
        origin = container->mapTo(root, QPoint());
        if (!bound()) return;
        edit = std::make_unique<FormEdit>(form, target);
        if (!edit->prepared()) return;
        saved = form->commandHistory()->cleanIndex();
        historyStart = form->commandHistory()->index();
        if (form->cursor()->selectedWidgetCount() == 1) {
            primary = form->cursor()->current();
            if (primary) pressBox = primary->geometry();
        }
        edit->followPrimary();
        connect(form->commandHistory(), &QUndoStack::indexChanged, this, [this](int index) {
            if (sealed) return;
            if (!primary || !held || !moved || index != historyStart + 1) {
                revoked = true;
                return;
            }
            // 本试验只跟随一笔原生的可合并单项命令。无类别命令及宏也会推进栈顶，
            // 不能用步数猜归属。类别值只说明合并资格，不能单独作为命令来源证明。
            const auto *command = form->commandHistory()->command(index - 1);
            if (!command || command->id() < 0 || command->childCount()) {
                revoked = true;
                return;
            }
            advanced = true;
            acceptedBox = primary->geometry();
        });
        // Designer 合并同一轮内发生的改选。仅看最终选择不能排除用户曾短暂接管。
        connect(form, &Form::selectionChanged, this, [this] { revoked = true; });
        connect(target, &QObject::objectNameChanged, this, [this] { revoked = true; });
        connect(qApp, &QApplication::focusChanged, this, [this] { revoked = true; });
        qApp->installEventFilter(this);
        baseline = stamp();
    }

    bool detached() const override { return !root || !form || !target; }

    bool sample(QWidget *window, QPoint point) override {
        if (window != root || !edit || !edit->prepared() || !bound() || !root->rect().contains(point)) return false;
        auto *under = root->childAt(point);
        if (!under || Form::findFormWindow(under) != form) return false;
        end = point;
        return true;
    }

    void seal() override {
        sealed = true;
        edit->freeze();
    }

    bool commit() override {
        return edit && edit->prepared() && bound() && form->commandHistory()->cleanIndex() == saved
            && unchanged() && clearDestination() && edit->moveBy(end - down);
    }
};
