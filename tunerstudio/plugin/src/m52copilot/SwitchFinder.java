package m52copilot;

import java.util.ArrayList;
import java.util.HashSet;

/**
 * Finds the linear throttle opening where MAP reaches 90 % of Baro at each RPM.
 *
 * <p>Enforces temporal steady-state windows (&gt;= 0.25 s, rate-invariant across 15-50 Hz),
 * clean sensor/sync/temperature/constant-VANOS gates, and Delta-method H^-1 standard errors.
 */
final class SwitchFinder {
    static final double[] ANCHORS = {800, 1500, 2500, 4000, 5500, 7000};
    private static final double[] HALF = {150, 200, 300, 450, 600, 0};
    private static final double WINDOW_S = 0.25;

    static final class Result {
        double rpm, tps, error;
        int episodes, below, above;
        boolean measured, extrapolated;

        boolean solid() { return measured && episodes >= 8 && below >= 3 && above >= 3 && error <= .7; }
    }

    private static final class Point {
        final double rpm, tps, ratio;
        final int episode;

        Point(double rpm, double tps, double ratio, int episode) {
            this.rpm = rpm;
            this.tps = tps;
            this.ratio = ratio;
            this.episode = episode;
        }
    }

    private final ArrayList<Point> points = new ArrayList<>();
    private final ArrayList<Frame> window = new ArrayList<>();
    private int episode;
    private double lastPoint = -99;
    Pedal pedal = Pedal.LINEAR;     // telemetry-domain pedal: turns ECU tps into linear pedal %

    /** Resets sliding window on log/session discontinuity without discarding previously collected points. */
    void fresh() {
        window.clear();
        lastPoint = -99;
    }

    void offer(Frame f) {
        if (f == null || !f.finiteCore()) {
            window.clear();
            return;
        }
        if (!window.isEmpty()) {
            Frame prev = window.get(window.size() - 1);
            if (f.t <= prev.t || f.t - prev.t > .3) window.clear();
        }
        window.add(f);
        while (window.size() > 2 && f.t - window.get(1).t >= WINDOW_S) window.remove(0);

        double span = f.t - window.get(0).t;
        double ratio = f.pressureRatio();
        double tps = pedal.linear(f.tps);
        if (window.size() < 4 || span < WINDOW_S - 0.06 || !f.running() || !f.sync || f.hard
                || f.clt < 75 || f.tpsFault() || f.baroFault()
                || f.rpm < 600 || tps <= 1 || ratio <= .80 || ratio >= .965 || f.dfco) {
            return;
        }
        double lo = 1e9, hi = -1e9, a = 1e9, b = -1e9;
        for (Frame q : window) {
            if (!q.sync || q.hard || q.tpsFault() || q.baroFault() || q.vvt != f.vvt) return;
            double qt = pedal.linear(q.tps);
            lo = Math.min(lo, qt);
            hi = Math.max(hi, qt);
            a = Math.min(a, q.rpm);
            b = Math.max(b, q.rpm);
        }
        if (hi - lo > 6 * span || b - a > 250) return;
        if (Math.abs(f.t - lastPoint) > 1.5) episode++;
        lastPoint = f.t;
        points.add(new Point(f.rpm, tps, ratio, episode));
        if (points.size() > 6000) points.subList(0, 1000).clear();
    }

    Result[] results() {
        Result[] out = new Result[ANCHORS.length];
        for (int i = 0; i < out.length; i++) out[i] = estimate(ANCHORS[i], HALF[i]);
        double n = 0, sx = 0, sy = 0, sxx = 0, sxy = 0;
        for (Result r : out) if (r.measured) {
            double w = r.solid() ? 1 : .3, lx = Math.log(r.rpm), ly = Math.log(r.tps);
            n += w;
            sx += w * lx;
            sy += w * ly;
            sxx += w * lx * lx;
            sxy += w * lx * ly;
        }
        double d = n * sxx - sx * sx;
        if (n >= 1.9 && d > 1e-6) {
            double b = Math.max(.2, Math.min(.8, (n * sxy - sx * sy) / d)), a = (sy - b * sx) / n;
            for (Result r : out) if (!r.measured) {
                r.tps = Math.max(1.0, Math.min(95.0, Math.exp(a + b * Math.log(r.rpm))));
                r.extrapolated = true;
            }
        }
        return out;
    }

