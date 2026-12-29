package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.function.Consumer;

/**
 * Live session controller: verifies that the table on screen is the one the ECU runs, learns via Bierman UDU^T,
 * enforces firmware capability / wideband / thermal / fault guards, and (only when armed) writes small bounded steps
 * to RAM through TunerStudio. Burn only runs on explicit operator click ({@link #requestBurn(double)}), gated by
 * online + verified + battery &gt;= 10.8 V + idle/parked for 2 s continuous.
 */
final class Tuner {
    static final double AUTHORITY = .08;        // project rule: +-8 % of VE per accepted base
    static final double STEP = .03, INTERVAL = 1.5;
    static final double STUCK_BAND_AFR = 0.11;  // > 0.100 AFR 1-LSB quantization of INI afr channel
    static final double STUCK_LIMIT_S = 4.0;
    static final double PINNED_CRUISE_S = 15.0;
    static final double PINNED_LOAD_S = 8.0;
    static final double BURN_MIN_VOLT = 10.8;
    static final double BURN_IDLE_RPM = 1200.0;
    static final double BURN_IDLE_TPS = 2.0;
    static final double BURN_IDLE_HOLD_S = 2.0;
    static final double BURN_QUEUE_EXPIRE_S = 600.0;
    static final double BURN_NO_FLAG_WINDOW_S = 3.0;
    static final double BURN_CONFIRM_TIMEOUT_S = 5.0;
    static final String BURN_NO_FLAG_MSG = "Burn enviado. Com poucas células a ECU não mostra confirmação. Para conferir, com o carro parado, desligue e ligue a chave.";
    static final Locale BR = new Locale("pt", "BR");

    enum Level { INFO, WARN, STOP }

    enum BurnState { IDLE, QUEUED, SENT, CONFIRMED, UNCONFIRMED }

    static final class Event {
        final double t;
        final Level level;
        final String text;

        Event(double t, Level level, String text) {
            this.t = t;
            this.level = level;
            this.text = text;
        }
    }

    final Ecu ecu;
    double stoich;
    final double dutyLimit;
    FirmwareCaps caps;
    ConfigFingerprint fingerprint;
    Grid base, current;
    Learner learner;
    final SwitchFinder knee = new SwitchFinder();
    boolean armed, verified, itb, nlTps;
    boolean trackMode;                          // off: never asks for high load, and there it may add fuel but never remove it
    volatile int regionFocus = -1;              // -1 = todas (auto), 0 = Lenta, 1 = Cruzeiro, 2 = Carga parcial, 3 = Carga alta
    String hold = "Aguardando dados";           // why writing is paused, empty when free to write
    Frame last;
    int writes, reboots, syncLosses, foreign;
    double maxClt = -99, leanSeconds;
    final List<Event> events = new ArrayList<>();
    int[] changed;                              // times each cell was written in this session
    Consumer<String> logSink = s -> { };
    Runnable onGoodVeSaved = () -> { };
    java.util.function.BooleanSupplier burnCancelled = () -> false;
    java.util.function.LongSupplier monoClock = System::nanoTime;
    final Settings settings = new Settings();
    Grid lastGoodVe;
    long lastGoodVeSavedAtMs;
    int restoreDiffCount;
    boolean restoreFromDisk, restoreWatchAfterReboot, restoreDismissed;
    BurnState burnState = BurnState.IDLE;
    String burnMessage = "";
    int burnsSent;
    boolean thermalPaused, rearmAfterGapPending, liveDropLogged, canAcceptNewBase;
    private double burnQueuedAt = -1, burnSentAt = -1, burnIdleSince = -1, burnStatusUntil = -1;
    private long burnQueuedMonoNs;
    private int burnSentAtReboot;
    private boolean burnSawPending, burnWindowHealthy, cltWarn100;

    int proveHave() { return Math.min(doubt.size(), ecu.points()); }

    int proveNeed() { return ecu.points(); }

    private final ArrayDeque<Boolean> match = new ArrayDeque<>();
    private double lastWrite = -99, holdUntil = -99, leanSince = -1, lastCheck = -99, foreignAt = -99;
    private boolean wroteOnce;
    private double settle = -99, writePendingUntil = -99;
    private boolean hot, leanSaid;
    boolean proven;                             // VE1 showed that tables are read the right way round, and no other way fits
    private final List<Frame> doubt = new ArrayList<>();
    private double railTime, stuck, pinned, warm;
    private double stuckRef = Double.NaN, stuckRpm0, stuckMap0;
    private boolean stuckActive;
    private double[][] prePinnedSnap;
    private boolean pinnedTripped;

    Tuner(Ecu ecu) throws Exception {
        this.ecu = ecu;
        caps = ecu.caps();
        base = read();
        current = base;
        stoich = ecu.has("stoich") ? ecu.scalar("stoich") : 14.7;
        dutyLimit = ecu.has("dutyLim") ? ecu.scalar("dutyLim") : 100;
        itb = ecu.has("m52ItbLoadEnable") && "Enabled".equals(ecu.option("m52ItbLoadEnable"));
        nlTps = ecu.has("m52NlTpsEnable") && "Enabled".equals(ecu.option("m52NlTpsEnable"));
        restart(base, 0);
        reloadSettings();
    }

    /** Starts learning from zero on this table. */
    private void restart(Grid now, double t) {
        base = now;
        current = now;
        learner = new Learner(now, stoich, itb, caps.railLambda());
        learner.applySettings(settings);
        learner.warm = warm;
        changed = new int[now.size()];
        prePinnedSnap = null;
        pinnedTripped = false;
        clearPendingBaseOffer();
        recheck(t, 1.2);
    }

    /** The next records must prove again that the ECU runs {@link #current}. */
    private void recheck(double t, double wait) {
        match.clear();
        doubt.clear();
        verified = false;
        settle = t + wait;
    }

    /** Cleanly breaks the in-progress chunk after a discontinuity or fault without erasing prior learned cells. */
    void segmentBreak(double t) {
        learner.discardChunk();
        knee.fresh();
        stuck = 0;
        stuckRef = Double.NaN;
        stuckActive = false;
        railTime = 0;
        holdUntil = Math.max(holdUntil, t + 1.0);
    }

