// 已知构建的离屏试验。通过公开视口命中和原生文字引擎对一个文本图元做范围着色。
#pragma once
#include "viewport_gesture.h"
#include <QAbstractTextDocumentLayout>
#include <QApplication>
#include <QGraphicsScene>
#include <QGraphicsTextItem>
#include <QGraphicsView>
#include <QPlainTextEdit>
#include <QPointer>
#include <QSet>
#include <QTextBlock>
#include <QTextEdit>
#include <QTextLayout>

// 只接受实际观察过的历史边界。Qt 5 进入新的外层编辑块会先改变版本，不能仅看文字。
// 回放必须确实经过有重做分支的状态，且回到先前观测的栈顶，不能把一般刷新当作命令结束。
class CanvasHistory final : public QObject {
    struct Record {
        int version = -1;
        int steps = 0;
        bool undone = false;
    };
    QHash<QTextDocument *, Record> completed;
    QSet<QGraphicsScene *> scenes;

    void remember(QGraphicsScene *scene) {
        if (!scene || scenes.contains(scene)) return;
        scenes.insert(scene);
        connect(scene, &QObject::destroyed, this, [this, scene] { scenes.remove(scene); });
    }

public:
    void watch(QTextDocument *doc) {
        if (completed.contains(doc)) return;
        completed.insert(doc, Record{});
        connect(doc, &QTextDocument::undoCommandAdded, this, [this, doc] {
            completed[doc] = {doc->revision(), doc->availableUndoSteps(), false};
        });
        connect(doc, &QTextDocument::redoAvailable, this, [this, doc](bool available) {
            auto &record = completed[doc];
            if (!available && record.undone && record.steps > 0 && doc->isUndoRedoEnabled()
                && doc->availableUndoSteps() == record.steps && !doc->isRedoAvailable())
                record.version = doc->revision();
            record.undone = available;
        });
        connect(doc, &QObject::destroyed, this, [this, doc] { completed.remove(doc); });
    }

    void observe(QGraphicsScene *scene) {
        if (!scene) return;
        remember(scene);
        for (auto *item : scene->items()) {
            auto *text = dynamic_cast<QGraphicsTextItem *>(item);
            if (text && typeid(*text) == typeid(QGraphicsTextItem)) watch(text->document());
        }
    }

    // 结果不完整时废弃旧的栈顶证明，只有后来独立完成的原生编辑才能重新建立它。
    void invalidate(QTextDocument *doc) {
        if (doc && completed.contains(doc)) completed[doc] = Record{};
    }

    bool settled(QTextDocument *doc) const {
        const auto record = completed.value(doc);
        return record.version >= 0 && record.version == doc->revision()
            && record.steps > 0 && record.steps == doc->availableUndoSteps();
    }

    // 同一文档可被另一场景的隐藏图元共享。已知场景即使暂时没有视口也不能漏掉。
    bool uses(QTextDocument *doc, QGraphicsTextItem *except = nullptr) {
        for (auto *widget : QApplication::allWidgets()) {
            if (auto *view = qobject_cast<QGraphicsView *>(widget)) remember(view->scene());
        }
        for (auto *scene : scenes) {
            for (auto *item : scene->items()) {
                auto *text = dynamic_cast<QGraphicsTextItem *>(item);
                if (text && text != except && text->document() == doc) return true;
            }
        }
        return false;
    }
};

class CanvasGesture final : public ViewportGesture {
    QPointer<QGraphicsView> origin;
    QPointer<QWidget> port;
    QPointer<QGraphicsScene> scene;
    QPointer<QGraphicsTextItem> text;
    QPointer<QTextDocument> doc;
    QPointer<QAbstractTextDocumentLayout> layout;
    QList<QPointer<QGraphicsView>> peers;
    QTransform mapping;
    QRectF bounds;
    QPoint down, end;
    int first = -1, last = -1, version = -1, anchor = -1, position = -1;
    bool revoked = false;
    int changes = 0, commands = 0;
    const quint64 &cancellation;
    const quint64 request;
    CanvasHistory &history;

