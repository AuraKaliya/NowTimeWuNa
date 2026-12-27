// 内存模型的一次性编辑手势。只由已有离屏插件在核验过的宿主中创建。
#pragma once
#include "viewport_gesture.h"
#include <QAbstractItemView>
#include <QAbstractProxyModel>
#include <QHeaderView>
#include <QIdentityProxyModel>
#include <QLineEdit>
#include <QMouseEvent>
#include <QPersistentModelIndex>
#include <QPointer>
#include <QSortFilterProxyModel>
#include <QStandardItemModel>
#include <QStyledItemDelegate>
#include <QUndoStack>
#include <memory>

class CellGesture final : public ViewportGesture {
    // 每个视口拥有独立的代理顺序、当前项与选择。最后一项是实际存储数据的模型。
    struct Binding {
        QPointer<QAbstractItemView> view;
        QPointer<QItemSelectionModel> selection;
        QPointer<QWidget> port;
        QList<QPointer<QAbstractItemModel>> path;

        explicit Binding(QAbstractItemView *v) : view(v), selection(v->selectionModel()), port(v->viewport()) {
            for (auto *model = v->model(); model && !path.contains(model);) {
                path.append(model);
                auto *proxy = qobject_cast<QAbstractProxyModel *>(model);
                if (!proxy) break;
                model = proxy->sourceModel();
            }
        }
        // 来源相同时，沿各自代理链返回实际视图的索引，禁止用行号或文本跨视图匹配。
        QModelIndex map(QModelIndex item) const {
            for (int i = path.size()-2; i >= 0 && item.isValid(); --i) {
                auto *proxy = qobject_cast<QAbstractProxyModel *>(path[i].data());
                if (!proxy || proxy->sourceModel() != item.model()) return {};
                item = proxy->mapFromSource(item);
            }
            return item;
        }
    };

    QPointer<QStandardItemModel> source;
    QPointer<QAbstractItemView> origin;
    QPointer<QWidget> viewport;
    QPointer<QStyledItemDelegate> delegate;
    QPersistentModelIndex shown, target;
    QVector<Binding> peers;
    QPointer<QUndoStack> history;
    QString original, registered;
    QPoint start;
    bool revoked = false;
    bool writing = false;
    bool hadHistory = false;
    int cursor = 0;
    const quint64 &cancellation;
    const quint64 request;

    // 额外的历史只能由实际模型拥有。本入口不创建撤销栈，也不推入第二份命令。
    bool historyReady() const {
        if (hadHistory && !history) return false;
        const auto stacks = source->findChildren<QUndoStack *>(QString(), Qt::FindDirectChildrenOnly);
        // 裸标准模型没有内置历史。派生类可能在别处保存历史，未核实不能猜测为无栈。
        if (!hadHistory) return stacks.isEmpty() && typeid(*source.data()) == typeid(QStandardItemModel);
        return stacks.size() == 1 && stacks.first() == history && !history->signalsBlocked()
            && history->index() == cursor && history->count() == cursor && !history->canRedo()
            && (!cursor || history->canUndo()) && (!history->undoLimit() || cursor < history->undoLimit());
    }

