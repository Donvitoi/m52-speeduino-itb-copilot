package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;

/**
 * Estimates how far the VE table is from what the engine asks for using a Bierman {@code UDU^T}
 * scalar Kalman filter with an anisotropic Matérn-3/2 physical prior, Schur covariance barriers
 * (WOT 88/90 kPa, ITB 50% Markov 3-state, VANOS), Huber IRLS outlier protection, and one-sided
 * Tobit/Inverse-Mills updates for wideband lean-rail censoring.
 *
 * <p>Every observation is an absolute statement "at this point the engine needs VE_used * lambda/target * EGO",
 * so corrections already written to RAM are never double-counted.
 */
final class Learner {
    static final double RAIL_ODG = 1.10;        // 16.17 AFR @ 14.7 — 3 LSBs below ODG Faixa 1 5 V rail (16.488 AFR)
    static final double RAIL_CAN = 1.17;        // CAN1 LSU 4.9 (> 17.5 AFR rail)
    static final double RAIL = RAIL_ODG;        // default analog ODG threshold
    static final double PRIOR = .14, HOLD = .25;
    private static final double MIN_D = 1e-8;
    private static final double TOBIT_MIN_SD = 0.05;
    private static final double HUBER_K = 3.0;
    private static final double HARD_REJECT_Z = 8.0;
    private static final double SQRT3 = Math.sqrt(3.0);
    private static final double INV_SQRT_2PI = 1.0 / Math.sqrt(2.0 * Math.PI);

    // Port film + exhaust + sensor transport delay (s) vs RPM.
    private static final double[] LAG_RPM = {800, 1200, 1800, 2300, 2700, 3500, 5000, 6500};
    private static final double[] LAG_S = {.60, .55, .42, .30, .22, .17, .12, .10};

    Grid base;
    final double stoich;
    final boolean itbMode;
    final double railLambda;
    final double[] x, seconds, uncensoredSeconds, lean, lastSeen;
    final double[] thirst;          // Stage A MAP only (post-Huber): second hungriest stretch in shared top rows
    final double[] wide;            // seconds measured with throttles wide open
    final double[] peak;
    final int[] visits;
    final double[][] u;             // Bierman unit upper-triangular factor U (P = U * diag(D) * U^T)
    final double[] d;               // Bierman strictly positive diagonal factor D >= 1e-8
    String reason = "Aguardando dados";
    boolean learning;
    int observations;
    double warm;                    // seconds after a start in which the sensor is not trusted
    int minClt = Settings.DEFAULT_MIN_CLT;
    int pauseTemp = Settings.DEFAULT_PAUSE;
    int releaseTemp = Settings.DEFAULT_PAUSE - Settings.RELEASE_OFFSET;
    private boolean cltPaused;

    private final ArrayDeque<Frame> history = new ArrayDeque<>();
    private Frame last;
    private double started = -1e9, afrRef, moved, afrRpm0, afrMap0;
    private boolean stopped, afrMovedEngine;
    private final ArrayList<Double> ys = new ArrayList<>();
    private double[] sum;
    private double chunkStart, chunkEnd, prevEnd = -99;
    private int censored, opened, prevCell = -1, dwell;
    private final double[] workF, workV, workK;

    Learner(Grid base, double stoich) {
        this(base, stoich, false, RAIL_ODG);
    }

    Learner(Grid base, double stoich, boolean itbMode, double railLambda) {
        this.base = base;
        this.stoich = stoich;
        this.itbMode = itbMode;
        this.railLambda = railLambda;
        int n = base.size();
        x = new double[n];
        seconds = new double[n];
        uncensoredSeconds = new double[n];
        lean = new double[n];
        lastSeen = new double[n];
        thirst = new double[n];
        wide = new double[n];
        peak = new double[n];
        Arrays.fill(thirst, -1);
        Arrays.fill(peak, -1);
        Arrays.fill(lastSeen, -99);
        visits = new int[n];
        u = new double[n][n];
        d = new double[n];
        sum = new double[n];
        workF = new double[n];
        workV = new double[n];
        workK = new double[n];
        initPrior();
    }

