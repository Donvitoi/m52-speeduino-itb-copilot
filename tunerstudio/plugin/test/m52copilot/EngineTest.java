package m52copilot;

import java.io.File;
import java.util.List;

/** Closed-loop and replay checks. Plain main, no test framework, so it runs wherever a JDK exists. */
public final class EngineTest {
    private static int failures, checks;

    static void check(String what, boolean ok, Object detail) {
        checks++;
        if (!ok) failures++;
        System.out.println((ok ? "ok    " : "FALHA ") + what + "  [" + detail + "]");
    }

    /** Time-weighted VE error over the part of the map the virtual driver really uses, and the best any tool could do within +-8 %. */
    private static double[] quality(Simulator s, Learner l, Grid start) {
        double e = 0, w = 0, worst = 0, best = 0;
        Grid now = s.table();
        for (int k = 0; k < now.size(); k++) {
            if (l.seconds[k] < 1.5) continue;
            double d = s.truth.cell(k) / now.cell(k) - 1;
            e += Math.abs(d) * l.seconds[k];
            w += l.seconds[k];
            double need = s.truth.cell(k) / start.cell(k) - 1, floor = start.load[k / 16] >= 77 ? 0 : -Tuner.AUTHORITY;
            best += Math.abs(need - Math.max(floor, Math.min(Tuner.AUTHORITY, need))) * l.seconds[k];
            if (l.seconds[k] > 4) worst = Math.max(worst, d);
        }
        return new double[] {e / Math.max(1e-9, w), worst, best / Math.max(1e-9, w)};
    }

    private static Simulator sim(long seed) {
        Grid g = Simulator.practiceMap();
        return new Simulator(g, Simulator.hidden(g, seed), seed);
    }

    private static void converge() throws Exception {
        for (long seed = 1; seed <= 6; seed++) {
            Simulator s = sim(seed);
            Tuner q = new Tuner(s);
            Learner probe = new Learner(q.base, 14.7);
            for (int i = 0; i < 9000; i++) probe.offer(s.next(.066), 80);
            double before = quality(s, probe, probe.base)[0];
            s = sim(seed);
            q = new Tuner(s);
            boolean armed = false, inside = true;
            int reversals = 0;
            double[] prev = new double[256], dir = new double[256];
            for (int i = 0; i < 27000; i++) {
                q.offer(s.next(.066));
                if (!armed && q.verified) {
                    q.arm(s.t);
                    armed = true;
                }
                if (i % 60 == 0) for (int k = 0; k < 256; k++) {
                    double v = q.current.cell(k);
                    if (Math.abs(v / q.base.cell(k) - 1) > .08 + 1e-9) inside = false;
                    double d = prev[k] == 0 ? 0 : Math.signum(v - prev[k]);
                    if (d != 0 && dir[k] != 0 && d != dir[k]) reversals++;
                    if (d != 0) dir[k] = d;
                    prev[k] = v;
                }
            }
            double[] after = quality(s, q.learner, q.base);
            check("converge seed " + seed, after[0] < .7 * before && after[0] < after[2] + .008, String.format("erro %.3f -> %.3f (melhor possível com ±8%%: %.3f), pior falta %.3f, escritas %d, reversões %d", before, after[0], after[2], after[1], q.writes, reversals));
            check("dentro de ±8% seed " + seed, inside, "ok");
            check("sem oscilar seed " + seed, reversals < 120, reversals);
            q.undo(s.t);
            check("desfazer seed " + seed, s.table().same(q.base.v) && !q.armed, "tabela original");
        }
    }

    /** With the wideband loop closed the mixture looks right while the table is wrong. The correction itself is the evidence. */
    private static void closedLoop() throws Exception {
        for (long seed = 1; seed <= 2; seed++) {
            Simulator s = sim(seed);
            s.setScalar("egoLimit", 10);
            Tuner q = new Tuner(s);
            for (int i = 0; i < 27000; i++) {
                q.offer(s.next(.066));
                if (q.verified && !q.armed) q.arm(s.t);
            }
            double[] now = quality(s, q.learner, q.base);
            check("com malha fechada, seed " + seed, now[0] < now[2] + .012, String.format("erro da tabela %.3f (melhor possível %.3f)", now[0], now[2]));
        }
    }

    private static void leanHole() throws Exception {
        // A hole so deep that the wideband sits at its limit: classic autotune filters throw these samples away.
        Grid g = Simulator.practiceMap();
        double[][] v = Grid.copy(g.v);
        for (int j = 8; j <= 10; j++) for (int i = 3; i <= 8; i++) v[j][i] = Math.rint(v[j][i] * .70);
        Simulator s = new Simulator(g.with(v), g, 11);
        Tuner q = new Tuner(s);
        for (int base = 0; base < 6; base++) {
            for (int i = 0; i < 6000; i++) {
                q.offer(s.next(.066));
                if (q.verified && !q.armed) q.arm(s.t);
            }
            q.accept(s.t);
        }
        double worst = 0, rail = 0;
        for (int i = 4; i <= 7; i++) {
            worst = Math.max(worst, Math.abs(s.table().v[9][i] / g.v[9][i] - 1));
            rail += q.learner.lean[9 * 16 + i];
        }
        check("fecha o vale pobre em bases sucessivas", worst < .07, String.format("erro máx %.3f após 6 bases, %.0f s no limite da sonda", worst, rail));
    }

