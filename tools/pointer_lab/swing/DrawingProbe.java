import java.awt.Color;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.geom.AffineTransform;
import java.awt.geom.Point2D;
import java.awt.geom.Rectangle2D;
import java.awt.image.BufferedImage;
import java.awt.image.DataBufferInt;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import javax.swing.SwingUtilities;
import javax.swing.event.UndoableEditEvent;
import javax.swing.event.UndoableEditListener;
import javax.swing.undo.UndoableEdit;
import org.jhotdraw.draw.DefaultDrawing;
import org.jhotdraw.draw.DefaultDrawingEditor;
import org.jhotdraw.draw.DefaultDrawingView;
import org.jhotdraw.draw.EllipseFigure;
import org.jhotdraw.draw.Figure;
import org.jhotdraw.draw.RectangleFigure;
import org.jhotdraw.draw.event.FigureAdapter;
import org.jhotdraw.draw.event.FigureEvent;
import org.jhotdraw.draw.event.FigureSelectionListener;
import org.jhotdraw.draw.event.ToolEvent;
import org.jhotdraw.draw.event.ToolListener;
import org.jhotdraw.draw.event.TransformRestoreEdit;
import org.jhotdraw.draw.tool.SelectionTool;
import org.jhotdraw.draw.tool.Tool;
import org.jhotdraw.undo.UndoRedoManager;

/** 仅在无头 EDT 驱动两套 JHotDraw 7 标准工具。无窗口、系统键鼠、剪贴板或磁盘文稿。 */
public final class DrawingProbe {
    private static final int[] EVENT = {MouseEvent.MOUSE_PRESSED, MouseEvent.MOUSE_DRAGGED,
            MouseEvent.MOUSE_DRAGGED, MouseEvent.MOUSE_DRAGGED, MouseEvent.MOUSE_RELEASED};
    private static final String[] PHASE = {"down", "move", "move", "move", "up"};
    private static final int[][] DX = {{0, 13, -6, 22, 22}, {0, -8, 15, -16, -16}};
    private static final int[][] DY = {{0, 4, -7, 18, 18}, {0, -3, 10, 5, 5}};
    private static final String[] MODE = {"move", "user_resize", "peer_resize", "resize"};

    /** 启用与否不依赖 JVM 的 assertions 开关。 */
    private static void check(boolean ok, String where) {
        if (!ok) throw new IllegalStateException(where);
    }

    /** 每次直接读回图形边界。轨迹均使用整数坐标，不能把四舍五入的值当成通过。 */
    private record Box(int x, int y, int width, int height) {
        static Box read(Figure figure) {
            var r = figure.getBounds();
            var box = new Box((int) r.x, (int) r.y, (int) r.width, (int) r.height);
            check(r.x == box.x && r.y == box.y && r.width == box.width && r.height == box.height, "非整点位置");
            return box;
        }

        /** 仅供独立核验使用，不参与事件派发。 */
        Box expected(boolean resize, int dx, int dy) {
            return resize ? new Box(x, y, width + dx, height + dy) : new Box(x + dx, y + dy, width, height);
        }

        @Override public String toString() {
            return List.of(x, y, width, height).toString();
        }
    }

    /** 单路拥有活动视图和工具。仅通过鼠标命中产生选择及后续变换。 */
    private static final class Lane implements AutoCloseable {
        final DefaultDrawingEditor editor = new DefaultDrawingEditor();
        final DefaultDrawingView view = new DefaultDrawingView();
        final Tool tool = new SelectionTool();
        int completions;
        final ToolListener completion = new ToolListener() {
            @Override public void toolStarted(ToolEvent e) {}
            @Override public void areaInvalidated(ToolEvent e) {}
            @Override public void boundsInvalidated(ToolEvent e) {}
            @Override public void toolDone(ToolEvent e) {
                if (e.getTool() == tool && e.getView() == view) completions++;
            }
        };
        final Figure subject;
        final Point start;
        final boolean resize;

