import java.awt.Font;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.ActionEvent;
import java.awt.event.FocusAdapter;
import java.awt.event.FocusEvent;
import java.awt.event.InputMethodEvent;
import java.awt.event.InputMethodListener;
import java.awt.event.KeyAdapter;
import java.awt.event.KeyEvent;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.geom.Rectangle2D;
import java.beans.PropertyChangeListener;
import java.util.ArrayList;
import java.util.List;
import javax.swing.Action;
import javax.swing.JTextArea;
import javax.swing.JTextPane;
import javax.swing.SwingUtilities;
import javax.swing.event.CaretListener;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import javax.swing.text.BadLocationException;
import javax.swing.text.Caret;
import javax.swing.text.DefaultCaret;
import javax.swing.text.DefaultEditorKit;
import javax.swing.text.Document;
import javax.swing.text.JTextComponent;
import javax.swing.text.Position;
import javax.swing.undo.UndoManager;
import javax.swing.undo.UndoableEdit;

import static java.awt.event.MouseEvent.BUTTON1;
import static java.awt.event.MouseEvent.BUTTON1_DOWN_MASK;
import static java.awt.event.MouseEvent.MOUSE_DRAGGED;
import static java.awt.event.MouseEvent.MOUSE_PRESSED;
import static java.awt.event.MouseEvent.MOUSE_RELEASED;
import static java.awt.event.MouseEvent.NOBUTTON;

/** 只在无显示的 Swing 事件线程里测试公开编辑工具。没有窗口、系统焦点或设备输入。 */
public final class NativeEditors {
    private static final String WORD = "spring";
    private static final String DOC = "one | " + WORD + " | a\ntwo | " + WORD + " | b";

    /** 即使 JVM 未启用断言也执行验收。 */
    private static void check(boolean ok, String message) {
        if (!ok) throw new IllegalStateException(message);
    }

    /** 让每个编辑器创建自己的 UI 委托和 Caret。只有文档在两者间共享。 */
    private static JTextComponent editor(boolean styled, Document shared) {
        JTextComponent view = styled ? new JTextPane() : new JTextArea();
        if (shared == null) view.setText(DOC);
        else view.setDocument(shared);
        view.setFont(new Font(Font.MONOSPACED, Font.PLAIN, 17));
        view.setSize(480, 120);
        view.doLayout();
        check(!view.isDisplayable() && !view.isFocusOwner(), "出现了系统窗口或真实焦点");
        return view;
    }

    /** 由原生排版产生坐标，收件方仅收到鼠标事件。回查坐标，避免把布局误差当作投递问题。 */
    private static Point coordinate(JTextComponent view, int at) {
        try {
            Rectangle2D box = view.modelToView2D(at);
            Point p = new Point((int) Math.round(box.getX()), (int) Math.round(box.getCenterY()));
            check(view.contains(p) && view.viewToModel2D(p) == at, "无效文本坐标 " + at);
            return p;
        } catch (BadLocationException e) {
            throw new IllegalStateException(e);
        }
    }

    /** 绝对坐标固定为 0，不查询屏幕。拖动靠按住位，抬起不携带按住位。 */
    private static void mouse(JTextComponent view, int type, Point p) {
        view.dispatchEvent(new MouseEvent(view, type, System.currentTimeMillis(),
                type == MOUSE_RELEASED ? 0 : BUTTON1_DOWN_MASK, p.x, p.y, 0, 0,
                type == MOUSE_DRAGGED ? 0 : 1, false, type == MOUSE_DRAGGED ? NOBUTTON : BUTTON1));
    }

    /** 观察正反方向的锚点和活动端。 */
    private static List<Integer> sample(JTextComponent a, JTextComponent b) {
        return List.of(a.getCaret().getMark(), a.getCaret().getDot(),
                       b.getCaret().getMark(), b.getCaret().getDot());
    }

