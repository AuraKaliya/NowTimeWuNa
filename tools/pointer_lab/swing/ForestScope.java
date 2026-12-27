import java.awt.Component;
import java.awt.Container;
import java.awt.Point;
import java.awt.Rectangle;
import java.util.ArrayList;
import java.util.BitSet;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Vector;
import javax.swing.CellRendererPane;
import javax.swing.JLabel;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JTextField;
import javax.swing.JViewport;
import javax.swing.RepaintManager;
import javax.swing.SwingUtilities;
import javax.swing.event.TableModelEvent;
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.TableColumn;

/** 专用无头实验的根授权范围，不枚举进程窗口，不接收预设模型清单。 */
final class ForestScope {
    /** 公开读列名也可能调用任意 toString，仅已知纯文本的自建实验使用第二档。 */
    enum Access { STRUCTURE, READ_NAMES }
    enum Plan { FULL, TARGET }
    private record Root(JPanel panel, Access access) {}
    private final List<Root> roots = new ArrayList<>();
    private long withdrawals;
    private final IdentityHashMap<Watch, Boolean> listeners = new IdentityHashMap<>();

    /** 一个请求是根、相对点和提交值。对坐标取副本，防止准备期被改写。 */
    record Request(JPanel root, Point point, String value) {
        Request {
            point = new Point(point);
        }
        @Override public Point point() { return new Point(point); }
    }

    /** 原生调用与检查器读取分别计量。独立验收的全量读取不计入发布路径。 */
    static final class Cost {
        int scans, tables, models, rows, titles, copiedSlots, reads, viewReads, writes, collisions;
        String json() {
            return "{\"scans\":" + scans + ",\"tables\":" + tables + ",\"models\":" + models
                    + ",\"rows\":" + rows + ",\"titles\":" + titles + ",\"copiedSlots\":" + copiedSlots
                    + ",\"reads\":" + reads
                    + ",\"viewReads\":" + viewReads + ",\"writes\":" + writes + ",\"collisions\":" + collisions + "}";
        }
    }

    static final class Denied extends RuntimeException {
        private static final long serialVersionUID = 1L;
        Denied(String problem) { super(problem); }
    }

    private static void require(boolean ok, String problem) {
        if (!ok) throw new Denied(problem);
    }

    /** 拒绝代理和未知类在核验过程中接收虚调用。 */
    private static boolean exact(Object value, Class<?> type) {
        return value != null && value.getClass() == type;
    }

    /** 只接受这次试验明确提供的自身根。 */
    void grant(JPanel panel, Access access) {
        require(SwingUtilities.isEventDispatchThread() && exact(panel, JPanel.class)
                && access != null && roots.stream().noneMatch(r -> r.panel == panel), "grant");
        roots.add(new Root(panel, access));
    }

    /** 撤回后即使重新给回，既有请求也不能沿用。 */
    void revoke(JPanel panel) {
        require(SwingUtilities.isEventDispatchThread() && roots.removeIf(r -> r.panel == panel), "revoke");
        withdrawals++;
    }

    /** 只记录受影响模型的行身份，完整模式另保留全量值作为成本对照。 */
    private static final class Model {
        final DefaultTableModel data;
        final Vector<?> outer;
        final int width;
        final List<View> views = new ArrayList<>();
        String[][] full;
        Model(DefaultTableModel data, int width) {
            this.data = data;
            this.width = width;
            outer = data.getDataVector();
            require(exact(outer, Vector.class) && !outer.isEmpty() && width > 0, "outer_type");
        }

        Vector<?> row(int i, Cost cost) {
            cost.rows++;
            Object entry = outer.elementAt(i);
            require(exact(entry, Vector.class) && ((Vector<?>) entry).size() == width, "row_shape");
            return (Vector<?>) entry;
        }
    }

    private record View(JTable table, Point origin, Model model, TableColumn[] columns) {}
    private record Cell(View view, int row, int column, int displayColumn, Vector<?> vector,
                        String old, String next) {
        /** 覆盖、换行换列、相同文字重新赋值都必须重新确认。 */
        boolean same(Cell previous) {
            return view.table == previous.view.table && view.model.data == previous.view.model.data
                    && view.model.outer == previous.view.model.outer && vector == previous.vector
                    && row == previous.row && column == previous.column && displayColumn == previous.displayColumn
                    && view.columns[displayColumn] == previous.view.columns[displayColumn]
                    && view.origin.equals(previous.view.origin) && old == previous.old;
        }
    }