    private static void guards() throws Exception {
        Simulator s = sim(3);
        Tuner q = new Tuner(s);
        for (int i = 0; i < 400; i++) q.offer(s.next(.066));
        check("tabela conferida por VE1", q.verified, q.hold);
        q.arm(s.t);
        int blinks = 0;
        for (int i = 0; i < 1500; i++) {
            q.offer(s.next(.066));
            if (!q.hold.isEmpty()) blinks++;
        }
        int w = q.writes;
        check("grava em RAM quando armado", w > 0, w);
        check("não pisca em pausa a cada gravação", blinks == 0, blinks);
        s.rebootNext = true;
        String said = null;
        for (int i = 0; i < 40; i++) {
            String x = q.offer(s.next(.066));
            if (x != null) said = x;
        }
        check("reinício desarma e avisa", !q.armed && q.reboots == 1 && said != null, said);
        for (int i = 0; i < 300; i++) q.offer(s.next(.066));
        check("não rearma sozinho", !q.armed && q.writes == w, q.writes);
        // Another tool edits the map.
        q.arm(s.t);
        for (int e = 0; e < 3; e++) {
            double[][] v = s.table("veTable");
            v[5][5] += 5;
            s.setTable("veTable", v);
            for (int i = 0; i < 60; i++) q.offer(s.next(.066));
        }
        check("edição externa repetida desliga o acerto", !q.armed && q.foreign >= 3, q.events.get(q.events.size() - 1).text);
        // Overheating.
        s = sim(4);
        q = new Tuner(s);
        for (int i = 0; i < 900; i++) q.offer(s.next(.066));
        q.arm(s.t);
        s.heat = 1.2;
        int at100 = -1, seen100 = 0;
        boolean stop = false;
        for (int i = 0; i < 1500; i++) {
            Frame f = s.next(.066);
            String x = q.offer(f);
            if (f.clt >= 100 && at100 < 0) {
                at100 = q.writes;
                seen100 = q.learner.observations;
            }
            stop |= x != null && x.contains("desligue o motor");
        }
        check("água a 100 °C congela a VE", at100 >= 0 && q.writes == at100 && !q.hold.isEmpty(), q.hold);
        check("água a 100 °C também para de aprender", q.learner.observations == seen100, q.learner.observations - seen100);
        check("água a 103 °C manda parar", stop, q.maxClt);
        // A dead wideband, or channels in an unexpected scale, must never look like a lean engine.
        s = sim(4);
        q = new Tuner(s);
        for (int i = 0; i < 400; i++) q.offer(s.next(.066));
        q.arm(s.t);
        int kept = q.learner.observations;
        for (int i = 0; i < 1500; i++) {
            Frame f = s.next(.066);
            f.afr = i % 2 == 0 ? 25.5 : 147;
            q.offer(f);
        }
        check("sonda morta não vira falta de combustível", q.learner.observations <= kept + 1, q.learner.observations - kept);
        // The ECU runs a different table than the one shown.
        s = sim(5);
        q = new Tuner(s);
        double[][] v = s.table("veTable");
        s.stale = Grid.copy(v);
        for (double[] r : v) for (int i = 0; i < 16; i++) r[i] += 9;
        s.setTable("veTable", v);
        for (int i = 0; i < 400; i++) q.offer(s.next(.066));
        check("VE diferente da ECU bloqueia escrita", !q.verified && !q.hold.isEmpty(), q.hold);
    }

    private static void highLoadIsNeverLeaned() throws Exception {
        Grid g = Simulator.practiceMap();
        double[][] v = Grid.copy(g.v);
        for (int j = 12; j < 16; j++) for (int i = 0; i < 16; i++) v[j][i] = Math.rint(v[j][i] * 1.10);
        Simulator s = new Simulator(g.with(v), g, 21);
        Tuner q = new Tuner(s);
        for (int i = 0; i < 20000; i++) {
            q.offer(s.next(.066));
            if (q.verified && !q.armed) q.arm(s.t);
        }
        boolean kept = true;
        for (int j = 13; j < 16; j++) for (int i = 0; i < 16; i++) kept &= q.current.v[j][i] >= q.base.v[j][i];
        check("carga alta: nunca retira combustível sozinho", kept, "10% rico mantido");
    }

    /** Rows 80/90/100 cannot tell half throttle at 88 kPa from full throttle at 92. Half throttle reads rich there; that must not lean full throttle. */
    private static void coarseTopRows() throws Exception {
        Grid real = Simulator.practiceMap();
        double[] y = {16, 20, 26, 30, 36, 40, 46, 50, 56, 62, 66, 70, 80, 90, 100, 106};
        double[][] v = new double[16][16];
        for (int j = 0; j < 16; j++) for (int i = 0; i < 16; i++) v[j][i] = Math.rint(j < 13 ? real.v[Math.min(j, 12)][i] : real.at(real.rpm[i], 92));
        for (int j = 10; j < 13; j++) for (int i = 0; i < 16; i++) v[j][i] = Math.rint(real.at(real.rpm[i], y[j]));
        Simulator s = new Simulator(new Grid(real.rpm, y, v), real, 17);
        Tuner q = new Tuner(s);
        q.trackMode = true;
        s.pedalLimit = 45;
        for (int i = 0; i < 20000; i++) {
            q.offer(s.next(.066));
            if (q.verified && !q.armed) q.arm(s.t);
        }
        boolean kept = true;
        for (int j = 13; j < 16; j++) for (int i = 0; i < 16; i++) kept &= q.current.v[j][i] >= q.base.v[j][i];
        check("modo pista: sem pedal no fundo não retira nada de cima", kept, q.writes + " gravações");
        s.pedalLimit = 100;
        for (int i = 0; i < 20000; i++) q.offer(s.next(.066));
        double worst = 0;
        for (double rpm = 1500; rpm <= 5500; rpm += 100) worst = Math.max(worst, real.at(rpm, 92) / q.current.at(rpm, 92) - 1);
        check("modo pista não empobrece plena carga por causa do meio pedal", worst < .035, String.format("pior falta em plena carga %.1f%%, %d gravações", 100 * worst, q.writes));
        // One shared cell: twelve stretches at half throttle say 6 % rich, three at full throttle say 4 % lean. The lean ones decide.
        s = sim(1);
        q = new Tuner(s);
        for (int i = 0; i < 300; i++) q.offer(s.next(.066));
        int k = 14 * 16 + 6;
        double[] w = new double[256];
        w[k] = 1;
        for (int i = 0; i < 15; i++) q.learner.observe(w, i % 5 == 4 ? .04 : -.06, .0006, false, .6, 1000 + 3 * i);
        check("plena carga pobre decide a célula dividida com meio pedal", q.wanted(k) > q.base.cell(k) * 1.01 && q.learner.x[k] < 0, String.format("média %+.1f%%, aplica %+.1f%%", 100 * q.learner.x[k], 100 * (q.wanted(k) / q.base.cell(k) - 1)));
    }

    private static void knee() {
        Simulator s = sim(8);
        SwitchFinder w = new SwitchFinder();
        for (int i = 0; i < 40000; i++) w.offer(s.next(.066));
        for (SwitchFinder.Result r : w.results()) {
            // The virtual manifold curve crosses 90 % of Baro close to knee(rpm); solve it numerically for the truth.
            if (!r.solid()) continue;
            double lo = 1, hi = 95;
            for (int i = 0; i < 60; i++) {
                double m = (lo + hi) / 2;
                if (Simulator.manifoldForTest(r.rpm, m) < .9 * 92) lo = m; else hi = m;
            }
            check("virada a " + (int) r.rpm, Math.abs(r.tps - lo) < .8, String.format("medido %.1f real %.1f", r.tps, lo));
        }
    }

