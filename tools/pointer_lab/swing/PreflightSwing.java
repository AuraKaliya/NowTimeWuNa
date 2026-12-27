import java.awt.GraphicsEnvironment;
import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Vector;
import javax.swing.DefaultListModel;
import javax.swing.JTable;
import javax.swing.JTextField;
import javax.swing.RepaintManager;
import javax.swing.SwingUtilities;
import javax.swing.event.ListDataEvent;
import javax.swing.event.ListDataListener;
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.TableColumn;

/** 只使用 JDK 25 无头 Swing 公开接口。检查时不挂接、移除或试调用外来监听。 */
public final class PreflightSwing {
    /** 本探针不依赖 JVM 断言开关。 */
    private static void check(boolean ok, String where) {
        if (!ok) throw new IllegalStateException(where);
    }

    /** 写前拒绝和已经进入原生写入的故障分开。 */
    private static final class Denied extends RuntimeException {
        private static final long serialVersionUID = 1L;
        Denied(String reason) { super(reason); }
    }

    /** 没有写入之前由约束中止。 */
    private static void require(boolean ok, String reason) {
        if (!ok) throw new Denied(reason);
    }

    /** 精确类型先于虚调用。支持不可变文本单元，不调用未知的 equals、toString 或代理。 */
    private static boolean exact(Object value, Class<?> type) {
        return value != null && value.getClass() == type;
    }

    /** 读取公开可见的行实例及不可变单元。不要把内容相同的行当成相同对象。 */
    private record Snapshot(Object outer, Object[] rows, String[][] cells, JTable table,
                            Object columns, Object[] column, int[] indices) {
        static Snapshot read(DefaultTableModel model) {
            require(SwingUtilities.isEventDispatchThread(), "not_edt");
            require(exact(model, DefaultTableModel.class), "model_type");
            var listeners = model.getTableModelListeners();
            JTable table = null;
            for (var listener : listeners) {
                require(exact(listener, JTable.class), "unknown_listener");
                require(table == null, "multiple_views");
                table = (JTable) listener;
            }

            Vector<?> outer = model.getDataVector();
            require(exact(outer, Vector.class) && !outer.isEmpty(), "data_type");
            Object[] rows = outer.toArray();
            var seen = new IdentityHashMap<Object, Boolean>();
            String[][] values = new String[rows.length][];
            for (int i = 0; i < rows.length; i++) {
                require(exact(rows[i], Vector.class), "row_type");
                require(seen.put(rows[i], true) == null, "shared_row");
                Vector<?> row = (Vector<?>) rows[i];
                require(!row.isEmpty() && (i == 0 || row.size() == values[0].length), "row_shape");
                values[i] = new String[row.size()];
                for (int j = 0; j < row.size(); j++) {
                    Object item = row.elementAt(j);
                    require(exact(item, String.class), "value_type");
                    values[i][j] = (String) item;
                }
            }
            if (table == null) return new Snapshot(outer, rows, values, null, null, new Object[0], new int[0]);

            // 只允许独立无窗口标准表的单元 UPDATE 路径，不递归猜测任意组件、排序器或重绘器。
            require(table.getModel() == model && table.getParent() == null && !table.isDisplayable(), "foreign_view");
            require(!table.isEditing() && table.getCellEditor() == null && table.getEditorComponent() == null,
                    "editing");
            require(table.getRowSorter() == null, "sorter");
            require(exact(RepaintManager.currentManager(table), RepaintManager.class), "repaint_manager");
            var columns = table.getColumnModel();
            require(exact(columns, DefaultTableColumnModel.class), "column_model");
            require(columns.getColumnCount() == values[0].length, "column_count");
            TableColumn[] list = new TableColumn[columns.getColumnCount()];
            int[] indices = new int[list.length];
            boolean[] used = new boolean[list.length];
            for (int i = 0; i < list.length; i++) {
                var col = columns.getColumn(i);
                require(exact(col, TableColumn.class), "column_type");
                int index = col.getModelIndex();
                require(index >= 0 && index < used.length && !used[index], "column_mapping");
                Object header = col.getHeaderValue();
                require(exact(header, String.class), "header_type");
                // 可见列头与任一单元为同一对象时，无法排除列标识向量借用数据行。
                for (var row : values) require(row[index] != header, "header_identity");
                used[index] = true;
                list[i] = col;
                indices[i] = index;
            }
            return new Snapshot(outer, rows, values, table, columns, list, indices);
        }

        /** 原生组件、模型行和列映射必须仍是原来的实例。 */
        boolean sameLayout(Snapshot next) {
            if (outer != next.outer || table != next.table || columns != next.columns
                    || rows.length != next.rows.length || cells[0].length != next.cells[0].length
                    || !Arrays.equals(indices, next.indices)) return false;
            for (int i = 0; i < rows.length; i++) if (rows[i] != next.rows[i]) return false;
            for (int i = 0; i < column.length; i++) if (column[i] != next.column[i]) return false;
            return true;
        }
    }

