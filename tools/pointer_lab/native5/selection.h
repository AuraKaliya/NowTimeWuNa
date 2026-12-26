// 自有离屏场景。原生选区始终属于主端，虚拟工具维护独立成员和捕获。
enum class SelectionMode { UnguardedCtrl, GuardedPlain, GuardedCtrl, MoveOnly };

struct SelectionScope {
    QGraphicsItem *writing = nullptr;
    bool protect = false, stable = true;
    int positionVetoes = 0, selectionVetoes = 0, observed = 0, leakedWrites = 0;
    std::function<bool()> observe;
};

// 可复用的图元写入边界。不得重写鼠标处理器，位置只由 Qt 原生工具求得。
template<class Shape>
struct Guarded : Shape {
    SelectionScope &scope;
    explicit Guarded(SelectionScope &s) : Shape(0, 0, 40, 40), scope(s) {}

    QVariant itemChange(QGraphicsItem::GraphicsItemChange kind, const QVariant &value) override {
        if (scope.writing) {
            // 观察同步回调中的真实选区，避免漏掉先换后还造成的短暂不一致。
            ++scope.observed;
            scope.stable &= scope.observe();
            if (kind == QGraphicsItem::ItemSelectedHasChanged ||
                (kind == QGraphicsItem::ItemPositionHasChanged && this != scope.writing))
                ++scope.leakedWrites;
            if (scope.protect && kind == QGraphicsItem::ItemSelectedChange) {
                ++scope.selectionVetoes;
                return this->isSelected();
            }
            if (scope.protect && kind == QGraphicsItem::ItemPositionChange && this != scope.writing) {
                ++scope.positionVetoes;
                return this->pos();
            }
        }
        return Shape::itemChange(kind, value);
    }
};