    /** Mean mixture error while the scripted driver laps the map. */
    private static double mixture(Simulator s, int records) {
        Learner probe = new Learner(s.table(), 14.7);
        double e = 0;
        int n = 0;
        for (int i = 0; i < records; i++) {
            Frame f = s.next(.066);
            if (!probe.offer(f, 80)) continue;
            e += Math.abs(f.afr / f.target - 1);
            n++;
        }
        return e / n;
    }

    /** Converting a good MAP map must give a hybrid map with the same mixture, with and without the pedal curve. */
    private static void stageB() throws Exception {
        for (boolean curve : new boolean[] {false, true}) {
            Grid g = Simulator.practiceMap();
            Simulator s = new Simulator(g, g, 31);
            double before = mixture(s, 20000);
            Pedal pedal = curve ? Pedal.curve(s) : Pedal.LINEAR;
            double[] knee = new double[6];
            for (int i = 0; i < 6; i++) {
                double lo = 1, hi = 95;
                for (int k = 0; k < 60; k++) if (Simulator.manifoldForTest(SwitchFinder.ANCHORS[i], (lo + hi) / 2) < .9 * 92) lo = (lo + hi) / 2; else hi = (lo + hi) / 2;
                knee[i] = lo;
            }
            StageB b = new StageB(g, new Grid(s.array("rpmBinsAFR"), s.array("loadBinsAFR"), s.table("afrTable")), SwitchFinder.ANCHORS, knee, pedal, 92);
            s.setArray("fuelLoadBins", b.ve.load);
            s.setTable("veTable", b.ve.v);
            s.setArray("loadBinsAFR", b.target.load);
            s.setTable("afrTable", b.target.v);
            s.setArray("itbSwitchTps", b.switchTps);
            s.setOption("m52NlTpsEnable", curve ? "Enabled" : "Disabled");
            s.setOption("m52ItbLoadEnable", "Enabled");
            double after = mixture(s, 20000);
            check("Stage B mantém a mistura" + (curve ? " com curva de pedal" : ""), after < before + .02, String.format("erro médio %.3f antes, %.3f depois", before, after));
            s.setArray("itbSwitchTps", knee);
            if (!curve) continue;
            double wrong = mixture(s, 20000);
            check("virada na unidade errada seria notada", wrong > 2 * after, String.format("erro médio %.3f com pedal linear gravado e curva ligada", wrong));
        }
    }

    /** The switch curve the guide proposes must be in the unit the firmware compares. */
    private static void switchUnit() throws Exception {
        Simulator s = sim(8);
        s.setOption("m52NlTpsEnable", "Enabled");
        Tuner q = new Tuner(s);
        Guide g = new Guide(q);
        for (int i = 0; i < 40000; i++) q.offer(s.next(.066));
        SwitchFinder.Result[] r = q.knee.results();
        double[] stored = null;
        for (Guide.Goal z : g.build(r).get(1)) for (Guide.Change c : z.changes) if (c.name.equals("itbSwitchTps")) stored = (double[]) c.value;
        Pedal p = Pedal.curve(s);
        check("curva proposta passa pela curva de pedal", stored != null && Math.abs(stored[1] - p.map(r[1].tps)) < 1 && stored[1] > 2 * r[1].tps, stored == null ? "sem proposta" : r[1].tps + " → " + stored[1]);
    }

    /** A driver who does what the coach says finishes light and part load in a few minutes. */
    private static void guided() throws Exception {
        for (long seed = 1; seed <= 3; seed++) {
            Simulator s = sim(seed);
            Tuner q = new Tuner(s);
            Guide g = new Guide(q);
            q.trackMode = true;
            q.arm(0);
            while (s.t < 900) {
                int k = g.next();
                if (k >= 0) s.goTo(q.base.rpm[k % 16], q.base.load[k / 16]);
                Frame f = s.next(.066);
                q.offer(f);
                g.offer(f);
            }
            int[] a = g.progress(1), b = g.progress(2), c = g.progress(3);
            check("roteiro completo seed " + seed, a[0] >= .9 * a[2] && b[0] + q.atLimit() >= .9 * b[2] && c[0] >= .9 * c[2], a[0] + "/" + a[2] + " " + b[0] + "/" + b[2] + " " + c[0] + "/" + c[2] + " em 15 min");
        }
    }

    /** Tables with other axes, or a change of load mode, restart learning instead of mixing evidence. */
    private static void newAxes() throws Exception {
        Simulator s = sim(12);
        Tuner q = new Tuner(s);
        for (int i = 0; i < 3000; i++) {
            q.offer(s.next(.066));
            if (q.verified && !q.armed && i < 2000) q.arm(s.t);
        }
        double[] y = s.array("fuelLoadBins");
        y[15] = 90;
        s.setArray("fuelLoadBins", y);
        for (int i = 0; i < 40; i++) q.offer(s.next(.066));
        check("eixo novo desliga e recomeça", !q.armed && q.base.load[15] == 90 && q.learner.observations < 5, q.events.get(q.events.size() - 1).text);
        for (int i = 0; i < 200; i++) q.offer(s.next(.066));
        check("eixo novo volta a ser conferido", q.verified, q.hold);
    }