    /** 左右端互换。两路各经过两次拖动，先松开的一路不应改写另一路。 */
    private static String drag(boolean styled, boolean reverse, boolean peerFirst, boolean mixed) {
        var a = editor(styled, null);
        var b = mixed ? a : editor(styled, a.getDocument());
        check(a.getDocument() == b.getDocument() && (a.getCaret() == b.getCaret()) == mixed, "绑定错误");
        int low = DOC.indexOf(WORD), high = DOC.lastIndexOf(WORD) + WORD.length();
        int x = reverse ? high : low, y = reverse ? low : high, d = reverse ? -1 : 1;
        var first = peerFirst ? b : a;
        var second = peerFirst ? a : b;
        int endA = x + d * WORD.length(), endB = y - d * WORD.length();
        int stop = peerFirst ? endB : endA, last = peerFirst ? endA : endB;
        var path = new ArrayList<List<Integer>>();
        mouse(a, MOUSE_PRESSED, coordinate(a, x));
        path.add(sample(a, b));
        mouse(b, MOUSE_PRESSED, coordinate(b, y));
        path.add(sample(a, b));
        mouse(a, MOUSE_DRAGGED, coordinate(a, x + d * 2));
        path.add(sample(a, b));
        mouse(b, MOUSE_DRAGGED, coordinate(b, y - d * 3));
        path.add(sample(a, b));
        mouse(first, MOUSE_DRAGGED, coordinate(first, stop));
        path.add(sample(a, b));
        mouse(first, MOUSE_RELEASED, coordinate(first, stop));
        path.add(sample(a, b));
        mouse(second, MOUSE_DRAGGED, coordinate(second, last));
        path.add(sample(a, b));
        mouse(second, MOUSE_RELEASED, coordinate(second, last));
        path.add(sample(a, b));
        var both = List.of(x, endA, y, endB);
        var mid = peerFirst ? List.of(x, x + d * 2, y, endB) : List.of(x, endA, y, y - d * 3);
        var expected = List.of(List.of(x, x, y, y), List.of(x, x + d * 2, y, y),
                List.of(x, x + d * 2, y, y - d * 3), mid, mid, both, both);
        boolean matched = path.subList(1, path.size()).equals(expected);
        check(path.getFirst().subList(0, 2).equals(List.of(x, x)) && matched != mixed, "拖选轨迹 " + path);
        if (mixed) check(path.get(1).equals(List.of(y, y, y, y)), "混投未重现第一次锚点丢失");
        check(a.getText().equals(DOC) && b.getText().equals(DOC), "拖动修改了文稿");
        if (!mixed) check(WORD.equals(a.getSelectedText()) && WORD.equals(b.getSelectedText()), "选中文字不符");
        return "{\"reverse\":" + reverse + ",\"peerFirst\":" + peerFirst + ",\"mixed\":" + mixed
                + ",\"matched\":" + matched + ",\"path\":" + path + "}";
    }

    /** 不通过真实键盘或全局焦点。使用局部 Keymap 的默认键入动作。 */
    private static void type(JTextComponent view, String text) {
        Action action = view.getKeymap().getDefaultAction();
        check(action != null && action.isEnabled(), "无默认键入动作");
        action.actionPerformed(new ActionEvent(view, ActionEvent.ACTION_PERFORMED, text));
    }

    /** 只运行编辑器已有的原生动作，删除选择内容。 */
    private static void deleteSelection(JTextComponent view) {
        var delete = view.getActionMap().get(DefaultEditorKit.deleteNextCharAction);
        check(delete != null && delete.isEnabled() && view.getSelectedText() != null, "删除条件不成立");
        delete.actionPerformed(new ActionEvent(view, ActionEvent.ACTION_PERFORMED, ""));
    }

