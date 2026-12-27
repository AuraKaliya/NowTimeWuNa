import java.awt.Component;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.Rectangle;
import java.util.ArrayList;
import java.util.Arrays;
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
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.TableColumn;

/** 只在当前无头 Swing 组件树内分析一次单元格更新会触达哪些对象。 */
public final class ImpactSwing {
    /** 未复现预期结果即失败，不依赖 JVM 的断言开关。 */
    private static void check(boolean ok, String why) {
        if (!ok) throw new IllegalStateException(why);
    }

    private static final class Denied extends RuntimeException {
        private static final long serialVersionUID = 1L;
        Denied(String reason) { super(reason); }
    }

    /** 仅在调用原生写入前返回拒绝。 */
    private static void require(boolean ok, String why) {
        if (!ok) throw new Denied(why);
    }

    /** 精确类型检查先于任何可能被重写的读取。 */
    private static boolean exact(Object o, Class<?> type) {
        return o != null && o.getClass() == type;
    }

    /** 记录每个模型公开的容器、行实例及不可变单元。比较不调用未知对象的 equals。 */
    private static final class Model {
        final DefaultTableModel source;
        final Object outer;
        final Object[] rows;
        final String[][] cells;

        Model(DefaultTableModel source) {
            this.source = source;
            Vector<?> container = source.getDataVector();
            require(exact(container, Vector.class) && !container.isEmpty(), "outer_type");
            outer = container;
            rows = container.toArray();
            cells = new String[rows.length][];
            for (int i = 0; i < rows.length; i++) {
                require(exact(rows[i], Vector.class), "row_type");
                Vector<?> row = (Vector<?>) rows[i];
                require(!row.isEmpty() && (i == 0 || row.size() == cells[0].length), "row_shape");
                cells[i] = new String[row.size()];
                for (int j = 0; j < row.size(); j++) {
                    Object data = row.elementAt(j);
                    require(exact(data, String.class), "value_type");
                    cells[i][j] = (String) data;
                }
            }
        }
    }

    /** 模型坐标与显示坐标分别记录。多视图共享模型不等于多模型共享行。 */
    private record View(JTable table, Model model, Point origin, Object columns, TableColumn[] display) {}
    private record Cell(View view, int displayRow, int displayCol, int row, int col) {
        /** 操作限定在模型单元，不能把显示列当成模型列。 */
        String value() { return view.model.cells[row][col]; }
        Object vector() { return view.model.rows[row]; }

        /** 拒绝位置相同但已被换成其他视图、行、列或文本对象的目标。 */
        boolean same(Cell c) {
            return view.table == c.view.table && view.model.source == c.view.model.source
                    && view.model.outer == c.view.model.outer && vector() == c.vector()
                    && view.columns == c.view.columns && displayRow == c.displayRow && displayCol == c.displayCol
                    && row == c.row && col == c.col && view.display[displayCol] == c.view.display[c.displayCol]
                    && view.origin.equals(c.view.origin);
        }
    }

    /** 每次先重新遍历根容器，再根据对象引用计算影响范围。无缓存的模型白名单。 */
    private static final class Scan {
        final IdentityHashMap<DefaultTableModel, Model> models = new IdentityHashMap<>();
        final IdentityHashMap<JTable, View> views = new IdentityHashMap<>();
        final IdentityHashMap<Object, Integer> uses = new IdentityHashMap<>();
        final List<View> ordered = new ArrayList<>();
        final List<List<Integer>> occurrences = new ArrayList<>();
        final Point point;
        final Cell cell;
        int observed, active, affectedEditors, headerRefs, sharedColumns, sharedContainers;