    /** 单次不可复用的组件树观察。行对象用身份比较，字符串不按内容合并。 */
    private final class Scan {
        final List<Root> roots;
        final List<Request> requests;
        final List<Cell> cells = new ArrayList<>();
        final IdentityHashMap<JTable, View> views = new IdentityHashMap<>();
        final IdentityHashMap<DefaultTableModel, Model> index = new IdentityHashMap<>();
        final List<Model> models = new ArrayList<>();
        final IdentityHashMap<Object, Cell> targets = new IdentityHashMap<>();
        final IdentityHashMap<Model, Boolean> affected = new IdentityHashMap<>();
        final IdentityHashMap<String, Boolean> originals = new IdentityHashMap<>();
        final BitSet titleIndices = new BitSet();
        final Cost cost;
        final Plan plan;
        final Component[] hits;

        Scan(List<Root> roots, List<Request> requests, Plan plan, Cost cost) {
            this.roots = roots;
            this.requests = requests;
            this.plan = plan;
            this.cost = cost;
            cost.scans++;
            hits = new Component[requests.size()];
            for (Root r : roots) {
                var p = r.panel;
                require(p.getParent() == null && !p.isDisplayable(), "root");
                walk(r, p, new Point(), p.isVisible() ? new Rectangle(0, 0, p.getWidth(), p.getHeight()) : new Rectangle());
            }
            for (int i = 0; i < requests.size(); i++) locate(i);
            for (Model model : models) {
                if (affected.containsKey(model)) observers(model);
                rows(model);
            }
            for (Root root : roots) require(root.access == Access.READ_NAMES, "name_read_not_granted");
            titles();
        }

        /** 按前后顺序命中一个视图。即使界面不可见也发现其中的所有同根表格。 */
        void walk(Root root, Component c, Point origin, Rectangle clip) {
            if (exact(c, JTable.class)) inspect((JTable) c, origin);
            else if (exact(c, JLabel.class)) require(((JLabel) c).getComponentCount() == 0, "nested_label");
            else {
                require(exact(c, JPanel.class) || exact(c, JViewport.class), "container_type");
                for (var child : ((Container) c).getComponents()) {
                    require(exact(child, JPanel.class) || exact(child, JViewport.class) || exact(child, JTable.class)
                            || exact(child, JLabel.class), "unknown_child");
                    var rect = child.getBounds();
                    rect.translate(origin.x, origin.y);
                    walk(root, child, rect.getLocation(), child.isVisible() ? clip.intersection(rect) : new Rectangle());
                }
            }
            for (int i = 0; i < requests.size(); i++) {
                Request q = requests.get(i);
                if (hits[i] == null && q.root == root.panel && clip.contains(q.point)) hits[i] = c;
            }
        }

        /** 先核对单元 UPDATE 的同步调用路径，再允许行列命中。 */
        void inspect(JTable table, Point origin) {
            cost.tables++;
            require(!table.isDisplayable() && exact(table.getModel(), DefaultTableModel.class)
                    && exact(table.getColumnModel(), DefaultTableColumnModel.class)
                    && table.getRowSorter() == null && exact(RepaintManager.currentManager(table), RepaintManager.class),
                    "view_route");
            for (var child : table.getComponents()) {
                require(exact(child, CellRendererPane.class) || (child == table.getEditorComponent()
                        && exact(child, JTextField.class)), "editor_type");
                require(((Container) child).getComponentCount() == 0, "nested_child");
            }
            var data = (DefaultTableModel) table.getModel();
            var model = index.get(data);
            if (model == null) {
                model = new Model(data, table.getColumnCount());
                index.put(data, model);
                models.add(model);
                cost.models++;
            }
            require(model.width == table.getColumnCount(), "column_count");
            var columns = new TableColumn[model.width];
            var used = new BitSet();
            for (int i = 0; i < model.width; i++) {
                var column = table.getColumnModel().getColumn(i);
                require(exact(column, TableColumn.class), "column_type");
                int j = column.getModelIndex();
                require(j >= 0 && j < model.width && !used.get(j)
                        && exact(column.getHeaderValue(), String.class), "column_mapping");
                used.set(j);
                columns[i] = column;
            }
            var v = new View(table, origin, model, columns);
            model.views.add(v);
            views.put(table, v);
        }