    /** 主端连续输入时，第二路仍然持有拖选。输入点放在另一行以验证文档偏移跟踪。 */
    private static String typing(boolean styled, boolean reverse) {
        var a = editor(styled, null);
        var b = editor(styled, a.getDocument());
        var history = new UndoManager();
        a.getDocument().addUndoableEditListener(history);
        int at = reverse ? DOC.length() : 1;
        int lo = reverse ? DOC.indexOf(WORD) : DOC.lastIndexOf(WORD);
        int hi = lo + WORD.length();
        var start = coordinate(b, hi);
        var middle = coordinate(b, hi - 2);
        var end = coordinate(b, lo);
        mouse(a, MOUSE_PRESSED, coordinate(a, at));
        mouse(a, MOUSE_RELEASED, coordinate(a, at));
        mouse(b, MOUSE_PRESSED, start);
        mouse(b, MOUSE_DRAGGED, middle);
        var path = new ArrayList<List<Integer>>();
        path.add(sample(a, b));
        check(path.getFirst().equals(List.of(at, at, hi, hi - 2)), "初始输入位置不符");
        var states = new ArrayList<String>();
        states.add(DOC);
        String user = "xyz";
        for (int i = 1; i <= user.length(); i++) {
            type(a, user.substring(i - 1, i));
            String expected = DOC.substring(0, at) + user.substring(0, i) + DOC.substring(at);
            check(a.getText().equals(expected) && b.getText().equals(expected), "键入错投");
            states.add(expected);
            int shift = reverse ? 0 : i;
            path.add(sample(a, b));
            check(path.getLast().equals(List.of(at + i, at + i, hi + shift, hi - 2 + shift)), "输入中选区偏移 " + path);
        }
        mouse(b, MOUSE_DRAGGED, end);
        path.add(sample(a, b));
        mouse(b, MOUSE_RELEASED, end);
        path.add(sample(a, b));
        int p = at + user.length(), shift = reverse ? 0 : user.length();
        check(path.getLast().equals(List.of(p, p, hi + shift, lo + shift)) && WORD.equals(b.getSelectedText()), "终点错误");
        deleteSelection(b);
        String prior = states.getLast();
        states.add(prior.substring(0, lo + shift) + prior.substring(hi + shift));
        path.add(sample(a, b));
        int userAfter = reverse ? p - WORD.length() : p;
        check(path.getLast().equals(List.of(userAfter, userAfter, lo + shift, lo + shift)), "同伴删除时光标漂移");
        var replay = new ArrayList<List<Integer>>();
        var indices = new ArrayList<Integer>();
        for (int i = states.size() - 1; i >= 0; i--) {
            check(a.getText().equals(states.get(i)) && b.getText().equals(states.get(i)), "撤销栈状态不符 " + i);
            indices.add(i);
            replay.add(sample(a, b));
            if (i > 0) history.undo();
        }
        check(!history.canUndo(), "残留额外命令");
        for (int i = 1; i < states.size(); i++) {
            history.redo();
            check(a.getText().equals(states.get(i)) && b.getText().equals(states.get(i)), "重做状态不符 " + i);
            indices.add(i);
            replay.add(sample(a, b));
        }
        check(!history.canRedo(), "残留重做");
        var afterUndo = replay.get(1);
        boolean userKept = afterUndo.subList(0, 2).equals(List.of(p, p));
        check(!userKept && afterUndo.get(1).equals(afterUndo.get(3)), "需重新评估撤销时的光标归属");
        return "{\"reverse\":" + reverse + ",\"path\":" + path + ",\"replay\":" + replay
                + ",\"trace\":" + indices + ",\"history\":true,\"userCaretKeptOnUndo\":" + userKept + "}";
    }