    // 用户可能在另一排序视图中保留同格编辑器，即使已经移动了活动行。
    bool occupied(const Binding &binding) const {
        auto *v = binding.view.data();
        auto *selection = binding.selection.data();
        if (!v || !binding.port || binding.port != v->viewport() || !selection
            || selection != v->selectionModel() || selection->signalsBlocked() || selection->model() != v->model())
            return true;
        for (const auto &model : binding.path)
            if (!model || model->signalsBlocked()) return true;
        const auto local = binding.map(target);
        if (!local.isValid() || local.model() != v->model() || selection->currentIndex() == local
            || selection->isSelected(local) || v->indexWidget(local))
            return true;
        // 对未提交的其它编辑器，只接受已实测的标准单格通知和稳定的排序列。
        for (auto *widget : v->viewport()->findChildren<QWidget *>(QString(), Qt::FindDirectChildrenOnly)) {
            // 隐藏的持久编辑器仍可能收到 dataChanged 并被重填，不能忽略。
            if (!widget->isVisible()) return true;
            const auto other = v->indexAt(widget->geometry().center());
            if (!qobject_cast<QLineEdit *>(widget) || v->indexWidget(other) != widget || other == local
                || typeid(*source.data()) != typeid(QStandardItemModel))
                return true;
            for (const auto &model : binding.path) {
                const auto *proxy = qobject_cast<QSortFilterProxyModel *>(model.data());
                if (proxy && proxy->dynamicSortFilter() &&
                    (!proxy->filterRegExp().isEmpty() || (proxy->sortColumn() == local.column()
                        && (proxy->sortRole() == Qt::DisplayRole || proxy->sortRole() == Qt::EditRole))))
                    return true;
            }
        }
        return false;
    }

    // 复核已登记视口，同时查找等待期间新增或重新挂载的同作品视图。
    bool viewsReady(bool bind) {
        int count = 0;
        for (auto *widget : QApplication::allWidgets()) {
            auto *view = qobject_cast<QAbstractItemView *>(widget);
            if (!view || qobject_cast<QHeaderView *>(view)) continue;
            Binding current(view);
            if (current.path.isEmpty() || current.path.last() != source.data()) continue;
            if (occupied(current)) return false;
            ++count;
            if (bind) {
                peers.append(current);
                view->installEventFilter(this);
                view->viewport()->installEventFilter(this);
                auto check = [this, current] {
                    if (!writing && (!target.isValid() || !source || occupied(current))) revoked = true;
                };
                connect(current.selection, &QItemSelectionModel::currentChanged, this, check);
                connect(current.selection, &QItemSelectionModel::selectionChanged, this, check);
                for (const auto &model : current.path) {
                    if (auto *proxy = qobject_cast<QAbstractProxyModel *>(model.data()))
                        connect(proxy, &QAbstractProxyModel::sourceModelChanged, this, [this] { revoked = true; });
                }
            } else {
                bool known = false;
                for (const auto &prior : peers)
                    if (prior.view == view && prior.port == current.port
                        && prior.selection == current.selection && prior.path == current.path)
                        known = true;
                if (!known) return false;
            }
        }
        return count && count == peers.size();
    }

    // 短暂打开再关掉的编辑器可能没有改变模型，也未触发选择信号。
    // 只观察原有视口。创建子项时 Qt 尚未建立索引映射，此时放弃旧请求。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        if (revoked || writing) return false;
        const auto type = event->type();
        if (type == QEvent::Hide || type == QEvent::Close || type == QEvent::DeferredDelete
            || type == QEvent::ParentChange || type == QEvent::EnabledChange || type == QEvent::WindowDeactivate)
            revoked = true;
        if (type == QEvent::ChildAdded || type == QEvent::ChildRemoved || type == QEvent::MouseButtonPress) {
            for (const auto &peer : peers) {
                if (!peer.view || peer.port != receiver) continue;
                if (type != QEvent::MouseButtonPress || !target.isValid() ||
                    peer.view->indexAt(static_cast<QMouseEvent *>(event)->pos()) == peer.map(target))
                    revoked = true;
            }
        }
        return false;
    }

    // 不改主视口的 current、selection、焦点或编辑状态。已排序的项必须仍投影到原对象。
    bool ready() {
        if (request != cancellation || revoked || !source || !origin || !viewport || !delegate || !shown.isValid() || !target.isValid()
            || origin->objectName() != registered || source->signalsBlocked() || origin->model() != shown.model() || origin->viewport() != viewport
            || !origin->isVisible() || !origin->isEnabled() || origin->editTriggers() == QAbstractItemView::NoEditTriggers
            || !viewport->rect().intersects(origin->visualRect(shown)) || QApplication::activeModalWidget()
            || origin->itemDelegate(shown) != delegate || !historyReady())
            return false;
        const auto flags = shown.flags();
        return flags.testFlag(Qt::ItemIsEnabled) && flags.testFlag(Qt::ItemIsEditable)
            && target.flags().testFlag(Qt::ItemIsEditable) && target.data(Qt::EditRole).type() == QVariant::String
            && target.data(Qt::EditRole).toString() == original && Binding(origin).map(target) == shown
            && viewsReady(false) && !revoked && request == cancellation;
    }