    Grid read() throws Exception { return new Grid(ecu.array("rpmBins"), ecu.array("fuelLoadBins"), ecu.table("veTable")); }

    void reloadSettings() throws Exception {
        reloadSettings(true);
    }

    void reloadSettings(boolean announce) throws Exception {
        caps = ecu.caps();
        boolean hybrid = ecu.has("m52ItbLoadEnable") && "Enabled".equals(ecu.option("m52ItbLoadEnable"));
        boolean nl = ecu.has("m52NlTpsEnable") && "Enabled".equals(ecu.option("m52NlTpsEnable"));
        double nextStoich = ecu.has("stoich") ? ecu.scalar("stoich") : 14.7;
        ConfigFingerprint prevFp = fingerprint;
        ConfigFingerprint nextFp = ConfigFingerprint.of(ecu);
        boolean configChanged = prevFp != null && !prevFp.matchesExact(nextFp);
        itb = hybrid;
        nlTps = nl;
        stoich = nextStoich;
        fingerprint = nextFp;
        knee.pedal = Pedal.telemetry(ecu, caps.linearTps());
        warm = ecu.has("ego_sdelay") ? ecu.scalar("ego_sdelay") : 0;
        if (configChanged) {
            double t = last != null ? last.t : 0;
            cancelBurn(t, "Burn cancelado: configuração alterada no TunerStudio.");
            clearPendingBaseOffer();
            restart(read(), t);
            if (armed) disarm(t, "Configuração de combustível/carga alterada no TunerStudio. Acerto desligado e aprendizado reiniciado.");
            else if (announce && last != null) event(t, Level.INFO, "Configuração alterada no TunerStudio: aprendizado reiniciado para o novo mapa.");
        } else {
            learner.warm = warm;
        }
    }

    /**
     * Manifold pressure ratio for a load row.
     * Stage A: MAP / Baro. Stage B: separates Speed Density (<=50% -> 0..0.90), Part-Load ITB (50..66% -> 0.72..0.82),
     * and WOT (>=70% -> 1.0), eliminating the legacy 128-cell dead zone in Stage B.
     */
    double ratio(double load) {
        if (!itb) return load / (last != null && last.baro > 60 ? last.baro : 92.0);
        if (load <= 50.0) return load * 0.018;
        if (load < 70.0) return 0.72 + (load - 50.0) * 0.005;   // Part-Load ITB: 0.72..0.82 (never aliased with WOT)
        return 1.0;                                              // WOT ITB (>= 70%)
    }

    /** True on rows where removing fuel on the street is forbidden (Stage A MAP >= 84% Baro, Stage B WOT >= 70%). */
    boolean isHighLoadRow(double load) {
        return itb ? load >= 70.0 : ratio(load) >= .84;
    }

    void event(double t, Level level, String text) {
        if (!events.isEmpty() && events.get(events.size() - 1).text.equals(text) && t - events.get(events.size() - 1).t < 20) return;
        events.add(new Event(t, level, text));
        if (events.size() > 400) events.remove(0);
        logSink.accept(String.format(Locale.US, "[%s] t=%.1fs %s", level, t, text));
    }

    boolean live() { return armed && hold.isEmpty(); }

    void applySettings(Settings next) {
        if (next == null) return;
        settings.copyFrom(next);
        learner.applySettings(settings);
        if (last != null) {
            if (last.clt >= settings.criticalTemp) {
                hot = true;
                thermalPaused = true;
            } else if (last.clt >= settings.pauseTemp) {
                thermalPaused = true;
            } else if (last.clt < settings.releaseTemp()) {
                hot = false;
                thermalPaused = false;
            }
        }
        logSink.accept(String.format(Locale.US, "[SETTINGS] %s", settings.summary()));
    }

    private String fmtConn(String tag, double gapS, double secBefore, double secAfter, boolean rebooted, double rpm, double volt, double tNow) {
        String sinceW = !wroteOnce ? "never" : String.format(Locale.US, "%.1fs", Math.max(0.0, tNow - lastWrite));
        return String.format(Locale.US, "[%s] wall=%s gap=%.2fs secL=%d->%d reboot=%s rpm=%d V=%.1f sinceWrite=%s",
                tag, java.time.Instant.now().toString(), Math.max(0.0, gapS),
                Math.round(secBefore), Math.round(secAfter), rebooted, Math.round(rpm), volt, sinceW);
    }

    void logDrop(double gapS, double secBefore, double rpm, double volt, double tNow) {
        clearPendingBaseOffer();
        if (liveDropLogged) return;
        liveDropLogged = true;
        logSink.accept(fmtConn("DROP", gapS, secBefore, secBefore, false, rpm, volt, tNow));
    }

    /** Processes one record; returns an event text that deserves the operator's ear, or null. */
    String offer(Frame f) {
        if (f == null || !f.finiteCore()) {
            segmentBreak(last == null ? 0 : last.t);
            return null;
        }
        String say = guard(f);
        verify(f);
        updateBurn(f);
        if (rearmAfterGapPending && !armed && verified && hold.isEmpty() && settings.autoRearmGap && !f.anySensorFault()) {
            rearmAfterGapPending = false;
            armed = true;
            foreign = 0;
            prePinnedSnap = null;
            event(f.t, Level.INFO, "Acerto religado automaticamente após queda sem reinício da ECU.");
            if (say == null) say = "Reconectado. Acerto religado.";
        }
        maxClt = Math.max(maxClt, f.clt);
        boolean used = learner.offer(f, dutyLimit);
        double rail = caps.railLambda();
        railTime = used && f.afr / stoich >= rail ? railTime + (last == null ? 0 : Math.min(.2, f.t - last.t)) : 0;
        if (railTime > 1 && pinned < PINNED_CRUISE_S && stuck < 1) {
            event(f.t, Level.WARN, String.format(BR, "Buraco pobre no mapa: sonda no limite a %d RPM / %d %s.", Math.round(f.rpm / 100) * 100, Math.round(f.load), itb ? "%" : "kPa"));
            railTime = -4;
        }
        knee.offer(f);
        last = f;
        if (ecu.online() && f.t - lastCheck > 1.0) {
            lastCheck = f.t;
            refresh(f.t);
        }
        if (live() && f.t - lastWrite >= INTERVAL && f.t >= writePendingUntil) {
            try {
                write(f.t);
            } catch (Exception e) {
                disarm(f.t, "Não consegui gravar na RAM: " + e.getMessage());
                say = "Acerto desligado. Falha de gravação.";
            }
        }
        return say;
    }