    /**
     * Builds the physical anisotropic Matérn-3/2 prior in (ln RPM, phi(load)) modulated by guaranteed-PSD
     * Schur covariance barriers (WOT 88/90 kPa, ITB 50% 3-state Markov, VANOS) and factors P = U * D * U^T.
     */
    private void initPrior() {
        int n = base.size(), c = base.cols();
        double s2 = PRIOR * PRIOR;
        double jitter = 1e-4 * s2;
        double[][] m = new double[n][n];

        double[] lnRpm = new double[c];
        for (int i = 0; i < c; i++) lnRpm[i] = Math.log(Math.max(200.0, base.rpm[i]));
        double[] phiLoad = new double[base.rows()];
        for (int j = 0; j < base.rows(); j++) phiLoad[j] = phi(base.load[j], itbMode);

        double lRpm = 0.24;         // ~27% RPM step correlation length (~1.1-1.3 cells)
        double lLoad = itbMode ? 0.14 : 0.12;

        for (int a = 0; a < n; a++) {
            int ja = a / c, ia = a % c;
            double ra = base.rpm[ia], la = base.load[ja];
            int zaItb = itbZone(la);
            boolean zaWot = !itbMode && la >= 89.0;
            boolean zaVanos = vanosZone(ra, la, itbMode);
            for (int b = a; b < n; b++) {
                int jb = b / c, ib = b % c;
                double rb = base.rpm[ib], lb = base.load[jb];
                double dr = (lnRpm[ia] - lnRpm[ib]) / lRpm;
                double dl = (phiLoad[ja] - phiLoad[jb]) / lLoad;
                double dist = Math.hypot(dr, dl);
                double kMat = (1.0 + SQRT3 * dist) * Math.exp(-SQRT3 * dist);

                double barrier = 1.0;
                // Stage A WOT Schur barrier across 88 <-> 90 kPa
                if (!itbMode && zaWot != (lb >= 89.0)) barrier *= 0.15;
                // Stage B ITB 3-state Markov barrier G(0.45, 0.25) across 50% switch
                if (itbMode) {
                    int diff = Math.abs(zaItb - itbZone(lb));
                    if (diff == 1) barrier *= 0.45;
                    else if (diff == 2) barrier *= 0.25;
                }
                // VANOS operating-region Schur barrier
                if (zaVanos != vanosZone(rb, lb, itbMode)) barrier *= 0.55;

                double val = s2 * kMat * barrier + (a == b ? jitter : 0.0);
                m[a][b] = val;
                m[b][a] = val;
            }
        }
        factorUd(m);
    }

    private static double phi(double load, boolean itb) {
        if (itb) {
            // Normalize SD (0..50) and AN (50..100) symmetrically around the switch at 0.5
            return load / 100.0;
        }
        // Compress high-kPa region mildly so 80..90 kPa has physical spacing matching manifold density
        return Math.log(Math.max(10.0, load) / 16.0) / Math.log(92.0 / 16.0);
    }

    private static int itbZone(double load) {
        if (load <= 48.0) return 0;
        if (load <= 52.0) return 1;
        return 2;
    }

    private static boolean vanosZone(double rpm, double load, boolean itb) {
        return rpm >= 1500.0 && rpm <= 4800.0 && (itb ? load >= 40.0 : load >= 60.0);
    }

    /** Reverse Cholesky factorization P = U * diag(D) * U^T on upper triangle of {@code m}. */
    private void factorUd(double[][] m) {
        int n = d.length;
        for (int i = 0; i < n; i++) Arrays.fill(u[i], 0.0);
        for (int j = n - 1; j >= 0; j--) {
            double dj = m[j][j];
            if (!Double.isFinite(dj) || dj < MIN_D) dj = MIN_D;
            d[j] = dj;
            u[j][j] = 1.0;
            double invD = 1.0 / dj;
            for (int i = 0; i < j; i++) u[i][j] = m[i][j] * invD;
            for (int i = 0; i < j; i++) {
                double factor = u[i][j] * dj;
                for (int k = 0; k <= i; k++) m[k][i] -= u[k][j] * factor;
            }
        }
    }

