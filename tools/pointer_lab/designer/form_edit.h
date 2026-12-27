// Qt Designer 的有限编辑入口。通过宿主属性表或光标在既有表单中移动一个明确给定的控件。
// 不调用 setGeometry，不把应用选择临时换成第二路选择，不另建撤销栈。
#pragma once
#include <QtDesigner/QDesignerFormEditorInterface>
#include <QtDesigner/QDesignerFormWindowCursorInterface>
#include <QtDesigner/QDesignerFormWindowInterface>
#include <QtDesigner/QDesignerFormWindowManagerInterface>
#include <QtDesigner/QDesignerPropertySheetExtension>
#include <QtDesigner/QExtensionManager>
#include <QtWidgets/QApplication>
#include <QtWidgets/QUndoStack>
#include <QtCore/QPointer>
#include <QtCore/QThread>
#include <QtCore/QEvent>
#include <QtCore/QSet>

// 同一宿主栈可能被多个请求引用。redo 内移动控件也会同步调用别的观察者。
// 只阻断本接入层的嵌套编辑，不屏蔽用户事件。直接由宿主回放时同样登记。
class StackScope final {
    inline static thread_local QSet<const QUndoStack *> active;
    const QUndoStack *owned;
public:
    static bool busy(const QUndoStack *s) { return active.contains(s); }
    explicit StackScope(const QUndoStack *stack) : owned(stack && !busy(stack) ? stack : nullptr) {
        if (owned) active.insert(owned);
    }
    ~StackScope() { if (owned) active.remove(owned); }
    StackScope(const StackScope &) = delete;
    StackScope &operator=(const StackScope &) = delete;
};

// 仅对可验证的原生自由定位控件使用几何属性表。命令由原表单撤销栈持有。
// 不持有请求者对象。用户以后通过宿主撤销时也能独立执行。
class GeometryCommand final : public QUndoCommand {
    QPointer<QDesignerFormWindowInterface> owner;
    QPointer<QWidget> widget;
    QPointer<QWidget> parent;
    QRect before, after;
    bool wasChanged = false;

    // 属性表归扩展管理器。每次重新请求，避免回放时借用过期扩展指针。
    QDesignerPropertySheetExtension *sheet() const {
        if (!owner || !widget || !parent || widget->parentWidget() != parent ||
            !owner->isManaged(widget) || parent->layout()) return nullptr;
        return qt_extension<QDesignerPropertySheetExtension *>(owner->core()->extensionManager(), widget);
    }

    void apply(bool forward) {
        StackScope call(owner ? owner->commandHistory() : nullptr);
        auto *table = sheet();
        const auto from = forward ? before : after;
        const auto to = forward ? after : before;
        const int key = table ? table->indexOf(QStringLiteral("geometry")) : -1;
        if (key < 0 || !table->isEnabled(key) || !table->isVisible(key)
            || table->property(key).toRect() != from || widget->geometry() != from
            || table->isChanged(key) != (forward ? wasChanged : true)) {
            setObsolete(true);
            return;
        }
        table->setProperty(key, to);
        // 控件的移动回调可能触发重建。不能继续使用旧表或改动其它控件。
        auto *fresh = sheet();
        if (!fresh || fresh != table || fresh->indexOf(QStringLiteral("geometry")) != key ||
            widget->geometry() != to || fresh->property(key).toRect() != to) {
            setObsolete(true);
            return;
        }
        fresh->setChanged(key, forward || wasChanged);
        if (!matches(forward)) setObsolete(true);
    }

public:
    GeometryCommand(QDesignerFormWindowInterface *form, QWidget *item, QRect source, QRect destination)
        : QUndoCommand(QStringLiteral("Move widget")), owner(form), widget(item),
          parent(item->parentWidget()), before(source), after(destination) {
        auto *table = sheet();
        int key = table ? table->indexOf(QStringLiteral("geometry")) : -1;
        if (key >= 0) wasChanged = table->isChanged(key);
        else setObsolete(true);
    }

