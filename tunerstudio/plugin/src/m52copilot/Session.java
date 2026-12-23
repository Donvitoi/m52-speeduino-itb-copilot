package m52copilot;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.function.Consumer;

/**
 * Owns one {@link Tuner} on a single worker thread. The screen only reads immutable snapshots and posts commands, so a slow TunerStudio
 * call can never freeze or deadlock the user interface.
 */
final class Session {
    enum Kind { LIVE, PRACTICE, LOG }

    /** Everything the screen draws. Never modified after publication. */
    static final class View {
        Kind kind;
        String source = "", hold = "", reason = "", task = "";
        Frame frame;
        double[] rpm, load, now, base, wanted, need, sd, seconds, lean;
        boolean[] settled;
        int[] region;
        boolean armed, live, verified, proven, learning, itb, connected, track, finished, revert;
        int writes, pending, limit, edited, next = -1, spike = -1, reboots, phase;
        double stoich, rate, minutes, steady, played;
        int stabs;                          // quick pedal openings measured with the present transient settings
        boolean replay;
        Pedal pedal = Pedal.LINEAR;         // turns the TPS the ECU reports into real pedal travel
        double[][] trail = {};
        SwitchFinder.Result[] knee;
        List<List<Guide.Goal>> goals;
        List<Tuner.Event> events;
        int[][] progress;

        /** The real engine is turning as far as the last record tells: settings must not be changed. Losing the link does not stop it. */
        boolean turning() { return kind == Kind.LIVE && frame != null && frame.rpm > 0; }
    }

    final Kind kind;
    final Tuner tuner;
    final Guide guide;
    volatile View view;
    volatile Consumer<String> voice = s -> { };
    volatile double speed = 6;
    volatile int focus = -1;                // phase on screen; the virtual driver practises what it asks for
    volatile boolean paused;

    private final ConcurrentLinkedQueue<Frame> frames = new ConcurrentLinkedQueue<>();
    private final ConcurrentLinkedQueue<Runnable> commands = new ConcurrentLinkedQueue<>();
    private final Simulator sim;
    private final LogFile log;
    private final ArrayList<double[]> trail = new ArrayList<>();
    private volatile boolean stop, asleep;
    private long lastFrame, slow, watch;
    private double rate, steady;
    private int count, position;
    private SwitchFinder.Result[] knee;
    private List<List<Guide.Goal>> goals;
    private List<Object[]> undoSettings = new ArrayList<>();
    private final Thread thread;

    Session(Kind kind, Ecu ecu) throws Exception {
        this.kind = kind;
        tuner = new Tuner(ecu);
        guide = new Guide(tuner);
        sim = ecu instanceof Simulator ? (Simulator) ecu : null;
        log = ecu instanceof LogFile ? (LogFile) ecu : null;
        tuner.trackMode = kind == Kind.PRACTICE;
        slowWork();
        publish();
        thread = new Thread(this::loop, "m52-copilot");
        thread.setDaemon(true);
    }

    void start() { thread.start(); }

    void stop() { stop = true; }

    /** Window closed: stop acting, keep what was learnt for when it opens again. */
    void sleep() {
        post("Fechar", () -> { if (tuner.armed) tuner.disarm(now(), "Janela fechada: acerto desligado."); });
        asleep = true;
    }

    void wake() {
        frames.clear();
        asleep = false;
    }

    void feed(Frame f) { if (!asleep && frames.size() < 400) frames.add(f); }

    /** Runs on the worker; failures become events instead of being lost. */
    void post(String what, Ecu.Step c) {
        commands.add(() -> {
            try {
                c.run();
            } catch (Exception e) {
                tuner.event(now(), Tuner.Level.WARN, what + ": " + e.getMessage());
            }
            slowWork();
            publish();
        });
    }

    double now() { return tuner.last == null ? 0 : tuner.last.t; }

    private boolean connected() { return kind != Kind.LIVE || lastFrame != 0 && System.nanoTime() - lastFrame < 1_500_000_000L; }

    /** Settings only change with the engine stopped. Silence on the line proves nothing: the last record must say 0 RPM. */
    private void parked() {
        if (kind == Kind.LIVE && (tuner.last == null ? tuner.ecu.online() : tuner.last.rpm > 0)) throw new IllegalStateException("desligue o motor e deixe só a chave ligada.");
    }

