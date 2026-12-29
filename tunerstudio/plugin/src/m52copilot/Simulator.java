package m52copilot;

import java.util.HashMap;
import java.util.Map;
import java.util.Random;

/**
 * Virtual M52 with ITBs: a hidden "true VE" surface, throttle-to-manifold curve, wall film, exhaust delay, sensor lag, MAP rounding and
 * a driver. Used for the practice mode and for closed-loop tests. It has no connection to TunerStudio.
 */
final class Simulator implements Ecu {
    final Map<String, Object> tune = new HashMap<>();
    final Grid truth;                       // what the engine really needs, on the tune's own axes
    double t, rpm = 850, tps, clt = 82, secl;
    private double wall = -1, sensor = 1, ae = 100, hold, ego = 100, extra, extraUntil, extraShare, sensed = 40;
    private double goalTps, goalRpm, wantRpm = -1, wantLoad;
    private int step, epoch;
    private final Random rng;
    private final double[] pipe = new double[64];
    private int head;
    double heat;                            // extra degrees per second, for thermal tests
    double pedalLimit = 100, pedalRate = 45;        // % and %/s
    boolean rebootNext, publishBurnPending = true;
    int burns;
    private boolean simBurnPending;
    private double simBurnPendingUntil;
    String task = "Marcha lenta";
    double[][] stale;                       // when set, what a disconnected editor would show instead of the running VE

    Simulator(Grid table, Grid truth, long seed) {
        this.truth = truth;
        rng = new Random(seed);
        tune.put("veTable", Grid.copy(table.v));
        tune.put("rpmBins", table.rpm.clone());
        tune.put("fuelLoadBins", table.load.clone());
        tune.put("stoich", 14.7);
        tune.put("dutyLim", 80.0);
        String[] options = {"m52ItbLoadEnable", "Disabled", "m52NlTpsEnable", "Disabled", "m52ItbIgnVvtEnable", "Disabled", "m52XTauEnable", "Disabled",
            "m52ChargeTempEnable", "Enabled", "m52EgoDelayEnable", "Enabled", "m52TpsFailEnable", "Enabled", "m52RevHystEnable", "Enabled",
            "engineProtectType", "Fuel Only", "hardCutType", "Full", "egoAlgorithm", "PID", "fanEnable", "On/Off", "resetControl", "Serial Command",
            "dfcoEnabled", "On", "vvtEnabled", "On", "knock_mode", "Off", "multiplyMAP", "Baro", "m52FwTarget", FirmwareCaps.TOKEN_V3_1_AVR};
        for (int i = 0; i < options.length; i += 2) tune.put(options[i], options[i + 1]);
        double[] numbers = {0, 6600, 6800, 50, 120, 8, 1000, 70, 55, 0, 10.8, 0.735, 15.8, 1.075};
        String[] names = {"egoLimit", "SoftRevLim", "hardRevLim", "m52SoftLimFineRpm", "m52RevLimHystRpm", "egoCount", "egoRPM", "egoTPSMax", "dfcoMinCLT", "egoKD", "ego_min_afr", "ego_min_lambda", "ego_max_afr", "ego_max_lambda"};
        for (int i = 0; i < names.length; i++) tune.put(names[i], numbers[i]);
        tune.put("taeRates", new double[] {8, 115, 197, 250});
        tune.put("taeBins", new double[] {10, 260, 480, 850});
        tune.put("aeTime", 100.0);
        tune.put("taeThresh", 20.0);
        tune.put("taeMinChange", .5);
        tune.put("dfcoTPSThresh", 1.0);
        tune.put("egoMAPMax", 106.0);
        tune.put("spark2Mode", "Added");
        tune.put("spark2Algorithm", "TPS");
        tune.put("mapBins2", new double[] {0, 2.5, 5, 7.5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 100});
        tune.put("baroFuelBins", new double[] {80, 85, 90, 95, 100, 105, 110, 115});
        tune.put("baroFuelValues", new double[] {100, 100, 100, 100, 100, 100, 100, 100});
        tune.put("rpmBinsAFR", table.rpm.clone());
        tune.put("loadBinsAFR", table.load.clone());
        double[][] afr = new double[table.rows()][table.cols()];
        for (int j = 0; j < afr.length; j++) java.util.Arrays.fill(afr[j], table.load[j] >= 80 ? 12.5 : table.load[j] >= 62 ? 13.6 : 14.7);
        tune.put("afrTable", afr);
        tune.put("nlTpsRawBins", new double[] {0, 2, 5, 10, 20, 40, 70, 100});
        tune.put("nlTpsOutVals", new double[] {0, 8, 18, 30, 48, 70, 88, 100});
        tune.put("itbRpmBins", SwitchFinder.ANCHORS.clone());
        tune.put("itbSwitchTps", new double[] {8, 10, 13, 16.5, 20, 27});
        tune.put("itbSwitchLoad", new double[] {50, 50, 50, 50, 50, 50});
    }

