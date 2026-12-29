package m52copilot;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.function.Consumer;

/**
 * Owns one {@link Tuner} on a single worker thread. The screen only reads immutable snapshots and posts commands, so a
 * slow TunerStudio call can never freeze or deadlock the Swing EDT. {@link #stop()} never calls {@code thread.join()}.
 */
final class Session {
    enum Kind { LIVE, PRACTICE, LOG }

    /** Everything the screen draws. Never modified after publication. */
    static final class View {
        Kind kind;
        String source = "", hold = "", reason = "", task = "", logPath = "";
        FirmwareCaps caps = FirmwareCaps.V3_0_AVR;
        String fingerprint = "";
        Frame frame;
        double[] rpm, load, now, base, wanted, need, sd, seconds, lean;
        boolean[] settled;
        int[] region;
        boolean armed, live, verified, proven, learning, itb, connected, track, finished, revert, canBurn, canAcceptNewBase, thermalPaused, rearmPending, restoreFromDisk;
        int writes, pending, limit, edited, next = -1, spike = -1, reboots, phase, regionFocus = -1, proveHave, proveNeed, restoreDiffCount;
        long restoreSavedAtMs;
        Tuner.BurnState burnState = Tuner.BurnState.IDLE;
        String burnMessage = "";
        Settings settings = new Settings();
        double stoich, rate, minutes, steady, played;
        int stabs;
        boolean replay;
        Pedal pedal = Pedal.LINEAR;
        double[][] trail = {};
        SwitchFinder.Result[] knee;
        List<List<Guide.Goal>> goals;
        List<Tuner.Event> events;
        int[][] progress;

        /** The real engine is turning as far as the last record tells: settings must not be changed. */
        boolean turning() { return kind == Kind.LIVE && frame != null && frame.rpm > 0; }
    }

    /** Lightweight UI performance snapshot sampled every 60 s for {@code [PERF]} logging. */
    static final class PerfSnapshot {
        final double fps, paintMs;
        final int repaints, skippedRepaints, gridBuilds;

        PerfSnapshot(double fps, double paintMs, int repaints, int skippedRepaints, int gridBuilds) {
            this.fps = fps;
            this.paintMs = paintMs;
            this.repaints = repaints;
            this.skippedRepaints = skippedRepaints;
            this.gridBuilds = gridBuilds;
        }
    }

    final Kind kind;
    final Tuner tuner;
    final Guide guide;
    volatile View view;
    volatile Consumer<String> voice = s -> { };
    volatile java.util.function.Supplier<PerfSnapshot> perfProvider = () -> null;
    volatile double speed = 6;
    volatile int focus = -1;
    volatile boolean paused;

    private final Object lifeLock = new Object();
    private final ConcurrentLinkedQueue<Frame> frames = new ConcurrentLinkedQueue<>();
    private final ConcurrentLinkedQueue<Runnable> commands = new ConcurrentLinkedQueue<>();
    private final Simulator sim;
    private final LogFile log;
    private final ArrayList<double[]> trail = new ArrayList<>();
    private final StateStore stateStore;
    private final Path persistDir;
    private ConfigFingerprint storeFp;
    private volatile boolean stop, asleep, disarmRequested, sleepSnapshotRequested, started, storeClosed;
    private volatile String cancelBurnReason = "Fila de Burn cancelada pela tecla ESPAÇO.";
    private final java.util.concurrent.atomic.AtomicInteger cancelBurnSeq = new java.util.concurrent.atomic.AtomicInteger();
    private volatile int lastHandledCancelSeq;
    private volatile String disarmReason = "Acerto desligado.";
    private long lastFrame, slow, watch, lastStatLog, lastPerfLog;
    private boolean statLogged;
    private double rate, steady;
    private int count, position, lastPersistedObs;
    private SwitchFinder.Result[] knee;
    private List<List<Guide.Goal>> goals;
    private List<Object[]> undoSettings = new ArrayList<>();
    private final Thread thread;

    Session(Kind kind, Ecu ecu) throws Exception {
        this(kind, ecu, null);
    }