    static double interp(double[] xs, double[] ys, double v) {
        if (!Double.isFinite(v)) return ys[0];
        if (v <= xs[0]) return ys[0];
        for (int i = 1; i < xs.length; i++) if (v <= xs[i]) {
            double span = xs[i] - xs[i - 1];
            return span <= 0 ? ys[i - 1] : ys[i - 1] + (ys[i] - ys[i - 1]) * (v - xs[i - 1]) / span;
        }
        return ys[ys.length - 1];
    }

    static double lag(double rpm) { return interp(LAG_RPM, LAG_S, rpm); }

    /** Marginal posterior standard deviation sqrt(P_kk) computed directly from UDU^T; NaN on corruption (fail-closed). */
    double sd(int k) {
        double v = d[k];
        double[] row = u[k];
        int n = d.length;
        for (int j = k + 1; j < n; j++) {
            double uij = row[j];
            if (uij != 0.0) v += uij * uij * d[j];
        }
        return Double.isFinite(v) && v >= 0.0 ? Math.sqrt(v) : Double.NaN;
    }

    /** Remaining error of a table cell; positive means the engine wants more fuel than {@code now} gives. */
    double error(int k, double now) { return (1 + x[k]) * base.cell(k) / now - 1; }

    /** A cell is settled only with uncensored evidence (never from rail-only Tobit updates) and tight uncertainty. */
    boolean settled(int k, double now) {
        double s = sd(k);
        return uncensoredSeconds[k] >= 1.0 && s <= .03 && Math.abs(error(k, now)) <= .024;
    }

    /** Feeds one record. Returns true when it was used as evidence. */
    boolean offer(Frame f, double dutyLimit) {
        if (f == null || !f.finiteCore()) {
            discardChunk();
            reason = "Dados inválidos (NaN)";
            learning = false;
            return false;
        }
        if (last != null && f.t == last.t) return learning;
        boolean gap = last == null || f.t < last.t || f.t - last.t > .35;
        if (gap) {
            close();
            history.clear();
        }
        if (gap || Math.abs(f.afr - afrRef) > 0.11) {
            afrRef = f.afr;
            afrRpm0 = f.rpm;
            afrMap0 = f.map;
            afrMovedEngine = false;
            moved = f.t;
        } else if (Math.abs(f.rpm - afrRpm0) > 80.0 || Math.abs(f.map - afrMap0) > 3.0) {
            afrMovedEngine = true;
        }
        if (!f.running()) stopped = true;
        else if (stopped) {
            stopped = false;
            started = f.t;
        }
        last = f;
        history.addLast(f);
        while (f.t - history.peekFirst().t > 3.2) history.removeFirst();
        reason = refuse(f, dutyLimit);
        learning = reason.isEmpty();
        if (!learning) {
            close();
            return false;
        }
        double lag = lag(f.rpm), want = f.t - lag;
        Frame ev = null, before = null, after = null, prev = null;
        for (Frame h : history) {
            if (ev != null && after == null) after = h;
            if (ev == null || Math.abs(h.t - want) < Math.abs(ev.t - want)) {
                before = prev;
                ev = h;
                after = null;
            }
            prev = h;
        }
        if (ev == null || !validDelayed(ev)) {
            close();
            reason = "Evento defasado inválido";
            learning = false;
            return false;
        }
        double n = 1, r = ev.rpm, l = ev.load;
        if (before != null && before.finiteCore()) { r += before.rpm; l += before.load; n++; }
        if (after != null && after.finiteCore()) { r += after.rpm; l += after.load; n++; }
        r /= n;
        l /= n;
        double baseVe = base.at(r, l);
        if (!Double.isFinite(baseVe) || baseVe <= 0) {
            close();
            return false;
        }
        double lambda = f.afr / stoich;
        boolean rail = lambda >= railLambda;
        double effLambda = rail ? railLambda : lambda;
        double need = ev.ve1 * effLambda / (ev.target / stoich) * ev.ego / 100.0 / baseVe - 1.0;
        if (!Double.isFinite(need)) {
            discardChunk();
            return false;
        }
        if (ys.isEmpty()) chunkStart = f.t;
        chunkEnd = f.t;
        ys.add(need);
        if (rail) censored++;
        if (ev.tps >= 70) opened++;
        base.basis(r, l, 1, sum);
        if (chunkEnd - chunkStart >= .45) close();
        return true;
    }