    // 按已应用或已撤销的状态核对组件、属性表与显式保存标记。
    bool matches(bool applied) const {
        auto *table = sheet();
        const auto expected = applied ? after : before;
        const int key = table ? table->indexOf(QStringLiteral("geometry")) : -1;
        return key >= 0 && table->isEnabled(key) && table->isVisible(key)
            && table->property(key).toRect() == expected && widget->geometry() == expected
            && table->isChanged(key) == (applied || wasChanged);
    }

    // 继承 QUndoCommand::id() == -1，禁止本命令与用户最近的属性写入合并。
    void undo() override { apply(false); }
    void redo() override { apply(true); }
};

class FormEdit final : public QObject {
    using Window = QDesignerFormWindowInterface;
    enum State { Empty, Prepared, Published, Undone, Revoked, Unknown };
    QPointer<Window> form;
    QPointer<QWidget> target, container;
    QPointer<QUndoStack> stack;
    QRect before, after;
    State state = Empty;
    bool writing = false;
    int expectedChildren = 1;
    int index = -1, tool = -1, changes = 0;
    const QUndoCommand *record = nullptr;

    // 缺省固定历史。仅显式登记的拖动可在释放前接纳一笔已观测的主端独立移动。
    QPointer<QWidget> primary;
    QRect primaryBefore;
    const QUndoCommand *previous = nullptr;
    int saved = -1;
    bool primaryMoved = false;

    bool independentStep(int next) const {
        return primary && primaryMoved && state == Prepared && next == index + 1 && stack
            && stack->index() == next && idleTip() && stack->cleanIndex() == saved
            && (!index || stack->command(index - 1) == previous) && current()
            && form->cursor()->current() == primary && form->cursor()->isWidgetSelected(primary)
            && primary->parentWidget() == container && form->isManaged(primary)
            && primary->geometry().size() == primaryBefore.size() && primary->geometry() != primaryBefore
            && target->geometry() == before;
    }

    // 只在绑定视图、表单、工具和自由定位容器都仍有效时操作。
    bool current() const {
        return form && target && container && stack && !form->signalsBlocked() && !target->signalsBlocked()
            && !form->core()->formWindowManager()->signalsBlocked() && form->isVisible() && target->isVisible()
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
        if (obj == primary && event->type() == QEvent::Move) primaryMoved = true;
        if (obj == target) {
            const auto type = event->type();
            if (type == QEvent::MouseButtonPress || type == QEvent::MouseButtonDblClick ||
                type == QEvent::FocusIn || type == QEvent::Hide || type == QEvent::ParentChange ||
                (!writing && (type == QEvent::Move || type == QEvent::Resize)))
                revoke();
        }
        return false;
    }

    bool historyMatches(bool applied) const {
        if (expectedChildren) return true;
        auto command = dynamic_cast<const GeometryCommand *>(record);
        return command && command->matches(applied);
    }

    void revoke() {
        if (state != Unknown) state = writing ? Unknown : Revoked;
    }

    // 保留宿主的实际结果。已经产生回调但无法核验时，不自动回滚或重发。
    bool finish(State next, const QRect &expected, int cursor) {
        if (state == Unknown || changes != 1 || !current() || target->geometry() != expected
            || stack->index() != cursor || stack->count() != index + 1
            || stack->command(index) != record || !record || record->childCount() != expectedChildren
            || !historyMatches(next == Published) || state == Unknown || changes != 1) {
            state = Unknown;
            writing = false;
            return false;
        }
        state = next;
        writing = false;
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
        if (StackScope::busy(stack) || !current() || !idleTip()) return;
        before = target->geometry();
        index = stack->index();
        state = Prepared;
        widget->installEventFilter(this);
        connect(stack, &QUndoStack::indexChanged, this, [this](int next) {
            if (writing) ++changes;
            else if (independentStep(next)) {
                index = next;
                freeze();
            } else revoke();
        });
        connect(window, &Window::selectionChanged, this, [this] {
            if (!current()) revoke();
        });
        connect(window->core()->formWindowManager(), &QDesignerFormWindowManagerInterface::activeFormWindowChanged,
                this, [this](Window *active) { if (active != form) revoke(); });
        connect(window, &Window::toolChanged, this, [this] { revoke(); });
        connect(window, &Window::featureChanged, this, [this] { revoke(); });
        connect(window, &Window::mainContainerChanged, this, [this] { revoke(); });
        connect(window, &Window::aboutToUnmanageWidget, this, [this](QWidget *w) {
            if (w == target || w == primary) revoke();
        });
        connect(window, &Window::widgetRemoved, this, [this](QWidget *w) {
            if (w == target) revoke();
        });
    }

