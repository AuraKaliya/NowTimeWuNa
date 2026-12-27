import java.awt.Component;
import java.awt.Container;
import java.awt.Point;
import java.util.ArrayDeque;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Vector;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JViewport;
import javax.swing.SwingUtilities;
import javax.swing.event.TableModelEvent;
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.JTableHeader;
import javax.swing.table.TableColumn;
import javax.swing.table.TableColumnModel;

/** 给无头 ForestScope 补充列标识的只读否决条件。不能由此授权写入或证明应用里没有其它根。 */
final class PreflightIdentifiers {
    private static final int LIMIT = 4096;
    private final IdentityHashMap<Object, Boolean> metadata = new IdentityHashMap<>();
    private final ArrayDeque<Object> pending = new ArrayDeque<>();
    private int remaining = LIMIT;
    private Object target;
    private final Range range;

    private PreflightIdentifiers(Range range) { this.range = range; }

    /** 自建实验的授权持有者。根登记簿由同一 EDT 维护，列名读取链由夹具按已知模型身份担保。 */
    static final class Range {
        private final List<JPanel> registry;
        private final IdentityHashMap<DefaultTableModel, Boolean> readable = new IdentityHashMap<>();
        private boolean complete;
        private ForestScope.Access access;
        private long generation;
        private boolean claimed;

        Range(List<JPanel> registry, List<DefaultTableModel> trusted, boolean complete, ForestScope.Access access) {
            this.registry = registry;
            require(trusted.size() <= LIMIT, "metadata_limit");
            for (var model : trusted) {
                require(exact(model, DefaultTableModel.class), "untrusted_metadata");
                readable.put(model, true);
            }
            update(complete, access);
        }

        /** 撤回、重新授予、范围中断和已知根变更均递增，旧票不可复活。 */
        void update(boolean complete, ForestScope.Access access) {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            generation = Math.incrementExact(generation);
            this.complete = complete;
            this.access = access;
        }

        /** 发布时重新取得当前根全集，不使用准备时的副本代替现场。 */
        private List<JPanel> current() {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            require(access == ForestScope.Access.READ_NAMES, "name_read_not_granted");
            require(complete && !registry.isEmpty() && registry.size() <= LIMIT, "incomplete_scope");
            return List.copyOf(registry);
        }
    }

    /** 只订阅待决期，不靠读取列名确认结构。即使恢复原列名，曾改变的事实仍保留。 */
    private static final class Structure implements TableModelListener {
        private boolean invalid;

        @Override public void tableChanged(TableModelEvent e) {
            if (e == null || e.getFirstRow() == TableModelEvent.HEADER_ROW) invalid = true;
        }
    }

    /** 一个待发布请求只使用一份根清单。调用者不能把较少的根交给检查器、把较多的根交给执行器。 */
    static final class Pending implements AutoCloseable {
        private final List<JPanel> roots;
        private final Range range;
        private final long generation;
        private final ForestScope.Request request;
        private final ForestScope.Batch batch;
        private final Structure structure = new Structure();
        private boolean spent;
        private boolean released;

        /** 仅用于边界完整、模型列名已知纯文本并授权读取的自建实验。 */
        Pending(Range range, ForestScope.Request request, ForestScope.Cost cost) {
            this.range = range;
            this.roots = range.current();
            require(!range.claimed, "spent_range");
            range.claimed = true;
            this.generation = range.generation;
            this.request = request;
            check(range, roots, request);
            var scope = new ForestScope();
            for (var root : roots) scope.grant(root, range.access);
            batch = scope.new Batch(List.of(request), ForestScope.Plan.FULL, cost);
            for (var model : range.readable.keySet()) model.addTableModelListener(structure);
        }

        /** 移除操作可能调用排在前面的监听的 equals。只越过普通 JTable，未知时保留待清理。 */
        private void release() {
            if (released) return;
            for (var model : range.readable.keySet()) {
                int count = 0;
                boolean safe = true;
                for (var observer : model.getTableModelListeners()) {
                    if (observer == structure) {
                        require(safe, "cleanup_pending");
                        count++;
                    } else if (!exact(observer, JTable.class)) safe = false;
                }
                if (count != 1) structure.invalid = true;
                for (int i = 0; i < count; i++) model.removeTableModelListener(structure);
            }
            released = true;
        }

        /** 每次最终发布都重新检查全部标识关系，不沿用准备阶段的允许结论。 */
        String publish() {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            if (spent) return "spent";
            spent = true;
            try {
                var now = range.current();
                require(generation == range.generation && roots.size() == now.size(), "scope_changed");
                for (int i = 0; i < roots.size(); i++)
                    require(roots.get(i) == now.get(i), "scope_changed");
                release();
                require(!structure.invalid, "metadata_changed");
                check(range, now, request);
                return batch.publish();
            } finally {
                close();
            }
        }

        /** 只清理自己的监听。若清理受阻，保留请求供随后只重试清理。 */
        @Override public void close() {
            require(SwingUtilities.isEventDispatchThread(), "thread");
            spent = true;
            try { release(); } finally { batch.close(); }
            require(batch.finishCleanup(), "cleanup_pending");
        }
    }

