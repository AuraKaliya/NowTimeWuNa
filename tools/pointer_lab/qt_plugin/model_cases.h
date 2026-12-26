// 只创建普通 Qt 控件与内存模型。宿主与可选扩展不交换对象指针、检查器状态或期望值。
#pragma once
#include <QAbstractItemView>
#include <QIdentityProxyModel>
#include <QLineEdit>
#include <QPersistentModelIndex>
#include <QPointer>
#include <QSortFilterProxyModel>
#include <QStandardItemModel>
#include <QTableView>
#include <QTreeView>
#include <QTimer>
#include <QThread>
#include <QEventLoop>
#include <QScopedValueRollback>
#include <QUndoStack>
#include <memory>

namespace Models {

// 以一个已有原生历史的模型作为额外对照。入栈政策完全在示例宿主内。
class Document final : public QStandardItemModel {
    class Write final : public QUndoCommand {
        Document *owner;
        QPersistentModelIndex item;
        QVariant oldValue, newValue;
    public:
        Write(Document *doc, const QModelIndex &index, const QVariant &value)
            : owner(doc), item(index), oldValue(index.data(Qt::EditRole)), newValue(value) {}
        void redo() override {
            QScopedValueRollback<bool> guard(owner->applying, true);
            owner->QStandardItemModel::setData(item, newValue, Qt::EditRole);
        }
        void undo() override {
            QScopedValueRollback<bool> guard(owner->applying, true);
            owner->QStandardItemModel::setData(item, oldValue, Qt::EditRole);
        }
    };
public:
    QUndoStack history{this};
    bool refuse = false, broad = false;
    int attempts = 0, reentered = 0;
    bool applying = false;
    bool setData(const QModelIndex &index, const QVariant &value, int role) override {
        if (role != Qt::EditRole) return QStandardItemModel::setData(index, value, role);
        ++attempts;
        if (applying) {
            ++reentered;
            return false;
        }
        if (refuse) return false;
        history.push(new Write(this, index, value));
        // 负对照的宿主只额外刷新第 1、2 行的背景，但代理重排后覆盖第 0 行的草稿。
        if (broad)
            emit dataChanged(index.sibling(1, 0), index.sibling(2, 0), {Qt::BackgroundRole});
        return true;
    }
};

// 两类原生视图使用不同排序的代理。表格以父节点为根，树保留完整层次。
static void showBranch(QTableView &view, const QModelIndex &branch) {
    view.setRootIndex(branch);
    view.setColumnWidth(0, 215);
}

static void showBranch(QTreeView &view, const QModelIndex &branch) {
    view.expand(branch);
    view.setColumnWidth(0, 215);
}

// 使用实际可视区域判定位置，不要求两视图中相同行号指向同一对象。
static void send(QAbstractItemView &view, const QPoint &pos, bool down, bool native = false) {
    QMouseEvent mouse(down ? QEvent::MouseButtonPress : QEvent::MouseButtonRelease,
                      pos, pos, view.viewport()->mapToGlobal(pos), Qt::LeftButton,
                      down ? Qt::LeftButton : Qt::NoButton, Qt::NoModifier,
                      native ? Qt::MouseEventNotSynthesized : Qt::MouseEventSynthesizedByApplication);
    QApplication::sendEvent(view.viewport(), &mouse);
}

// 让正常事件循环有机会处理等待中的提交。单次 processEvents 不能代表用户命令已经退出。
inline void settle() {
    QEventLoop loop;
    QTimer::singleShot(4, &loop, &QEventLoop::quit);
    loop.exec();
}

// 视口只记录真正到达接收端的鼠标片段。应用级观察用于模拟原生编辑器创建时收到停止。
class InputWitness final : public QObject {
public:
    QPointer<QWidget> stopReceiver;
    QPointer<QWidget> port;
    int moves = 0, releases = 0;
    bool stopped = false;

