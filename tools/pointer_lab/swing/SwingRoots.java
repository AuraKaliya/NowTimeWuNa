import java.awt.AWTEvent;
import java.awt.Component;
import java.awt.Point;
import java.awt.Toolkit;
import java.awt.event.AWTEventListener;
import java.awt.event.AWTEventListenerProxy;
import java.awt.event.ContainerEvent;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import javax.swing.JPanel;
import javax.swing.JTable;
import javax.swing.JViewport;
import javax.swing.SwingUtilities;

/** 自建无头 JVM 的诊断观察器。只记录 AWT 容器事件，不订阅鼠标、键盘或焦点。 */
final class SwingRoots implements AWTEventListener, AutoCloseable {
    private static final long MASK = AWTEvent.CONTAINER_EVENT_MASK;
    private final Toolkit toolkit;
    private final ForestScope scope = new ForestScope();
    private final ForestScope.Access access;
    private final IdentityHashMap<Component, Boolean> seen = new IdentityHashMap<>();
    private final List<Component> candidates = new ArrayList<>();
    private final LinkedHashMap<Ref, JPanel> roots = new LinkedHashMap<>();
    private List<Ref> catalog = List.of();
    private boolean dirty, closed;
    private volatile boolean interrupted;
    private int serial, removals, events, rebuilds;
    private Job current;

    /** 编号仅用于展示。对象身份绑定此次观察期，调用方拿不到宿主面板。 */
    static final class Ref {
        final int number;
        private Ref(int id) { number = id; }
        @Override public String toString() { return Integer.toString(number); }
    }

    SwingRoots(ForestScope.Access access) {
        require(Boolean.getBoolean("java.awt.headless") && java.awt.GraphicsEnvironment.isHeadless()
                && SwingUtilities.isEventDispatchThread(), "headless");
        this.access = access;
        toolkit = Toolkit.getDefaultToolkit();
        toolkit.addAWTEventListener(this, MASK);
    }

    private static void require(boolean ok, String error) {
        if (!ok) throw new ForestScope.Denied(error);
    }

    /** 只在独立实验中使用。未知的父级不按可授权的面板处理。 */
    private static boolean tracked(Component c) {
        return c.getClass() == JPanel.class || c.getClass() == JTable.class || c.getClass() == JViewport.class;
    }

    /** 回调时控件可能还没构造完成，不能在树锁内读取模型或向宿主发送请求。 */
    private void note(Component c) {
        if (tracked(c) && seen.put(c, true) == null) {
            candidates.add(c);
            dirty = true;
        }
    }

    @Override public void eventDispatched(AWTEvent event) {
        if (!SwingUtilities.isEventDispatchThread()) {
            interrupted = true;
            return;
        }
        if (closed || !(event instanceof ContainerEvent e)) return;
        if (e.getClass() != ContainerEvent.class || e.getContainer() == null || e.getChild() == null) {
            interrupted = true;
            return;
        }
        events++;
        note(e.getContainer());
        note(e.getChild());
        if (tracked(e.getChild())) {
            dirty = true;
            if (e.getID() == ContainerEvent.COMPONENT_REMOVED) removals++;
        }
    }

    /** 不把监听已经安装等同于它始终在场。明确观察到丢失后，本会话不恢复写权限。 */
    private void checkObserver() {
        require(!closed && SwingUtilities.isEventDispatchThread(), "closed");
        int matches = 0;
        for (var l : toolkit.getAWTEventListeners(MASK)) {
            if (l == this || l instanceof AWTEventListenerProxy p && p.getListener() == this) matches++;
        }
        if (matches != 1) interrupted = true;
        require(!interrupted, "observer_lost");
    }

    /** 仅将顶层原生面板交给原有检查器。孤立表格无法可靠归属时禁止继续。 */
    private void refresh() {
        checkObserver();
        if (!dirty) return;
        rebuilds++;
        var present = new IdentityHashMap<JPanel, Boolean>();
        var ordered = new ArrayList<JPanel>();
        for (Component c : candidates) {
            Component top = c;
            while (top.getParent() != null) {
                top = top.getParent();
                require(tracked(top), "unsupported_parent");
            }
            require(top.getClass() == JPanel.class, "unbound_component");
            var root = (JPanel) top;
            if (present.put(root, true) == null) ordered.add(root);
        }
        var previous = new IdentityHashMap<JPanel, Ref>();
        for (var entry : roots.entrySet()) {
            if (present.containsKey(entry.getValue())) previous.put(entry.getValue(), entry.getKey());
            else scope.revoke(entry.getValue());
        }
        roots.clear();
        for (var root : ordered) {
            Ref ref = previous.get(root);
            if (ref == null) {
                scope.grant(root, access);
                ref = new Ref(++serial);
            }
            roots.put(ref, root);
        }
        catalog = List.copyOf(roots.keySet());
        dirty = false;
    }

    /** 返回候选引用，不能从数量反推观察已覆盖全部模型。 */
    List<Ref> catalog() { refresh(); return catalog; }

    /** 交给上轮检查器做实际命中、写前关系核验、原生变更监听和结果回读。 */
    Job prepare(Ref ref, Point hit, String value, ForestScope.Cost cost) {
        refresh();
        require(current == null && roots.containsKey(ref), "stale_root");
        var request = new ForestScope.Request(roots.get(ref), hit, value);
        var batch = scope.new Batch(List.of(request), ForestScope.Plan.TARGET, cost);
        current = new Job(batch);
        return current;
    }

    final class Job implements AutoCloseable {
        private ForestScope.Batch batch;
        private final int epoch = removals;

        private Job(ForestScope.Batch batch) { this.batch = batch; }

        /** 新增独立根可继续，脱离或重新挂接则保守地使本次定位失效。 */
        String publish() {
            if (current != this) return "spent";
            try {
                refresh();
                if (epoch != removals) return "topology_changed";
                return batch.publish();
            } catch (ForestScope.Denied e) {
                return e.getMessage();
            } finally {
                close();
            }
        }

        @Override public void close() {
            if (batch == null) return;
            batch.close();
            require(batch.finishCleanup(), "cleanup_pending");
            batch = null;
            if (current == this) current = null;
        }
    }

    /** 计数不读取宿主数据。 */
    String stats() {
        return "{\"events\":" + events + ",\"removals\":" + removals + ",\"rebuilds\":" + rebuilds
                + ",\"components\":" + candidates.size() + ",\"catalog\":" + catalog + "}";
    }

    /** 生命周期限制在本轮专用宿主，不保留进程全局清单。 */
    @Override public void close() {
        require(SwingUtilities.isEventDispatchThread(), "thread");
        if (!closed) {
            closed = true;
            toolkit.removeAWTEventListener(this);
            for (var panel : roots.values()) scope.revoke(panel);
            roots.clear();
            catalog = List.of();
            candidates.clear();
            seen.clear();
        }
        // 仅第一次关闭需要注销容器观察。若模型监听暂不可卸载，后续关闭只重试清理。
        if (current != null) current.close();
    }
}
