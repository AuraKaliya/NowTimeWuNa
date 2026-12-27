import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.util.ArrayList;
import java.util.List;
import java.util.Vector;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JTextField;
import javax.swing.JViewport;
import javax.swing.SwingUtilities;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.TableColumn;

/** 专用合成夹具。验证时只向检查器提供授权根、根内坐标和写入值，不提供预期行或结果。 */
public final class PreflightIdentifierProbe {
    private static void check(boolean ok, String detail) {
        if (!ok) throw new IllegalStateException(detail);
    }

    private enum Case {
        CLEAN, OTHER_ROW, EQUAL_COPY, CYCLE, DIRECT, NESTED, ARRAY, SEPARATE_HEADER,
        OPAQUE, OVER_LIMIT, OPEN, USER_RESTORE, CANCEL, READ_DENIED, SAME_COUNT,
        REPLACE_ROOT, THIRD_ALIAS, THIRD_CLEAN, RESTORE, UNTRUSTED, DRAGGED, RESIZE,
        CHANGE_TITLES, RESTORE_TITLES
    }

    /** 自定义列名容器的读取可能执行应用代码。检查期间不允许触发。 */
    private static final class Titles extends Vector<String> {
        private static final long serialVersionUID = 1L;
        int calls;
        @Override public synchronized String elementAt(int index) { calls++; return super.elementAt(index); }
        @Override public synchronized int size() { calls++; return super.size(); }
    }

    /** 未知元数据不允许通过比较或字符串化进入应用逻辑。 */
    private static final class Trap {
        int calls;
        @Override public boolean equals(Object other) { calls++; return this == other; }
        @Override public int hashCode() { calls++; return 3; }
        @Override public String toString() { calls++; return "trap"; }
    }

    private static final class Fixture {
        final JPanel first = new JPanel(null), second = new JPanel(null);
        final DefaultTableModel model = new DefaultTableModel(
                new String[][]{{"A","L"}, {"B","M"}, {"C","N"}}, new String[]{"left","right"});
        final JTable left = new JTable(model), right = new JTable(3, 2);
        final ForestScope.Cost cost = new ForestScope.Cost();
        final Trap trap = new Trap();
        final List<JPanel> roots;
        final ForestScope.Request request;
        final int row;
        final String old;
        final List<?> originalKey;
        final int unrelated;
        final JTextField draft;
        final TableColumn key = right.getColumnModel().getColumn(0);
        final Object originalTitle = key.getHeaderValue();
        final JPanel third = new JPanel(null);
        final JTable extra = new JTable(2,2);
        final Titles titles = new Titles();
        final DefaultTableModel trustedExtra = (DefaultTableModel) extra.getModel();
        final TableColumn detached = new TableColumn(0);
        JTable replacement;

        /** 两种显示顺序和不同目标，另一张表已在原生编辑器中保留草稿。 */
        Fixture(boolean shifted) {
            first.setSize(460,170);
            second.setSize(530,180);
            right.setBounds(40,5,300,130);
            second.add(right);
            left.setSize(360,155);
            if (shifted) {
                var view = new JViewport();
                first.add(view);
                view.setBounds(35,21,255,100);
                view.setView(left);
                view.setViewPosition(new Point(12,4));
                left.moveColumn(1,0);
            } else {
                left.setLocation(25,10);
                first.add(left);
            }
            row = shifted ? 2 : 1;
            unrelated = 0;
            old = (String) model.getValueAt(row, 1);
            originalKey = List.copyOf((Vector<?>) model.getDataVector().elementAt(row));
            var rect = left.getCellRect(row,left.convertColumnIndexToView(1),false);
            Point p = SwingUtilities.convertPoint(left, rect.x + 36, rect.y + 5, first);
            request = new ForestScope.Request(first,p,"published");
            roots = new ArrayList<>(shifted ? List.of(second, first) : List.of(first, second));
            third.add(extra);
            third.setVisible(false);
            right.getColumnModel().addColumn(detached);
            right.getColumnModel().removeColumn(detached);
            check(right.editCellAt(1,1), "editor");
            draft = (JTextField) right.getEditorComponent();
            draft.setText("pending");
        }