        /** 经普通点击选中对象，再从原生视图取得主体或右下角手柄的按下位置。 */
        Lane(DefaultDrawing drawing, Figure figure, boolean resize) {
            this.subject = figure;
            this.resize = resize;
            view.setDrawing(drawing);
            view.setSize(420, 230);
            editor.add(view);
            editor.setTool(tool);
            tool.addToolListener(completion);
            var b = figure.getBounds();
            var center = view.drawingToView(new Point2D.Double(b.getCenterX(), b.getCenterY()));
            check(!view.isDisplayable() && view.findFigure(center) == subject, "组件或图形命中异常");
            send(MouseEvent.MOUSE_PRESSED, center);
            send(MouseEvent.MOUSE_RELEASED, center);
            start = resize ? view.drawingToView(new Point2D.Double(b.getMaxX(), b.getMaxY())) : center;
            var handle = view.findHandle(start);
            check(resize ? handle != null && handle.getOwner() == subject : handle == null, "工具命中不符");
        }

        /** 只给当前组件局部坐标，绝对坐标占位，不读取桌面。 */
        void send(int type, Point p) {
            view.dispatchEvent(new MouseEvent(view, type, System.currentTimeMillis(),
                    type == MouseEvent.MOUSE_RELEASED ? 0 : MouseEvent.BUTTON1_DOWN_MASK,
                    p.x, p.y, 0, 0, type == MouseEvent.MOUSE_DRAGGED ? 0 : 1,
                    false, type == MouseEvent.MOUSE_DRAGGED ? MouseEvent.NOBUTTON : MouseEvent.BUTTON1));
        }

        /** 仅 editor 持有工具不代表事件仍能交付，按下和移动入口都必须保持唯一。 */
        boolean attached(DefaultDrawing drawing) {
            return editor.getTool() == tool && editor.getActiveView() == view && view.getDrawing() == drawing
                    && view.getEditor() == editor && view.isEnabled() && !view.isDisplayable()
                    && Arrays.stream(view.getMouseListeners()).filter(l -> l == tool).count() == 1
                    && Arrays.stream(view.getMouseMotionListeners()).filter(l -> l == tool).count() == 1;
        }

        /** 检查命中对象和工具选择没有被另一端夺走。 */
        void verify(DefaultDrawing drawing) {
            check(view.getDrawing() == drawing && editor.getActiveView() == view
                    && view.getSelectedFigures().equals(Set.of(subject)) && !view.isDisplayable(), "视图或选区串扰");
        }

        /** 原生历史保留在作品上，撤离两端原始工具。 */
        @Override public void close() {
            tool.removeToolListener(completion);
            editor.setTool(null);
            editor.remove(view);
            view.setDrawing(null);
        }
    }

    /** 框架历史只有一份。独立记录送达历史接收端的原生编辑对象，不创建第二套撤销栈。 */
    private static final class Journal {
        final UndoRedoManager history = new UndoRedoManager();
        final List<UndoableEdit> delivered = new ArrayList<>();

        List<UndoableEdit> confirmed = List.of();
        UndoableEdit draft;
        final List<UndoableEditEvent> pending = new ArrayList<>();
        final UndoableEditListener receiver = event -> {
            if (event.getEdit() == draft) pending.add(event);
            else accept(event);
        };

        Journal(DefaultDrawing drawing) {
            drawing.addUndoableEditListener(receiver);
        }

        /** 宿主原有命令即时交付。只有本端拟补的同一命令在两条通知都到达之后才交付。 */
        private void accept(UndoableEditEvent event) {
            history.undoableEditHappened(event);
            delivered.add(event.getEdit());
        }

        /** 仅限由当前实验掌管唯一历史入口的宿主。通知缺失、重复或夹入其他编辑都不补记。 */
        boolean offer(DefaultDrawing drawing, UndoableEdit edit, List<UndoableEdit> observed, int prior) {
            if (draft != null || prior != delivered.size() || prior != observed.size()) return false;
            draft = edit;
            try {
                drawing.fireUndoableEditHappened(edit);
                if (pending.size() != 1 || delivered.size() != prior || observed.size() != prior + 1
                        || observed.getLast() != edit || history.canRedo()) return false;
                accept(pending.getFirst());
                return true;
            } finally {
                draft = null;
                pending.clear();
            }
        }

        /** 只有实际投递的编辑进入报告。 */
        List<String> names() {
            return delivered.stream().map(e -> "\"" + e.getClass().getSimpleName() + "\"").toList();
        }
    }

    /** 闭合的两视图实验。只认可单一图形连续变化，独立核对每次投递前后的监听与历史。 */
    private static final class Bridge extends FigureAdapter implements AutoCloseable {
        private record Gesture(Figure target, Object original, Rectangle2D bounds) {}
        final DefaultDrawing drawing;
        final Journal journal;
        final List<Lane> lanes;
        final List<Figure> shapes;
        final Map<Lane, Gesture> held = new IdentityHashMap<>();
        final List<UndoableEdit> observed = new ArrayList<>();
        final UndoableEditListener witness = event -> observed.add(event.getEdit());
        final FigureSelectionListener selection = event -> revoked = true;
        Figure moving;
        int changed, accounted, added, version;
        boolean revoked;