    /** 按模型坐标定位一个不可变文本单元。只保留草稿与当前引用，不把引用当作历史版本号。 */
    private static final class Draft {
        final DefaultTableModel model;
        final Snapshot base;
        final int row, col;
        boolean spent, attempted;

        Draft(DefaultTableModel model, int row, int col) {
            this.model = model;
            base = Snapshot.read(model);
            require(row >= 0 && row < base.rows.length && col >= 0 && col < base.cells[0].length, "coordinate");
            this.row = row;
            this.col = col;
        }

        /** 在同一 EDT 回合重扫同步通路。只允许一次写入，写后核对全部单元的身份。 */
        String publish(String next) {
            if (spent) return "spent";
            spent = true;
            try {
                Snapshot before = Snapshot.read(model);
                require(base.sameLayout(before), "layout_changed");
                require(base.cells[row][col] == before.cells[row][col], "target_changed");
                require(next != null && !next.equals(before.cells[row][col]), "unchanged");
                attempted = true;
                model.setValueAt(next, row, col);
                Snapshot after = Snapshot.read(model);
                if (!before.sameLayout(after)) return "uncertain";
                for (int i = 0; i < after.rows.length; i++) for (int j = 0; j < after.cells[i].length; j++) {
                    String expected = i == row && j == col ? next : before.cells[i][j];
                    if (after.cells[i][j] != expected) return "uncertain";
                }
                return "rows_verified";
            } catch (Denied reason) {
                return attempted ? "uncertain" : reason.getMessage();
            } catch (RuntimeException error) {
                if (attempted) return "uncertain";
                throw error;
            }
        }
    }

    /** 无观察者的标准列表。只读精确类型与公开监听，原条目被替换后拒绝。 */
    private static String listWrite(DefaultListModel<String> model, int index, String observed, String next) {
        require(SwingUtilities.isEventDispatchThread() && exact(model, DefaultListModel.class), "list_type");
        if (model.getListDataListeners().length != 0) return "list_listener";
        String[] before = new String[model.size()];
        for (int i = 0; i < before.length; i++) {
            Object value = model.get(i);
            if (!exact(value, String.class)) return "list_value";
            before[i] = (String) value;
        }
        if (index < 0 || index >= before.length || before[index] != observed) return "target_changed";
        if (next == null || next.equals(observed)) return "unchanged";
        model.set(index, next);
        before[index] = next;
        if (model.size() != before.length) return "uncertain";
        for (int i = 0; i < before.length; i++) if (model.get(i) != before[i]) return "uncertain";
        return "items_verified";
    }

