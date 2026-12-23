package m52copilot;

import java.util.ArrayList;
import java.util.HashSet;

/**
 * Finds the throttle opening where MAP reaches 90 % of Baro at each RPM.
 *
 * <p>With individual throttles MAP follows the blade almost instantly, so the static curve MAP/Baro = f(TPS, RPM) is enough. There is no
 * need for a textbook slow sweep at an exact RPM, and coolant temperature does not matter for this measurement.
 */
final class SwitchFinder {
    static final double[] ANCHORS = {800, 1500, 2500, 4000, 5500, 7000};
    private static final double[] HALF = {150, 200, 300, 450, 600, 0};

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
    private final Frame[] ring = new Frame[4];
    private int used, episode;
    private double lastPoint = -99;
    Pedal pedal = Pedal.LINEAR;     // results are always linear pedal %, whatever the ECU reports

    void offer(Frame f) {
        if (used > 0 && (f.t <= ring[used - 1].t || f.t - ring[used - 1].t > .3)) used = 0;
        if (used == 4) {
            System.arraycopy(ring, 1, ring, 0, 3);
            used = 3;
        }
        ring[used++] = f;
        double ratio = f.pressureRatio(), tps = pedal.linear(f.tps);
        if (used < 4 || !f.running() || f.rpm < 600 || tps <= 1 || ratio <= .80 || ratio >= .965 || f.dfco) return;
        double lo = 1e9, hi = -1e9, a = 1e9, b = -1e9;
        for (Frame q : ring) {
            lo = Math.min(lo, pedal.linear(q.tps));
            hi = Math.max(hi, pedal.linear(q.tps));
            a = Math.min(a, q.rpm);
            b = Math.max(b, q.rpm);
        }
        if (hi - lo > 6 * (f.t - ring[0].t) || b - a > 250) return;
        if (Math.abs(f.t - lastPoint) > 1.5) episode++;         // a second log starts again from zero
        lastPoint = f.t;
        points.add(new Point(f.rpm, tps, ratio, episode));
        if (points.size() > 6000) points.subList(0, 1000).clear();
    }

    Result[] results() {
        Result[] out = new Result[ANCHORS.length];
        for (int i = 0; i < out.length; i++) out[i] = estimate(ANCHORS[i], HALF[i]);
        // Air demand grows with RPM roughly as a power law. Use it only to suggest what was not measured, never to claim it was.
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
                r.tps = Math.exp(a + b * Math.log(r.rpm));
                r.extrapolated = true;
            }
        }
        return out;
    }

    private Result estimate(double rpm, double half) {
        Result r = new Result();
        r.rpm = rpm;
        double[][] h = new double[3][4];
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
                h[i][3] += w * a[i] * e.ratio;
            }
        }
        h[0][0] += 1e-9;
        h[1][1] += 1e-4;
        h[2][2] += 1e-3;
        double[] c = solve(h);
        if (c == null || c[1] < .03) return r;
        double sw = 0, se = 0;
        for (Point e : q) {
            double w = Math.exp(-Math.pow((e.ratio - .9) / .045, 2)) / count[e.episode];
            double d = e.ratio - c[0] - c[1] * (Math.log(e.tps) - mean) - c[2] * Math.log(e.rpm / rpm);
            sw += w;
            se += w * d * d;
        }
        double tps = Math.exp((.9 - c[0]) / c[1] + mean);
        if (tps < 1 || tps > 95) return r;
        r.tps = tps;
        r.error = tps * Math.sqrt(se / sw) / c[1] / Math.sqrt(Math.max(1, r.episodes / 2.0));
        r.measured = true;
        return r;
    }

    private static double[] solve(double[][] a) {
        int n = a.length;
        for (int i = 0; i < n; i++) {
            int k = i;
            for (int j = i + 1; j < n; j++) if (Math.abs(a[j][i]) > Math.abs(a[k][i])) k = j;
            if (Math.abs(a[k][i]) < 1e-14) return null;
            double[] t = a[i];
            a[i] = a[k];
            a[k] = t;
            for (int j = 0; j < n; j++) if (j != i) {
                double f = a[j][i] / a[i][i];
                for (int m = i; m <= n; m++) a[j][m] -= f * a[i][m];
            }
        }
        double[] r = new double[n];
        for (int i = 0; i < n; i++) r[i] = a[i][n] / a[i][i];
        return r;
    }
}