    /** 新文稿单独复验。先用标准动作删除，撤销后立即输入，区分绝对位置不变与语义位置恢复。 */
    private static String continuity(boolean styled, boolean reverse, boolean freeze) {
        var a = editor(styled, null);
        var b = editor(styled, a.getDocument());
        var history = new UndoManager();
        a.getDocument().addUndoableEditListener(history);
        int at = reverse ? DOC.length() : 1;
        int lo = reverse ? DOC.indexOf(WORD) : DOC.lastIndexOf(WORD);
        int hi = lo + WORD.length();
        mouse(a, MOUSE_PRESSED, coordinate(a, at));
        mouse(a, MOUSE_RELEASED, coordinate(a, at));
        mouse(b, MOUSE_PRESSED, coordinate(b, hi));
        mouse(b, MOUSE_DRAGGED, coordinate(b, lo));
        mouse(b, MOUSE_RELEASED, coordinate(b, lo));
        check(a.getCaretPosition() == at && WORD.equals(b.getSelectedText()), "连续键入前置失败");
        deleteSelection(b);
        int before = a.getCaretPosition();
        check(a.getText().equals(DOC.substring(0, lo) + DOC.substring(hi))
                && before == (reverse ? at - WORD.length() : at), "删除后的插入点不符");
        var caret = (DefaultCaret) a.getCaret();
        int policy = caret.getUpdatePolicy();
        try {
            if (freeze) caret.setUpdatePolicy(DefaultCaret.NEVER_UPDATE);
            history.undo();
        } finally {
            if (freeze) caret.setUpdatePolicy(policy);
        }
        int actual = a.getCaretPosition();
        check(a.getText().equals(DOC) && a.getSelectedText() == null, "复原文稿失败");
        type(a, "!");
        check(a.getText().equals(DOC.substring(0, actual) + "!" + DOC.substring(actual))
                && b.getText().equals(a.getText()), "实际输入位置不符");
        boolean kept = a.getText().equals(DOC.substring(0, at) + "!" + DOC.substring(at));
        check(kept == (freeze && !reverse), "需重新评估光标冻结的适用范围");
        return "{\"reverse\":" + reverse + ",\"freeze\":" + freeze + ",\"expected\":" + at
                + ",\"beforeUndo\":" + before + ",\"afterUndo\":" + actual + ",\"typedAtOwner\":" + kept + "}";
    }

    /** 记录真实的改动区间，额外暴露栈顶身份。不接管原栈的合并或撤销策略。 */
    private static final class Stack extends UndoManager implements DocumentListener {
        private static final long serialVersionUID = 1L;
        private int revision;
        private transient DocumentEvent change;

        /** 只在这个自建文稿的生命周期内监听。 */
        Stack(Document doc) {
            doc.addUndoableEditListener(this);
            doc.addDocumentListener(this);
        }

        /** 重做和撤销必须对应同一条原生命令。 */
        UndoableEdit top(boolean redo) { return redo ? editToBeRedone() : editToBeUndone(); }

        /** 一次输入可能有多个通知，因此只接受本实验核实的单区间变更。 */
        @Override public void changedUpdate(DocumentEvent event) {
            revision++;
            change = event;
        }
        @Override public void insertUpdate(DocumentEvent e) { changedUpdate(e); }
        @Override public void removeUpdate(DocumentEvent e) { changedUpdate(e); }
    }

    /** 只保护另一组件的一次撤销或重做，且用户选区必须与删除区间分离。 */
    private static final class Guard extends MouseAdapter implements AutoCloseable {
        final JTextComponent owner;
        final Document doc;
        final Caret caret;
        final Position mark, dot;
        final Stack stack;
        final UndoableEdit command;
        final DocumentEvent original;
        final boolean redo, isolate;
        final int revision, startMark, startDot;
        boolean taken, applied, finished;
        int moves;