    private String guard(Frame f) {
        String say = null, h = "";
        double rail = caps.railLambda();
        if (last != null) {
            double gapS = f.t - last.t;
            boolean wrap = last.secl >= 250 && f.secl <= 6 && gapS < 10.0;
            boolean dropped = f.secl < last.secl - 1 && !wrap;
            boolean gapReset = false;
            if (!dropped && gapS >= 3.0) {
                if (f.secl <= 2) {
                    gapReset = true;
                } else {
                    long expected = (Math.round(last.secl) + Math.round(gapS)) % 256;
                    long diff = Math.abs(Math.round(f.secl) - expected);
                    if (diff > 128) diff = 256 - diff;
                    if (diff > 4 && f.secl < last.secl) gapReset = true;
                }
            }
            boolean rebooted = dropped || gapReset;
            if (rebooted) {
                reboots++;
                rearmAfterGapPending = false;
                clearPendingBaseOffer();
                if (burnState == BurnState.QUEUED) {
                    burnState = BurnState.IDLE;
                    burnMessage = "Burn cancelado porque a ECU reiniciou.";
                    burnStatusUntil = f.t + 10.0;
                    event(f.t, Level.WARN, burnMessage);
                } else if (burnState == BurnState.SENT) {
                    burnWindowHealthy = false;
                    burnState = BurnState.UNCONFIRMED;
                    burnMessage = "Burn não confirmado, repita.";
                    burnStatusUntil = f.t + 10.0;
                    event(f.t, Level.WARN, burnMessage);
                }
                verified = false;
                match.clear();
                settle = f.t + 1;
                learner.discardChunk();
                boolean was = armed;
                armed = false;
                prePinnedSnap = null;
                logDrop(gapS, last.secl, last.rpm, last.volt, f.t);
                logSink.accept(fmtConn("RECONNECT", gapS, last.secl, f.secl, true, f.rpm, f.volt, f.t));
                liveDropLogged = false;
                if (lastGoodVe != null) {
                    restoreWatchAfterReboot = true;
                    restoreDismissed = false;
                    // [H3] Keep restoreFromDisk=true if backup came from disk!
                }
                refreshRestoreOffer(current);
                event(f.t, Level.STOP, "A ECU reiniciou" + (last.running() ? " com o motor a " + Math.round(last.rpm) + " RPM" : "") + ". O que não estava gravado em Burn se perdeu na ECU.");
                say = was ? "A central reiniciou. Acerto desligado." : "A central reiniciou.";
            } else if (gapS > 1.5 || liveDropLogged) {
                logDrop(gapS, last.secl, last.rpm, last.volt, f.t);
                logSink.accept(fmtConn("RECONNECT", gapS, last.secl, f.secl, false, f.rpm, f.volt, f.t));
                liveDropLogged = false;
                clearPendingBaseOffer();
                if (burnState == BurnState.SENT) {
                    burnWindowHealthy = false;
                    burnState = BurnState.UNCONFIRMED;
                    burnMessage = "Burn não confirmado, repita.";
                    burnStatusUntil = f.t + 10.0;
                    event(f.t, Level.WARN, burnMessage);
                }
                holdUntil = Math.max(holdUntil, f.t + 1.0);
                segmentBreak(f.t);
                recheck(f.t, 1.0);
                if (armed) {
                    boolean willRearm = settings.autoRearmGap;
                    disarm(f.t, "Queda de comunicação (> 1,5 s): acerto desligado por segurança." + (willRearm ? " Religo ao reconferir a tabela." : ""));
                    rearmAfterGapPending = willRearm;
                    if (say == null) say = "Conexão interrompida. Acerto desligado.";
                }
            }
            if (f.syncLoss != last.syncLoss && f.syncLoss != 0) {
                syncLosses++;
                holdUntil = Math.max(holdUntil, f.t + 3);
                learner.discardChunk();
                if (last.running() && f.running()) event(f.t, Level.WARN, "Perda de sincronismo a " + Math.round(f.rpm) + " RPM (contador em " + Math.round(f.syncLoss) + ").");
            }
        }
        // Immediate disarm on firmware hardware fault bits (TPS_FAULT / BARO_FAULT / WBO_FAULT)
        if (f.anySensorFault()) {
            learner.discardChunk();
            String faultName = f.tpsFault() ? "TPS_FAULT" : f.baroFault() ? "BARO_FAULT" : "WBO_FAULT";
            if (armed) {
                disarm(f.t, "Falha de sensor (" + faultName + ") reportada pela ECU. Acerto desligado.");
                if (say == null) say = "Falha de sensor. Acerto desligado.";
            } else {
                event(f.t, Level.WARN, "Falha de sensor ativa na ECU (" + faultName + ").");
            }
        }
        if (f.clt >= 100.0) {
            if (!cltWarn100) {
                cltWarn100 = true;
                event(f.t, Level.WARN, "Água a " + Math.round(f.clt) + " °C (≥ 100 °C): acompanhe temperatura; a ECU já reduz o limite de giro (coolantProtRPM desde 98 °C).");
            }
        } else if (cltWarn100 && f.clt < 97.0) {
            cltWarn100 = false;
        }
        if (f.clt >= settings.criticalTemp) {
            if (!hot) {
                event(f.t, Level.STOP, "Água a " + Math.round(f.clt) + " °C (crítica ≥ " + settings.criticalTemp + " °C). Alivie carga, aquecedor no máx., pare em local seguro; se não cair na lenta em 10–20 s, desligue o motor (jamais desligue a chave andando).");
                say = "Temperatura crítica. Alivie carga, pare em local seguro e desligue o motor.";
            }
            hot = true;
            thermalPaused = true;
        } else if (f.clt >= settings.pauseTemp) {
            thermalPaused = true;
        } else if ((hot || thermalPaused) && f.clt < settings.releaseTemp()) {
            hot = false;
            thermalPaused = false;
        }

        double lambda = f.afr / stoich, goal = f.target / stoich;
        double dt = last == null ? 0 : Math.max(0, Math.min(.2, f.t - last.t));

        // Stuck wideband detector: strictly below railLambda, anchored band <= 0.11 AFR (> 0.100 1-LSB) for >= 4 s with engine activity.
        if (last != null && f.running() && lambda < rail) {
            if (Double.isNaN(stuckRef) || Math.abs(f.afr - stuckRef) > STUCK_BAND_AFR) {
                stuckRef = f.afr;
                stuckRpm0 = f.rpm;
                stuckMap0 = f.map;
                stuck = 0;
                stuckActive = false;
            } else {
                if (Math.abs(f.rpm - stuckRpm0) > 80.0 || Math.abs(f.map - stuckMap0) > 3.0) stuckActive = true;
                if (stuckActive) stuck += dt;
            }
        } else {
            stuck = 0;
            stuckRef = Double.NaN;
            stuckActive = false;
        }

        // Pinned-lean leaky bucket: <= 8 s under load (pressureRatio >= 0.70), <= 15 s in cruise, with full prePinnedSnap rollback.
        if (lambda >= rail && f.running() && !f.dfco && !f.overrun() && f.pw > 1.15) {
            if (armed && prePinnedSnap == null) prePinnedSnap = Grid.copy(current.v);
            double weight = f.pressureRatio() >= 0.70 ? (PINNED_CRUISE_S / PINNED_LOAD_S) : 1.0;
            pinned += dt * weight;
        } else {
            pinned = Math.max(0.0, pinned - 2.0 * dt);
            if (pinned == 0.0) {
                prePinnedSnap = null;
                pinnedTripped = false;
            }
        }

        boolean stuckNow = stuck >= STUCK_LIMIT_S && stuck - dt < STUCK_LIMIT_S;
        boolean pinnedNow = pinned >= PINNED_CRUISE_S && !pinnedTripped;
        if (stuckNow || pinnedNow) {
            if (pinnedNow) pinnedTripped = true;
            learner.discardChunk();
            boolean wasArmed = armed;
            armed = false;
            ecu.cancelPending();
            boolean reverted = pinnedNow && prePinnedSnap != null && !current.same(prePinnedSnap) && rollbackPinned(f.t);
            event(f.t, Level.STOP, stuckNow
                    ? String.format(BR, "A sonda está parada em λ %.2f (±0,11 AFR por 4 s). Confira o sensor e o cabo antes de confiar no mapa.", lambda)
                    : (reverted
                            ? "Sonda presa no limite pobre: acerto desligado e VE revertida ao estado anterior ao evento. Alivie e confira."
                            : "Sonda presa no limite pobre: acerto desligado. Alivie e confira sensor e combustível."));
            say = stuckNow ? "A sonda parou de responder." : "Sonda no limite pobre. Alivie o pé.";
            if (wasArmed) say += " Acerto desligado.";
        }

        // Sustained lean mixture under load
        boolean lean = f.running() && stuck < 1 && !f.dfco && !f.hard && f.pressureRatio() >= .85 && f.tps >= 15 && f.pw > 1.3 && Math.abs(f.ae - 100) <= 1 && lambda > goal + .10;
        if (!lean) {
            leanSince = -1;
            leanSaid = false;
        } else {
            if (leanSince < 0) leanSince = f.t;
            leanSeconds += dt;
            if (f.t - leanSince >= .8 && !leanSaid) {
                leanSaid = true;
                event(f.t, Level.WARN, String.format(BR, "Pobre em carga: λ %.2f para alvo %.2f a %d RPM / %d %s.", lambda, goal, Math.round(f.rpm), Math.round(f.load), itb ? "%" : "kPa"));
                if (say == null) say = "Mistura pobre em carga. Alivie o pé.";
            }
        }

        if (!f.running()) h = "Motor parado";
        else if (f.anySensorFault()) h = "Falha de sensor na ECU";
        else if (hot || thermalPaused || f.clt >= settings.pauseTemp) h = "Água a " + Math.round(f.clt) + " °C: aprendizado em pausa (libera < " + settings.releaseTemp() + " °C)";
        else if (f.volt < 11.5 || f.volt > 15.8) h = String.format(BR, "Tensão em %.1f V", f.volt);
        else if (!f.sync) h = "Sem sincronismo";
        else if (stuck >= STUCK_LIMIT_S) h = "Sonda parada: a leitura não varia";
        else if (pinnedTripped || pinned >= PINNED_CRUISE_S) h = "Sonda presa no limite pobre";
        else if (f.t < holdUntil) h = "Retomando após interrupção";
        else if (!verified) h = f.t < settle || match.size() < 10 ? "Conferindo a tabela" : "A VE da ECU não confere com a do TunerStudio";
        else if (!proven) h = "Conferindo a tabela: varie um pouco o giro";
        hold = h;
        return say;
    }