        Scan(JPanel root, Point input) {
            require(SwingUtilities.isEventDispatchThread() && exact(root, JPanel.class)
                    && root.getParent() == null && !root.isDisplayable(), "root");
            point = new Point(input);
            Component top = walk(root, new Point(), root.isVisible() && new Rectangle(0, 0, root.getWidth(), root.getHeight()).contains(point));
            require(exact(top, JTable.class), "covered");
            View view = views.get(top);
            JTable t = view.table;
            require(t.isEnabled(), "disabled");
            Point local = new Point(point.x - view.origin.x, point.y - view.origin.y);
            int vr = t.rowAtPoint(local), vc = t.columnAtPoint(local);
            require(vr >= 0 && vc >= 0 && t.getCellRect(vr, vc, false).contains(local), "not_cell");
            int row = t.convertRowIndexToModel(vr), col = t.convertColumnIndexToModel(vc);
            require(row >= 0 && row < view.model.rows.length && col >= 0 && col < view.model.cells[row].length,
                    "coordinates");
            cell = new Cell(view, vr, vc, row, col);
            for (Model m : models.values()) if (m.outer == view.model.outer) sharedContainers++;
            for (int i = 0; i < ordered.size(); i++) {
                View v = ordered.get(i);
                if (v.model == view.model) observed++;
                for (int j = 0; j < v.model.rows.length; j++) if (v.model.rows[j] == cell.vector()) {
                    int visual = v.table.convertColumnIndexToView(col);
                    occurrences.add(List.of(i, j, visual));
                }
                if (v.table.isEditing() || v.table.getCellEditor() != null || v.table.getEditorComponent() != null) {
                    active++;
                    if (v.model == view.model || Arrays.stream(v.model.rows).anyMatch(x -> x == cell.vector()))
                        affectedEditors++;
                }
                for (TableColumn column : v.display) {
                    // 目标行可能被另一模型作为列标识向量。部分列改标题时仍查其余列的引用。
                    for (String entry : cell.view.model.cells[cell.row]) {
                        if (column.getHeaderValue() == entry) {
                            headerRefs++;
                            break;
                        }
                    }
                    if (column == view.display[vc]) sharedColumns++;
                }
            }
        }

        /** 命中只看未遮挡区域。所有同根表格仍进入关系图，包括不可见视图。 */
        private Component walk(Component c, Point origin, boolean inside) {
            if (exact(c, JTable.class)) {
                inspect((JTable) c, origin);
                return inside ? c : null;
            }
            if (exact(c, JLabel.class)) {
                require(((JLabel) c).getComponentCount() == 0, "unknown_container");
                return inside ? c : null;
            }
            require(exact(c, JPanel.class) || exact(c, JViewport.class), "unknown_container");
            var parent = (java.awt.Container) c;
            Component front = null;
            for (Component child : parent.getComponents()) {
                require(exact(child, JTable.class) || exact(child, JPanel.class)
                        || exact(child, JViewport.class) || exact(child, JLabel.class), "unknown_component");
                var relative = new Point(origin.x + child.getX(), origin.y + child.getY());
                boolean hit = inside && child.isVisible() && child.getBounds().contains(
                        point.x - origin.x, point.y - origin.y);
                Component found = walk(child, relative, hit);
                if (front == null && found != null) front = found;
            }
            return front != null ? front : inside ? c : null;
        }

        /** 检查原生单元更新会走到的列和重绘路径。编辑器只允许标准叶子文本框。 */
        private void inspect(JTable t, Point origin) {
            require(exact(t.getModel(), DefaultTableModel.class) && !t.isDisplayable(), "model_type");
            require(t.getRowSorter() == null && exact(t.getColumnModel(), DefaultTableColumnModel.class)
                    && exact(RepaintManager.currentManager(t), RepaintManager.class), "view_route");
            for (var c : t.getComponents()) {
                require(exact(c, CellRendererPane.class) || (c == t.getEditorComponent() && exact(c, JTextField.class)),
                        "unknown_child");
                require(((java.awt.Container) c).getComponentCount() == 0, "nested_child");
            }
            var model = (DefaultTableModel) t.getModel();
            Model m = models.get(model);
            if (m == null) {
                m = new Model(model);
                models.put(model, m);
                for (Object row : m.rows) uses.merge(row, 1, Integer::sum);
            }
            var columns = t.getColumnModel();
            require(columns.getColumnCount() == m.cells[0].length, "column_count");
            var seen = new boolean[columns.getColumnCount()];
            var display = new TableColumn[seen.length];
            for (int i = 0; i < seen.length; i++) {
                var column = columns.getColumn(i);
                require(exact(column, TableColumn.class), "column_type");
                int j = column.getModelIndex();
                require(j >= 0 && j < seen.length && !seen[j] && exact(column.getHeaderValue(), String.class),
                        "column_mapping");
                seen[j] = true;
                display[i] = column;
            }
            var observedView = new View(t, m, origin, columns, display);
            views.put(t, observedView);
            ordered.add(observedView);
        }