    /** The owner's own RPM, MAP and pedal from a real log, with a virtual engine whose true VE differs from his map. */
    private static void realDriving(LogFile log) throws Exception {
        Grid start = new Grid(log.array("rpmBins"), log.array("fuelLoadBins"), log.table("veTable")), truth = Simulator.hidden(start, 4);
        Simulator ecu = new Simulator(start, truth, 1);
        ecu.setOption("m52ItbLoadEnable", log.option("m52ItbLoadEnable"));
        Tuner q = new Tuner(ecu);
        java.util.Random r = new java.util.Random(5);
        double film = -1, sensor = 1, before = 0, after = 0, time = 0;
        java.util.ArrayDeque<double[]> pipe = new java.util.ArrayDeque<>();
        q.arm(0);
        for (int lap = 0; lap < 2; lap++) {
            Frame p = null;
            for (Frame s : log.frames) {
                double dt = p == null ? .067 : Math.max(.02, Math.min(.3, s.t - p.t));
                p = s;
                if (lap == 1) {
                    if (!s.running() || s.dfco || s.overrun() || s.hard || s.duty > 79) continue;
                    double need = truth.at(s.rpm, s.load);
                    before += dt * Math.abs(need / start.at(s.rpm, s.load) - 1);
                    after += dt * Math.abs(need / q.current.at(s.rpm, s.load) - 1);
                    time += dt;
                    continue;
                }
                Frame f = new Frame();
                f.t = s.t;
                f.rpm = s.rpm;
                f.map = s.map;
                f.baro = s.baro;
                f.tps = s.tps;
                f.load = s.load;
                f.target = s.target;
                f.pw = s.pw;
                f.ae = s.ae;
                f.wue = s.wue;
                f.clt = Math.min(95, s.clt);
                f.volt = s.volt;
                f.duty = s.duty;
                f.vvt = s.vvt;
                f.secl = Math.floor(s.t) % 256;
                f.dfco = s.dfco;
                f.hard = s.hard;
                f.ve1 = ecu.table().q8(s.rpm, s.load);
                double fuel = s.dfco || s.pw < 1 ? 0 : f.ve1 * (1 + (s.ae - 100) / 300);
                film = film < 0 ? fuel : film + (fuel - film) * Math.min(1, dt / .14);
                double now = film > 5 ? truth.at(s.rpm, s.load) * (1 + r.nextGaussian() * .01) / film * s.target / 14.7 : 2, seen = now;
                pipe.addLast(new double[] {s.t, now});
                while (pipe.size() > 1 && pipe.peekFirst()[0] < s.t - Math.max(.05, Learner.lag(s.rpm) * .75 - .12)) seen = pipe.removeFirst()[1];
                sensor += (Math.min(1.3, seen) - sensor) * Math.min(1, dt / .09);
                f.afr = s.rpm < 450 ? 17.4 : Math.min(17.4, Math.max(9.6, Math.rint(sensor * 147) / 10));
                q.offer(f);
                if (!q.armed) q.arm(f.t);
            }
        }
        check("dirigindo como no log " + log.name, time < 120 || after < .75 * before, String.format("erro %.1f%% → %.1f%% depois de um trajeto, %d gravações", 100 * before / time, 100 * after / time, q.writes));
    }

    private static void replay(File f) throws Exception {
        LogFile log = new LogFile(f);
        Tuner q = new Tuner(log);
        int bad = 0, n = 0;
        for (Frame x : log.frames) {
            if (x.rpm >= q.base.rpm[0]) {
                n++;
                if (q.base.q8(x.rpm, x.load) != (int) x.ve1) bad++;
            }
            q.offer(x);
        }
        System.out.printf("%s: %d registros, VE1 diferente em %d/%d, observações %d, reinícios %d, CLT máx %.0f, pobre em carga %.1f s%n", log.name, log.frames.size(), bad, n, q.learner.observations, q.reboots, q.maxClt, q.leanSeconds);
        for (Tuner.Event e : q.events) System.out.printf("   %6.1f s %s %s%n", e.t, e.level, e.text);
        realDriving(log);
        check("replay " + log.name, bad == 0 && q.writes == 0 && (q.learner.observations > 0 || q.maxClt >= 100), q.learner.observations);
    }

    /** A steady engine at one point that needs {@code need} times what the starting table gives. The last digit of the sensor moves, as a real one does. */
    private static Frame steady(Tuner q, int i, double rpm, double load, double need) {
        Frame f = new Frame();
        f.t = i * .066;
        f.secl = Math.floor(f.t) % 256;
        f.rpm = rpm;
        f.map = f.load = load;
        f.baro = 92;
        f.tps = 12;
        f.pw = 4;
        f.clt = 85;
        f.duty = 20;
        f.target = 14.7;
        f.ve1 = q.current.q8(rpm, load);
        f.afr = Math.rint(147 * need * q.base.at(rpm, load) / f.ve1 + i % 3 - 1) / 10;
        return f;
    }

    private interface Twist { void on(Frame f, int i); }

    private static int evidence(Twist w) throws Exception {
        Tuner q = new Tuner(sim(1));
        for (int i = 0; i < 300; i++) {
            Frame f = steady(q, i, 2200, 46, 1.05);
            w.on(f, i);
            q.offer(f);
        }
        return q.learner.observations;
    }

    /** Every condition in which the mixture says nothing about the VE table, one at a time, on an otherwise perfect record. */
    private static void filters() throws Exception {
        int clean = evidence((f, i) -> { });
        check("trecho limpo vira medida", clean > 20, clean);
        String[] name = {"aquecimento", "pós-partida", "injetor no teto", "VANOS alternando", "enriquecimento há pouco", "corte há pouco", "pulso curto há pouco", "limitador", "sem sincronismo", "motor frio", "pedal mexendo", "carga variando"};
        Twist[] twist = {(f, i) -> f.wue = 108, (f, i) -> f.engine = 4, (f, i) -> f.duty = 79.6, (f, i) -> f.vvt = i / 10 % 2 * 100, (f, i) -> f.ae = i % 9 == 0 ? 140 : 100, (f, i) -> f.dfco = i % 9 == 0,
            (f, i) -> f.pw = i % 9 == 0 ? 1 : 4, (f, i) -> f.hard = i % 9 == 0, (f, i) -> f.sync = false, (f, i) -> f.clt = 70, (f, i) -> f.tps = i % 9 == 0 ? 15 : 12, (f, i) -> f.load = f.map = i % 9 == 0 ? 52 : 46};
        for (int k = 0; k < name.length; k++) {
            int n = evidence(twist[k]);
            check("não aprende com " + name[k], n == 0, n);
        }
        int n = evidence((f, i) -> f.afr = 14.2);
        check("não aprende com sonda parada", n <= 2, n);
        // The ECU ignores the sensor for a while after a start; so must we.
        Simulator s = sim(1);
        s.tune.put("ego_sdelay", 40.0);
        Tuner q = new Tuner(s);
        int early = -1;
        for (int i = 0; i < 900; i++) {
            Frame f = steady(q, i, i < 15 ? 0 : 2200, 46, 1.05);
            q.offer(f);
            if (f.t < 40) early = q.learner.observations;
        }
        check("espera a sonda aquecer após a partida", early == 0 && q.learner.observations > 10, early + " antes, " + q.learner.observations + " depois");
        // A slow ramp over an error that begins at 50 kPa: without the transport delay it would be blamed on a higher row.
        q = new Tuner(sim(1));
        java.util.ArrayDeque<Double> pipe = new java.util.ArrayDeque<>();
        double worst = 0;
        for (int i = 0; i < 9000; i++) {
            double load = 42 + 3 * (i * .066 % 6), lag = Learner.lag(1400);
            Frame f = steady(q, i, 1400, load, 1);
            pipe.addLast(1 + .1 / (1 + Math.exp(50 - load)));
            double seen = pipe.size() * .066 > lag ? pipe.removeFirst() : pipe.peekFirst();
            f.afr = Math.rint(147 * seen + i % 3 - 1) / 10;
            q.offer(f);
        }
        for (double load : new double[] {48, 50, 52}) {
            double learnt = 0, w[] = new double[256];
            q.base.basis(1400, load, 1, w);
            for (int k = 0; k < 256; k++) learnt += w[k] * q.learner.x[k];
            if (load == 50) worst = learnt - .05;
        }
        check("o atraso da sonda aponta para a linha certa", Math.abs(worst) < .012, String.format("desvio %.3f a 50 kPa", worst));
    }