        /** 初始选择已经由两个原生工具完成。此后任何改选都终止补记资格。 */
        Bridge(DefaultDrawing drawing, Journal journal, Lane a, Lane b) {
            this.drawing = drawing;
            this.journal = journal;
            lanes = List.of(a, b);
            shapes = List.copyOf(drawing.getChildren());
            // 仅承接同一接收端上次完整结束且两方均已见证的前缀，不接纳未知旧命令。
            observed.addAll(journal.confirmed);
            accounted = observed.size();
            drawing.addUndoableEditListener(witness);
            for (Lane lane : lanes) lane.view.addFigureSelectionListener(selection);
            for (Figure shape : shapes) shape.addFigureListener(this);
        }

        /** 只有当前接收端正在拖动的对象可以发出一次变更。 */
        @Override public void figureChanged(FigureEvent event) {
            version++;
            if (event.getFigure() != moving || ++changed != 1) revoked = true;
        }
        @Override public void attributeChanged(FigureEvent event) { revoked = true; }
        @Override public void figureRemoved(FigureEvent event) { revoked = true; }
        @Override public void figureAdded(FigureEvent event) { revoked = true; }
        @Override public void figureRequestRemove(FigureEvent event) { revoked = true; }

        /** 只有两个监听路径按相同顺序收到同一批编辑、没有待重做分支时才继续。 */
        private boolean synced() {
            if (revoked || !shapes.equals(drawing.getChildren()) || journal.history.canRedo()
                    || !lanes.getFirst().attached(drawing) || !lanes.getLast().attached(drawing)
                    || journal.history.canUndo() != !observed.isEmpty()
                    || observed.size() != journal.delivered.size()) return false;
            for (int i = 0; i < observed.size(); i++)
                if (observed.get(i) != journal.delivered.get(i) || !observed.get(i).canUndo()) return false;
            return true;
        }

        /** 在原生按下之前识别实际目标。既不读夹具的期望身份，也不依赖图形或工具名称。 */
        private Gesture begin(Lane lane, Point p) {
            var handle = lane.view.findHandle(p);
            Figure hit = handle == null ? lane.view.findFigure(p) : handle.getOwner();
            if (hit == null || !hit.isTransformable() || !shapes.contains(hit) || held.containsKey(lane)
                    || !lane.view.getSelectedFigures().equals(Set.of(hit))) return null;
            for (Lane other : lanes) if (other != lane && other.view.isFigureSelected(hit)) return null;
            return new Gesture(hit, hit.getTransformRestoreData(), hit.getBounds());
        }

        /** 观察真实派发。只在松手后没有任何原生命令，且全程证据未中断时发布一次变换恢复命令。 */
        void send(Lane lane, int type, Point p) {
            if (type == MouseEvent.MOUSE_PRESSED) held.put(lane, begin(lane, p));
            Gesture g = held.get(lane);
            if (g == null || !synced() || observed.size() != accounted) revoked = true;
            int completed = lane.completions;
            changed = 0;
            boolean drag = type == MouseEvent.MOUSE_DRAGGED;
            moving = drag && g != null ? g.target() : null;
            try {
                lane.send(type, p);
            } finally {
                moving = null;
            }
            if (!synced() || changed != (drag ? 1 : 0) || g == null || lane.view.getDrawing() != drawing
                    || !lane.view.getSelectedFigures().equals(Set.of(g.target()))) {
                revoked = true;
                return;
            }
            if (type != MouseEvent.MOUSE_RELEASED) {
                if (observed.size() != accounted) revoked = true;
                return;
            }
            // 部分原生工具只提交编辑，不发 toolDone。缺少原生命令时必须另有工具级松手回执。
            if (observed.size() == accounted && lane.completions != completed + 1) {
                revoked = true;
                return;
            }
            held.remove(lane);
            boolean modified = !g.target().getBounds().equals(g.bounds());
            if (observed.size() == accounted && modified) {
                var edit = new TransformRestoreEdit(g.target(), g.original(), g.target().getTransformRestoreData());
                if (!journal.offer(drawing, edit, observed, accounted)) {
                    revoked = true;
                    return;
                }
                added++;
                if (!synced() || observed.getLast() != edit) revoked = true;
            }
            accounted += modified ? 1 : 0;
            if (observed.size() != accounted) revoked = true;
        }