    private Result estimate(double rpm, double half) {
        Result r = new Result();
        r.rpm = rpm;
        double[][] h = new double[3][3];
        double[] rhs = new double[3];
        HashSet<Integer> all = new HashSet<>(), below = new HashSet<>(), above = new HashSet<>();
        int[] count = new int[episode + 1];
        ArrayList<Point> q = new ArrayList<>();
        for (Point e : points) if (Math.abs(e.rpm - rpm) <= half) {
            q.add(e);
            count[e.episode]++;
            all.add(e.episode);
            (e.ratio < .9 ? below : above).add(e.episode);
        }
        r.episodes = all.size();
        r.below = below.size();
        r.above = above.size();
        if (q.size() < 8 || r.episodes < 3 || r.below < 1 || r.above < 1) return r;
        double mean = 0;
        for (Point e : q) mean += Math.log(e.tps) / q.size();
        for (Point e : q) {
            double w = Math.exp(-Math.pow((e.ratio - .9) / .045, 2)) / count[e.episode];
            double[] a = {1, Math.log(e.tps) - mean, Math.log(e.rpm / rpm)};
            for (int i = 0; i < 3; i++) {
                for (int j = 0; j < 3; j++) h[i][j] += w * a[i] * a[j];
                rhs[i] += w * a[i] * e.ratio;
            }
        }
        h[0][0] += 1e-9;
        h[1][1] += 1e-4;
        h[2][2] += 1e-3;
        double[][] inv = invert3(h);
        if (inv == null) return r;
        double[] c = new double[3];
        for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) c[i] += inv[i][j] * rhs[j];
        if (!Double.isFinite(c[0]) || !Double.isFinite(c[1]) || c[1] < .03) return r;
        double sw = 0, se = 0;
        for (Point e : q) {
            double w = Math.exp(-Math.pow((e.ratio - .9) / .045, 2)) / count[e.episode];
            double d = e.ratio - c[0] - c[1] * (Math.log(e.tps) - mean) - c[2] * Math.log(e.rpm / rpm);
            sw += w;
            se += w * d * d;
        }
        double logTps = (.9 - c[0]) / c[1] + mean;
        double tps = Math.exp(logTps);
        if (!Double.isFinite(tps) || tps < 1 || tps > 95) return r;
        // Delta-method variance of logTps = (0.9 - c0) / c1 using H^-1
        double g0 = -1.0 / c[1], g1 = -(.9 - c[0]) / (c[1] * c[1]);
        double s2 = se / Math.max(1e-9, sw);
        double qf = g0 * g0 * inv[0][0] + 2 * g0 * g1 * inv[0][1] + g1 * g1 * inv[1][1];
        double seLog = Math.sqrt(Math.max(0.0, s2 * qf));
        r.tps = Math.max(1.0, Math.min(95.0, tps));
        r.error = Double.isFinite(seLog) ? Math.max(0.05, tps * seLog) : 99.0;
        r.measured = true;
        return r;
    }

    private static double[][] invert3(double[][] a) {
        double[][] aug = new double[3][6];
        for (int i = 0; i < 3; i++) {
            System.arraycopy(a[i], 0, aug[i], 0, 3);
            aug[i][3 + i] = 1.0;
        }
        for (int i = 0; i < 3; i++) {
            int k = i;
            for (int j = i + 1; j < 3; j++) if (Math.abs(aug[j][i]) > Math.abs(aug[k][i])) k = j;
            if (Math.abs(aug[k][i]) < 1e-14) return null;
            double[] tmp = aug[i];
            aug[i] = aug[k];
            aug[k] = tmp;
            double piv = aug[i][i];
            for (int m = 0; m < 6; m++) aug[i][m] /= piv;
            for (int j = 0; j < 3; j++) if (j != i) {
                double f = aug[j][i];
                for (int m = 0; m < 6; m++) aug[j][m] -= f * aug[i][m];
            }
        }
        double[][] inv = new double[3][3];
        for (int i = 0; i < 3; i++) System.arraycopy(aug[i], 3, inv[i], 0, 3);
        return inv;
    }
}
