import java.awt.AWTEvent;
import java.awt.GraphicsEnvironment;
import java.awt.Point;
import java.awt.Toolkit;
import java.util.ArrayList;
import java.util.List;
import javax.swing.SwingUtilities;

/** 独立启动和验收。宿主不持有观察器，观察器也不接收宿主对象。 */
public final class SwingRootProbe {
    private static void check(boolean ok, String problem) {
        if (!ok) throw new IllegalStateException(problem);
    }

    private static int registrations() {
        return Toolkit.getDefaultToolkit().getAWTEventListeners(AWTEvent.CONTAINER_EVENT_MASK).length;
    }

    /** 在给定根清单中按实验的目标编号和根内坐标发起请求。 */
    private static String run(String mode, String expected, boolean blind) {
        int original = registrations();
        var h = new SwingRootHost();
        boolean reverse = mode.equals("reverse");
        if (mode.equals("all_late")) h.start(false);
        if (mode.startsWith("missed_") || mode.startsWith("wake_")) {
            h.addHidden();
            h.share(mode.endsWith("title"));
        }
        var permission = mode.equals("structure") ? ForestScope.Access.STRUCTURE : ForestScope.Access.READ_NAMES;
        String status, initial, latest;
        int selected = 0;
        var cost = new ForestScope.Cost();
        var trace = new ArrayList<String>();
        boolean sideEffect;
        try (var observer = new SwingRoots(permission)) {
            check(registrations() == original + 1, "未注册观察器");
            if (!mode.equals("all_late")) h.start(reverse);
            if (mode.startsWith("early_") || mode.startsWith("reused_")) h.addHidden();
            if (mode.startsWith("early_")) h.share(mode.endsWith("title"));
            var refs = observer.catalog();
            initial = observer.stats();
            trace.add(h.sample().json());
            SwingRoots.Job job = null;
            status = "no_target";
            if (!refs.isEmpty()) {
                var root = refs.get(reverse ? 1 : 0);
                selected = root.number;
                try {
                    job = observer.prepare(root, new Point(44, 58), "peer", cost);
                } catch (ForestScope.Denied rejected) {
                    status = rejected.getMessage();
                }
            }
            if (job != null) {
                h.changeUser("user");
                if (mode.startsWith("late_") || mode.equals("extra")) h.addHidden();
                if (mode.startsWith("late_") || mode.startsWith("reused_") || mode.startsWith("model_"))
                    h.share(mode.endsWith("title"));
                if (mode.startsWith("wake_")) h.wakeHidden();
                if (mode.startsWith("gap_")) {
                    // 仅在独立负例中临时移除自己的观察器，其他监听保持不动。
                    var toolkit = Toolkit.getDefaultToolkit();
                    toolkit.removeAWTEventListener(observer);
                    h.addHidden();
                    h.share(mode.endsWith("title"));
                    toolkit.addAWTEventListener(observer, AWTEvent.CONTAINER_EVENT_MASK);
                }
                switch (mode) {
                    case "changed_back" -> h.restoreTarget();
                    case "rebind", "detached" -> h.detach(mode.equals("rebind"));
                    case "primary_edit", "side_edit" -> h.beginEdit(mode.equals("primary_edit"));
                    case "lost" -> Toolkit.getDefaultToolkit().removeAWTEventListener(observer);
                    case "cancel" -> job.close();
                    default -> {}
                }
            }
            var before = h.sample();
            trace.add(before.json());
            if (job != null) {
                status = job.publish();
                check(job.publish().equals("spent"), "请求被重用");
            }
            var after = h.sample();
            trace.add(after.json());
            latest = observer.stats();
            check(status.equals(expected), mode + " " + status + " expected " + expected + " " + latest);
            sideEffect = !before.other().equals(after.other()) || !before.name().equals(after.name());
            check(sideEffect == blind && before.display().equals(after.display()), mode + " 根外检测不符");
            if (status.equals("verified")) {
                check(after.target().equals("peer") && after.user().equals("user") && cost.writes == 1,
                        mode + " 实际目标错误");
                if (blind) check((mode.endsWith("title") ? after.name() : after.other()).equals("peer"), "漏报错位");
            } else check(before.equals(after) && cost.writes == 0, mode + " 停止前已有更改");
            h.finishEdit();
            if (job != null) {
                h.changeUser("continued");
                check(h.sample().target().equals(after.target()), "原端续写受影响");
            }
            trace.add(h.sample().json());
        }
        check(h.listeners() == 1 && registrations() == original, "生命周期未恢复");
        String outcome = sideEffect ? "collateral_change" : cost.writes == 0 ? "no_write" : "fixture_verified";
        return "{\"mode\":\"" + mode + "\",\"selected\":" + selected + ",\"result\":\"" + status
                + "\",\"outcome\":\"" + outcome + "\",\"otherChanged\":" + sideEffect + ",\"first\":" + initial + ",\"last\":" + latest
                + ",\"cost\":" + cost.json() + ",\"trace\":" + trace + "}";
    }

    private static List<String> matrix() {
        var rows = new ArrayList<String>();
        for (String mode : List.of("independent", "reverse", "extra", "side_edit"))
            rows.add(run(mode, "verified", false));
        for (String when : List.of("early", "late", "reused", "wake")) {
            rows.add(run(when + "_row", "shared_row", false));
            rows.add(run(when + "_title", "column_identifier", false));
        }
        for (String when : List.of("missed", "model", "gap")) {
            rows.add(run(when + "_row", "verified", true));
            rows.add(run(when + "_title", "verified", true));
        }
        rows.add(run("primary_edit", "editing", false));
        rows.add(run("changed_back", "target_touched", false));
        rows.add(run("structure", "name_read_not_granted", false));
        rows.add(run("rebind", "topology_changed", false));
        rows.add(run("detached", "unbound_component", false));
        rows.add(run("cancel", "spent", false));
        rows.add(run("lost", "observer_lost", false));
        rows.add(run("all_late", "no_target", false));
        return rows;
    }