    private boolean rollbackPinned(double t) {
        double[][] snap = prePinnedSnap;
        prePinnedSnap = null;
        if (snap == null) return false;
        try {
            if (read().sameAxes(base)) {
                current = store(snap);
                clearPendingBaseOffer();
                writePendingUntil = t + .6;
                match.clear();
                return true;
            }
        } catch (Exception e) {
            event(t, Level.STOP, "Não consegui reverter a VE após sonda presa: " + e.getMessage());
        }
        return false;
    }

    /** The ECU reports the VE it used (VE1). Decouples writePending from verified so writes never blind learning. */
    private void verify(Frame f) {
        if (!f.running() || f.rpm < current.rpm[0] || f.t < settle || f.t < writePendingUntil) return;
        int expected = current.q8(f.rpm, f.load);
        if (expected < 0) return;
        match.addLast(Math.abs(expected - f.ve1) <= 1);
        if (match.size() > 30) match.removeFirst();
        int ok = 0;
        for (boolean b : match) if (b) ok++;
        if (match.size() >= 10) verified = ok >= .85 * match.size();
        else if (match.size() - ok > 3) verified = false;
        if (proven) return;
        Frame p = doubt.isEmpty() ? null : doubt.get(doubt.size() - 1);
        if (p != null && Math.abs(f.rpm - p.rpm) < 25 && Math.abs(f.load - p.load) < 1.5) return;
        doubt.add(f);
        if (doubt.size() < ecu.points()) return;
        try {
            int way = ecu.orient(doubt);
            if (way == 2) {
                if (armed) disarm(f.t, "Orientação da tabela alterada automaticamente. Confira a VE antes de religar.");
                else event(f.t, Level.WARN, "Orientação da tabela ajustada automaticamente; conferindo VE novamente.");
                restart(read(), f.t);
            }
            proven = way == 1 && verified;
            if (way != 0 || doubt.size() > 150) doubt.clear();
        } catch (Exception e) {
            event(f.t, Level.WARN, "Não li a tabela VE: " + e.getMessage());
            doubt.clear();
        }
    }

