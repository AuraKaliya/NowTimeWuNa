import java.awt.ComponentOrientation;
import java.awt.GraphicsEnvironment;
import java.awt.Rectangle;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.beans.PropertyChangeListener;
import java.io.IOException;
import java.util.Arrays;
import javax.swing.JTable;
import javax.swing.SwingUtilities;
import javax.swing.event.ChangeEvent;
import javax.swing.event.ListSelectionEvent;
import javax.swing.event.TableColumnModelEvent;
import javax.swing.event.TableColumnModelListener;
import javax.swing.table.DefaultTableColumnModel;
import javax.swing.table.DefaultTableModel;
import javax.swing.table.JTableHeader;
import javax.swing.table.TableColumn;

/** 只在专用无头 JVM 内接收有限的表头手势。原生 UI 负责命中、抓取、限宽和拖动。 */
public final class HeaderPort {
    private static final int EXTENT = 4096;
    private static HeaderPort current;
    private static long sequence;
    private final long root = ++sequence;
    private final DefaultTableModel cells;
    private final JTable table;
    private final JTableHeader header;
    private final DefaultTableColumnModel columns;
    private final TableColumn[] original;
    private final Object[][] observers;
    private final Object[] columnListeners, dataListeners;
    private JTable peer;
    private long revision, generation;
    private long[] resizes;
    private boolean intact = true;
    private final Receipt ownerEvents = new Receipt(), peerEvents = new Receipt();

    /** 正常 UI 不变，只在接收端被动计数。私有工具重新绑定时沿用同一份计数。 */
    private static final class Receipt extends MouseAdapter {
        final long[] counts = new long[3];

        /** 观察按下、拖动和释放三种实际事件。 */
        @Override public void mousePressed(MouseEvent event) { counts[0]++; }
        @Override public void mouseDragged(MouseEvent event) { counts[1]++; }
        @Override public void mouseReleased(MouseEvent event) { counts[2]++; }

        /** 不替换现有 UI 委托。 */
        void watch(JTableHeader h) {
            h.addMouseListener(this);
            h.addMouseMotionListener(this);
        }

        /** 解绑后不再从该视图接收事件。 */
        void unwatch(JTableHeader h) {
            h.removeMouseListener(this);
            h.removeMouseMotionListener(this);
        }
    }

    // preferredWidth 也会触发表头边距变化，不能据此重复计算实际位移。
    private final PropertyChangeListener resized = event -> {
        if ("width".equals(event.getPropertyName())) {
            revision++;
            resizes[((TableColumn) event.getSource()).getModelIndex()]++;
        }
    };
    private final TableColumnModelListener reordered = new TableColumnModelListener() {
        @Override public void columnMoved(TableColumnModelEvent e) {
            if (e.getFromIndex() != e.getToIndex()) revision++;
        }
        @Override public void columnAdded(TableColumnModelEvent e) { revision++; }
        @Override public void columnRemoved(TableColumnModelEvent e) { revision++; }
        @Override public void columnMarginChanged(ChangeEvent e) {}
        @Override public void columnSelectionChanged(ListSelectionEvent e) {}
    };

    /** 创建合成夹具。接入逻辑不依赖列数、初始值或应用名称。 */
    private static JTable fixture(int[] widths) {
        JTable view = new JTable(new DefaultTableModel(1, widths.length));
        configure(view);
        for (int i = 0; i < widths.length; i++) {
            TableColumn column = view.getColumnModel().getColumn(i);
            column.setWidth(widths[i]);
            column.setPreferredWidth(widths[i]);
        }
        return view;
    }

    /** 只读绑定已存在的标准表格，用户的列宽、交互模式和 UI 委托不变。 */
    private HeaderPort(JTable view) {
        table = view;
        header = view.getTableHeader();
        if (!(view.getModel() instanceof DefaultTableModel model)
                || !(view.getColumnModel() instanceof DefaultTableColumnModel layout)
                || header == null || header.getReorderingAllowed() || !header.getResizingAllowed()
                || !header.getComponentOrientation().isLeftToRight()
                || view.getAutoResizeMode() != JTable.AUTO_RESIZE_OFF
                || header.getResizingColumn() != null || view.isDisplayable())
            throw new IllegalArgumentException();
        cells = model;
        columns = layout;
        int count = columns.getColumnCount();
        original = new TableColumn[count];
        resizes = new long[count];
        observers = new Object[count][];
        for (int i = 0; i < count; i++) {
            TableColumn column = columns.getColumn(i);
            int key = column.getModelIndex();
            if (key < 0 || key >= count || original[key] != null || !column.getResizable()
                    || column.getMinWidth() != columns.getColumn(0).getMinWidth()
                    || column.getMaxWidth() != columns.getColumn(0).getMaxWidth())
                throw new IllegalArgumentException();
            original[key] = column;
        }
        for (int i = 0; i < count; i++) {
            TableColumn column = original[i];
            column.addPropertyChangeListener(resized);
            observers[i] = column.getPropertyChangeListeners();
        }
        columns.addColumnModelListener(reordered);
        ownerEvents.watch(header);
        columnListeners = columns.getColumnModelListeners();
        dataListeners = cells.getTableModelListeners();
    }

