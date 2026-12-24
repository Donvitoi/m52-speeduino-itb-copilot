package m52copilot;

import java.util.Arrays;

/** 16x16 table, rows = load (low first), columns = RPM. */
final class Grid {
    final double[] rpm, load;
    final double[][] v;

    Grid(double[] rpm, double[] load, double[][] v) {
        if (v.length != load.length || v.length == 0 || v[0].length != rpm.length || rpm.length < 2 || load.length < 2) {
            throw new IllegalArgumentException("dimensão da tabela");
        }
        increasing(rpm, "RPM");
        increasing(load, "carga");
        for (int j = 0; j < v.length; j++) {
            if (v[j].length != rpm.length) throw new IllegalArgumentException("dimensão da tabela");
            for (int i = 0; i < v[j].length; i++) if (!Double.isFinite(v[j][i])) throw new IllegalArgumentException("valor inválido na tabela");
        }
        this.rpm = rpm.clone();
        this.load = load.clone();
        this.v = copy(v);
    }

    private static void increasing(double[] a, String what) {
        if (!Double.isFinite(a[0])) throw new IllegalArgumentException("eixo de " + what + " inválido");
        for (int i = 1; i < a.length; i++) if (!Double.isFinite(a[i]) || !(a[i] > a[i - 1])) throw new IllegalArgumentException("eixo de " + what + " não é crescente");
    }

    static double[][] copy(double[][] a) {
        double[][] r = new double[a.length][];
        for (int i = 0; i < a.length; i++) r[i] = a[i].clone();
        return r;
    }

    Grid with(double[][] values) { return new Grid(rpm, load, values); }

    int cols() { return rpm.length; }

    int rows() { return load.length; }

    int size() { return rpm.length * load.length; }

    boolean inside(double r, double l) { return r >= rpm[0] && r <= rpm[cols() - 1] && l >= load[0] && l <= load[rows() - 1]; }

    private static int bin(double[] axis, double x) {
        int i = Arrays.binarySearch(axis, x);
        i = i >= 0 ? i : -i - 2;
        return Math.max(0, Math.min(axis.length - 2, i));
    }

    private static double clamp(double[] axis, double x) {
        if (!Double.isFinite(x)) return axis[0];
        return Math.max(axis[0], Math.min(axis[axis.length - 1], x));
    }

    /** Adds the four bilinear weights of (r,l), scaled by k, to a dense basis vector. */
    void basis(double r, double l, double k, double[] out) {
        if (!Double.isFinite(r) || !Double.isFinite(l) || !Double.isFinite(k)) return;
        r = clamp(rpm, r);
        l = clamp(load, l);
        int i = bin(rpm, r), j = bin(load, l), n = cols();
        double u = (r - rpm[i]) / (rpm[i + 1] - rpm[i]), w = (l - load[j]) / (load[j + 1] - load[j]);
        out[j * n + i] += k * (1 - u) * (1 - w);
        out[j * n + i + 1] += k * u * (1 - w);
        out[(j + 1) * n + i] += k * (1 - u) * w;
        out[(j + 1) * n + i + 1] += k * u * w;
    }

    double at(double r, double l) {
        r = clamp(rpm, r);
        l = clamp(load, l);
        int i = bin(rpm, r), j = bin(load, l);
        double u = (r - rpm[i]) / (rpm[i + 1] - rpm[i]), w = (l - load[j]) / (load[j + 1] - load[j]);
        return (v[j][i] * (1 - u) + v[j][i + 1] * u) * (1 - w) + (v[j + 1][i] * (1 - u) + v[j + 1][i + 1] * u) * w;
    }

    /** Exact Speeduino lookup (Q8 position, rounded corner products), guarded against zero-width rounded bins. */
    int q8(double r, double l) {
        if (!Double.isFinite(r) || !Double.isFinite(l)) return -1;
        int x = (int) clamp(rpm, Math.round(r)), y = (int) clamp(load, Math.round(l)), i = bin(rpm, x), j = bin(load, y);
        int dx = (int) Math.round(rpm[i + 1]) - (int) Math.round(rpm[i]);
        int dy = (int) Math.round(load[j + 1]) - (int) Math.round(load[j]);
        int p = dx <= 0 ? 0 : Math.max(0, Math.min(256, (int) ((x - (int) Math.round(rpm[i])) * 256L / dx)));
        int q = dy <= 0 ? 0 : Math.max(0, Math.min(256, (int) ((y - (int) Math.round(load[j])) * 256L / dy)));
        int a = (int) v[j + 1][i], b = (int) v[j + 1][i + 1], c = (int) v[j][i], d = (int) v[j][i + 1];
        if (a == b && a == c && a == d) return a;
        return (a * mul(256 - p, q) + b * mul(p, q) + c * mul(256 - p, 256 - q) + d * mul(p, 256 - q)) >> 8;
    }

    private static int mul(int a, int b) { return (a * b + 128) >> 8; }

    int nearest(double r, double l) {
        double[] b = new double[size()];
        basis(r, l, 1, b);
        int k = 0;
        for (int i = 1; i < b.length; i++) if (b[i] > b[k]) k = i;
        return k;
    }

    double cell(int k) { return v[k / cols()][k % cols()]; }

    boolean sameAxes(Grid o) { return Arrays.equals(rpm, o.rpm) && Arrays.equals(load, o.load); }

    boolean same(double[][] o) {
        if (o == null || o.length != v.length) return false;
        for (int j = 0; j < v.length; j++) {
            if (o[j].length != v[j].length) return false;
            for (int i = 0; i < v[j].length; i++) if (Math.abs(o[j][i] - v[j][i]) > .01) return false;
        }
        return true;
    }
}
