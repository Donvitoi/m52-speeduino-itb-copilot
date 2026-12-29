package m52copilot;

import com.efiAnalytics.plugin.ecu.ControllerAccess;
import com.efiAnalytics.plugin.ecu.ControllerParameter;
import com.efiAnalytics.plugin.ecu.OutputChannelClient;
import com.efiAnalytics.plugin.ecu.servers.ControllerParameterServer;
import com.efiAnalytics.plugin.ecu.servers.OutputChannelServer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;
import java.util.function.LongSupplier;
import javax.swing.SwingUtilities;

/**
 * TunerStudio seen as an {@link Ecu}. TunerStudio keeps the serial port; this class only uses its published plugin
 * interface, sends Burn only on explicit operator command ({@link #burn()}), and marshals writes onto Swing's EDT
 * using bounded {@code invokeLater} + {@link CompletableFuture#get(long, TimeUnit)} guarded by {@code openEpoch} so
 * closing the window can never deadlock.
 */
final class TsEcu implements Ecu, OutputChannelClient {
    private static final int REQUIRED = 9;
    private static final long EDT_TIMEOUT_MS = 1500L;
    static LongSupplier clock = System::nanoTime;

    final String config;
    final List<String> missing = new ArrayList<>();
    volatile int layout;                        // bit 0: transposed, bit 1: load rows upside down
    private final ControllerAccess access;
    private final ControllerParameterServer params;
    private final OutputChannelServer channels;
    private final Set<String> names;
    private volatile Map<String, Integer> index = new HashMap<>();
    private final double[] value = new double[Frame.CHANNELS.length], offset = new double[value.length];
    private final boolean[] seen = new boolean[value.length], ever = new boolean[value.length];
    private final long origin = clock.getAsLong();
    private long first, asked, since;
    private volatile long touched;
    private volatile boolean open, replay;
    private final AtomicInteger openEpoch = new AtomicInteger(), writeEpoch = new AtomicInteger();
    private volatile String trouble = "";
    private boolean inside;                     // EDT only: a step that started before close may finish
    private int got;
    private Consumer<Frame> sink = f -> { };

    TsEcu(ControllerAccess access) throws Exception {
        String[] all = access.getEcuConfigurationNames();
        if (all == null || all.length == 0) throw new IllegalStateException("Nenhum projeto aberto no TunerStudio.");
        config = all[0];
        this.access = access;
        params = access.getControllerParameterServer();
        channels = access.getOutputChannelServer();
        names = new HashSet<>(Arrays.asList(params.getParameterNames(config)));
        for (String k : new String[] {"veTable", "rpmBins", "fuelLoadBins"}) {
            if (!names.contains(k)) throw new IllegalStateException("O projeto não tem " + k + ". Use a definição speeduino_m52_adv.ini.");
        }
    }

    private FirmwareCaps detectCaps() {
        try {
            if (names.contains("m52FwTarget")) {
                FirmwareCaps c = FirmwareCaps.parse(option("m52FwTarget"));
                if (c.known()) return c;
            }
            Set<String> have = new HashSet<>(Arrays.asList(channels.getOutputChannels(config)));
            if (have.contains("m52StatusFlags2")) return FirmwareCaps.V3_1_STM32;
            if (names.contains("m52ItbLoadEnable")) return FirmwareCaps.V3_0_AVR;
        } catch (Exception ignored) {
        }
        return FirmwareCaps.UNKNOWN;
    }

    @Override public FirmwareCaps caps() { return detectCaps(); }

    boolean same(ControllerAccess access) {
        String[] all = access.getEcuConfigurationNames();
        return all != null && all.length > 0 && config.equals(all[0])
                && access.getControllerParameterServer() == params
                && access.getOutputChannelServer() == channels;
    }

    void connect(Consumer<Frame> to) throws Exception {
        sink = to;
        missing.clear();
        Map<String, Integer> found = new HashMap<>();
        Set<String> have = new HashSet<>(Arrays.asList(channels.getOutputChannels(config)));
        for (int i = 0; i < value.length; i++) {
            String n = Frame.CHANNELS[i][0];
            if ((n.equals("coolant") || n.equals("iat")) && have.contains(n + "Raw")) {
                n += "Raw";
                offset[i] = -40;
            }
            if (!have.contains(n)) {
                missing.add(n);
                if (i < REQUIRED) throw new IllegalStateException("O projeto não publica o canal " + n + ".");
                continue;
            }
            found.put(n, i);
        }
        channels.unsubscribe(this);
        synchronized (value) {
            got = 0;
            since = 0;
            Arrays.fill(seen, false);
            Arrays.fill(ever, false);
            index = found;
        }
        for (String n : found.keySet()) channels.subscribe(config, n, this);
        openEpoch.incrementAndGet();
        open = true;
    }

