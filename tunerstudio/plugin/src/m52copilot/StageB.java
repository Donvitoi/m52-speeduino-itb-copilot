package m52copilot;

/**
 * Turns a measured MAP based map (Stage A) into the hybrid MAP + throttle map (Stage B). Up to 50 % the hybrid load is exactly
 * MAP / (0.9 Baro) * 50, so the row is a relabelled pressure. Above it the row is throttle; the manifold pressure for that throttle comes
 * from the measured knee, and MAP keeps closing the gap to Baro as the blades open further.
 */
final class StageB {
    static final double[] LOAD = {10, 16, 22, 28, 34, 40, 46, 50, 54, 58, 62, 68, 74, 82, 90, 100};
    final Grid ve, target;
    final double[] switchTps;       // what the firmware compares: already through the pedal curve

    /** {@code knee} = pedal opening (linear %) where MAP reaches 90 % of Baro at each anchor RPM. */
    StageB(Grid a, Grid afr, double[] anchors, double[] knee, Pedal pedal, double baro) {
        if (anchors.length != 6 || knee.length != 6) throw new IllegalArgumentException("curva de virada incompleta");
        if (!Double.isFinite(baro) || baro < 70 || baro > 115) throw new IllegalArgumentException("Baro de referência inválido");
        switchTps = new double[6];
        for (int i = 0; i < 6; i++) {
            if (!Double.isFinite(knee[i]) || knee[i] < 1 || knee[i] > 95 || i > 0 && anchors[i] <= anchors[i - 1]) throw new IllegalArgumentException("curva de virada inválida");
            switchTps[i] = Math.rint(pedal.map(knee[i]) * 2) / 2;
        }
        double[][] v = new double[16][a.cols()], t = new double[16][afr.cols()];
        for (int j = 0; j < 16; j++) {
            for (int i = 0; i < a.cols(); i++) v[j][i] = Math.max(1, Math.min(255, Math.rint(a.at(a.rpm[i], pressure(LOAD[j], a.rpm[i], anchors, knee, pedal, baro)))));
            for (int i = 0; i < afr.cols(); i++) {
                double x = afr.at(afr.rpm[i], pressure(LOAD[j], afr.rpm[i], anchors, knee, pedal, baro));
                // At and above the switch the engine is at high load whatever the pedal says: never leaner than the row below.
                t[j][i] = Math.rint((j > 0 && LOAD[j] > 50 ? Math.min(x, t[j - 1][i]) : x) * 10) / 10;
            }
        }
        ve = new Grid(a.rpm, LOAD, v);
        target = new Grid(afr.rpm, LOAD, t);
    }

    /** The firmware's m52CalcITBLoad: TPS and switch in half percent, a switch load of 50 and a blend of +-2 %. */
    static int load(double map, double baro, double rpm, double tps, double[] anchors, double[] switchTps) {
        int t = (int) Math.round(tps * 2), sw = (int) Math.round(Learner.interp(anchors, switchTps, rpm) * 2), limit = Math.max(1, (int) (baro * 90 / 100));
        int lo = Math.max(0, sw - 4), hi = Math.min(200, sw + 4);
        int an = t <= sw ? 50 : Math.min(100, 50 + (t - sw) * 50 / Math.max(1, 200 - sw)), sd = map >= limit ? 50 : (int) (map * 50 / limit);
        return t >= hi ? an : t <= lo ? sd : (sd * (256 - (t - lo) * 256 / Math.max(1, hi - lo)) + an * ((t - lo) * 256 / Math.max(1, hi - lo)) + 128) >> 8;
    }

    /** Pressure the engine sees at hybrid load {@code l}: 0.9 Baro at the knee, about 0.955 at 1.5 times that pedal, 0.99 at 3.4 times. */
    static double pressure(double l, double rpm, double[] anchors, double[] knee, Pedal pedal, double baro) {
        if (l <= 50) return l / 50 * .9 * baro;
        double k = Learner.interp(anchors, knee, rpm), sw = pedal.map(k), tps = pedal.linear(sw + (l - 50) / 50 * (100 - sw));
        return baro * (1 - .10 * Math.pow(Math.max(1, tps / k), -1.9));
    }
}