    /** Writes reviewed settings as one step: afterwards either all of them are in the tune or none is. */
    void apply(String title, List<Guide.Change> changes) {
        post(title, () -> {
            parked();
            List<Object[]> next = new ArrayList<>();
            for (Guide.Change c : changes) {
                if (kind == Kind.LIVE && c.value instanceof double[][] && !tuner.proven) throw new IllegalStateException("ligue o motor uma vez antes, para eu conferir a tabela com a ECU.");
                next.add(new Object[] {c.name, c.value});
            }
            if (tuner.armed) tuner.disarm(now(), "Ajustes novos: acerto desligado.");
            boolean linked = kind != Kind.LIVE || tuner.ecu.online();
            swap(next);
            tuner.event(now(), Tuner.Level.INFO, title + ": " + changes.size() + (linked ? " ajuste(s) na RAM. Confira no TunerStudio e faça Burn parado." : " ajuste(s) no tune aberto. A ECU não está conectada: envie o tune ao conectar."));
        });
    }

    void revertSettings() {
        post("Reverter ajustes", () -> {
            parked();
            int n = undoSettings.size();
            swap(undoSettings);
            undoSettings = new ArrayList<>();
            tuner.event(now(), Tuner.Level.INFO, n + " ajuste(s) voltaram ao valor anterior.");
        });
    }

    /** Puts {name, value} pairs into the tune. If one is refused or does not stick, everything goes back and the caller gets the reason. */
    private void swap(List<Object[]> next) throws Exception {
        Ecu e = tuner.ecu;
        List<Object[]> old = new ArrayList<>(), before = undoSettings;
        for (Object[] o : next) old.add(0, new Object[] {o[0], get(e, (String) o[0], o[1])});
        undoSettings = old;                 // from the first write on there is something to put back, whatever happens next
        boolean linked = kind == Kind.LIVE && e.online();
        String why;
        try {
            e.atomic(false, () -> {
                try {
                    for (Object[] o : next) put(e, o);
                } catch (Exception x) {
                    restore(e, old);
                    throw x;
                }
            });
            why = differ(e, next);
            if (why.isEmpty()) {
                if (linked) watch = System.nanoTime() + 4_000_000_000L;
                return;
            }
            why = "o TunerStudio não aceitou " + why;
        } catch (Exception x) {
            why = String.valueOf(x.getMessage());
        }
        String left = differ(e, old);
        if (!left.isEmpty()) {
            try {
                e.atomic(true, () -> restore(e, old));
            } catch (Exception x) {
                why += " · " + x.getMessage();
            }
            left = differ(e, old);
        }
        if (!left.isEmpty()) throw new IllegalStateException(why + ". FICOU PELA METADE (" + left + "). Não dê partida: reenvie o tune salvo ou use Desfazer.");
        undoSettings = before;
        throw new IllegalStateException(why + ". Nada ficou alterado.");
    }

    private static Object get(Ecu e, String name, Object like) throws Exception {
        return like instanceof double[][] ? e.table(name) : like instanceof double[] ? e.array(name) : like instanceof Double ? (Object) e.scalar(name) : e.option(name);
    }

    private static void put(Ecu e, Object[] o) throws Exception {
        String name = (String) o[0];
        if (o[1] instanceof double[][]) e.setTable(name, (double[][]) o[1]);
        else if (o[1] instanceof double[]) e.setArray(name, (double[]) o[1]);
        else if (o[1] instanceof Double) e.setScalar(name, (Double) o[1]);
        else e.setOption(name, (String) o[1]);
    }

    /** Puts back whatever can be put back; what remains different is found by reading, not assumed. */
    private static void restore(Ecu e, List<Object[]> old) {
        for (Object[] o : old) try {
            put(e, o);
        } catch (Exception x) {
            // differ() reports it
        }
    }

    /** Names whose value in the tune is still not the wanted one after giving TunerStudio a second to digest it. */
    private static String differ(Ecu e, List<Object[]> want) {
        StringBuilder bad = new StringBuilder();
        for (int i = 0; i < 25; i++) {
            bad.setLength(0);
            for (Object[] o : want) {
                boolean ok = false;
                try {
                    ok = equal(get(e, (String) o[0], o[1]), o[1]);
                } catch (Exception x) {
                    // unreadable counts as different
                }
                if (!ok) bad.append(bad.length() > 0 ? ", " : "").append(o[0]);
            }
            if (bad.length() == 0) break;
            try {
                Thread.sleep(40);
            } catch (InterruptedException x) {
                Thread.currentThread().interrupt();
                break;
            }
        }
        return bad.toString();
    }