    private static final double FILM = .45, DRY = .3;       // openings then stay lean for as long as in the owner's logs, with and without enrichment

    /** Throttle at which the manifold reaches 90 % of Baro in this virtual engine. */
    static double knee(double rpm) { return 10.9 * Math.pow(Math.max(500, rpm) / 1500, .47); }

    private static double manifold(double rpm, double tps) {
        double z = Math.max(0, tps) / knee(rpm), idle = 36 + 6 * Math.max(0, (900 - rpm) / 900) - 20 * Math.min(1, Math.max(0, (rpm - 1000) / 1800));
        return Math.max(13, 91.6 - (91.6 - idle) * Math.exp(-Math.pow(z, 1.25) * (1.75 + .18 * z)));
    }

    static double manifoldForTest(double rpm, double tps) { return manifold(rpm, tps); }

    /** The virtual driver obeys the Co-Pilot; negative RPM returns to the scripted laps. */
    void goTo(double rpm, double load) {
        if (rpm == wantRpm && load == wantLoad) return;
        wantRpm = rpm;
        wantLoad = load;
        hold = 0;
    }

    /** Quick openings from light cruise, held for a moment, as the last phase asks for. */
    void stab() {
        wantRpm = -1;
        goalRpm = 2000;
        goalTps = t % 7 < 4 ? 6 : 26;
        hold = 1;
        pedalRate = 200;
        task = "Pisadas rápidas";
    }

    /** Scripted laps through the usable map: idle, light cruise, part load, then progressively higher load on a dyno-like brake. */
    private void drive(double dt) {
        hold -= dt;
        if (hold <= 0 && wantRpm > 0) {
            goalRpm = wantRpm * (.985 + .03 * rng.nextDouble());
            double lo = 0, hi = 100;
            for (int i = 0; i < 30; i++) if (load(manifold(goalRpm, (lo + hi) / 2), goalRpm, (lo + hi) / 2) < wantLoad) lo = (lo + hi) / 2; else hi = (lo + hi) / 2;
            goalTps = hi < .5 ? 0 : hi;
            task = "Seguindo o Co-Pilot";
            hold = 3 + rng.nextDouble();
        } else if (hold <= 0) {
            step++;
            int lap = step % 60;
            if (lap < 3) { task = "Marcha lenta"; goalRpm = 780 + rng.nextInt(240); goalTps = 0; hold = 4; }
            else {
                double[] rows = {4, 5.2, 6.4, 7.6, 8.8, 10.2, 12, 14.5, 19, 30, 60, 100};
                int band = Math.min(rows.length - 1, (lap - 3) * rows.length / 57);
                goalRpm = 1200 + rng.nextInt(band > 6 ? 4600 : 2600);
                goalTps = rows[band] * Math.pow(goalRpm / 1500, .47) * (.94 + .12 * rng.nextDouble());
                task = band > 8 ? "Carga alta no freio" : band > 5 ? "Carga parcial" : "Cruzeiro";
                hold = 2.6 + 1.4 * rng.nextDouble();
            }
        }
        double before = tps;
        tps += Math.max(-60 * dt, Math.min(pedalRate * dt, Math.min(pedalLimit, goalTps) - tps));
        rpm += Math.max(-1500 * dt, Math.min(1300 * dt, goalRpm - rpm)) + rng.nextGaussian() * 4;
        // Acceleration enrichment sees linear TPS on FW v3.1+ and mapped TPS on FW v3.0
        Pedal telPedal = caps().linearTps() ? Pedal.LINEAR : pedal();
        double rate = (telPedal.map(tps) - telPedal.map(before)) / dt;
        if (rate > (Double) tune.get("taeThresh") && !"Enabled".equals(tune.get("m52XTauEnable"))) {
            extra = Learner.interp((double[]) tune.get("taeBins"), (double[]) tune.get("taeRates"), rate) * Math.max(0, Math.min(1, (5000 - rpm) / 4000));
            extraUntil = t - dt + .033 + (Double) tune.get("aeTime") / 1000;
        }
        extraShare = Math.max(0, Math.min(1, (extraUntil - t + dt) / dt));
        ae = extraShare > 0 ? 100 + extra : 100;
    }