    /** 所有数据是自建的固定 ASCII 文本。给输出中的值做 JSON 转义。 */
    private static String quote(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    /** 脱离控件的原生列表对照。 */
    private static String listTrial() {
        var m = new DefaultListModel<String>();
        m.addAll(List.of("A", "B", "C"));
        String target = m.get(1);
        m.set(0, "A1");
        String result = listWrite(m, 1, target, "B1");
        check(result.equals("items_verified") && m.get(0).equals("A1") && m.get(1).equals("B1")
                && m.get(2).equals("C"), "列表误写");
        return "{\"result\":" + quote(result) + ",\"items\":" + List.of(quote(m.get(0)), quote(m.get(1)),
                quote(m.get(2))) + "}";
    }

    /** 每次新建原生模型，可选普通未改的 JTable 作为唯一观察者。 */
    private static final class Host {
        final DefaultTableModel model = new DefaultTableModel(
                new String[][]{{"A", "a0"}, {"B", "b0"}, {"C", "c0"}}, new String[]{"key", "text"});
        final JTable table;
        final List<String> trace = new ArrayList<>();

        Host(boolean observed) {
            table = observed ? new JTable(model) : null;
            if (table != null) table.setSize(360, 140);
            frame("initial");
        }

        /** 核对原用户编辑器真实存在，无顶层窗口或设备输入。 */
        JTextField beginUser(int row, String value) {
            int column = table.convertColumnIndexToView(1);
            check(table.editCellAt(row, column) && table.getEditorComponent() instanceof JTextField, "原生编辑器");
            var field = (JTextField) table.getEditorComponent();
            field.setText(value);
            return field;
        }

        /** 有视图时由原编辑器正常结束，触发原生委托向模型写入。 */
        void user(int row, String value) {
            if (table == null) model.setValueAt(value, row, 1);
            else {
                beginUser(row, value);
                check(table.getCellEditor().stopCellEditing() && !table.isEditing(), "编辑未结束");
            }
            check(model.getValueAt(row, 1).equals(value), "用户编辑未生效");
        }

        /** 只用于已知无代理的原生记录，检查与发布器分开。 */
        void frame(String phase) {
            var rows = new ArrayList<String>();
            for (int i = 0; i < 3; i++) rows.add("[" + quote((String) model.getValueAt(i, 0))
                    + "," + quote((String) model.getValueAt(i, 1)) + "]");
            trace.add("{\"phase\":" + quote(phase) + ",\"rows\":" + rows
                    + ",\"listeners\":" + model.getTableModelListeners().length + ",\"editing\":"
                    + (table != null && table.isEditing()) + "}");
        }
    }

    /** 用户在第二路准备和发布之间已完成一次编辑，发布后继续编辑自己的对象。 */
    private static String success(String mode, int user, int peer) {
        var h = new Host(!mode.equals("bare"));
        if (mode.equals("reordered")) h.table.moveColumn(0, 1);
        var draft = new Draft(h.model, peer, 1);
        h.user(user, "user-1");
        h.frame("user committed");
        String result = draft.publish("peer");
        h.frame("peer committed");
        check(result.equals("rows_verified") && draft.attempted && draft.publish("late").equals("spent"),
                "普通发布 " + result);
        h.user(user, "user-2");
        h.frame("user continued");
        check(h.model.getValueAt(user, 1).equals("user-2") && h.model.getValueAt(peer, 1).equals("peer")
                && h.model.getValueAt(2, 1).equals("c0"), "用户续写或旁观者被改");
        return "{\"mode\":" + quote(mode) + ",\"user\":" + user + ",\"peer\":" + peer
                + ",\"result\":" + quote(result) + ",\"trace\":" + h.trace + "}";
    }

    /** 仅读取原生列宽即可引起同步写入。用它证明只核对顶层监听类型并不够。 */
    private static final class LinkedColumn extends TableColumn {
        private static final long serialVersionUID = 1L;
        private final DefaultTableModel work;
        boolean armed;
        int calls;

        LinkedColumn(DefaultTableModel work) {
            super(1);
            this.work = work;
        }

        @Override public int getWidth() {
            if (armed) {
                armed = false;
                calls++;
                work.setValueAt("linked", 2, 1);
            }
            return super.getWidth();
        }
    }

    /** 带回调的行向量。精确类型拒绝必须先于其任何元素读取。 */
    private static final class LinkedRow extends Vector<Object> {
        private static final long serialVersionUID = 1L;
        int calls;
        LinkedRow() { super(List.of("B", "b0")); }
        @Override public Object elementAt(int index) {
            calls++;
            return super.elementAt(index);
        }
    }

    /** 固定输入的无保护负例和使用相同绑定的写前拒绝。 */
    private static String linked(boolean indirect, boolean guarded) {
        var h = new Host(true);
        var draft = new Draft(h.model, 1, 1);
        h.user(0, "user");
        int[] calls = {0};
        var col = new LinkedColumn(h.model);
        if (indirect) {
            h.table.removeColumn(h.table.getColumnModel().getColumn(1));
            h.table.addColumn(col);
            col.armed = true;
        } else {
            h.model.addTableModelListener(e -> {
                if (e.getFirstRow() == 1) {
                    calls[0]++;
                    h.model.setValueAt("linked", 2, 1);
                }
            });
        }
        h.frame("ready");
        String result = "raw";
        if (guarded) result = draft.publish("peer");
        else h.model.setValueAt("peer", 1, 1);
        h.frame("observed");
        int hits = indirect ? col.calls : calls[0];
        check(hits == (guarded ? 0 : 1) && h.model.getValueAt(0, 1).equals("user")
                && h.model.getValueAt(1, 1).equals(guarded ? "b0" : "peer")
                && h.model.getValueAt(2, 1).equals(guarded ? "c0" : "linked"), "联动反例不符");
        if (guarded) check(!draft.attempted && result.equals(indirect ? "column_type" : "unknown_listener"),
                "错过写前拒绝");
        return "{\"indirect\":" + indirect + ",\"guarded\":" + guarded + ",\"result\":" + quote(result)
                + ",\"callbacks\":" + hits + ",\"trace\":" + h.trace + "}";
    }

    /** 模型代理甚至可能在 getter 中执行任意行为。这里只记录调用次数。 */
    private static final class ForeignModel extends DefaultTableModel {
        private static final long serialVersionUID = 1L;
        int calls;
        @Override public TableModelListener[] getTableModelListeners() {
            calls++;
            return super.getTableModelListeners();
        }
    }

    /** 动态代理、未知模型、未知行等均不允许试调用。 */
    private static String early(String mode) {
        var h = new Host(mode.equals("header_identity"));
        var foreign = new ForeignModel();
        var trap = new LinkedRow();
        int[] calls = {0};
        int initial = foreign.calls;
        DefaultTableModel model = h.model;
        switch (mode) {
            case "proxy" -> model.addTableModelListener((TableModelListener) Proxy.newProxyInstance(
                    PreflightSwing.class.getClassLoader(), new Class<?>[]{TableModelListener.class}, (p, m, a) -> {
                        calls[0]++;
                        return m.getReturnType() == boolean.class ? Boolean.FALSE : null;
                    }));
            case "foreign_model" -> model = foreign;
            case "foreign_row" -> model.getDataVector().setElementAt(trap, 1);
            case "alias" -> model.getDataVector().setElementAt(model.getDataVector().elementAt(1), 2);
            case "hidden" -> model.addTableModelListener(e -> calls[0]++);
            case "header_identity" -> model.setColumnIdentifiers(model.getDataVector().elementAt(1));
            default -> throw new IllegalArgumentException(mode);
        }
        String result;
        try {
            new Draft(model, 1, 1);
            throw new IllegalStateException("漏检 " + mode);
        } catch (Denied denied) {
            result = denied.getMessage();
        }
        check(calls[0] == 0 && foreign.calls == initial && trap.calls == 0, "检查触发了代理");
        return "{\"mode\":" + quote(mode) + ",\"result\":" + quote(result) + ",\"callbacks\":0}";
    }

    /** 暂存期间发生用户接管、视图或模型变化，在再次核对前不写模型。 */
    private static String interrupted(String mode) {
        var h = new Host(true);
        var draft = new Draft(h.model, 1, 1);
        h.user(0, "user");
        JTextField field = null;
        int[] calls = {0};
        switch (mode) {
            case "editing_other", "editing_target" ->
                    field = h.beginUser(mode.equals("editing_other") ? 0 : 1, "unfinished");
            case "reorder_rows" -> h.model.moveRow(1, 1, 2);
            case "reorder_columns" -> h.table.moveColumn(0, 1);
            case "replace_equal_row" -> h.model.getDataVector().setElementAt(new Vector<>(List.of("B", "b0")), 1);
            case "replace_equal_text" -> h.model.setValueAt(new String("b0"), 1, 1);
            case "user_changed_target" -> h.user(1, "user-B");
            case "sorter" -> h.table.setAutoCreateRowSorter(true);
            case "second_view" -> new JTable(h.model);
            case "late" -> h.model.addTableModelListener(e -> calls[0]++);
            default -> throw new IllegalArgumentException(mode);
        }
        h.frame("ready");
        Object target = h.model.getValueAt(1, 1);
        String result = draft.publish("peer");
        h.frame("refused");
        check(!draft.attempted && calls[0] == 0 && draft.publish("stale").equals("spent")
                && h.model.getValueAt(1, 1) == target && h.model.getValueAt(0, 1).equals("user"),
                "暂停后仍写入 " + mode);
        if (field != null) {
            int row = h.table.getEditingRow();
            check(h.table.getEditorComponent() == field && field.getText().equals("unfinished")
                    && h.table.getCellEditor().stopCellEditing() && h.model.getValueAt(row, 1).equals("unfinished"),
                    "用户草稿被丢弃");
            h.frame("user finished");
        }
        return "{\"mode\":" + quote(mode) + ",\"result\":" + quote(result)
                + ",\"attempted\":" + draft.attempted + ",\"trace\":" + h.trace + "}";
    }

    /** 正常的列表被追加一个未知观察者，拒绝后未触发它。 */
    private static String listLate() {
        var m = new DefaultListModel<String>();
        m.addAll(List.of("A", "B", "C"));
        var observed = m.get(1);
        int[] calls = {0};
        m.addListDataListener(new ListDataListener() {
            @Override public void contentsChanged(ListDataEvent e) { calls[0]++; }
            @Override public void intervalAdded(ListDataEvent e) { calls[0]++; }
            @Override public void intervalRemoved(ListDataEvent e) { calls[0]++; }
        });
        String result = listWrite(m, 1, observed, "peer");
        check(result.equals("list_listener") && calls[0] == 0 && m.get(1) == observed, "未知列表监听");
        return "{\"result\":" + quote(result) + ",\"callbacks\":" + calls[0] + "}";
    }

    /** 两个普通表格可引用同一行向量，监听清单只描述当前模型。另测改后恢复同一引用的盲区。 */
    private static String boundary(String mode) {
        boolean header = mode.equals("hidden_header");
        var h = new Host(!header);
        var second = new Host(false);
        if (mode.equals("shared_model"))
            second.model.getDataVector().setElementAt(h.model.getDataVector().elementAt(1), 1);
        if (header) h.model.setColumnIdentifiers(h.model.getDataVector().elementAt(1));
        String oldHeader = h.model.getColumnName(1);
        Object oldTarget = h.model.getValueAt(1, 1);
        var draft = new Draft(h.model, 1, 1);
        if (mode.equals("same_reference")) {
            h.model.setValueAt("temporary", 1, 1);
            h.frame("external write");
            h.model.setValueAt(oldTarget, 1, 1);
        }
        h.frame("ready");
        second.frame("ready");
        String result = draft.publish("peer");
        h.frame("after");
        second.frame("after");
        check(result.equals("rows_verified") && h.model.getValueAt(1, 1).equals("peer"), "公开行没有生效");
        String nextHeader = h.model.getColumnName(1);
        boolean secondChanged = second.model.getValueAt(1, 1).equals("peer");
        check(secondChanged == mode.equals("shared_model") && !oldHeader.equals(nextHeader) == header,
                "未复现隐藏别名边界");
        return "{\"mode\":" + quote(mode) + ",\"result\":" + quote(result)
                + ",\"headerBefore\":" + quote(oldHeader) + ",\"headerAfter\":" + quote(nextHeader)
                + ",\"trace\":" + h.trace + ",\"second\":" + second.trace + "}";
    }

    /** 只在 Swing 事件线程运行。 */
    private static void execute() {
        var positive = new ArrayList<String>();
        for (var mode : List.of("bare", "native", "reordered"))
            for (int side = 0; side < 2; side++) positive.add(success(mode, side, 1-side));
        var linked = new ArrayList<String>();
        for (boolean indirect : List.of(false, true)) for (boolean guarded : List.of(false, true))
            linked.add(linked(indirect, guarded));
        var refused = new ArrayList<String>();
        for (String mode : List.of("proxy", "foreign_model", "foreign_row", "alias", "hidden", "header_identity"))
            refused.add(early(mode));
        var conflicts = new ArrayList<String>();
        for (String mode : List.of("editing_other", "editing_target", "reorder_rows", "reorder_columns",
                "replace_equal_row", "replace_equal_text", "user_changed_target", "sorter", "second_view", "late"))
            conflicts.add(interrupted(mode));
        var limits = new ArrayList<String>();
        for (String mode : List.of("clean", "shared_model", "hidden_header", "same_reference"))
            limits.add(boundary(mode));
        System.out.println("{\"headless\":true,\"list\":" + listTrial() + ",\"positive\":" + positive
                + ",\"linked\":" + linked + ",\"refused\":" + refused + ",\"conflicts\":" + conflicts
                + ",\"listLate\":" + listLate() + ",\"limits\":" + limits + "}");
    }

    /** 拒绝外部参数与非显式无头运行。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许显式无头 JVM");
        SwingUtilities.invokeAndWait(PreflightSwing::execute);
    }
}