        /** 移除私有观察器与未完成的凭据。关闭不能替代松手。 */
        @Override public void close() {
            if (held.isEmpty() && synced() && observed.size() == accounted)
                journal.confirmed = List.copyOf(observed);
            drawing.removeUndoableEditListener(witness);
            for (Lane lane : lanes) lane.view.removeFigureSelectionListener(selection);
            for (Figure shape : shapes) shape.removeFigureListener(this);
            held.clear();
        }
    }

    /** 只在内存中绘制共享作品。比对像素数组，避免用命令通知代替实际绘制结果。 */
    private static int[] pixels(DefaultDrawing drawing) {
        var image = new BufferedImage(420, 230, BufferedImage.TYPE_INT_RGB);
        var g = image.createGraphics();
        try {
            g.setClip(0, 0, image.getWidth(), image.getHeight());
            g.setColor(Color.WHITE);
            g.fillRect(0, 0, image.getWidth(), image.getHeight());
            drawing.draw(g);
            return ((DataBufferInt) image.getRaster().getDataBuffer()).getData();
        } finally {
            g.dispose();
        }
    }

    /** 在同一对象上复核全部图形，包括两端都不应接触的第三个矩形。 */
    private static List<Box> observe(DefaultDrawing drawing, List<Figure> figures, List<Box> expected) {
        var boxes = figures.stream().map(Box::read).toList();
        check(drawing.getChildren().equals(figures) && expected.equals(boxes), "实际边界或图形次序异常 " + boxes);
        return boxes;
    }

    /** 每组重建作品。原生组与补记组使用同样的原生工具、历史接收端与回放核验。 */
    private static String trial(int mode, String order, boolean reverse, boolean detail, boolean supplement) {
        var drawing = new DefaultDrawing();
        List<Figure> figures = List.of(new RectangleFigure(45, 44, 84, 54),
                new EllipseFigure(255, 108, 76, 66), new RectangleFigure(173, 42, 39, 33));
        figures.forEach(drawing::add);
        var original = figures.stream().map(Box::read).toList();
        int userId = reverse ? 1 : 0;
        var expected = new ArrayList<>(original);
        var commands = new ArrayList<Integer>();
        var journal = new Journal(drawing);
        var edits = journal.delivered;
        int added = 0;
        var frames = new ArrayList<String>();
        var history = journal.history;
        int[] initialImage = detail ? pixels(drawing) : null;
        try (var user = new Lane(drawing, figures.get(userId), (mode & 1) != 0);
             var peer = new Lane(drawing, figures.get(1 - userId), (mode & 2) != 0);
             var bridge = supplement ? new Bridge(drawing, journal, user, peer) : null) {
            int[] step = {0, 0};
            for (char token : order.toCharArray()) {
                int side = token == 'a' ? 0 : 1;
                int target = side == 0 ? userId : 1 - userId;
                Lane active = side == 0 ? user : peer;
                int k = step[side]++, dx = DX[side][k], dy = DY[side][k];
                var p = new Point(active.start.x + dx, active.start.y + dy);
                if (bridge == null) active.send(EVENT[k], p);
                else {
                    bridge.send(active, EVENT[k], p);
                    check(!bridge.revoked, "补记前置不符 " + mode + " " + token + k + " " + bridge.changed);
                    added = bridge.added;
                }
                user.verify(drawing);
                peer.verify(drawing);
                expected.set(target, original.get(target).expected(active.resize, dx, dy));
                var boxes = observe(drawing, figures, expected);
                // 本版主体拖动只改变几何，未提交历史。此处保留反例而非替宿主补写。
                if (k == 4 && (active.resize || supplement)) commands.add(target);
                check(edits.size() == commands.size() && history.canUndo() == !commands.isEmpty(),
                        "实际入栈时机变化，请复核 " + edits);
                if (detail) frames.add("{\"action\":\"" + (side == 0 ? "user " : "peer ") + PHASE[k]
                        + "\",\"point\":[" + p.x + "," + p.y + "],\"boxes\":" + boxes
                        + ",\"edits\":" + edits.size() + "}");
            }
        }
        int nativeEdits = Integer.bitCount(mode & ((order.chars().filter(c -> c == 'a').count() == 5 ? 1 : 0)
                | (order.chars().filter(c -> c == 'b').count() == 5 ? 2 : 0)));
        check(edits.size() - added == nativeEdits, "原生命令被重复计入或遗漏");
        var after = List.copyOf(expected);
        int[] finalImage = detail ? pixels(drawing) : null;
        var replay = new ArrayList<List<Box>>();
        replay.add(observe(drawing, figures, expected));
        for (int index = commands.size() - 1; index >= 0; index--) {
            history.undo();
            int id = commands.get(index);
            expected.set(id, original.get(id));
            replay.add(observe(drawing, figures, expected));
        }
        boolean recovered = replay.getLast().equals(original);
        check(!history.canUndo() && recovered == (commands.size() == 2), "整份作品的实际可撤销范围变化");
        if (detail) check(!Arrays.equals(initialImage, finalImage)
                && Arrays.equals(initialImage, pixels(drawing)) == recovered, "撤销后的图像与几何不符");
        for (int id : commands) {
            history.redo();
            expected.set(id, after.get(id));
            replay.add(observe(drawing, figures, expected));
        }
        check(!history.canRedo() && edits.size() == commands.size()
                && (!detail || Arrays.equals(finalImage, pixels(drawing))), "重做后作品不符");
        if (!detail) return "";
        return "{\"mode\":\"" + MODE[mode] + "\",\"userId\":" + userId
                + ",\"order\":\"" + order + "\",\"initial\":" + original + ",\"frames\":" + frames
                + ",\"edits\":" + journal.names() + ",\"native\":" + (edits.size() - added)
                + ",\"added\":" + added + ",\"fullUndo\":" + recovered + ",\"replay\":" + replay + "}";
    }