    Session(Kind kind, Ecu ecu, Path persistFile) throws Exception {
        this.kind = kind;
        tuner = new Tuner(ecu);
        tuner.burnCancelled = () -> cancelBurnSeq.get() != lastHandledCancelSeq;
        guide = new Guide(tuner);
        sim = ecu instanceof Simulator ? (Simulator) ecu : null;
        log = ecu instanceof LogFile ? (LogFile) ecu : null;
        tuner.trackMode = kind == Kind.PRACTICE;
        if (persistFile != null && tuner.fingerprint != null) {
            persistDir = persistFile.getParent();
            storeFp = tuner.fingerprint;
            stateStore = new StateStore(persistFile);
            tuner.logSink = stateStore::appendLog;
            tuner.onGoodVeSaved = () -> stateStore.markVeDirty(tuner.lastGoodVe, tuner.fingerprint, tuner.lastGoodVeSavedAtMs);
            stateStore.appendLog(String.format(java.util.Locale.US,
                    "[START] M52-CoPilot v%s | kind=%s | src=%s | fw=%s | fp=%s | itb=%s | Java %s | %s",
                    OfflineRunner.VERSION, kind, ecu.label(), tuner.caps.token, tuner.fingerprint.shortId(), tuner.itb,
                    System.getProperty("java.version"), System.getProperty("os.name")));
            if (StateStore.load(persistFile, tuner.learner, tuner.fingerprint)) {
                tuner.event(0, Tuner.Level.INFO, "Sessão anterior restaurada (" + tuner.learner.observations + " trechos).");
            }
            StateStore.VeBackup vb = StateStore.loadVeBackup(stateStore.veFile(), tuner.fingerprint);
            if (vb != null) {
                tuner.offerSavedVe(vb.grid, vb.savedAtMs, true);
                if (tuner.restoreDiffCount > 0) {
                    tuner.event(0, Tuner.Level.INFO, "Backup anterior em disco difere em " + tuner.restoreDiffCount + " células. Use Restaurar (parado/lenta) ou dispense.");
                }
            }
        } else {
            persistDir = null;
            storeFp = null;
            stateStore = null;
        }
        lastPersistedObs = tuner.learner.observations;
        try {
            slowWork();
            publish();
        } catch (RuntimeException e) {
            if (stateStore != null) stateStore.close();
            throw e;
        }
        thread = new Thread(this::loop, "m52-copilot");
        thread.setDaemon(true);
    }

    void start() {
        synchronized (lifeLock) {
            if (started || stop) return;
            started = true;
            thread.start();
        }
    }

    long stateSerializations() { return stateStore == null ? 0 : stateStore.serializationCount(); }

    /** Non-blocking shutdown: safe to call on the Swing EDT (never calls thread.join()). */
    void stop() {
        boolean mustCloseHere;
        synchronized (lifeLock) {
            stop = true;
            disarmRequested = true;
            cancelBurnSeq.incrementAndGet();
            mustCloseHere = !started;
        }
        if (mustCloseHere) {
            finalizeStore();
        } else {
            thread.interrupt();
        }
    }

    private void finalizeStore() {
        synchronized (lifeLock) {
            if (storeClosed || stateStore == null) return;
            storeClosed = true;
        }
        // Clear lingering interrupt flag before taking final snapshot on worker exit.
        Thread.interrupted();
        if (tuner.fingerprint != null && storeFp != null && tuner.fingerprint.matchesExact(storeFp) && stateStore.isDirty()) {
            stateStore.snapshotNow(tuner.learner, tuner.fingerprint);
        }
        Frame lf = tuner.last;
        double tNow = lf == null ? 0 : lf.t;
        stateStore.appendLog(String.format(java.util.Locale.US,
                "[STOP] t=%.1fs obs=%d writes=%d maxClt=%.0f stateSer=%d",
                tNow, tuner.learner.observations, tuner.writes, tuner.maxClt, stateStore.serializationCount()));
        stateStore.close();
    }

    /** Instant kill-switch callable from SPACE keybinding on Swing EDT; cancels queued EDT writes & queued Burn immediately. */
    void disarmNow(String why) {
        tuner.ecu.cancelPending();
        disarmReason = why;
        cancelBurnReason = "Fila de Burn cancelada pela tecla ESPAÇO.";
        disarmRequested = true;
        cancelBurnSeq.incrementAndGet();
    }

    /** Updates operator thermal/reconnect/display settings on the worker thread. */
    void applySettings(Settings next) {
        Settings copy = next.copy();
        post("Ajustes", () -> tuner.applySettings(copy));
    }