    void disconnect() {
        open = false;
        openEpoch.incrementAndGet();
        channels.unsubscribe(this);
        sink = f -> { };
    }

    @Override public void setCurrentOutputChannelValue(String name, double v) {
        Integer i = index.get(name);
        if (i == null) return;
        synchronized (value) {
            if (seen[i]) flush();
            long t = clock.getAsLong();
            if (got == 0) first = t;
            if (since == 0) since = t;
            touched = t;
            value[i] = v + offset[i];
            seen[i] = true;
            ever[i] = true;
            if (++got == index.size()) flush();
        }
    }

    @Override public void tick() {
        synchronized (value) {
            if (got > 0 && clock.getAsLong() - touched > 12_000_000L) flush();
        }
        long t = clock.getAsLong();
        if (t - asked > 1_000_000_000L) {
            asked = t;
            ask(t);
        }
    }

    private void ask(long t) {
        StringBuilder lacking = new StringBuilder();
        boolean flowing = online();
        if (flowing && t - since > 1_000_000_000L) for (Map.Entry<String, Integer> e : index.entrySet()) {
            int i = e.getValue();
            boolean have;
            synchronized (value) { have = ever[i]; }
            if (have) continue;
            try {
                double v = access.evaluateExpression(config, e.getKey());
                if (!Double.isNaN(v)) synchronized (value) {
                    if (!ever[i]) value[i] = v + offset[i];
                    ever[i] = true;
                    have = true;
                }
            } catch (Exception | LinkageError x) {
                // named below if required
            }
            if (!have && i < REQUIRED) lacking.append(lacking.length() > 0 ? ", " : "").append(e.getKey());
        }
        trouble = lacking.length() == 0 ? "" : "O TunerStudio não enviou: " + lacking;
        boolean offline = false;
        if (flowing) try {
            offline = !access.isOnline();
        } catch (Exception | LinkageError x) {
            // host without online status assumed connected
        }
        replay = offline;
    }

    @Override public String trouble() { return online() ? trouble : ""; }

    @Override public boolean replay() { return replay; }

    private void flush() {
        got = 0;
        Arrays.fill(seen, false);
        for (int i = 0; i < REQUIRED; i++) if (!ever[i]) return;
        Frame f = new Frame();
        f.t = (first - origin) / 1e9;
        for (int i = 0; i < value.length; i++) if (ever[i]) f.set(i, value[i]);
        sink.accept(f);
    }

    @Override public boolean online() { return touched != 0 && clock.getAsLong() - touched < 1_500_000_000L; }

    @Override public boolean canBurn() { return true; }

    @Override public boolean hasBurnPending() {
        Integer i = index.get("burnPending");
        if (i == null) return false;
        synchronized (value) {
            return ever[i];
        }
    }

    @Override public void burn() throws Exception {
        if (!online()) throw new IllegalStateException("ECU offline: não é possível enviar Burn.");
        write(() -> access.sendBurnCommand(config));
    }

    @Override public boolean has(String k) { return names.contains(k); }

    private ControllerParameter get(String k) throws Exception {
        ControllerParameter p = params.getControllerParameter(config, k);
        if (p == null) throw new IllegalStateException("TunerStudio não devolveu " + k + ".");
        return p;
    }

    private double[][] raw(String k) throws Exception {
        double[][] a = get(k).getArrayValues();
        if (a == null || a.length == 0) throw new IllegalStateException(k + " veio vazia do TunerStudio.");
        return Grid.copy(a);
    }

    private static double[][] turn(double[][] a, int layout, boolean back) {
        double[][] r = a;
        for (int step = 0; step < 2; step++) {
            boolean flip = step == 0 ^ back;
            if (flip && (layout & 2) != 0) {
                double[][] t = new double[r.length][];
                for (int i = 0; i < r.length; i++) t[i] = r[r.length - 1 - i];
                r = t;
            } else if (!flip && (layout & 1) != 0) {
                double[][] t = new double[r[0].length][r.length];
                for (int i = 0; i < r.length; i++) for (int j = 0; j < r[0].length; j++) t[j][i] = r[i][j];
                r = t;
            }
        }
        return Grid.copy(r);
    }

    private static final int FLIP_POINTS = 25;