    /** 单独破坏补记前提。命令丢失、他端接管、未经本端口的改动均不能触发历史修补。 */
    private static String conflict(String kind) {
        var drawing = new DefaultDrawing();
        var rect = new RectangleFigure(45, 44, 84, 54);
        var ellipse = new EllipseFigure(255, 108, 76, 66);
        drawing.add(rect);
        drawing.add(ellipse);
        var journal = new Journal(drawing);
        boolean gap = kind.equals("lost_observer");
        try (var a = new Lane(drawing, rect, gap);
             var b = new Lane(drawing, ellipse, false);
             var guard = new Bridge(drawing, journal, a, b)) {
            var p = new Point(a.start.x + 7, a.start.y + 6);
            guard.send(a, MouseEvent.MOUSE_PRESSED, a.start);
            guard.send(a, MouseEvent.MOUSE_DRAGGED, p);
            check(!guard.revoked, "负对照在注入前被拒绝");
            if (gap || kind.equals("lost_observer_move")) {
                drawing.removeUndoableEditListener(guard.witness);
            } else if (kind.equals("lost_receiver")) {
                drawing.removeUndoableEditListener(journal.receiver);
            } else if (kind.equals("lost_completion")) {
                a.tool.removeToolListener(a.completion);
            } else if (kind.equals("takeover")) {
                var hit = b.view.drawingToView(new Point2D.Double(90, 70));
                b.send(MouseEvent.MOUSE_PRESSED, hit);
                b.send(MouseEvent.MOUSE_RELEASED, hit);
                check(b.view.isFigureSelected(rect), "未产生实际接管");
            } else {
                var end = new Point(b.start.x - 4, b.start.y + 7);
                b.send(MouseEvent.MOUSE_PRESSED, b.start);
                b.send(MouseEvent.MOUSE_DRAGGED, end);
                b.send(MouseEvent.MOUSE_RELEASED, end);
                check(Box.read(ellipse).equals(new Box(251, 115, 76, 66)), "外部变更未生效");
            }
            guard.send(a, MouseEvent.MOUSE_RELEASED, p);
            check(guard.revoked && guard.added == 0 && journal.history.canUndo() == gap
                    && journal.delivered.size() == (gap ? 1 : 0),
                    "证据中断后误补了历史");
            if (gap) {
                journal.history.undo();
                check(!journal.history.canUndo() && Box.read(rect).equals(new Box(45, 44, 84, 54)), "重复命令");
            }
            return "{\"case\":\"" + kind + "\",\"native\":" + journal.delivered.size()
                    + ",\"added\":" + guard.added + ",\"revoked\":" + guard.revoked + "}";
        }
    }