    /** Window closed: stop acting, queue final snapshot on worker, keep what was learnt for when it opens again. */
    void sleep() {
        tuner.ecu.cancelPending();
        disarmReason = "Janela fechada: acerto desligado.";
        cancelBurnReason = "Fila de Burn cancelada ao fechar a janela.";
        disarmRequested = true;
        sleepSnapshotRequested = true;
        cancelBurnSeq.incrementAndGet();
        asleep = true;
    }

    void wake() {
        frames.clear();
        // [M6] Do NOT clear a pending disarmRequested from sleep()!
        asleep = false;
        post("Conferir configuração", () -> tuner.reloadSettings());
    }

    void feed(Frame f) { if (!asleep && frames.size() < 400) frames.add(f); }

    /** Selects a specific VE calibration region (-1 = Auto/all) on the worker thread. */
    void setRegionFocus(int rf) {
        post("Faixa de calibração", () -> {
            tuner.setRegionFocus(now(), rf);
            guide.clearTarget();
        });
    }

    /** Logs manual/auto stage selection to copilot_session.log without touching ECU state. */
    void logStageMode(int manualPhase) {
        if (stateStore == null) return;
        String desc = manualPhase >= 0 && manualPhase < Guide.PHASES.length
                ? "MANUAL(" + (manualPhase + 1) + ":" + Guide.PHASES[manualPhase] + ")"
                : "AUTO";
        stateStore.appendLog(String.format(java.util.Locale.US, "[MODE] t=%.1fs etapa=%s", now(), desc));
    }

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
        if (kind == Kind.LIVE && (tuner.last == null ? tuner.ecu.online() : tuner.last.rpm > 0)) {
            throw new IllegalStateException("desligue o motor e deixe só a chave ligada.");
        }
    }

    /** Writes reviewed settings as one step: afterwards either all of them are in the tune or none is. */
    void apply(String title, List<Guide.Change> changes) {
        post(title, () -> {
            parked();
            List<Object[]> next = new ArrayList<>();
            for (Guide.Change c : changes) {
                if (kind == Kind.LIVE && c.value instanceof double[][] && !tuner.proven) {
                    throw new IllegalStateException("ligue o motor uma vez antes, para eu conferir a tabela com a ECU.");
                }
                next.add(new Object[] {c.name, c.value});
            }
            if (tuner.armed) tuner.disarm(now(), "Ajustes novos: acerto desligado.");
            boolean linked = kind != Kind.LIVE || tuner.ecu.online();
            swap(next);
            tuner.event(now(), Tuner.Level.INFO, title + ": " + changes.size() + (linked
                    ? " ajuste(s) na RAM. Confira no TunerStudio e faça Burn parado."
                    : " ajuste(s) no tune aberto. A ECU não está conectada: envie o tune ao conectar."));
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

    private void swap(List<Object[]> next) throws Exception {
        Ecu e = tuner.ecu;
        List<Object[]> old = new ArrayList<>(), before = undoSettings;
        for (Object[] o : next) old.add(0, new Object[] {o[0], get(e, (String) o[0], o[1])});
        undoSettings = old;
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
                tuner.reloadSettings(false);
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

    private static void restore(Ecu e, List<Object[]> old) {
        for (Object[] o : old) try {
            put(e, o);
        } catch (Exception x) {
            // differ() reports it
        }
    }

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
     * Merges a recorded drive into this session using unified {@link ConfigFingerprint} compatibility checks
     * and explicit dual-domain telemetry pedal conversion.
     */
    void learnFrom(Ecu file, List<Frame> frames, String name) {
        post("Usar log", () -> {
            if (frames == null || frames.isEmpty()) throw new IllegalStateException("log vazio.");
            ConfigFingerprint mineFp = tuner.fingerprint != null ? tuner.fingerprint : ConfigFingerprint.of(tuner.ecu);
            ConfigFingerprint fileFp = ConfigFingerprint.of(file);
            Pedal mineTel = tuner.knee.pedal;
            Pedal theirTel = Pedal.telemetry(file, file.caps().linearTps());
            tuner.knee.fresh();
            tuner.knee.pedal = theirTel;
            for (Frame f : frames) tuner.knee.offer(f);
            tuner.knee.fresh();
            tuner.knee.pedal = mineTel;

            double baro = frames.get(frames.size() / 2).baro;
            String why = mineFp.incompatibilityForLog(fileFp, baro);
            if (!why.isEmpty()) {
                throw new IllegalStateException("aproveitei só a virada. A VE dele não serve aqui: foi gravado com outro ajuste (" + why + ").");
            }
            int before = tuner.learner.observations;
            double limit = file.has("dutyLim") ? file.scalar("dutyLim") : 100;
            tuner.learner.fresh();
            for (Frame f : frames) {
                Frame x = f.copy();
                if (!tuner.itb) x.load = f.map;
                x.tps = mineTel.map(theirTel.linear(f.tps));
                tuner.learner.offer(x, limit);
            }
            tuner.learner.fresh();
            if (stateStore != null) stateStore.markDirty();
            tuner.event(now(), Tuner.Level.INFO, (tuner.learner.observations - before) + " trechos do log " + name + " somados ao acerto.");
        });
    }

    private void loop() {
        long simClock = System.nanoTime();
        lastPerfLog = simClock;
        try {
            while (!stop) {
                try {
                int seqStart = cancelBurnSeq.get();
                Runnable c;
                while ((c = commands.poll()) != null) {
                    // [H5] Check kill-switches before AND after every queued command so SPACE beats requestBurn
                    if (cancelBurnSeq.get() != lastHandledCancelSeq && tuner.burnState == Tuner.BurnState.QUEUED) {
                        tuner.cancelBurn(now(), cancelBurnReason);
                        publish();
                    }
                    c.run();
                    if (cancelBurnSeq.get() != lastHandledCancelSeq && tuner.burnState == Tuner.BurnState.QUEUED) {
                        tuner.cancelBurn(now(), cancelBurnReason);
                        publish();
                    }
                    if (disarmRequested) {
                        disarmRequested = false;
                        if (tuner.armed || tuner.rearmAfterGapPending) {
                            tuner.disarm(now(), disarmReason);
                            publish();
                        }
                    }
                }
                if (cancelBurnSeq.get() != lastHandledCancelSeq) {
                    if (tuner.burnState == Tuner.BurnState.QUEUED) {
                        tuner.cancelBurn(now(), cancelBurnReason);
                        publish();
                    }
                    lastHandledCancelSeq = cancelBurnSeq.get() == seqStart ? cancelBurnSeq.get() : seqStart;
                }
                if (disarmRequested) {
                    disarmRequested = false;
                    if (tuner.armed || tuner.rearmAfterGapPending) {
                        tuner.disarm(now(), disarmReason);
                        publish();
                    }
                }
                if (asleep) {
                    if (sleepSnapshotRequested) {
                        sleepSnapshotRequested = false;
                        if (stateStore != null && tuner.fingerprint != null && storeFp != null
                                && tuner.fingerprint.matchesExact(storeFp) && stateStore.isDirty()) {
                            stateStore.snapshotNow(tuner.learner, tuner.fingerprint);
                        }
                    }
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
                // Disarm immediately on > 1.5 s live USB silence while armed; remember auto re-arm iff enabled (reboot clears it)
                if (kind == Kind.LIVE && lastFrame != 0 && t - lastFrame > 1_500_000_000L && !tuner.liveDropLogged) {
                    Frame lf0 = tuner.last;
                    double gapS = (t - lastFrame) / 1e9;
                    tuner.logDrop(gapS, lf0 == null ? 0 : lf0.secl, lf0 == null ? 0 : lf0.rpm, lf0 == null ? 0 : lf0.volt, now());
                    if (tuner.armed) {
                        boolean willRearm = tuner.settings.autoRearmGap;
                        tuner.segmentBreak(now());
                        tuner.disarm(now(), "Conexão USB perdida (> 1,5 s): acerto desligado por segurança." + (willRearm ? " Religo ao reconferir a tabela." : ""));
                        tuner.rearmAfterGapPending = willRearm;
                        voice.accept("Conexão perdida. Acerto desligado.");
                    }
                    publish();
                }
                tuner.checkBurnQueueWall(now());
                if (watch != 0 && !tuner.ecu.online()) {
                    watch = 0;
                    tuner.event(now(), Tuner.Level.STOP, "A conexão caiu logo depois de gravar os ajustes. Antes de dar partida, reconecte e confira se o TunerStudio reenviou o tune inteiro.");
                    publish();
                } else if (t > watch) watch = 0;
                if (stateStore != null && tuner.fingerprint != null) {
                    if (storeFp == null || !tuner.fingerprint.matchesExact(storeFp)) {
                        String oldFp = storeFp == null ? "none" : storeFp.shortId();
                        // Do NOT snapshot the already-replaced tuner.learner under oldFp! rotateTarget() flushes any prior pending oldFp snapshot.
                        Path nextTarget = persistDir != null
                                ? persistDir.resolve("state_" + tuner.fingerprint.shortId() + ".bin")
                                : StateStore.defaultPath(tuner.fingerprint);
                        stateStore.rotateTarget(nextTarget);
                        storeFp = tuner.fingerprint;
                        stateStore.appendLog(String.format(java.util.Locale.US,
                                "[ROTATE] t=%.1fs fp=%s->%s itb=%s",
                                now(), oldFp, storeFp.shortId(), tuner.itb));
                        StateStore.load(nextTarget, tuner.learner, tuner.fingerprint);
                        lastPersistedObs = tuner.learner.observations;
                        StateStore.VeBackup vb = StateStore.loadVeBackup(stateStore.veFile(), tuner.fingerprint);
                        if (vb != null) tuner.offerSavedVe(vb.grid, vb.savedAtMs, true);
                    }
                    if (tuner.learner.observations != lastPersistedObs) {
                        lastPersistedObs = tuner.learner.observations;
                        stateStore.markDirty();
                    }
                    if (stateStore.isSaveDue(System.currentTimeMillis())) {
                        stateStore.snapshotNow(tuner.learner, tuner.fingerprint);
                    }
                    if (t - lastPerfLog >= 60_000_000_000L) {
                        lastPerfLog = t;
                        PerfSnapshot ps = perfProvider.get();
                        if (ps != null) {
                            stateStore.appendLog(String.format(java.util.Locale.US,
                                    "[PERF] t=%.1fs fps=%.1f paint=%.2fms repaints=%d skipped=%d gridBuilds=%d stateSer=%d",
                                    now(), ps.fps, ps.paintMs, ps.repaints, ps.skippedRepaints, ps.gridBuilds, stateStore.serializationCount()));
                        } else {
                            stateStore.appendLog(String.format(java.util.Locale.US,
                                    "[PERF] t=%.1fs stateSer=%d", now(), stateStore.serializationCount()));
                        }
                    }
                    Frame lf = tuner.last;
                    if (kind == Kind.LIVE && connected() && lf != null && (!statLogged || t - lastStatLog >= 60_000_000_000L)) {
                        statLogged = true;
                        lastStatLog = t;
                        stateStore.appendLog(String.format(java.util.Locale.US,
                                "[STAT] t=%.1fs armed=%s live=%s verified=%s proven=%s(%d/%d) faixa=%s obs=%d writes=%d clt=%.0f(max=%.0f) afr=%.2f hold=%s reason=%s",
                                now(), tuner.armed, tuner.live(), tuner.verified, tuner.proven, tuner.proveHave(), tuner.proveNeed(),
                                Tuner.regionLabel(tuner.regionFocus),
                                tuner.learner.observations, tuner.writes, lf.clt, tuner.maxClt,
                                lf.afr, tuner.hold.isEmpty() ? "OK" : tuner.hold,
                                tuner.learner.reason.isEmpty() ? "LEARNING" : tuner.learner.reason));
                    }
                }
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
                if (stop) break;
                Thread.interrupted();
            } catch (Throwable e) {
                tuner.disarm(now(), "Erro interno: " + e);
                publish();
            }
            }
        } finally {
            finalizeStore();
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
            if (kind == Kind.LIVE && !tuner.ecu.online()) tuner.refresh(now());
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
        v.caps = q.caps;
        v.fingerprint = q.fingerprint == null ? "" : q.fingerprint.shortId();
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
        v.canBurn = q.ecu.canBurn();
        v.canAcceptNewBase = q.canAcceptNewBase;
        v.burnState = q.burnState;
        v.burnMessage = q.burnMessage;
        v.thermalPaused = q.thermalPaused;
        v.rearmPending = q.rearmAfterGapPending;
        v.restoreDiffCount = q.restoreDiffCount;
        v.restoreFromDisk = q.restoreFromDisk;
        v.restoreSavedAtMs = q.lastGoodVeSavedAtMs;
        v.settings = q.settings.copy();
        v.proveHave = q.proveHave();
        v.proveNeed = q.proveNeed();
        v.logPath = stateStore != null && stateStore.logFile() != null ? stateStore.logFile().toString() : "";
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
        v.regionFocus = q.regionFocus;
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
