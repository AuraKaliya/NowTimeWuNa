import java.awt.Component;
import java.awt.Container;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.MouseEvent;
import java.awt.geom.AffineTransform;
import java.awt.geom.Point2D;
import java.beans.PropertyChangeListener;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import javax.swing.JPanel;
import javax.swing.SwingUtilities;
import javax.swing.event.UndoableEditListener;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.Drawing;
import org.jhotdraw.draw.DrawingEditor;
import org.jhotdraw.draw.DrawingView;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.ToolAdapter;
import org.jhotdraw.draw.event.ToolEvent;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.draw.tool.Tool;
import org.jhotdraw.undo.UndoRedoManager;

import static java.awt.event.MouseEvent.*;

/** 在自建无窗口容器中，由组件树发现原生工具，独立观察几何、命令公告与宿主历史。 */
public final class DiscoveryProbe {
    /** 所有判据在未打开 JVM 断言时同样执行。 */
    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }

    /** 图形身份始终用引用核对，边界不舍入。 */
    private static List<Double> box(Figure f) {
        var r = f.getBounds();
        return List.of(r.x, r.y, r.width, r.height);
    }

    /** 只在给定组件子树内累计偏移，不读取屏幕或系统指针。 */
    private static Point offset(Container root, Component c) {
        Point p = new Point();
        for (; c != root; c = c.getParent()) {
            if (c == null || !c.isVisible() || !c.isEnabled()) return null;
            p.translate(c.getX(), c.getY());
        }
        return p;
    }

    /** 绝对坐标留空，仅使用合成的组件局部坐标。 */
    private static void send(Component c, int kind, Point local) {
        c.dispatchEvent(new MouseEvent(c, kind, System.currentTimeMillis(),
                kind == MOUSE_RELEASED ? 0 : BUTTON1_DOWN_MASK, local.x, local.y, 0, 0,
                kind == MOUSE_DRAGGED ? 0 : 1, false, kind == MOUSE_DRAGGED ? NOBUTTON : BUTTON1));
    }

    /** 缓存公开接口返回的绑定，在再次派发前重新查证。 */
    private record Binding(DrawingView view, DrawingEditor editor, Tool tool, Drawing work,
                           Point origin, AffineTransform transform) {
        /** 原生活动视图与两个事件监听口均须匹配。 */
        boolean valid(Container root) {
            var c = view.getComponent();
            return editor != null && work != null && tool != null && origin != null
                    && view.getEditor() == editor && editor.findView(c) == view
                    && editor.isEnabled() && editor.getActiveView() == view && editor.getTool() == tool
                    && view.getDrawing() == work && origin.equals(offset(root, c))
                    && transform.equals(view.getDrawingToViewTransform())
                    && Arrays.stream(c.getMouseListeners()).filter(t -> t == tool).count() == 1
                    && Arrays.stream(c.getMouseMotionListeners()).filter(t -> t == tool).count() == 1;
        }
    }

    /** 入口只接收一个根容器。作品分组取决于实例身份，不能按相同图形或标题合并。 */
    private static final class Discovery {
        final Container root;
        final List<Binding> bindings = new ArrayList<>();
        final IdentityHashMap<Drawing, Integer> groups = new IdentityHashMap<>();

        Discovery(Container root) {
            this.root = root;
            visit(root);
        }

        /** 未安装工具的视图仍在清单内，但不能发起拖动。 */
        void visit(Component c) {
            if (c instanceof DrawingView v && c == v.getComponent()) {
                DrawingEditor e = v.getEditor();
                Drawing d = v.getDrawing();
                if (d != null) groups.merge(d, 1, Integer::sum);
                bindings.add(new Binding(v, e, e == null ? null : e.getTool(), d, offset(root, c),
                        v.getDrawingToViewTransform()));
            }
            if (c instanceof Container parent) for (var child : parent.getComponents()) visit(child);
        }

        /** 用最前面的子组件和原生手柄/图形命中，遮挡时禁止穿透。 */
        Hit hit(Point point) {
            Component top = SwingUtilities.getDeepestComponentAt(root, point.x, point.y);
            for (Binding b : bindings) {
                if (b.view.getComponent() != top || !b.valid(root)) continue;
                Point local = new Point(point.x - b.origin.x, point.y - b.origin.y);
                var h = b.view.findHandle(local);
                Figure target = h == null ? b.view.findFigure(local) : h.getOwner();
                if (target != null && selected(b, target))
                    return new Hit(b, target, h != null, local, b.view.viewToDrawing(local));
            }
            return null;
        }

        /** 两个独立工具必须共享作品、指向不同对象。 */
        Pair bind(Point a, Point b) {
            Hit x = hit(a), y = hit(b);
            if (x == null || y == null || x.b.work != y.b.work || x.target == y.target
                    || x.b.view == y.b.view || x.b.editor == y.b.editor || x.b.tool == y.b.tool) return null;
            return new Pair(root, x, y);
        }
    }

    /** 本探针限定为已经各自单选一个顶层图形的两套工具。 */
    private static boolean selected(Binding b, Figure target) {
        var selection = b.view.getSelectedFigures();
        return selection.size() == 1 && selection.iterator().next() == target
                && b.work.getChildren().stream().anyMatch(f -> f == target);
    }

    private record Hit(Binding b, Figure target, boolean handle, Point local, Point2D model) {}

    /** 工具发出的事件和命令仅作为观察证据，不向作品写入或补记任何编辑。 */
    private static final class Pair implements AutoCloseable {
        final Container root;
        final Hit[] hits;
        final Point[] last = new Point[2];
        final boolean[] held = new boolean[2];  // 仅表示已投递的按下和松手，不推断内部抓取。
        final List<String> notices = new ArrayList<>();
        final List<String> trace = new ArrayList<>();
        final List<ToolAdapter> tools = new ArrayList<>();
        final List<FigureAdapter> changes = new ArrayList<>();
        final List<List<List<Double>>> published = new ArrayList<>();
        final UndoableEditListener edits = e -> {
            notices.add("edit/" + e.getEdit().getClass().getSimpleName());
            published.add(geometry());
        };
        String blocked;
        int sent;
        List<List<Double>> known;
        final PropertyChangeListener guard = e -> {
            String name = e.getPropertyName();
            if (DrawingEditor.TOOL_PROPERTY.equals(name) || DrawingEditor.ACTIVE_VIEW_PROPERTY.equals(name)
                    || DrawingView.DRAWING_PROPERTY.equals(name) || "scaleFactor".equals(name)) blocked = name;
        };

        /** 不信任只在下一帧看起来未变化的工具或比例。 */
        Pair(Container root, Hit primary, Hit secondary) {
            this.root = root;
            hits = new Hit[]{primary, secondary};
            for (Hit h : hits) {
                String tag = h == primary ? "user" : "peer";
                var listener = new ToolAdapter() {
                    @Override public void toolStarted(ToolEvent e) { notices.add("start/" + tag); }
                    @Override public void toolDone(ToolEvent e) { notices.add("done/" + tag); }
                };
                var change = new FigureAdapter() {
                    @Override public void figureChanged(FigureEvent e) { notices.add("changed/" + tag); }
                };
                tools.add(listener);
                changes.add(change);
                h.b.tool.addToolListener(listener);
                h.target.addFigureListener(change);
                h.b.editor.addPropertyChangeListener(guard);
                h.b.view.addPropertyChangeListener(guard);
            }
            primary.b.work.addUndoableEditListener(edits);
            known = geometry();
            record("initial");
        }

        /** 同一时刻按两端命中顺序采样图形。 */
        List<List<Double>> geometry() {
            return List.of(box(hits[0].target), box(hits[1].target));
        }

        /** 记录事件次序，入栈能力由另一侧持有历史的测试宿主独立核对。 */
        void record(String action) {
            String labels = notices.isEmpty() ? "" : "\"" + String.join("\",\"", notices) + "\"";
            trace.add("{\"action\":\"" + action + "\",\"geometry\":" + geometry()
                    + ",\"events\":[" + labels + "],\"commands\":" + published.size() + "}");
            notices.clear();
        }

        /** 位移取自输入的容器坐标。停止只能复用最后已经反馈的点。 */
        boolean dispatch(int side, int kind, Point rootPoint) {
            if (blocked != null) return false;
            Hit h = hits[side];
            Point local = rootPoint == null ? last[side] :
                    new Point(rootPoint.x - h.b.origin.x, rootPoint.y - h.b.origin.y);
            if ((rootPoint == null && (kind != MOUSE_RELEASED || side != 1 || !h.handle || h.local.equals(last[side])))
                    || local == null || held[side] == (kind == MOUSE_PRESSED) || !geometry().equals(known)
                    || !notices.isEmpty() || (kind == MOUSE_PRESSED && !local.equals(h.local))
                    || (kind == MOUSE_RELEASED && !local.equals(last[side]))) {
                blocked = "state";
                return false;
            }
            for (Hit item : hits) if (!item.b.valid(root) || !selected(item.b, item.target)) {
                blocked = "binding";
                return false;
            }
            if (SwingUtilities.getDeepestComponentAt(root, local.x + h.b.origin.x,
                    local.y + h.b.origin.y) != h.b.view.getComponent()) {
                blocked = "covered";
                return false;
            }
            send(h.b.view.getComponent(), kind, local);
            sent++;
            held[side] = kind != MOUSE_RELEASED;
            last[side] = local;
            var after = geometry();
            var tag = side == 0 ? "user" : "peer";
            int announced = (int) notices.stream().filter(n -> n.startsWith("edit/")).count();
            if (announced > 0) check(published.getLast().equals(known), "公告时的几何与上一帧不符");
            if (kind == MOUSE_RELEASED) check(notices.contains("done/" + tag) != h.handle,
                    "松手时的工具完成信号与实测基线不同");
            if ((kind == MOUSE_PRESSED && !notices.contains("start/" + tag))
                    || !after.get(1 - side).equals(known.get(1 - side))
                    || (kind != MOUSE_DRAGGED && !after.equals(known))
                    || (kind != MOUSE_RELEASED && announced > 0)
                    || (!after.equals(known) && !notices.contains("changed/" + tag))) blocked = "feedback";
            known = after;
            record(tag + (kind == MOUSE_PRESSED ? " down" : kind == MOUSE_DRAGGED ? " drag"
                    : rootPoint == null ? " stop" : " up"));
            return blocked == null;
        }

        /** 仅移除本次观察者。未确认安全的手势由合成宿主最终销毁，绝不补发松手。 */
        @Override public void close() {
            hits[0].b.work.removeUndoableEditListener(edits);
            for (int i = 0; i < 2; i++) {
                Hit h = hits[i];
                h.b.tool.removeToolListener(tools.get(i));
                h.target.removeFigureListener(changes.get(i));
                h.b.editor.removePropertyChangeListener(guard);
                h.b.view.removePropertyChangeListener(guard);
            }
        }
    }

    /** 自建测试宿主。夹具保留的对象和历史只用于生成输入、制造故障与验收。 */
    private static final class Host implements AutoCloseable {
        final JPanel root = new JPanel(null);
        final Drawing work = sample(), other = sample();
        final List<DefaultDrawingView> views = new ArrayList<>();
        final List<DefaultDrawingEditor> editors = new ArrayList<>();
        final UndoRedoManager history = new UndoRedoManager();
        final Point[] anchor = new Point[3];
        final Figure[] targets = new Figure[3];
        final List<List<Double>> original;

        /** 两份内容相同而引用不同的作品，主作品有两个独立编辑器。 */
        static Drawing sample() {
            Drawing d = new DefaultDrawing();
            d.add(new RectangleFigure(44, 44, 80, 56));
            d.add(new EllipseFigure(240, 104, 72, 64));
            return d;
        }

        /** 嵌套偏移和缩放由宿主施加。原生点击产生选择，不直接设置选择集。 */
        Host(int handles, boolean reverse, boolean zoom) {
            root.setSize(840, 1320);
            work.addUndoableEditListener(history);
            for (int i = 0; i < 3; i++) {
                Drawing d = i == 2 ? other : work;
                var panel = new JPanel(null);
                int x = 15 + i * 9, y = 11 + i * 425;
                panel.setBounds(x, y, 780, 415);
                root.add(panel);
                var view = new DefaultDrawingView();
                var editor = new DefaultDrawingEditor();
                panel.add(view);
                view.setDrawing(d);
                view.setBounds(13, 9, 740, 390);
                if (zoom) view.setScaleFactor(i == 0 ? 1.25 : 2.0);
                editor.add(view);
                editor.setTool(new SelectionTool());
                views.add(view);
                editors.add(editor);
                targets[i] = d.getChildren().get((i == 0 ? 0 : 1) ^ (reverse ? 1 : 0));
                var r = targets[i].getBounds();
                var center = view.drawingToView(new Point2D.Double(r.getCenterX(), r.getCenterY()));
                send(view, MOUSE_PRESSED, center);
                send(view, MOUSE_RELEASED, center);
                boolean handle = (handles & (i == 0 ? 1 : 2)) != 0;
                anchor[i] = handle ? view.drawingToView(new Point2D.Double(r.getMaxX(), r.getMaxY())) : center;
                anchor[i].translate(x + 13, y + 9);
                check(!view.isDisplayable() && view.getSelectedFigures().contains(targets[i]), "初始选择");
            }
            original = List.of(box(targets[0]), box(targets[1]), box(targets[2]));
            check(!history.canUndo(), "点击污染了历史");
        }

        /** 使用原模型坐标的整点增量，经宿主缩放送入根组件。 */
        Point input(int i, int step) {
            Point p = new Point(anchor[i]);
            double scale = views.get(i).getScaleFactor();
            p.translate((int) (DX[i][step] * scale), (int) (DY[i][step] * scale));
            return p;
        }

        /** 独立计算应有的边界，核验两个作品和原生选择。 */
        void verify(int handles, int user, int peer) {
            for (int i = 0; i < 3; i++) {
                var expected = new ArrayList<>(original.get(i));
                if (i != 2) {
                    int k = (handles & (1 << i)) != 0 ? 2 : 0;
                    int step = i == 0 ? user : peer;
                    expected.set(k, expected.get(k) + DX[i][step]);
                    expected.set(k + 1, expected.get(k + 1) + DY[i][step]);
                }
                check(box(targets[i]).equals(expected), "几何 " + i + " " + box(targets[i]) + " != " + expected);
                check(views.get(i).getSelectedFigures().size() == 1 &&
                        views.get(i).getSelectedFigures().contains(targets[i]), "原生选择改变");
            }
            check(box(other.getChildren().get(0)).equals(List.of(44., 44., 80., 56.))
                    && box(other.getChildren().get(1)).equals(List.of(240., 104., 72., 64.)), "不同作品串扰");
        }

        /** 销毁专用宿主，不把宿主销毁当作取消操作。 */
        @Override public void close() {
            work.removeUndoableEditListener(history);
            for (int i = 0; i < views.size(); i++) {
                editors.get(i).setTool(null);
                editors.get(i).remove(views.get(i));
                views.get(i).setDrawing(null);
            }
            history.discardAllEdits();
        }
    }

    private static final int[][] DX = {{0, 12, -8, 20}, {0, -8, 12, -16}};
    private static final int[][] DY = {{0, 4, -8, 16}, {0, -4, 8, 4}};

    /** 核对发现的视图与原生工具，不给发现入口注入模型信息。 */
    private static Discovery discover(Host host) {
        var scan = new Discovery(host.root);
        check(scan.bindings.size() == 3 && scan.groups.size() == 2 && scan.groups.get(host.work) == 2
                && scan.groups.get(host.other) == 1, "容器发现");
        for (var b : scan.bindings) check(b.valid(host.root), "视图未正确绑定");
        return scan;
    }

    /** 双路轨迹与按松手次序产生的原生历史。平移缺命令时，保留撤销后的真实残留。 */
    private static String run(int handles, boolean reverse, boolean zoom, int first, String mode) {
        try (var host = new Host(handles, reverse, zoom);
             var pair = discover(host).bind(host.anchor[0], host.anchor[1])) {
            check(pair != null, "无法定位");
            for (int i = 0; i < 2; i++) {
                var hit = pair.hits[i];
                check(hit.target == host.targets[i] && hit.handle == ((handles & (1 << i)) != 0), "发现目标错误");
                check(pair.dispatch(i, MOUSE_PRESSED, host.anchor[i]), "按下");
                host.verify(handles, 0, 0);
            }
            boolean stop = mode.equals("safe_stop");
            boolean lost = mode.equals("history_lost");
            boolean blind = mode.equals("observer_lost");
            int[] step = {0, 0};
            for (int n = 1; n <= 3; n++) for (int i = 0; i < 2; i++) {
                if (stop && n == 3 && i == 1) continue;
                check(pair.dispatch(i, MOUSE_DRAGGED, host.input(i, n)), "拖动 " + pair.trace);
                step[i] = n;
                host.verify(handles, step[0], step[1]);
                check(pair.published.size() == (stop && n == 3 ? 1 : 0), "命令时序");
                check(host.history.canUndo() == (stop && n == 3), "入栈时序");
                if (stop && i == 1 && n == 2) {
                    check(pair.dispatch(1, MOUSE_RELEASED, null), "原地结束");
                    check(host.history.canUndo() && pair.published.size() == 1 && pair.held[0], "主端应仍按住");
                    host.verify(handles, 2, 2);
                }
            }
            if (lost) host.work.removeUndoableEditListener(host.history);
            if (blind) host.work.removeUndoableEditListener(pair.edits);
            List<Integer> order = new ArrayList<>();
            for (int side : new int[]{first, 1 - first}) {
                if (!stop || side == 0)
                    check(pair.dispatch(side, MOUSE_RELEASED, host.input(side, step[side])), "松手");
                if ((handles & (1 << side)) != 0) order.add(side);
                check(pair.published.size() == (blind ? 0 : order.size()) && host.history.canUndo() == (!lost && !order.isEmpty()), "公告与入栈");
                host.verify(handles, step[0], step[1]);
            }
            check(!pair.held[0] && !pair.held[1], "手势未结束");
            var actual = step.clone();
            int undo = 0, redo = 0;
            if (!lost) for (int side : order.reversed()) {
                host.history.undo();
                actual[side] = 0;
                undo++;
                host.verify(handles, actual[0], actual[1]);
                pair.record("host undo");
            }
            boolean restored = pair.geometry().equals(host.original.subList(0, 2));
            check(!host.history.canUndo() && restored == (handles == 3 && !lost), "原生撤销边界");
            if (!lost) for (int side : order) {
                host.history.redo();
                actual[side] = step[side];
                redo++;
                host.verify(handles, actual[0], actual[1]);
                pair.record("host redo");
            }
            check(!host.history.canRedo(), "多余重做");
            var hit = new ArrayList<String>();
            for (var h : pair.hits) hit.add("{\"type\":\"" + (h.handle ? "handle" : "body")
                    + "\",\"tool\":\"" + h.b.tool.getClass().getSimpleName()
                    + "\",\"local\":[" + h.local.x + "," + h.local.y + "],\"drawing\":["
                    + h.model.getX() + "," + h.model.getY() + "],\"scale\":" + h.b.view.getScaleFactor() + "}");
            return "{\"mode\":\"" + mode + "\",\"reverse\":" + reverse + ",\"first\":" + first
                    + ",\"views\":" + host.views.size() + ",\"hits\":" + hit + ",\"announced\":" + pair.published.size()
                    + ",\"undos\":" + undo
                    + ",\"redos\":" + redo + ",\"restored\":" + restored + ",\"atEdit\":" + pair.published
                    + ",\"trace\":" + pair.trace + "}";
        }
    }

    /** 建立手势前的拒绝必须在零写入状态发生。 */
    private static String refused(String mode) {
        try (var host = new Host(3, false, true)) {
            var scan = discover(host);
            Point point = host.anchor[1];
            switch (mode) {
                case "other_work" -> point = host.anchor[2];
                case "same_view" -> point = host.anchor[0];
                case "same_target" -> {
                    var v = host.views.get(1);
                    var r = host.targets[0].getBounds();
                    var center = v.drawingToView(new Point2D.Double(r.getCenterX(), r.getCenterY()));
                    send(v, MOUSE_PRESSED, center);
                    send(v, MOUSE_RELEASED, center);
                    point = v.drawingToView(new Point2D.Double(r.getMaxX(), r.getMaxY()));
                    var p = offset(host.root, v);
                    point.translate(p.x, p.y);
                    check(scan.hit(point).target == host.targets[0], "不同视图未命中同一对象");
                }
                case "no_tool" -> {
                    host.editors.get(1).setTool(null);
                    scan = new Discovery(host.root);
                }
                case "covered" -> {
                    var cover = new JPanel();
                    cover.setBounds(point.x - 4, point.y - 4, 10, 10);
                    host.root.add(cover, 0);
                }
                default -> throw new IllegalArgumentException(mode);
            }
            try (var pair = scan.bind(host.anchor[0], point)) {
                check(pair == null && !host.history.canUndo(), "应拒绝路由");
            }
            if (mode.equals("same_target")) {
                for (int i = 0; i < 3; i++) check(box(host.targets[i]).equals(host.original.get(i)), "拒绝后误写");
            } else host.verify(3, 0, 0);
            return "{\"mode\":\"" + mode + "\",\"bound\":false,\"views\":" + scan.bindings.size()
                    + ",\"works\":" + scan.groups.size() + ",\"usable\":"
                    + scan.bindings.stream().filter(b -> b.valid(host.root)).count() + "}";
        }
    }

    /** 在按住期间制造故障。仅由宿主继续用户自己的手势，绝不对不明状态尝试补发。 */
    private static String interrupted(String mode) {
        try (var host = new Host(3, false, true);
             var pair = discover(host).bind(host.anchor[0], host.anchor[1])) {
            check(pair != null, "中断前绑定");
            for (int i = 0; i < 2; i++) check(pair.dispatch(i, MOUSE_PRESSED, host.anchor[i]), "中断前按下");
            for (int i = 0; i < 2; i++) check(pair.dispatch(i, MOUSE_DRAGGED, host.input(i, 1)), "中断前拖动");
            host.verify(3, 1, 1);
            var editor = host.editors.get(1);
            var view = host.views.get(1);
            int peerStep = 1;
            switch (mode) {
                case "unload" -> editor.setTool(null);
                case "reload" -> {
                    Tool tool = editor.getTool();
                    editor.setTool(null);
                    editor.setTool(tool);
                }
                case "scale_back" -> {
                    double scale = view.getScaleFactor();
                    view.setScaleFactor(1);
                    view.setScaleFactor(scale);
                }
                case "motion_lost" -> view.removeMouseMotionListener(editor.getTool());
                case "figure_lost" -> {
                    host.targets[1].removeFigureListener(pair.changes.get(1));
                    check(!pair.dispatch(1, MOUSE_DRAGGED, host.input(1, 2)), "几何监听缺失");
                    peerStep = 2;
                }
                default -> throw new IllegalArgumentException(mode);
            }
            host.verify(3, 1, peerStep);
            int before = pair.sent;
            check(!pair.dispatch(1, MOUSE_RELEASED, null) && pair.sent == before, "不可静默补发");
            check(!host.history.canUndo() && pair.published.size() == 0, "提前入栈");
            pair.record("stop refused");
            // 模拟用户直接走原有视图，不能依赖已失效的第二路绑定。
            var user = host.views.get(0);
            var local = host.input(0, 3);
            var origin = offset(host.root, user);
            local.translate(-origin.x, -origin.y);
            send(user, MOUSE_DRAGGED, local);
            host.verify(3, 3, peerStep);
            pair.record("host user drag");
            send(user, MOUSE_RELEASED, local);
            host.verify(3, 3, peerStep);
            check(host.history.canUndo() && pair.notices.stream().filter(n -> n.startsWith("edit/")).count() == 1,
                    "用户手势被打断");
            pair.record("host user up");
            host.history.undo();
            host.verify(3, 0, peerStep);
            check(!host.history.canUndo(), "遗漏或额外命令");
            pair.record("host undo");
            return "{\"mode\":\"" + mode + "\",\"blocked\":\"" + pair.blocked
                    + "\",\"stopSent\":false,\"peerResidual\":true,\"trace\":" + pair.trace + "}";
        }
    }

    /** 按完整矩阵执行，统一由事件派发线程完成。 */
    private static void execute() {
        List<String> runs = new ArrayList<>();
        for (int handles = 0; handles < 4; handles++)
            for (boolean reverse : List.of(false, true)) for (boolean zoom : List.of(false, true))
                for (int first = 0; first < 2; first++) runs.add(run(handles, reverse, zoom, first, "native"));
        runs.add(run(3, false, true, 1, "safe_stop"));
        runs.add(run(3, false, true, 1, "history_lost"));
        runs.add(run(3, false, true, 1, "observer_lost"));
        List<String> refused = new ArrayList<>(), interrupted = new ArrayList<>();
        for (String mode : List.of("other_work", "same_view", "same_target", "no_tool", "covered")) refused.add(refused(mode));
        for (String mode : List.of("unload", "reload", "scale_back", "motion_lost", "figure_lost"))
            interrupted.add(interrupted(mode));
        System.out.println("{\"headless\":true,\"runs\":" + runs + ",\"refused\":" + refused
                + ",\"interrupted\":" + interrupted + "}");
    }

    /** 在创建 Swing 组件前拒绝非无头进程或额外参数。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(DiscoveryProbe::execute);
    }
}