    private Pedal pedal() { return "Enabled".equals(tune.get("m52NlTpsEnable")) ? new Pedal((double[]) tune.get("nlTpsRawBins"), (double[]) tune.get("nlTpsOutVals")) : Pedal.LINEAR; }

    /** Fuel load the firmware would use, in the mode the tune selects. */
    private double load(double map, double rpm, double tps) {
        if (!"Enabled".equals(tune.get("m52ItbLoadEnable"))) return map;
        return StageB.load(map, 92, rpm, Math.rint(pedal().map(tps) * 2) / 2, (double[]) tune.get("itbRpmBins"), (double[]) tune.get("itbSwitchTps"));
    }

    Frame next(double dt) {
        t += dt;
        secl = Math.floor(t) % 256;
        if (rebootNext) {
            rebootNext = false;
            epoch = (int) Math.floor(t);
        }
        drive(dt);
        clt += (heat + (86 - clt) * .01) * dt;
        double mapReal = manifold(rpm, tps) + rng.nextGaussian() * .25, baro = 92, map = Math.rint(sensed);
        sensed = mapReal;                       // the blades act at once, the ECU sees the pressure of the last cycle
        Grid now = table();
        double shown = Math.rint((caps().linearTps() ? tps : pedal().map(tps)) * 2) / 2, load = load(map, rpm, tps);
        boolean over = tps < 1 && rpm > 1500;
        int ve = now.q8(rpm, load);
        Grid goal = new Grid((double[]) tune.get("rpmBinsAFR"), (double[]) tune.get("loadBinsAFR"), (double[][]) tune.get("afrTable"));
        double target = Math.rint(goal.at(rpm, load) * 10) / 10, open = .82;
        // Closed loop as the tune sets it: slow integrator with bounded authority, frozen at 100 % when the loop is open.
        double reach = (Double) tune.get("egoLimit");
        ego = reach > 0 && tps < 40 && rpm > 1000 && !over ? Math.max(100 - reach, Math.min(100 + reach, ego + (sensor * 14.7 / target - 1) * 60 * dt)) : 100;
        double loop = Math.rint(ego) / 100, fuel = over ? 0 : ve * 14.7 / target * loop, pw = over ? 0 : 3.35 * ve / 100 * map / baro * 14.7 / target * .92 * loop + open;
        double limit = .8 * 60000 / Math.max(400, rpm), duty = pw / (60000 / Math.max(400, rpm)) * 100;
        if (pw > limit) {
            fuel *= (limit - open) / (pw - open);
            pw = limit;
            duty = 80;
        }
        // Port film: part of every pulse lands on the wall and arrives later. Exhaust and sensor: pure delay plus first order lag.
        double mass = fuel * map + (over ? 0 : extraShare * (ae - 100) * baro / .92);
        if (wall < 0) wall = FILM * mass * DRY;
        double drawn = (1 - FILM) * mass + wall / DRY;
        wall += (FILM * mass - wall / DRY) * dt;
        double lambda = drawn > 200 ? truth.at(rpm, mapReal) * mapReal * (1 + rng.nextGaussian() * .008) / drawn : 2;
        pipe[head++ % pipe.length] = lambda;
        int back = (int) Math.round(Math.max(1, (Learner.lag(rpm) - .15) / dt));
        double delayed = head > back ? pipe[(head - 1 - back) % pipe.length] : 1;
        sensor += (Math.min(1.3, delayed) - sensor) * Math.min(1, dt / .09);
        Frame f = new Frame();
        f.t = t;
        f.rpm = Math.rint(rpm);
        f.map = map;
        f.baro = baro;
        f.tps = shown;
        f.load = load;
        f.afr = Math.min(17.4, Math.max(9, Math.rint(sensor * 147) / 10));
        f.target = target;
        f.ve1 = ve;
        f.pw = pw;
        f.ego = Math.rint(ego);
        f.ae = Math.rint(ae);
        f.clt = Math.rint(clt);
        f.iat = 34;
        f.duty = duty;
        f.dfco = over;
        f.secl = (Math.floor(t) - epoch) % 256;
        f.vvt = map >= 70 && rpm > 1500 && rpm < 4200 ? 100 : 0;
        f.advance = tps < 1.5 ? 13 : 24;
        if (simBurnPending && t >= simBurnPendingUntil) simBurnPending = false;
        f.burnPending = publishBurnPending && simBurnPending;
        f.burnPendingKnown = publishBurnPending;
        return f;
    }

