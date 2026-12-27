import java.awt.Container;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.geom.AffineTransform;
import java.awt.geom.Point2D;
import java.beans.PropertyChangeListener;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Objects;
import javax.swing.JPanel;
import javax.swing.SwingUtilities;
import javax.swing.event.ChangeListener;
import javax.swing.event.UndoableEditListener;
import org.jhotdraw.draw.ConnectionFigure;
import org.jhotdraw.draw.Constrainer;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.GridConstrainer;
import org.jhotdraw.draw.LineConnectionFigure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.CompositeFigureEvent;
import org.jhotdraw.draw.event.CompositeFigureListener;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.FigureSelectionListener;
import org.jhotdraw.draw.event.TransformRestoreEdit;
import org.jhotdraw.draw.handle.Handle;
import org.jhotdraw.draw.handle.MoveHandle;
import org.jhotdraw.draw.handle.ResizeHandleKit;
import org.jhotdraw.draw.locator.RelativeLocator;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.undo.UndoRedoManager;

import static java.awt.event.MouseEvent.*;

/** 单视图下以脱离作品的克隆暂存手柄变换。只接受专用无头 JVM。 */
public final class IsolatedHandleProbe {
    /** 实验判据始终生效。 */
    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }

    /** 使用相同的原生恢复协议发布一次明确属于本路的变换。 */
    private static void apply(Figure f, Object data) {
        f.willChange();
        try {
            f.restoreTransformTo(data);
        } finally {
            f.changed();
        }
    }

    /** 暂存阶段只有原生手柄持有副本。宿主历史管理器不传给暂存器。 */
    private static final class Draft implements AutoCloseable {
        final Container root;
        final DiscoveryProbe.Binding source;
        final Figure user, target, copy;
        final Handle handle, active;
        final Point anchor;
        final Constrainer grid;
        final List<Figure> members;
        final Object before;
        Object userVersion;
        Point last;
        int userMoves, draftSteps, liveChanges, notices;
        boolean ownerDirty, writing, closed, attempted;
        String problem;
        TransformRestoreEdit ownEdit;
        final PropertyChangeListener property = e -> {
            if (e.getPropertyName() != null && List.of("drawing", "tool", "activeView", "scaleFactor",
                    "activeHandle", "invisibleConstrainer", "visibleConstrainer", "constrainerVisible")
                    .contains(e.getPropertyName())) stop("binding");
        };
        final ChangeListener gridChanged = e -> stop("constraint");
        final FigureSelectionListener selection = e -> stop("selection");
        final MouseAdapter owner = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) { stop("user_press"); }
            @Override public void mouseReleased(MouseEvent e) { stop("user_release"); }
            @Override public void mouseDragged(MouseEvent e) {
                if (isButton1(e) && !writing) {
                    userVersion = user.getTransformRestoreData();
                    userMoves++;
                    ownerDirty = false;
                } else stop("user_context");
            }
        };
        final CompositeFigureListener structure = new CompositeFigureListener() {
            @Override public void figureAdded(CompositeFigureEvent e) { stop("structure"); }
            @Override public void figureRemoved(CompositeFigureEvent e) { stop("structure"); }
        };
        final FigureAdapter versions = new FigureAdapter() {
            @Override public void figureChanged(FigureEvent e) {
                if (writing && e.getFigure() == target && ++liveChanges == 1) return;
                if (!writing && e.getFigure() == user) ownerDirty = true;
                else stop("geometry");
            }
            @Override public void attributeChanged(FigureEvent e) { stop("attribute"); }
        };
        final UndoableEditListener edits = e -> {
            if (!writing || ownEdit == null || e.getEdit() != ownEdit || ++notices != 1) stop("history");
        };

        /** 只承认同一视图收到的主键拖动。 */
        static boolean isButton1(MouseEvent e) {
            return (e.getModifiersEx() & BUTTON1_DOWN_MASK) != 0;
        }

        /** 保存首次冲突，恢复旧状态也不重用过期手势。 */
        void stop(String reason) {
            if (problem == null) problem = reason;
        }

        /** 只接受顶层独立图形，排除公开可识别的连线联动或组合。 */
        static boolean independent(Figure target, List<Figure> members) {
            if (target instanceof ConnectionFigure || target.getDecomposition().size() != 1) return false;
            boolean found = false;
            for (var f : members) {
                if (f == target) found = true;
                if (f instanceof ConnectionFigure c && (c.getStartFigure() == target || c.getEndFigure() == target))
                    return false;
            }
            return found;
        }

        /** 按源坐标定位，临时手柄只绑定克隆。不给任意自定义工具机会在步进时发原栈命令。 */
        static Draft begin(Container root, Point center, Point hit, boolean move) {
            var scan = new DiscoveryProbe.Discovery(root);
            if (scan.bindings.size() != 1) return null;
            var b = scan.bindings.getFirst();
            var view = b.view();
            if (!b.valid(root) || !(b.tool() instanceof SelectionTool) || view.getSelectionCount() != 1
                    || view.getConstrainer() == null || !top(root, b, center) || !top(root, b, hit)) return null;
            var a = local(b, hit);
            var f = view.findFigure(local(b, center));
            var members = List.copyOf(b.work().getChildren());
            if (f == null || view.isFigureSelected(f) || view.findHandle(a) != null || !f.isTransformable()
                    || !f.isSelectable() || !independent(f, members) || (move && view.findFigure(a) != f)) return null;
            Figure detached = f.clone();
            if (detached == f || members.stream().anyMatch(item -> item == detached)
                    || !Objects.equals(f.getTransformRestoreData(), detached.getTransformRestoreData())) return null;
            var handles = new ArrayList<Handle>();
            if (move) handles.add(new MoveHandle(detached, RelativeLocator.center()));
            else ResizeHandleKit.addResizeHandles(detached, handles);
            Handle keep = null;
            try {
                Handle chosen = null;
                for (var h : handles) {
                    h.setView(view);
                    if (h.getOwner() != detached || !h.contains(a)) continue;
                    if (chosen != null) return null;
                    chosen = h;
                }
                if (chosen == null) return null;
                var draft = new Draft(root, b, f, detached, chosen, a, members);
                keep = chosen;
                boolean started = false;
                try {
                    chosen.trackStart(a, BUTTON1_DOWN_MASK);
                    started = draft.valid();
                    return started ? draft : null;
                } finally {
                    if (!started) draft.close();
                }
            } finally {
                for (var h : handles) if (h != keep) release(h);
            }
        }

        /** 坐标始终相对容器根。 */
        static Point local(DiscoveryProbe.Binding b, Point p) {
            return new Point(p.x - b.origin().x, p.y - b.origin().y);
        }

        /** 不能穿透已有覆盖层。 */
        static boolean top(Container root, DiscoveryProbe.Binding b, Point p) {
            return SwingUtilities.getDeepestComponentAt(root, p.x, p.y) == b.view().getComponent();
        }

        /** 移除临时手柄时不调用 trackEnd，避免经共享视图发布针对副本的历史。 */
        static void release(Handle handle) {
            handle.setView(null);
            handle.dispose();
        }

        /** 记录作品成员身份、用户选择、工具、约束及未提交的版本。 */
        Draft(Container root, DiscoveryProbe.Binding b, Figure target, Figure copy, Handle handle,
              Point anchor, List<Figure> members) {
            this.root = root;
            source = b;
            this.target = target;
            this.copy = copy;
            this.handle = handle;
            this.anchor = anchor;
            this.members = members;
            var view = b.view();
            active = view.getActiveHandle();
            grid = view.getConstrainer();
            user = view.getSelectedFigures().iterator().next();
            before = target.getTransformRestoreData();
            userVersion = user.getTransformRestoreData();
            view.addMouseListener(owner);
            view.addMouseMotionListener(owner);
            view.addPropertyChangeListener(property);
            view.addFigureSelectionListener(selection);
            b.editor().addPropertyChangeListener(property);
            b.work().addCompositeFigureListener(structure);
            b.work().addUndoableEditListener(edits);
            grid.addChangeListener(gridChanged);
            for (var f : members) f.addFigureListener(versions);
        }

        /** 同一个用户拖动可前进，旧选区、外来命令或不明几何变化不可复用。 */
        boolean valid() {
            if (closed || attempted || problem != null || ownerDirty || !source.valid(root)
                    || !DiscoveryProbe.selected(source, user) || source.view().getActiveHandle() != active
                    || source.view().getConstrainer() != grid || !target.isTransformable()
                    || !Objects.equals(userVersion, user.getTransformRestoreData())
                    || !Objects.equals(before, target.getTransformRestoreData())) return false;
            var current = source.work().getChildren();
            if (members.size() != current.size() || !independent(target, members)) return false;
            for (int i = 0; i < members.size(); i++) if (current.get(i) != members.get(i)) return false;
            return true;
        }

        /** 暂存只改变副本，不直接写界面坐标，也不用历史补偿。 */
        boolean step(Point p) {
            if (!valid() || !top(root, source, p)) {
                stop("stale");
                return false;
            }
            Object prior = copy.getTransformRestoreData();
            handle.trackStep(anchor, local(source, p), BUTTON1_DOWN_MASK);
            if (!valid() || Objects.equals(prior, copy.getTransformRestoreData())) {
                stop("preview");
                return false;
            }
            last = new Point(p);
            draftSteps++;
            return true;
        }

        /** 在最后一道校验后只写入一次。同步回调破坏约束时报告不明，绝不重发或全局撤销。 */
        String commit() {
            if (!valid() || last == null || !top(root, source, last)) {
                stop("stale");
                return "refused";
            }
            var after = copy.getTransformRestoreData();
            if (Objects.equals(before, after)) return "unchanged";
            attempted = writing = true;
            try {
                apply(target, after);
                if (problem != null || liveChanges != 1 || !Objects.equals(after, target.getTransformRestoreData())
                        || !Objects.equals(userVersion, user.getTransformRestoreData())) return "uncertain";
                ownEdit = new TransformRestoreEdit(target, before, target.getTransformRestoreData());
                source.work().fireUndoableEditHappened(ownEdit);
                return problem == null && notices == 1 ? "announced" : "uncertain";
            } finally {
                writing = false;
            }
        }

        /** 丢弃仅解除本次订阅及临时资源，不写回原图形。 */
        @Override public void close() {
            if (closed) return;
            closed = true;
            var view = source.view();
            view.removeMouseListener(owner);
            view.removeMouseMotionListener(owner);
            view.removePropertyChangeListener(property);
            view.removeFigureSelectionListener(selection);
            source.editor().removePropertyChangeListener(property);
            source.work().removeCompositeFigureListener(structure);
            source.work().removeUndoableEditListener(edits);
            grid.removeChangeListener(gridChanged);
            for (var f : members) f.removeFigureListener(versions);
            release(handle);
        }
    }

    private static final int[][] DX = {{0, 12, -8, 20}, {0, -8, 12, -16}};
    private static final int[][] DY = {{0, 4, -8, 16}, {0, -4, 8, 4}};

    /** 专用夹具独立保管历史、输入点和验收目标。不把预期坐标交给暂存层。 */
    private static final class Host implements AutoCloseable {
        final JPanel root = new JPanel(null);
        final DefaultDrawing work = new DefaultDrawing();
        final DefaultDrawingEditor editor = new DefaultDrawingEditor();
        final DefaultDrawingView view = new DefaultDrawingView();
        final SelectionTool tool = new SelectionTool();
        final UndoRedoManager history = new UndoRedoManager();
        final List<String> trace = new ArrayList<>(), commands = new ArrayList<>();
        final UndoableEditListener observer = e -> commands.add("\"" + e.getEdit().getClass().getSimpleName() + "\"");
        final int[] events = new int[3];
        final MouseAdapter counter = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) { events[0]++; }
            @Override public void mouseDragged(MouseEvent e) { events[1]++; }
            @Override public void mouseReleased(MouseEvent e) { events[2]++; }
        };
        final Figure[] subjects;
        final List<List<Double>> initial;
        final Point[] anchors;
        final Point center;
        final boolean move;

        /** 持续操作 A 时，B 可以位于矩形或椭圆。 */
        Host(double scale, boolean reverse, boolean move) {
            this.move = move;
            Figure a = new RectangleFigure(44, 44, 80, 56), b = new EllipseFigure(240, 104, 72, 64);
            subjects = reverse ? new Figure[]{b, a} : new Figure[]{a, b};
            work.add(a);
            work.add(b);
            work.addUndoableEditListener(history);
            work.addUndoableEditListener(observer);
            root.setSize(850, 480);
            root.add(view);
            view.setBounds(23, 30, 760, 430);
            view.setDrawing(work);
            view.setScaleFactor(scale);
            editor.add(view);
            editor.setTool(tool);
            center = target(1, false);
            anchors = new Point[]{target(0, true), target(1, !move)};
            var p = local(target(0, false));
            DiscoveryProbe.send(view, MOUSE_PRESSED, p);
            DiscoveryProbe.send(view, MOUSE_RELEASED, p);
            view.addMouseListener(counter);
            view.addMouseMotionListener(counter);
            initial = boxes();
            frame("initial", null);
            user(MOUSE_PRESSED, 0, null);
            user(MOUSE_DRAGGED, 1, null);
            verify(1, 0);
        }

        /** 由已知布局独立生成事件坐标。 */
        Point target(int side, boolean corner) {
            var b = subjects[side].getBounds();
            Point p = view.drawingToView(corner ? new Point2D.Double(b.getMaxX(), b.getMaxY())
                    : new Point2D.Double(b.getCenterX(), b.getCenterY()));
            p.translate(23, 30);
            return p;
        }

        /** 暂存器只获得根坐标。 */
        Point input(int side, int n) {
            var p = new Point(anchors[side]);
            p.translate((int) (DX[side][n] * view.getScaleFactor()), (int) (DY[side][n] * view.getScaleFactor()));
            return p;
        }

        /** 夹具将输入换回视图坐标。 */
        Point local(Point p) { return new Point(p.x - 23, p.y - 30); }

        /** 用户原生鼠标事件始终发往唯一的视图。 */
        void user(int event, int n, Draft draft) {
            DiscoveryProbe.send(view, event, local(input(0, n)));
            frame(event == MOUSE_PRESSED ? "user down" : event == MOUSE_DRAGGED ? "user drag" : "user up", draft);
        }

        /** 直接读取作品两个对象的几何。 */
        List<List<Double>> boxes() {
            return List.of(DiscoveryProbe.box(subjects[0]), DiscoveryProbe.box(subjects[1]));
        }

        /** 回读作品与暂存边界，二者分开记录。 */
        void frame(String action, Draft draft) {
            check(view.getEditor() == editor && editor.getDrawingViews().size() == 1 && editor.getTool() == tool
                    && editor.getActiveView() == view && !view.isDisplayable(), "唯一工具绑定异常");
            trace.add("{\"action\":\"" + action + "\",\"geometry\":" + boxes() + ",\"draft\":"
                    + (draft == null ? "null" : DiscoveryProbe.box(draft.copy)) + ",\"commands\":" + commands.size()
                    + ",\"selected\":" + (view.getSelectionCount() == 1
                            ? Arrays.asList(subjects).indexOf(view.getSelectedFigures().iterator().next()) : -1)
                    + ",\"canUndo\":" + history.canUndo() + ",\"ownerEvents\":" + Arrays.toString(events) + "}");
        }

        /** 边界核验不依赖克隆与命令公告。 */
        List<Double> expected(int side, int n) {
            var b = new ArrayList<>(initial.get(side));
            int k = side == 1 && move ? 0 : 2;
            b.set(k, b.get(k) + DX[side][n]);
            b.set(k + 1, b.get(k + 1) + DY[side][n]);
            return b;
        }

        /** 逐项核对主端选择和两个对象。 */
        void verify(int user, int peer) {
            check(view.getSelectionCount() == 1 && view.isFigureSelected(subjects[0]), "用户选区改变");
            check(boxes().equals(List.of(expected(0, user), expected(1, peer))), "作品几何错误 " + boxes());
        }

        /** 仅在用户松手、暂存器已关闭后，由宿主进行完整历史验收。 */
        void replay(boolean committed) {
            check(commands.size() == (committed ? 2 : 1), "命令数量");
            history.undo();
            frame("host undo", null);
            verify(0, committed ? 3 : 0);
            if (committed) {
                history.undo();
                frame("host undo", null);
                verify(0, 0);
                check(!history.canUndo(), "多余撤销");
                history.redo();
                frame("host redo", null);
                verify(0, 3);
            } else check(!history.canUndo(), "取消污染历史");
            history.redo();
            frame("host redo", null);
            verify(3, committed ? 3 : 0);
            check(!history.canRedo(), "多余重做");
        }

        /** 可枚举的原视图监听。 */
        List<Integer> listeners() {
            return List.of(view.getMouseListeners().length, view.getMouseMotionListeners().length,
                    view.getPropertyChangeListeners().length);
        }

        /** 清理测试宿主。 */
        @Override public void close() {
            view.removeMouseListener(counter);
            view.removeMouseMotionListener(counter);
            work.removeUndoableEditListener(observer);
            work.removeUndoableEditListener(history);
            for (var f : List.copyOf(view.getSelectedFigures())) view.removeFromSelection(f);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
            history.discardAllEdits();
        }
    }

    /** 提交组与丢弃组共享输入，前者只在最后一步写入，后者不操作历史。 */
    private static String run(double scale, boolean reverse, boolean move, boolean commit) {
        try (var h = new Host(scale, reverse, move)) {
            var counts = h.listeners();
            var d = Draft.begin(h.root, h.center, h.anchors[1], move);
            try (d) {
                check(d != null, "暂存启动失败");
                h.frame("start", d);
                for (int n = 1; n <= 3; n++) {
                    check(d.step(h.input(1, n)), "步进异常 " + d.problem);
                    h.frame("step", d);
                    h.verify(n == 1 ? 1 : 2, 0);
                    check(DiscoveryProbe.box(d.copy).equals(h.expected(1, n)), "副本几何不符");
                    if (n == 1) {
                        h.user(MOUSE_DRAGGED, 2, d);
                        h.verify(2, 0);
                    }
                    check(h.commands.isEmpty() && !h.history.canUndo(), "提交前污染历史");
                }
                check(d.userMoves == 1, "用户持续拖动未收到");
                if (commit) {
                    check(d.commit().equals("announced"), "提交异常 " + d.problem);
                    h.frame("commit", d);
                    h.verify(2, 3);
                    check(h.history.canUndo() && d.liveChanges == 1 && d.notices == 1, "提交缺失");
                }
            }
            h.frame(commit ? "dispose" : "discard", null);
            check(d.commit().equals("refused") && counts.equals(h.listeners()), "旧手柄可重放或泄漏");
            int peer = commit ? 3 : 0;
            h.verify(2, peer);
            h.user(MOUSE_DRAGGED, 3, null);
            h.verify(3, peer);
            h.user(MOUSE_RELEASED, 3, null);
            h.verify(3, peer);
            check(Arrays.equals(h.events, new int[]{1, 3, 1}), "主端事件污染");
            h.replay(commit);
            return "{\"scale\":" + scale + ",\"reverse\":" + reverse + ",\"move\":" + move
                    + ",\"commit\":" + commit + ",\"liveChanges\":" + d.liveChanges
                    + ",\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 变更版本后再恢复表面状态，暂存依旧必须失效。 */
    private static String conflict(String mode) {
        try (var h = new Host(2., false, true)) {
            var d = Draft.begin(h.root, h.center, h.anchors[1], true);
            boolean released = mode.equals("user_up");
            try (d) {
                check(d != null && d.step(h.input(1, 1)), "冲突前步进");
                h.frame("step", d);
                h.verify(1, 0);
                switch (mode) {
                    case "user_up" -> h.user(MOUSE_RELEASED, 1, d);
                    case "target_back", "user_back" -> {
                        var item = h.subjects[mode.equals("user_back") ? 0 : 1];
                        var original = item.getTransformRestoreData();
                        item.willChange();
                        item.transform(AffineTransform.getTranslateInstance(6, 3));
                        item.changed();
                        apply(item, original);
                    }
                    case "grid_back" -> {
                        var old = h.view.getInvisibleConstrainer();
                        h.view.setInvisibleConstrainer(new GridConstrainer(8, 4));
                        h.view.setInvisibleConstrainer(old);
                    }
                    case "structure_back" -> {
                        var temporary = new RectangleFigure(346, 152, 8, 8);
                        h.work.add(temporary);
                        h.work.remove(temporary);
                    }
                    case "covered" -> {
                        var p = h.input(1, 1);
                        var cover = new JPanel();
                        cover.setBounds(p.x - 4, p.y - 4, 9, 9);
                        h.root.add(cover, 0);
                    }
                    default -> throw new IllegalArgumentException(mode);
                }
                check(d.commit().equals("refused") && !d.attempted && !d.step(h.input(1, 2)), "冲突后提交");
                h.frame("refused", d);
            }
            h.frame("discard", null);
            h.verify(1, 0);
            if (!released) {
                h.user(MOUSE_DRAGGED, 3, null);
                h.user(MOUSE_RELEASED, 3, null);
            }
            h.verify(released ? 1 : 3, 0);
            check(h.commands.size() == 1 && h.history.canUndo(), "意外污染用户历史");
            h.history.undo();
            h.frame("host undo", null);
            h.verify(0, 0);
            check(!h.history.canUndo(), "残留命令");
            return "{\"mode\":\"" + mode + "\",\"reason\":\"" + d.problem
                    + "\",\"attempted\":" + d.attempted + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 用户先接管目标、加工、松手。丢弃过时暂存不得覆盖用户已完成的两笔历史。 */
    private static String takeover() {
        try (var h = new Host(1., false, true)) {
            try (var d = Draft.begin(h.root, h.center, h.anchors[1], true)) {
                check(d != null && d.step(h.input(1, 1)), "用户接管前步进");
                h.frame("step", d);
                h.user(MOUSE_RELEASED, 1, d);
                var center = h.local(h.center);
                DiscoveryProbe.send(h.view, MOUSE_PRESSED, center);
                DiscoveryProbe.send(h.view, MOUSE_RELEASED, center);
                check(h.view.getSelectionCount() == 1 && h.view.isFigureSelected(h.subjects[1]), "接管未生效");
                h.frame("user selects B", d);
                Point p = h.local(h.target(1, true));
                DiscoveryProbe.send(h.view, MOUSE_PRESSED, p);
                p.translate(12, 8);
                DiscoveryProbe.send(h.view, MOUSE_DRAGGED, p);
                h.frame("user resizes B", d);
                DiscoveryProbe.send(h.view, MOUSE_RELEASED, p);
                var expected = new ArrayList<>(h.initial.get(1));
                expected.set(2, expected.get(2) + 12);
                expected.set(3, expected.get(3) + 8);
                check(d.commit().equals("refused") && !d.attempted && h.boxes().get(1).equals(expected)
                        && h.commands.size() == 2, "覆盖了用户提交");
                h.frame("refused", d);
            }
            var after = h.boxes();
            h.frame("discard", null);
            check(h.view.isFigureSelected(h.subjects[1]), "丢弃覆盖了用户选择");
            h.history.undo();
            h.frame("host undo", null);
            check(h.boxes().equals(List.of(h.expected(0, 1), h.initial.get(1))), "用户第二笔回退错误");
            h.history.undo();
            h.frame("host undo", null);
            check(!h.history.canUndo() && h.boxes().equals(h.initial), "用户原状态未恢复");
            h.history.redo();
            h.frame("host redo", null);
            h.history.redo();
            h.frame("host redo", null);
            check(after.equals(h.boxes()) && !h.history.canRedo(), "用户操作无法重做");
            return "{\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 负对照。即使副本未进作品，直接调用 trackEnd 也会经共享视图产生一条无效历史。 */
    private static String ghost() {
        try (var h = new Host(1., false, true)) {
            var clone = h.subjects[1].clone();
            var handle = new MoveHandle(clone, RelativeLocator.center());
            var start = h.local(h.center);
            var lead = h.local(h.input(1, 1));
            var samples = new ArrayList<List<Double>>();
            handle.setView(h.view);
            try {
                handle.trackStart(start, BUTTON1_DOWN_MASK);
                handle.trackStep(start, lead, BUTTON1_DOWN_MASK);
                samples.add(DiscoveryProbe.box(clone));
                h.frame("raw step", null);
                handle.trackEnd(start, lead, 0);
                samples.add(DiscoveryProbe.box(clone));
                h.frame("raw end", null);
            } finally {
                Draft.release(handle);
            }
            h.verify(1, 0);
            check(h.history.canUndo() && h.commands.size() == 1, "未复现副本入栈");
            h.user(MOUSE_RELEASED, 1, null);
            h.history.undo();
            h.frame("host undo", null);
            h.verify(0, 0);
            check(h.history.canUndo(), "副本命令未保留");
            h.history.undo();
            h.frame("host undo", null);
            h.verify(0, 0);
            samples.add(DiscoveryProbe.box(clone));
            check(samples.getFirst().equals(h.expected(1, 1)) && samples.getLast().equals(h.initial.get(1))
                    && !h.history.canUndo(), "回退没有作用于副本");
            return "{\"copySamples\":" + samples + ",\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 真实框架连接线会随端点同步变化。公开连接关系在接入前拒绝，保留直接应用的反例。 */
    private static String connected() {
        try (var h = new Host(1., false, true)) {
            var neighbor = new RectangleFigure(415, 160, 68, 52);
            var line = new LineConnectionFigure();
            var target = h.subjects[1];
            h.work.add(neighbor);
            line.setStartConnector(target.findConnector(target.getStartPoint(), line));
            line.setEndConnector(neighbor.findConnector(neighbor.getStartPoint(), line));
            h.work.add(line);
            line.updateConnection();
            var before = DiscoveryProbe.box(line);
            int count = h.commands.size();
            try (var denied = Draft.begin(h.root, h.center, h.anchors[1], true)) {
                check(denied == null && !Draft.independent(target, h.work.getChildren()), "没有发现连接");
            }
            h.verify(1, 0);
            check(count == h.commands.size() && before.equals(DiscoveryProbe.box(line)), "拒绝时误写");
            h.frame("refused", null);
            // 单独的无保护对照，以原生手柄在副本上步进，再直接应用变换。
            var copy = target.clone();
            var handle = new MoveHandle(copy, RelativeLocator.center());
            handle.setView(h.view);
            try {
                var p = h.local(h.center);
                handle.trackStart(p, BUTTON1_DOWN_MASK);
                handle.trackStep(p, h.local(h.input(1, 3)), BUTTON1_DOWN_MASK);
                h.verify(1, 0);
                check(before.equals(DiscoveryProbe.box(line)), "副本联动原对象");
                apply(target, copy.getTransformRestoreData());
            } finally {
                Draft.release(handle);
            }
            h.frame("raw apply", null);
            h.verify(1, 3);
            var after = DiscoveryProbe.box(line);
            check(!before.equals(after), "连接未联动");
            h.user(MOUSE_RELEASED, 1, null);
            return "{\"lineBefore\":" + before + ",\"lineAfter\":" + after + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 不可枚举的同步监听在 changed 中改动第三对象，公开调用不能提供原子提交保证。 */
    private static String reentrant() {
        try (var h = new Host(1., false, true)) {
            var witness = new RectangleFigure(415, 160, 68, 52);
            h.work.add(witness);
            var before = DiscoveryProbe.box(witness);
            var link = new FigureAdapter() {
                @Override public void figureChanged(FigureEvent e) {
                    witness.willChange();
                    witness.transform(AffineTransform.getTranslateInstance(5, 7));
                    witness.changed();
                }
            };
            h.subjects[1].addFigureListener(link);
            String result;
            try (var d = Draft.begin(h.root, h.center, h.anchors[1], true)) {
                check(d != null && d.step(h.input(1, 1)), "回调前手柄异常");
                h.verify(1, 0);
                check(before.equals(DiscoveryProbe.box(witness)), "暂存触发回调");
                h.frame("step", d);
                result = d.commit();
                h.frame("uncertain", d);
                check(result.equals("uncertain") && d.notices == 0 && d.commit().equals("refused"), "未知结果误报");
            } finally {
                h.subjects[1].removeFigureListener(link);
            }
            var after = DiscoveryProbe.box(witness);
            h.verify(1, 1);
            check(!before.equals(after), "未复现同步副作用");
            h.user(MOUSE_RELEASED, 1, null);
            return "{\"result\":\"" + result + "\",\"otherBefore\":" + before
                    + ",\"otherAfter\":" + after + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 全部操作在本地无头 EDT 顺序执行。 */
    private static void execute() {
        var runs = new ArrayList<String>();
        for (double scale : List.of(1., 1.25, 2.)) for (boolean reverse : List.of(false, true))
            for (boolean move : List.of(false, true)) for (boolean commit : List.of(false, true))
                runs.add(run(scale, reverse, move, commit));
        var conflicts = new ArrayList<String>();
        for (String mode : List.of("user_up", "target_back", "user_back", "grid_back", "structure_back", "covered"))
            conflicts.add(conflict(mode));
        System.out.println("{\"headless\":true,\"runs\":" + runs + ",\"conflicts\":" + conflicts
                + ",\"takeover\":" + takeover() + ",\"ghost\":" + ghost() + ",\"connected\":" + connected()
                + ",\"reentrant\":" + reentrant() + "}");
    }

    /** 仅接受显式无头模式，不接收路径或指令。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(IsolatedHandleProbe::execute);
    }
}