    /** 独立观察器在手势开始前挂接。每次票据只允许尝试收尾一次，任何额外输入都使之失效。 */
    private static final class Finish extends MouseAdapter implements AutoCloseable {
        final Bridge bridge;
        final Lane user, peer;
        final Tool tool;
        final AffineTransform axes;
        int primary, incoming, releases, version, entries;
        Point last;
        boolean armed;
        List<Box> boxes;

        Finish(Bridge b, Lane owner, Lane other) {
            bridge = b;
            user = owner;
            peer = other;
            tool = peer.editor.getTool();
            axes = peer.view.getDrawingToViewTransform();
            for (Lane lane : bridge.lanes) {
                lane.view.addMouseListener(this);
                lane.view.addMouseMotionListener(this);
            }
        }

        /** 不阻拦事件，只取实际到达的坐标和计数。 */
        private void receive(MouseEvent e) {
            armed = false;
            if (e.getSource() == user.view) primary++;
            else {
                incoming++;
                last = e.getID() == MouseEvent.MOUSE_DRAGGED ? e.getPoint() : null;
                if (e.getID() == MouseEvent.MOUSE_RELEASED) releases++;
            }
        }
        @Override public void mousePressed(MouseEvent e) { receive(e); }
        @Override public void mouseDragged(MouseEvent e) { receive(e); }
        @Override public void mouseReleased(MouseEvent e) { receive(e); }

        /** 只从最后一次已确认的私有拖动建立收尾依据。 */
        void confirm(Point expected) {
            check(expected.equals(last) && bridge.changed == 1 && bridge.synced(), "缺少最后一次拖动");
            boxes = bridge.shapes.stream().map(Box::read).toList();
            version = bridge.version;
            entries = bridge.observed.size();
            armed = true;
        }

        /** 只给私有工具发送一次同点松手，真实回执不足时绝不追发。 */
        boolean finish() {
            if (!armed) return false;
            armed = false;
            if (!bridge.synced() || version != bridge.version || entries != bridge.observed.size()
                    || entries != bridge.accounted || !bridge.held.containsKey(peer)
                    || tool != peer.editor.getTool() || peer.editor.getActiveView() != peer.view
                    || peer.view.getDrawing() != bridge.drawing || peer.view.getEditor() != peer.editor
                    || !axes.equals(peer.view.getDrawingToViewTransform())
                    || !boxes.equals(bridge.shapes.stream().map(Box::read).toList())) return false;
            var target = bridge.held.get(peer).target();
            var handle = peer.view.findHandle(last);
            var hit = handle == null ? peer.view.findFigure(last) : handle.getOwner();
            if (hit != target || user.view.isFigureSelected(hit)
                    || !peer.view.getSelectedFigures().equals(Set.of(hit))) return false;
            int ownerBefore = primary, before = incoming;
            bridge.send(peer, MouseEvent.MOUSE_RELEASED, last);
            check(bridge.synced() && primary == ownerBefore && incoming == before + 1 && releases == 1
                    && bridge.version == version && !bridge.held.containsKey(peer)
                    && bridge.observed.size() == entries + 1
                    && boxes.equals(bridge.shapes.stream().map(Box::read).toList()), "收尾意外改变了作品或事件");
            return true;
        }

        @Override public void close() {
            for (Lane lane : bridge.lanes) {
                lane.view.removeMouseListener(this);
                lane.view.removeMouseMotionListener(this);
            }
        }
    }