    private boolean validDelayed(Frame ev) {
        return ev.finiteCore()
                && ev.sync
                && !ev.anySensorFault()
                && ev.ve1 >= 1.0 && ev.ve1 <= 255.0
                && ev.target > 0.6 * stoich && ev.target < 1.3 * stoich
                && ev.ego >= 50.0 && ev.ego <= 150.0;
    }

    void applySettings(Settings s) {
        if (s == null) return;
        s.normalize();
        minClt = s.minClt;
        pauseTemp = s.pauseTemp;
        releaseTemp = s.releaseTemp();
        if (last != null && cltPaused && last.clt < releaseTemp) cltPaused = false;
    }

    private String refuse(Frame f, double dutyLimit) {
        if (!f.running()) return "Motor parado";
        if (!f.sync) return "Sem sincronismo";
        if (f.tpsFault()) return "Falha de TPS ativa";
        if (f.baroFault()) return "Falha de Baro ativa";
        if (f.wboFault()) return "Falha da sonda wideband";
        if (f.clt < minClt) return "Motor frio: " + Math.round(f.clt) + " °C";
        if (f.clt >= pauseTemp) cltPaused = true;
        else if (cltPaused && f.clt < releaseTemp) cltPaused = false;
        if (cltPaused) return "Água a " + Math.round(f.clt) + " °C (libera < " + releaseTemp + " °C)";
        if (f.ase()) return "Enriquecimento pós-partida";
        if (f.t - started < warm) return "Sonda aquecendo após a partida";
        if (f.wue > 101) return "Enriquecimento de aquecimento";
        if (f.hard) return "Limitador de giro";
        if (f.dfco) return "Corte em desaceleração";
        if (f.overrun()) return "Freio-motor";
        if (Math.abs(f.ae - 100) > 1) return "Enriquecimento de aceleração";
        if (f.duty >= dutyLimit - .7) return "Injetor no teto: VE não manda aqui";
        double lambda = f.afr / stoich;
        if (!(lambda > .655 && lambda < 1.5)) return "Sonda fora da faixa";
        if (lambda < railLambda && f.t - moved > (afrMovedEngine ? 1.2 : 1.8)) return "Sonda parada: a leitura não varia";
        if (!(f.target > .6 * stoich && f.target < 1.3 * stoich)) return "Alvo de mistura fora da faixa";
        if (lambda >= railLambda && (f.tps < 1.5 || f.rpm < 1000)) return "Sonda no limite pobre";
        double from = f.t - lag(f.rpm) - HOLD;
        if (history.peekFirst().t > from + .1) return "Juntando histórico da sonda";
        double m0 = 1e9, m1 = -1e9, r0 = 1e9, r1 = -1e9, t0 = 1e9, t1 = -1e9;
        for (Frame h : history) {
            if (h.t < from) continue;
            if (h.dfco || h.hard || h.anySensorFault() || Math.abs(h.ae - 100) > 1 || h.overrun() || h.pw < 1.15) return "Assentando após transiente";
            if (h.vvt != f.vvt) return "VANOS acabou de mudar";
            m0 = Math.min(m0, h.load);
            m1 = Math.max(m1, h.load);
            r0 = Math.min(r0, h.rpm);
            r1 = Math.max(r1, h.rpm);
            t0 = Math.min(t0, h.tps);
            t1 = Math.max(t1, h.tps);
        }
        if (t1 - t0 > 2.5) return "Pedal mexendo";
        if (m1 - m0 > 5) return "Carga variando";
        if (r1 - r0 > .07 * f.rpm + 40) return "Giro variando";
        return "";
    }