        /** 目标模型的每一个实际监听必须是本次已完整检查的、同根同模型的原生视图。 */
        void admit() {
            var registered = new IdentityHashMap<JTable, Boolean>();
            for (TableModelListener handler : cell.view.model.source.getTableModelListeners()) {
                require(exact(handler, JTable.class), "observer_type");
                var t = (JTable) handler;
                View v = views.get(t);
                require(v != null && v.model == cell.view.model && registered.put(t, true) == null, "outside_view");
            }
            require(registered.size() == observed, "observer_missing");
            require(affectedEditors == 0, "editing");
            require(sharedContainers == 1, "shared_container");
            require(uses.get(cell.vector()) == 1, "shared_row");
            require(headerRefs == 0, "header_identity");
        }

        /** 已经见过的视图离开根或改挂模型后，旧引用不再有完整的同根覆盖。 */
        boolean retains(Scan previous) {
            for (View old : previous.views.values()) {
                View current = views.get(old.table);
                if (current == null || current.model.source != old.model.source) return false;
            }
            return true;
        }

        /** 写后逐个核对写前所有可见和隐藏同根模型，无二次补写。 */
        boolean matches(Cell target, String value) {
            for (Model m : models.values()) {
                if (m.source.getDataVector() != m.outer) return false;
                var actual = new Model(m.source);
                if (m.rows.length != actual.rows.length) return false;
                for (int i = 0; i < m.rows.length; i++) {
                    if (m.rows[i] != actual.rows[i] || m.cells[i].length != actual.cells[i].length) return false;
                    for (int j = 0; j < m.cells[i].length; j++) {
                        String expected = m == target.view.model && i == target.row && j == target.col
                                ? value : m.cells[i][j];
                        if (actual.cells[i][j] != expected) return false;
                    }
                }
            }
            // 再经每张表的视觉列读取全部单元。共享同一模型的多个视图应显示同一次更新。
            for (View v : ordered) {
                if (v.table.getModel() != v.model.source || v.table.getColumnModel() != v.columns
                        || v.table.getRowSorter() != null || v.table.getColumnCount() != v.display.length) return false;
                for (int j = 0; j < v.display.length; j++) {
                    if (v.table.getColumnModel().getColumn(j) != v.display[j]) return false;
                    int col = v.table.convertColumnIndexToModel(j);
                    for (int row = 0; row < v.model.rows.length; row++) {
                        String expected = v.model == target.view.model && row == target.row && col == target.col
                                ? value : v.model.cells[row][col];
                        if (v.table.getValueAt(row, j) != expected) return false;
                    }
                }
            }
            return true;
        }

        /** 证据只输出身份统计，不把地址、哈希或窗口信息当作对象身份凭证。 */
        String summary() {
            return "{\"views\":" + views.size() + ",\"models\":" + models.size()
                    + ",\"display\":" + List.of(cell.displayRow, cell.displayCol)
                    + ",\"model\":" + List.of(cell.row, cell.col) + ",\"targetViews\":" + observed
                    + ",\"occurrences\":" + occurrences
                    + ",\"rowUses\":" + uses.get(cell.vector()) + ",\"containerUses\":" + sharedContainers
                    + ",\"columnUses\":" + sharedColumns + ",\"headerRefs\":" + headerRefs
                    + ",\"editors\":" + active + ",\"affectedEditors\":" + affectedEditors + "}";
        }
    }