        /** 两个请求指向相同可变行时整组拒绝，不把展示顺序当作身份。 */
        void locate(int i) {
            var q = requests.get(i);
            var v = views.get(hits[i]);
            require(v != null && v.table.isEnabled(), "not_cell");
            Point p = q.point();
            p.translate(-v.origin.x, -v.origin.y);
            int row = v.table.rowAtPoint(p), display = v.table.columnAtPoint(p);
            require(row >= 0 && display >= 0 && v.table.getCellRect(row, display, false).contains(p), "not_cell");
            int column = v.table.convertColumnIndexToModel(display);
            var data = v.model.row(row, cost);
            Object old = data.elementAt(column);
            cost.reads++;
            require(exact(old, String.class) && q.value != null && !q.value.equals(old), "target_type");
            var cell = new Cell(v, row, column, display, data, (String) old, q.value);
            require(targets.put(data, cell) == null, "overlapping_requests");
            cells.add(cell);
            affected.put(v.model, true);
            originals.put(cell.old, true);
            titleIndices.set(column);
        }

        /** 原生监听不得指向未发现的视图，目标模型的在编编辑器优先。 */
        void observers(Model model) {
            var registered = new IdentityHashMap<JTable, Boolean>();
            for (var l : model.data.getTableModelListeners()) {
                if (l instanceof Watch w && w.model == model.data && listeners.containsKey(w)) continue;
                require(exact(l, JTable.class), "unknown_listener");
                var t = (JTable) l;
                View v = views.get(t);
                require(v != null && v.model == model && registered.put(t, true) == null, "outside_view");
                require(!t.isEditing() && t.getCellEditor() == null && t.getEditorComponent() == null, "editing");
            }
            require(registered.size() == model.views.size(), "missing_view");
        }

        /** 两种方法均检查所有行及其槽位。按需方式复用一行缓冲区，禁止可变嵌套对象逃过身份检查。 */
        void rows(Model model) {
            if (plan == Plan.FULL) model.full = new String[model.outer.size()][model.width];
            String[] scratch = plan == Plan.TARGET ? new String[model.width] : null;
            for (int i = 0; i < model.outer.size(); i++) {
                Vector<?> row = model.row(i, cost);
                var ref = targets.get(row);
                if (ref != null && (ref.view.model != model || ref.row != i)) {
                    cost.collisions++;
                    throw new Denied("shared_row");
                }
                try {
                    row.copyInto(plan == Plan.FULL ? model.full[i] : scratch);
                    cost.copiedSlots += model.width;
                } catch (ArrayStoreException unknown) {
                    throw new Denied("mutable_value");
                }
            }
        }

        /** 只查询目标列号的模型标题。另一模型的显示标题可以完全不同。 */
        void titles() {
            for (Model m : models) {
                for (int col = titleIndices.nextSetBit(0); col >= 0; col = titleIndices.nextSetBit(col + 1)) {
                    cost.titles++;
                    String name = m.data.getColumnName(col);
                    if (originals.containsKey(name)) {
                        cost.collisions++;
                        throw new Denied("column_identifier");
                    }
                }
            }
        }

        /** 已有视图或其模型不再可见时停止。新增独立的根仍需经过完整的二次发现。 */
        void confirm(Scan first) {
            for (var old : first.views.values()) {
                var next = views.get(old.table);
                require(next != null && next.model.data == old.model.data, "lost_model");
            }
            for (int i = 0; i < cells.size(); i++) require(cells.get(i).same(first.cells.get(i)), "stale");
        }

        /** 每次写入之前核对目标行指针，发现已被改动不再进入对应原生函数。 */
        boolean unchanged(Cell c) {
            cost.reads++;
            return c.view.model.data.getDataVector() == c.view.model.outer
                    && c.view.model.row(c.row, cost) == c.vector && c.vector.elementAt(c.column) == c.old;
        }

        /** 从模型和所有观察该模型的真实视图回读目标值。 */
        boolean verify(Model m, int row, int col, Object expected) {
            cost.reads++;
            if (m.data.getValueAt(row, col) != expected) return false;
            for (View v : m.views) {
                cost.viewReads++;
                int display = v.table.convertColumnIndexToView(col);
                if (display < 0 || v.table.getValueAt(row, display) != expected) return false;
            }
            return true;
        }

        /** 全量对照与按需核验分开统计。写入阶段不在两次调用之间让出 EDT。 */
        String apply() {
            for (Cell c : cells) require(unchanged(c), "stale");
            for (Cell c : cells) {
                if (!unchanged(c)) return "uncertain";
                cost.writes++;
                c.view.model.data.setValueAt(c.next, c.row, c.column);
                if (plan == Plan.FULL) c.view.model.full[c.row][c.column] = c.next;
            }
            if (plan == Plan.FULL) {
                for (Model m : models) for (int i = 0; i < m.full.length; i++)
                    for (int j = 0; j < m.width; j++)
                        if (!verify(m, i, j, m.full[i][j])) return "uncertain";
            } else {
                for (Cell c : cells) if (!verify(c.view.model, c.row, c.column, c.next)) return "uncertain";
            }
            return "verified";
        }
    }