    /** Writes in the first {@code seconds} after arming with 10 % missing, with something odd going on since record {@code from}. */
    private static Tuner held(int from, double seconds, Twist w) throws Exception {
        Tuner q = new Tuner(sim(1));
        for (int i = 0; i < 100 + seconds / .066; i++) {
            Frame f = steady(q, i, 2200, 46, 1.10);
            if (i >= from) w.on(f, i);
            if (i == 100) q.arm(f.t);
            q.offer(f);
        }
        return q;
    }

    private static void holds() throws Exception {
        check("sem nada estranho ele grava", held(100, .9, (f, i) -> { }).writes == 1, "1 gravação");
        Tuner q = held(100, 2.9, (f, i) -> f.volt = 11);
        check("tensão baixa segura a escrita", q.writes == 0 && q.hold.contains("Tensão"), q.hold);
        q = held(100, 2.9, (f, i) -> f.syncLoss = 1);
        check("perda de sincronismo segura a escrita por 3 s", q.writes == 0 && q.syncLosses == 1, q.hold);
        q = held(100, .9, (f, i) -> f.t += 2);
        check("falha de dados segura a escrita por 1 s", q.writes == 0, q.hold);
        q = held(60, 2.9, (f, i) -> f.ve1 += 3);
        check("3 pontos de VE de diferença já bloqueiam", q.writes == 0 && !q.verified, q.hold);
        // TunerStudio accepts the call but the table does not change.
        Simulator s = sim(1);
        q = new Tuner(s);
        for (int i = 0; i < 100; i++) q.offer(steady(q, i, 2200, 46, 1.10));
        q.arm(6.6);
        s.stale = s.table("veTable");
        q.offer(steady(q, 101, 2200, 46, 1.10));
        check("gravação que não pega desliga o acerto", !q.armed && q.writes == 0, q.events.get(q.events.size() - 1).text);
        // Removing fuel needs more proof than adding it.
        q = new Tuner(sim(1));
        int k = q.base.nearest(2200, 46), i = 0;
        while (q.learner.seconds[k] < 1.2) q.offer(steady(q, i++, 2200, 46, .90));
        boolean soon = q.wanted(k) < q.current.cell(k);
        double sd = q.learner.sd(k);
        while (q.learner.seconds[k] < 5) q.offer(steady(q, i++, 2200, 46, .90));
        check("retirar pede 4 s de prova", !soon && sd < .03 && q.wanted(k) < q.current.cell(k), String.format("±%.3f com 1,2 s", sd));
        // Above the last row the firmware uses the last row, so VE1 still has to match.
        q = new Tuner(sim(1));
        for (i = 0; i < 40; i++) q.offer(steady(q, i, 3000, 95, 1));
        boolean right = q.verified;
        for (; i < 80; i++) {
            Frame f = steady(q, i, 3000, 95, 1);
            f.ve1 = 3;
            q.offer(f);
        }
        check("VE1 conferida também acima da última linha", right && !q.verified, q.hold);
        // Whole VE numbers inside the limit, never rounded past it.
        int bad = 0;
        for (int start = 13; start <= 236; start++) for (int way = -1; way <= 1; way += 2) {
            Grid g = Simulator.practiceMap();
            double[][] v = new double[16][16];
            for (double[] r : v) java.util.Arrays.fill(r, start);
            q = new Tuner(new Simulator(g.with(v), g, 1));
            q.learner.x[k] = .5 * way;
            q.learner.p[k][k] = 1e-6;
            q.learner.seconds[k] = 10;
            q.learner.visits[k] = 5;
            double w = q.wanted(k);
            if (Math.abs(w / start - 1) > .08 + 1e-9 || w != Math.rint(w) || start > 25 && Math.abs(w - start) < 1) bad++;
        }
        check("limite de 8% em números inteiros", bad == 0, bad);
        // Noisy evidence (high sd) must neither add nor remove fuel.
        q = new Tuner(sim(1));
        for (int way : new int[] {1, -1}) {
            q.learner.x[k] = .06 * way;
            q.learner.p[k][k] = .05 * .05;
            q.learner.seconds[k] = 10;
            q.learner.visits[k] = 5;
            check("sem certeza não " + (way > 0 ? "acrescenta" : "retira") + " combustível", q.wanted(k) == q.current.cell(k), String.format("sd=%.3f wanted=%.0f", q.learner.sd(k), q.wanted(k)));
        }
        // proven requires VE1 verification even when orientation itself returns 1.
        q = new Tuner(sim(1));
        for (i = 0; i < 12; i++) {
            Frame f = steady(q, i, 2200, 46, 1);
            f.ve1 = 3;
            q.offer(f);
        }
        q.offer(steady(q, 12, 2400, 50, 1));
        check("proven exige VE1 conferida", !q.verified && !q.proven, q.verified + " / " + q.proven);
    }