    /** 只接收根和坐标的一次性草稿，不持有业务对象清单。 */
    private static final class Draft {
        final JPanel root;
        final Scan first;
        Scan latest;
        boolean attempted, spent;

        Draft(JPanel root, Point point) {
            this.root = root;
            first = new Scan(root, point);
            first.admit();
        }

        /** 写入与二次发现处于同一 EDT 调用，不在两者之间执行外部委托。 */
        String publish(String value) {
            if (spent) return "spent";
            spent = true;
            try {
                latest = new Scan(root, first.point);
                latest.admit();
                require(latest.retains(first), "lost_view");
                var now = latest.cell;
                require(now.same(first.cell), "identity");
                require(now.value() == first.cell.value(), "target_changed");
                require(value != null && !value.equals(now.value()), "unchanged");
                attempted = true;
                now.view.model.source.setValueAt(value, now.row, now.col);
                return latest.matches(now, value) ? "root_rows_verified" : "uncertain";
            } catch (Denied rejected) {
                return attempted ? "uncertain" : rejected.getMessage();
            } catch (RuntimeException ex) {
                if (attempted) return "uncertain";
                throw ex;
            }
        }
    }

    /** 夹具外部记录只使用受控 ASCII 文本。 */
    private static String text(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    /** 两份普通模型均直接采用 JDK 标准实现。 */
    private static DefaultTableModel sample(boolean primary) {
        String[][] content = primary ? new String[][]{{"A", "a0"}, {"B", "b0"}, {"C", "c0"}}
                : new String[][]{{"X", "x0"}, {"Y", "y0"}, {"Z", "z0"}};
        return new DefaultTableModel(content, new String[]{"key", "text"});
    }

    /** 独立验收方不向检查器传递变量 main、other 或表格清单。 */
    private static final class Host {
        final JPanel root = new JPanel(null);
        final DefaultTableModel main = sample(true), other = sample(false);
        final JTable table = new JTable(main);
        final List<String> trace = new ArrayList<>();
        final Point point;
        JTable sibling;
        JTextField pending;
        int calls;

        /** 两种布局覆盖嵌套、滚动偏移与交换视觉顺序。 */
        Host(boolean shifted) {
            root.setSize(830, 350);
            JPanel parent = new JPanel(null);
            parent.setBounds(24, 18, 340, 180);
            root.add(parent);
            table.setSize(300, 150);
            table.setRowHeight(0, 29);
            if (shifted) {
                JViewport port = new JViewport();
                port.setBounds(31, 17, 200, 90);
                parent.add(port);
                port.setView(table);
                port.setViewPosition(new Point(9, 7));
                table.moveColumn(1, 0);
            } else {
                table.setLocation(23, 12);
                parent.add(table);
            }
            Rectangle cell = table.getCellRect(1, table.convertColumnIndexToView(1), false);
            int x = shifted ? 24 + 31 - 9 : 24 + 23;
            int y = shifted ? 18 + 17 - 7 : 18 + 12;
            point = new Point(x + cell.x + cell.width / 3, y + cell.y + cell.height / 2);
        }

        /** 将另一视图放在不同层级，视图的列顺序与主视图可以不同。 */
        void add(JTable t, boolean hidden) {
            sibling = t;
            var nest = new JPanel(null);
            var inner = new JPanel(null);
            nest.setBounds(422, 43, 350, 220);
            inner.setBounds(12, 22, 330, 173);
            root.add(nest);
            nest.add(inner);
            inner.add(t);
            t.setBounds(5, 2, 280, 120);
            nest.setVisible(!hidden);
        }

        /** 模拟用户在原有内存编辑器输入，选择是否结束。 */
        JTextField edit(JTable t, int row, String input, boolean finish) {
            int column = t.convertColumnIndexToView(1);
            check(t.editCellAt(row, column) && t.getEditorComponent() instanceof JTextField, "标准编辑器");
            var field = (JTextField) t.getEditorComponent();
            field.setText(input);
            if (finish) check(t.getCellEditor().stopCellEditing() && !t.isEditing()
                    && t.getModel().getValueAt(row, 1).equals(input), "用户提交失败");
            return field;
        }

        /** 同一可变行被另一个独立模型引用，行号和视觉列顺序都可以不同。 */
        void alias(int sourceRow) {
            other.getDataVector().setElementAt(main.getDataVector().elementAt(sourceRow), 2);
        }

        /** 所有变化只为验证写前检查。分支不进入发现和实际提交逻辑。 */
        void inject(String mode) {
            switch (mode) {
                case "independent", "other_editor" -> {
                    add(new JTable(other), false);
                    if (mode.equals("other_editor")) pending = edit(sibling, 2, "user-draft", false);
                }
                case "same_model", "same_model_editor", "same_model_other_editor" -> {
                    add(new JTable(main), false);
                    sibling.moveColumn(1, 0);
                    if (!mode.equals("same_model")) pending = edit(sibling,
                            mode.equals("same_model_editor") ? 1 : 2, "user-draft", false);
                }
                case "row", "invisible", "row_editor", "unrelated_row" -> {
                    alias(mode.equals("unrelated_row") ? 2 : 1);
                    add(new JTable(other), mode.equals("invisible"));
                    sibling.moveColumn(1, 0);
                    if (mode.equals("row_editor")) pending = edit(sibling, 2, "user-draft", false);
                }
                case "shared_outer" -> {
                    other.setDataVector(main.getDataVector(), new Vector<>(List.of("other-key", "other-text")));
                    add(new JTable(other), false);
                }
                case "shared_columns" -> {
                    add(new JTable(other), false);
                    sibling.setColumnModel(table.getColumnModel());
                }
                case "equal_rows" -> {
                    other.getDataVector().setElementAt(new Vector<Object>((Vector<?>) main.getDataVector().elementAt(1)), 2);
                    add(new JTable(other), false);
                }
                case "column_alias", "partial_header", "masked_header" -> {
                    other.setColumnIdentifiers(main.getDataVector().elementAt(1));
                    add(new JTable(other), false);
                    if (mode.equals("masked_header"))
                        sibling.getColumnModel().getColumn(0).setHeaderValue("key");
                    if (!mode.equals("column_alias"))
                        sibling.getColumnModel().getColumn(1).setHeaderValue("text");
                }
                case "header_only" -> {
                    add(new JTable(other), false);
                    sibling.getColumnModel().getColumn(1).setHeaderValue(main.getValueAt(1, 1));
                }
                case "left_root" -> {
                    alias(1);
                    root.remove(sibling.getParent().getParent());
                }
                case "replaced_model" -> {
                    alias(1);
                    sibling.setModel(sample(false));
                }
                case "editor_header" -> {
                    other.setColumnIdentifiers(main.getDataVector().elementAt(1));
                    add(new JTable(other), false);
                    pending = edit(sibling, 1, "user-draft", false);
                }
                case "outside_view" -> sibling = new JTable(main);
                case "outside_row" -> alias(1);
                case "no_view" -> {}
                case "reorder" -> table.moveColumn(0, 1);
                case "replace_row" -> main.getDataVector().setElementAt(new Vector<Object>((Vector<?>) main.getDataVector().elementAt(1)), 1);
                case "user_target" -> edit(table, 1, "user-B", true);
                case "listener" -> main.addTableModelListener(e -> calls++);
                case "cover" -> {
                    var cover = new JLabel();
                    cover.setBounds(point.x - 4, point.y - 4, 10, 10);
                    root.add(cover, 0);
                }
                default -> throw new IllegalArgumentException(mode);
            }
        }

        /** 此处只读已知的合成样本。检查器本身不读取未验证的列标识。 */
        String values(DefaultTableModel model) {
            var rows = new ArrayList<String>();
            for (int i = 0; i < 3; i++)
                rows.add(List.of(text((String) model.getValueAt(i, 0)), text((String) model.getValueAt(i, 1))).toString());
            return rows.toString();
        }

        /** 第三方夹具知道两个模型，用于揭示根外盲区。 */
        String state() {
            return "\"primary\":" + values(main) + ",\"other\":" + values(other)
                    + ",\"otherHeader\":" + text(other.getColumnName(1))
                    + ",\"pending\":" + (pending != null && sibling.isEditing() ? text(pending.getText()) : "null");
        }

        /** 记录独立验收方的读取。 */
        void frame(String action) { trace.add("{\"action\":" + text(action) + "," + state() + "}"); }
    }

    /** 已有与晚加入的对象均须受检。在编编辑器的原文本和后续提交单独核验。 */
    private static String trial(String mode, boolean shifted, boolean late, String expected) {
        var h = new Host(shifted);
        if (!late) h.inject(mode);
        if (mode.equals("left_root") || mode.equals("replaced_model")) h.inject("independent");
        h.frame("initial");
        var draft = new Draft(h.root, h.point);
        check(draft.first.cell.row == 1 && draft.first.cell.col == 1, "控件坐标没有命中 B");
        h.edit(h.table, 0, "user-A", true);
        if (late) h.inject(mode);
        h.frame("ready");
        String before = h.state();
        String result = draft.publish("peer-B");
        h.frame("after");
        check(result.equals(expected), mode + " " + result + " expected " + expected);
        boolean wrote = result.equals("root_rows_verified");
        check(draft.attempted == wrote && draft.publish("late").equals("spent") && h.calls == 0, "多发或触发外来监听");
        if (wrote) {
            check(h.main.getValueAt(1, 1).equals("peer-B") && h.main.getValueAt(0, 1).equals("user-A"),
                    "用户更新或目标丢失");
            check(h.table.getValueAt(1, shifted ? 0 : 1).equals("peer-B"), "视觉目标错误");
        } else check(h.state().equals(before), "拒绝后仍有变化");
        if (h.pending != null) {
            check(h.sibling.getEditorComponent() == h.pending && h.pending.getText().equals("user-draft"),
                    "在编内容被覆盖");
            int row = h.sibling.getEditingRow();
            check(h.sibling.getCellEditor().stopCellEditing()
                    && h.sibling.getModel().getValueAt(row, 1).equals("user-draft"), "用户无法继续提交");
            h.frame("user finished");
        }
        if (wrote) {
            h.edit(h.table, 0, "user-later", true);
            check(h.main.getValueAt(1, 1).equals("peer-B"), "用户续写覆盖第二路");
            h.frame("user continued");
        }
        return "{\"mode\":" + text(mode) + ",\"shifted\":" + shifted + ",\"late\":" + late
                + ",\"point\":" + List.of(h.point.x, h.point.y) + ",\"first\":" + draft.first.summary()
                + ",\"latest\":" + (draft.latest == null ? "null" : draft.latest.summary())
                + ",\"result\":" + text(result) + ",\"attempted\":" + draft.attempted + ",\"trace\":" + h.trace + "}";
    }

    /** 同一批实际共享关系，分别直接原生写入和在准备阶段拒绝。 */
    private static String paired(String mode, boolean raw) {
        var h = new Host(true);
        h.edit(h.table, 0, "user-A", true);
        h.inject(mode);
        h.frame("ready");
        String before = h.state();
        Scan scan = new Scan(h.root, h.point);
        String result = "raw";
        if (raw) {
            h.main.setValueAt("peer-B", 1, 1);
            if (mode.equals("column_alias"))
                check(h.other.getColumnName(1).equals("peer-B"), "未复现列名联动");
            else check(h.other.getValueAt(mode.equals("shared_outer") ? 1 : 2, 1).equals("peer-B"), "未复现跨行联动");
        } else {
            try {
                new Draft(h.root, h.point);
                throw new IllegalStateException("既有共享未在准备阶段拒绝");
            } catch (Denied denied) {
                result = denied.getMessage();
            }
            check(before.equals(h.state()), "准备阶段误写");
        }
        h.frame("after");
        return "{\"mode\":" + text(mode) + ",\"raw\":" + raw + ",\"result\":" + text(result)
                + ",\"scan\":" + scan.summary() + ",\"trace\":" + h.trace + "}";
    }

    /** 已知盲区对照。根内可见行验证成功并不证明外部引用和私有标题向量不变。 */
    private static String boundary(String mode) {
        var h = new Host(true);
        h.inject(mode);
        var d = new Draft(h.root, h.point);
        h.edit(h.table, 0, "user-A", true);
        h.frame("ready");
        String result = d.publish("peer-B");
        h.frame("after");
        check(result.equals("root_rows_verified") && h.main.getValueAt(0, 1).equals("user-A"), "范围外对照异常");
        boolean row = h.other.getValueAt(2, 1).equals("peer-B");
        boolean header = h.other.getColumnName(1).equals("peer-B");
        check(row == mode.equals("outside_row") && header == mode.equals("masked_header"), "范围盲区未复现");
        return "{\"mode\":" + text(mode) + ",\"result\":" + text(result) + ",\"scan\":" + d.latest.summary()
                + ",\"otherRowChanged\":" + row + ",\"otherTitleChanged\":" + header
                + ",\"trace\":" + h.trace + "}";
    }

    /** 同一组件根中，按视觉定位、时间和共享关系展开。 */
    private static void execute() {
        var runs = new ArrayList<String>();
        for (boolean shifted : List.of(false, true)) {
            for (String mode : List.of("independent", "other_editor", "same_model", "unrelated_row",
                    "shared_columns", "equal_rows"))
                for (boolean late : List.of(false, true))
                    runs.add(trial(mode, shifted, late, "root_rows_verified"));
            for (var mode : List.of("same_model_editor", "same_model_other_editor", "row_editor"))
                runs.add(trial(mode, shifted, true, "editing"));
            for (var mode : List.of("row", "invisible")) runs.add(trial(mode, shifted, true, "shared_row"));
            runs.add(trial("shared_outer", shifted, true, "shared_container"));
            runs.add(trial("column_alias", shifted, true, "header_identity"));
            runs.add(trial("partial_header", shifted, true, "header_identity"));
            runs.add(trial("editor_header", shifted, true, "header_identity"));
            runs.add(trial("left_root", shifted, true, "lost_view"));
            runs.add(trial("replaced_model", shifted, true, "lost_view"));
            runs.add(trial("header_only", shifted, true, "header_identity"));
            runs.add(trial("outside_view", shifted, true, "outside_view"));
            runs.add(trial("listener", shifted, true, "observer_type"));
            runs.add(trial("reorder", shifted, true, "identity"));
            runs.add(trial("replace_row", shifted, true, "identity"));
            runs.add(trial("user_target", shifted, true, "target_changed"));
            runs.add(trial("cover", shifted, true, "covered"));
        }
        var pairs = new ArrayList<String>();
        for (var mode : List.of("row", "invisible", "shared_outer", "column_alias"))
            for (boolean raw : List.of(false, true)) pairs.add(paired(mode, raw));
        var limits = new ArrayList<String>();
        for (var mode : List.of("no_view", "outside_row", "independent", "masked_header"))
            limits.add(boundary(mode));
        System.out.println("{\"headless\":true,\"runs\":" + runs + ",\"pairs\":" + pairs
                + ",\"limits\":" + limits + "}");
    }

    /** 在构造 Swing 对象前拒绝非显式无头 JVM。 */
    public static void main(String[] args) throws Exception {
        check(args.length == 0 && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "仅允许无头 JVM");
        SwingUtilities.invokeAndWait(ImpactSwing::execute);
    }
}