    // 文档命中确定段落，行内光标用真实排版求得。精确字形命中会漏掉行内空格，
    // 软折行末尾的空白也可能被 Qt 归到下一行，不能直接采用最近段落给出的偏移。
    int hit(QPoint point) const {
        if (!port->rect().contains(point) || origin->itemAt(point) != text.data()) return -1;
        const auto local = mapping.inverted().map(QPointF(point));
        const int nearest = layout->hitTest(local, Qt::FuzzyHit);
        const auto block = doc->findBlock(nearest);
        if (!block.isValid()) return -1;
        const auto *lines = block.layout();
        const auto p = local - lines->position();
        const auto approx = lines->lineForTextPosition(nearest - block.position());
        if (!approx.isValid()) return -1;
        // 折行边界的同一偏移可落在上一行末尾或下一行开头，按实际纵坐标消歧。
        auto line = approx;
        const int row = approx.lineNumber();
        if (p.y() < approx.y() && row > 0) line = lines->lineAt(row - 1);
        else if (p.y() >= approx.y() + approx.height() && row + 1 < lines->lineCount())
            line = lines->lineAt(row + 1);
        if (p.y() < line.y() || p.y() >= line.y() + line.height()) return -1;
        const int begin = line.textStart(), limit = begin + line.textLength();
        const auto left = line.cursorToX(begin), right = line.cursorToX(limit);
        const auto range = line.naturalTextRect();
        // 容差只来自视口坐标取整造成的半像素投影，不延伸到图元整片空白。
        const auto inverse = mapping.inverted();
        const qreal rounding = (qAbs(inverse.m11()) + qAbs(inverse.m21())) * 0.5;
        if (p.x() < qMin(range.left(), qMin(left,right)) - rounding ||
            p.x() > qMax(range.right(), qMax(left,right)) + rounding) return -1;
        int offset = line.xToCursor(p.x(), QTextLine::CursorBetweenCharacters);
        // 在软换行末尾，Qt 可能把第一个尾随空格直接归给最后一个空格。
        // 只在正向投影证实某个相邻合法光标更近时调整。
        for (int option : {lines->previousCursorPosition(offset), lines->nextCursorPosition(offset)}) {
            if (option >= begin && option <= limit && lines->isValidCursorPosition(option)
                && qAbs(line.cursorToX(option) - p.x()) < qAbs(line.cursorToX(offset) - p.x()))
                offset = option;
        }
        return offset >= begin && offset <= limit && lines->isValidCursorPosition(offset)
               ? block.position() + offset : -1;
    }

    bool accessible() const {
        return !revoked && cancellation == request && origin && port && scene && text && doc && layout
            && origin->scene() == scene && origin->viewport() == port && origin->objectName() == "trial"
            && origin->isInteractive() && port->isVisible() && port->isEnabled() && !QApplication::activeModalWidget()
            && text->scene() == scene && text->document() == doc && layout == doc->documentLayout()
            && !text->parentItem() && text->isVisible() && text->isEnabled() && !text->isSelected()
            && !text->hasFocus() && scene->focusItem() != text.data() && scene->mouseGrabberItem() != text.data()
            && text->textInteractionFlags().testFlag(Qt::TextEditable) && text->effectiveOpacity() > 0
            && text->deviceTransform(origin->viewportTransform()) == mapping && text->boundingRect() == bounds
            && text->textCursor().position() == position && text->textCursor().anchor() == anchor
            && !doc->signalsBlocked() && !scene->signalsBlocked() && !text->signalsBlocked()
            && doc->revision() == version && history.settled(doc) && doc->isUndoRedoEnabled()
            && !doc->isRedoAvailable() && doc->pageSize().height() < 0;
    }

    // 只接受该图元自己拥有、没有其它已挂接消费者的文档，同一场景允许多个视口。
    bool unique() const {
        QObject *parent = doc->parent();
        while (parent && parent != text) parent = parent->parent();
        if (!parent || history.uses(doc, text) || scene->views().size() != peers.size()) return false;
        for (const auto &view : peers)
            if (!view || view->scene() != scene) return false;
        for (auto *widget : QApplication::allWidgets()) {
            if (auto *edit = qobject_cast<QTextEdit *>(widget))
                if (edit->document() == doc) return false;
            if (auto *edit = qobject_cast<QPlainTextEdit *>(widget))
                if (edit->document() == doc) return false;
        }
        for (auto block = doc->begin(); block.isValid(); block = block.next())
            if (!block.layout()->preeditAreaText().isEmpty()) return false;
        return true;
    }