        /** 制造跨表列标识、循环引用、无害相同内容和用户改回原值等情形。 */
        void change(Case test) {
            var target = model.getDataVector().elementAt(row);
            switch (test) {
                case CLEAN, OPEN, CANCEL, READ_DENIED, RESTORE -> { }
                case REPLACE_ROOT -> roots.set(roots.indexOf(second), third);
                case THIRD_CLEAN, THIRD_ALIAS -> {
                    if (test == Case.THIRD_ALIAS) extra.getColumnModel().getColumn(0).setIdentifier(target);
                    roots.add(third);
                }
                case UNTRUSTED -> {
                    titles.add("a");
                    titles.add("b");
                    extra.setModel(new DefaultTableModel(titles, 2));
                    titles.calls = 0;
                    extra.getModel().getColumnName(0);
                    check(titles.calls > 0, "metadata control");
                    titles.calls = 0;
                }
                case CHANGE_TITLES, RESTORE_TITLES -> {
                    // 保持当前视图、模型和显示列不变，仅替换模型内部的列名读取路径。
                    right.setAutoCreateColumnsFromModel(false);
                    var peer = (DefaultTableModel) right.getModel();
                    titles.add("A");
                    titles.add("B");
                    peer.setColumnIdentifiers(titles);
                    if (test == Case.RESTORE_TITLES) peer.setColumnIdentifiers(new String[]{"A", "B"});
                    check(right.getModel() == peer && right.getColumnModel().getColumn(0) == key,
                            "same visible objects");
                    titles.calls = 0;
                }
                case DRAGGED, RESIZE -> {
                    detached.setIdentifier(target);
                    if (test == Case.DRAGGED) right.getTableHeader().setDraggedColumn(detached);
                    else right.getTableHeader().setResizingColumn(detached);
                }
                case SAME_COUNT -> {
                    int count = model.getTableModelListeners().length;
                    model.removeTableModelListener(left);
                    replacement = new JTable(model);
                    check(model.getTableModelListeners().length == count, "replacement cardinality");
                }
                case DIRECT -> key.setIdentifier(target);
                case NESTED -> key.setIdentifier(new Vector<>(List.of(target)));
                case ARRAY -> key.setIdentifier(new Object[]{new Vector<>(List.of(target))});
                case OTHER_ROW -> key.setIdentifier(model.getDataVector().elementAt(unrelated));
                case EQUAL_COPY -> key.setIdentifier(new Vector<>(originalKey));
                case CYCLE -> {
                    var cycle = new Vector<Object>();
                    cycle.add(cycle);
                    key.setIdentifier(cycle);
                }
                case OPAQUE -> {
                    key.setIdentifier(trap);
                    trap.calls = 0;
                }
                case OVER_LIMIT -> key.setIdentifier(new Object[5000]);
                case SEPARATE_HEADER -> {
                    var columns = new DefaultTableColumnModel();
                    var column = new TableColumn(0);
                    column.setIdentifier(new Vector<>(List.of(target)));
                    columns.addColumn(column);
                    right.getTableHeader().setColumnModel(columns);
                }
                case USER_RESTORE -> {
                    model.setValueAt("transient", row, 1);
                    model.setValueAt(old, row, 1);
                }
            }
            check(finds(test), "invalid initial lookup " + test);
        }

        /** 单独用真实列查找确认旧标识还能否定位，不能只观察表数据。 */
        boolean finds(Case test) {
            try {
                return switch (test) {
                    case DIRECT, EQUAL_COPY -> right.getColumn(originalKey) == key;
                    case THIRD_ALIAS -> extra.getColumn(originalKey) == extra.getColumnModel().getColumn(0);
                    case DRAGGED, RESIZE -> originalKey.equals(detached.getIdentifier());
                    case NESTED -> right.getColumn(List.of(originalKey)) == key;
                    case SEPARATE_HEADER -> right.getTableHeader().getColumnModel()
                            .getColumnIndex(List.of(originalKey)) == 0;
                    case ARRAY -> ((Vector<?>) ((Object[]) key.getIdentifier())[0]).elementAt(0) instanceof
                            Vector<?> v && originalKey.equals(v);
                    default -> true;
                };
            } catch (IllegalArgumentException missing) { return false; }
        }

        /** 必须在正常申请之前和实际发布前分别重新检查。原 Batch 负责监听、授权和生命周期。 */
        String publish(Case test, boolean late, boolean protectedPath) {
            if (test == Case.UNTRUSTED) roots.add(third);
            if (!late) change(test);
            try {
                if (protectedPath) {
                    var read = ForestScope.Access.READ_NAMES;
                    var permission = test == Case.READ_DENIED ? ForestScope.Access.STRUCTURE : read;
                    var trusted = List.of(model, (DefaultTableModel) right.getModel(), trustedExtra);
                    var range = new PreflightIdentifiers.Range(roots, trusted, late || test != Case.OPEN,
                            late ? read : permission);
                    var ticket = new PreflightIdentifiers.Pending(range,request,cost);
                    try (ticket) {
                        if (late) change(test);
                        model.setValueAt("user", unrelated, 0);
                        if (test == Case.CANCEL) ticket.close();
                        if (test == Case.OPEN || test == Case.READ_DENIED) range.update(test != Case.OPEN, permission);
                        if (test == Case.RESTORE) {
                            range.update(true, ForestScope.Access.STRUCTURE);
                            range.update(true, read);
                        }
                        String result = ticket.publish();
                        check(ticket.publish().equals("spent"), "replay");
                        return result;
                    }
                }
                var scope = new ForestScope();
                for (JPanel panel : roots) scope.grant(panel, ForestScope.Access.READ_NAMES);
                try (var batch = scope.new Batch(List.of(request), ForestScope.Plan.FULL, cost)) {
                    if (late) change(test);
                    model.setValueAt("user", unrelated, 0);
                    return batch.publish();
                }
            } catch (ForestScope.Denied denied) {
                return denied.getMessage();
            }
        }