// 首先由视口产生原生多选，随后交错两个手势，检查中间帧和先释放后的剩余手势。
QJsonObject selectedTrial(SelectionMode mode, bool pair, bool userFirst, bool releaseUser) {
    SelectionScope scope;
    scope.protect = mode != SelectionMode::UnguardedCtrl;
    const bool control = mode == SelectionMode::UnguardedCtrl || mode == SelectionMode::GuardedCtrl;
    const bool mixed = mode == SelectionMode::MoveOnly;
    QGraphicsScene scene(0, 0, 420, 250);
    QGraphicsView view(&scene);
    const QPointF initial[]{ {40, 30}, {250, 30}, {40, 140}, {250, 140} };
    QGraphicsItem *items[4];
    auto *watch = new Witness;
    scene.addItem(watch);
    for (int i = 0; i < 4; ++i) {
        if (i < 2) items[i] = new Guarded<QGraphicsRectItem>(scope);
        else items[i] = new Guarded<QGraphicsEllipseItem>(scope);
        auto *item = items[i];
        scene.addItem(item);
        item->setFlags(QGraphicsItem::ItemIsMovable | QGraphicsItem::ItemIsSelectable |
                       QGraphicsItem::ItemSendsGeometryChanges | QGraphicsItem::ItemIsFocusable);
        item->setPos(initial[i]);
        item->installSceneEventFilter(watch);
    }
    view.resize(460, 290);
    view.show();
    QApplication::processEvents();
    auto eventAt = [&](QPointF p, Phase phase, bool ctrl) {
        const auto pos = view.mapFromScene(p + QPointF(20, 20));
        return QMouseEvent(ordinary[phase], pos, view.viewport()->mapToGlobal(pos),
            phase == Move ? Qt::NoButton : Qt::LeftButton,
            phase == Up ? Qt::NoButton : Qt::LeftButton, ctrl ? Qt::ControlModifier : Qt::NoModifier);
    };
    for (int which : {2, 0}) {
        for (auto phase : {Down, Up}) {
            auto event = eventAt(initial[which], phase, which == 0);
            QApplication::sendEvent(view.viewport(), &event);
        }
    }
    auto *keyboard = QApplication::focusWidget();
    auto intact = [&] {
        const auto list = scene.selectedItems();
        return list.size() == 2 && list.contains(items[0]) && list.contains(items[2])
            && items[0]->isSelected() && items[2]->isSelected() && !items[1]->isSelected()
            && !items[3]->isSelected() && scene.focusItem() == items[0]
            && QApplication::focusWidget() == keyboard;
    };
    const bool ready = keyboard && intact();
    bool selected = ready, delivered = true, captured = true, positions = true, held[2]{}, lostIndex = false;
    bool partial = false;
    scope.observe = [&] {
        // 多成员依次交付。若同步观察者能读到成员位移不一致，便不能宣称一次原子事务。
        partial |= pair && (items[1]->pos() - initial[1]) != (items[3]->pos() - initial[3]);
        return intact() && scene.mouseGrabberItem() == (held[0] ? items[0] : nullptr);
    };
    int changes = 0, focusChanges = 0;
    QObject observer;
    QObject::connect(&scene, &QGraphicsScene::selectionChanged, &observer, [&] { ++changes; });
    QObject::connect(&scene, &QGraphicsScene::focusItemChanged, &observer, [&] { ++focusChanges; });
    VirtualDrag b(scene, false), d(scene, false);
    const int first = userFirst ? 0 : 1, release = releaseUser ? 0 : 1;
    const Step sequence[] = {
        {first, Down, 0}, {first, Move, 1}, {1-first, Down, 0}, {1-first, Move, 1},
        {first, Move, 2}, {1-first, Move, 2}, {release, Up, 2}, {1-release, Move, 3}, {1-release, Up, 3}
    };
    QPointF displacement[2];
    for (auto step : sequence) {
        const int actor = step.actor;
        // 未保护的双成员分派会重复带动主端图元。首步仍须让后续按下落在原图元上。
        displacement[actor] = actor ? QPointF(0, 8 * step.distance) : QPointF(16 * step.distance, 0);
        auto event = eventAt(initial[actor] + displacement[actor], step.phase, actor && control);
        held[actor] = step.phase != Up;
        auto received = [&](int member) {
            return watch->count == 1 && watch->receiver == items[member] && watch->phase == directed[step.phase]
                && watch->press == initial[actor] + QPointF(20, 20) && watch->scenePos == view.mapToScene(event.pos())
                && watch->button == event.button() && watch->buttons == event.buttons()
                && watch->modifiers == event.modifiers();
        };
        watch->count = 0;
        if (!actor) {
            QApplication::sendEvent(view.viewport(), &event);
            delivered &= received(0);
        } else {
            if (step.phase == Down) delivered &= view.itemAt(event.pos()) == items[1];
            // 每个虚拟成员保留自己的原生移动基准。输入、修饰键与按下点完全一致。
            for (int i = 1; i <= (pair ? 3 : 1); i += 2) {
                watch->count = 0;
                scope.writing = items[i];
                delivered &= (i == 1 ? b : d).deliver(view, event, step.phase, true, items[i], mixed);
                scope.writing = nullptr;
                delivered &= (mixed && step.phase != Move) ? watch->count == 0 : received(i);
            }
        }
        QApplication::processEvents();
        selected &= intact();
        lostIndex |= items[0]->isSelected() && items[2]->isSelected() && scene.selectedItems().isEmpty();
        captured &= scene.mouseGrabberItem() == (held[0] ? items[0] : nullptr)
                 && b.held == (held[1] ? items[1] : nullptr) && d.held == (pair && held[1] ? items[3] : nullptr);
        for (int i = 0; i < 4; ++i)
            positions &= items[i]->pos() == initial[i] + (i == 3 && !pair ? QPointF() : displacement[i % 2]);
    }
    const bool cleared = sceneAnchors(scene).empty() && b.local.empty() && d.local.empty();
    const bool passed = selected && !changes && !focusChanges && positions && delivered && captured
                     && cleared && scope.stable && scope.observed && !scope.leakedWrites;
    for (auto item : items) item->removeSceneEventFilter(watch);
    return {{"pair", pair}, {"ready", ready}, {"passed", passed}, {"positions", positions}, {"selection_focus", selected},
            {"index_lost", lostIndex}, {"leaked_writes", scope.leakedWrites}, {"partial_visible", partial},
            {"received", delivered}, {"captured", captured}, {"cleared", cleared},
            {"selection_changes", changes}, {"focus_changes", focusChanges}, {"callbacks_stable", scope.stable},
            {"position_vetoes", scope.positionVetoes}, {"selection_vetoes", scope.selectionVetoes}};
}

// 每条路线的判据独立。保留原生 Ctrl 未保护及普通按下清空场景索引两个反例。
QJsonObject selectionCases(bool &valid) {
    QJsonObject groups;
    const char *names[] = {"unguarded_ctrl", "guarded_plain", "guarded_ctrl", "move_only"};
    for (auto mode : {SelectionMode::UnguardedCtrl, SelectionMode::GuardedPlain,
                      SelectionMode::GuardedCtrl, SelectionMode::MoveOnly}) {
        int passed = 0;
        QJsonArray examples;
        for (bool pair : {false, true}) for (bool first : {true, false}) for (bool release : {true, false}) {
            auto r = selectedTrial(mode, pair, first, release);
            if (first && release) examples.append(r);
            passed += r["passed"].toBool();
            valid &= r["ready"].toBool() && r["received"].toBool() && r["captured"].toBool() && r["cleared"].toBool();
            if (mode == SelectionMode::UnguardedCtrl)
                valid &= !r["positions"].toBool() && !r["selection_focus"].toBool() && r["leaked_writes"].toInt() > 0;
            else if (mode == SelectionMode::GuardedPlain)
                valid &= r["index_lost"].toBool() && r["selection_changes"].toInt(-1) == 0
                      && !r["selection_focus"].toBool() && !r["callbacks_stable"].toBool();
            else
                valid &= r["passed"].toBool() && r["position_vetoes"].toInt() > 0 && r["selection_vetoes"].toInt() > 0
                      && r["partial_visible"].toBool() == pair;
        }
        groups.insert(names[int(mode)], QJsonObject{{"passed", passed}, {"total", 8}, {"examples", examples}});
    }
    return groups;
}