    Grid table() { return new Grid((double[]) tune.get("rpmBins"), (double[]) tune.get("fuelLoadBins"), (double[][]) tune.get("veTable")); }

    /** A plausible hidden engine for a given starting map: smooth error, one lean hole, one rich patch. */
    static Grid hidden(Grid g, long seed) {
        Random r = new Random(seed);
        double a = r.nextDouble() * 6, b = r.nextDouble() * 6;
        double[][] v = Grid.copy(g.v);
        for (int j = 0; j < v.length; j++) for (int i = 0; i < v[j].length; i++) {
            double e = .035 * Math.sin(i * .7 + a) + .03 * Math.cos(j * .6 + b);
            e += .14 * Math.exp(-(Math.pow(i - 5, 2) / 3 + Math.pow(j - 9, 2) / 2)) - .06 * Math.exp(-(Math.pow(i - 7, 2) / 2 + Math.pow(j - 12, 2) / 2));
            v[j][i] *= 1 + e;
        }
        return g.with(v);
    }

    static Grid practiceMap() {
        double[] x = {500, 700, 900, 1100, 1400, 1800, 2200, 2700, 3300, 3900, 4500, 5100, 5700, 6200, 6600, 7000}, y = {16, 20, 26, 30, 36, 40, 46, 50, 56, 62, 70, 76, 80, 84, 88, 92};
        double[][] v = new double[16][16];
        for (int j = 0; j < 16; j++) for (int i = 0; i < 16; i++) v[j][i] = Math.rint(52 + .55 * y[j] + 62 * Math.pow(Math.max(0, (y[j] - 66) / 26), 1.8) + 14 * Math.sin(x[i] / 2300) - 6 * Math.max(0, (y[j] - 40) / 60) * Math.cos(x[i] / 900));
        return new Grid(x, y, v);
    }

    @Override public FirmwareCaps caps() {
        Object tok = tune.get("m52FwTarget");
        return tok instanceof String ? FirmwareCaps.parse((String) tok) : FirmwareCaps.V3_1_AVR;
    }

    @Override public boolean online() { return true; }

    @Override public boolean canBurn() { return true; }

    @Override public boolean hasBurnPending() { return publishBurnPending; }

    @Override public void burn() {
        burns++;
        simBurnPending = true;
        simBurnPendingUntil = t + 0.5;
    }

    @Override public boolean has(String k) { return tune.containsKey(k); }

    private Object need(String k) {
        Object v = tune.get(k);
        if (v == null) throw new IllegalArgumentException("sem " + k);
        return v;
    }

    @Override public double[][] table(String k) { return Grid.copy(stale != null && k.equals("veTable") ? stale : (double[][]) need(k)); }

    @Override public double[] array(String k) { return ((double[]) need(k)).clone(); }

    @Override public double scalar(String k) { return (Double) need(k); }

    @Override public String option(String k) { return (String) need(k); }

    @Override public void setTable(String k, double[][] v) { tune.put(k, Grid.copy(v)); }

    @Override public void setArray(String k, double[] v) { tune.put(k, v.clone()); }

    @Override public void setScalar(String k, double v) { tune.put(k, v); }

    @Override public void setOption(String k, String v) { tune.put(k, v); }

    @Override public String label() { return "TREINO"; }
}