    /** Follows edits made elsewhere (by hand, another tune, VE Analyze Live). While armed, repeated edits switch the Co-Pilot off. */
    void refresh(double t) {
        try {
            reloadSettings();
            Grid now = read();
            boolean axes = now.sameAxes(current);
            if (axes && now.same(current.v)) {
                if (restoreWatchAfterReboot && !restoreDismissed) refreshRestoreOffer(now);
                return;
            }
            if (!axes) {
                restart(now, t);
                if (restoreWatchAfterReboot && !restoreDismissed) refreshRestoreOffer(now);
                if (armed) disarm(t, "Os eixos da VE mudaram. Acerto desligado.");
                else event(t, Level.INFO, "VE com eixos novos: comecei a leitura de novo.");
                return;
            }
            learner.rebase(now);
            base = now;
            current = now;
            prePinnedSnap = null;
            recheck(t, 1.2);
            cancelBurn(t, "Burn cancelado: VE alterada externamente.");
            clearPendingBaseOffer();
            if ((restoreWatchAfterReboot || restoreFromDisk || restoreDiffCount > 0) && !restoreDismissed) {
                refreshRestoreOffer(now);
            }
            if (!armed) return;
            foreign = t - foreignAt < 60 ? foreign + 1 : 1;
            foreignAt = t;
            if (foreign >= 3) disarm(t, "Outra ferramenta está mudando a VE. Desligue o VE Analyze Live e ligue de novo.");
            else event(t, Level.WARN, "A VE foi editada por fora. Refiz a base com os valores atuais.");
        } catch (Exception e) {
            if (armed) disarm(t, "Perdi o acesso à tabela VE: " + e.getMessage());
        }
    }

    /** Arms live RAM writes after enforcing firmware capability and sensor fail-closed gates. */
    void arm(double t) throws Exception {
        reloadSettings();
        if (!caps.known()) {
            throw new IllegalStateException("Firmware desconhecido: acerto ao vivo bloqueado por segurança.");
        }
        if (!caps.linearTps() && (itb || nlTps)) {
            throw new IllegalStateException("Firmware v3.0 detectado: Stage B / NL-TPS exige FW v3.1 (M52v3.1-LTPS-AVR). Use Stage A em kPa.");
        }
        if (last != null && last.anySensorFault()) {
            throw new IllegalStateException("Falha de sensor ativa na ECU: resolva antes de ligar o acerto.");
        }
        if (stuck >= STUCK_LIMIT_S) {
            throw new IllegalStateException("Sonda parada: aguarde a leitura voltar a variar antes de ligar o acerto.");
        }
        if (pinnedTripped || pinned >= PINNED_CRUISE_S) {
            throw new IllegalStateException("Sonda presa no limite pobre: aguarde a leitura voltar para a faixa antes de ligar o acerto.");
        }
        refresh(t);
        // Explicit arm by operator clears any pending restore offer so future writes can update lastGoodVe.
        restoreWatchAfterReboot = false;
        restoreFromDisk = false;
        restoreDiffCount = 0;
        restoreDismissed = false;
        armed = true;
        foreign = 0;
        prePinnedSnap = null;
        event(t, Level.INFO, "Acerto ao vivo ligado: até ±8% por célula, só em RAM (" + caps.token + ").");
    }

    void disarm(double t, String why) {
        armed = false;
        rearmAfterGapPending = false;
        prePinnedSnap = null;
        ecu.cancelPending();
        event(t, Level.WARN, why);
    }

    /** True while frame conditions allow a Burn command (once held for 2 s continuous). */
    private static boolean burnSafeFrame(Frame f) {
        return f != null && f.volt >= BURN_MIN_VOLT
                && (!f.running() || (f.rpm < BURN_IDLE_RPM && f.tps < BURN_IDLE_TPS));
    }

    boolean readyToBurnNow(Frame f) {
        return ecu.canBurn() && ecu.online() && !ecu.replay() && verified && burnSafeFrame(f)
                && burnIdleSince >= 0 && f.t - burnIdleSince >= BURN_IDLE_HOLD_S;
    }

    /** Explicit operator-triggered Burn request. Executes now if safe; otherwise queues until idle 2 s (10 min TTL). */
    void requestBurn(double t) {
        if (burnCancelled.getAsBoolean()) {
            cancelBurn(t, "Fila de Burn cancelada pela tecla ESPAÇO.");
            return;
        }
        if (!ecu.canBurn()) throw new IllegalStateException("Burn indisponível nesta fonte.");
        if (ecu.replay()) throw new IllegalStateException("Log em reprodução: Burn bloqueado.");
        if (!verified) throw new IllegalStateException("Tabela ainda não conferida com a ECU.");
        if (burnState == BurnState.SENT) return;
        clearPendingBaseOffer();
        burnState = BurnState.QUEUED;
        burnQueuedAt = t;
        burnQueuedMonoNs = monoClock.getAsLong();
        burnMessage = "Burn na fila: aguardando lenta estável (< 1.200 RPM, < 2% TPS) por 2 s.";
        if (readyToBurnNow(last)) {
            executeBurn(t);
        } else {
            event(t, Level.INFO, "Burn na fila: será gravado após 2 s parado ou em lenta (expira em 10 min; ESPAÇO cancela).");
        }
    }

