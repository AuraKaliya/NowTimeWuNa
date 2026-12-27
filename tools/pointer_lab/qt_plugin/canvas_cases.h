// 自有合成作品。宿主只使用标准图元与原生事件，不引用启动插件，不传递目标指针或历史对象。
#pragma once
#include <QAbstractTextDocumentLayout>
#include <QGraphicsScene>
#include <QGraphicsTextItem>
#include <QGraphicsView>
#include <QEventLoop>
#include <QImage>
#include <QFontDatabase>
#include <QPainter>
#include <QPointer>
#include <QTimer>
#include <vector>

namespace Canvas {

// 只数真正进入视口的第二路事件，原生按下、移动和释放仍交给视图。
class Witness final : public QObject {
public:
    int received = 0;
    bool eventFilter(QObject *, QEvent *event) override {
        if ((event->type() == QEvent::MouseButtonPress || event->type() == QEvent::MouseMove ||
             event->type() == QEvent::MouseButtonRelease) &&
            static_cast<QMouseEvent *>(event)->source() == Qt::MouseEventSynthesizedByApplication)
            ++received;
        return false;
    }
};

inline void mouse(QGraphicsView &view, QPoint p, QEvent::Type type, bool user = false) {
    QMouseEvent ev(type, p, p, view.viewport()->mapToGlobal(p),
                   type == QEvent::MouseMove ? Qt::NoButton : Qt::LeftButton,
                   type == QEvent::MouseButtonRelease ? Qt::NoButton : Qt::LeftButton, Qt::NoModifier,
                   user ? Qt::MouseEventNotSynthesized : Qt::MouseEventSynthesizedByApplication);
    QApplication::sendEvent(view.viewport(), &ev);
}

// 由原生行排版正向计算光标位置。给接收方的只有视口内坐标。
inline QPoint at(QGraphicsView &view, QGraphicsTextItem *text, int offset) {
    const auto block = text->document()->findBlock(offset);
    if (!block.isValid() || !block.layout()) return QPoint(-1, -1);
    const int inBlock = offset - block.position();
    const auto line = block.layout()->lineForTextPosition(inBlock);
    if (!line.isValid()) return QPoint(-1, -1);
    const auto p = block.layout()->position() + QPointF(line.cursorToX(inBlock), line.y() + line.height()/2);
    return view.mapFromScene(text->mapToScene(p));
}

inline QTextCursor span(QTextDocument *doc, int a, int b) {
    QTextCursor cur(doc);
    cur.setPosition(a);
    cur.setPosition(b, QTextCursor::KeepAnchor);
    return cur;
}

// 检查每个字符的全部格式，含原有混合字形。避免只比较纯文本或一次通知。
inline std::vector<QTextCharFormat> formats(QTextDocument *doc) {
    std::vector<QTextCharFormat> values;
    for (int i = 0; i + 1 < doc->characterCount(); ++i)
        values.push_back(span(doc, i, i+1).charFormat());
    return values;
}

inline std::vector<qreal> geometry(QGraphicsTextItem *text) {
    const auto r = text->sceneBoundingRect();
    std::vector<qreal> result{r.x(), r.y(), r.width(), r.height()};
    for (auto block = text->document()->begin(); block.isValid(); block = block.next()) {
        auto *layout = block.layout();
        for (int i = 0; i < layout->lineCount(); ++i) {
            const auto line = layout->lineAt(i);
            result.push_back(line.textStart());
            result.push_back(line.textLength());
            result.push_back(line.naturalTextWidth());
            result.push_back(line.y());
            for (int p = line.textStart(); p <= line.textStart() + line.textLength(); ++p)
                if (layout->isValidCursorPosition(p)) result.push_back(line.cursorToX(p));
        }
    }
    return result;
}

// 直接在内存绘制合成场景。仅记录目标颜色的像素数量，不读取屏幕或保存图像。
inline int ink(QGraphicsScene &scene, QRectF area) {
    QImage result(640, 320, QImage::Format_RGB32);
    result.fill(Qt::white);
    QPainter painter(&result);
    scene.render(&painter, QRectF(result.rect()), area);
    painter.end();
    int count = 0;
    for (int y = 0; y < result.height(); ++y) {
        auto *line = reinterpret_cast<const QRgb *>(result.constScanLine(y));
        for (int x = 0; x < result.width(); ++x) count += line[x] == qRgb(28, 112, 191);
    }
    return count;
}

inline void settle() {
    QEventLoop loop;
    QTimer::singleShot(8, &loop, &QEventLoop::quit);
    loop.exec();
}

inline QJsonObject trial(const QString &mode, bool rotated) {
    QGraphicsScene scene, away;
    scene.setSceneRect(0, 0, 540, 300);
    auto *main = scene.addRect(QRectF(0, 0, 45, 30));
    auto *mate = scene.addRect(QRectF(0, 0, 30, 24));
    main->setPos(45, 50);
    mate->setPos(55, 130);
    for (auto *item : {main, mate}) {
        item->setFlags(QGraphicsItem::ItemIsSelectable | QGraphicsItem::ItemIsMovable);
        item->setSelected(true);
    }
    const QString phrase = mode == "spacing" ? QStringLiteral("April  stone")
            : rotated ? QStringLiteral("cafe\u0301  blue river") : QStringLiteral("violet  stone");
    const QString source = QStringLiteral("lead  ") + phrase + QStringLiteral("  tail");
    const int low = 6, high = low + phrase.size();
    QFont font("Arial");
    font.setPixelSize(18);
    auto *target = scene.addText(source, font);
    auto *other = scene.addText(source, font);
    for (auto *text : {target, other}) {
        text->setFlag(QGraphicsItem::ItemIsSelectable);
        text->setTextInteractionFlags(Qt::TextEditorInteraction);
    }
    target->setPos(182, 110);
    target->setTextWidth(rotated ? 148 : 310);
    target->setRotation(rotated ? -9 : 0);
    other->setPos(170, 230);
    auto *doc = target->document();
    QTextCharFormat strong;
    strong.setFontWeight(QFont::Bold);
    span(doc, low+1, low+3).mergeCharFormat(strong);
    doc->clearUndoRedoStacks();
    const auto raw = formats(doc);
    target->setTextCursor(span(doc, 4, 1));
    other->setTextCursor(span(other->document(), 3, 1));

    QWidget surface;
    QGraphicsView view(&scene, &surface), peer(&scene, &surface), hidden(&away);
    surface.resize(1190, 375);
    view.setGeometry(0, 0, 590, 370);
    peer.setGeometry(595, 0, 590, 370);
    if (rotated) view.setTransform(QTransform().rotate(6).scale(0.91, 1.06));
    peer.setTransform(QTransform().rotate(-4).scale(0.88, 0.93));
    view.setObjectName(mode == "outside" ? "other" : "trial");
    peer.setObjectName("trial");
    surface.show();
    view.setFocus();
    QApplication::processEvents();
    Witness witness;
    view.viewport()->installEventFilter(&witness);
    peer.viewport()->installEventFilter(&witness);

    // 由用户操作产生可见的历史边界。冷启动和已打开的编辑块另作负对照。
    const bool cold = mode == "cold";
    QTextCharFormat existing;
    existing.setFontItalic(true);
    if (!cold) span(doc, 0, 3).mergeCharFormat(existing);
    if (mode == "replayed") {
        doc->undo();
        doc->redo();
    }
    if (mode == "redo") {
        span(doc, high, high).insertText("!");
        doc->undo();
    }
    doc->setModified(false);
    if (mode == "locked") target->setTextInteractionFlags(Qt::TextSelectableByMouse);
    if (mode == "caret") target->setTextCursor(span(doc, high, high));
    if (mode == "overlap") target->setTextCursor(span(doc, high + 1, low + 1));
    if (mode == "selected") target->setSelected(true);
    if (mode == "preedit") {
        doc->begin().layout()->setPreeditArea(low + 1, "pending");
        doc->markContentsDirty(0, doc->characterCount());
    }
    if (mode == "focus") scene.setFocusItem(target);
    if (mode == "alias") {
        auto *second = scene.addText("");
        second->setPos(5, 285);
        second->setDocument(doc);
    }
    if (mode == "away") away.addText("")->setDocument(doc);
    QTextEdit shared;
    if (mode == "widget") shared.setDocument(doc);
    const bool typing = mode == "typing";
    if (typing) scene.setFocusItem(other);
    settle();

    const bool control = mode == "control" || mode == "early";
    const bool early = mode == "early" || mode == "after";
    const bool rebuild = mode == "rebuild";
    const bool drag = control || rebuild || mode == "held" || mode == "after"
                      || mode == "other_view" || mode == "cross" || mode == "withdraw";
    auto &entry = mode == "other_view" || rebuild ? peer : view;
    const auto a = at(entry, target, rotated ? high : low);
    const auto b = at(entry, target, rotated ? low : high);
    const auto mid = at(entry, target, low + 6);
    const auto from = view.mapFromScene(main->mapToScene(QPointF(17, 14)));
    const auto firstMove = from + QPoint(25, 12);
    const auto secondMove = from + QPoint(44, 26);
    const auto before = formats(doc);
    auto expected = before;
    for (int i = low; i < high; ++i) expected[i].setForeground(QColor(28, 112, 191));
    const auto shape = geometry(target);
    const auto region = target->sceneBoundingRect();
    const auto oldInk = ink(scene, region);
    const int past = doc->availableUndoSteps();
    const int version = doc->revision();
    bool ready = entry.itemAt(a) == target && entry.itemAt(b) == target && entry.itemAt(mid) == target
                 && view.itemAt(from) == main && (past > 0) != cold && view.hasFocus();
    if (drag) mouse(view, from, QEvent::MouseButtonPress, true);
    settle();
    const auto user = target->textCursor();
    const auto previous = other->textCursor();
    const auto focus = scene.focusItem();
    const auto keyboard = QApplication::focusWidget();
    const auto choices = scene.selectedItems();
    auto intact = [&] {
        const auto now = target->textCursor();
        return now.anchor() == user.anchor() && now.position() == user.position()
            && now.charFormat() == user.charFormat() && QApplication::focusWidget() == keyboard
            && scene.focusItem() == focus && scene.selectedItems().toSet() == choices.toSet();
    };
    auto unchanged = [&] {
        return formats(doc) == before && doc->toPlainText() == source;
    };
    QStringList path;
    auto sample = [&] {
        const auto p = main->pos(), q = mate->pos();
        path.append(QString("%1,%2,%3,%4,%5,%6,%7").arg(p.x()).arg(p.y()).arg(q.x()).arg(q.y())
                    .arg(scene.mouseGrabberItem() == main).arg(scene.selectedItems().size()).arg(view.hasFocus()));
    };
    sample();
    int notifications = 0, commands = 0;
    bool stable = true, held = false, intervened = false;
    auto corrected = expected;
    corrected[low].setForeground(QColor(191, 55, 74));
    const auto onText = QObject::connect(doc, &QTextDocument::contentsChanged, &surface, [&] {
        ++notifications;
        stable &= intact();
        held |= scene.mouseGrabberItem() == main;
        // 宿主在第二路发布时同步接管首字符，末字符仍为预期色。避免递归触发。
        if (mode == "override" && !intervened) {
            intervened = true;
            QTextCharFormat correction;
            correction.setForeground(QColor(191, 55, 74));
            span(doc, low, low+1).mergeCharFormat(correction);
        }
    });
    const auto onCommand = QObject::connect(doc, &QTextDocument::undoCommandAdded, &surface, [&] { ++commands; });
    QTextCursor external(doc);
    const bool open = mode == "open" || mode == "join" || mode == "late_open";
    if (mode == "open") external.beginEditBlock();
    if (mode == "join") external.joinPreviousEditBlock();
    if (!control) mouse(entry, a, QEvent::MouseButtonPress, mode == "ordinary");
    sample();
    if (drag) mouse(view, firstMove, QEvent::MouseMove, true);
    if (mode == "withdraw") entry.setObjectName("elsewhere");
    if (rebuild) {
        peer.setViewport(new QWidget);
        view.setObjectName("elsewhere");
    }
    auto &ending = rebuild ? view : mode == "cross" ? peer : entry;
    if (!control) mouse(ending, mid, QEvent::MouseMove, mode == "ordinary");
    if (typing) {
        QKeyEvent key(QEvent::KeyPress, Qt::Key_X, Qt::NoModifier, "x");
        QApplication::sendEvent(view.viewport(), &key);
    }
    sample();
    if (early) mouse(view, firstMove, QEvent::MouseButtonRelease, true);
    if (!control) mouse(ending, b, QEvent::MouseButtonRelease, mode == "ordinary");
    const bool deferred = notifications == 0 && unchanged();
    if (mode == "late_open") external.beginEditBlock();
    if (mode == "takeover") {
        target->setSelected(true);
        target->setSelected(false);
    }
    if (mode == "late_focus") {
        scene.setFocusItem(target);
        scene.clearFocus();
    }
    if (mode == "late_cursor") {
        target->setTextCursor(span(doc, low, high));
        target->setTextCursor(user);
    }
    if (mode == "move") {
        target->moveBy(1, 0);
        target->moveBy(-1, 0);
    }
    if (mode == "late_alias") away.addText("")->setDocument(doc);
    if (mode == "unmounted") {
        hidden.setScene(nullptr);
        auto *newPeer = away.addText("");
        newPeer->setDocument(doc);
        newPeer->setTextCursor(span(doc, low, high));
        ready &= newPeer->textCursor().hasSelection() && away.views().isEmpty();
    }
    if (mode == "grab") {
        target->grabMouse();
        ready &= scene.mouseGrabberItem() == target;
        target->ungrabMouse();
        ready &= scene.mouseGrabberItem() == nullptr;
    }
    if (mode == "no_change") {
        // 用户在等待期间刷新了目标区域，但没有改动文字。
        target->update();
    }
    if (mode == "late_view") view.setTransform(QTransform::fromScale(1.13, 0.96));
    if (mode == "detach") {
        scene.removeItem(target);
        scene.addItem(target);
    }
    if (mode == "escape") {
        QKeyEvent key(QEvent::KeyPress, Qt::Key_Escape, Qt::NoModifier);
        QApplication::sendEvent(view.viewport(), &key);
    }
    if (mode == "obstruct") {
        auto *cover = scene.addRect(region);
        cover->setZValue(5);
    }
    settle();
    sample();
    if (drag && !early) mouse(view, secondMove, QEvent::MouseMove, true);
    sample();
    if (drag && !early) mouse(view, secondMove, QEvent::MouseButtonRelease, true);
    sample();
    QObject::disconnect(onText);
    QObject::disconnect(onCommand);
    const bool partial = intervened && formats(doc) == corrected;
    bool retryChanged = false;
    if (partial) {
        // 结果不完整时，后续同一请求不能覆盖主端纠正，检查原生历史也没有额外入栈。
        const auto steps = doc->availableUndoSteps();
        const auto observed = doc->revision();
        mouse(entry, a, QEvent::MouseButtonPress);
        mouse(entry, mid, QEvent::MouseMove);
        mouse(entry, b, QEvent::MouseButtonRelease);
        settle();
        retryChanged = doc->revision() != observed || doc->availableUndoSteps() != steps || formats(doc) != corrected;
    }
    const int revisionDelta = doc->revision() - version;
    const bool marked = formats(doc) == expected && doc->toPlainText() == source;
    const bool pristine = unchanged();
    const bool preserved = stable && intact();
    const auto delta = ink(scene, region) - oldInk;
    const auto otherCursor = other->textCursor();
    const bool sibling = typing ? other->toPlainText() == source.left(1) + "x" + source.mid(3)
        : other->toPlainText() == source && otherCursor.position() == previous.position()
          && otherCursor.anchor() == previous.anchor();
    const bool moved = main->pos() != QPointF(45,50) && mate->pos() - main->pos() == QPointF(10,80);
    const auto currentShape = geometry(target);
    const bool layout = currentShape == shape;
    QStringList differences;
    if (!layout && currentShape.size() == shape.size()) {
        for (size_t i = 0; i < shape.size(); ++i)
            if (shape[i] != currentShape[i]) differences << QString("%1=%2/%3").arg(int(i)).arg(shape[i]).arg(currentShape[i]);
    }
    const bool ownerTyped = typing && other->toPlainText() == source.left(1) + "x" + source.mid(3);
    const bool diverted = typing && other->toPlainText() == source && doc->toPlainText() != source
                       && doc->toPlainText().contains("x");
    const bool composition = doc->begin().layout()->preeditAreaText() == "pending";
    const int firstLines = doc->begin().layout()->lineCount();
    bool history = true, shift = false, serial = false;
    if (mode == "serial" && marked) {
        // 连续两次使用独立工具。首笔通过读回之后，第二笔仍需真实发生并可单独撤销。
        auto both = expected;
        for (int i = high + 2; i < high + 5; ++i) both[i].setForeground(QColor(28, 112, 191));
        const int stamp = doc->revision();
        mouse(entry, at(entry, target, high + 2), QEvent::MouseButtonPress);
        mouse(entry, at(entry, target, high + 4), QEvent::MouseMove);
        mouse(entry, at(entry, target, high + 5), QEvent::MouseButtonRelease);
        settle();
        serial = doc->revision() == stamp + 1 && formats(doc) == both && intact() && geometry(target) == shape;
        if (serial) {
            doc->undo();
            serial &= formats(doc) == expected;
            doc->redo();
            serial &= formats(doc) == both;
        }
    }
    int replay = 0;
    if (open) {
        external.movePosition(QTextCursor::End);
        external.insertText("!");
        external.endEditBlock();
        doc->undo();
        history = doc->toPlainText() == source && (mode == "join" ?
                  formats(doc) == raw && !doc->isUndoAvailable() : unchanged() && !doc->isModified() && doc->isUndoAvailable());
        doc->redo();
        history &= doc->toPlainText() == source + "!" && !doc->isRedoAvailable();
    } else if (mode == "redo") {
        history = doc->isRedoAvailable();
        doc->redo();
        history &= doc->toPlainText() == source.left(high) + "!" + source.mid(high);
    } else if (partial) {
        doc->undo();
        history &= formats(doc) == expected && doc->toPlainText() == source;
        doc->undo();
        history &= unchanged() && !doc->isModified() && doc->availableUndoSteps() == past;
        doc->redo();
        history &= formats(doc) == expected;
        doc->redo();
        history &= formats(doc) == corrected && !doc->isRedoAvailable();
    } else if (serial) {
        doc->undo();
        doc->undo();
        history = unchanged() && !doc->isModified() && doc->availableUndoSteps() == past;
    } else if (marked) {
        // 三笔交错的命令必须能逐一回放，含格式、正文、清洁点与上一笔用户命令。
        history = doc->isModified() && !doc->isRedoAvailable();
        span(doc, source.size(), source.size()).insertText("!");
        doc->undo();
        history &= formats(doc) == expected && doc->toPlainText() == source;
        if (history) ++replay;
        doc->undo();
        history &= unchanged() && !doc->isModified() && doc->availableUndoSteps() == past;
        if (history) ++replay;
        doc->undo();
        history &= formats(doc) == raw && !doc->isUndoAvailable();
        if (history) ++replay;
        doc->redo();
        history &= unchanged() && !doc->isModified();
        if (history) ++replay;
        doc->redo();
        history &= formats(doc) == expected && doc->isRedoAvailable() && doc->isModified();
        if (history) ++replay;
        doc->redo();
        history &= doc->toPlainText() == source + "!" && !doc->isRedoAvailable();
        if (history) ++replay;
        doc->undo();
        history &= formats(doc) == expected;
    } else if (diverted) {
        doc->undo();
        history = unchanged() && !doc->isModified() && doc->availableUndoSteps() == past;
    } else {
        history = doc->availableUndoSteps() == past && !doc->isModified();
    }
    if (typing) {
        other->document()->undo();
        history &= other->toPlainText() == source && formats(doc) == (marked ? expected : before);
    }
    if (mode == "spacing") {
        // 负对照在全部手势观测结束之后单独执行。实际合并同色并测量字形位置，再由宿主撤销。
        QTextCharFormat paint;
        paint.setForeground(QColor(28, 112, 191));
        span(doc, low, high).mergeCharFormat(paint);
        shift = geometry(target) != shape && formats(doc) == expected;
        doc->undo();
        history &= unchanged() && geometry(target) == shape;
    }
    // 反向从已登记文本控件尝试同一文档，检查原文本入口不会绕过画布上的共享保护。
    bool linked = false;
    if (mode == "widget") {
        shared.setObjectName("trial");
        shared.resize(510, 200);
        shared.show();
        shared.setFocus();
        shared.setTextCursor(span(doc, 3, 1));
        settle();
        const auto pos = shared.cursorRect(span(doc, low+1, low+1)).center();
        ready &= shared.viewport()->rect().contains(pos) && shared.cursorForPosition(pos).position() == low + 1;
        QMouseEvent click(QEvent::MouseButtonDblClick, pos, pos, shared.viewport()->mapToGlobal(pos),
                          Qt::LeftButton, Qt::LeftButton, Qt::NoModifier, Qt::MouseEventSynthesizedByApplication);
        QApplication::sendEvent(shared.viewport(), &click);
        linked = shared.textCursor().anchor() == 3 && shared.textCursor().position() == 1;
        history &= unchanged() && doc->availableUndoSteps() == past;
    }
    return {{"mode",mode}, {"rotated",rotated}, {"ready",ready}, {"deferred",deferred}, {"layout",layout},
            {"marked",marked}, {"pristine",pristine}, {"commands",commands}, {"notices",notifications},
            {"ink",delta}, {"preserved",preserved}, {"sibling",sibling}, {"moved",moved}, {"held",held},
            {"history",history}, {"received",witness.received}, {"path",drag ? path.join("|") : QString()},
            {"linked",linked}, {"serial",serial}, {"partial",partial}, {"retryChanged",retryChanged},
            {"shift",shift}, {"replay",replay}, {"revision",revisionDelta},
            {"lines",firstLines}, {"difference",differences.join(",")},
            {"composition",composition}, {"typed",ownerTyped}, {"diverted",diverted}};
}

inline QJsonArray trials() {
    // offscreen 没有桌面字体目录。只为当前测试进程注册系统已有的字体，结束时移除。
    const int id = QFontDatabase::addApplicationFont(qEnvironmentVariable("SystemRoot") + "/Fonts/arial.ttf");
    if (id < 0 || QFontDatabase::applicationFontFamilies(id).isEmpty()) return {};
    QJsonArray rows;
    for (const auto mode : {"control","early","held","after","other_view","cross","withdraw","typing","normal",
                            "locked","selected","focus","caret","overlap","preedit","cold","redo","open",
                            "alias","away","widget","late_alias","takeover","late_focus","late_cursor","move",
                            "obstruct","escape","outside","ordinary","spacing","join","replayed",
                            "late_open","late_view","detach","rebuild","unmounted","grab","no_change","override","serial"}) {
        rows.append(trial(mode, false));
        rows.append(trial(mode, true));
    }
    if (!QFontDatabase::removeApplicationFont(id)) return {};
    return rows;
}

}