    /** 仅在请求待决期间监听原生事件。目标值变后又还原时，单看快照会漏过用户接管。 */
    private static final class Watch implements TableModelListener {
        final DefaultTableModel model;
        final List<Cell> cells = new ArrayList<>();
        boolean touched, retired;

        Watch(DefaultTableModel model) { this.model = model; }

        @Override public void tableChanged(TableModelEvent e) {
            if (retired) return;
            if (e == null || e.getSource() != model || e.getType() != TableModelEvent.UPDATE
                    || e.getFirstRow() == TableModelEvent.HEADER_ROW) {
                touched = true;
                return;
            }
            for (Cell c : cells) if (e.getFirstRow() <= c.row && c.row <= e.getLastRow()
                    && (e.getColumn() == TableModelEvent.ALL_COLUMNS || e.getColumn() == c.column))
                touched = true;
        }
    }

    /** 监听只跨越两次发现之间的间隔。发布、放弃或失效均由请求方归还。 */
    final class Batch implements AutoCloseable {
        final List<Watch> watching = new ArrayList<>();
        final List<Watch> pending = new ArrayList<>();
        final Scan first;
        final long issued;
        final Cost cost;
        boolean spent;

        Batch(List<Request> requests, Plan plan, Cost cost) {
            require(SwingUtilities.isEventDispatchThread() && !requests.isEmpty(), "invalid_batch");
            this.cost = cost;
            issued = withdrawals;
            first = new Scan(List.copyOf(roots), List.copyOf(requests), plan, cost);
            require(issued == withdrawals, "scope_changed");
            for (Model m : first.models) if (first.affected.containsKey(m)) {
                var watch = new Watch(m.data);
                for (var c : first.cells) if (c.view.model == m) watch.cells.add(c);
                watching.add(watch);
                listeners.put(watch, true);
                m.data.addTableModelListener(watch);
            }
        }

        /** 原生移除会调用已注册监听的 equals。发现未知类型时保留已停用的监听，等宿主自行移除未知方。 */
        private int removeIfSafe(Watch watch) {
            int copies = 0;
            boolean unknown = false;
            for (var l : watch.model.getTableModelListeners()) {
                if (l == watch) copies++;
                else if (!(l instanceof Watch || exact(l, JTable.class))) unknown = true;
            }
            if (copies > 0 && unknown) return -1;
            for (int i = 0; i < copies; i++) watch.model.removeTableModelListener(watch);
            return copies;
        }

        /** 只卸下本次安装的监听，不动原端监听。同一监听丢失或重复都判为不可靠。 */
        private String detach() {
            boolean consistent = true, touched = false;
            for (var watch : watching) {
                watch.retired = true;
                watch.cells.clear();
                int n = removeIfSafe(watch);
                if (n < 0) pending.add(watch);
                consistent &= listeners.remove(watch) != null && n == 1;
                touched |= watch.touched;
            }
            watching.clear();
            if (!pending.isEmpty()) return "cleanup_pending";
            return !consistent ? "listener_lost" : touched ? "target_touched" : null;
        }

        /** 只重试资源清理，不重发写入。返回 false 时必须保留待清理状态。 */
        boolean finishCleanup() {
            require(spent && SwingUtilities.isEventDispatchThread(), "cleanup");
            pending.removeIf(w -> removeIfSafe(w) >= 0);
            return pending.isEmpty();
        }

        /** 允许发布前取消，重复关闭无效。 */
        @Override public void close() {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            if (!spent) {
                spent = true;
                detach();
            }
        }

        /** 返回已进入写入但未完成后验的结果时，调用者不得把该批次重发。 */
        String publish() {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            if (spent) return "spent";
            spent = true;
            int priorWrites = cost.writes;
            try {
                String problem = detach();
                if (problem != null) return problem;
                require(issued == withdrawals, "scope_changed");
                var now = new Scan(List.copyOf(roots), first.requests, first.plan, cost);
                require(issued == withdrawals && now.roots.size() == roots.size(), "scope_changed");
                now.confirm(first);
                return now.apply();
            } catch (Denied why) {
                return priorWrites == cost.writes ? why.getMessage() : "uncertain";
            } catch (RuntimeException error) {
                if (priorWrites != cost.writes) return "uncertain";
                throw error;
            }
        }
    }
}