    private static boolean equal(Object a, Object b) {
        if (a instanceof double[][]) {
            double[][] x = (double[][]) a, y = (double[][]) b;
            boolean same = x.length == y.length;
            for (int i = 0; same && i < x.length; i++) same = equal(x[i], y[i]);
            return same;
        }
        if (a instanceof double[]) {
            double[] x = (double[]) a, y = (double[]) b;
            boolean same = x.length == y.length;
            for (int i = 0; same && i < x.length; i++) same = Math.abs(x[i] - y[i]) < .051;
            return same;
        }
        return a instanceof Double ? Math.abs((Double) a - (Double) b) < .051 : a.equals(b);
    }

    /**
     * Adds what a recorded drive showed to this session. Observations are absolute, so the log may have been driven on another VE table, but
     * not with another fuel equation, and in hybrid load not with other switch or pedal curves: there the rows would mean something else.
     */
    void learnFrom(Ecu file, List<Frame> frames, String name) {
        post("Usar log", () -> {
            Ecu ecu = tuner.ecu;
            Pedal mine = tuner.knee.pedal, theirs = Pedal.of(file);
            tuner.knee.pedal = theirs;
            for (Frame f : frames) tuner.knee.offer(f);         // the manifold does not care about the tune
            tuner.knee.pedal = mine;
            String why = "";
            for (String k : new String[] {"reqFuel", "injOpen", "divider"}) if (file.has(k) && ecu.has(k) && Math.abs(file.scalar(k) - ecu.scalar(k)) > .001) why = k;
            for (String k : new String[] {"multiplyMAP", "includeAFR", "incorporateAFR", "injLayout"}) if (file.has(k) && ecu.has(k) && !file.option(k).equals(ecu.option(k))) why = k;
            double baro = frames.get(frames.size() / 2).baro;
            if (Math.abs(density(file, baro) / density(ecu, baro) - 1) > .015) why = "correção de altitude";
            if (tuner.itb) {
                if (!"Enabled".equals(file.has("m52ItbLoadEnable") ? file.option("m52ItbLoadEnable") : "")) why = "carga em kPa";
                else for (String k : new String[] {"itbRpmBins", "itbSwitchTps", "itbSwitchLoad"}) if (!Arrays.equals(file.array(k), ecu.array(k))) why = "curva de virada";
                for (double p = 0; p <= 100; p += .5) if (Math.abs(mine.map(p) - theirs.map(p)) > .3) why = "curva de pedal";
            }
            if (!why.isEmpty()) throw new IllegalStateException("aproveitei só a virada. A VE dele não serve aqui: foi gravado com outro ajuste (" + why + ").");
            int before = tuner.learner.observations;
            double limit = file.has("dutyLim") ? file.scalar("dutyLim") : 100;
            tuner.learner.fresh();
            for (Frame f : frames) {
                Frame x = f.copy();
                if (!tuner.itb) x.load = f.map;                 // in kPa the row is the pressure, however the log's own tune chose it
                x.tps = mine.map(theirs.linear(f.tps));
                tuner.learner.offer(x, limit);
            }
            tuner.learner.fresh();
            tuner.event(now(), Tuner.Level.INFO, (tuner.learner.observations - before) + " trechos do log " + name + " somados ao acerto.");
        });
    }

    /** Barometric correction the tune applies at this pressure, 1 = none. */
    private static double density(Ecu e, double baro) throws Exception {
        return e.has("baroFuelBins") && e.has("baroFuelValues") ? Learner.interp(e.array("baroFuelBins"), e.array("baroFuelValues"), baro) / 100 : 1;
    }

    private void loop() {
        long simClock = System.nanoTime();
        while (!stop) {
            try {
                Runnable c;
                while ((c = commands.poll()) != null) c.run();
                if (asleep) {
                    Thread.sleep(100);
                    continue;
                }
                boolean fresh = false;
                tuner.ecu.tick();
                if (sim != null) {
                    long t = System.nanoTime();
                    double due = Math.min(.4, (t - simClock) / 1e9) * speed;
                    simClock = t;
                    if (!paused) for (; due > 0; due -= .066) {
                        int k = guide.next();
                        if (focus == 5) sim.stab();
                        else {
                            sim.pedalRate = 45;
                            if (k >= 0) sim.goTo(tuner.base.rpm[k % tuner.base.cols()], tuner.base.load[k / tuner.base.cols()]);
                            else sim.goTo(-1, 0);
                        }
                        step(sim.next(.066));
                        fresh = true;
                    }
                } else if (log != null) {
                    int end = Math.min(log.frames.size(), position + 400);
                    fresh = position < end;
                    for (; position < end; position++) step(log.frames.get(position));
                    if (fresh && position == log.frames.size()) {
                        tuner.learner.close();
                        slow = 0;
                    }
                } else {
                    Frame f;
                    while ((f = frames.poll()) != null) {
                        step(f);
                        fresh = true;
                    }
                }
                long t = System.nanoTime();
                if (fresh) lastFrame = t;
                if (watch != 0 && !tuner.ecu.online()) {
                    watch = 0;
                    tuner.event(now(), Tuner.Level.STOP, "A conexão caiu logo depois de gravar os ajustes. Antes de dar partida, reconecte e confira se o TunerStudio reenviou o tune inteiro.");
                    publish();
                } else if (t > watch) watch = 0;
                double since = (t - slow) / 1e9;
                if (fresh || since > 1) {
                    if (since > (log != null ? .3 : 1)) {
                        rate = count / Math.min(since, 60);
                        count = 0;
                        slow = t;
                        slowWork();
                    }
                    publish();
                }
                Thread.sleep(log != null && fresh ? 1 : 40);
            } catch (InterruptedException e) {
                return;
            } catch (Throwable e) {
                tuner.disarm(now(), "Erro interno: " + e);
                publish();
            }
        }
    }