public:
    // 在实际按下时绑定目标。拒绝事件保持被消费，防止半段第二路输入流入用户控件。
    CellGesture(QAbstractItemView *view, QPoint p, const quint64 &epoch)
        : origin(view), viewport(view->viewport()), start(p), cancellation(epoch), request(epoch) {
        registered = view->objectName();
        connect(view, &QObject::objectNameChanged, this, [this] { revoked = true; });
        shown = view->indexAt(p);
        if (!shown.isValid()) return;
        auto index = QModelIndex(shown);
        while (const auto *proxy = qobject_cast<const QAbstractProxyModel *>(index.model())) {
            if (!qobject_cast<const QIdentityProxyModel *>(proxy) && !qobject_cast<const QSortFilterProxyModel *>(proxy))
                return;
            index = proxy->mapToSource(index);
            if (!index.isValid()) return;
        }
        source = qobject_cast<QStandardItemModel *>(const_cast<QAbstractItemModel *>(index.model()));
        delegate = qobject_cast<QStyledItemDelegate *>(view->itemDelegate(shown));
        if (!source || !delegate || typeid(*delegate.data()) != typeid(QStyledItemDelegate)) return;
        target = index;
        original = target.data(Qt::EditRole).toString();
        const auto stacks = source->findChildren<QUndoStack *>(QString(), Qt::FindDirectChildrenOnly);
        if (!stacks.isEmpty()) {
            hadHistory = true;
            history = stacks.first();
            cursor = history->index();
            connect(history, &QUndoStack::indexChanged, this, [this] { if (!writing) revoked = true; });
        }
        connect(source, &QAbstractItemModel::modelAboutToBeReset, this, [this] { revoked = true; });
        connect(source, &QAbstractItemModel::dataChanged, this, [this](QModelIndex first, QModelIndex last) {
            if (writing) return;
            if (!first.isValid() || !last.isValid() || !target.isValid() ||
                (first.parent() == target.parent() && first.row() <= target.row() && target.row() <= last.row()
                && first.column() <= target.column() && target.column() <= last.column()))
                revoked = true;
        });
        revoked = !viewsReady(true) || !ready();
    }

    // 宿主可能在按住期间关闭，不能把旧的半次点击带给重建的视图。
    bool detached() const override { return !origin || !viewport; }

    bool sample(QAbstractScrollArea *view, QPoint p) override {
        return !revoked && origin == view && start == p;
    }

    // 标准委托创建独立的原生编辑器，保存在私有未显示的父控件下。只提交一次。
    bool commit() override {
        if (!ready()) return false;
        QWidget local;
        QStyleOptionViewItem option;
        option.initFrom(origin);
        auto *line = qobject_cast<QLineEdit *>(delegate->createEditor(&local, option, shown));
        if (!line) return false;
        delegate->setEditorData(line, shown);
        if (line->text() != original) return false;
        const QString expected = "[" + original + "]";
        line->setText(expected);
        // 即使正在创建原生编辑器、手势已移到回调局部，重入的停止仍通过代次生效。
        if (line->text() != expected || !ready()) return false;
        writing = true;
        delegate->setModelData(line, origin->model(), shown);
        return target.isValid() && target.data(Qt::EditRole).type() == QVariant::String
            && target.data(Qt::EditRole).toString() == expected;
    }
};
