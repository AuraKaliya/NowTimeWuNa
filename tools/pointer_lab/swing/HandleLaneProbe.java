import java.awt.Container;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.geom.Point2D;
import java.beans.PropertyChangeListener;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import javax.swing.JPanel;
import javax.swing.SwingUtilities;
import javax.swing.event.ChangeListener;
import javax.swing.event.UndoableEditListener;
import org.jhotdraw.draw.Constrainer;
import org.jhotdraw.draw.GridConstrainer;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.FigureListener;
import org.jhotdraw.draw.event.FigureSelectionListener;
import org.jhotdraw.draw.handle.Handle;
import org.jhotdraw.draw.handle.MoveHandle;
import org.jhotdraw.draw.locator.RelativeLocator;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.undo.UndoRedoManager;

import static java.awt.event.MouseEvent.*;

/** 单个原生视图和工具。用户正常拖动，另一端只驱动自有的原生 Handle。 */
public final class HandleLaneProbe {
    /** 数据变化即报告失败，不依赖 JVM 的断言开关。 */
    private static void check(boolean ok, String message) {
        if (!ok) throw new IllegalStateException(message);
    }

    /** 临时手柄不进入用户选区，不附到 SelectionTool 内部的手势跟踪器。 */
    private static final class Lane implements AutoCloseable {
        final Container root;
        final DiscoveryProbe.Binding source;
        final Figure primary, target;
        final Handle handle;
        final Point anchor;
        final Handle active;
        final Constrainer grid;
        final Point2D.Double constrainedStart;
        final List<Double> initial;
        List<Double> known;
        Point last;
        String blocked;
        boolean calling, ended, closed;
        int steps, edits, changes;
        final MouseAdapter owner = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) { block("owner_press"); }
            @Override public void mouseReleased(MouseEvent e) { block("owner_release"); }
        };
        final ChangeListener gridChanged = e -> block("constraint_mutated");
        final PropertyChangeListener properties = e -> {
            String p = e.getPropertyName();
            if (p != null && List.of("tool", "activeView", "scaleFactor", "drawing", "activeHandle",
                    "constrainer", "visibleConstrainer", "invisibleConstrainer", "constrainerVisible").contains(p)) block(p);
        };
        final FigureSelectionListener selection = e -> block("selection");
        final FigureAdapter geometry = new FigureAdapter() {
            @Override public void figureChanged(FigureEvent e) {
                if (calling) changes++;
                else block("external_change");
            }
        };
        final UndoableEditListener observer = e -> {
            if (!calling || !ended || ++edits > 1) block("unexpected_edit");
        };

        /** 只保存首次拒绝的原因。 */
        void block(String reason) {
            if (blocked == null) blocked = reason;
        }

        /** 以根坐标定位对象和手柄。无法唯一命中时释放所有已创建的手柄。 */
        static Lane begin(Container root, Point object, Point start, boolean move) {
            var scan = new DiscoveryProbe.Discovery(root);
            if (scan.bindings.size() != 1) return null;
            var b = scan.bindings.getFirst();
            var view = b.view();
            if (!b.valid(root) || view.getConstrainer() == null || !(b.tool() instanceof SelectionTool) || view.getSelectionCount() != 1
                    || !top(root, b, object) || !top(root, b, start)) return null;
            Figure f = view.findFigure(local(b, object));
            Point a = local(b, start);
            if (f == null || !f.isSelectable() || !f.isTransformable() || view.isFigureSelected(f)
                    || view.findHandle(a) != null
                    || b.work().getChildren().stream().noneMatch(child -> child == f)) return null;
            // MoveHandle 结束时用视图位移记历史，缩放或非单位映射下不执行。
            if (move && (!b.transform().isIdentity() || view.findFigure(a) != f)) return null;
            var handles = move ? List.<Handle>of(new MoveHandle(f, RelativeLocator.center()))
                    : f.createHandles(view.getHandleDetailLevel());
            Handle keep = null;
            try {
                Handle found = null;
                for (Handle h : handles) {
                    h.setView(view);
                    if (h.getOwner() != f || !h.contains(a)) continue;
                    if (found != null) return null;
                    found = h;
                }
                if (found == null) return null;
                var lane = new Lane(root, b, f, found, a);
                keep = found;
                boolean started = false;
                try {
                    lane.handle.trackStart(a, BUTTON1_DOWN_MASK);
                    started = lane.valid();
                    return started ? lane : null;
                } finally {
                    if (!started) lane.close();
                }
            } finally {
                for (Handle h : handles) if (h != keep) dispose(h);
            }
        }

        /** 根容器中的遮挡不可穿透。 */
        static boolean top(Container root, DiscoveryProbe.Binding b, Point p) {
            return SwingUtilities.getDeepestComponentAt(root, p.x, p.y) == b.view().getComponent();
        }

        /** 坐标只在宿主组件树中换算。 */
        static Point local(DiscoveryProbe.Binding b, Point p) {
            return new Point(p.x - b.origin().x, p.y - b.origin().y);
        }

        /** 仅解除本次创建的手柄。 */
        static void dispose(Handle h) {
            h.setView(null);
            h.dispose();
        }

        /** 在用户手势进行期间订阅原端接管、手柄变更、目标和命令的变化。 */
        Lane(Container root, DiscoveryProbe.Binding source, Figure target, Handle handle, Point anchor) {
            this.root = root;
            this.source = source;
            this.target = target;
            this.handle = handle;
            this.anchor = anchor;
            var view = source.view();
            active = view.getActiveHandle();
            primary = view.getSelectedFigures().iterator().next();
            initial = known = DiscoveryProbe.box(target);
            grid = view.getConstrainer();
            // 与原生 MoveHandle.trackStart 采用同一换算，保存数值副本，不能在步进时换新起点。
            var start = grid.constrainPoint(view.viewToDrawing(anchor));
            constrainedStart = new Point2D.Double(start.x, start.y);
            grid.addChangeListener(gridChanged);
            view.addMouseListener(owner);
            view.addPropertyChangeListener(properties);
            view.addFigureSelectionListener(selection);
            source.editor().addPropertyChangeListener(properties);
            source.work().addUndoableEditListener(observer);
            target.addFigureListener(geometry);
        }

        /** 允许用户继续操作原图形。新按下、松手、变更选择或来源失效优先。 */
        boolean valid() {
            return !closed && blocked == null && source.valid(root)
                    && source.view().getConstrainer() == grid
                    && constrainedStart.equals(grid.constrainPoint(source.view().viewToDrawing(anchor)))
                    && DiscoveryProbe.selected(source, primary) && source.view().getActiveHandle() == active
                    && source.work().getChildren().stream().anyMatch(f -> f == target) && target.isTransformable()
                    && handle.getOwner() == target && known.equals(DiscoveryProbe.box(target));
        }

        /** MoveHandle 的约束位移和模型位移必须一致，否则不发出下一步。 */
        boolean sameDelta(Point p) {
            var v = source.view();
            var b = grid.constrainPoint(v.viewToDrawing(p));
            return b.x - constrainedStart.x == p.x - anchor.x && b.y - constrainedStart.y == p.y - anchor.y;
        }

        /** 独立读取实际累计位移，核对 MoveHandle 结束时将按视图位移生成的命令。 */
        boolean matchesMove(Point p, List<Double> box) {
            return box.get(0) - initial.get(0) == p.x - anchor.x && box.get(1) - initial.get(1) == p.y - anchor.y
                    && box.get(2).equals(initial.get(2)) && box.get(3).equals(initial.get(3));
        }

        /** 仅对新位移调用一次原生跟踪，要求目标真实变化且原对象未动。 */
        boolean step(Point point) {
            if (!valid() || ended || !top(root, source, point)) {
                block("binding");
                return false;
            }
            Point p = local(source, point);
            if (handle instanceof MoveHandle && !sameDelta(p)) {
                block("transform");
                return false;
            }
            var before = DiscoveryProbe.box(primary);
            int previous = changes;
            calling = true;
            try {
                handle.trackStep(anchor, p, BUTTON1_DOWN_MASK);
                steps++;
            } finally {
                calling = false;
            }
            var next = DiscoveryProbe.box(target);
            if (!before.equals(DiscoveryProbe.box(primary)) || changes == previous || known.equals(next)) block("feedback");
            if (handle instanceof MoveHandle && !matchesMove(p, next)) block("actual_delta");
            known = next;
            last = p;
            return valid();
        }

        /** 仅在已确认点结算，不能把原生编辑公告当作历史验证。 */
        boolean finish() {
            if (!valid() || ended || last == null || !top(root, source,
                    new Point(last.x + source.origin().x, last.y + source.origin().y))) {
                if (!ended) block("finish");
                return false;
            }
            if (handle instanceof MoveHandle && (!sameDelta(last) || !matchesMove(last, known))) {
                block("finish_delta");
                return false;
            }
            var before = DiscoveryProbe.box(primary);
            calling = ended = true;
            try {
                handle.trackEnd(anchor, last, 0);
            } finally {
                calling = false;
            }
            return valid() && edits == 1 && before.equals(DiscoveryProbe.box(primary));
        }

        /** 强制释放不隐式调用 trackEnd，不向用户视图补送任何输入。 */
        @Override public void close() {
            if (closed) return;
            closed = true;
            var view = source.view();
            view.removeMouseListener(owner);
            view.removePropertyChangeListener(properties);
            view.removeFigureSelectionListener(selection);
            source.editor().removePropertyChangeListener(properties);
            grid.removeChangeListener(gridChanged);
            source.work().removeUndoableEditListener(observer);
            target.removeFigureListener(geometry);
            dispose(handle);
        }
    }

    /** 审计专用图形只计数公开注册，不修改库的手势或变换实现。 */
    private static final class Counted extends RectangleFigure {
        private static final long serialVersionUID = 1L;
        final transient IdentityHashMap<FigureListener, Integer> refs = new IdentityHashMap<>();
        Counted() { super(240, 104, 72, 64); }
        @Override public void addFigureListener(FigureListener l) {
            super.addFigureListener(l);
            refs.merge(l, 1, Integer::sum);
        }
        @Override public void removeFigureListener(FigureListener l) {
            super.removeFigureListener(l);
            if (refs.merge(l, -1, Integer::sum) == 0) refs.remove(l);
        }
    }

    private static final int[][] DX = {{0, 12, -8, 20}, {0, -8, 12, -16}};
    private static final int[][] DY = {{0, 4, -8, 16}, {0, -4, 8, 4}};

    /** 每个合成宿主自始至终只有一个编辑器、一个视图、一把 SelectionTool。 */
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
        final List<List<Integer>> points = new ArrayList<>();
        final List<String> pointSources = new ArrayList<>();
        final MouseAdapter counter = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) {
                events[0]++;
                sample(e.getPoint(), "mousePressed");
            }
            @Override public void mouseDragged(MouseEvent e) {
                events[1]++;
                sample(e.getPoint(), "mouseDragged");
            }
            @Override public void mouseReleased(MouseEvent e) {
                events[2]++;
                sample(e.getPoint(), "mouseReleased");
            }
        };
        final Figure[] figures;
        final Point[] anchors;
        final Point center;
        final List<List<Double>> original;
        final String kind;

        /** 经原生点击选择第一个对象，握住其缩放手柄并先拖动一次。 */
        Host(double scale, boolean reverse, String kind, boolean audit) {
            this.kind = kind;
            Figure a = new RectangleFigure(44, 44, 80, 56);
            Figure b = audit ? new Counted() : new EllipseFigure(240, 104, 72, 64);
            work.add(a);
            work.add(b);
            figures = reverse ? new Figure[]{b, a} : new Figure[]{a, b};
            work.addUndoableEditListener(history);
            work.addUndoableEditListener(observer);
            root.setSize(830, 490);
            var inner = new JPanel(null);
            inner.setBounds(12, 23, 790, 450);
            root.add(inner);
            inner.add(view);
            view.setDrawing(work);
            view.setBounds(11, 7, 760, 430);
            view.setScaleFactor(scale);
            editor.add(view);
            editor.setTool(tool);
            center = target(1, "move");
            anchors = new Point[]{target(0, "se"), target(1, kind)};
            Point p = local(target(0, "move"));
            DiscoveryProbe.send(view, MOUSE_PRESSED, p);
            DiscoveryProbe.send(view, MOUSE_RELEASED, p);
            view.addMouseListener(counter);
            view.addMouseMotionListener(counter);
            original = boxes();
            frame("initial");
            user(MOUSE_PRESSED, 0);
            user(MOUSE_DRAGGED, 1);
            verify(1, 0);
        }

        /** 由独立宿主提供坐标，接入器不持有宿主和历史。 */
        Point target(int side, String part) {
            var r = figures[side].getBounds();
            Point p = view.drawingToView(switch (part) {
                case "se" -> new Point2D.Double(r.getMaxX(), r.getMaxY());
                case "nw" -> new Point2D.Double(r.x, r.y);
                case "move" -> new Point2D.Double(r.getCenterX(), r.getCenterY());
                default -> throw new IllegalArgumentException(part);
            });
            p.translate(23, 30);
            return p;
        }

        /** 输入使用根坐标。 */
        Point input(int side, int n) {
            Point p = new Point(anchors[side]);
            p.translate((int) (DX[side][n] * view.getScaleFactor()), (int) (DY[side][n] * view.getScaleFactor()));
            return p;
        }

        /** 只使用已知组件偏移。 */
        Point local(Point p) { return new Point(p.x - 23, p.y - 30); }

        /** 区分组件监听实收坐标与手柄公开方法的直接调用参数。 */
        void sample(Point p, String source) {
            Point o = DiscoveryProbe.offset(root, view);
            points.add(List.of(p.x + o.x, p.y + o.y));
            pointSources.add("\"" + source + "\"");
        }

        /** 主端始终经唯一的组件和工具处理。 */
        void user(int type, int n) {
            Point p = local(input(0, n));
            DiscoveryProbe.send(view, type, p);
            frame(type == MOUSE_PRESSED ? "user down" : type == MOUSE_DRAGGED ? "user drag" : "user up");
        }

        /** 直接采集原始边界。 */
        List<List<Double>> boxes() {
            return List.of(DiscoveryProbe.box(figures[0]), DiscoveryProbe.box(figures[1]));
        }

        /** 记录收到的事件、选择及命令，核对唯一视图绑定。 */
        void frame(String action) {
            var bindings = new DiscoveryProbe.Discovery(root).bindings;
            check(bindings.size() == 1 && bindings.getFirst().valid(root) && bindings.getFirst().work() == work
                    && editor.getDrawingViews().size() == 1 && editor.getActiveView() == view
                    && editor.getTool() == tool && !view.isDisplayable(), "原视图改变");
            int selected = view.getSelectionCount() == 1
                    ? Arrays.asList(figures).indexOf(view.getSelectedFigures().iterator().next()) : -1;
            trace.add("{\"action\":\"" + action + "\",\"geometry\":" + boxes() + ",\"ownerEvents\":"
                    + Arrays.toString(events) + ",\"selected\":" + selected + ",\"commands\":" + commands.size()
                    + ",\"canUndo\":" + history.canUndo() + "}");
        }

        /** 分别检查用户右下角、另一对象左上角或右下角缩放和整体移动。 */
        void verify(int user, int peer) {
            check(view.getSelectionCount() == 1 && view.isFigureSelected(figures[0]), "用户选择改变");
            for (int i = 0; i < 2; i++) {
                int n = i == 0 ? user : peer, dx = DX[i][n], dy = DY[i][n];
                var r = new ArrayList<>(original.get(i));
                if (i == 1 && !kind.equals("se")) {
                    r.set(0, r.get(0) + dx);
                    r.set(1, r.get(1) + dy);
                }
                if (i == 0 || !kind.equals("move")) {
                    int sign = i == 1 && kind.equals("nw") ? -1 : 1;
                    r.set(2, r.get(2) + sign * dx);
                    r.set(3, r.get(3) + sign * dy);
                }
                check(boxes().get(i).equals(r), "边界异常 " + i + " " + r + " " + boxes().get(i));
            }
        }

        /** 可枚举的原端监听数量。 */
        List<Integer> counts() {
            return List.of(view.getMouseListeners().length, view.getMouseMotionListeners().length,
                    view.getPropertyChangeListeners().length, view.getKeyListeners().length);
        }

        /** 销毁本次专用宿主。 */
        @Override public void close() {
            work.removeUndoableEditListener(observer);
            work.removeUndoableEditListener(history);
            view.removeMouseListener(counter);
            view.removeMouseMotionListener(counter);
            for (var f : List.copyOf(view.getSelectedFigures())) view.removeFromSelection(f);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
            history.discardAllEdits();
        }
    }

    /** 在原手势中间加入手柄，提交后卸载，用户随后完成原有手势。 */
    private static String run(double scale, boolean reverse, String kind, boolean stop) {
        try (var h = new Host(scale, reverse, kind, false)) {
            var counts = h.counts();
            var lane = Lane.begin(h.root, h.center, h.anchors[1], kind.equals("move"));
            int n = stop ? 2 : 3;
            try (lane) {
                check(lane != null && lane.target == h.figures[1], "手柄接入 " + scale + " " + kind);
                h.frame("handle start");
                h.verify(1, 0);
                for (int i = 1; i <= n; i++) {
                    check(lane.step(h.input(1, i)), "手柄步进 " + lane.blocked);
                    h.frame("handle step");
                    h.verify(i == 1 ? 1 : 2, i);
                    if (i == 1) {
                        h.user(MOUSE_DRAGGED, 2);
                        h.verify(2, 1);
                    }
                }
                check(h.commands.isEmpty() && !h.history.canUndo(), "过早入栈");
                check(lane.finish() && !lane.finish(), "手柄结算");
                h.frame(stop ? "handle stop" : "handle end");
                h.verify(2, n);
                check(h.history.canUndo() && h.commands.size() == 1, "第二路命令缺失");
            }
            h.frame("dispose");
            check(!lane.step(h.input(1, 1)) && counts.equals(h.counts())
                    && Arrays.equals(h.events, new int[]{1, 2, 0}), "临时手柄污染原端");
            h.user(MOUSE_DRAGGED, 3);
            h.verify(3, n);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, n);
            check(Arrays.equals(h.events, new int[]{1, 3, 1}) && h.commands.size() == 2, "原端事件或命令异常");
            h.history.undo();
            h.frame("host undo");
            h.verify(0, n);
            h.history.undo();
            h.frame("host undo");
            h.verify(0, 0);
            check(!h.history.canUndo(), "多余历史");
            h.history.redo();
            h.frame("host redo");
            h.verify(0, n);
            h.history.redo();
            h.frame("host redo");
            h.verify(3, n);
            check(!h.history.canRedo(), "多余重做");
            return "{\"scale\":" + scale + ",\"reverse\":" + reverse + ",\"handle\":\"" + kind
                    + "\",\"stop\":" + stop + ",\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 原始负对照在隔离夹具直接调用库，不对库的坐标和历史做修正。 */
    private static String rawMove(double scale) {
        try (var h = new Host(scale, false, "move", false)) {
            var handle = new MoveHandle(h.figures[1], RelativeLocator.center());
            handle.setView(h.view);
            Point anchor = h.local(h.center), end = h.local(h.input(1, 3));
            try {
                handle.trackStart(anchor, BUTTON1_DOWN_MASK);
                h.frame("handle start");
                for (int i = 1; i <= 3; i++) {
                    handle.trackStep(anchor, h.local(h.input(1, i)), BUTTON1_DOWN_MASK);
                    h.frame("handle step");
                    h.verify(1, i);
                }
                handle.trackEnd(anchor, end, 0);
                h.frame("handle end");
            } finally {
                Lane.dispose(handle);
            }
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 3);
            h.history.undo();
            h.frame("host undo");
            h.verify(0, 3);
            h.history.undo();
            h.frame("host undo");
            boolean restored = h.boxes().equals(h.original);
            check(restored == (scale == 1.) && !h.history.canUndo() && h.commands.size() == 2, "平移负对照变化");
            h.history.redo();
            h.frame("host redo");
            h.verify(0, 3);
            h.history.redo();
            h.frame("host redo");
            h.verify(3, 3);
            return "{\"scale\":" + scale + ",\"restored\":" + restored + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 同一组根坐标和操作次序。唯一实验变量是第二路走原视图还是原生 MoveHandle。 */
    private static String comparison(boolean independent) {
        try (var h = new Host(1., false, "move", false)) {
            var before = h.boxes().getFirst();
            if (independent) {
                try (var lane = Lane.begin(h.root, h.center, h.input(1, 0), true)) {
                    check(lane != null, "平移手柄未接入");
                    h.sample(lane.anchor, "trackStart");
                    h.frame("handle start");
                    check(lane.step(h.input(1, 1)), "平移步进");
                    h.sample(lane.last, "trackStep");
                    h.frame("handle step");
                    check(lane.finish(), "平移命令");
                    h.sample(lane.last, "trackEnd");
                    h.frame("handle end");
                }
                h.verify(1, 1);
            } else {
                var anchor = h.local(h.input(1, 0));
                var lead = h.local(h.input(1, 1));
                DiscoveryProbe.send(h.view, MOUSE_PRESSED, anchor);
                h.frame("peer down");
                check(h.view.isFigureSelected(h.figures[1]), "混投未重定向选择");
                DiscoveryProbe.send(h.view, MOUSE_DRAGGED, lead);
                h.frame("peer drag");
                DiscoveryProbe.send(h.view, MOUSE_RELEASED, lead);
                h.frame("peer up");
            }
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            boolean resumed = !h.boxes().getFirst().equals(before);
            if (independent) {
                h.verify(3, 1);
                check(resumed && h.commands.size() == 2, "原手势未恢复");
                h.history.undo();
                h.frame("host undo");
                h.verify(0, 1);
                h.history.undo();
                h.frame("host undo");
                h.verify(0, 0);
                h.history.redo();
                h.frame("host redo");
                h.verify(0, 1);
                h.history.redo();
                h.frame("host redo");
                h.verify(3, 1);
            } else check(!resumed && !h.history.canUndo() && h.view.getSelectionCount() == 2, "混投未复现");
            check(h.points.size() == 7 && h.pointSources.size() == 7 && Arrays.stream(h.events).sum()
                    == (independent ? 4 : 7), "实收事件和手柄参数数量");
            return "{\"selectionCount\":" + h.view.getSelectionCount() + ",\"resumed\":" + resumed
                    + ",\"rootPoints\":" + h.points + ",\"pointSources\":" + h.pointSources
                    + ",\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 已确认手柄命中前拒绝同对象、无手柄和不适用的平移，避免先动后判。 */
    private static String refuse(String mode) {
        double scale = mode.equals("move125") ? 1.25 : 2.;
        try (var h = new Host(scale, false, "move", true)) {
            var counted = (Counted) h.figures[1];
            var before = new IdentityHashMap<>(counted.refs);
            var object = mode.equals("same") ? h.target(0, "move") : h.center;
            var anchor = mode.equals("same") ? h.target(0, "se") : h.center;
            try (var lane = Lane.begin(h.root, object, anchor, mode.startsWith("move"))) {
                check(lane == null, "应拒绝 " + mode);
            }
            check(counted.refs.equals(before) && !h.history.canUndo(), "拒绝后监听或历史变化");
            h.verify(1, 0);
            h.frame("refuse");
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 0);
            return "{\"mode\":\"" + mode + "\",\"scale\":" + scale + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 中断不伪造结算。用户手势可独立完成，记录第二路尚未记入历史的残留。 */
    private static String interrupt(String mode) {
        try (var h = new Host(2., false, "se", true)) {
            var counted = (Counted) h.figures[1];
            var before = new IdentityHashMap<>(counted.refs);
            var listeners = h.counts();
            boolean userUp = mode.equals("user_up");
            var lane = Lane.begin(h.root, h.center, h.anchors[1], false);
            try (lane) {
                check(lane != null && lane.step(h.input(1, 1)), "中断前步进");
                h.frame("handle step");
                h.verify(1, 1);
                switch (mode) {
                    case "user_up" -> h.user(MOUSE_RELEASED, 1);
                    case "scale_back" -> {
                        double scale = h.view.getScaleFactor();
                        h.view.setScaleFactor(1.);
                        h.view.setScaleFactor(scale);
                    }
                    case "covered" -> {
                        Point p = h.input(1, 2);
                        var cover = new JPanel();
                        cover.setBounds(p.x - 4, p.y - 4, 9, 9);
                        h.root.add(cover, 0);
                    }
                    case "target_signal" -> {
                        counted.willChange();
                        counted.changed();
                    }
                    default -> throw new IllegalArgumentException(mode);
                }
                check(!lane.step(h.input(1, 2)) && !lane.finish() && lane.steps == 1 && !lane.ended
                        && lane.blocked != null, "失效手柄仍执行");
            }
            h.frame("forced dispose");
            h.verify(1, 1);
            check(counted.refs.equals(before) && listeners.equals(h.counts()), "中断释放不干净");
            if (!userUp) {
                h.user(MOUSE_DRAGGED, 3);
                h.user(MOUSE_RELEASED, 3);
            }
            h.verify(userUp ? 1 : 3, 1);
            check(h.commands.size() == 1 && h.history.canUndo(), "用户手势受影响");
            h.history.undo();
            h.frame("host undo");
            h.verify(0, 1);
            check(!h.history.canUndo(), "中断发生额外命令");
            return "{\"mode\":\"" + mode + "\",\"reason\":\"" + lane.blocked
                    + "\",\"ended\":" + lane.ended + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 用户结束自己的拖动后接管第二路对象，退出手柄不能恢复旧选择或改写用户的新变换。 */
    private static String takeover() {
        try (var h = new Host(1., false, "se", false)) {
            var lane = Lane.begin(h.root, h.center, h.anchors[1], false);
            try (lane) {
                check(lane != null && lane.step(h.input(1, 1)), "接管前操作");
                h.frame("handle step");
                h.user(MOUSE_RELEASED, 1);
                Point p = h.local(h.target(1, "move"));
                DiscoveryProbe.send(h.view, MOUSE_PRESSED, p);
                DiscoveryProbe.send(h.view, MOUSE_RELEASED, p);
                check(h.view.getSelectionCount() == 1 && h.view.isFigureSelected(h.figures[1]), "用户接管失败");
                h.frame("user selects peer");
                check(!lane.step(h.input(1, 2)) && !lane.finish() && !lane.ended, "接管后仍执行");
            }
            var current = h.boxes();
            Point p = h.local(h.target(1, "se"));
            DiscoveryProbe.send(h.view, MOUSE_PRESSED, p);
            h.frame("user down on peer");
            p.translate(12, 8);
            DiscoveryProbe.send(h.view, MOUSE_DRAGGED, p);
            h.frame("user drag on peer");
            DiscoveryProbe.send(h.view, MOUSE_RELEASED, p);
            h.frame("user up on peer");
            var expected = new ArrayList<>(current.get(1));
            expected.set(2, expected.get(2) + 12);
            expected.set(3, expected.get(3) + 8);
            check(h.boxes().equals(List.of(current.getFirst(), expected)) && h.commands.size() == 2
                    && h.view.isFigureSelected(h.figures[1]), "接管后用户操作错位");
            h.history.undo();
            h.frame("host undo");
            check(h.boxes().equals(current), "用户新命令回退异常");
            h.history.undo();
            h.frame("host undo");
            check(h.boxes().equals(List.of(h.original.getFirst(), current.get(1))) && !h.history.canUndo(),
                    "接管残留异常");
            return "{\"ended\":" + lane.ended + ",\"announced\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 保持主端按住，交替使用三种真实手柄，每次完成后回退，检查重复注册。 */
    private static String lifecycle() {
        try (var h = new Host(1., false, "se", true)) {
            var shape = (Counted) h.figures[1];
            var before = new IdentityHashMap<>(shape.refs);
            var listeners = h.counts();
            var counts = new ArrayList<Integer>();
            for (int i = 0; i < 12; i++) {
                String part = List.of("se", "nw", "move").get(i % 3);
                Point p = h.target(1, part);
                var lane = Lane.begin(h.root, h.center, p, part.equals("move"));
                try (lane) {
                    p.translate(12, 8);
                    check(lane != null && lane.step(p) && lane.finish(), "循环手柄");
                }
                check(!lane.finish() && before.equals(shape.refs) && h.counts().equals(listeners), "监听泄漏");
                counts.add(shape.refs.values().stream().mapToInt(Integer::intValue).sum());
                h.history.undo();
                h.verify(1, 0);
            }
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 0);
            check(h.commands.size() == counts.size() + 1 && Arrays.equals(h.events, new int[]{1, 2, 1}), "循环异常");
            return "{\"shapeBefore\":" + before.size() + ",\"shapeAfter\":" + counts
                    + ",\"viewBefore\":" + listeners + ",\"viewAfter\":" + h.counts() + "}";
        }
    }

    /** 用相同网格变化对比直接调用库和接入器，仅原始负对照允许产生错误历史。 */
    private static String gridCase(String mode) {
        try (var h = new Host(1., false, "move", false)) {
            boolean raw = mode.equals("raw_replace");
            boolean fixed = mode.equals("stable");
            if (fixed) h.view.setInvisibleConstrainer(new GridConstrainer(8, 4));
            var original = (GridConstrainer) h.view.getConstrainer();
            var p = h.local(h.center);
            var start = original.constrainPoint(h.view.viewToDrawing(p));
            boolean step, end;
            String reason;
            if (raw) {
                var direct = new MoveHandle(h.figures[1], RelativeLocator.center());
                direct.setView(h.view);
                try {
                    Point lead = h.local(h.input(1, 1));
                    direct.trackStart(p, BUTTON1_DOWN_MASK);
                    h.frame("handle start");
                    h.view.setInvisibleConstrainer(new GridConstrainer(8, 4));
                    direct.trackStep(p, lead, BUTTON1_DOWN_MASK);
                    h.frame("handle step");
                    direct.trackEnd(p, lead, 0);
                    h.frame("handle end");
                    step = end = true;
                    reason = "raw";
                } finally {
                    Lane.dispose(direct);
                }
            } else {
                try (var lane = Lane.begin(h.root, h.center, h.anchors[1], true)) {
                    check(lane != null && lane.constrainedStart.equals(start), "约束后的起点");
                    h.frame("handle start");
                    switch (mode) {
                        case "replace" -> h.view.setInvisibleConstrainer(new GridConstrainer(8, 4));
                        case "same_values" -> h.view.setInvisibleConstrainer(new GridConstrainer(1, 1));
                        case "replace_back" -> {
                            h.view.setInvisibleConstrainer(new GridConstrainer(8, 4));
                            h.view.setInvisibleConstrainer(original);
                        }
                        case "mutate", "mutate_back", "listener_lost" -> {
                            if (mode.equals("listener_lost")) original.removeChangeListener(lane.gridChanged);
                            double w = original.getWidth(), height = original.getHeight();
                            original.setWidth(8);
                            original.setHeight(4);
                            if (mode.equals("mutate_back")) {
                                original.setWidth(w);
                                original.setHeight(height);
                            }
                        }
                        case "stable" -> check(start.x != p.x, "未检验实际吸附起点");
                        default -> throw new IllegalArgumentException(mode);
                    }
                    step = lane.step(h.input(1, 1));
                    h.frame(step ? "handle step" : "step refused");
                    end = lane.finish();
                    h.frame(end ? "handle end" : "end refused");
                    reason = lane.blocked;
                    check(step == fixed && end == fixed && lane.steps == (fixed ? 1 : 0)
                            && lane.ended == fixed && (fixed || reason != null), "约束改变后仍执行 " + mode);
                    h.verify(1, fixed ? 1 : 0);
                }
            }
            var now = h.view.getConstrainer().constrainPoint(h.view.viewToDrawing(p));
            h.user(MOUSE_RELEASED, 1);
            int count = raw || fixed ? 2 : 1;
            check(h.commands.size() == count, "约束对照命令数");
            for (int i = 0; i < count; i++) {
                h.history.undo();
                h.frame("host undo");
            }
            var actual = h.boxes();
            check(!h.history.canUndo() && actual.getFirst().equals(h.original.getFirst()), "用户命令未正确撤销");
            if (raw) {
                var expected = new ArrayList<>(h.original.get(1));
                expected.set(0, expected.get(0) + 4);
                check(expected.equals(actual.get(1)), "网格切换残留未复现");
            } else h.verify(0, 0);
            return "{\"mode\":\"" + mode + "\",\"step\":" + step + ",\"end\":" + end
                    + ",\"reason\":" + (reason == null ? "null" : "\"" + reason + "\"")
                    + ",\"start\":[" + start.x + "," + start.y + "],\"remapped\":[" + now.x + "," + now.y
                    + "],\"restored\":" + actual.equals(h.original) + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 事件按顺序交错，不向操作系统发送输入。 */
    private static void execute() {
        var runs = new ArrayList<String>();
        for (boolean reverse : List.of(false, true)) {
            for (double scale : List.of(1., 1.25, 2.))
                for (String kind : List.of("se", "nw")) runs.add(run(scale, reverse, kind, false));
            runs.add(run(1., reverse, "move", false));
        }
        runs.add(run(2., false, "nw", true));
        var grid = new ArrayList<String>();
        for (String mode : List.of("raw_replace", "replace", "same_values", "replace_back",
                "mutate", "mutate_back", "listener_lost", "stable"))
            grid.add(gridCase(mode));
        var refused = new ArrayList<String>();
        var interrupted = new ArrayList<String>();
        for (var mode : List.of("same", "miss", "move125", "move200")) refused.add(refuse(mode));
        for (var mode : List.of("user_up", "covered", "scale_back", "target_signal")) interrupted.add(interrupt(mode));
        System.out.println("{\"headless\":true,\"constraints\":" + grid + ",\"runs\":" + runs + ",\"rawMove\":["
                + rawMove(1.) + "," + rawMove(1.25) + "," + rawMove(2.) + "],\"mixed\":" + comparison(false)
                + ",\"matched\":" + comparison(true) + ",\"takeover\":" + takeover()
                + ",\"refused\":" + refused + ",\"interrupted\":" + interrupted + ",\"lifecycle\":" + lifecycle() + "}");
    }

    /** 拒绝有界面进程和命令行参数。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(HandleLaneProbe::execute);
    }
}