    bool eventFilter(QObject *object, QEvent *event) override {
        if (object == port) {
            if (event->type() == QEvent::MouseMove) ++moves;
            if (event->type() == QEvent::MouseButtonRelease) ++releases;
        }
        if (!stopped && stopReceiver && event->type() == QEvent::ChildAdded) {
            auto *parent = qobject_cast<QWidget *>(object);
            if (parent && parent->isWindow() && !parent->isVisible()) {
                stopped = true;
                QKeyEvent stop(QEvent::KeyPress, Qt::Key_Escape, Qt::NoModifier);
                QApplication::sendEvent(stopReceiver, &stop);
            }
        }
        return false;
    }
};

// 每一条都重建控件。重复文本在源模型与两个排序投影中拥有各自的稳定对象。
template<class View, class Other>
QJsonObject run(const QString &mode, bool reverse) {
    const bool broad = mode == "broad" || mode == "hidden_draft";
    const bool redo = mode == "redo" || mode == "detached_redo";
    const bool guardStack = mode == "limit" || mode == "ambiguous" || mode == "detached_redo";
    const bool custom = broad || guardStack || mode == "history" || redo || mode == "nested" || mode == "late_stop"
                        || mode == "veto" || mode == "macro";
    Document document;
    QStandardItemModel plain;
    QStandardItemModel &source = custom ? static_cast<QStandardItemModel &>(document) : plain;
    auto *branch = new QStandardItem(QStringLiteral("分组"));
    source.appendRow(branch);
    const QString label = mode == "number" ? QString("701") : reverse ? QStringLiteral("遠景 Ω 17") : QStringLiteral("同名 · 朝露");
    const QStringList initial{QStringLiteral("未提交"), label, label, QStringLiteral("光线")};
    for (int i = 0; i < initial.size(); ++i) {
        auto *item = new QStandardItem(initial[i]);
        const int order[] = {1, 3, 0, 2};
        item->setData(broad ? order[i] : i, Qt::UserRole + 1);
        branch->appendRow(item);
    }
    auto *target = branch->child(1);
    auto *twin = branch->child(2);
    auto *other = branch->child(0);
    if (mode == "locked") target->setEditable(false);
    if (mode == "number") target->setData(701, Qt::EditRole);
    const auto originalType = target->data(Qt::EditRole).type();
    auto &stack = document.history;
    const QString prior = QStringLiteral("较早记录");
    if (custom) {
        if (mode == "limit") stack.setUndoLimit(1);
        if (mode == "ambiguous") new QUndoStack(&document);
        source.setData(branch->child(3)->index(), prior, Qt::EditRole);
        stack.setClean();
        if (redo) {
            source.setData(other->index(), QStringLiteral("未来记录"), Qt::EditRole);
            stack.undo();
            if (mode == "detached_redo") stack.setParent(nullptr);
        }
        if (mode == "veto") document.refuse = true;
        document.broad = broad;
        document.attempts = 0;
    }
    QSortFilterProxyModel sorted, secondary;
    for (auto *proxy : {&sorted, &secondary}) {
        proxy->setSourceModel(&source);
        proxy->setSortRole(Qt::UserRole + 1);
    }
    sorted.sort(0, reverse ? Qt::DescendingOrder : Qt::AscendingOrder);
    secondary.sort(0, reverse ? Qt::AscendingOrder : Qt::DescendingOrder);
    QIdentityProxyModel wrapper;
    wrapper.setSourceModel(&sorted);
    auto project = [&](QStandardItem *item) { return wrapper.mapFromSource(sorted.mapFromSource(item->index())); };
    auto mirror = [&](QStandardItem *item) { return secondary.mapFromSource(item->index()); };
    QWidget surface;
    surface.resize(690, 295);
    View view(&surface);
    Other peer(&surface);
    view.setObjectName(mode == "outside" ? "elsewhere" : "trial");
    peer.setObjectName("trial");
    view.setGeometry(0, 0, 335, 290);
    peer.setGeometry(346, 0, 335, 290);
    view.setModel(&wrapper);
    peer.setModel(&secondary);
    showBranch(view, project(branch));
    showBranch(peer, mirror(branch));
    if (mode == "readonly") view.setEditTriggers(QAbstractItemView::NoEditTriggers);
    surface.show();
    view.setCurrentIndex(project(branch->child(3)));
    peer.setCurrentIndex(mirror(other));
    peer.setFocus();
    QApplication::processEvents();
    const bool targetDraft = mode == "target_draft";
    const bool typing = targetDraft || mode == "draft" || broad;
    QPointer<QLineEdit> draft;
    QString unfinished = QStringLiteral("主端草稿-42");
    if (typing) {
        if (mode == "hidden_draft") {
            view.setFocus();
            peer.hide();
            QApplication::processEvents();
        }
        auto cell = mirror(targetDraft ? target : other);
        if (targetDraft || broad) peer.openPersistentEditor(cell);
        else peer.edit(cell);
        QApplication::processEvents();
        draft = qobject_cast<QLineEdit *>(peer.indexWidget(cell));
        if (!draft) return {{"error","editor unavailable"}, {"mode",mode}};
        if (targetDraft) {
            peer.setCurrentIndex(mirror(other));
            peer.setFocus();
        } else if (mode != "hidden_draft") {
            draft->setFocus();
        }
        draft->selectAll();
        draft->insert(unfinished);
        draft->setSelection(1, 3);
    }
    if (mode == "selected") peer.selectionModel()->select(mirror(target), QItemSelectionModel::Select);
    QApplication::processEvents();
    const auto hit = view.visualRect(project(target)).center();
    QPersistentModelIndex original(project(target));
    const int oldRow = original.row(), otherRow = mirror(target).row();
    const auto focus = QApplication::focusWidget();
    const auto user = QPersistentModelIndex(peer.currentIndex());
    auto selection = [&] {
        // 代理布局可能重建索引。比较源模型上的实际选择，不保留易失的内部行号。
        QList<QPersistentModelIndex> chosen;
        for (const auto &index : peer.selectionModel()->selectedIndexes()) chosen.append(secondary.mapToSource(index));
        return chosen;
    };
    const auto selected = selection();
    auto sameSelection = [&] {
        const auto now = selection();
        if (now.size() != selected.size()) return false;
        for (const auto &index : selected)
            if (!index.isValid() || !now.contains(index)) return false;
        return true;
    };
    const auto primary = QPersistentModelIndex(view.currentIndex());
    bool ready = view.indexAt(hit) == original && oldRow != otherRow && primary != original && focus
                 && peer.currentIndex() == mirror(other) && peer.selectionModel()->isSelected(mirror(target)) == (mode == "selected");
    auto stableDraft = [&] {
        return !typing ||
            (draft && draft->text() == unfinished && draft->selectionStart() == 1
             && draft->selectedText() == unfinished.mid(1, 3) && draft->isModified());
    };
    ready &= stableDraft();
    int focusChanges = 0, notifications = 0, foreign = 0, nativePress = 0;
    bool stable = true, nested = false, privateEditor = false;
    auto hasEditor = [&] {
        for (auto *widget : QApplication::allWidgets()) {
            auto *line = qobject_cast<QLineEdit *>(widget);
            if (line && !surface.isAncestorOf(line) && !line->isVisible()
                    && !line->hasFocus() && line->text() == "[" + label + "]")
                return true;
        }
        return false;
    };
    auto unchanged = [&] {
        return QApplication::focusWidget() == focus && stableDraft() && user == peer.currentIndex()
               && sameSelection() && view.currentIndex() == primary;
    };
    bool measuring = true;
    auto focusSlot = QObject::connect(qApp, &QApplication::focusChanged, &surface, [&] {
        if (measuring) ++focusChanges;
    });
    auto pressed = QObject::connect(&view, &QAbstractItemView::pressed, &surface, [&] { ++nativePress; });
    auto signal = QObject::connect(&source, &QAbstractItemModel::dataChanged, &surface,
                                   [&](const QModelIndex &first, const QModelIndex &last) {
        if (!measuring) return;
        ++notifications;
        privateEditor |= hasEditor();
        if (first != target->index() || last != target->index()) ++foreign;
        stable &= unchanged();
        if (!nested && mode == "nested") {
            nested = true;
            const auto pos = peer.visualRect(mirror(twin)).center();
            send(peer, pos, true);
            send(peer, pos, false);
        }
    });
    InputWitness witness;
    witness.port = view.viewport();
    view.viewport()->installEventFilter(&witness);
    bool typed = false;
    const bool native = mode == "ordinary";
    send(view, hit, true, native);
    const bool staged = target->text() == label && notifications == 0;
    measuring = false;
    if (mode == "sort")
        sorted.sort(0, reverse ? Qt::AscendingOrder : Qt::DescendingOrder);
    if (mode == "aba") {
        target->setText("temp");
        target->setText(label);
    }
    if (mode == "takeover") {
        peer.setCurrentIndex(mirror(target));
        peer.setCurrentIndex(mirror(other));
    }
    if (mode == "unrelated") {
        other->setText("independent");
        other->setText(initial[0]);
    }
    if (mode == "draft" && draft && draft->hasFocus()) {
        // 用户在另一格待提交的选区上继续打字，随后仍有原生编辑器可用。
        QKeyEvent typingEvent(QEvent::KeyPress, Qt::Key_X, Qt::NoModifier, "x");
        QApplication::sendEvent(draft, &typingEvent);
        unfinished.replace(1, 3, "x");
        draft->setSelection(1, 3);
        typed = stableDraft();
        ready &= typed;
    }
    if (mode == "withdraw") view.setObjectName("elsewhere");
    if (mode == "motion" || mode == "withdraw") {
        const QPoint move = mode == "motion" ? view.visualRect(project(twin)).center() : hit;
        QMouseEvent drift(QEvent::MouseMove, move, move, view.viewport()->mapToGlobal(move),
                          Qt::NoButton, Qt::LeftButton, Qt::NoModifier, Qt::MouseEventSynthesizedByApplication);
        QApplication::sendEvent(view.viewport(), &drift);
    }
    if (mode == "macro") stack.beginMacro("user");
    measuring = true;
    send(view, hit, false, native);
    const bool queued = notifications == 0 && target->text() == label;
    measuring = false;
    if (mode == "escape") {
        QKeyEvent stop(QEvent::KeyPress, Qt::Key_Escape, Qt::NoModifier);
        QApplication::sendEvent(&peer, &stop);
    }
    if (mode == "late_draft") {
        peer.openPersistentEditor(mirror(target));
        auto *line = qobject_cast<QLineEdit *>(peer.indexWidget(mirror(target)));
        if (!line) return {{"error","missing transient editor"}, {"mode",mode}};
        line->insert("test");
        peer.closePersistentEditor(mirror(target));
        ready &= !peer.indexWidget(mirror(target)) && target->text() == label;
    }
    if (mode == "late_takeover") {
        peer.setCurrentIndex(mirror(target));
        peer.setCurrentIndex(mirror(other));
    }
    if (mode == "late_name") {
        view.setObjectName("elsewhere");
        view.setObjectName("trial");
    }
    if (mode == "late_hide") {
        view.hide();
        view.show();
    }
    if (mode == "replace") {
        auto *next = target->clone();
        branch->setChild(1, 0, next);
        target = next;
    }
    InputWitness stop;
    if (mode == "late_stop") {
        stop.stopReceiver = &peer;
        qApp->installEventFilter(&stop);
    }
    measuring = true;
    settle();
    qApp->removeEventFilter(&stop);
    view.viewport()->removeEventFilter(&witness);
    QObject::disconnect(signal);
    QObject::disconnect(pressed);
    QObject::disconnect(focusSlot);
    if (mode == "macro") stack.endMacro();
    const bool preserved = stable && !focusChanges && unchanged();
    const bool draftSafe = stableDraft();
    const int attempts = document.attempts;
    const bool released = !hasEditor();
    const bool sameType = originalType == target->data(Qt::EditRole).type();
    const bool changed = target->text() == "[" + label + "]";
    const bool others = twin->text() == label && other->text() == initial[0]
                        && branch->child(3)->text() == (custom ? prior : initial[3]);
    const bool untouched = target->text() == label;
    const bool remapped = oldRow != original.row() && view.indexAt(hit) == project(twin) && project(target) == original;
    const bool ordinary = nativePress == 1 && view.currentIndex() == project(target);
    bool history = true;
    QJsonArray indices;
    if (mode == "history" && changed) {
        source.setData(other->index(), QStringLiteral("最终记录"), Qt::EditRole);
        for (int i : {3,2,1,0,1,2,3}) {
            if (stack.index() > i) stack.undo();
            else if (stack.index() < i) stack.redo();
            indices.append(stack.index());
            history &= stack.count() == 3 && stack.cleanIndex() == 1 && stack.index() == i
                       && stack.isClean() == (i == 1) && target->text() == (i >= 2 ? "["+label+"]" : label)
                       && other->text() == (i >= 3 ? QStringLiteral("最终记录") : initial[0])
                       && branch->child(3)->text() == (i >= 1 ? prior : initial[3]);
        }
    } else if (redo) {
        history = stack.canRedo() && stack.count() == 2 && stack.index() == 1
               && stack.cleanIndex() == 1 && stack.isClean();
        stack.redo();
        history &= other->text() == QStringLiteral("未来记录");
    } else if (mode == "macro") {
        history = stack.count() == 2 && stack.command(1)->childCount() == 0;
    } else if (custom) {
        history = stack.count() == 1 + int(changed) && stack.cleanIndex() == 1;
    }
    if (guardStack) {
        history &= stack.count() == (redo ? 2 : 1) && stack.cleanIndex() == 1;
        if (redo) stack.undo();
        stack.undo();
        history &= stack.index() == 0 && branch->child(3)->text() == initial[3];
        stack.redo();
        history &= stack.isClean() && branch->child(3)->text() == prior && other->text() == initial[0];
    }
    bool userCommit = false;
    if ((mode == "draft" || targetDraft) && draftSafe) {
        QKeyEvent accept(QEvent::KeyPress, Qt::Key_Return, Qt::NoModifier);
        QApplication::sendEvent(draft, &accept);
        for (int i = 0; i < 3; ++i) QApplication::processEvents();
        userCommit = targetDraft ? target->text() == unfinished && other->text() == initial[0]
                                 : other->text() == unfinished && target->text() == "[" + label + "]";
    }
    return {{"editor",view.metaObject()->className()}, {"privateEditor",privateEditor},
            {"moves",witness.moves}, {"ups",witness.releases}, {"stopped",stop.stopped}, {"typed",typed},
            {"released",released}, {"type",sameType}, {"queued",queued}, {"attempts",attempts},
            {"draftSafe",draftSafe}, {"userCommit",userCommit}, {"mode",mode}, {"ready",ready}, {"staged",staged},
            {"marked",changed}, {"untouched",untouched}, {"others",others}, {"stable",preserved},
            {"native",ordinary}, {"pressed",nativePress}, {"notices",notifications}, {"foreign",foreign},
            {"history",history}, {"indices",indices}, {"nested",nested}, {"remapped",remapped}};
}

// 将主端按下、拖选和释放与第二路点击交错。记录每个原生选择端点和焦点变化供进程外对照。
template<class View>
QJsonObject overlap(const QString &order) {
    QStandardItemModel source;
    for (int i = 0; i < 6; ++i)
        source.appendRow(new QStandardItem("cell-" + QString::number(i)));
    View view;
    view.setObjectName("trial");
    view.resize(340, 285);
    view.setModel(&source);
    view.setSelectionMode(QAbstractItemView::ExtendedSelection);
    view.setDragEnabled(false);
    view.show();
    view.setCurrentIndex(source.index(0,0));
    view.setFocus();
    QApplication::processEvents();
    const auto start = view.visualRect(source.index(1,0)).center();
    const auto end = view.visualRect(source.index(2,0)).center();
    const auto work = view.visualRect(source.index(4,0)).center();
    int presses = 0, releases = 0, selections = 0, transitions = 0, changes = 0;
    auto *selection = view.selectionModel();
    const auto focus = QApplication::focusWidget();
    const auto p = QObject::connect(&view, &QAbstractItemView::pressed, &view, [&] { ++presses; });
    const auto r = QObject::connect(&view, &QAbstractItemView::clicked, &view, [&] { ++releases; });
    const auto s = QObject::connect(selection, &QItemSelectionModel::selectionChanged, &view, [&] { ++selections; });
    const auto c = QObject::connect(selection, &QItemSelectionModel::currentChanged, &view, [&] { ++transitions; });
    const auto d = QObject::connect(&source, &QAbstractItemModel::dataChanged, &view, [&] { ++changes; });
    QStringList trace;
    auto snapshot = [&] {
        QApplication::processEvents();
        QString picked;
        for (int i = 0; i < source.rowCount(); ++i)
            if (selection->isSelected(source.index(i,0))) picked.append(QString::number(i));
        trace.append(QString("%1-%2-%3-%4-%5-%6-%7").arg(view.currentIndex().row()).arg(picked)
                     .arg(presses).arg(releases).arg(selections).arg(transitions).arg(focus == QApplication::focusWidget()));
    };
    send(view, start, true, true);
    snapshot();
    if (order != "control") send(view, work, true);
    snapshot();
    QMouseEvent drag(QEvent::MouseMove, end, end, view.viewport()->mapToGlobal(end),
                     Qt::NoButton, Qt::LeftButton, Qt::NoModifier, Qt::MouseEventNotSynthesized);
    QApplication::sendEvent(view.viewport(), &drag);
    snapshot();
    if (order == "peer_first") {
        send(view, work, false);
        settle();
    }
    snapshot();
    const bool whileHeld = source.item(4)->text() == "[cell-4]";
    send(view, end, false, true);
    snapshot();
    if (order == "user_first") {
        send(view, work, false);
        settle();
    }
    snapshot();
    for (const auto &connection : {p,r,s,c,d}) QObject::disconnect(connection);
    bool others = true;
    for (int i : {0,1,2,3,5}) others &= source.item(i)->text() == "cell-" + QString::number(i);
    return {{"editor", view.metaObject()->className()}, {"order",order}, {"trace",trace.join("|")},
            {"pair",selection->isSelected(source.index(1,0)) && selection->isSelected(source.index(2,0))
                    && selection->selectedIndexes().size() == 2},
            {"changes",changes}, {"held",whileHeld}, {"marked",source.item(4)->text() == "[cell-4]"},
            {"others",others}};
}

inline QJsonArray drags() {
    QJsonArray rows;
    for (const auto mode : {"control","peer_first","user_first"}) {
        rows.append(overlap<QTableView>(mode));
        rows.append(overlap<QTreeView>(mode));
    }
    return rows;
}

// 控件或作品先于事件队列重建。检查旧输入不能穿过新绑定，随后一次新按下仍然有效。
template<class View>
QJsonObject lifetime(const QString &mode) {
    QStandardItemModel model, alternate;
    auto populate = [](QStandardItemModel &data) {
        for (const auto &word : {"main","peer","twin"})
            data.appendRow(new QStandardItem(word));
    };
    populate(model);
    populate(alternate);
    QIdentityProxyModel proxy;
    proxy.setSourceModel(&model);
    std::unique_ptr<View> view;
    auto create = [&] {
        view.reset(new View);
        view->resize(280, 235);
        view->setObjectName("trial");
        view->setModel(&proxy);
        view->show();
        view->setCurrentIndex(proxy.index(0,0));
        view->setFocus();
        QApplication::processEvents();
    };
    create();
    auto point = [&] { return view->visualRect(proxy.index(1,0)).center(); };
    const auto hit = point();
    send(*view, hit, true);
    if (mode != "held") send(*view, hit, false);
    if (mode == "reset") {
        model.clear();
        populate(model);
    } else if (mode == "proxy") {
        proxy.setSourceModel(&alternate);
        proxy.setSourceModel(&model);
    } else if (mode == "view" || mode == "held") {
        view.reset();
        create();
    } else if (mode == "rebind") {
        view->setModel(&alternate);
        view->setModel(&proxy);
    }
    settle();
    const bool safe = model.item(1)->text() == "peer" && alternate.item(1)->text() == "peer";
    view->setCurrentIndex(proxy.index(0,0));
    // 用真实的外层事件循环送达下一对输入，防止只在事件循环启动前才有成功路径。
    const auto next = point();
    QEventLoop outer;
    int delivered = 0;
    QTimer::singleShot(0, &outer, [&] {
        delivered = QThread::currentThread()->loopLevel();
        send(*view, next, true);
        send(*view, next, false);
        QTimer::singleShot(8, &outer, &QEventLoop::quit);
    });
    outer.exec();
    return {{"editor",view->metaObject()->className()}, {"mode",mode}, {"safe",safe}, {"level",delivered},
            {"fresh",model.item(1)->text() == "[peer]"}, {"other",alternate.item(1)->text() == "peer"},
            {"row",view->currentIndex().row()}};
}

inline QJsonArray lifetimes() {
    QJsonArray rows;
    for (const auto mode : {"view","held","reset","proxy","rebind"}) {
        rows.append(lifetime<QTableView>(mode));
        rows.append(lifetime<QTreeView>(mode));
    }
    return rows;
}

// 原生负对照。只发布背景角色变化，按源行与代理行分别核验影响范围。
template<class View>
QJsonObject refresh(bool sorted, bool hidden) {
    QStandardItemModel model;
    const int ranks[] = {1, 3, 0, 2};
    for (int i = 0; i < 4; ++i) {
        auto *item = new QStandardItem(QString("row-%1").arg(i));
        item->setData(ranks[i], Qt::UserRole + 1);
        model.appendRow(item);
    }
    QSortFilterProxyModel proxy;
    proxy.setSourceModel(&model);
    proxy.setSortRole(Qt::UserRole + 1);
    if (sorted) proxy.sort(0);
    View view;
    view.resize(260,245);
    view.setModel(&proxy);
    view.show();
    QApplication::processEvents();
    if (hidden) view.hide();
    const auto user = proxy.mapFromSource(model.index(0,0));
    view.openPersistentEditor(user);
    auto *editor = qobject_cast<QLineEdit *>(view.indexWidget(user));
    if (!editor) return {{"error","editor unavailable"}};
    editor->selectAll();
    editor->insert("draft");
    int first = -1, last = -1;
    auto observer = QObject::connect(&proxy, &QAbstractItemModel::dataChanged, &view,
                                     [&](const QModelIndex &a, const QModelIndex &b) {
        first = a.row();
        last = b.row();
    });
    const bool ready = editor->text() == "draft" && editor->isModified();
    emit model.dataChanged(model.index(1,0), model.index(2,0), {Qt::BackgroundRole});
    const bool lost = editor->text() == "row-0" && !editor->isModified();
    const bool preserved = editor->text() == "draft" && editor->isModified();
    QObject::disconnect(observer);
    return {{"editor",view.metaObject()->className()}, {"sorted",sorted}, {"hidden",hidden},
            {"ready",ready}, {"lost",lost}, {"preserved",preserved}, {"first",first}, {"last",last},
            {"user",user.row()}, {"unchanged",model.index(0,0).data().toString() == "row-0"}};
}

inline QJsonArray refreshes() {
    QJsonArray rows;
    for (bool sorted : {false,true}) for (bool hidden : {false,true}) {
        rows.append(refresh<QTreeView>(sorted, hidden));
        rows.append(refresh<QTableView>(sorted, hidden));
    }
    return rows;
}

// 覆盖反方向重入。主端在 push 或 undo 的 dataChanged 内推进队列，测试模型只记录并拒绝
// 第二路的嵌套写入尝试，确保测试本身不会向执行中的原生栈再次 push。
template<class View>
QJsonObject reverseEntry(const QString &pump, bool undo) {
    Document model;
    model.appendRow(new QStandardItem("user"));
    model.appendRow(new QStandardItem("target"));
    if (undo) model.setData(model.index(0,0), "edited", Qt::EditRole);
    View view;
    view.setObjectName("trial");
    view.resize(300, 245);
    view.setModel(&model);
    view.show();
    view.setCurrentIndex(model.index(0,0));
    view.setFocus();
    QApplication::processEvents();
    const auto hit = view.visualRect(model.index(1,0)).center();
    int inside = 0;
    auto listener = QObject::connect(&model, &QAbstractItemModel::dataChanged, &view, [&](QModelIndex first) {
        if (!model.applying || first.row() != 0) return;
        ++inside;
        if (pump == "loop") {
            QEventLoop nested;
            QTimer::singleShot(5, &nested, &QEventLoop::quit);
            nested.exec();
        } else if (pump == "wait") {
            QTimer wake;
            wake.start(5);
            // 多次推进，避免仅清空已有事件就返回，未实际进入等待。
            for (int i = 0; i < 3; ++i) QApplication::processEvents(QEventLoop::WaitForMoreEvents);
        } else QApplication::processEvents();
    });
    QEventLoop outer;
    QTimer::singleShot(0, &view, [&] {
        send(view, hit, true);
        send(view, hit, false);
        if (undo) model.history.undo();
        else model.setData(model.index(0,0), "edited", Qt::EditRole);
        QTimer::singleShot(5, &outer, &QEventLoop::quit);
    });
    outer.exec();
    QObject::disconnect(listener);
    bool history = model.history.count() == 1 && model.history.index() == int(!undo)
                   && model.item(0)->text() == (undo ? "user" : "edited");
    if (!undo) model.history.undo();
    history &= model.item(0)->text() == "user" && model.history.index() == 0;
    model.history.redo();
    history &= model.item(0)->text() == "edited" && model.history.index() == 1 && model.item(1)->text() == "target";
    return {{"editor",view.metaObject()->className()}, {"pump",pump}, {"undo",undo}, {"pumps",inside},
            {"history",history}, {"reentered",model.reentered}, {"attempts",model.attempts}};
}

inline QJsonArray reversals() {
    QJsonArray rows;
    for (bool undo : {false,true}) {
        for (const auto pump : {"poll", "loop", "wait"}) {
            rows.append(reverseEntry<QTableView>(pump, undo));
            rows.append(reverseEntry<QTreeView>(pump, undo));
        }
    }
    return rows;
}

// 相反的排序与不同的视图类共用同一批条件。具体判据留给进程外核验器。
inline QJsonArray trials() {
    QJsonArray rows;
    for (const auto mode : {"normal", "sort", "draft", "target_draft", "selected", "takeover", "aba",
                            "unrelated", "locked", "readonly", "nested", "history", "redo", "macro",
                            "veto", "outside", "ordinary", "broad", "hidden_draft", "late_draft", "late_takeover",
                            "late_hide", "late_name", "replace", "motion", "escape", "number", "withdraw",
                            "late_stop", "detached_redo", "limit", "ambiguous"}) {
        rows.append(run<QTableView, QTreeView>(mode, false));
        rows.append(run<QTreeView, QTableView>(mode, true));
    }
    return rows;
}

}
