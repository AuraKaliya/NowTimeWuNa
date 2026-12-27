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
import javax.swing.JViewport;
import javax.swing.SwingUtilities;
import javax.swing.event.UndoableEditListener;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.DrawingEditor;
import org.jhotdraw.draw.DrawingView;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.CompositeFigureListener;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.FigureListener;
import org.jhotdraw.draw.event.FigureSelectionListener;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.undo.UndoRedoManager;

import static java.awt.event.MouseEvent.*;

/** 原宿主仅有一个活动视图。临时原生工具在独立的无窗口视图中编辑同一个 Drawing。 */
public final class SingleToolProbe {
    /** 无需 JVM 的断言开关。 */
    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }

    /** 只有根容器和目标坐标来自调用方。不得利用宿主的图形或历史引用选择目标。 */
    private static Lease attach(Container root, Point point) {
        var scan = new DiscoveryProbe.Discovery(root);
        if (scan.bindings.size() != 1) return null;
        var b = scan.bindings.getFirst();
        var view = b.view();
        if (!b.valid(root) || !(b.tool() instanceof SelectionTool)
                || view.getSelectedFigures().size() != 1
                || SwingUtilities.getDeepestComponentAt(root, point.x, point.y) != view.getComponent()) return null;
        var local = new Point(point.x - b.origin().x, point.y - b.origin().y);
        Figure target = view.findFigure(local);
        Figure primary = view.getSelectedFigures().iterator().next();
        if (target == null || target == primary || view.findHandle(local) != null
                || !DiscoveryProbe.selected(b, primary) || !target.isSelectable()
                || b.work().getChildren().stream().noneMatch(f -> f == target)) return null;
        Lease lease = new Lease(root, b, primary, target);
        boolean ready = false;
        try {
            ready = lease.install(local);
            return ready ? lease : null;
        } finally {
            if (!ready) lease.close();
        }
    }

    /** 持有独立的编辑器、视图和原生工具，绝不把它们挂到用户的组件树中。 */
    private static final class Lease implements AutoCloseable {
        final Container root;
        final DiscoveryProbe.Binding source;
        final Figure primary, target;
        final DefaultDrawingView view = new DefaultDrawingView();
        final DefaultDrawingEditor editor = new DefaultDrawingEditor();
        final SelectionTool tool = new SelectionTool();
        DiscoveryProbe.Binding privateView;
        Point last;
        boolean down, closed, sending, releasing;
        String blocked;
        int sends, announced;
        List<Double> known;
        final PropertyChangeListener properties = e -> {
            String p = e.getPropertyName();
            if (DrawingEditor.TOOL_PROPERTY.equals(p) || DrawingEditor.ACTIVE_VIEW_PROPERTY.equals(p)
                    || DrawingView.DRAWING_PROPERTY.equals(p) || "scaleFactor".equals(p)) blocked = p;
        };
        final FigureSelectionListener selection = e -> blocked = "selection";
        final MouseAdapter owner = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) { blocked = "owner_press"; }
            @Override public void mouseReleased(MouseEvent e) { blocked = "owner_release"; }
        };
        final UndoableEditListener edits = e -> {
            if (!releasing || ++announced > 1) blocked = "foreign_edit";
        };
        final FigureAdapter changed = new FigureAdapter() {
            @Override public void figureChanged(FigureEvent e) {
                if (!sending) blocked = "foreign_change";
            }
        };

        /** 缓存初始绑定及第二路图形的最后确认边界。 */
        Lease(Container root, DiscoveryProbe.Binding source, Figure primary, Figure target) {
            this.root = root;
            this.source = source;
            this.primary = primary;
            this.target = target;
            known = DiscoveryProbe.box(target);
        }

        /** 复核两视图变换相同，再经原生命中和按下松手建立第二路选择。 */
        boolean install(Point local) {
            view.setDrawing(source.work());
            view.setSize(source.view().getComponent().getSize());
            view.setScaleFactor(source.view().getScaleFactor());
            editor.add(view);
            editor.setTool(tool);
            privateView = new DiscoveryProbe.Discovery(view).bindings.getFirst();
            source.view().addPropertyChangeListener(properties);
            source.editor().addPropertyChangeListener(properties);
            source.view().addFigureSelectionListener(selection);
            source.view().addMouseListener(owner);
            view.addPropertyChangeListener(properties);
            editor.addPropertyChangeListener(properties);
            source.work().addUndoableEditListener(edits);
            target.addFigureListener(changed);
            if (!stable() || view.findFigure(local) != target || view.findHandle(local) != null) return false;
            DiscoveryProbe.send(view, MOUSE_PRESSED, local);
            if (!stable()) return false;
            DiscoveryProbe.send(view, MOUSE_RELEASED, local);
            return stable() && DiscoveryProbe.selected(privateView, target);
        }

        /** 主端可以持续改变自己的几何，但不能改变第二路目标或输入绑定。 */
        boolean stable() {
            return !closed && blocked == null && source.valid(root) && privateView.valid(view)
                    && source.tool() != tool && source.editor() != editor && source.view() != view
                    && view.getParent() == null && !view.isDisplayable() && view.getDrawing() == source.work()
                    && source.transform().equals(privateView.transform())
                    && source.view().getComponent().getSize().equals(view.getSize())
                    && DiscoveryProbe.selected(source, primary) && known.equals(DiscoveryProbe.box(target));
        }

        /** 只向自己创建的视图派发。松手复用最后确认点，边界不明时不补发。 */
        boolean input(int event, Point point) {
            if (!stable() || !DiscoveryProbe.selected(privateView, target) || down == (event == MOUSE_PRESSED)
                    || (event != MOUSE_PRESSED && event != MOUSE_DRAGGED && event != MOUSE_RELEASED)
                    || (point == null && event != MOUSE_RELEASED)) {
                if (blocked == null) blocked = "binding";
                return false;
            }
            Point p = point == null ? last : new Point(point.x - source.origin().x, point.y - source.origin().y);
            if (p == null || (event == MOUSE_RELEASED && !p.equals(last))
                    || SwingUtilities.getDeepestComponentAt(root, p.x + source.origin().x,
                            p.y + source.origin().y) != source.view().getComponent()) {
                blocked = "hit";
                return false;
            }
            if (event == MOUSE_PRESSED) {
                var h = view.findHandle(p);
                if ((h == null ? view.findFigure(p) : h.getOwner()) != target) {
                    blocked = "target";
                    return false;
                }
            }
            List<Double> before = DiscoveryProbe.box(primary);
            // 原生工具在自己的松手内发出同步公告。绝不把公告直接认作宿主入栈。
            sending = true;
            releasing = event == MOUSE_RELEASED;
            try {
                DiscoveryProbe.send(view, event, p);
                sends++;
            } finally {
                sending = releasing = false;
            }
            down = event != MOUSE_RELEASED;
            last = p;
            if (event == MOUSE_DRAGGED) known = DiscoveryProbe.box(target);
            if (!stable() || !before.equals(DiscoveryProbe.box(primary))
                    || !DiscoveryProbe.selected(privateView, target)) blocked = "feedback";
            return blocked == null;
        }

        /** 只释放自有资源。逐项取消选择，以便 JHotDraw 解除每个图形上的选择监听。 */
        @Override public void close() {
            if (closed) return;
            closed = true;
            source.work().removeUndoableEditListener(edits);
            target.removeFigureListener(changed);
            source.view().removeMouseListener(owner);
            source.view().removeFigureSelectionListener(selection);
            source.editor().removePropertyChangeListener(properties);
            source.view().removePropertyChangeListener(properties);
            view.removePropertyChangeListener(properties);
            editor.removePropertyChangeListener(properties);
            for (Figure f : List.copyOf(view.getSelectedFigures())) view.removeFromSelection(f);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
            check(view.getDrawing() == null && view.getEditor() == null && editor.getDrawingViews().isEmpty()
                    && editor.getTool() == null && editor.getActiveView() == null
                    && Arrays.stream(view.getMouseListeners()).noneMatch(t -> t == tool)
                    && Arrays.stream(view.getMouseMotionListeners()).noneMatch(t -> t == tool), "私有工具未完全解绑");
        }
    }

    /** 按监听器身份统计公开注册和注销调用，仅用于专门的生命周期审计宿主。 */
    private static final class Audit {
        final IdentityHashMap<Object, Integer> refs = new IdentityHashMap<>();

        /** 记录同一实例的重复注册。 */
        void delta(Object listener, int n) {
            refs.merge(listener, n, Integer::sum);
            if (refs.get(listener) == 0) refs.remove(listener);
        }

        /** 保留重复注册的数量。 */
        int count() {
            return refs.values().stream().mapToInt(Integer::intValue).sum();
        }
    }

    /** 只在审计对照中统计作品的公开监听，不改变库的处理。 */
    private static final class AuditDrawing extends DefaultDrawing {
        private static final long serialVersionUID = 1L;
        final transient Audit audit = new Audit();
        @Override public void addFigureListener(FigureListener l) {
            super.addFigureListener(l); audit.delta(l, 1);
        }
        @Override public void removeFigureListener(FigureListener l) {
            super.removeFigureListener(l); audit.delta(l, -1);
        }
        @Override public void addCompositeFigureListener(CompositeFigureListener l) {
            super.addCompositeFigureListener(l); audit.delta(l, 1);
        }
        @Override public void removeCompositeFigureListener(CompositeFigureListener l) {
            super.removeCompositeFigureListener(l); audit.delta(l, -1);
        }
        @Override public void addUndoableEditListener(UndoableEditListener l) {
            super.addUndoableEditListener(l); audit.delta(l, 1);
        }
        @Override public void removeUndoableEditListener(UndoableEditListener l) {
            super.removeUndoableEditListener(l); audit.delta(l, -1);
        }
    }

    /** 审计用图形只统计监听，拖动和命令仍使用库的默认实现。 */
    private static final class AuditShape extends RectangleFigure {
        private static final long serialVersionUID = 1L;
        final transient Audit audit = new Audit();
        AuditShape() { super(240, 104, 72, 64); }
        @Override public void addFigureListener(FigureListener l) {
            super.addFigureListener(l); audit.delta(l, 1);
        }
        @Override public void removeFigureListener(FigureListener l) {
            super.removeFigureListener(l); audit.delta(l, -1);
        }
    }

    /** 宿主保有历史，接入器没有此引用。两种布局都只有一个活动视图。 */
    private static final class Host implements AutoCloseable {
        final JPanel root = new JPanel(null);
        final DefaultDrawingView view = new DefaultDrawingView();
        final DefaultDrawingEditor editor = new DefaultDrawingEditor();
        final SelectionTool tool = new SelectionTool();
        final DefaultDrawing work;
        final UndoRedoManager history = new UndoRedoManager();
        final List<String> trace = new ArrayList<>();
        final List<String> commands = new ArrayList<>();
        final UndoableEditListener observer = e -> commands.add("\"" + e.getEdit().getClass().getSimpleName() + "\"");
        final Figure[] figures;
        final Point[] anchors = new Point[2];
        final Point center;
        final List<List<Double>> original;
        final int handles;
        final int[] events = new int[3], peerEvents = new int[3];
        final MouseAdapter counter = count(events), peerCounter = count(peerEvents);

        /** 分别记录两套视图实际收到的按下、拖动和松手，不从计划的事件数量推算。 */
        private static MouseAdapter count(int[] totals) {
            return new MouseAdapter() {
                @Override public void mousePressed(MouseEvent e) { totals[0]++; }
                @Override public void mouseDragged(MouseEvent e) { totals[1]++; }
                @Override public void mouseReleased(MouseEvent e) { totals[2]++; }
            };
        }

        /** 平面布局与带滚动偏移的嵌套视口，图形身份可互换。 */
        Host(int handles, boolean reverse, boolean nested, boolean audit) {
            this.handles = handles;
            work = audit ? new AuditDrawing() : new DefaultDrawing();
            Figure a = new RectangleFigure(44, 44, 80, 56);
            Figure b = audit ? new AuditShape() : new EllipseFigure(240, 104, 72, 64);
            figures = reverse ? new Figure[]{b, a} : new Figure[]{a, b};
            work.add(a);
            work.add(b);
            work.addUndoableEditListener(history);
            work.addUndoableEditListener(observer);
            root.setSize(860, 520);
            view.setDrawing(work);
            view.setSize(760, 430);
            if (nested) {
                var panel = new JPanel(null);
                panel.setBounds(35, 31, 760, 450);
                root.add(panel);
                var viewport = new JViewport();
                viewport.setBounds(12, 9, 700, 396);
                panel.add(viewport);
                viewport.setView(view);
                viewport.setViewPosition(new Point(19, 15));
                view.setScaleFactor(2);
            } else {
                root.add(view);
                view.setLocation(14, 8);
                view.setScaleFactor(1.25);
            }
            editor.add(view);
            editor.setTool(tool);
            for (int i = 0; i < 2; i++) anchors[i] = target(i, (handles & (1 << i)) != 0);
            center = target(1, false);
            Point p = local(target(0, false));
            DiscoveryProbe.send(view, MOUSE_PRESSED, p);
            DiscoveryProbe.send(view, MOUSE_RELEASED, p);
            view.addMouseListener(counter);
            view.addMouseMotionListener(counter);
            original = geometry();
            frame("initial");
        }

        /** 夹具用已知布局独立生成根坐标，接入器不得读取夹具。 */
        Point target(int i, boolean handle) {
            var r = figures[i].getBounds();
            Point p = view.drawingToView(handle ? new Point2D.Double(r.getMaxX(), r.getMaxY())
                    : new Point2D.Double(r.getCenterX(), r.getCenterY()));
            boolean nested = view.getParent() instanceof JViewport;
            p.translate(nested ? 35 + 12 - 19 : 14, nested ? 31 + 9 - 15 : 8);
            return p;
        }

        /** 用户事件直接传给原视图，不经第二路。 */
        Point local(Point point) {
            Point origin = DiscoveryProbe.offset(root, view);
            return new Point(point.x - origin.x, point.y - origin.y);
        }

        /** 每一步给定完整的根坐标。 */
        Point input(int i, int n) {
            var p = new Point(anchors[i]);
            p.translate((int) (DX[i][n] * view.getScaleFactor()), (int) (DY[i][n] * view.getScaleFactor()));
            return p;
        }

        /** 单独核对主端手势的按下、拖动及松手数量。 */
        void user(int type, int step) {
            DiscoveryProbe.send(view, type, local(input(0, step)));
            frame(type == MOUSE_PRESSED ? "user down" : type == MOUSE_RELEASED ? "user up" : "user drag");
        }

        /** 每帧直接访问两个原始图形和用户实际选择。 */
        List<List<Double>> geometry() {
            return List.of(DiscoveryProbe.box(figures[0]), DiscoveryProbe.box(figures[1]));
        }

        /** 记录实际几何、累计公告、宿主撤销能力、用户选择与收件数。 */
        void frame(String action) {
            int selected = view.getSelectedFigures().size() != 1 ? -1
                    : Arrays.asList(figures).indexOf(view.getSelectedFigures().iterator().next());
            trace.add("{\"action\":\"" + action + "\",\"geometry\":" + geometry() + ",\"commands\":"
                    + commands.size() + ",\"canUndo\":" + history.canUndo() + ",\"ownerEvents\":"
                    + Arrays.toString(events) + ",\"peerEvents\":" + Arrays.toString(peerEvents)
                    + ",\"selected\":" + selected + "}");
        }

        /** 独立核算原生边界、选择、工具身份和组件数量。 */
        void verify(int user, int peer) {
            var bindings = new DiscoveryProbe.Discovery(root).bindings;
            check(bindings.size() == 1 && bindings.getFirst().valid(root)
                    && bindings.getFirst().tool() == tool && bindings.getFirst().work() == work
                    && DiscoveryProbe.selected(bindings.getFirst(), figures[0]), "原视图或选择改变");
            for (int i = 0; i < 2; i++) {
                int n = i == 0 ? user : peer, k = (handles & (1 << i)) == 0 ? 0 : 2;
                var expected = new ArrayList<>(original.get(i));
                expected.set(k, expected.get(k) + DX[i][n]);
                expected.set(k + 1, expected.get(k + 1) + DY[i][n]);
                check(geometry().get(i).equals(expected), "几何不符 " + i + " " + geometry().get(i) + " " + expected);
            }
        }

        /** 统计主视图可枚举的监听，接入前后应逐项一致。 */
        List<Integer> counts() {
            return List.of(view.getMouseListeners().length, view.getMouseMotionListeners().length,
                    view.getPropertyChangeListeners().length, view.getKeyListeners().length);
        }

        /** 移除夹具产生的监听与宿主引用。 */
        @Override public void close() {
            view.removeMouseListener(counter);
            view.removeMouseMotionListener(counter);
            work.removeUndoableEditListener(observer);
            work.removeUndoableEditListener(history);
            for (Figure f : List.copyOf(view.getSelectedFigures())) view.removeFromSelection(f);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
            history.discardAllEdits();
        }
    }

    private static final int[][] DX = {{0, 12, -8, 20}, {0, -8, 12, -16}};
    private static final int[][] DY = {{0, 4, -8, 16}, {0, -4, 8, 4}};

    /** 在用户已按住并真实改变几何后临时加入，先卸载，然后核对用户还能继续拖动。 */
    private static String run(int handles, boolean reverse, boolean nested, boolean stop) {
        try (var h = new Host(handles, reverse, nested, false)) {
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            h.verify(1, 0);
            var before = h.counts();
            int n = stop ? 2 : 3;
            var lease = attach(h.root, h.center);
            try (lease) {
                check(lease != null && lease.target == h.figures[1], "临时工具无法挂载");
                lease.view.addMouseListener(h.peerCounter);
                lease.view.addMouseMotionListener(h.peerCounter);
                h.frame("attach");
                h.verify(1, 0);
                check(lease.input(MOUSE_PRESSED, h.input(1, 0)), "第二路按下");
                h.frame("peer down");
                for (int i = 1; i <= n; i++) {
                    check(lease.input(MOUSE_DRAGGED, h.input(1, i)), "第二路拖动");
                    h.frame("peer drag");
                    h.verify(i == 1 ? 1 : 2, i);
                    if (i == 1) {
                        h.user(MOUSE_DRAGGED, 2);
                        h.verify(2, 1);
                    }
                }
                check(h.commands.isEmpty() && !h.history.canUndo(), "松手前意外入栈");
                check(lease.input(MOUSE_RELEASED, stop ? null : h.input(1, n)), "第二路松手");
                h.frame(stop ? "peer stop" : "peer up");
                h.verify(2, n);
                lease.view.removeMouseListener(h.peerCounter);
                lease.view.removeMouseMotionListener(h.peerCounter);
            }
            check(!lease.input(MOUSE_DRAGGED, h.input(1, 3)) && Arrays.equals(h.peerEvents, new int[]{1, n, 1}),
                    "失效引用或临时视图收件异常");
            h.frame("detach");
            h.verify(2, n);
            check(h.counts().equals(before) && Arrays.equals(h.events, new int[]{1, 2, 0}), "影响用户输入或监听");
            check(h.commands.size() == (handles >> 1) && h.history.canUndo() == ((handles & 2) != 0), "第二路历史");
            h.user(MOUSE_DRAGGED, 3);
            h.verify(3, n);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, n);
            check(Arrays.equals(h.events, new int[]{1, 3, 1}), "用户事件数量不符");
            check(h.commands.size() == Integer.bitCount(handles), "宿主公告");
            int[] actual = {3, n};
            int undo = 0, redo = 0;
            for (int i = 0; i < 2; i++) if ((handles & (1 << i)) != 0) {
                h.history.undo();
                undo++;
                actual[i] = 0;
                h.verify(actual[0], actual[1]);
                h.frame("host undo");
            }
            boolean restored = h.geometry().equals(h.original);
            check(!h.history.canUndo() && restored == (handles == 3), "原生回退边界");
            for (int i = 1; i >= 0; i--) if ((handles & (1 << i)) != 0) {
                h.history.redo();
                redo++;
                actual[i] = i == 0 ? 3 : n;
                h.verify(actual[0], actual[1]);
                h.frame("host redo");
            }
            check(!h.history.canRedo(), "宿主多记命令");
            return "{\"layout\":\"" + (nested ? "viewport" : "panel") + "\",\"scale\":" + h.view.getScaleFactor()
                    + ",\"reverse\":" + reverse + ",\"resizeMask\":" + handles + ",\"stop\":" + stop
                    + ",\"announced\":" + h.commands + ",\"undos\":" + undo + ",\"redos\":" + redo
                    + ",\"restored\":" + restored + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 在同一作品重复挂卸，比较逐项移除与直接清空选择的真实注册差异。 */
    private static String cycle(boolean clear) {
        try (var h = new Host(3, false, true, true)) {
            Audit work = ((AuditDrawing) h.work).audit, shape = ((AuditShape) h.figures[1]).audit;
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            var workBefore = new IdentityHashMap<>(work.refs);
            var shapeBefore = new IdentityHashMap<>(shape.refs);
            int baseline = shape.count();
            var main = h.counts();
            var counts = new ArrayList<Integer>();
            for (int i = 0; i < 12; i++) {
                try (var lease = attach(h.root, h.center)) {
                    check(lease != null, "重复挂载");
                    if (clear) lease.view.clearSelection();
                }
                check(work.refs.equals(workBefore), "作品监听增长 " + work.refs);
                if (!clear) check(shape.refs.equals(shapeBefore), "目标监听增长 " + shape.refs);
                counts.add(shape.count() - baseline);
                check(h.counts().equals(main), "原端监听新增");
            }
            check(counts.getLast() == (clear ? 12 : 0), "监听对照与基线不符");
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 0);
            return "{\"clear\":" + clear + ",\"extra\":" + counts
                    + ",\"workBefore\":" + workBefore.size() + ",\"workAfter\":" + work.refs.size() + "}";
        }
    }

    /** 单独在带注册审计的宿主上执行实际完整手势，避免只审计空闲工具。 */
    private static String auditGesture(int handles) {
        try (var h = new Host(handles, false, true, true)) {
            var shape = ((AuditShape) h.figures[1]).audit;
            var work = ((AuditDrawing) h.work).audit;
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            var a = new IdentityHashMap<>(shape.refs);
            var b = new IdentityHashMap<>(work.refs);
            try (var lease = attach(h.root, h.center)) {
                check(lease != null && lease.input(MOUSE_PRESSED, h.input(1, 0))
                        && lease.input(MOUSE_DRAGGED, h.input(1, 1))
                        && lease.input(MOUSE_RELEASED, h.input(1, 1)), "审计手势");
            }
            h.verify(1, 1);
            check(a.equals(shape.refs) && b.equals(work.refs), "手势释放后仍有监听 " + shape.refs);
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 1);
            return "{\"resizeMask\":" + handles + ",\"geometry\":" + h.geometry()
                    + ",\"shapeListeners\":[" + a.size() + "," + shape.refs.size()
                    + "],\"drawingListeners\":[" + b.size() + "," + work.refs.size() + "]}";
        }
    }

    /** 先验拒绝不应改变原视图、选择和命令，用户可正常继续。 */
    private static String refuse(String mode) {
        try (var h = new Host(3, false, true, false)) {
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            Point point = h.center;
            var before = h.counts();
            switch (mode) {
                case "same_object" -> point = h.target(0, false);
                case "outside" -> point = new Point(0, 0);
                case "covered" -> {
                    var cover = new JPanel();
                    cover.setBounds(point.x - 4, point.y - 4, 9, 9);
                    h.root.add(cover, 0);
                }
                default -> throw new IllegalArgumentException(mode);
            }
            try (var lease = attach(h.root, point)) {
                check(lease == null, "应拒绝接入");
            }
            h.verify(1, 0);
            check(before.equals(h.counts()) && !h.history.canUndo(), "拒绝后原端改变");
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            h.verify(3, 0);
            return "{\"mode\":\"" + mode + "\",\"attached\":false,\"trace\":" + h.trace + "}";
        }
    }

    /** 中断后不补发松手。逐步核对用户自己的命令，记录第二路已生效但未入栈的残留。 */
    private static String interrupt(String mode) {
        try (var h = new Host(3, false, true, true)) {
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            var shape = ((AuditShape) h.figures[1]).audit;
            var work = ((AuditDrawing) h.work).audit;
            var before = new IdentityHashMap<>(shape.refs);
            var registered = new IdentityHashMap<>(work.refs);
            var counts = h.counts();
            String reason;
            boolean userUp = mode.equals("user_up");
            try (var lease = attach(h.root, h.center)) {
                check(lease != null && lease.input(MOUSE_PRESSED, h.input(1, 0)), "中断前按下");
                h.frame("peer down");
                check(lease.input(MOUSE_DRAGGED, h.input(1, 1)), "中断前拖动");
                h.frame("peer drag");
                h.verify(1, 1);
                switch (mode) {
                    case "user_up" -> h.user(MOUSE_RELEASED, 1);
                    case "tool_back" -> {
                        lease.editor.setTool(null);
                        lease.editor.setTool(lease.tool);
                    }
                    case "scale_back" -> {
                        double scale = lease.view.getScaleFactor();
                        lease.view.setScaleFactor(1);
                        lease.view.setScaleFactor(scale);
                    }
                    case "motion_lost" -> lease.view.removeMouseMotionListener(lease.tool);
                    case "covered" -> {
                        Point p = h.input(1, 2);
                        var cover = new JPanel();
                        cover.setBounds(p.x - 4, p.y - 4, 9, 9);
                        h.root.add(cover, 0);
                    }
                    default -> throw new IllegalArgumentException(mode);
                }
                int n = lease.sends;
                check(!lease.input(MOUSE_DRAGGED, h.input(1, 2)) && !lease.input(MOUSE_RELEASED, null)
                        && lease.sends == n && lease.blocked != null, "不明状态仍在送事件");
                reason = lease.blocked;
            }
            h.frame("forced detach");
            h.verify(1, 1);
            check(work.refs.equals(registered) && shape.refs.equals(before) && h.counts().equals(counts),
                    "中断后监听增长 " + mode + " " + shape.refs);
            if (!userUp) {
                h.user(MOUSE_DRAGGED, 3);
                h.user(MOUSE_RELEASED, 3);
            }
            h.verify(userUp ? 1 : 3, 1);
            check(h.commands.size() == 1 && h.history.canUndo(), "用户命令受影响");
            h.history.undo();
            h.frame("host undo");
            h.verify(0, 1);
            check(!h.history.canUndo(), "额外命令");
            return "{\"mode\":\"" + mode + "\",\"blocked\":\"" + reason
                    + "\",\"stopSent\":false,\"peerResidual\":true,\"trace\":" + h.trace + "}";
        }
    }

    /** 负对照将两路坐标直接混投同一个工具，记录选择和实际变化。 */
    private static String mixed() {
        try (var h = new Host(1, false, true, false)) {
            h.user(MOUSE_PRESSED, 0);
            h.user(MOUSE_DRAGGED, 1);
            h.verify(1, 0);
            var before = h.geometry().getFirst();
            DiscoveryProbe.send(h.view, MOUSE_PRESSED, h.local(h.input(1, 0)));
            h.frame("peer down");
            DiscoveryProbe.send(h.view, MOUSE_DRAGGED, h.local(h.input(1, 1)));
            h.frame("peer drag");
            DiscoveryProbe.send(h.view, MOUSE_RELEASED, h.local(h.input(1, 1)));
            h.frame("peer up");
            h.user(MOUSE_DRAGGED, 3);
            h.user(MOUSE_RELEASED, 3);
            int selected = h.view.getSelectedFigures().size();
            boolean resumed = !h.geometry().getFirst().equals(before);
            check(selected != 1 && !resumed && !h.history.canUndo(), "混投行为与原反例不符");
            return "{\"selectionCount\":" + selected + ",\"userResumed\":" + resumed
                    + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 所有交错输入串行运行在 EDT。 */
    private static void execute() {
        List<String> runs = new ArrayList<>();
        for (int mask = 0; mask < 4; mask++) for (boolean reverse : List.of(false, true))
            for (boolean nested : List.of(false, true)) runs.add(run(mask, reverse, nested, false));
        runs.add(run(3, false, true, true));
        List<String> refused = new ArrayList<>(), stopped = new ArrayList<>();
        for (var mode : List.of("same_object", "outside", "covered")) refused.add(refuse(mode));
        for (var mode : List.of("user_up", "tool_back", "scale_back", "motion_lost", "covered"))
            stopped.add(interrupt(mode));
        System.out.println("{\"headless\":true,\"runs\":" + runs + ",\"cycles\":[" + cycle(false)
                + "," + cycle(true) + "],\"refused\":" + refused + ",\"interrupted\":" + stopped
                + ",\"gestures\":[" + auditGesture(3) + "," + auditGesture(1) + "],\"mixed\":" + mixed() + "}");
    }

    /** 不接收路径或外部命令。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(SingleToolProbe::execute);
    }
}
