package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;

/**
 * Estimates how far the VE table is from what the engine asks for.
 *
 * <p>State: relative correction of every cell against {@link #base}, with full covariance (neighbouring cells are correlated, so one
 * pass informs the surroundings a little and the uncertainty stays honest). Every observation is an ABSOLUTE statement
 * "at this point the engine needs VE_used * lambda/target * EGO", so corrections already written to the ECU are never counted twice.
 */
final class Learner {
    static final double RAIL = 1.17, RAIL_NEED = 1.19, PRIOR = .14, REACH = 1.1, HOLD = .35;
    // Port film + exhaust + sensor. Three analyses of the owner's logs give 0.4 to 0.8 s near idle; HOLD below covers the rest of the doubt.
    private static final double[] LAG_RPM = {800, 1200, 1800, 2300, 2700, 3500, 5000, 6500};
    private static final double[] LAG_S = {.60, .55, .42, .30, .22, .17, .12, .10};

    Grid base;
    final double stoich;
    final double[] x, seconds, lean, lastSeen;
    final double[] thirst;          // second hungriest stretch around each cell: rows too coarse to separate part from full throttle hide it in the average
    final double[] wide;            // seconds measured with the throttles wide open
    private final double[] peak;
    final int[] visits;
    final double[][] p;
    String reason = "Aguardando dados";
    boolean learning;
    int observations;
    double warm;                    // seconds after a start in which the sensor is not trusted; the ECU ignores it for the same time

    private final ArrayDeque<Frame> history = new ArrayDeque<>();
    private Frame last;
    private double started = -1e9, afr, moved;
    private boolean stopped;
    private final ArrayList<Double> ys = new ArrayList<>();
    private double[] sum;
    private double chunkStart, chunkEnd, prevEnd = -99;
    private int censored, opened, prevCell = -1, dwell;

    Learner(Grid base, double stoich) {
        this.base = base;
        this.stoich = stoich;
        int n = base.size(), c = base.cols();
        x = new double[n];
        seconds = new double[n];
        lean = new double[n];
        lastSeen = new double[n];
        thirst = new double[n];
        wide = new double[n];
        peak = new double[n];
        Arrays.fill(thirst, -1);
        Arrays.fill(peak, -1);
        Arrays.fill(lastSeen, -99);
        visits = new int[n];
        p = new double[n][n];
        sum = new double[n];
        for (int a = 0; a < n; a++) for (int b = 0; b < n; b++) {
            double dr = a / c - b / c, dc = a % c - b % c;
            p[a][b] = PRIOR * PRIOR * Math.exp(-.5 * (dr * dr + dc * dc) / (REACH * REACH));
        }
    }

    static double interp(double[] xs, double[] ys, double v) {
        if (v <= xs[0]) return ys[0];
        for (int i = 1; i < xs.length; i++) if (v <= xs[i]) return ys[i - 1] + (ys[i] - ys[i - 1]) * (v - xs[i - 1]) / (xs[i] - xs[i - 1]);
        return ys[ys.length - 1];
    }

    static double lag(double rpm) { return interp(LAG_RPM, LAG_S, rpm); }

    double sd(int k) { return Math.sqrt(p[k][k]); }

    /** Remaining error of a table cell; positive means the engine wants more fuel than {@code now} gives. */
    double error(int k, double now) { return (1 + x[k]) * base.cell(k) / now - 1; }

    boolean settled(int k, double now) { return seconds[k] >= 1 && sd(k) <= .03 && Math.abs(error(k, now)) <= .024; }