    // 颜色改变也会切分字形序列，可能影响字距。只对命中的单段文字做原生排版预演。
    // 先比对现有断行与每个合法光标位置，再比对合并颜色后的结果。没有在作品上试写或撤销。
    static bool sameLayout(const QTextBlock &original, const QTextBlock &trial) {
        const auto *a = original.layout(), *b = trial.layout();
        if (!a->lineCount() || a->lineCount() != b->lineCount() || original.length() != trial.length()) return false;
        for (int i = 0; i < a->lineCount(); ++i) {
            const auto left = a->lineAt(i), right = b->lineAt(i);
            if (left.textStart() != right.textStart() || left.textLength() != right.textLength()
                || left.naturalTextRect() != right.naturalTextRect() || left.rect() != right.rect()) return false;
            for (int p = left.textStart(); p <= left.textStart() + left.textLength(); ++p) {
                if (a->isValidCursorPosition(p) != b->isValidCursorPosition(p)
                    || (a->isValidCursorPosition(p) && left.cursorToX(p) != right.cursorToX(p))) return false;
            }
        }
        return true;
    }

    // 整段读回，比较格式覆盖的所有文字。等价的相邻格式片段可能被原生引擎合并。
    static bool matchesPlan(const QTextBlock &actual, const QTextBlock &plan) {
        if (!actual.isValid() || actual.text() != plan.text() || !sameLayout(actual, plan)) return false;
        auto left = actual.begin(), right = plan.begin();
        while (!left.atEnd() && !right.atEnd()) {
            const auto a = left.fragment(), b = right.fragment();
            if (!a.isValid() || !b.isValid() || a.charFormat() != b.charFormat()) return false;
            const int endA = a.position() + a.length() - actual.position();
            const int endB = b.position() + b.length() - plan.position();
            if (endA <= endB) ++left;
            if (endB <= endA) ++right;
        }
        return left.atEnd() && right.atEnd();
    }

    bool preservesLayout(QTextDocument &trial, int low, int high, const QTextCharFormat &paint) const {
        const auto block = doc->findBlock(low);
        if (!block.isValid() || doc->findBlock(high) != block || block.textList()
            || doc->textWidth() <= 0 || !block.layout()->formats().isEmpty()) return false;
        trial.setUndoRedoEnabled(false);
        trial.setDefaultFont(doc->defaultFont());
        trial.setDefaultTextOption(doc->defaultTextOption());
        trial.setDocumentMargin(doc->documentMargin());
        trial.setTextWidth(doc->textWidth());
        QTextCursor copy(&trial);
        copy.setBlockFormat(block.blockFormat());
        bool different = false;
        for (auto it = block.begin(); !it.atEnd(); ++it) {
            const auto fragment = it.fragment();
            if (!fragment.isValid() || fragment.charFormat().objectType() != QTextFormat::NoObject) return false;
            if (fragment.position() < high && fragment.position() + fragment.length() > low
                && fragment.charFormat().foreground() != paint.foreground()) different = true;
            copy.insertText(fragment.text(), fragment.charFormat());
        }
        if (!different) return false;
        const auto size = trial.documentLayout()->documentSize();
        if (!sameLayout(block, trial.begin())) return false;
        copy.setPosition(low - block.position());
        copy.setPosition(high - block.position(), QTextCursor::KeepAnchor);
        copy.mergeCharFormat(paint);
        return trial.documentLayout()->documentSize() == size && sameLayout(block, trial.begin());
    }