    void cancelBurn(double t, String why) {
        if (burnState != BurnState.QUEUED) return;
        burnState = BurnState.IDLE;
        burnMessage = "";
        event(t, Level.INFO, why);
    }

    void checkBurnQueueWall(double t) {
        if (burnState != BurnState.QUEUED) return;
        if (monoClock.getAsLong() - burnQueuedMonoNs >= (long) (BURN_QUEUE_EXPIRE_S * 1e9)) {
            cancelBurn(t, "Fila de Burn expirada após 10 min sem lenta estável.");
        }
    }

    private void executeBurn(double t) {
        if (burnCancelled.getAsBoolean()) {
            cancelBurn(t, "Fila de Burn cancelada pela tecla ESPAÇO.");
            return;
        }
        if (!readyToBurnNow(last)) return;
        try {
            ecu.burn();
        } catch (Ecu.MaybeSentException e) {
            burnsSent++;
            burnSentAt = t;
            burnSentAtReboot = reboots;
            burnSawPending = false;
            burnWindowHealthy = false;
            canAcceptNewBase = false;
            burnState = BurnState.UNCONFIRMED;
            burnMessage = "Burn não confirmado, repita.";
            burnStatusUntil = t + 10.0;
            event(t, Level.WARN, burnMessage + " " + e.getMessage());
            return;
        } catch (Exception e) {
            burnState = BurnState.IDLE;
            burnMessage = "";
            canAcceptNewBase = false;
            event(t, Level.WARN, "Falha ao enviar Burn: " + e.getMessage());
            return;
        }
        burnsSent++;
        burnSentAt = t;
        burnSentAtReboot = reboots;
        burnSawPending = false;
        burnWindowHealthy = true;
        canAcceptNewBase = false;
        burnState = BurnState.SENT;
        burnMessage = "Burn enviado… aguardando confirmação.";
        boolean trackPending = ecu.hasBurnPending() || (last != null && last.burnPendingKnown);
        if (!trackPending) {
            markBurnUnconfirmed(t, "Burn não confirmado, repita.");
        } else {
            event(t, Level.INFO, "Burn enviado para a ECU; aguardando confirmação (burnPending)…");
        }
    }

    private void updateBurn(Frame f) {
        if (burnSafeFrame(f)) {
            if (burnIdleSince < 0) burnIdleSince = f.t;
        } else {
            burnIdleSince = -1;
        }
        if ((burnState == BurnState.CONFIRMED || burnState == BurnState.UNCONFIRMED || (burnState == BurnState.IDLE && !burnMessage.isEmpty())) && burnStatusUntil > 0 && f.t >= burnStatusUntil) {
            if (burnState != BurnState.IDLE) burnState = BurnState.IDLE;
            burnMessage = "";
            burnStatusUntil = -1;
        }
        if (burnState == BurnState.QUEUED) {
            boolean frameExpired = burnQueuedAt >= 0 && f.t - burnQueuedAt >= BURN_QUEUE_EXPIRE_S;
            boolean wallExpired = monoClock.getAsLong() - burnQueuedMonoNs >= (long) (BURN_QUEUE_EXPIRE_S * 1e9);
            if (frameExpired || wallExpired) {
                cancelBurn(f.t, "Fila de Burn expirada após 10 min sem lenta estável.");
            } else if (readyToBurnNow(f)) {
                executeBurn(f.t);
            }
        } else if (burnState == BurnState.SENT) {
            if (!ecu.online() || !verified || f.volt < BURN_MIN_VOLT || liveDropLogged) {
                burnWindowHealthy = false;
            }
            if (f.burnPending) {
                burnSawPending = true;
            } else if (burnSawPending && verified && !liveDropLogged) {
                acceptAfterBurn(f.t, true);
            } else if (!burnSawPending && f.t - burnSentAt >= BURN_NO_FLAG_WINDOW_S) {
                if (burnWindowHealthy && verified && ecu.online() && !liveDropLogged) {
                    burnState = BurnState.UNCONFIRMED;
                    burnMessage = BURN_NO_FLAG_MSG;
                    burnStatusUntil = -1;
                    canAcceptNewBase = true;
                    event(f.t, Level.INFO, BURN_NO_FLAG_MSG);
                } else {
                    markBurnUnconfirmed(f.t, "Burn não confirmado, repita.");
                }
            } else if (f.t - burnSentAt >= BURN_CONFIRM_TIMEOUT_S) {
                markBurnUnconfirmed(f.t, "Burn não confirmado, repita.");
            }
        }
    }

    private void clearPendingBaseOffer() {
        canAcceptNewBase = false;
        if (burnState == BurnState.UNCONFIRMED && BURN_NO_FLAG_MSG.equals(burnMessage)) {
            burnState = BurnState.IDLE;
            burnMessage = "";
            burnStatusUntil = -1;
        }
    }

    /** Explicit operator confirmation after a healthy Burn window without a {@code burnPending} pulse. */
    void acceptNewBase(double t) {
        if (!canAcceptNewBase) throw new IllegalStateException("Nenhuma confirmação pendente de Burn.");
        if (!ecu.online() || liveDropLogged) throw new IllegalStateException("ECU offline ou em queda de comunicação.");
        if (ecu.replay()) throw new IllegalStateException("Log em reprodução: aceite de base bloqueado.");
        if (!verified) throw new IllegalStateException("Tabela não conferida com a ECU.");
        clearPendingBaseOffer();
        learner.rebase(current);
        base = current;
        prePinnedSnap = null;
        saveGoodVe(current);
        event(t, Level.INFO, "Nova base em RAM aceita pelo operador (limite ±8% reiniciado).");
    }

    private void markBurnUnconfirmed(double t, String msg) {
        burnState = BurnState.UNCONFIRMED;
        burnMessage = msg;
        burnStatusUntil = t + 8.0;
        canAcceptNewBase = false;
        // [H1] Do NOT rebase, change base, or overwrite lastGoodVe without confirmed burnPending transition!
        event(t, Level.WARN, msg + " — base mantida (não confirmada via burnPending).");
    }