    /** 观察退出时未知模型监听仍在。只允许重试卸载，旧请求和旧根都不可再用。 */
    private static String lifetime() {
        int before = registrations();
        var host = new SwingRootHost();
        var cost = new ForestScope.Cost();
        var session = new SwingRoots(ForestScope.Access.READ_NAMES);
        host.start(false);
        var ref = session.catalog().getFirst();
        var point = new Point(44, 58);
        var job = session.prepare(ref, point, "peer", cost);
        String deferred, stale;
        int retained;
        host.extraListener(true);
        try {
            session.close();
            throw new IllegalStateException("漏报未完成清理");
        } catch (ForestScope.Denied e) {
            deferred = e.getMessage();
            retained = host.listeners();
            check(deferred.equals("cleanup_pending") && retained == 3 && registrations() == before, "未报告延迟清理");
        } finally {
            host.extraListener(false);
            session.close();
        }
        session.close();
        String cancelled = job.publish();
        check(host.listeners() == 1 && registrations() == before && cancelled.equals("spent"),
                "残留监听或请求被重新执行");
        try (var next = new SwingRoots(ForestScope.Access.READ_NAMES)) {
            var other = new SwingRootHost();
            other.start(false);
            check(next.catalog().getFirst().number == ref.number, "没有重现相同编号");
            next.prepare(ref, point, "peer", cost);
            throw new IllegalStateException("接受了旧根引用");
        } catch (ForestScope.Denied e) {
            stale = e.getMessage();
            check(stale.equals("stale_root"), "跨期根引用未失效");
        }
        check(cost.writes == 0 && registrations() == before && host.sample().target().equals("M-one"),
                "取消请求误写");
        return "{\"writes\":" + cost.writes + ",\"modelListeners\":" + host.listeners()
                + ",\"observerDelta\":" + (registrations() - before) + ",\"retained\":" + retained
                + ",\"deferred\":\"" + deferred + "\",\"cancelled\":\"" + cancelled + "\",\"stale\":\"" + stale + "\"}";
    }

    /** 只测独立宿主的同等组装工作。无监听一侧不参与关系核验。 */
    private static long build(int count, SwingRootHost h) {
        long start = System.nanoTime();
        h.start(false);
        h.extend(count - 2);
        return System.nanoTime() - start;
    }

    /** 交替基线与观测组顺序。首次建册、缓存读取、目标准备、提交及卸载分别计时。 */
    private static String timed(int count, boolean first) {
        int old = registrations();
        var baseline = new SwingRootHost();
        var h = new SwingRootHost();
        long plain = first ? build(count, baseline) : 0;
        long start = System.nanoTime();
        var observer = new SwingRoots(ForestScope.Access.READ_NAMES);
        long setup = System.nanoTime() - start;
        long assembly, initial, cached, prepare, publish;
        String stats;
        var cost = new ForestScope.Cost();
        int queries = 256;
        try (observer) {
            assembly = build(count, h);
            start = System.nanoTime();
            var roots = observer.catalog();
            initial = System.nanoTime() - start;
            check(roots.size() == count, "根发现不全");
            start = System.nanoTime();
            for (int i = 0; i < queries; i++) check(observer.catalog() == roots, "缓存失效");
            cached = System.nanoTime() - start;
            start = System.nanoTime();
            var job = observer.prepare(roots.getFirst(), new Point(44, 58), "peer", cost);
            prepare = System.nanoTime() - start;
            h.changeUser("user");
            start = System.nanoTime();
            String status = job.publish();
            publish = System.nanoTime() - start;
            stats = observer.stats();
            check(status.equals("verified") && h.sample().target().equals("peer")
                    && h.sample().user().equals("user"), "基准提交未核实");
            start = System.nanoTime();
        }
        long close = System.nanoTime() - start;
        if (!first) plain = build(count, baseline);
        check(registrations() == old && h.listeners() == 1 && baseline.sample().target().equals("M-one"),
                "基准资源状态不符");
        return "{\"roots\":" + count + ",\"plainFirst\":" + first + ",\"plain\":" + plain
                + ",\"observed\":" + assembly + ",\"setup\":" + setup + ",\"initial\":" + initial
                + ",\"queries\":" + queries + ",\"cached\":" + cached + ",\"prepare\":" + prepare
                + ",\"publish\":" + publish + ",\"close\":" + close + ",\"observer\":" + stats
                + ",\"cost\":" + cost.json() + "}";
    }

    private static List<String> benchmark() {
        var values = new ArrayList<String>();
        for (int count : List.of(4, 24)) {
            for (int i = -4; i < 12; i++) {
                String value = timed(count, (i & 1) == 0);
                if (i >= 0) values.add(value);
            }
        }
        return values;
    }

    private static void execute(boolean timed) {
        var warm = new SwingRootHost();
        warm.start(false);
        warm.changeUser("warm");
        String output = timed ? "\"nanos\":" + benchmark()
                : "\"verifiedScope\":\"discovered_roots\",\"runs\":" + matrix() + ",\"lifetime\":" + lifetime();
        System.out.println("{\"headless\":true,\"jdk\":\"" + Runtime.version() + "\"," + output + "}");
    }

    public static void main(String[] args) throws Exception {
        boolean timed = args.length == 1 && args[0].equals("--bench");
        check((args.length == 0 || timed) && Boolean.getBoolean("java.awt.headless") && GraphicsEnvironment.isHeadless(),
                "需要显式无头 JVM");
        SwingUtilities.invokeAndWait(() -> execute(timed));
    }
}
