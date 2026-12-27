import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.Rectangle;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Vector;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JTextField;
import javax.swing.JViewport;
import javax.swing.SwingUtilities;
import javax.swing.event.TableModelEvent;
import javax.swing.event.TableModelListener;
import javax.swing.table.DefaultTableModel;

/** 自建多根 Swing 场景，独立验收每个实际单元。无顶层窗口或系统输入。 */
public final class ForestProbe {
    private static final ForestScope.Access TITLES = ForestScope.Access.READ_NAMES;
    private static final ForestScope.Access STRUCTURE = ForestScope.Access.STRUCTURE;

    /** 固定合成数据只含 ASCII 文本。 */
    private static String text(String v) { return "\"" + v + "\""; }

    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }

    /** 测试宿主与检查器分开。每块面板只管理自己真正引用的一张原生表。 */
    private static final class Board {
        final JPanel root = new JPanel(null);
        final DefaultTableModel data;
        final JTable table;
        final Point offset;

        Board(DefaultTableModel data, boolean shifted) {
            this.data = data;
            table = new JTable(data);
            table.setSize(1800, 850);
            table.setRowHeight(0, 28);
            root.setSize(1950, 950);
            var inner = new JPanel(null);
            inner.setBounds(23, 17, 1850, 880);
            root.add(inner);
            if (shifted) {
                var viewport = new JViewport();
                viewport.setBounds(14, 8, 1680, 780);
                inner.add(viewport);
                viewport.setView(table);
                viewport.setViewPosition(new Point(7, 5));
                table.moveColumn(1, 0);
                offset = new Point(23 + 14 - 7, 17 + 8 - 5);
            } else {
                table.setLocation(16, 12);
                inner.add(table);
                offset = new Point(23 + 16, 17 + 12);
            }
        }

        /** 夹具只把根和命中坐标传给发布器，不告知行号或模型身份。 */
        ForestScope.Request request(int row, int column, String value) {
            Rectangle r = table.getCellRect(row, table.convertColumnIndexToView(column), false);
            Point p = new Point(offset.x + r.x + r.width / 3, offset.y + r.y + r.height / 2);
            return new ForestScope.Request(root, p, value);
        }

        /** 用户使用实际的原生单元格编辑器，允许保留未完成草稿。 */
        JTextField edit(int row, String value, boolean finish) {
            check(table.editCellAt(row, table.convertColumnIndexToView(1)), "编辑器未启动");
            var field = (JTextField) table.getEditorComponent();
            field.setText(value);
            if (finish) check(table.getCellEditor().stopCellEditing() && data.getValueAt(row, 1).equals(value),
                    "原端提交失败");
            return field;
        }

        /** 原生模型私有列标识引用既有数据行，视图上的列标题全部重新设置。 */
        void header(Vector<?> vector) {
            data.setColumnIdentifiers(vector);
            for (int i = 0; i < table.getColumnCount(); i++)
                table.getColumnModel().getColumn(i).setHeaderValue("display" + i);
        }

        /** 独立断言不参与实际决策。只在已知无回调的文本样本里读模型列名。 */
        String state() {
            var values = new ArrayList<String>();
            for (int i = 0; i < data.getRowCount(); i++) {
                var row = new ArrayList<String>();
                for (int j = 0; j < data.getColumnCount(); j++) row.add(text((String) data.getValueAt(i, j)));
                values.add(row.toString());
            }
            return "{\"rows\":" + values + ",\"title\":" + text(data.getColumnName(1))
                    + ",\"visibleTitle\":" + text((String) table.getColumnModel()
                            .getColumn(table.convertColumnIndexToView(1)).getHeaderValue())
                    + ",\"editing\":" + table.isEditing() + "}";
        }
    }

    /** 每个表格对象与内容由标准构造器独立创建，无自定义模型或创建期登记。 */
    private static DefaultTableModel sample(String id) {
        return new DefaultTableModel(new String[][]{{id + "0", id + "-zero"}, {id + "1", id + "-one"},
                {id + "2", id + "-two"}}, new String[]{"key", "text"});
    }

    /** 监听器的 equals 即便只做身份比较，也可能执行应用逻辑。 */
    private static final class LateListener implements TableModelListener {
        int comparisons, calls;

        @Override public boolean equals(Object obj) {
            if (obj != this) comparisons++;
            return obj == this;
        }

        @Override public int hashCode() { return System.identityHashCode(this); }

        @Override public void tableChanged(TableModelEvent e) { calls++; }
    }

    /** 整个试验知道三块面板。检查器只能看到明确交付给它的根。 */
    private static final class Fixture {
        final ForestScope scope = new ForestScope();
        final Board main = new Board(sample("M"), true);
        final Board side = new Board(sample("S"), false);
        final Board third = new Board(sample("T"), true);
        final List<String> trace = new ArrayList<>();
        Board mirror;
        JTextField pending;
        final LateListener extra = new LateListener();

        Fixture() {
            scope.grant(main.root, TITLES);
            scope.grant(side.root, TITLES);
        }

        /** 明确建立跨模型可变行复用，不产生同模型的监听关系。 */
        void share(Board which, int row) {
            which.data.getDataVector().setElementAt(main.data.getDataVector().elementAt(row), 2);
        }

        /** 只在用户名义下操作自建合成根。 */
        void frame(String action) {
            trace.add("{\"action\":" + text(action) + ",\"main\":" + main.state() + ",\"side\":" + side.state()
                    + ",\"third\":" + third.state() + ",\"pending\":" + (pending == null ? "null" : text(pending.getText())) + "}");
        }

        /** 干预只在试验层发生，不把场景名传给检查器。 */
        void change(String mode) {
            switch (mode) {
                case "independent", "batch", "same_row" -> {}
                case "visible_row" -> share(side, 1);
                case "hidden_root" -> {
                    share(side, 1);
                    side.root.setVisible(false);
                }
                case "other_row" -> share(side, 2);
                case "header" -> side.header(main.data.getDataVector().elementAt(1));
                case "other_header" -> side.header(main.data.getDataVector().elementAt(2));
                case "equal_copy" -> side.header(new Vector<>(List.of("unique", new String((String) main.data.getValueAt(1, 1)))));
                case "coincidence" -> side.header(new Vector<>(List.of("unique", main.data.getValueAt(1, 1))));
                case "new_root" -> scope.grant(third.root, TITLES);
                case "new_row", "new_header" -> {
                    if (mode.equals("new_row")) share(third, 1);
                    else third.header(main.data.getDataVector().elementAt(1));
                    scope.grant(third.root, TITLES);
                }
                case "revoke" -> scope.revoke(side.root);
                case "regrant" -> {
                    scope.revoke(side.root);
                    scope.grant(side.root, TITLES);
                }
                case "structure_only" -> scope.grant(third.root, STRUCTURE);
                case "extra_view", "outside_view", "active_view" -> {
                    mirror = new Board(main.data, false);
                    if (!mode.equals("outside_view")) scope.grant(mirror.root, TITLES);
                    if (mode.equals("active_view")) pending = mirror.edit(1, "pending", false);
                }
                case "other_editor" -> pending = side.edit(2, "pending", false);
                case "batch_conflict" -> side.edit(1, "claimed", true);
                case "batch_alias" -> third.data.getDataVector().setElementAt(side.data.getDataVector().elementAt(1), 2);
                case "target_changed" -> main.edit(1, "claimed", true);
                case "reported_restore" -> {
                    Object initial = main.data.getValueAt(1, 1);
                    main.edit(1, "claimed", true);
                    frame("user touched");
                    main.data.setValueAt(initial, 1, 1);
                }
                case "lost" -> {
                    for (var l : main.data.getTableModelListeners()) if (l != main.table)
                        main.data.removeTableModelListener(l);
                }
                case "unknown_listener" -> main.data.addTableModelListener(extra);
                case "swap_column" -> main.table.moveColumn(0, 1);
                default -> throw new IllegalArgumentException(mode);
            }
        }
    }

    /** 同一输入分别经完整读取与按目标读取，拒绝也要检查是否发生任何写入。 */
    private static String trial(String mode, ForestScope.Plan policy, boolean late, String expected) {
        var h = new Fixture();
        if (mode.equals("batch_alias")) h.scope.grant(h.third.root, TITLES);
        var requests = new ArrayList<ForestScope.Request>();
        requests.add(h.main.request(1, 1, "peer-M"));
        if (mode.startsWith("batch")) requests.add(h.side.request(1, 1, "peer-S"));
        if (mode.equals("same_row")) requests.add(h.main.request(1, 0, "overlap"));
        if (!late) h.change(mode);
        var cost = new ForestScope.Cost();
        h.frame("initial");
        String result;
        String stage = "prepare";
        String before = h.main.state() + h.side.state() + h.third.state();
        try {
            var batch = h.scope.new Batch(requests, policy, cost);
            h.main.edit(0, "user-A", true);
            if (late) h.change(mode);
            h.frame("ready");
            before = h.main.state() + h.side.state() + h.third.state();
            stage = "publish";
            result = batch.publish();
            check(batch.publish().equals("spent"), "旧操作重发");
            if (result.equals("cleanup_pending")) {
                check(!batch.finishCleanup() && h.extra.comparisons == 0, "未知监听仍在时触发 equals");
                // 只允许宿主自己移除它的监听。此后单独验证延迟清理。
                h.main.data.removeTableModelListener(h.extra);
                check(batch.finishCleanup() && h.main.data.getTableModelListeners().length == 1
                        && h.main.data.getTableModelListeners()[0] == h.main.table, "延迟卸载未恢复原监听");
            } else check(batch.finishCleanup(), "监听残留");
        } catch (ForestScope.Denied denied) {
            result = denied.getMessage();
        }
        h.frame("after");
        check(expected.equals(result), mode + " " + expected + " got " + result);
        check(h.extra.calls == 0 && h.extra.comparisons == 0, "unexpected listener calls " + h.extra.comparisons);
        if (result.equals("verified")) {
            check(cost.writes == requests.size() && h.main.data.getValueAt(1, 1).equals("peer-M")
                    && h.main.data.getValueAt(0, 1).equals("user-A"), "目标或用户写入未保留");
            if (requests.size() > 1) check(h.side.data.getValueAt(1, 1).equals("peer-S"), "另一根未写入");
            else check(before.endsWith(h.side.state() + h.third.state()), "其他模型联动");
        } else check(cost.writes == 0 && before.equals(h.main.state() + h.side.state() + h.third.state()),
                "拒绝前已经修改作品");
        if (h.pending != null) {
            var owner = mode.equals("active_view") ? h.mirror : h.side;
            int row = owner.table.getEditingRow();
            check(owner.table.getEditorComponent() == h.pending && h.pending.getText().equals("pending")
                    && owner.table.getCellEditor().stopCellEditing()
                    && owner.data.getValueAt(row, 1).equals("pending"), "在编文本被打断");
            h.pending = null;
            h.frame("user finished");
        }
        if (result.equals("verified")) {
            h.main.edit(0, "continued", true);
            check(h.main.data.getValueAt(1, 1).equals("peer-M"), "续写误改目标");
            h.frame("user continued");
        }
        return "{\"mode\":" + text(mode) + ",\"policy\":" + text(policy.name()) + ",\"late\":" + late
                + ",\"stage\":" + text(stage) + ",\"result\":" + text(result) + ",\"cost\":" + cost.json()
                + ",\"trace\":" + h.trace + "}";
    }

    /** 两种路径复用同一份干预清单。 */
    private static List<String> matrix() {
        var result = new ArrayList<String>();
        for (ForestScope.Plan p : ForestScope.Plan.values()) {
            for (var mode : List.of("independent", "batch", "new_root", "extra_view", "other_editor",
                    "other_row", "other_header", "equal_copy"))
                result.add(trial(mode, p, true, "verified"));
            for (boolean late : List.of(false, true)) {
                for (var mode : List.of("visible_row", "hidden_root"))
                    result.add(trial(mode, p, late, "shared_row"));
                for (var mode : List.of("header", "coincidence"))
                    result.add(trial(mode, p, late, "column_identifier"));
            }
            result.add(trial("same_row", p, false, "overlapping_requests"));
            result.add(trial("new_row", p, true, "shared_row"));
            result.add(trial("new_header", p, true, "column_identifier"));
            result.add(trial("batch_alias", p, true, "shared_row"));
            result.add(trial("batch_conflict", p, true, "target_touched"));
            result.add(trial("target_changed", p, true, "target_touched"));
            result.add(trial("reported_restore", p, true, "target_touched"));
            result.add(trial("lost", p, true, "listener_lost"));
            result.add(trial("swap_column", p, true, "stale"));
            result.add(trial("structure_only", p, true, "name_read_not_granted"));
            result.add(trial("active_view", p, true, "editing"));
            result.add(trial("outside_view", p, true, "outside_view"));
            result.add(trial("unknown_listener", p, false, "unknown_listener"));
            result.add(trial("unknown_listener", p, true, "cleanup_pending"));
            result.add(trial("revoke", p, true, "scope_changed"));
            result.add(trial("regrant", p, true, "scope_changed"));
        }
        return result;
    }

    /** 根外对照。只在独立验收器中观察未交给检查器的第三块合成面板。 */
    private static String outside(boolean header, boolean grant) {
        var h = new Fixture();
        var cost = new ForestScope.Cost();
        var task = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-M")), ForestScope.Plan.TARGET, cost);
        h.main.edit(0, "user-A", true);
        if (header) h.third.header(h.main.data.getDataVector().elementAt(1));
        else h.share(h.third, 1);
        if (grant) h.scope.grant(h.third.root, TITLES);
        h.frame("ready");
        var before = h.third.state();
        String result = task.publish();
        h.frame("after");
        boolean changed = !before.equals(h.third.state());
        check(changed == !grant && h.main.data.getValueAt(0, 1).equals("user-A"), "根外对照结论不符");
        if (grant) {
            check(result.equals(header ? "column_identifier" : "shared_row") && cost.writes == 0,
                    "已授权根未受保护");
        } else {
            Object actual = header ? h.third.data.getColumnName(1) : h.third.data.getValueAt(2, 1);
            check(result.equals("verified") && cost.writes == 1 && actual.equals("peer-M"), "未复现根外盲区");
        }
        return "{\"relation\":" + text(header ? "column_identifier" : "shared_row") + ",\"granted\":" + grant
                + ",\"result\":" + text(result) + ",\"outsideChanged\":" + changed + ",\"cost\":" + cost.json()
                + ",\"trace\":" + h.trace + "}";
    }

    /** 另一模型单元本身也可以存放可变行对象。只查行身份、不查槽位类型会漏过它。 */
    private static String nested() {
        var h = new Fixture();
        var cost = new ForestScope.Cost();
        var task = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-M")), ForestScope.Plan.TARGET, cost);
        var alias = h.main.data.getDataVector().elementAt(1);
        h.side.data.setValueAt(alias, 2, 1);
        var before = alias.toString();
        var result = task.publish();
        var guarded = alias.toString();
        check(result.equals("mutable_value") && cost.writes == 0 && before.equals(guarded), "未拒绝嵌套别名");
        h.main.data.setValueAt("peer-M", 1, 1);
        var afterRaw = h.side.data.getValueAt(2, 1).toString();
        check(!guarded.equals(afterRaw), "未复现嵌套联动");
        return "{\"before\":" + text(before) + ",\"result\":" + text(result) + ",\"guarded\":" + text(guarded)
                + ",\"afterRaw\":" + text(afterRaw) + "}";
    }

    /** 这个合成列标识在转为标题文本时修改另一模型，验证公开读取也可能有副作用。 */
    private static final class TitleEffect {
        final DefaultTableModel model;
        boolean armed;
        int calls;

        TitleEffect(DefaultTableModel model) { this.model = model; }

        @Override public String toString() {
            if (armed) {
                armed = false;
                calls++;
                model.setValueAt("metadata-side-effect", 2, 1);
            }
            return "label";
        }
    }

    /** 先验证无读取授权时不进入标题回调，再单独通过原生公开 API 复现副作用。 */
    private static String metadata() {
        var h = new Fixture();
        var effect = new TitleEffect(h.main.data);
        h.third.header(new Vector<>(List.of("key", effect)));
        var cost = new ForestScope.Cost();
        var task = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-M")), ForestScope.Plan.TARGET, cost);
        effect.armed = true;
        h.scope.grant(h.third.root, STRUCTURE);
        var before = h.main.state();
        var result = task.publish();
        int guarded = effect.calls;
        check(result.equals("name_read_not_granted") && guarded == 0 && cost.writes == 0
                && before.equals(h.main.state()), "无授权仍调用了标题对象");
        h.third.data.getColumnName(1);
        check(effect.calls == 1 && h.main.data.getValueAt(2, 1).equals("metadata-side-effect"), "标题读取未触发回调");
        return "{\"result\":" + text(result) + ",\"before\":" + before + ",\"guardedCalls\":" + guarded
                + ",\"afterRawCalls\":" + effect.calls + ",\"afterRaw\":" + h.main.state() + "}";
    }

    /** 原始对照仅在独立模型里进行，与检查器分开，保留真实的 equals 调用次数。 */
    private static String cleanup() {
        var data = sample("raw");
        var own = new LateListener();
        var other = new LateListener();
        data.addTableModelListener(own);
        data.addTableModelListener(other);
        data.removeTableModelListener(own);
        check(other.comparisons == 1, "未复现卸载副作用");
        var h = new Fixture();
        var batch = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-M")),
                ForestScope.Plan.TARGET, new ForestScope.Cost());
        h.main.data.addTableModelListener(h.extra);
        batch.close();
        int retained = h.main.data.getTableModelListeners().length;
        check(!batch.finishCleanup() && h.extra.comparisons == 0 && retained == 3, "取消期间误触发监听");
        h.main.data.removeTableModelListener(h.extra);
        check(batch.finishCleanup() && h.main.data.getTableModelListeners().length == 1, "未延迟清理");
        return "{\"rawComparisons\":" + other.comparisons + ",\"guardedComparisons\":" + h.extra.comparisons
                + ",\"beforeCleanup\":" + retained + ",\"afterCleanup\":" + h.main.data.getTableModelListeners().length + "}";
    }

    /** 同模型两个待决请求交错完成。最后逐一核对原监听身份，不依赖数量判定。 */
    private static String pending(String kind) {
        var h = new Fixture();
        var cost = new ForestScope.Cost();
        var model = h.main.data;
        var original = model.getTableModelListeners();
        var plan = ForestScope.Plan.TARGET;
        var one = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-first")), plan, cost);
        int row = kind.equals("conflict") ? 1 : 2;
        String first, second;
        try (one; var two = h.scope.new Batch(List.of(h.main.request(row, 1, "peer-second")), plan, cost)) {
            h.main.edit(0, "user-A", true);
            h.frame("user");
            first = kind.equals("cancel") ? cancel(one) : one.publish();
            h.frame("first");
            second = two.publish();
            h.frame("second");
        }
        check(Arrays.equals(original, model.getTableModelListeners()), "原端监听有变化");
        check(first.equals(kind.equals("cancel") ? "spent" : "verified")
                && second.equals(kind.equals("conflict") ? "target_touched" : "verified")
                && model.getValueAt(0, 1).equals("user-A")
                && model.getValueAt(1, 1).equals(kind.equals("cancel") ? "M-one" : "peer-first")
                && model.getValueAt(2, 1).equals(kind.equals("conflict") ? "M-two" : "peer-second"), "待决请求相互干扰");
        return "{\"mode\":" + text(kind) + ",\"first\":" + text(first) + ",\"second\":" + text(second)
                + ",\"listenersBefore\":" + original.length + ",\"listenersAfter\":" + model.getTableModelListeners().length
                + ",\"trace\":" + h.trace + "}";
    }

    /** 关闭后再试，必须拒绝旧请求。 */
    private static String cancel(ForestScope.Batch batch) {
        batch.close();
        return batch.publish();
    }

    /** 不发原生事件、直接改向量并原样还原的瞬时写入仍会漏掉。 */
    private static String silent() {
        var h = new Fixture();
        var cost = new ForestScope.Cost();
        var task = h.scope.new Batch(List.of(h.main.request(1, 1, "peer-M")), ForestScope.Plan.TARGET, cost);
        // DefaultTableModel 的历史公开签名未参数化内层 Vector。此行由 sample 创建。
        @SuppressWarnings("unchecked")
        Vector<Object> row = h.main.data.getDataVector().elementAt(1);
        Object original = row.elementAt(1);
        h.frame("before");
        row.setElementAt("transient", 1);
        h.frame("silent write");
        row.setElementAt(original, 1);
        h.frame("restored");
        var result = task.publish();
        h.frame("after");
        check(result.equals("verified") && cost.writes == 1, "未复现无信号盲区");
        return "{\"result\":" + text(result) + ",\"trace\":" + h.trace + "}";
    }

    /** 同一批坐标分次或合并核验。基准每轮重建等价作品，计时区间不包含构造和验收。 */
    private enum Strategy { FULL, TARGET, BATCH }
    private record Test(int roots, int rows, int cols, int operations) {}
    private record Run(ForestScope.Cost cost, long nanos) {}

    private static Run workload(Test size, Strategy strategy) {
        var scope = new ForestScope();
        var boards = new ArrayList<Board>();
        var expected = new ArrayList<String[][]>();
        var requests = new ArrayList<ForestScope.Request>();
        for (int n = 0; n < size.roots; n++) {
            var names = new String[size.cols];
            for (int j = 0; j < size.cols; j++) names[j] = "C" + j;
            var input = new String[size.rows][size.cols];
            for (int i = 0; i < size.rows; i++) for (int j = 0; j < size.cols; j++)
                input[i][j] = n + "-" + i + "-" + j;
            var board = new Board(new DefaultTableModel(input, names), n % 2 != 0);
            boards.add(board);
            expected.add(input);
            scope.grant(board.root, TITLES);
        }
        for (int i = 0; i < size.operations; i++) {
            int n = i % size.roots, row = 1 + i / size.roots, col = i % 2;
            var next = "next-" + i;
            requests.add(boards.get(n).request(row, col, next));
            expected.get(n)[row][col] = next;
        }
        var cost = new ForestScope.Cost();
        var plan = strategy == Strategy.FULL ? ForestScope.Plan.FULL : ForestScope.Plan.TARGET;
        long start = System.nanoTime();
        if (strategy == Strategy.BATCH) {
            check(scope.new Batch(requests, plan, cost).publish().equals("verified"), "合批检查失败");
        } else {
            for (var q : requests)
                check(scope.new Batch(List.of(q), plan, cost).publish().equals("verified"), "单项检查失败");
        }
        long elapsed = System.nanoTime() - start;
        check(cost.writes == size.operations, "基准写入数错误");
        for (int n = 0; n < size.roots; n++) {
            var b = boards.get(n);
            for (int i = 0; i < size.rows; i++) for (int j = 0; j < size.cols; j++) {
                var value = expected.get(n)[i][j];
                int display = b.table.convertColumnIndexToView(j);
                check(b.data.getValueAt(i, j) == value && b.table.getValueAt(i, display) == value,
                        "独立全量验收不符");
            }
        }
        return new Run(cost, elapsed);
    }

    /** 计数和时间分开。轮换顺序，保留全部计时原样，耗时不作为合格判据。 */
    private static List<String> benchmarks(boolean timed) {
        var output = new ArrayList<String>();
        for (var size : List.of(new Test(3, 64, 8, 8), new Test(4, 512, 16, 8))) {
            var strategies = Strategy.values();
            int count = timed ? 7 : 1;
            var samples = new long[strategies.length][count];
            var stats = new String[strategies.length];
            for (int i = timed ? -2 : 0; i < count; i++) {
                for (int k = 0; k < strategies.length; k++) {
                    int j = Math.floorMod(i + k, strategies.length);
                    var run = workload(size, strategies[j]);
                    if (i >= 0) samples[j][i] = run.nanos;
                    String cost = run.cost.json();
                    if (stats[j] == null) stats[j] = cost;
                    else check(stats[j].equals(cost), "计数不稳定");
                }
            }
            for (int j = 0; j < strategies.length; j++) {
                var sorted = samples[j].clone();
                Arrays.sort(sorted);
                output.add("{\"roots\":" + size.roots + ",\"rows\":" + size.rows + ",\"cols\":" + size.cols
                        + ",\"commands\":" + size.operations + ",\"strategy\":" + text(strategies[j].name())
                        + ",\"cost\":" + stats[j] + (timed ? ",\"nanos\":" + Arrays.toString(samples[j])
                        + ",\"median\":" + sorted[count / 2] : "") + "}");
            }
        }
        return output;
    }

    /** 执行自建试验，不启动任何操作系统窗口。 */
    private static void execute(boolean timed) {
        String trials = "";
        if (!timed) {
            var bounds = new ArrayList<String>();
            for (boolean header : List.of(false, true)) for (boolean grant : List.of(false, true))
                bounds.add(outside(header, grant));
            trials = ",\"runs\":" + matrix() + ",\"limits\":" + bounds + ",\"metadata\":" + metadata()
                    + ",\"cleanup\":" + cleanup() + ",\"nested\":" + nested() + ",\"silent\":" + silent() + ",\"pending\":"
                    + List.of(pending("disjoint"), pending("conflict"), pending("cancel"));
        }
        System.out.println("{\"headless\":true,\"jdk\":" + text(Runtime.version().toString())
                + trials + ",\"benchmarks\":" + benchmarks(timed) + "}");
    }

    public static void main(String[] args) throws Exception {
        boolean timed = args.length == 1 && args[0].equals("--bench");
        check((args.length == 0 || timed) && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "需要显式无头 JVM");
        SwingUtilities.invokeAndWait(() -> execute(timed));
    }
}