    private void step(Frame f) {
        if (asleep) return;
        count++;
        double dt = tuner.last == null ? 0 : Math.max(0, Math.min(.3, f.t - tuner.last.t));
        String say = tuner.offer(f);
        guide.offer(f);
        if (say != null && kind != Kind.LOG) voice.accept(say);
        if (f.running()) {
            steady += ((tuner.learner.learning ? 1 : 0) - steady) * Math.min(1, dt / 25);
            trail.add(new double[] {f.rpm, f.load});
            if (trail.size() > 45) trail.remove(0);
        }
    }

    private void slowWork() {
        try {
            tuner.reloadSettings();
            if (kind == Kind.LIVE && !tuner.ecu.online()) tuner.refresh(now());     // offline, the tune is still being edited in TunerStudio
        } catch (Exception e) {
            tuner.event(now(), Tuner.Level.WARN, "Não li os ajustes: " + e.getMessage());
        }
        knee = tuner.knee.results();
        goals = guide.build(knee);
    }

    private void publish() {
        View v = new View();
        Tuner q = tuner;
        int n = q.base.size();
        v.kind = kind;
        v.source = q.ecu.label();
        v.frame = q.last;
        v.connected = connected();
        v.hold = v.connected ? q.hold : q.ecu.trouble().isEmpty() ? "Sem dados da ECU" : q.ecu.trouble();
        v.replay = q.ecu.replay();
        v.pedal = q.knee.pedal;
        v.stabs = guide.stabs();
        v.reason = q.learner.reason;
        v.learning = q.learner.learning && v.connected;
        v.armed = q.armed;
        v.live = q.live() && v.connected;
        v.verified = q.verified;
        v.proven = q.proven;
        v.itb = q.itb;
        v.track = q.trackMode;
        v.rpm = q.base.rpm;
        v.load = q.base.load;
        v.now = new double[n];
        v.base = new double[n];
        v.wanted = new double[n];
        v.need = new double[n];
        v.sd = new double[n];
        v.seconds = q.learner.seconds.clone();
        v.lean = q.learner.lean.clone();
        v.settled = new boolean[n];
        v.region = new int[n];
        for (int k = 0; k < n; k++) {
            v.now[k] = q.current.cell(k);
            v.base[k] = q.base.cell(k);
            v.wanted[k] = q.wanted(k);
            v.need[k] = q.learner.error(k, v.now[k]);
            v.sd[k] = q.learner.sd(k);
            v.settled[k] = q.learner.settled(k, v.now[k]);
            v.region[k] = guide.region(k);
            if (v.now[k] != v.base[k]) v.edited++;
            if (Math.abs(v.wanted[k] - v.now[k]) >= .6) v.pending++;
        }
        v.progress = new int[][] {guide.progress(0), guide.progress(1), guide.progress(2), guide.progress(3)};
        v.writes = q.writes;
        v.reboots = q.reboots;
        v.limit = q.atLimit();
        v.spike = q.spike();
        v.next = kind == Kind.LOG || !v.connected ? -1 : guide.next();
        v.phase = guide.suggested(goals);
        v.stoich = q.stoich;
        v.rate = rate;
        v.steady = steady;
        v.minutes = now() / 60;
        v.knee = knee;
        v.goals = goals;
        v.events = new ArrayList<>(q.events);
        v.trail = trail.toArray(new double[0][]);
        v.task = sim == null ? "" : sim.task;
        v.revert = !undoSettings.isEmpty();
        v.played = log == null ? 1 : position / (double) log.frames.size();
        v.finished = log != null && position == log.frames.size();
        view = v;
    }
}