    /** A sensor that stops moving inside its range, and one stuck at the lean end. */
    private static void deadSensor() throws Exception {
        for (double stuck : new double[] {13.2, 17.4}) {
            Grid g = Simulator.practiceMap();
            Simulator s = new Simulator(g, g, 9);
            Tuner q = new Tuner(s);
            for (int i = 0; i < 3000; i++) {
                q.offer(s.next(.066));
                if (q.verified && !q.armed) q.arm(s.t);
            }
            Grid before = q.current;
            String said = "";
            for (int i = 0; i < 1500; i++) {
                Frame f = s.next(.066);
                f.afr = stuck;
                String x = q.offer(f);
                if (x != null) said += x + " ";
            }
            double worst = 0;
            for (int k = 0; k < 256; k++) worst = Math.max(worst, Math.abs(q.current.cell(k) / before.cell(k) - 1));
            check("sonda parada em " + stuck + " desliga o acerto e avisa", !q.armed && said.contains("onda") && said.contains("Acerto desligado") && worst <= (stuck < 17 ? .032 : .081), String.format("%s mudança máxima %.1f%%", said, 100 * worst));
            // While still stuck/pinned, hold stays active and re-arming writes nothing; STOP is not buried by rail warnings.
            int w0 = q.writes;
            String holdNow = q.hold;
            int stopIdx = -1;
            for (int i = q.events.size() - 1; i >= 0; i--) if (q.events.get(i).level == Tuner.Level.STOP) { stopIdx = i; break; }
            boolean buried = false;
            for (int i = stopIdx + 1; i < q.events.size(); i++) if (q.events.get(i).text.contains("Buraco pobre")) buried = true;
            q.arm(s.t);
            for (int i = 0; i < 600; i++) {
                Frame f = s.next(.066);
                f.afr = stuck;
                q.offer(f);
            }
            check("sonda travada em " + stuck + " segura religação sem gravar", !holdNow.isEmpty() && q.writes == w0 && stopIdx >= 0 && !buried, holdNow + " / +" + (q.writes - w0));
        }
    }

    private static Simulator hybrid(Grid table, Grid truth, long seed) throws Exception {
        Simulator s = new Simulator(table, truth, seed);
        double[] knee = new double[6];
        for (int i = 0; i < 6; i++) {
            double lo = 1, hi = 95;
            for (int k = 0; k < 60; k++) if (Simulator.manifoldForTest(SwitchFinder.ANCHORS[i], (lo + hi) / 2) < .9 * 92) lo = (lo + hi) / 2; else hi = (lo + hi) / 2;
            knee[i] = lo;
        }
        StageB b = new StageB(table, new Grid(s.array("rpmBinsAFR"), s.array("loadBinsAFR"), s.table("afrTable")), SwitchFinder.ANCHORS, knee, Pedal.LINEAR, 92);
        s.setArray("fuelLoadBins", b.ve.load);
        s.setTable("veTable", b.ve.v);
        s.setArray("loadBinsAFR", b.target.load);
        s.setTable("afrTable", b.target.v);
        s.setArray("itbSwitchTps", b.switchTps);
        s.setOption("m52ItbLoadEnable", "Enabled");
        return s;
    }