    /** Symmetric median of sorted array {@code s} (exact average of two middle elements when n is even). */
    static double medianSorted(double[] s) {
        int n = s.length;
        return (n & 1) == 1 ? s[n / 2] : 0.5 * (s[n / 2 - 1] + s[n / 2]);
    }

    /** Discards the in-progress chunk without committing it (used on reboots, sensor faults, or NaN). */
    void discardChunk() {
        ys.clear();
        censored = 0;
        opened = 0;
        Arrays.fill(sum, 0);
        history.clear();
        last = null;
        prevCell = -1;
    }

    /** Ends the current steady stretch and turns it into one robust, rate-invariant observation. */
    void close() {
        int n = ys.size();
        double span = chunkEnd - chunkStart;
        if (n >= 3 && span >= .20) {
            double[] b = new double[sum.length];
            int top = 0;
            for (int i = 0; i < b.length; i++) {
                b[i] = sum[i] / n;
                if (b[i] > b[top]) top = i;
            }
            dwell = top == prevCell && chunkStart - prevEnd < 1 ? dwell + 1 : 0;
            prevCell = top;
            prevEnd = chunkEnd;
            double[] s = new double[n];
            for (int i = 0; i < n; i++) s[i] = ys.get(i);
            Arrays.sort(s);
            double y = medianSorted(s);
            for (int i = 0; i < n; i++) s[i] = Math.abs(ys.get(i) - y);
            Arrays.sort(s);
            boolean rail = censored * 2 >= n;
            double noise = 1.4826 * medianSorted(s);
            // Rate-invariant effective sample count proportional to duration (seconds), identical at 15 Hz or 50 Hz.
            double duration = span + 0.066;
            double effSamples = Math.max(1.0, duration * 3.0);
            double var = (.0005 + noise * noise / effSamples) * (1.0 + .5 * dwell);
            if (opened * 2 >= n) for (int i = 0; i < b.length; i++) if (b[i] >= .15) wide[i] += duration * b[i];
            observe(b, y, rail ? Math.max(var, .0016) : var, rail, duration, chunkEnd);
        }
        ys.clear();
        censored = 0;
        opened = 0;
        Arrays.fill(sum, 0);
    }

    /**
     * Bierman {@code UDU^T} Kalman update with Huber IRLS on total innovation {@code s0} and
     * one-sided Tobit / Inverse-Mills handling when {@code lowerBound == true}.
     */
    void observe(double[] w, double y, double var, boolean lowerBound, double span, double time) {
        if (!Double.isFinite(y) || !Double.isFinite(var) || !(var > 0) || !Double.isFinite(span) || span <= 0) return;
        int n = w.length;
        double vi = 0;
        for (int i = 0; i < n; i++) {
            if (!Double.isFinite(w[i])) return;
            vi += w[i] * base.cell(i);
        }
        if (!(vi > 0) || !Double.isFinite(vi)) return;

        double[] b = new double[n];
        double predicted = 0;
        for (int i = 0; i < n; i++) {
            b[i] = w[i] * base.cell(i) / vi;
            predicted += b[i] * x[i];
        }

        // f = U^T * b, v = D .* f, pPred = f^T * v = b^T * P * b
        double pPred = 0.0;
        for (int j = 0; j < n; j++) {
            double fj = b[j];
            for (int i = 0; i < j; i++) {
                double bi = b[i];
                if (bi != 0.0) fj += u[i][j] * bi;
            }
            workF[j] = fj;
            workV[j] = d[j] * fj;
            pPred += fj * workV[j];
        }
        double s0 = pPred + var;
        if (!(s0 > 0) || !Double.isFinite(s0)) return;

        double residual = y - predicted;
        double z = residual / Math.sqrt(s0);
        if (!Double.isFinite(z)) return;

        // Hard reject non-censored gross glitches (|z| > 8) before mutating counters or state
        if (!lowerBound && Math.abs(z) > HARD_REJECT_Z) return;

        // Huber IRLS inflation on total innovation variance s0 (computed BEFORE thirst/peak so outliers are damped)
        double rEff = var;
        if (Math.abs(z) > HUBER_K) {
            rEff = var + s0 * (Math.abs(z) / HUBER_K - 1.0);
        }

        // Record dwell/coverage metadata (thirst/peak restricted strictly to Stage A MAP post-Huber)
        for (int i = 0; i < n; i++) {
            if (w[i] >= .15) {
                seconds[i] += span * w[i];
                if (lowerBound) lean[i] += span * w[i];
                else uncensoredSeconds[i] += span * w[i];
                if (!itbMode && w[i] >= .35) {
                    double hungry = y - Math.sqrt(rEff);
                    thirst[i] = Math.max(thirst[i], Math.min(peak[i], hungry));
                    peak[i] = Math.max(peak[i], hungry);
                }
                if (w[i] >= .3) {
                    if (time - lastSeen[i] > 2) visits[i]++;
                    lastSeen[i] = time;
                }
            }
        }
        observations++;

        if (lowerBound) {
            tobitUpdate(y, predicted, pPred, rEff);
        } else {
            biermanUpdate(residual, rEff);
        }
    }