    /** 主端继续操作时单独收尾第二路。另测临时接管和采样后版本变化，绝不凭旧票据补发。 */
    private static String stop(boolean resize, boolean reverse, String kind) {
        var drawing = new DefaultDrawing();
        List<Figure> figures = List.of(new RectangleFigure(45, 44, 84, 54), new EllipseFigure(255, 108, 76, 66));
        figures.forEach(drawing::add);
        int id = reverse ? 1 : 0;
        var initial = figures.stream().map(Box::read).toList();
        var journal = new Journal(drawing);
        try (var a = new Lane(drawing, figures.get(id), true);
             var b = new Lane(drawing, figures.get(1 - id), resize);
             var guard = new Bridge(drawing, journal, a, b);
             var stop = new Finish(guard, a, b)) {
            guard.send(a, MouseEvent.MOUSE_PRESSED, a.start);
            guard.send(b, MouseEvent.MOUSE_PRESSED, b.start);
            var point = new Point(b.start.x + 8, b.start.y - 6);
            guard.send(a, MouseEvent.MOUSE_DRAGGED, new Point(a.start.x + 4, a.start.y + 3));
            guard.send(b, MouseEvent.MOUSE_DRAGGED, point);
            var expected = new ArrayList<>(initial);
            expected.set(id, initial.get(id).expected(true, 4, 3));
            expected.set(1 - id, initial.get(1 - id).expected(resize, 8, -6));
            observe(drawing, figures, expected);
            stop.confirm(point);
            if (kind.equals("takeover")) {
                var where = b.subject.getBounds();
                var center = a.view.drawingToView(new Point2D.Double(where.getCenterX(), where.getCenterY()));
                a.send(MouseEvent.MOUSE_PRESSED, center);
                a.send(MouseEvent.MOUSE_RELEASED, center);
                check(a.view.isFigureSelected(b.subject), "未发生接管");
            } else if (kind.equals("disabled")) {
                b.view.setEnabled(false);
            } else if (kind.equals("unwired")) {
                b.view.removeMouseListener(stop.tool);
            } else if (kind.equals("no_motion")) {
                a.view.removeMouseMotionListener(a.tool);
            } else if (kind.equals("changed")) {
                // 不经过收尾观察器的另一视图做出真实改动，验证即使两路收件数不变也会拒绝。
                try (var third = new Lane(drawing, b.subject, false)) {
                    var q = new Point(third.start.x + 4, third.start.y + 7);
                    third.send(MouseEvent.MOUSE_PRESSED, third.start);
                    third.send(MouseEvent.MOUSE_DRAGGED, q);
                    third.send(MouseEvent.MOUSE_RELEASED, q);
                }
                check(stop.armed && guard.version != stop.version, "没有实际外部修改");
            }
            boolean done = stop.finish();
            check(!stop.finish() && done == kind.equals("finish") && stop.releases == (done ? 1 : 0),
                    "收尾资格或次数错误");
            String info = "{\"case\":\"" + kind + "\",\"userId\":" + id + ",\"resize\":" + resize
                    + ",\"releases\":" + stop.releases + ",\"point\":[" + point.x + "," + point.y + "]";
            if (!done) {
                check(journal.delivered.isEmpty(), "取消竟然入栈");
                return info + "}";
            }
            var stopped = observe(drawing, figures, expected);
            var end = new Point(a.start.x + 13, a.start.y + 11);
            guard.send(a, MouseEvent.MOUSE_DRAGGED, end);
            guard.send(a, MouseEvent.MOUSE_RELEASED, end);
            a.verify(drawing);
            b.verify(drawing);
            check(!guard.revoked && stop.primary == 4 && stop.incoming == 3 && journal.delivered.size() == 2,
                    "主端续拖或编辑命令不符");
            expected.set(id, initial.get(id).expected(true, 13, 11));
            var result = observe(drawing, figures, expected);
            var intermediate = new ArrayList<>(expected);
            intermediate.set(id, initial.get(id));
            var replay = new ArrayList<List<Box>>();
            for (var stage : List.of(intermediate, initial)) {
                journal.history.undo();
                replay.add(observe(drawing, figures, stage));
            }
            check(!journal.history.canUndo(), "收尾留下多余命令");
            for (var stage : List.of(intermediate, result)) {
                journal.history.redo();
                replay.add(observe(drawing, figures, stage));
            }
            check(!journal.history.canRedo(), "收尾重做不完整");
            return info + ",\"before\":" + stop.boxes + ",\"after\":" + stopped + ",\"end\":" + result
                    + ",\"added\":" + guard.added + ",\"replay\":" + replay + "}";
        }
    }

