import java.util.ArrayList;
import java.util.List;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JTextField;
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableModel;

/** 合成宿主。只依赖 JDK，不返回面板、表格、模型、监听或命中坐标。 */
final class SwingRootHost {
    private static final class Pane {
        final JPanel root = new JPanel(null);
        final JPanel inner = new JPanel(null);
        final JTable table;

        Pane(DefaultTableModel model) {
            table = new JTable(model);
            table.setRowHeight(20);
            table.moveColumn(1, 0);
            root.setSize(700, 300);
            inner.setBounds(13, 21, 620, 260);
            table.setBounds(11, 7, 600, 200);
            inner.add(table);
            root.add(inner);
        }

        /** 使用标准 Swing 编辑器，保留尚未提交的原端草稿。 */
        JTextField edit(int row, String value, boolean finish) {
            if (!table.editCellAt(row, table.convertColumnIndexToView(1)))
                throw new IllegalStateException("无法启动编辑器");
            var field = (JTextField) table.getEditorComponent();
            field.setText(value);
            if (finish && !table.getCellEditor().stopCellEditing()) throw new IllegalStateException("原端提交失败");
            return field;
        }
    }

    private static DefaultTableModel data(String key) {
        return new DefaultTableModel(new String[][]{{key + "0", key + "-zero"}, {key + "1", key + "-one"},
                {key + "2", key + "-two"}}, new String[]{"key", "text"});
    }

    private final DefaultTableModel main = data("M"), side = data("S"), other = data("T");
    private Pane primary, second, third;
    private final List<Pane> extra = new ArrayList<>();
    private JTextField draft;
    private Pane pending;

    /** 创建不同顺序的嵌套表格。 */
    void start(boolean reverse) {
        if (reverse) second = new Pane(side);
        primary = new Pane(main);
        if (!reverse) second = new Pane(side);
    }

    /** 独立的隐藏根仍与其他根处于同一 JVM。 */
    void addHidden() {
        third = new Pane(other);
        third.root.setVisible(false);
        maskTitles();
    }

    /** 对注册前已经建好的隐藏根，只通过正常编辑产生新的容器事件。 */
    void wakeHidden() { third.edit(0, "later", true); }

    private void maskTitles() {
        if (third != null) for (int j = 0; j < third.table.getColumnCount(); j++)
            third.table.getColumnModel().getColumn(j).setHeaderValue("visible-" + j);
    }

    /** 两种跨根关系均由原生模型持有。修改行向量不会触发容器事件。 */
    void share(boolean title) {
        var row = main.getDataVector().elementAt(1);
        if (title) {
            other.setColumnIdentifiers(row);
            maskTitles();
        } else other.getDataVector().setElementAt(row, 2);
    }

    /** 脱离、重挂使用同一原生表格对象。 */
    void detach(boolean reattach) {
        primary.inner.remove(primary.table);
        if (reattach) primary.inner.add(primary.table);
    }

    void changeUser(String text) { primary.edit(0, text, true); }

    void restoreTarget() {
        Object old = main.getValueAt(1, 1);
        primary.edit(1, "temporary", true);
        main.setValueAt(old, 1, 1);
    }

    void beginEdit(boolean sameModel) {
        pending = sameModel ? primary : second;
        draft = pending.edit(2, "draft", false);
    }

    /** 事后由宿主核验同一个未完成编辑器能继续提交。 */
    void finishEdit() {
        if (draft == null) return;
        if (pending.table.getEditorComponent() != draft || !"draft".equals(draft.getText())
                || !pending.table.getCellEditor().stopCellEditing()
                || !"draft".equals(pending.table.getModel().getValueAt(2, 1)))
            throw new IllegalStateException("原端编辑器被替换或打断");
        draft = null;
    }

    /** 基准附加独立面板，不透露对象。 */
    void extend(int count) {
        for (int i = 0; i < count; i++) extra.add(new Pane(data("E" + i)));
    }

    /** 只向独立验收器输出合成状态，不参与根的发现和定位。 */
    record Frame(String user, String target, String sourceThird, String side, String other,
                 String name, String display, String draft) {
        String json() {
            return "{\"user\":\"" + user + "\",\"target\":\"" + target + "\",\"sourceThird\":\"" + sourceThird
                    + "\",\"side\":\"" + side + "\",\"other\":\"" + other + "\",\"name\":\"" + name
                    + "\",\"display\":\"" + display + "\",\"draft\":\"" + draft + "\"}";
        }
    }

    Frame sample() {
        return new Frame((String) main.getValueAt(0, 1), (String) main.getValueAt(1, 1),
                (String) main.getValueAt(2, 1), (String) side.getValueAt(2, 1), (String) other.getValueAt(2, 1),
                other.getColumnName(1), third == null ? "" : (String) third.table.getColumnModel()
                        .getColumn(third.table.convertColumnIndexToView(1)).getHeaderValue(),
                draft == null ? "" : draft.getText());
    }

    private final TableModelListener extraListener = event -> {};

    /** 只有宿主能撤下自己的监听。 */
    void extraListener(boolean active) {
        if (active) main.addTableModelListener(extraListener);
        else main.removeTableModelListener(extraListener);
    }

    int listeners() { return main.getTableModelListeners().length; }
}