    /** 为标准表头指定内存布局，不创建窗口或本地组件句柄。 */
    private static void configure(JTable view) {
        view.setAutoResizeMode(JTable.AUTO_RESIZE_OFF);
        view.setComponentOrientation(ComponentOrientation.LEFT_TO_RIGHT);
        view.setSize(EXTENT, 100);
        JTableHeader h = view.getTableHeader();
        h.setComponentOrientation(ComponentOrientation.LEFT_TO_RIGHT);
        h.setReorderingAllowed(false);
        h.setSize(EXTENT, 32);
    }

    /** 仅投递给明确指定的表头，绝对坐标占位，不访问显示器。 */
    private static void send(JTableHeader receiver, int id, int x) {
        receiver.dispatchEvent(new MouseEvent(receiver, id, System.currentTimeMillis(),
                id == MouseEvent.MOUSE_RELEASED ? 0 : MouseEvent.BUTTON1_DOWN_MASK,
                x, receiver.getHeight() / 2, 0, 0, id == MouseEvent.MOUSE_DRAGGED ? 0 : 1,
                false, id == MouseEvent.MOUSE_DRAGGED ? MouseEvent.NOBUTTON : MouseEvent.BUTTON1));
    }

    /** 先脱离共享模型再销毁私有工具的 UI 和旧引用。取消时不伪造任何一路松手。 */
    private void detach() {
        if (peer == null) return;
        TableColumn owner = header.getResizingColumn();
        long before = revision;
        JTableHeader other = peer.getTableHeader();
        peerEvents.unwatch(other);
        peer.setColumnModel(new DefaultTableColumnModel());
        peer.setModel(new DefaultTableModel());
        peer.setTableHeader(null);
        other.setUI(null);
        other.setResizingColumn(null);
        peer = null;
        intact &= owner == header.getResizingColumn() && other.getResizingColumn() == null
                && before == revision && clean();
    }

    /** 仅在整轮重置或 EOF 时清理主端。卸下自有监听并让原表头、原表格断开旧模型。 */
    private static void dispose() {
        HeaderPort old = current;
        if (old == null) return;
        current = null;
        old.detach();
        old.ownerEvents.unwatch(old.header);
        old.columns.removeColumnModelListener(old.reordered);
        for (var c : old.original) c.removePropertyChangeListener(old.resized);
        old.table.setColumnModel(new DefaultTableColumnModel());
        old.table.setModel(new DefaultTableModel());
    }

    /** 检查原端绑定、私有工具隔离及模型监听者。解除后要求恢复原集合和原有顺序。 */
    private boolean clean() {
        if (!intact || table.isDisplayable() || header.isDisplayable() || header != table.getTableHeader()
                || header.getTable() != table || header.getColumnModel() != columns
                || table.getColumnModel() != columns || table.getModel() != cells) return false;
        for (int i = 0; i < original.length; i++) {
            TableColumn c = columns.getColumn(i);
            if (c != original[c.getModelIndex()] || !Arrays.equals(observers[i],
                    original[i].getPropertyChangeListeners())) return false;
        }
        var cl = columns.getColumnModelListeners();
        var dl = cells.getTableModelListeners();
        if (peer == null) return Arrays.equals(cl, columnListeners) && Arrays.equals(dl, dataListeners);
        JTableHeader other = peer.getTableHeader();
        return peer != table && other != header && other.getTable() == peer
                && !peer.isDisplayable() && !other.isDisplayable() && other.getUI() != header.getUI()
                && other.getColumnModel() == columns && peer.getColumnModel() == columns && peer.getModel() == cells
                && cl.length == columnListeners.length + 2 && Arrays.asList(cl).containsAll(Arrays.asList(peer, other))
                && dl.length == dataListeners.length + 1 && Arrays.asList(dl).contains(peer);
    }

    /** 返回模型列身份，不把交换后的视觉序号误认作原目标。 */
    private static int held(JTableHeader h) {
        var active = h.getResizingColumn();
        return active == null ? -1 : active.getModelIndex();
    }