    // 原生宏未闭合时 index 和 count 不一致。不得借用宏或截断已有重做分支。
    bool idleTip() const {
        return stack && !stack->signalsBlocked() && stack->index() == stack->count() && !stack->canRedo()
            && (!stack->index() || stack->canUndo())
            && (!stack->undoLimit() || stack->count() < stack->undoLimit());
    }

    // 只跟踪按下时的当前控件，不把后续任意一次栈顶推进解释成用户移动。
    void followPrimary() {
        if (!prepared() || !current() || form->cursor()->selectedWidgetCount() != 1) return;
        primary = form->cursor()->current();
        if (!primary || primary == target || !form->cursor()->isWidgetSelected(primary)) return freeze();
        primaryBefore = primary->geometry();
        saved = stack->cleanIndex();
        previous = index ? stack->command(index - 1) : nullptr;
        primary->installEventFilter(this);
    }

    void freeze() {
        if (primary) primary->removeEventFilter(this);
        primary.clear();
    }

    bool prepared() const { return state == Prepared; }
    bool uncertain() const { return state == Unknown; }

    enum class Entry { CursorMacro, PropertyCommand };

    bool moveBy(const QPoint &delta, Entry entry = Entry::PropertyCommand) {
        if (writing || thread() != QThread::currentThread() || !prepared()) return false;
        if (StackScope::busy(stack)) return false;
        StackScope call(stack);
        after = before.translated(delta);
        if (!current() || !idleTip() || stack->index() != index || target->geometry() != before
            || delta.isNull() || !container->rect().contains(after)) {
            revoke();
            return false;
        }
        writing = true;
        changes = 0;
        if (entry == Entry::PropertyCommand) {
            expectedChildren = 0;
            auto command = new GeometryCommand(form, target, before, after);
            if (command->isObsolete() || !command->matches(false) || state != Prepared
                || !current() || !idleTip() || stack->index() != index || target->geometry() != before) {
                delete command;
                writing = false;
                state = Revoked;
                return false;
            }
            stack->push(command);
        } else {
            // 宿主光标生成原生命令。独立宏阻止相邻的编辑合并。
            form->beginCommand(QStringLiteral("Move widget"));
            // 分组本身会同步通知已有历史的状态。此时用户或宿主可能已经接管。
            if (state == Prepared && current() && target->geometry() == before)
                form->cursor()->setWidgetProperty(target, QStringLiteral("geometry"), after);
            else
                state = Unknown;
            if (form && stack && form->commandHistory() == stack)
                form->endCommand();
        }
        record = stack && stack->count() == index + 1 ? stack->command(index) : nullptr;
        return finish(Published, after, index + 1);
    }

    // 只接受本次请求自己的栈顶。原生历史有其它提交就必须让宿主处理顺序。
    bool replay(bool redo) {
        if (writing || thread() != QThread::currentThread() || state != (redo ? Undone : Published))
            return false;
        if (StackScope::busy(stack)) return false;
        StackScope call(stack);
        if (!current() || stack->count() != index + 1 || stack->command(index) != record
            || stack->index() != index + (redo ? 0 : 1) || !(redo ? stack->canRedo() : stack->canUndo())
            || target->geometry() != (redo ? before : after) || !historyMatches(!redo)
            || state != (redo ? Undone : Published)) {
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