    /**
     * Exact one-sided Tobit / Inverse-Mills moment-matched update for Y >= y_rail.
     * Always pushes mean up into the feasible region while refusing to collapse sd below {@link #TOBIT_MIN_SD}.
     */
    private void tobitUpdate(double yRail, double predicted, double pPred, double rEff) {
        int n = d.length;
        double sigmaP = Math.sqrt(Math.max(1e-12, pPred + rEff));
        double alpha = (yRail - predicted) / sigmaP;
        if (alpha < -3.0) return;

        double mills;
        if (alpha > 6.0) {
            mills = alpha + 1.0 / alpha;
        } else {
            double pdf = INV_SQRT_2PI * Math.exp(-0.5 * alpha * alpha);
            double survival = 0.5 * erfc(alpha / Math.sqrt(2.0));
            mills = pdf / Math.max(1e-12, survival);
        }
        if (!Double.isFinite(mills) || mills <= 0.0) return;

        // Compute Pb = U * v (since v = D * U^T * b)
        double[] pb = workK;
        for (int i = 0; i < n; i++) {
            double acc = workV[i];
            double[] row = u[i];
            for (int j = i + 1; j < n; j++) {
                double uij = row[j];
                if (uij != 0.0) acc += uij * workV[j];
            }
            pb[i] = acc;
        }
        // Cap single censored step cleanly; only enrich positively correlated cells (never lean a neighbor from a rail hit)
        double stepScale = Math.min(2.5, mills) / sigmaP;
        for (int i = 0; i < n; i++) if (pb[i] > 0.0) x[i] += pb[i] * stepScale;

        // Moment-matched covariance update only when uncertainty is well above TOBIT_MIN_SD floor
        double deltaM = Math.max(0.0, Math.min(0.40, mills * (mills - alpha)));
        if (deltaM > 1e-4 && Math.sqrt(Math.max(0.0, pPred)) > TOBIT_MIN_SD * 1.15) {
            double sTarget = (sigmaP * sigmaP) / deltaM;
            double rTobit = Math.max(rEff, sTarget - pPred);
            // Save diagonal floor check: run Bierman covariance update with zero mean shift
            biermanCovarianceOnly(rTobit);
        }
    }

    /** Standard Bierman scalar measurement update of (x, U, D) with exact PSD preservation (zero +4e-7 drift). */
    private void biermanUpdate(double residual, double rEff) {
        int n = d.length;
        double alpha = rEff;
        for (int j = 0; j < n; j++) {
            double beta = alpha;
            double fj = workF[j];
            double vj = workV[j];
            alpha = beta + fj * vj;
            if (!(alpha > 0) || !Double.isFinite(alpha)) return;
            double lam = -fj / beta;
            d[j] = Math.max(MIN_D, d[j] * (beta / alpha));
            for (int i = 0; i < j; i++) {
                double t = u[i][j];
                u[i][j] = t + lam * workK[i];
                workK[i] += vj * t;
            }
            workK[j] = vj;
        }
        double gainScale = residual / alpha;
        for (int i = 0; i < n; i++) x[i] += workK[i] * gainScale;
    }

