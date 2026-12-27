import java.awt.Container;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.geom.AffineTransform;
import java.awt.geom.Point2D;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Objects;
import javax.swing.JPanel;
import javax.swing.SwingUtilities;
import javax.swing.event.UndoableEditListener;
import org.jhotdraw.draw.ConnectionFigure;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.Drawing;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.LineConnectionFigure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.CompositeFigureEvent;
import org.jhotdraw.draw.event.CompositeFigureListener;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.FigureListener;
import org.jhotdraw.draw.event.TransformRestoreEdit;
import org.jhotdraw.draw.handle.Handle;
import org.jhotdraw.draw.handle.MoveHandle;
import org.jhotdraw.draw.handle.ResizeHandleKit;
import org.jhotdraw.draw.locator.RelativeLocator;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.undo.UndoRedoManager;

import static java.awt.event.MouseEvent.*;

/** 同一作品发布和独立副本的边界。仅使用无头专用宿主、已安装的 JHotDraw 公开接口。 */
public final class PublicationProbe {
    /** 未复现原定的正例或负例均非零退出。 */
    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }

    /** 按实际成员顺序采样全部顶层对象。 */
    private static List<List<Double>> boxes(Drawing d) {
        return d.getChildren().stream().map(DiscoveryProbe::box).toList();
    }

    /** 在隔离对象上验证过的变换只应用一次。 */
    private static void apply(Figure f, Object data) {
        f.willChange();
        try {
            f.restoreTransformTo(data);
        } finally {
            f.changed();
        }
    }

    /** 只有专用宿主从构造开始拥有注册过程。来源不明时不建立凭证。 */
    private static final class Seal extends FigureAdapter implements CompositeFigureListener, UndoableEditListener {
        final Drawing work;
        final Figure subject;
        int registrations, version, modelChanges;
        Seal(Drawing work, Figure subject) {
            this.work = work;
            this.subject = subject;
        }
        @Override public void figureChanged(FigureEvent e) { version++; }
        @Override public void attributeChanged(FigureEvent e) { version++; }
        @Override public void figureAdded(CompositeFigureEvent e) { modelChanges++; }
        @Override public void figureRemoved(CompositeFigureEvent e) { modelChanges++; }
        @Override public void undoableEditHappened(javax.swing.event.UndoableEditEvent e) { modelChanges++; }
    }

    /** 测试宿主选用的注册审计层，只加计数，库的实现仍由 super 执行。克隆不继承凭证。 */
    private static final class TrackedTarget extends RectangleFigure {
        private static final long serialVersionUID = 1L;
        private transient Seal seal;
        TrackedTarget() { super(240, 104, 72, 64); }
        @Override public void addFigureListener(FigureListener l) {
            super.addFigureListener(l);
            if (seal != null) seal.registrations++;
        }
        @Override public void removeFigureListener(FigureListener l) {
            super.removeFigureListener(l);
            if (seal != null) seal.registrations++;
        }
        @Override public TrackedTarget clone() {
            var copy = (TrackedTarget) super.clone();
            copy.seal = null;
            return copy;
        }
    }

    /** 受控作品同步核查图形、结构与历史的公开注册通道。 */
    private static final class TrackedDrawing extends DefaultDrawing {
        private static final long serialVersionUID = 1L;
        private transient Seal seal;
        private void registration() { if (seal != null) seal.registrations++; }
        @Override public void addFigureListener(FigureListener l) { super.addFigureListener(l); registration(); }
        @Override public void removeFigureListener(FigureListener l) { super.removeFigureListener(l); registration(); }
        @Override public void addCompositeFigureListener(CompositeFigureListener l) {
            super.addCompositeFigureListener(l); registration();
        }
        @Override public void removeCompositeFigureListener(CompositeFigureListener l) {
            super.removeCompositeFigureListener(l); registration();
        }
        @Override public void addUndoableEditListener(UndoableEditListener l) {
            super.addUndoableEditListener(l); registration();
        }
        @Override public void removeUndoableEditListener(UndoableEditListener l) {
            super.removeUndoableEditListener(l); registration();
        }
        @Override public TrackedDrawing clone() {
            var copy = (TrackedDrawing) super.clone();
            copy.seal = null;
            return copy;
        }
    }

    /** 对当前试验的平面文稿做完整几何快照。拒绝公开的连线、组合和不清楚的归属。 */
    private static boolean independent(Drawing d) {
        for (var f : d.getChildren()) {
            if (f instanceof ConnectionFigure || f.getDecomposition().size() != 1
                    || f.getDecomposition().iterator().next() != f) return false;
        }
        return true;
    }

    /** 克隆整份作品并逐个核对身份和变换数据。仅测试已知原生图形，不向未知实现推断深复制。 */
    private static Drawing isolated(Drawing d) {
        check(independent(d), "克隆前有公开关系");
        Drawing result = (Drawing) d.clone();
        check(result != d && result.getChildCount() == d.getChildCount(), "作品身份或数量异常");
        for (int i = 0; i < d.getChildCount(); i++) {
            Figure f = d.getChild(i), c = result.getChild(i);
            check(d.getChildren().stream().noneMatch(o -> o == c)
                    && Objects.equals(f.getTransformRestoreData(), c.getTransformRestoreData()), "克隆身份或几何异常");
        }
        return result;
    }

    /** 输入来自同一活动视图。首轮预演后用户可以继续，发布前重新克隆当前原作并重放全部操作。 */
    private static final class Plan extends MouseAdapter implements AutoCloseable {
        final Container root;
        final DiscoveryProbe.Binding binding;
        final List<Figure> members;
        final List<Object> start;
        final int user, target;
        final Point anchor;
        final List<Point> path;
        final boolean move;
        final Seal seal;
        final int version, modelChanges;
        final List<List<List<Double>>> preview = new ArrayList<>();
        Drawing result;
        boolean used, interrupted;
        @Override public void mousePressed(MouseEvent event) { interrupted = true; }
        @Override public void mouseReleased(MouseEvent event) { interrupted = true; }
        @Override public void close() { used = true; binding.view().removeMouseListener(this); }

        /** 目标索引由原生命中和选择产生，不根据软件名或形状名选择发布路径。 */
        Plan(Container root, Point center, Point anchor, List<Point> path, boolean move, Seal seal) {
            this.root = root;
            this.move = move;
            this.seal = seal;
            version = seal == null ? -1 : seal.version;
            modelChanges = seal == null ? -1 : seal.modelChanges;
            var scan = new DiscoveryProbe.Discovery(root);
            check(scan.bindings.size() == 1, "需要唯一视图");
            binding = scan.bindings.getFirst();
            var v = binding.view();
            check(binding.valid(root) && v.getSelectionCount() == 1 && top(center) && top(anchor)
                    && independent(binding.work()), "原生绑定或作品拓扑不适用");
            members = List.copyOf(binding.work().getChildren());
            start = members.stream().map(Figure::getTransformRestoreData).toList();
            user = index(v.getSelectedFigures().iterator().next());
            target = index(v.findFigure(local(center)));
            check(target >= 0 && user >= 0 && user != target && v.findHandle(local(anchor)) == null, "目标冲突");
            this.anchor = local(anchor);
            this.path = path.stream().map(Point::new).toList();
            result = replay(true);
            v.addMouseListener(this);
        }

        /** 使用引用身份。 */
        int index(Figure f) {
            for (int i = 0; i < members.size(); i++) if (members.get(i) == f) return i;
            return -1;
        }

        /** 仅在组件树内转换目标坐标。 */
        Point local(Point p) { return new Point(p.x - binding.origin().x, p.y - binding.origin().y); }
        /** 拒绝穿透遮挡。 */
        boolean top(Point p) {
            return SwingUtilities.getDeepestComponentAt(root, p.x, p.y) == binding.view().getComponent();
        }

        /** 只给副本手柄 trackStart 和 trackStep，不能经原视图结束副本手势。 */
        Drawing replay(boolean first) {
            var d = binding.work();
            var live = boxes(d);
            var sandbox = isolated(d);
            Figure subject = sandbox.getChild(target);
            Handle h = move ? new MoveHandle(subject, RelativeLocator.center()) : ResizeHandleKit.southEast(subject);
            h.setView(binding.view());
            try {
                check(h.getOwner() == subject && h.contains(anchor), "原生手柄未命中目标");
                h.trackStart(anchor, BUTTON1_DOWN_MASK);
                for (int n = 0; n < path.size(); n++) {
                    h.trackStep(anchor, local(path.get(n)), BUTTON1_DOWN_MASK);
                    var after = boxes(sandbox);
                    check(live.equals(boxes(d)), "副本改写原作");
                    for (int i = 0; i < members.size(); i++) if (i != target)
                        check(after.get(i).equals(live.get(i)), "副本同步联动");
                    if (first) preview.add(after);
                    else check(preview.get(n).get(target).equals(after.get(target)), "重放不一致");
                }
            } finally {
                h.setView(null);
                h.dispose();
            }
            return sandbox;
        }

        /** 在已知手势中仅允许原端继续修改自己的对象。用户结束、目标改动等都不发布。 */
        boolean valid() {
            var d = binding.work();
            if (interrupted || !binding.valid(root) || !DiscoveryProbe.selected(binding, members.get(user))
                    || !independent(d) || d.getChildCount() != members.size()
                    || !top(path.getLast()) || !binding.view().getComponent().isEnabled()) return false;
            for (int i = 0; i < members.size(); i++) {
                if (d.getChild(i) != members.get(i)) return false;
                if (i != user && !Objects.equals(start.get(i), d.getChild(i).getTransformRestoreData())) return false;
            }
            return true;
        }

        /** 副本只能作为独立返回值。原位调用需要从创建期取得并保持有效的受控来源。 */
        String publish(boolean copyOnly) {
            if (used) return "spent";
            used = true;
            if (!valid()) return "stale";
            result = replay(false);
            if (copyOnly) return "copy";
            var d = binding.work();
            Figure f = members.get(target);
            if (seal == null || seal.work != d || seal.subject != f) return "unproven";
            if (seal.registrations != 0 || seal.version != version || seal.modelChanges != modelChanges
                    || !valid()) return "changed";
            Object next = result.getChild(target).getTransformRestoreData();
            if (Objects.equals(next, start.get(target))) return "unchanged";
            apply(f, next);
            if (!boxes(d).equals(boxes(result)) || seal.version != version + 1 || seal.registrations != 0)
                return "uncertain";
            d.fireUndoableEditHappened(new TransformRestoreEdit(f, start.get(target), f.getTransformRestoreData()));
            return boxes(d).equals(boxes(result)) && seal.registrations == 0 && seal.version == version + 1
                    && seal.modelChanges == modelChanges + 1 ? "announced" : "uncertain";
        }
    }

    /** 专用宿主私有构造结束前安装固定审计。普通宿主保留原库实例，没有凭证。 */
    private static final class Host implements AutoCloseable {
        final JPanel root = new JPanel(null);
        final DefaultDrawingView view = new DefaultDrawingView();
        final DefaultDrawingEditor editor = new DefaultDrawingEditor();
        final SelectionTool tool = new SelectionTool();
        final UndoRedoManager history = new UndoRedoManager();
        final Figure user = new EllipseFigure(44, 44, 80, 56);
        final Figure other = new RectangleFigure(400, 135, 56, 64);
        final Figure target;
        final Drawing work;
        final Seal seal;
        final Point press;
        final int[] events = new int[3];
        final List<String> trace = new ArrayList<>();
        final List<String> commands = new ArrayList<>();
        final UndoableEditListener historyWatch = e -> commands.add("\"" + e.getEdit().getClass().getSimpleName() + "\"");
        final MouseAdapter counter = new MouseAdapter() {
            @Override public void mousePressed(MouseEvent e) { events[0]++; }
            @Override public void mouseDragged(MouseEvent e) { events[1]++; }
            @Override public void mouseReleased(MouseEvent e) { events[2]++; }
        };
        final FigureAdapter hidden = new FigureAdapter() {
            @Override public void figureChanged(FigureEvent e) {
                other.willChange();
                other.transform(AffineTransform.getTranslateInstance(5, 7));
                other.changed();
            }
        };

        /** 用户经原生点击选中 A，经手柄持续缩放。B 和 C 不参与原工具选择。 */
        Host(boolean managed, double scale) {
            work = managed ? new TrackedDrawing() : new DefaultDrawing();
            target = managed ? new TrackedTarget() : new RectangleFigure(240, 104, 72, 64);
            work.add(user);
            work.add(target);
            work.add(other);
            work.addUndoableEditListener(history);
            work.addUndoableEditListener(historyWatch);
            root.setSize(1030, 540);
            root.add(view);
            view.setBounds(18, 22, 990, 480);
            view.setDrawing(work);
            view.setScaleFactor(scale);
            editor.add(view);
            editor.setTool(tool);
            if (managed) {
                seal = new Seal(work, target);
                target.addFigureListener(seal);
                work.addCompositeFigureListener(seal);
                work.addUndoableEditListener(seal);
                ((TrackedTarget) target).seal = seal;
                ((TrackedDrawing) work).seal = seal;
            } else seal = null;
            Point center = point(user, false);
            DiscoveryProbe.send(view, MOUSE_PRESSED, center);
            DiscoveryProbe.send(view, MOUSE_RELEASED, center);
            view.addMouseListener(counter);
            view.addMouseMotionListener(counter);
            press = point(user, true);
            frame("initial");
            DiscoveryProbe.send(view, MOUSE_PRESSED, press);
            frame("user down");
            drag(8, 4);
        }

        /** 按真实视图换算局部坐标。 */
        Point point(Figure f, boolean corner) {
            var b = f.getBounds();
            return view.drawingToView(corner ? new Point2D.Double(b.getMaxX(), b.getMaxY())
                    : new Point2D.Double(b.getCenterX(), b.getCenterY()));
        }

        /** 把测试的作品位移换算为真实视图位移。 */
        Point shifted(Point p, int dx, int dy) {
            return new Point(p.x + (int) (view.getScaleFactor() * dx), p.y + (int) (view.getScaleFactor() * dy));
        }

        /** 接入时只送根坐标和受控来源。 */
        Plan plan(boolean move) {
            Point center = point(target, false), a = point(target, !move);
            center.translate(18, 22);
            a.translate(18, 22);
            return new Plan(root, center, a, List.of(shifted(a, 8, 4), shifted(a, -12, 8), shifted(a, 16, 12)), move, seal);
        }

        /** 每帧检查原编辑器、视图、工具、选区和作品实例。 */
        void frame(String action) {
            check(!view.isDisplayable() && view.getDrawing() == work && view.getEditor() == editor
                    && editor.getActiveView() == view && editor.getTool() == tool
                    && editor.getDrawingViews().size() == 1 && view.getSelectionCount() == 1
                    && view.isFigureSelected(user), "原端绑定或选择改变");
            trace.add("{\"action\":\"" + action + "\",\"work\":" + boxes(work)
                    + ",\"events\":" + Arrays.toString(events) + ",\"commands\":" + commands.size() + "}");
        }

        /** 用户的原指针沿同一条手势继续操作。 */
        void drag(int dx, int dy) {
            DiscoveryProbe.send(view, MOUSE_DRAGGED, shifted(press, dx, dy));
            frame("user drag");
            check(DiscoveryProbe.box(user).equals(List.of(44., 44., 80. + dx, 56. + dy)), "原端不能续拖");
        }

        /** 仅由原端松手。 */
        void release(int dx, int dy) {
            DiscoveryProbe.send(view, MOUSE_RELEASED, shifted(press, dx, dy));
            frame("user up");
        }

        /** 独立宿主验证历史。原位落地或仅有用户一笔的情况分开核对。 */
        void verify(boolean wrote, List<List<Double>> initial, List<List<Double>> edited) {
            check(commands.size() == (wrote ? 2 : 1), "作品历史命令数量");
            history.undo();
            frame("host undo");
            check(boxes(work).equals(List.of(initial.get(0), edited.get(1), initial.get(2))), "用户回退串扰");
            if (wrote) {
                history.undo();
                frame("host undo");
                check(boxes(work).equals(initial) && !history.canUndo(), "发布无法单独撤销");
                history.redo();
                frame("host redo");
                check(boxes(work).equals(List.of(initial.get(0), edited.get(1), initial.get(2))), "发布重做异常");
            } else check(!history.canUndo(), "意外附加历史");
            history.redo();
            frame("host redo");
            check(boxes(work).equals(edited) && !history.canRedo(), "最终历史异常");
        }

        /** 释放固定测试资源。 */
        @Override public void close() {
            if (seal != null) {
                target.removeFigureListener(seal);
                work.removeCompositeFigureListener(seal);
                work.removeUndoableEditListener(seal);
            }
            target.removeFigureListener(hidden);
            view.removeMouseListener(counter);
            view.removeMouseMotionListener(counter);
            view.removeFromSelection(user);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
            work.removeUndoableEditListener(historyWatch);
            work.removeUndoableEditListener(history);
            history.discardAllEdits();
        }
    }

    private static final List<List<Double>> INITIAL = List.of(List.of(44., 44., 80., 56.),
            List.of(240., 104., 72., 64.), List.of(400., 135., 56., 64.));

    /** 不把测试预期交给发布器。不同干预均使用同一条操作轨迹。 */
    private static String run(String mode, boolean move, double scale) {
        boolean managed = !mode.startsWith("opaque") && !mode.equals("copy");
        try (var h = new Host(managed, scale)) {
            if (mode.equals("opaque_hidden") || mode.equals("copy")) h.target.addFigureListener(h.hidden);
            String outcome;
            List<List<Double>> delivered;
            var plan = h.plan(move);
            boolean up = mode.equals("user_up");
            String observed;
            UndoableEditListener extra = e -> {};
            try (plan) {
                h.frame("preview");
                h.drag(12, 8);
                switch (mode) {
                    case "late" -> h.target.addFigureListener(h.hidden);
                    case "late_back" -> {
                        h.target.addFigureListener(h.hidden);
                        h.target.removeFigureListener(h.hidden);
                    }
                    case "late_work" -> h.work.addUndoableEditListener(extra);
                    case "structure_back" -> {
                        var f = new EllipseFigure(355, 150, 12, 8);
                        h.work.add(f);
                        h.work.remove(f);
                    }
                    case "target_back" -> {
                        var old = h.target.getTransformRestoreData();
                        h.target.willChange();
                        h.target.transform(AffineTransform.getTranslateInstance(8, 4));
                        h.target.changed();
                        apply(h.target, old);
                    }
                    case "user_up" -> h.release(12, 8);
                    case "managed", "opaque", "opaque_hidden", "copy" -> {}
                    default -> throw new IllegalArgumentException(mode);
                }
                outcome = plan.publish(mode.equals("copy"));
                observed = h.seal == null ? "null" : List.of(h.seal.registrations,
                        h.seal.version - plan.version, h.seal.modelChanges - plan.modelChanges).toString();
                check(plan.publish(false).equals("spent"), "重复发布");
                h.frame(outcome);
                delivered = boxes(plan.result);
            } finally {
                if (mode.equals("late_work")) h.work.removeUndoableEditListener(extra);
            }
            String expected = switch (mode) {
                case "managed" -> "announced";
                case "opaque", "opaque_hidden" -> "unproven";
                case "user_up" -> "stale";
                case "copy" -> "copy";
                default -> "changed";
            };
            check(outcome.equals(expected), mode + " " + outcome);
            boolean wrote = outcome.equals("announced");
            var changed = move ? List.of(256., 116., 72., 64.) : List.of(240., 104., 88., 76.);
            check(delivered.get(1).equals(changed) && delivered.get(2).equals(INITIAL.get(2)), "副本不符");
            if (!up) check(delivered.getFirst().equals(DiscoveryProbe.box(h.user)), "副本遗漏用户新进度");
            check(DiscoveryProbe.box(h.target).equals(wrote ? changed : INITIAL.get(1))
                    && DiscoveryProbe.box(h.other).equals(INITIAL.get(2)), "原作越界");
            if (!up) {
                check(Arrays.equals(h.events, new int[]{1, 2, 0}), "额外事件");
                h.drag(20, 16);
                h.release(20, 16);
            }
            check(Arrays.equals(h.events, new int[]{1, up ? 2 : 3, 1}), "原手势中断");
            h.verify(wrote, INITIAL, boxes(h.work));
            check(boxes(plan.result).equals(delivered), "后续原件操作影响副本");
            return "{\"mode\":\"" + mode + "\",\"scale\":" + scale + ",\"move\":" + move
                    + ",\"observed\":" + observed + ",\"outcome\":\"" + outcome + "\",\"preview\":" + plan.preview + ",\"isolated\":" + delivered
                    + ",\"commands\":" + h.commands + ",\"trace\":" + h.trace + "}";
        }
    }

    /** 负对照。两个普通宿主公开几何、独立预演及初始栈相同，直接修改原件的结果却不同。 */
    private static String raw(boolean hidden) {
        try (var h = new Host(false, 1.)) {
            if (hidden) h.target.addFigureListener(h.hidden);
            try (var p = h.plan(true)) {
                var preview = boxes(p.result);
                h.frame("preview");
                check(h.commands.isEmpty() && !h.history.canUndo(), "预演误写");
                apply(h.target, p.result.getChild(p.target).getTransformRestoreData());
                h.frame("raw apply");
                check(DiscoveryProbe.box(h.target).equals(preview.get(1))
                        && boxes(h.work).equals(preview) != hidden, "未复现丢失的监听");
                h.drag(20, 16);
                h.release(20, 16);
                return "{\"hidden\":" + hidden + ",\"isolated\":" + preview + ",\"trace\":" + h.trace + "}";
            }
        }
    }

    /** 原生连接线克隆会暂时持有原端点并注册监听。观察公开关系，不读取库私有字段。 */
    private static String connection() {
        try (var h = new Host(true, 1.)) {
            var line = new LineConnectionFigure();
            line.setStartConnector(h.user.findConnector(h.user.getStartPoint(), line));
            line.setEndConnector(h.target.findConnector(h.target.getStartPoint(), line));
            h.work.add(line);
            line.updateConnection();
            check(!independent(h.work), "遗漏公开连接线");
            int registrations = h.seal.registrations;
            // 仅作为显式负对照执行未经准入的原始克隆。
            Drawing copy = (Drawing) h.work.clone();
            int delta = h.seal.registrations - registrations;
            var remap = new IdentityHashMap<Figure, Figure>();
            for (int i = 0; i < copy.getChildCount(); i++) remap.put(h.work.getChild(i), copy.getChild(i));
            var link = (LineConnectionFigure) remap.get(line);
            boolean shared = link.getStartFigure() == h.user && link.getEndFigure() == h.target;
            check(shared && delta > 0, "连接端点或监听行为变化");
            var before = DiscoveryProbe.box(link);
            h.drag(12, 8);
            var coupled = DiscoveryProbe.box(link);
            check(!before.equals(coupled), "原作移动未带动副本连接线");
            link.remap(remap, true);
            check(link.getStartFigure() == remap.get(h.user) && link.getEndFigure() == remap.get(h.target), "关系未重映射");
            var detached = DiscoveryProbe.box(link);
            h.drag(20, 16);
            h.release(20, 16);
            var after = DiscoveryProbe.box(link);
            check(after.equals(detached) && !after.equals(DiscoveryProbe.box(line)), "重映射后仍串扰");
            return "{\"sourceEndpoints\":" + shared + ",\"registrationsDuringClone\":" + delta
                    + ",\"before\":" + before + ",\"coupled\":" + coupled + ",\"remapped\":" + detached
                    + ",\"after\":" + after + ",\"sourceFinal\":" + DiscoveryProbe.box(line) + "}";
        }
    }

    /** 全部操作只在专用事件线程执行。 */
    private static void execute() {
        var runs = new ArrayList<String>();
        for (String mode : List.of("managed", "opaque", "opaque_hidden", "copy", "late", "late_back",
                "late_work", "target_back", "structure_back", "user_up"))
            for (double scale : List.of(1., 1.25, 2.))
                for (boolean move : List.of(false, true)) runs.add(run(mode, move, scale));
        System.out.println("{\"headless\":true,\"runs\":" + runs + ",\"raw\":[" + raw(false) + ","
                + raw(true) + "],\"connection\":" + connection() + "}");
    }

    /** 拒绝图形环境和外部命令。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(PublicationProbe::execute);
    }
}