    /** 直接观察当前列宽、表头几何和原生抓取状态。 */
    private String sample() {
        int n = original.length;
        int[] widths = new int[n], edges = new int[n], ids = new int[n];
        for (int i = 0; i < widths.length; i++) {
            Rectangle r = header.getHeaderRect(i);
            edges[i] = r.x + r.width;
            widths[i] = columns.getColumn(i).getWidth();
            ids[i] = columns.getColumn(i).getModelIndex();
        }
        return "{\"root\":" + root + ",\"area\":[" + header.getWidth() + "," + header.getHeight() + "]"
                + ",\"resizes\":" + Arrays.toString(resizes)
                + ",\"generation\":" + generation + ",\"minimum\":" + columns.getColumn(0).getMinWidth()
                + ",\"maximum\":" + columns.getColumn(0).getMaxWidth()
                + ",\"widths\":" + Arrays.toString(widths) + ",\"edges\":" + Arrays.toString(edges)
                + ",\"ids\":" + Arrays.toString(ids) + ",\"revision\":" + revision + ",\"bound\":" + (peer != null)
                + ",\"owner\":" + held(header) + ",\"peer\":" + (peer == null ? -1 : held(peer.getTableHeader()))
                + ",\"owner_revision\":" + (ownerEvents.counts[0] + ownerEvents.counts[2])
                + ",\"owner_events\":" + Arrays.toString(ownerEvents.counts)
                + ",\"peer_events\":" + Arrays.toString(peerEvents.counts)
                + ",\"clean\":" + clean() + "}";
    }

    /** 数字长度和范围在触及控件前校验。 */
    private static int number(String token, int low, int high) {
        if (!token.matches("-?[0-9]{1,4}")) throw new IllegalArgumentException();
        int value = Integer.parseInt(token);
        if (value < low || value > high) throw new IllegalArgumentException();
        return value;
    }

    /** 每条命令仅作用于当前进程内的测试对象。 */
    private static String execute(String line) {
        String[] part = line.split(" ", -1);
        if (part.length >= 3 && part.length <= 13 && part[0].equals("reset")) {
            int[] widths = new int[part.length-1];
            for (int i = 0; i < widths.length; i++) widths[i] = number(part[i + 1], 64, 240);
            dispose();
            current = new HeaderPort(fixture(widths));
            return current.sample();
        }
        if (current == null) return "{\"error\":\"uninitialized\"}";
        return current.command(part);
    }

    /** 只提供一组固定动作，支持以相同收件方重复按下来复现混投。 */
    private String command(String[] part) {
        if (part.length == 1) {
            switch (part[0]) {
                case "attach" -> {
                    if (peer != null) return "{\"error\":\"bound\"}";
                    generation++;
                    peer = new JTable(cells, columns);
                    configure(peer);
                    peer.getTableHeader().setSize(header.getSize());
                    peerEvents.watch(peer.getTableHeader());
                }
                case "detach" -> detach();
                case "read" -> { }
                default -> throw new IllegalArgumentException();
            }
        } else if (part.length == 3) {
            switch (part[0]) {
                case "set" -> columns.getColumn(number(part[1], 0, original.length-1)).setWidth(number(part[2], 15, 1024));
                case "swap" -> columns.moveColumn(number(part[1], 0, original.length-1), number(part[2], 0, original.length-1));
                case "user", "peer" -> {
                    int id = switch (part[1]) {
                        case "down" -> MouseEvent.MOUSE_PRESSED;
                        case "move" -> MouseEvent.MOUSE_DRAGGED;
                        case "up" -> MouseEvent.MOUSE_RELEASED;
                        default -> throw new IllegalArgumentException();
                    };
                    int x = number(part[2], -EXTENT, EXTENT);
                    JTable dest = part[0].equals("user") ? table : peer;
                    if (dest == null) return "{\"error\":\"unbound\"}";
                    send(dest.getTableHeader(), id, x);
                }
                default -> throw new IllegalArgumentException();
            }
        } else throw new IllegalArgumentException();
        return sample();
    }

    /** 限制每行大小，拒绝非 ASCII、嵌入回车和多余分隔符。允许 CRLF。 */
    private static String readLine() throws IOException {
        StringBuilder line = new StringBuilder();
        boolean invalid = false, cr = false;
        while (true) {
            int b = System.in.read();
            if (b == -1 && line.isEmpty() && !invalid && !cr) return null;
            if (b == -1 || b == '\n') return invalid ? "" : line.toString();
            if (cr || line.length() >= 64) invalid = true;
            cr = b == '\r';
            if (!cr && (b < 32 || b > 126)) invalid = true;
            if (!invalid && !cr) line.append((char) b);
        }
    }

    /** stdin 和 stdout 均为单行协议，所有组件操作都在 Swing 事件线程执行。 */
    public static void main(String[] args) throws Exception {
        if (!Boolean.getBoolean("java.awt.headless") || !GraphicsEnvironment.isHeadless() || args.length != 0)
            throw new IllegalStateException("需要无参数无头 JVM");
        while (true) {
            String line = readLine();
            if (line == null) break;
            SwingUtilities.invokeAndWait(() -> {
                try {
                    System.out.println(execute(line));
                } catch (IllegalArgumentException e) {
                    System.out.println("{\"error\":\"invalid\"}");
                } catch (RuntimeException e) {
                    System.out.println("{\"error\":\"internal\"}");
                }
                System.out.flush();
            });
        }
        SwingUtilities.invokeAndWait(HeaderPort::dispose);
    }
}