    /** 只允许已知完整的合成根。观察时机不连续或未能提供范围时，不能以空清单放行。 */
    private static void check(Range range, List<JPanel> roots, ForestScope.Request request) {
        var scan = new PreflightIdentifiers(range);
        for (JPanel root : roots) {
            require(exact(root, JPanel.class) && root.getParent() == null, "unknown_root");
            scan.walk(root, root == request.root() ? request.point() : null);
        }
        require(scan.target != null, "no_target");
        scan.verify();
    }

    /** 检查必须先于对未知对象的虚调用。 */
    private static boolean exact(Object value, Class<?> type) {
        return value != null && value.getClass() == type;
    }

    private static void require(boolean allowed, String reason) {
        if (!allowed) throw new ForestScope.Denied(reason);
    }

    /** 枚举给定根内的表格和独立表头。原命中和授权仍由 ForestScope 复核。 */
    private void walk(Component root, Point hit) {
        record Node(Component component, Point local) {}
        var nodes = new ArrayDeque<Node>();
        nodes.add(new Node(root, hit));
        while (!nodes.isEmpty()) {
            var node = nodes.removeFirst();
            var item = node.component();
            var point = node.local();
            require(--remaining >= 0, "metadata_limit");
            if (exact(item, JTable.class)) {
                var table = (JTable) item;
                require(exact(table.getModel(), DefaultTableModel.class)
                        && range.readable.containsKey(table.getModel()), "untrusted_metadata");
                columns(table.getColumnModel());
                var header = table.getTableHeader();
                if (header != null) {
                    require(exact(header, JTableHeader.class), "unknown_header");
                    require(header.getDraggedColumn() == null && header.getResizingColumn() == null,
                            "header_in_use");
                    if (header.getColumnModel() != table.getColumnModel()) columns(header.getColumnModel());
                }
                if (point != null) locate(table, point);
            } else if (exact(item, JPanel.class) || exact(item, JViewport.class)) {
                var container = (Container) item;
                require(container.getComponentCount() <= remaining - nodes.size(), "metadata_limit");
                for (var child : container.getComponents()) {
                    require(exact(child, JPanel.class) || exact(child, JViewport.class) ||
                            exact(child, JTable.class) || exact(child, javax.swing.JLabel.class), "unknown_child");
                    Point local = null;
                    if (point != null && child.isVisible() && child.getBounds().contains(point)) {
                        local = new Point(point.x - child.getX(), point.y - child.getY());
                    }
                    nodes.addLast(new Node(child, local));
                }
            } else {
                require(exact(item, javax.swing.JLabel.class) && ((Container) item).getComponentCount() == 0,
                        "unknown_container");
            }
        }
    }

    /** 只读标准模型，行排序或重叠时停止。列号及显示列映射仍由原流程确定。 */
    private void locate(JTable table, Point point) {
        require(target == null && table.getRowSorter() == null
                && exact(table.getModel(), DefaultTableModel.class), "unresolved_target");
        var rows = ((DefaultTableModel) table.getModel()).getDataVector();
        require(exact(rows, Vector.class), "unknown_rows");
        int index = table.rowAtPoint(point);
        require(index >= 0 && index < rows.size(), "no_target");
        target = rows.elementAt(index);
        require(exact(target, Vector.class), "unknown_row");
    }

    /** 标题、程序查找键可独立存在。不能用标题正常代替查找键无别名。 */
    private void columns(TableColumnModel model) {
        require(exact(model, DefaultTableColumnModel.class), "unknown_columns");
        for (int i = 0; i < model.getColumnCount(); i++) {
            require(--remaining >= 0, "metadata_limit");
            var column = model.getColumn(i);
            require(exact(column, TableColumn.class), "unknown_column");
            offer(column.getIdentifier());
            offer(column.getHeaderValue());
        }
    }

    /** 仅按对象身份去重，禁止对标识执行 equals、hashCode、toString。 */
    private void offer(Object value) {
        require(--remaining >= 0, "metadata_limit");
        if (value == null || exact(value, String.class) || exact(value, Integer.class)) return;
        require(exact(value, Vector.class) || exact(value, Object[].class), "opaque_identifier");
        if (metadata.put(value, Boolean.TRUE) == null) pending.addLast(value);
    }

    /** 按预算展开标准的嵌套容器，遇循环只检查一次。外层数组和行向量都能形成别名。 */
    private void verify() {
        while (!pending.isEmpty()) {
            var item = pending.removeFirst();
            require(item != target, "identifier_alias");
            if (item instanceof Vector<?> vector) {
                require(vector.size() <= remaining, "metadata_limit");
                for (int i = 0; i < vector.size(); i++) offer(vector.elementAt(i));
            } else {
                var array = (Object[]) item;
                require(array.length <= remaining, "metadata_limit");
                for (Object entry : array) offer(entry);
            }
        }
    }
}