        // 纯观察，不吞事件。即使用户按下后又回到原位置，本次恢复仍失效。
        final CaretListener moved = event -> moves++;
        final PropertyChangeListener rebound = event -> taken = true;
        final FocusAdapter focus = new FocusAdapter() {
            @Override public void focusLost(FocusEvent e) { taken = true; }
            @Override public void focusGained(FocusEvent e) { taken = true; }
        };
        final KeyAdapter keys = new KeyAdapter() {
            @Override public void keyPressed(KeyEvent e) { taken = true; }
            @Override public void keyTyped(KeyEvent e) { taken = true; }
        };
        final InputMethodListener input = new InputMethodListener() {
            @Override public void inputMethodTextChanged(InputMethodEvent e) { taken = true; }
            @Override public void caretPositionChanged(InputMethodEvent e) { taken = true; }
        };
        @Override public void mousePressed(MouseEvent e) { taken = true; }
        @Override public void mouseDragged(MouseEvent e) { taken = true; }

        /** 位置由原生文档跟踪。夹具只给出一次已确认的第二路删除命令和对应变更。 */
        Guard(JTextComponent owner, Stack stack, UndoableEdit command, DocumentEvent original, boolean redo, boolean isolate)
                throws BadLocationException {
            this.owner = owner;
            this.stack = stack;
            this.command = command;
            this.original = original;
            this.redo = redo;
            this.isolate = isolate;
            revision = stack.revision;
            doc = owner.getDocument();
            caret = owner.getCaret();
            startMark = caret.getMark();
            startDot = caret.getDot();
            mark = doc.createPosition(startMark);
            dot = doc.createPosition(startDot);
            owner.addCaretListener(moved);
            owner.addFocusListener(focus);
            for (String key : List.of("document", "caret", "UI")) owner.addPropertyChangeListener(key, rebound);
            owner.addKeyListener(keys);
            owner.addMouseListener(this);
            owner.addMouseMotionListener(this);
            owner.addInputMethodListener(input);
        }

        /** 不在用户命令上越栈。界点相接时无法判断归属，直接拒绝。 */
        boolean apply() {
            int start = original.getOffset();
            int end = start + (redo ? original.getLength() : 0);
            if (finished || applied || taken || moves != 0 || stack.revision != revision
                    || owner.getDocument() != doc || owner.getCaret() != caret
                    || command == null || stack.top(redo) != command || original.getDocument() != doc
                    || original.getType() != DocumentEvent.EventType.REMOVE
                    || (Math.max(mark.getOffset(), dot.getOffset()) >= start
                        && Math.min(mark.getOffset(), dot.getOffset()) <= end)) return false;
            if (!(caret instanceof DefaultCaret nativeCaret)) return false;
            int previous = nativeCaret.getUpdatePolicy();
            applied = true;
            try {
                // 限同步栈回放，避免用户的光标先被原生命令送往另一处。
                if (isolate) nativeCaret.setUpdatePolicy(DefaultCaret.NEVER_UPDATE);
                if (redo) stack.redo(); else stack.undo();
            } finally {
                if (isolate && nativeCaret.getUpdatePolicy() == DefaultCaret.NEVER_UPDATE)
                    nativeCaret.setUpdatePolicy(previous);
                else if (isolate) taken = true;
            }
            return true;
        }

        /** 检查输入所有者、历史位置和所有回调，包括恢复锚点时发生的嵌套输入。 */
        private boolean intact(int count) {
            return !taken && owner.getDocument() == doc && owner.getCaret() == caret
                    && moves == count && stack.revision == revision + 1 && stack.top(!redo) == command;
        }

        /** 核对实际回调和原生截断，按文档跟踪位置恢复方向，位置没变就不触发任何额外选择。 */
        boolean restore() {
            if (!applied || finished) return false;
            finished = true;
            DocumentEvent change = stack.change;
            int collapsed = original.getOffset() + (redo ? 0 : original.getLength());
            int n = isolate ? 0 : 1;
            int oldDot = isolate ? Math.min(startDot, doc.getLength()) : collapsed;
            int oldMark = isolate ? Math.min(startMark, doc.getLength()) : collapsed;
            if (!intact(n) || change.getDocument() != doc || change.getOffset() != original.getOffset()
                    || change.getLength() != original.getLength()
                    || change.getType() != (redo ? DocumentEvent.EventType.REMOVE : DocumentEvent.EventType.INSERT)
                    || caret.getDot() != oldDot || caret.getMark() != oldMark) return false;
            int a = mark.getOffset(), b = dot.getOffset();
            if (oldMark == a && oldDot == b) return true;
            caret.setDot(a);
            // setDot 只清空选区且活动端没变时，默认光标不会发出移动通知。
            if (oldDot != a) n++;
            if (!intact(n) || caret.getMark() != a || caret.getDot() != a) return false;
            if (b != a) caret.moveDot(b);
            return intact(n + (b == a ? 0 : 1)) && caret.getMark() == a && caret.getDot() == b;
        }