    /** Feeds one record. Returns true when it was used as evidence. */
    boolean offer(Frame f, double dutyLimit) {
        if (last != null && f.t == last.t) return learning;
        boolean gap = last == null || f.t < last.t || f.t - last.t > .35;
        if (gap) {
            close();
            history.clear();
        }
        if (gap || f.afr != afr) {
            afr = f.afr;
            moved = f.t;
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
        double n = 1, r = ev.rpm, l = ev.load;
        if (before != null) { r += before.rpm; l += before.load; n++; }
        if (after != null) { r += after.rpm; l += after.load; n++; }
        r /= n;
        l /= n;
        double lambda = f.afr / stoich;
        boolean rail = lambda >= RAIL;
        double need = ev.ve1 * (rail ? RAIL_NEED : lambda) / (ev.target / stoich) * ev.ego / 100 / base.at(r, l) - 1;
        if (ys.isEmpty()) chunkStart = f.t;
        chunkEnd = f.t;
        ys.add(need);
        if (rail) censored++;
        if (ev.tps >= 70) opened++;
        base.basis(r, l, 1, sum);
        if (chunkEnd - chunkStart >= .6) close();
        return true;
    }

    private String refuse(Frame f, double dutyLimit) {
        if (!f.running()) return "Motor parado";
        if (!f.sync) return "Sem sincronismo";
        if (f.clt < 75) return "Motor frio: " + Math.round(f.clt) + " °C";
        if (f.clt >= 100) return "Água a " + Math.round(f.clt) + " °C";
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
        if (lambda < RAIL && f.t - moved > 1) return "Sonda parada: a leitura não varia";      // in the owner's logs it never repeats a value for .5 s
        if (!(f.target > .6 * stoich && f.target < 1.3 * stoich)) return "Alvo de mistura fora da faixa";
        if (lambda >= RAIL && (f.tps < 1.5 || f.rpm < 1000)) return "Sonda no limite pobre";
        double from = f.t - lag(f.rpm) - HOLD;
        if (history.peekFirst().t > from + .1) return "Juntando histórico da sonda";
        double m0 = 1e9, m1 = -1e9, r0 = 1e9, r1 = -1e9, t0 = 1e9, t1 = -1e9;
        for (Frame h : history) {
            if (h.t < from) continue;
            if (h.dfco || h.hard || Math.abs(h.ae - 100) > 1 || h.overrun() || h.pw < 1.15) return "Assentando após transiente";
            if (h.vvt != f.vvt) return "VANOS acabou de mudar";
            m0 = Math.min(m0, h.load);
            m1 = Math.max(m1, h.load);
            r0 = Math.min(r0, h.rpm);
            r1 = Math.max(r1, h.rpm);
            t0 = Math.min(t0, h.tps);
            t1 = Math.max(t1, h.tps);
        }
        if (t1 - t0 > 2) return "Pedal mexendo";
        if (m1 - m0 > 4) return "Carga variando";
        if (r1 - r0 > .07 * f.rpm + 40) return "Giro variando";
        return "";
    }

    /** Ends the current steady stretch and turns it into one robust observation. */
    void close() {
        int n = ys.size();
        double span = chunkEnd - chunkStart;
        if (n >= 4 && span >= .24) {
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
            double y = s[n / 2];
            for (int i = 0; i < n; i++) s[i] = Math.abs(ys.get(i) - y);
            Arrays.sort(s);
            boolean rail = censored * 2 > n;
            double noise = 1.4826 * s[n / 2], var = (.0005 + noise * noise / Math.max(1, n / 5.0)) * (1 + .5 * dwell);
            if (opened * 2 > n) for (int i = 0; i < b.length; i++) if (b[i] >= .15) wide[i] += (span + .07) * b[i];
            observe(b, y, rail ? Math.max(var, .0016) : var, rail, span + .07, chunkEnd);
        }
        ys.clear();
        censored = 0;
        opened = 0;
        Arrays.fill(sum, 0);
    }

    /** Kalman update. A reading pinned at the lean limit is a lower bound, not a value to discard: discarding it hides lean holes. */
    void observe(double[] w, double y, double var, boolean lowerBound, double span, double time) {
        int n = w.length;
        double vi = 0;
        for (int i = 0; i < n; i++) vi += w[i] * base.cell(i);
        double[] b = new double[n], pb = new double[n];
        double predicted = 0;
        for (int i = 0; i < n; i++) {
            b[i] = w[i] * base.cell(i) / vi;
            predicted += b[i] * x[i];
            if (w[i] >= .15) {              // a cell only touched by the edge of its neighbour's cell does not count as measured
                seconds[i] += span * w[i];
                if (lowerBound) lean[i] += span * w[i];
                if (w[i] >= .35) {
                    double hungry = y - Math.sqrt(var);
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
        if (lowerBound && predicted >= y) return;
        double s = var;
        for (int i = 0; i < n; i++) {
            if (b[i] == 0) continue;
            double[] row = p[i];
            for (int j = 0; j < n; j++) pb[j] += b[i] * row[j];
        }
        for (int i = 0; i < n; i++) s += b[i] * pb[i];
        double z = (y - predicted) / Math.sqrt(s);
        if (Math.abs(z) > 3) s += var * (z * z / 9 - 1);      // a surprising stretch counts, but not as much as three agreeing ones
        for (int i = 0; i < n; i++) x[i] += pb[i] / s * (y - predicted);
        for (int i = 0; i < n; i++) {
            double k = pb[i] / s;
            double[] row = p[i];
            for (int j = 0; j < n; j++) row[j] -= k * pb[j];
            row[i] += 4e-7;
        }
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

    /** Same knowledge expressed against a new reference table (after the operator accepts the map or edits it by hand). */
    void rebase(Grid now) {
        for (int k = 0; k < x.length; k++) {
            double ratio = base.cell(k) / Math.max(1, now.cell(k));
            x[k] = (1 + x[k]) * ratio - 1;
            thirst[k] = (1 + thirst[k]) * ratio - 1;
            peak[k] = (1 + peak[k]) * ratio - 1;
        }
        base = now;
    }
}