        /** 对照原生编辑内容、列键、值、重复提交与用户后续操作。 */
        String run(Case test, boolean late, boolean guarded) {
            String result = publish(test,late,guarded);
            boolean alias = switch (test) {
                case DIRECT, NESTED, ARRAY, SEPARATE_HEADER -> true;
                default -> false;
            };
            String expected = !guarded ? "verified" : alias ? "identifier_alias" : switch (test) {
                case USER_RESTORE -> "target_touched";
                case REPLACE_ROOT, RESTORE -> "scope_changed";
                case THIRD_ALIAS -> late ? "scope_changed" : "identifier_alias";
                case THIRD_CLEAN -> late ? "scope_changed" : "verified";
                case UNTRUSTED -> "untrusted_metadata";
                case CHANGE_TITLES, RESTORE_TITLES -> "metadata_changed";
                case DRAGGED, RESIZE -> "header_in_use";
                case READ_DENIED -> "name_read_not_granted";
                case SAME_COUNT -> "outside_view";
                case CANCEL -> "spent";
                case OVER_LIMIT -> "metadata_limit";
                case OPAQUE -> "opaque_identifier";
                case OPEN -> "incomplete_scope";
                default -> "verified";
            };
            boolean wrote = expected.equals("verified");
            boolean lookup = finds(test);
            String label = test + "/" + late + "/" + guarded + "/" + result;
            check(expected.equals(result) && cost.writes == (wrote ? 1 : 0), label);
            check(lookup == !(alias && wrote), "lookup " + label);
            check(key.getHeaderValue() == originalTitle, "display title " + label);
            for (int r = 0; r < right.getRowCount(); r++)
                for (int c = 0; c < right.getColumnCount(); c++)
                    check(right.getValueAt(r,c) == null, "secondary grid " + label);
            check(model.getValueAt(row,1).equals(wrote ? "published" : old), "target " + label);
            check(model.getValueAt(unrelated,0).equals(late || wrote || test == Case.CANCEL ? "user" : "A"),
                    "user " + label);
            check(trap.calls == 0, "opaque user code " + label);
            check(titles.calls == 0, "column metadata " + label);
            if (test == Case.DRAGGED) check(right.getTableHeader().getDraggedColumn() == detached, label);
            if (test == Case.RESIZE) check(right.getTableHeader().getResizingColumn() == detached, label);
            check(model.getTableModelListeners().length == 1
                    && model.getTableModelListeners()[0] == (replacement == null ? left : replacement),
                    "observers " + label);
            var observers = ((DefaultTableModel) right.getModel()).getTableModelListeners();
            check(observers.length == 1 && observers[0] == right && trustedExtra.getTableModelListeners().length
                    == (test == Case.UNTRUSTED ? 0 : 1), "peer observers " + label);
            check(right.getEditorComponent() == draft && draft.getText().equals("pending")
                    && right.getValueAt(1,1) == null, "draft " + label);
            check(right.getCellEditor().stopCellEditing() && right.getValueAt(1,1).equals("pending"),
                    "continue " + label);
            return "{\"case\":\"" + test + "\",\"late\":" + late + ",\"guarded\":" + guarded
                    + ",\"row\":" + row + ",\"result\":\"" + result + "\",\"writes\":" + cost.writes
                    + ",\"metadataIntact\":" + lookup + ",\"userResumed\":true}";
        }
    }

    /** 从两个方向验证。原流程实测有联动的对照，必须真实重现；新流程要求写前拦截。 */
    public static void main(String[] args) throws Exception {
        check(GraphicsEnvironment.isHeadless(), "headless only");
        SwingUtilities.invokeAndWait(() -> {
            var rows = new ArrayList<String>();
            for (boolean shifted : new boolean[]{false,true}) for (boolean late : new boolean[]{false,true}) {
                for (var test : Case.values()) {
                    if ((test == Case.USER_RESTORE || test == Case.REPLACE_ROOT || test == Case.RESTORE
                            || test == Case.CHANGE_TITLES || test == Case.RESTORE_TITLES)
                            && !late) continue;
                    if (test == Case.DIRECT || test == Case.ARRAY || test == Case.NESTED || test == Case.SEPARATE_HEADER)
                        rows.add(new Fixture(shifted).run(test,late,false));
                    rows.add(new Fixture(shifted).run(test,late,true));
                }
            }
            System.out.println("{\"java\":\"" + Runtime.version() + "\",\"runs\":" + rows + "}");
        });
    }
}