    /** In hybrid load the 50 % row is 90 % of Baro: as high as any other high load row. */
    private static void hybridHighLoad() throws Exception {
        Grid g = Simulator.practiceMap();
        double[][] v = Grid.copy(g.v);
        for (double[] r : v) for (int i = 0; i < 16; i++) r[i] = Math.rint(r[i] * 1.10);
        Simulator s = hybrid(g.with(v), g, 21);
        Tuner q = new Tuner(s);
        Guide z = new Guide(q);
        for (int i = 0; i < 20000; i++) {
            Frame f = s.next(.066);
            q.offer(f);
            z.offer(f);
            if (q.verified && !q.armed) q.arm(s.t);
        }
        int high = 0, light = 0;
        for (int k = 0; k < 256; k++) if (q.current.cell(k) < q.base.cell(k)) if (q.base.load[k / 16] >= 47) high++; else light++;
        check("ITB: carga alta nunca perde combustível na rua", high == 0 && light > 10, high + " em carga alta, " + light + " em carga leve");
        String offered = "";
        for (Guide.Goal x : z.build(q.knee.results()).get(1)) offered += x.action;
        check("ITB ligado: não oferece trocar só a curva de virada", offered.isEmpty(), offered);
        s.tune.put("advTable1", new double[16][16]);
        for (int i = 0; i < 16; i++) ((double[][]) s.tune.get("advTable1"))[8][i] = 38;
        s.tune.put("mapBins1", StageB.LOAD.clone());
        s.tune.put("rpmBins2", g.rpm.clone());
        String[] seen = new String[2];
        for (int i = 0; i < 2; i++) {
            s.setOption("m52ItbIgnVvtEnable", i == 0 ? "Disabled" : "Enabled");
            for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.startsWith("Ponto")) seen[i] = x.state.toString();
        }
        check("ponto de cruzeiro na linha 50 só alarma com ignição em ITB", seen[0].equals("OK") && seen[1].equals("WARN"), seen[0] + " / " + seen[1]);
    }

    /** Whatever the MAP based AFR table does near full load, the hybrid one never gets leaner as the throttle opens past the switch. */
    private static void targets() throws Exception {
        Simulator s = sim(1);
        double[][] afr = s.table("afrTable");
        for (int i = 6; i < 9; i++) afr[15][i] = 14;
        StageB b = new StageB(s.table(), new Grid(s.array("rpmBinsAFR"), s.array("loadBinsAFR"), afr), SwitchFinder.ANCHORS, Guide.LOGGED_KNEE, Pedal.LINEAR, 92);
        boolean ok = true;
        for (int j = 9; j < 16; j++) for (int i = 0; i < 16; i++) ok &= b.target.v[j][i] <= b.target.v[j - 1][i];
        check("alvo de mistura nunca empobrece acima da virada", ok, b.target.v[15][7]);
    }

    /** What the coach may ask for on the street. */
    private static void street() throws Exception {
        Simulator s = sim(2);
        Tuner q = new Tuner(s);
        Guide g = new Guide(q);
        q.arm(0);
        int lug = 0, hard = 0;
        while (s.t < 900) {
            int k = g.next();
            if (k >= 0) {
                double rpm = q.base.rpm[k % 16], y = q.ratio(q.base.load[k / 16]);
                if (rpm <= 1100 && y > .5) lug++;
                if (y >= .85 || rpm > 3600 && y >= .7) hard++;
                s.goTo(rpm, q.base.load[k / 16]);
            }
            Frame f = s.next(.066);
            q.offer(f);
            g.offer(f);
        }
        int[] a = g.progress(1), b = g.progress(2);
        check("na rua não pede carga alta nem motor arrastado", lug == 0 && hard == 0, lug + " / " + hard);
        check("na rua ainda termina cruzeiro e carga parcial", a[0] >= .8 * a[2] && b[0] + q.atLimit() >= .6 * b[2], a[0] + "/" + a[2] + " " + b[0] + "/" + b[2]);
    }

    /** Guided acceleration enrichment, starting from the 40 ms the owner's tune has. */
    private static void openings() throws Exception {
        Grid g = Simulator.practiceMap();
        Simulator s = new Simulator(g, g, 5);
        s.tune.put("aeTime", 40.0);
        s.pedalRate = 200;
        Tuner q = new Tuner(s);
        Guide z = new Guide(q);
        StringBuilder path = new StringBuilder();
        Guide.Goal goal = null;
        int rounds = 0;
        double first = -1, last = -1;
        for (; rounds < 7; rounds++) {
            z.build(q.knee.results());
            double until = s.t + 45;
            while (s.t < until) {
                s.goTo(2000, s.t % 8 < 4 ? 36 : 90);          // about 5 to 25 % of pedal
                Frame f = s.next(.066);
                q.offer(f);
                z.offer(f);
            }
            for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.equals("Pisadas rápidas")) goal = x;
            last = seconds(goal.value);
            if (first < 0) first = last;
            path.append(goal.value).append(" | ");
            if (goal.action.isEmpty()) break;
            for (Guide.Change c : goal.changes) if (c.value instanceof Double) s.setScalar(c.name, (Double) c.value); else s.setArray(c.name, (double[]) c.value);
        }
        double[] rates = s.array("taeRates");
        String way = "";
        for (int i = 0; i < 2; i++) for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.startsWith("Enriquecimento")) {
            way += x.action + " / ";
            for (Guide.Change c : x.changes) if (c.value instanceof String) s.setOption(c.name, (String) c.value); else s.setArray(c.name, (double[]) c.value);
        }
        check("testar X-Tau e voltar à tabela", way.equals("Testar X-Tau / Voltar à tabela TPS / ") && java.util.Arrays.equals(rates, s.array("taeRates")) && s.option("m52XTauEnable").equals("Disabled"), way);
        check("pisada pobre é corrigida em poucos passos", goal.state == Guide.State.OK && rounds >= 1 && rounds <= 5 && first > .15 && last <= .15 && rates[1] < 250 && rates[0] <= 30, path + "Accel Time " + s.scalar("aeTime") + " " + java.util.Arrays.toString(s.array("taeRates")));
        // Dirty VE (12% lean) must be discarded as VE error, never triggering AE enrichment.
        double[][] leanV = Grid.copy(g.v);
        for (int j = 0; j < 16; j++) for (int i = 0; i < 16; i++) leanV[j][i] = Math.rint(leanV[j][i] * .88);
        Simulator dirty = new Simulator(g.with(leanV), g, 6);
        dirty.tune.put("aeTime", 40.0);
        dirty.pedalRate = 200;
        Tuner qd = new Tuner(dirty);
        Guide zd = new Guide(qd);
        for (int i = 0; i < 700; i++) {
            dirty.goTo(2000, dirty.t % 8 < 4 ? 36 : 90);
            Frame f = dirty.next(.066);
            qd.offer(f);
            zd.offer(f);
        }
        Guide.Goal gd = null;
        for (Guide.Goal x : zd.build(qd.knee.results()).get(5)) if (x.title.equals("Pisadas rápidas")) gd = x;
        check("pisada com VE errada é descartada e explicada", zd.stabs() == 0 && gd.action.isEmpty() && gd.value.contains("descartada"), gd.value);
        // Opening right after fuel cut (< 1 s) must be ignored.
        Simulator sc = new Simulator(g, g, 7);
        Tuner qc = new Tuner(sc);
        Guide zc = new Guide(qc);
        double tc = 0;
        for (int i = 0; i < 60; i++, tc += .066) {
            Frame f = steady(qc, i, 2000, 36, 1);
            f.t = tc;
            f.tps = i < 20 ? 0 : i < 26 ? 5 : 25;
            f.map = i < 20 ? 25 : i < 26 ? 36 : 88;
            f.dfco = i < 20;
            f.pw = i < 20 ? 0 : 3;
            if (i >= 26 && i < 38) f.afr = 17.2;
            qc.offer(f);
            zc.offer(f);
        }
        check("pisada logo após corte não conta", zc.stabs() == 0, zc.stabs());
        // Synthetic clean stabs check caps (aeTime <= 250, taeRates[0] <= 30, [1..3] <= 250), rich reduction, and X-Tau direction + 60% cap.
        checkTransientStep(g, "Disabled", 230, new double[] {28, 230, 240, 245}, new double[] {55, 55, 55, 55, 55}, true, true, "teto de duração em 250 ms", (c) -> c.name.equals("aeTime") && ((Double) c.value) == 250.0);
        checkTransientStep(g, "Disabled", 250, new double[] {28, 230, 240, 245}, new double[] {55, 55, 55, 55, 55}, true, false, "tetos da tabela TPS (30% lento, 250% rápido)", (c) -> c.name.equals("taeRates") && ((double[]) c.value)[0] <= 30 && ((double[]) c.value)[1] == 250 && ((double[]) c.value)[3] == 250);
        checkTransientStep(g, "Disabled", 150, new double[] {20, 120, 180, 220}, new double[] {55, 55, 55, 55, 55}, false, false, "excesso reduz a tabela TPS", (c) -> c.name.equals("taeRates") && ((double[]) c.value)[1] < 120 && ((double[]) c.value)[3] < 220);
        checkTransientStep(g, "Enabled", 100, new double[] {0, 0, 0, 0}, new double[] {55, 55, 55, 55, 55}, true, false, "X-Tau pobre sobe até teto de 60%", (c) -> c.name.equals("xtauPuddleFrac") && ((double[]) c.value)[0] == 60.0);
        checkTransientStep(g, "Enabled", 100, new double[] {0, 0, 0, 0}, new double[] {50, 50, 50, 50, 50}, false, false, "X-Tau rico reduz fração", (c) -> c.name.equals("xtauPuddleFrac") && ((double[]) c.value)[0] < 50.0);
    }

    private static void checkTransientStep(Grid g, String xtau, double aeTime, double[] rates, double[] puddle, boolean lean, boolean late, String label, java.util.function.Predicate<Guide.Change> ok) throws Exception {
        Simulator s = new Simulator(g, g, 8);
        s.tune.put("m52XTauEnable", xtau);
        s.tune.put("aeTime", aeTime);
        s.tune.put("taeRates", rates.clone());
        s.tune.put("xtauPuddleFrac", puddle.clone());
        Tuner q = new Tuner(s);
        Guide z = new Guide(q);
        z.build(q.knee.results());
        double t = 0;
        for (int stab = 0; stab < 5; stab++) {
            for (int i = 0; i < 45; i++, t += .066) {
                Frame f = steady(q, i, 2000, i < 15 ? 36 : 88, 1);
                f.t = t;
                f.tps = i < 15 ? 5 : 25;
                f.map = i < 15 ? 36 : 88;
                double dt = (i - 15) * .066;
                if (lean) f.afr = late ? (dt >= .36 && dt < .75 ? 17.0 : 14.7) : (dt >= .05 && dt < .32 ? 17.0 : 14.7);
                else f.afr = dt >= .05 && dt < .55 ? 11.8 : 14.7;
                q.offer(f);
                z.offer(f);
            }
        }
        Guide.Goal goal = null;
        for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.equals("Pisadas rápidas")) goal = x;
        boolean matched = false;
        if (goal != null) for (Guide.Change c : goal.changes) if (ok.test(c)) matched = true;
        check(label, matched, goal == null ? "null" : goal.value + " -> " + goal.action + " " + goal.changes.size());
    }

    /** Practice shows the last phase too: the virtual driver stabs the pedal and the step on offer helps. */
    private static void practice() throws Exception {
        Grid g = Simulator.practiceMap();
        Simulator s = new Simulator(g, g, 7);
        s.tune.put("aeTime", 40.0);
        Session q = new Session(Session.Kind.PRACTICE, s);
        q.speed = 40;
        q.focus = 5;
        q.start();
        String first = "", last = "";
        int steps = 0;
        Object seen = null;
        for (int w = 0; w < 2000 && steps < 3; w++) {
            Thread.sleep(10);
            if (q.view.goals == seen) continue;
            seen = q.view.goals;
            for (Guide.Goal x : q.view.goals.get(5)) if (x.title.startsWith("Pisadas") && x.value.startsWith("6 medidas")) {
                if (first.isEmpty()) first = x.value;
                last = x.value;
                steps++;
                if (!x.action.isEmpty()) q.apply(x.title, x.changes);
                else steps = 3;
            }
        }
        q.stop();
        check("treino das pisadas", steps == 3 && seconds(last) < seconds(first), first + " → " + last);
    }

    private static double seconds(String value) { return Double.parseDouble(value.replaceAll(".* ([0-9,]+) s pobre.*", "$1").replace(',', '.')); }

    /** The map check before accepting a base points at a cell that sticks out, and stays quiet when the whole area moved. */
    private static void spikes() throws Exception {
        Simulator s = sim(1);
        Tuner q = new Tuner(s);
        int k = 7 * 16 + 6;
        double[][] v = s.table("veTable");
        for (int j = 6; j < 9; j++) for (int i = 5; i < 8; i++) v[j][i] = Math.rint(v[j][i] * 1.07);
        q.current = q.base.with(v);
        int even = q.spike();
        v = s.table("veTable");
        v[7][6] = Math.rint(v[7][6] * 1.08);
        q.current = q.base.with(v);
        check("célula destacada é apontada", even == -1 && q.spike() == k, even + " / " + q.spike());
    }

    private static List<Frame> laps(Simulator s, int n) {
        List<Frame> f = new java.util.ArrayList<>();
        for (int i = 0; i < n; i++) f.add(s.next(.066));
        return f;
    }

    /** A recorded drive only counts where its rows and its fuel equation mean the same as today's. */
    private static void recorded() throws Exception {
        Grid g = Simulator.practiceMap(), truth = Simulator.hidden(g, 3);
        String[] what = {"kPa com log em ITB", "ITB com log em kPa", "ITB com outra curva de virada", "ITB com a mesma curva", "outro Required Fuel"};
        for (int i = 0; i < what.length; i++) {
            Simulator car = i == 0 || i == 4 ? new Simulator(g, truth, 1) : hybrid(g, truth, 1), log = i == 1 || i == 4 ? new Simulator(g, truth, 2) : hybrid(g, truth, 2);
            if (i == 2) log.setArray("itbSwitchTps", new double[] {12, 16, 20, 25, 30, 36});
            if (i == 4) {
                car.tune.put("reqFuel", 6.7);
                log.tune.put("reqFuel", 7.4);
            }
            List<Frame> drive = laps(log, 9000);
            Session live = new Session(Session.Kind.LIVE, car);
            live.paused = true;
            live.start();
            live.learnFrom(log, drive, "teste");
            for (int w = 0; w < 400 && live.tuner.events.isEmpty(); w++) Thread.sleep(10);
            live.stop();
            String said = live.tuner.events.isEmpty() ? "nada" : live.tuner.events.get(0).text;
            boolean use = i == 0 || i == 3;
            double e = 0, w = 0;
            Learner l = live.tuner.learner;
            if (i == 0) for (int k = 0; k < 256; k++) if (l.seconds[k] > 2) {
                e += l.seconds[k] * Math.abs((1 + l.x[k]) * l.base.cell(k) / truth.cell(k) - 1);
                w += l.seconds[k];
            }
            check("log: " + what[i], use == l.observations > 50 && (use || l.observations == 0) && (i != 0 || e / w < .02), said + (i == 0 ? String.format(" erro %.3f", e / w) : ""));
        }
    }

    public static void main(String[] a) throws Exception {
        filters();
        holds();
        deadSensor();
        hybridHighLoad();
        targets();
        street();
        openings();
        practice();
        spikes();
        recorded();
        converge();
        closedLoop();
        leanHole();
        guards();
        highLoadIsNeverLeaned();
        coarseTopRows();
        knee();
        stageB();
        switchUnit();
        guided();
        newAxes();
        for (String s : a) replay(new File(s));
        System.out.println(checks + " verificações, " + failures + " falhas");
        if (failures > 0) System.exit(1);
    }
}