    private void biermanCovarianceOnly(double rEff) {
        int n = d.length;
        double alpha = rEff;
        double minDFloor = TOBIT_MIN_SD * TOBIT_MIN_SD;
        for (int j = 0; j < n; j++) {
            double beta = alpha;
            double fj = workF[j];
            double vj = workV[j];
            alpha = beta + fj * vj;
            if (!(alpha > 0) || !Double.isFinite(alpha)) return;
            double lam = -fj / beta;
            double nextD = d[j] * (beta / alpha);
            // Never shrink D below TOBIT_MIN_SD^2 from censored-only observations
            d[j] = Math.max(Math.min(d[j], minDFloor), Math.max(MIN_D, nextD));
            for (int i = 0; i < j; i++) {
                double t = u[i][j];
                u[i][j] = t + lam * workK[i];
                workK[i] += vj * t;
            }
            workK[j] = vj;
        }
    }

    /** Abramowitz & Stegun 7.1.26 complementary error function (max abs error < 1.5e-7). */
    private static double erfc(double z) {
        double a = Math.abs(z);
        double t = 1.0 / (1.0 + 0.3275911 * a);
        double poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
        double r = poly * Math.exp(-a * a);
        return z >= 0.0 ? r : 2.0 - r;
    }

    /** The next record does not continue the last one: another log starts, or the car takes over again. */
    void fresh() {
        close();
        history.clear();
        last = null;
        stopped = false;
        started = -1e9;
        prevCell = -1;
        Arrays.fill(lastSeen, -99);
    }

    /**
     * Expresses the exact same posterior against a new reference table {@code now}.
     * Closes any buffered chunk first, then applies the exact similarity transform
     * {@code P' = R P R = (R U R^-1)(R^2 D)(R U R^-1)^T}.
     */
    void rebase(Grid now) {
        close();
        int n = x.length;
        double[] r = new double[n];
        for (int k = 0; k < n; k++) {
            double ratio = base.cell(k) / Math.max(1.0, now.cell(k));
            r[k] = ratio;
            x[k] = (1 + x[k]) * ratio - 1;
            if (thirst[k] > -1) thirst[k] = (1 + thirst[k]) * ratio - 1;
            if (peak[k] > -1) peak[k] = (1 + peak[k]) * ratio - 1;
        }
        for (int a = 0; a < n; a++) {
            d[a] = Math.max(MIN_D, d[a] * r[a] * r[a]);
            double[] row = u[a];
            for (int b = a + 1; b < n; b++) row[b] *= r[a] / r[b];
        }
        base = now;
    }

    /** Restores a verified checkpoint loaded by {@link StateStore}. */
    void restoreState(
            Grid savedBase, int obs, double[] sx, double[][] su, double[] sd,
            double[] sec, double[] uncen, double[] sl, double[] sw, double[] st, double[] sp, int[] sv) {
        discardChunk();
        base = savedBase;
        observations = obs;
        System.arraycopy(sx, 0, x, 0, x.length);
        System.arraycopy(sd, 0, d, 0, d.length);
        for (int i = 0; i < u.length; i++) System.arraycopy(su[i], 0, u[i], 0, u[i].length);
        System.arraycopy(sec, 0, seconds, 0, seconds.length);
        System.arraycopy(uncen, 0, uncensoredSeconds, 0, uncensoredSeconds.length);
        System.arraycopy(sl, 0, lean, 0, lean.length);
        System.arraycopy(sw, 0, wide, 0, wide.length);
        System.arraycopy(st, 0, thirst, 0, thirst.length);
        System.arraycopy(sp, 0, peak, 0, peak.length);
        System.arraycopy(sv, 0, visits, 0, visits.length);
    }

    /** Package-private test hook for deterministic uncertainty tests without exposing raw covariance. */
    void setVarianceForTest(int k, double variance) {
        for (int j = k + 1; j < u[k].length; j++) u[k][j] = 0.0;
        d[k] = Math.max(MIN_D, variance);
    }
}