        /** 退出同步操作后立即解除全部观察，不留输入代理。 */
        @Override public void close() {
            finished = true;
            owner.removeCaretListener(moved);
            owner.removeFocusListener(focus);
            for (String key : List.of("document", "caret", "UI")) owner.removePropertyChangeListener(key, rebound);
            owner.removeKeyListener(keys);
            owner.removeMouseListener(this);
            owner.removeMouseMotionListener(this);
            owner.removeInputMethodListener(input);
        }
    }

    /** 先用原生鼠标动作获得插入点或反向选区，再经同一原生删除命令撤销、重做、撤销。 */
    private static String protectedReplay(boolean styled, boolean reverse, String mode, boolean isolate) throws BadLocationException {
        var a = editor(styled, null);
        var b = editor(styled, a.getDocument());
        var history = new Stack(a.getDocument());
        boolean selection = !mode.equals("caret");
        int lo = reverse ? DOC.indexOf(WORD) : DOC.lastIndexOf(WORD);
        int hi = lo + WORD.length();
        int dot = selection ? (reverse ? DOC.lastIndexOf(WORD) : DOC.indexOf(WORD)) : (reverse ? DOC.length() : 1);
        int mark = selection ? dot + WORD.length() : dot;
        mouse(a, MOUSE_PRESSED, coordinate(a, mark));
        if (selection) mouse(a, MOUSE_DRAGGED, coordinate(a, dot));
        mouse(a, MOUSE_RELEASED, coordinate(a, dot));
        mouse(b, MOUSE_PRESSED, coordinate(b, hi));
        mouse(b, MOUSE_DRAGGED, coordinate(b, lo));
        mouse(b, MOUSE_RELEASED, coordinate(b, lo));
        check(sample(a, b).equals(List.of(mark, dot, hi, lo)), "原生手势前置失败");
        deleteSelection(b);
        String removed = DOC.substring(0, lo) + DOC.substring(hi);
        var command = history.top(false);
        var original = history.change;
        int shift = reverse ? WORD.length() : 0;
        check(history.revision == 1 && a.getText().equals(removed)
                && sample(a, b).equals(List.of(mark - shift, dot - shift, lo, lo)), "用户锚点已变化");
        var path = new ArrayList<List<Integer>>();
        path.add(sample(a, b));
        var beforeRestore = new ArrayList<List<Integer>>();
        var transitions = new ArrayList<List<Integer>>();
        CaretListener observer = event -> transitions.add(sample(a, b));
        a.addCaretListener(observer);
        b.addCaretListener(observer);
        for (boolean redo : List.of(false, true, false)) {
            int policy = ((DefaultCaret) a.getCaret()).getUpdatePolicy();
            try (var guard = new Guard(a, history, command, original, redo, isolate)) {
                if (mode.equals("new_edit")) type(a, "?");
                int count = transitions.size();
                boolean applied = guard.apply();
                if (applied) check(transitions.size() > count, "回放缺少光标监听采样");
                check(((DefaultCaret) a.getCaret()).getUpdatePolicy() == policy, "更新策略未恢复");
                if (mode.equals("takeover")) {
                    mouse(a, MOUSE_PRESSED, coordinate(a, 2));
                    mouse(a, MOUSE_RELEASED, coordinate(a, 2));
                }
                if (mode.equals("history")) {
                    history.redo();
                    history.undo();
                }
                var before = sample(a, b);
                beforeRestore.add(before);
                boolean restored = guard.restore();
                check(!guard.restore(), "同一命令被重复恢复");
                if (!mode.equals("caret") && !mode.equals("selection")) {
                    check(!restored && sample(a, b).equals(before), "拒绝后再次改写了用户位置");
                    if (mode.equals("new_edit")) {
                        String typed = removed.substring(0, dot - shift) + "?" + removed.substring(mark - shift);
                        check(!applied && a.getText().equals(typed), "跨过了新用户命令");
                    } else {
                        check(applied && a.getText().equals(DOC), "中断后回放位置异常");
                        if (mode.equals("takeover")) check(a.getCaretPosition() == 2, "点击未交给用户");
                    }
                    return "{\"mode\":\"" + mode + "\",\"reverse\":" + reverse + ",\"applied\":" + applied
                            + ",\"restored\":" + restored + ",\"after\":" + before + "}";
                }
                check(isolate != before.get(1).equals(before.get(3)), "两路活动端仍临时合流");
                int delta = redo ? shift : 0;
                path.add(sample(a, b));
                check(applied && restored && a.getText().equals(redo ? removed : DOC)
                        && path.getLast().subList(0, 2).equals(List.of(mark - delta, dot - delta)),
                        "恢复失败 " + mode + " " + guard.moves + " " + path);
            }
        }
        a.removeCaretListener(observer);
        b.removeCaretListener(observer);
        boolean converged = transitions.stream().anyMatch(s -> s.get(1).equals(s.get(3)));
        check(converged != isolate, "同步监听期间的光标合流与预期不符");
        type(a, "!");
        String expected = DOC.substring(0, dot) + "!" + DOC.substring(mark);
        check(a.getText().equals(expected) && b.getText().equals(expected), "恢复后键入位置错误");
        return "{\"mode\":\"" + mode + "\",\"reverse\":" + reverse + ",\"path\":" + path
                + ",\"beforeRestore\":" + beforeRestore + ",\"transitions\":" + transitions
                + ",\"converged\":" + converged + ",\"restored\":true,\"typedAtOwner\":true}";
    }