    // 只观察，不接受、重定向或重放主端事件。另一视口也能触发接管。
    bool eventFilter(QObject *receiver, QEvent *event) override {
        if (revoked || !text || !scene) return false;
        auto type = event->type();
        if (receiver == text && (type == QEvent::GrabMouse || type == QEvent::UngrabMouse
            || type == QEvent::GrabKeyboard || type == QEvent::UngrabKeyboard
            || type == QEvent::InputMethod || type == QEvent::GraphicsSceneMousePress))
            revoked = true;
        if (type == QEvent::Hide || type == QEvent::Close || type == QEvent::DeferredDelete ||
            type == QEvent::ParentChange || type == QEvent::EnabledChange || type == QEvent::WindowDeactivate)
            revoked = true;
        if (type == QEvent::MouseButtonPress || type == QEvent::MouseButtonDblClick) {
            for (const auto &view : peers)
                if (view && receiver == view->viewport() && view->itemAt(static_cast<QMouseEvent *>(event)->pos()) == text.data())
                    revoked = true;
        }
        return false;
    }

public:
    CanvasGesture(QGraphicsView *view, QPoint p, const quint64 &epoch, CanvasHistory &registry)
        : origin(view), port(view->viewport()), scene(view->scene()), down(p), end(p),
          cancellation(epoch), request(epoch), history(registry) {
        if (!scene) return;
        text = dynamic_cast<QGraphicsTextItem *>(view->itemAt(p));
        if (!text || typeid(*text.data()) != typeid(QGraphicsTextItem)) return;
        doc = text->document();
        history.watch(doc);
        layout = doc->documentLayout();
        version = doc->revision();
        anchor = text->textCursor().anchor();
        position = text->textCursor().position();
        mapping = text->deviceTransform(view->viewportTransform());
        bounds = text->boundingRect();
        if (!mapping.isInvertible() || !accessible()) return;
        for (auto *peer : scene->views()) {
            peers.append(peer);
            peer->installEventFilter(this);
            peer->viewport()->installEventFilter(this);
        }
        if (!unique()) return;
        first = last = hit(p);
        text->installEventFilter(this);
        auto stop = [this] { revoked = true; };
        connect(origin, &QObject::objectNameChanged, this, stop);
        connect(text, &QGraphicsObject::xChanged, this, stop);
        connect(text, &QGraphicsObject::yChanged, this, stop);
        connect(text, &QGraphicsObject::rotationChanged, this, stop);
        connect(text, &QGraphicsObject::scaleChanged, this, stop);
        connect(text, &QGraphicsObject::parentChanged, this, stop);
        connect(text, &QGraphicsObject::enabledChanged, this, stop);
        connect(text, &QGraphicsObject::visibleChanged, this, stop);
        connect(doc, &QTextDocument::contentsChanged, this, stop);
        connect(doc, &QTextDocument::cursorPositionChanged, this, stop);
        connect(scene, &QGraphicsScene::selectionChanged, this, [this] {
            if (text && text->isSelected()) revoked = true;
        });
        connect(scene, &QGraphicsScene::focusItemChanged, this, [this](QGraphicsItem *now, QGraphicsItem *old) {
            if (text && (text.data() == now || text.data() == old)) revoked = true;
        });
        // 图元内部的临时选区也会触发局部重绘。无从排除接管时停止。
        connect(scene, &QGraphicsScene::changed, this, [this](const QList<QRectF> &regions) {
            if (!text || regions.isEmpty()) revoked = true;
            for (const auto &rect : regions)
                if (!text || rect.isEmpty() || rect.intersects(text->sceneBoundingRect())) revoked = true;
        });
    }

    bool detached() const override { return !origin || !port; }

    bool sample(QAbstractScrollArea *view, QPoint p) override {
        if (first < 0 || view != origin || !accessible()) return false;
        end = p;
        last = hit(p);
        return last >= 0 && !revoked;
    }

    // 只合并颜色属性，不插入字符、不替换原格式、不修改图元自己的光标。
    bool commit() override {
        if (first < 0 || last < 0 || first == last || !accessible() || !unique()
            || hit(down) != first || hit(end) != last) return false;
        const int low = qMin(first, last), high = qMax(first, last);
        if (!(high < qMin(anchor, position) || low > qMax(anchor, position))) return false;
        QTextCursor peer(doc);
        peer.setPosition(first);
        peer.setPosition(last, QTextCursor::KeepAnchor);
        if (!peer.hasSelection() || !accessible()) return false;
        QTextCharFormat paint;
        paint.setForeground(QColor(28, 112, 191));
        QTextDocument trial;
        if (!preservesLayout(trial, low, high, paint) || !unique() || !accessible()) return false;
        connect(doc, &QTextDocument::contentsChanged, this, [this] { ++changes; });
        connect(doc, &QTextDocument::undoCommandAdded, this, [this] { ++commands; });
        const int count = doc->blockCount();
        peer.mergeCharFormat(paint);
        // 同步接管可以只改第一个字。即使最后一个字颜色正确，也不能当成整次完成。
        const bool verified = doc && text && text->document() == doc && changes == 1 && commands == 1
            && qint64(doc->revision()) == qint64(version) + 1 && history.settled(doc)
            && doc->blockCount() == count && text->boundingRect() == bounds
            && text->textCursor().anchor() == anchor && text->textCursor().position() == position
            && matchesPlan(doc->findBlock(low), trial.begin());
        if (!verified) history.invalidate(doc);
        return verified;
    }
};
