// Qt Designer 的有限编辑入口。通过宿主光标在既有表单中移动一个明确给定的控件。
// 不调用 setGeometry，不把应用选择临时换成第二路选择，不另建撤销栈。
#pragma once
#include <QtDesigner/QDesignerFormEditorInterface>
#include <QtDesigner/QDesignerFormWindowCursorInterface>
#include <QtDesigner/QDesignerFormWindowInterface>
#include <QtDesigner/QDesignerFormWindowManagerInterface>
#include <QtWidgets/QApplication>
#include <QtWidgets/QUndoStack>
#include <QtCore/QPointer>
#include <QtCore/QThread>
#include <QtCore/QEvent>

class FormEdit final : public QObject {
    using Window = QDesignerFormWindowInterface;
    enum State { Empty, Prepared, Published, Undone, Revoked, Unknown };
    QPointer<Window> form;
    QPointer<QWidget> target, container;
    QPointer<QUndoStack> stack;
    QRect before, after;
    State state = Empty;
    bool writing = false;
    int index = -1, tool = -1, changes = 0;
    const QUndoCommand *record = nullptr;

    // 只在绑定视图、表单、工具和自由定位容器都仍有效时操作。
    bool current() const {
        return form && target && container && stack && form->isVisible() && target->isVisible()
            && form->core()->formWindowManager()->activeFormWindow() == form
            && form->commandHistory() == stack && form->mainContainer() == container
            && target->parentWidget() == container && !container->layout() && target->isEnabled()
            && form->isManaged(target) && form->hasFeature(Window::EditFeature)
            && form->currentTool() == tool && !form->cursor()->isWidgetSelected(target)
            && form->cursor()->current() != target && target != QApplication::focusWidget()
            && !QWidget::mouseGrabber() && !QApplication::activeModalWidget();
    }

    // 对实际按下、控件移动和销毁保持敏感。不能把外部改回相同位置视作旧授权。
    bool eventFilter(QObject *obj, QEvent *event) override {
        if (obj == target) {
            const auto type = event->type();
            if (type == QEvent::MouseButtonPress || type == QEvent::MouseButtonDblClick ||
                type == QEvent::FocusIn || type == QEvent::Hide || type == QEvent::ParentChange ||
                (!writing && (type == QEvent::Move || type == QEvent::Resize)))
                revoke();
        }
        return false;
    }

    void revoke() {
        if (state != Unknown) state = writing ? Unknown : Revoked;
    }

    // 保留宿主的实际结果。已经产生回调但无法核验时，不自动回滚或重发。
    bool finish(State next, const QRect &expected, int cursor) {
        writing = false;
        if (state == Unknown || changes != 1 || !current() || target->geometry() != expected
            || stack->index() != cursor || stack->count() != index + 1
            || stack->command(index) != record || !record || record->childCount() != 1) {
            state = Unknown;
            return false;
        }
        state = next;
        return true;
    }

public:
    // 只接受宿主显式交付的对象。每个请求使用独立的、不可复制的编辑上下文。
    FormEdit(Window *window, QWidget *widget) : form(window), target(widget) {
        if (!window || !widget || QThread::currentThread() != window->thread()
            || widget->thread() != window->thread())
            return;
        container = window->mainContainer();
        stack = window->commandHistory();
        tool = window->currentTool();
        if (!current() || !idleTip()) return;
        before = target->geometry();
        index = stack->index();
        state = Prepared;
        widget->installEventFilter(this);
        connect(stack, &QUndoStack::indexChanged, this, [this] {
            if (writing) ++changes;
            else revoke();
        });
        connect(window, &Window::selectionChanged, this, [this] {
            if (!current()) revoke();
        });
        connect(window->core()->formWindowManager(), &QDesignerFormWindowManagerInterface::activeFormWindowChanged,
                this, [this](Window *active) { if (active != form) revoke(); });
        connect(window, &Window::widgetRemoved, this, [this](QWidget *w) {
            if (w == target) revoke();
        });
    }

    // 原生宏未闭合时 index 和 count 不一致。不得借用宏或截断已有重做分支。
    bool idleTip() const {
        return stack && stack->index() == stack->count() && !stack->canRedo()
            && (!stack->index() || stack->canUndo())
            && (!stack->undoLimit() || stack->count() < stack->undoLimit());
    }

    bool prepared() const { return state == Prepared; }
    bool uncertain() const { return state == Unknown; }

    bool moveBy(const QPoint &delta) {
        if (writing || thread() != QThread::currentThread() || !prepared()) return false;
        after = before.translated(delta);
        if (!current() || !idleTip() || stack->index() != index || target->geometry() != before
            || delta.isNull() || !container->rect().contains(after)) {
            revoke();
            return false;
        }
        writing = true;
        changes = 0;
        // 宿主光标同时更新属性表、序列化内容和原生命令历史。独立宏阻止相邻的编辑合并。
        form->beginCommand(QStringLiteral("Move widget"));
        // beginCommand 本身会同步通知已有历史的状态。此时用户或宿主可能已经接管。
        if (state == Prepared && current() && target->geometry() == before)
            form->cursor()->setWidgetProperty(target, QStringLiteral("geometry"), after);
        else
            state = Unknown;
        if (form && stack && form->commandHistory() == stack)
            form->endCommand();
        record = stack && stack->count() == index + 1 ? stack->command(index) : nullptr;
        return finish(Published, after, index + 1);
    }

    // 只接受本次请求自己的栈顶。原生历史有其它提交就必须让宿主处理顺序。
    bool replay(bool redo) {
        if (writing || thread() != QThread::currentThread() || state != (redo ? Undone : Published))
            return false;
        if (!current() || stack->count() != index + 1 || stack->command(index) != record
            || stack->index() != index + (redo ? 0 : 1) || !(redo ? stack->canRedo() : stack->canUndo())
            || target->geometry() != (redo ? before : after)) {
            revoke();
            return false;
        }
        writing = true;
        changes = 0;
        if (redo) stack->redo();
        else stack->undo();
        return finish(redo ? Published : Undone, redo ? after : before, index + (redo ? 1 : 0));
    }
};