    private boolean restoreProtected() {
        return !restoreDismissed && (restoreDiffCount > 0 || restoreWatchAfterReboot || restoreFromDisk);
    }

    private void saveGoodVe(Grid g) {
        if (restoreProtected()) return;
        lastGoodVe = g;
        lastGoodVeSavedAtMs = System.currentTimeMillis();
        restoreDiffCount = 0;
        onGoodVeSaved.run();
    }

    private void acceptAfterBurn(double t, boolean confirmed) {
        if (reboots != burnSentAtReboot) {
            burnState = BurnState.UNCONFIRMED;
            burnMessage = "Burn sem confirmação (a ECU reiniciou).";
            burnStatusUntil = t + 10.0;
            event(t, Level.WARN, burnMessage);
            return;
        }
        burnState = confirmed ? BurnState.CONFIRMED : BurnState.UNCONFIRMED;
        burnMessage = confirmed ? "Gravado" : "Burn não confirmado, repita.";
        burnStatusUntil = t + 8.0;
        canAcceptNewBase = false;
        learner.rebase(current);
        base = current;
        prePinnedSnap = null;
        saveGoodVe(current);
        event(t, Level.INFO, burnMessage + " — nova base em RAM aceita.");
    }

    /** Offers a previously persisted good VE backup; surfaces restore iff axes match and cells differ. */
    void offerSavedVe(Grid saved) {
        offerSavedVe(saved, System.currentTimeMillis(), false);
    }

    void offerSavedVe(Grid saved, long savedAtMs, boolean fromDisk) {
        if (saved == null || !saved.sameAxes(current)) {
            restoreDiffCount = 0;
            return;
        }
        lastGoodVe = saved;
        lastGoodVeSavedAtMs = savedAtMs;
        restoreFromDisk = fromDisk;
        restoreDismissed = false;
        int diff = StateStore.diffCells(saved, current);
        restoreDiffCount = diff > 0 ? diff : 0;
    }

    void dismissRestoreOffer(double t) {
        restoreDismissed = true;
        restoreWatchAfterReboot = false;
        restoreFromDisk = false;
        restoreDiffCount = 0;
        event(t, Level.INFO, "Oferta de restauração da VE dispensada.");
    }

    private void refreshRestoreOffer(Grid ecuNow) {
        try {
            Grid check = ecuNow != null ? ecuNow : read();
            if (lastGoodVe != null && check.sameAxes(lastGoodVe)) {
                int diff = StateStore.diffCells(lastGoodVe, check);
                restoreDiffCount = diff > 0 ? diff : 0;
            } else {
                restoreDiffCount = 0;
            }
        } catch (Exception ignored) {
            restoreDiffCount = 0;
        }
    }

    /** Restores {@link #lastGoodVe} to ECU RAM with orientation-aware write and readback check. */
    void restoreSavedVe(double t) throws Exception {
        if (lastGoodVe == null) throw new IllegalStateException("Nenhuma VE salva para restaurar.");
        if (restoreFromDisk && last == null && ecu.online()) {
            throw new IllegalStateException("Backup de sessão anterior: aguarde leitura de RPM/TPS parado ou em lenta para restaurar.");
        }
        if (restoreFromDisk && last != null && last.running() && (last.rpm >= BURN_IDLE_RPM || last.tps >= BURN_IDLE_TPS)) {
            throw new IllegalStateException("Backup de sessão anterior: pare o motor ou deixe em lenta (< 1.200 RPM, < 2% TPS) para restaurar.");
        }
        Grid ecuNow = read();
        if (!ecuNow.sameAxes(lastGoodVe)) throw new IllegalStateException("Os eixos do mapa atual não batem com a VE salva.");
        int n = StateStore.diffCells(lastGoodVe, ecuNow);
        if (n <= 0) {
            if (!verified) {
                throw new IllegalStateException("A VE da ECU não confere com a do TunerStudio; não é possível confirmar restauração.");
            }
            restoreDiffCount = 0;
            restoreWatchAfterReboot = false;
            restoreFromDisk = false;
            return;
        }
        Grid back = store(lastGoodVe.v);
        current = back;
        learner.rebase(back);
        lastGoodVe = back;
        lastGoodVeSavedAtMs = System.currentTimeMillis();
        restoreDiffCount = 0;
        restoreWatchAfterReboot = false;
        restoreFromDisk = false;
        restoreDismissed = false;
        clearPendingBaseOffer();
        recheck(t, 1.0);
        onGoodVeSaved.run();
        event(t, Level.INFO, "VE restaurada (" + n + " células) com leitura de volta conferida.");
    }

    static String regionLabel(int rf) {
        return rf >= 0 && rf < Guide.REGIONS.length ? Guide.REGIONS[rf] : "Todas (Auto)";
    }

    /** Restricts RAM writes and guidance to one region (-1 = Auto/all); never suppresses lean high-load protection. */
    void setRegionFocus(double t, int rf) {
        int clamped = rf >= 0 && rf < Guide.REGIONS.length ? rf : -1;
        if (clamped == regionFocus) return;
        regionFocus = clamped;
        logSink.accept(String.format(Locale.US, "[MODE] t=%.1fs faixa=%s", t, regionLabel(clamped)));
    }

    /** Highest and lowest whole VE a cell may reach from this base; rounding never adds to the +-8 %. */
    private double top(int k) { return Math.floor(base.cell(k) * (1 + AUTHORITY) + 1e-9); }

    private double bottom(int k) { return Math.ceil(base.cell(k) * (1 - AUTHORITY) - 1e-9); }