    @Override public int orient(List<Frame> recent) throws Exception {
        if (recent == null || recent.size() < points()) return 0;
        double rMin = Double.POSITIVE_INFINITY, rMax = Double.NEGATIVE_INFINITY;
        double lMin = Double.POSITIVE_INFINITY, lMax = Double.NEGATIVE_INFINITY;
        for (Frame f : recent) {
            if (f.rpm < rMin) rMin = f.rpm;
            if (f.rpm > rMax) rMax = f.rpm;
            if (f.load < lMin) lMin = f.load;
            if (f.load > lMax) lMax = f.load;
        }
        if (rMax - rMin < 300 && lMax - lMin < 10) return 0;
        double[][] a = raw("veTable");
        int best = -1, top = 0, second = 0;
        for (int m = 0; m < 4; m++) {
            Grid g = new Grid(array("rpmBins"), array("fuelLoadBins"), turn(a, m, false));
            int ok = 0;
            for (Frame f : recent) if (Math.abs(g.q8(f.rpm, f.load) - f.ve1) <= 1) ok++;
            if (ok > top) {
                second = top;
                top = ok;
                best = m;
            } else second = Math.max(second, ok);
        }
        if (best < 0 || top < .85 * recent.size() || top - second < .20 * recent.size()) return 0;
        if (best == layout) return 1;
        if (recent.size() < FLIP_POINTS) return 0;
        layout = best;
        return 2;
    }

    @Override public int points() { return 10; }

    @Override public double[][] table(String k) throws Exception { return turn(raw(k), layout, false); }

    @Override public double[] array(String k) throws Exception {
        double[][] a = raw(k);
        double[] r = new double[a.length * a[0].length];
        for (int i = 0; i < r.length; i++) r[i] = a[i / a[0].length][i % a[0].length];
        return r;
    }

    @Override public double scalar(String k) throws Exception { return get(k).getScalarValue(); }

    private static String clean(Object s) { return s == null ? "?" : s.toString().replace("\"", "").trim(); }

    @Override public String option(String k) throws Exception { return clean(get(k).getStringValue()); }

    @Override public void cancelPending() { writeEpoch.incrementAndGet(); }

    /** One write guarded by openEpoch + writeEpoch; cannot land after disconnect, disarm, or timeout unless inside an already-started atomic block. */
    private void write(Step task) throws Exception {
        final int epoch = openEpoch.get();
        final int wEpoch = writeEpoch.get();
        swing(() -> {
            if ((!open || openEpoch.get() != epoch || writeEpoch.get() != wEpoch) && !inside) throw new IllegalStateException("janela fechada ou escrita cancelada");
            task.run();
        });
    }

    /** All writes inside run in one bounded EDT task so closing the window cannot split them or deadlock. */
    @Override public void atomic(boolean evenClosed, Step all) throws Exception {
        final int epoch = openEpoch.get();
        final int wEpoch = writeEpoch.get();
        swing(() -> {
            if (!evenClosed && (!open || openEpoch.get() != epoch || writeEpoch.get() != wEpoch)) throw new IllegalStateException("janela fechada ou escrita cancelada");
            inside = true;
            try {
                all.run();
            } finally {
                inside = false;
            }
        });
    }

    private void swing(Step w) throws Exception {
        if (SwingUtilities.isEventDispatchThread()) {
            w.run();
            return;
        }
        final AtomicBoolean cancelled = new AtomicBoolean(false);
        final AtomicBoolean started = new AtomicBoolean(false);
        CompletableFuture<Void> done = new CompletableFuture<>();
        SwingUtilities.invokeLater(() -> {
            if (cancelled.get()) return;
            started.set(true);
            try {
                w.run();
                done.complete(null);
            } catch (Throwable e) {
                done.completeExceptionally(e);
            }
        });
        try {
            done.get(EDT_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            cancelled.set(true);
            writeEpoch.incrementAndGet();
            String msg = "interface do TunerStudio ocupada (timeout " + EDT_TIMEOUT_MS + " ms)";
            if (started.get()) throw new Ecu.MaybeSentException(msg, e);
            throw new IllegalStateException(msg, e);
        } catch (ExecutionException e) {
            Throwable cause = e.getCause();
            if (cause instanceof Exception) throw (Exception) cause;
            if (cause instanceof Error) throw (Error) cause;
            throw new RuntimeException(cause);
        }
    }

    @Override public void setTable(String k, double[][] v) throws Exception { write(() -> params.updateParameter(config, k, turn(v, layout, true))); }

    @Override public void setArray(String k, double[] v) throws Exception {
        double[][] a = raw(k);
        if (a.length * a[0].length != v.length) throw new IllegalStateException(k + " tem outro tamanho.");
        for (int i = 0; i < v.length; i++) a[i / a[0].length][i % a[0].length] = v[i];
        write(() -> params.updateParameter(config, k, a));
    }

    @Override public void setScalar(String k, double v) throws Exception { write(() -> params.updateParameter(config, k, v)); }

    @Override public void setOption(String k, String v) throws Exception {
        String exact = v;
        List<?> options = get(k).getOptionDescriptions();
        if (options != null) for (Object o : options) if (clean(o).equals(v)) exact = o.toString();
        String send = exact;
        write(() -> params.updateParameter(config, k, send));
    }

    @Override public String label() { return config; }
}