    /** 同一作品切换工具 24 轮。逐次重建视图后继续使用同一历史，保留此前每次松手的作品版本。 */
    private static int series(boolean reverse) {
        var drawing = new DefaultDrawing();
        List<Figure> figures = List.of(new RectangleFigure(45, 44, 84, 54),
                new EllipseFigure(255, 108, 76, 66), new RectangleFigure(173, 42, 39, 33));
        figures.forEach(drawing::add);
        var journal = new Journal(drawing);
        var states = new ArrayList<List<Box>>();
        states.add(figures.stream().map(Box::read).toList());
        int id = reverse ? 1 : 0;
        for (int turn = 0; turn < 24; turn++) {
            int mode = turn % 4;
            var original = states.getLast();
            var expected = new ArrayList<>(original);
            try (var a = new Lane(drawing, figures.get(id), (mode & 1) != 0);
                 var b = new Lane(drawing, figures.get(1 - id), (mode & 2) != 0);
                 var bridge = new Bridge(drawing, journal, a, b)) {
                int[] tick = {0, 0};
                int sign = turn % 8 < 4 ? 1 : -1;
                String order = (turn & 1) == 0 ? "abababaabb" : "babababbaa";
                for (char ch : order.toCharArray()) {
                    int side = ch == 'a' ? 0 : 1;
                    int target = side == 0 ? id : 1 - id;
                    Lane active = side == 0 ? a : b;
                    int k = tick[side]++;
                    int dx = sign * DX[side][k], dy = sign * DY[side][k];
                    bridge.send(active, EVENT[k], new Point(active.start.x + dx, active.start.y + dy));
                    expected.set(target, original.get(target).expected(active.resize, dx, dy));
                    if (k == 4) {
                        var version = new ArrayList<>(states.getLast());
                        version.set(target, expected.get(target));
                        states.add(version);
                    }
                    check(!bridge.revoked && journal.delivered.size() == states.size() - 1, "连续操作历史不符");
                    a.verify(drawing);
                    b.verify(drawing);
                    observe(drawing, figures, expected);
                }
            }
        }
        check(states.size() == 49 && states.getFirst().equals(states.getLast()), "连续操作未回到初始外观");
        for (int i = states.size() - 2; i >= 0; i--) {
            journal.history.undo();
            observe(drawing, figures, states.get(i));
        }
        check(!journal.history.canUndo(), "额外的早期命令");
        for (int i = 1; i < states.size(); i++) {
            journal.history.redo();
            observe(drawing, figures, states.get(i));
        }
        check(!journal.history.canRedo(), "未恢复到最后一笔");
        return states.size() - 1;
    }

    /** 每路五次事件，共 252 种合并顺序，排除完全串行的两种。交换对象身份并检查四种操作组合。 */
    private static int schedules() {
        int count = 0;
        for (int mask = 1; mask < 1024; mask++) {
            if (Integer.bitCount(mask) != 5 || mask == 31 || mask == 992) continue;
            StringBuilder order = new StringBuilder();
            for (int i = 0; i < 10; i++) order.append((mask & (1 << i)) == 0 ? 'a' : 'b');
            for (int mode = 0; mode < MODE.length; mode++)
                for (boolean reverse : List.of(false, true))
                    for (boolean supplement : List.of(false, true))
                        trial(mode, order.toString(), reverse, false, supplement);
            count++;
        }
        check(count == 250, "未覆盖全部时序");
        return count;
    }

    /** 样本另行重建，包含从按下到松开的实际手势与一次中途卸载。 */
    private static String run() {
        var examples = new ArrayList<String>();
        var supplemented = new ArrayList<String>();
        for (int mode = 0; mode < MODE.length; mode++)
            for (boolean reverse : List.of(false, true))
                for (String order : List.of("abababaabb", "abababbbaa")) {
                    examples.add(trial(mode, order, reverse, true, false));
                    supplemented.add(trial(mode, order, reverse, true, true));
                }
        // 第二路已移动三次但没有松开。第一路先完成，两套工具随后卸载。
        String abandoned = trial(3, "ababababa", false, true, false);
        String noRelease = trial(0, "ababababa", false, true, true);
        var guards = List.of(conflict("takeover"), conflict("lost_observer"), conflict("external"),
                conflict("lost_observer_move"), conflict("lost_receiver"), conflict("lost_completion"));
        var stops = new ArrayList<String>();
        for (boolean reverse : List.of(false, true))
            for (boolean resize : List.of(false, true))
                for (String kind : List.of("finish", "takeover", "changed", "unwired", "no_motion", "disabled"))
                    stops.add(stop(resize, reverse, kind));
        int orders = schedules();
        return "{\"headless\":true,\"java\":" + Runtime.version().feature()
                + ",\"series\":" + List.of(series(false), series(true))
                + ",\"orders\":" + orders + ",\"checked\":" + (orders * MODE.length * 2)
                + ",\"supplementedChecked\":" + (orders * MODE.length * 2)
                + ",\"examples\":" + examples + ",\"supplemented\":" + supplemented + ",\"guards\":" + guards
                + ",\"safeStop\":" + stops + ",\"abandoned\":" + abandoned + ",\"noRelease\":" + noRelease + "}";
    }

    /** 在加载原生工具之前要求无头模式，禁用用户参数。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "需要无参数无头 JVM");
        SwingUtilities.invokeAndWait(() -> System.out.println(run()));
    }
}