    /** 两类标准组件分别复现同样的输入计划。 */
    private static String run(boolean styled) {
        var drags = new ArrayList<String>();
        var edits = new ArrayList<String>();
        var checks = new ArrayList<String>();
        var protection = new ArrayList<String>();
        var isolated = new ArrayList<String>();
        for (boolean reverse : List.of(false, true)) {
            for (boolean peerFirst : List.of(false, true))
                for (boolean mixed : List.of(true, false))
                    drags.add(drag(styled, reverse, peerFirst, mixed));
            edits.add(typing(styled, reverse));
            for (var mode : List.of("caret", "selection", "takeover", "new_edit", "history")) {
                try {
                    protection.add(protectedReplay(styled, reverse, mode, false));
                    isolated.add(protectedReplay(styled, reverse, mode, true));
                } catch (BadLocationException e) {
                    throw new IllegalStateException(e);
                }
            }
            for (boolean freeze : List.of(false, true)) checks.add(continuity(styled, reverse, freeze));
        }
        return "{\"drags\":" + drags + ",\"typing\":" + edits + ",\"continuity\":" + checks
                + ",\"protectedReplay\":" + protection + ",\"isolatedReplay\":" + isolated + "}";
    }

    /** 无头条件不满足时，在创建任何组件之前退出。 */
    public static void main(String[] args) throws Exception {
        check(Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(), "必须使用无头 JVM");
        SwingUtilities.invokeAndWait(() -> System.out.println("{\"headless\":true,\"java\":" + Runtime.version().feature()
                + ",\"JTextArea\":" + run(false) + ",\"JTextPane\":" + run(true) + "}"));
    }
}