    /** Desired value of a cell within authority, or its current value when evidence is not good enough. */
    double wanted(int k) {
        double now = current.cell(k), start = base.cell(k), sd = learner.sd(k), target = start * (1 + learner.x[k]);
        if (!Double.isFinite(target) || !Double.isFinite(sd)) return now;
        boolean high = isHighLoadRow(base.load[k / base.cols()]);
        // In Stage A MAP, top rows mix part-throttle and WOT: thirst (post-Huber) keeps WOT safe.
        if (!itb && high && learner.thirst[k] > -1) target = Math.max(target, start * (1 + learner.thirst[k]));
        if (target > now) {
            boolean uncensoredAdd = sd <= .045 && learner.seconds[k] >= .35;
            // Tobit-censored lean holes keep sd >= 0.05 by design (never settled/trimmed),
            // yet must still receive bounded fuel additions up to +8% to pull AFR off the rail.
            boolean tobitAdd = learner.lean[k] >= .5 && sd <= .09 && learner.x[k] > .02;
            if (!uncensoredAdd && !tobitAdd) return now;
            return Math.max(now, Math.min(top(k), target));
        }
        // Removing fuel needs uncensored proof, tight uncertainty, and at high load explicit track mode.
        if (!(sd <= .03) || learner.uncensoredSeconds[k] < (learner.visits[k] < 2 ? 2.2 : 1.2)) return now;
        if (high && (!trackMode || !itb && learner.wide[k] < 1)) return now;
        return Math.min(now, Math.max(bottom(k), target));
    }

    private void write(double t) throws Exception {
        Grid seen = read();
        if (!seen.sameAxes(current) || !seen.same(current.v)) {
            refresh(t);
            return;
        }
        double[][] v = Grid.copy(current.v);
        int n = 0, c = base.cols(), rf = regionFocus;
        for (int k = 0; k < base.size(); k++) {
            double now = current.cell(k), d = wanted(k) - now, limit = Math.max(1, STEP * now);
            d = Math.max(-limit, Math.min(limit, d));
            double next = Math.max(1, Math.min(255, Math.rint(now + d)));
            if (Math.abs(d) < .6 || next == now) continue;
            if (rf >= 0) {
                double load = base.load[k / c];
                int z = Guide.regionFor(base.rpm[k % c], load, ratio(load), itb);
                boolean highLoadSafetyAdd = d > 0 && isHighLoadRow(load);
                if (z != rf && !highLoadSafetyAdd) continue;
            }
            v[k / c][k % c] = next;
            n++;
        }
        if (n == 0) return;
        Grid back = store(v);
        StringBuilder diff = new StringBuilder();
        for (int k = 0; k < base.size(); k++) if (v[k / c][k % c] != current.cell(k)) {
            changed[k]++;
            if (diff.length() > 0) diff.append(',');
            diff.append((int) base.rpm[k % c]).append('/').append((int) base.load[k / c])
                .append(':').append((int) current.cell(k)).append("->").append((int) v[k / c][k % c]);
        }
        current = back;
        lastWrite = t;
        wroteOnce = true;
        writes++;
        clearPendingBaseOffer();
        saveGoodVe(back);
        logSink.accept(String.format(Locale.US, "[WRITE] t=%.1fs #%d cells=%d [%s]", t, writes, n, diff));
        // Decouple writePending from verified: do not clear verified=false here so learning stays active.
        match.clear();
        writePendingUntil = t + .6;
    }

    /** Sends the table and polls readback off-EDT until TunerStudio shows exactly what was sent. */
    private Grid store(double[][] v) throws Exception {
        ecu.setTable("veTable", v);
        Grid back = read();
        for (int i = 0; i < 12 && !back.same(v); i++) {
            Thread.sleep(40);
            back = read();
        }
        if (back.same(v)) return back;
        current = back;
        throw new IllegalStateException("a tabela lida de volta é diferente da enviada");
    }

    /** Puts back the table that was in RAM when this base was accepted. */
    void undo(double t) throws Exception {
        armed = false;
        rearmAfterGapPending = false;
        prePinnedSnap = null;
        clearPendingBaseOffer();
        cancelBurn(t, "Burn cancelado: VE desfeita.");
        if (!read().sameAxes(base)) throw new IllegalStateException("o mapa aberto tem outros eixos");
        current = store(base.v);
        lastGoodVe = current;
        lastGoodVeSavedAtMs = System.currentTimeMillis();
        restoreDiffCount = 0;
        restoreWatchAfterReboot = false;
        restoreFromDisk = false;
        restoreDismissed = false;
        onGoodVeSaved.run();
        recheck(t, 1);
        event(t, Level.INFO, "VE restaurada para o início da sessão.");
    }

    /** Re-baselines learning to {@code current} (called after confirmed Burn, or directly in multi-base unit tests). */
    void accept(double t) {
        learner.rebase(current);
        base = current;
        prePinnedSnap = null;
        saveGoodVe(current);
        event(t, Level.INFO, "Mapa aceito como nova base em RAM.");
    }

    /** Cell that the corrections left standing out most from its neighbours, at least 6 % and more than before; -1 when the surface is as even as it was. */
    int spike() {
        int worst = -1, c = base.cols(), n = base.size();
        double top = .02;
        for (int k = 0; k < n; k++) {
            if (current.cell(k) == base.cell(k)) continue;
            double now = 0, was = 0;
            int m = 0;
            for (int z : new int[] {k - c, k + c, k % c > 0 ? k - 1 : -1, k % c < c - 1 ? k + 1 : -1}) if (z >= 0 && z < n) {
                now += current.cell(z);
                was += base.cell(z);
                m++;
            }
            double out = Math.abs(current.cell(k) * m / now - 1), more = out - Math.abs(base.cell(k) * m / was - 1);
            if (out > .06 && more > top) {
                top = more;
                worst = k;
            }
        }
        return worst;
    }

    int pending() {
        int n = 0;
        for (int k = 0; k < base.size(); k++) if (Math.abs(wanted(k) - current.cell(k)) >= .6) n++;
        return n;
    }

    /** Reached the +-8 % limit but still asks for more in the same direction: only a new base lets it continue. */
    boolean limited(int k) {
        double now = current.cell(k), more = base.cell(k) * (1 + learner.x[k]) - now, slack = Math.max(.6, .015 * now);
        double sd = learner.sd(k);
        return sd < .045 && (now >= top(k) && more > slack || now <= bottom(k) && more < -slack);
    }

    int atLimit() {
        int n = 0;
        for (int k = 0; k < base.size(); k++) if (limited(k)) n++;
        return n;
    }
}
