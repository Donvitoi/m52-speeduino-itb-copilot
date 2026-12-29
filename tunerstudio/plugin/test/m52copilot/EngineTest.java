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
                if (q.verified && !q.armed && q.hold.isEmpty()) q.arm(s.t);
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
        // Overheating (v2.4.0 defaults: pause 103 °C, release < 100 °C, critical 106 °C).
        s = sim(4);
        q = new Tuner(s);
        for (int i = 0; i < 900; i++) q.offer(s.next(.066));
        q.arm(s.t);
        s.heat = 1.2;
        int atPause = -1, seenPause = 0, seen102 = -1;
        boolean stop = false;
        for (int i = 0; i < 1800; i++) {
            Frame f = s.next(.066);
            String x = q.offer(f);
            if (f.clt >= 102 && seen102 < 0) seen102 = q.learner.observations;
            if (f.clt >= 103 && atPause < 0) {
                atPause = q.writes;
                seenPause = q.learner.observations;
            }
            stop |= x != null && x.contains("desligue o motor");
        }
        check("água a 103 °C congela a VE (default v2.4.0)", atPause >= 0 && q.writes == atPause && !q.hold.isEmpty(), q.hold);
        check("água a 103 °C também para de aprender", q.learner.observations == seenPause, q.learner.observations - seenPause);
        check("água a 106 °C manda parar", stop, q.maxClt);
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
                if (!q.armed && q.hold.isEmpty()) q.arm(f.t);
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
        check("não aprende com sonda parada", n <= 7, n);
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
        check("falha de dados segura a escrita por 1 s", q.writes == 0 && !q.armed, q.hold);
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
            q.learner.setVarianceForTest(k, 1e-6);
            q.learner.seconds[k] = 10;
            q.learner.uncensoredSeconds[k] = 10;
            q.learner.visits[k] = 5;
            double w = q.wanted(k);
            if (Math.abs(w / start - 1) > .08 + 1e-9 || w != Math.rint(w) || start > 25 && Math.abs(w - start) < 1) bad++;
        }
        check("limite de 8% em números inteiros", bad == 0, bad);
        // Noisy evidence (high sd) must neither add nor remove fuel.
        q = new Tuner(sim(1));
        for (int way : new int[] {1, -1}) {
            q.learner.x[k] = .06 * way;
            q.learner.setVarianceForTest(k, .05 * .05);
            q.learner.seconds[k] = 10;
            q.learner.uncensoredSeconds[k] = 10;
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
            // While still stuck/pinned, arm() refuses fail-closed and writes nothing; STOP is not buried by rail warnings.
            int w0 = q.writes;
            String holdNow = q.hold;
            int stopIdx = -1;
            for (int i = q.events.size() - 1; i >= 0; i--) if (q.events.get(i).level == Tuner.Level.STOP) { stopIdx = i; break; }
            boolean buried = false;
            for (int i = stopIdx + 1; i < q.events.size(); i++) if (q.events.get(i).text.contains("Buraco pobre")) buried = true;
            boolean armRefused = false;
            try {
                q.arm(s.t);
            } catch (IllegalStateException expected) {
                armRefused = true;
            }
            for (int i = 0; i < 600; i++) {
                Frame f = s.next(.066);
                f.afr = stuck;
                q.offer(f);
            }
            check("sonda travada em " + stuck + " bloqueia religação sem gravar", armRefused && !q.armed && !holdNow.isEmpty() && q.writes == w0 && stopIdx >= 0 && !buried, holdNow + " / +" + (q.writes - w0));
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

    /** In hybrid load WOT (>= 70%) never loses fuel on the street, while Part-Load ITB (50..66%) is tuned cleanly. */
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
        int wot = 0, partItb = 0, light = 0;
        for (int k = 0; k < 256; k++) if (q.current.cell(k) < q.base.cell(k)) {
            double ld = q.base.load[k / 16];
            if (ld >= 70) wot++;
            else if (ld >= 50) partItb++;
            else light++;
        }
        check("ITB: WOT (>=70%) nunca perde combustível na rua e Part-Load (50..66%) acerta", wot == 0 && (partItb > 0 || light > 10), wot + " em WOT, " + partItb + " em part-ITB, " + light + " em SD");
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
        // AVR lock: Testar X-Tau must be hidden on AVR, and available on STM32
        String avrAction = "";
        for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.startsWith("Enriquecimento")) avrAction = x.action;
        check("AVR bloqueia Testar X-Tau", avrAction.isEmpty(), avrAction);
        // Enable STM32 capability to verify X-Tau toggle and roundtrip
        s.tune.put("m52FwTarget", FirmwareCaps.TOKEN_V3_1_STM32);
        q.reloadSettings();
        String way = "";
        for (int i = 0; i < 2; i++) for (Guide.Goal x : z.build(q.knee.results()).get(5)) if (x.title.startsWith("Enriquecimento")) {
            way += x.action + " / ";
            for (Guide.Change c : x.changes) if (c.value instanceof String) s.setOption(c.name, (String) c.value); else s.setArray(c.name, (double[]) c.value);
        }
        check("STM32: testar X-Tau e voltar à tabela", way.equals("Testar X-Tau / Voltar à tabela TPS / ") && java.util.Arrays.equals(rates, s.array("taeRates")) && s.option("m52XTauEnable").equals("Disabled"), way);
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
        s.tune.put("m52FwTarget", FirmwareCaps.TOKEN_V3_1_STM32);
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

    /** R33 v2.0 deterministic invariants: Bierman UDU^T, Schur barriers, exact rebase, Huber/Tobit, FW caps, faults, StateStore, CSV. */
    private static void v2Invariants() throws Exception {
        // 1. Bierman UDU^T exact rebase similarity transform preserves P_kk scaled by r_k
        Grid g = Simulator.practiceMap();
        Learner l = new Learner(g, 14.7, false, Learner.RAIL_ODG);
        int k = 10 * 16 + 6;
        double[] w = new double[256];
        w[k] = 1.0;
        for (int i = 0; i < 5; i++) l.observe(w, 0.04, 0.0006, false, 0.6, 10 + 3 * i);
        double sdBefore = l.sd(k);
        double[][] v2 = Grid.copy(g.v);
        v2[10][6] = Math.rint(g.v[10][6] * 1.10);
        double ratio = g.cell(k) / v2[10][6];
        l.rebase(g.with(v2));
        double sdAfter = l.sd(k);
        check("v2: rebase preserva UDU^T exatamente", Math.abs(sdAfter - sdBefore * ratio) < 1e-9, String.format("%.6f vs %.6f", sdAfter, sdBefore * ratio));

        // 2. Huber hard reject |z| > 8 leaves state untouched
        double xBefore = l.x[k];
        int obsBefore = l.observations;
        l.observe(w, 1.80, 0.0005, false, 0.6, 50); // huge glitch |z| >> 8
        check("v2: Huber rejeita outlier extremo |z|>8", l.observations == obsBefore && l.x[k] == xBefore, l.observations - obsBefore);

        // 3. One-sided Tobit never drops sd below 0.05 and never marks settled() without uncensored data
        Learner lt = new Learner(g, 14.7, false, Learner.RAIL_ODG);
        for (int i = 0; i < 20; i++) lt.observe(w, 0.18, 0.0016, true, 0.6, 10 + 3 * i);
        check("v2: Tobit puxa VE para cima sem derrubar sd<0.05 nem settled()", lt.x[k] > 0.08 && lt.sd(k) >= 0.049 && !lt.settled(k, g.cell(k)),
                String.format("x=%+.3f sd=%.3f settled=%s", lt.x[k], lt.sd(k), lt.settled(k, g.cell(k))));

        // 4. Schur barrier decouples 88 kPa vs 90 kPa in Stage A
        Learner lb = new Learner(g, 14.7, false, Learner.RAIL_ODG);
        int k88 = 14 * 16 + 6, k90 = 15 * 16 + 6; // rows 88 and 92 kPa in practiceMap
        double[] w88 = new double[256];
        w88[k88] = 1.0;
        for (int i = 0; i < 8; i++) lb.observe(w88, -0.08, 0.0005, false, 0.6, 10 + 3 * i);
        check("v2: barreira de Schur protege WOT de vazamento de 88 kPa", Math.abs(lb.x[k90]) < 0.35 * Math.abs(lb.x[k88]),
                String.format("x88=%+.3f x90=%+.3f", lb.x[k88], lb.x[k90]));

        // 5. FW v3.0 allows Stage A arm(), blocks Stage B assemble(), blocks Stage B arm(), gates ADCFILTER_TPS=0, blocks X-Tau
        Simulator s30 = sim(1);
        s30.tune.put("m52FwTarget", FirmwareCaps.TOKEN_V3_0_AVR);
        s30.tune.put("ADCFILTER_TPS", 8.0);
        Tuner t30 = new Tuner(s30);
        t30.arm(1.0);
        check("v2: FW v3.0 permite armar Stage A", t30.armed, t30.caps.token);
        Guide g30 = new Guide(t30);
        List<List<Guide.Goal>> phases30 = g30.build(t30.knee.results());
        boolean stageBBlocked = phases30.get(2).stream().noneMatch(gl -> gl.action.equals("Montar Stage B"));
        boolean wantsFilterZero = phases30.get(0).stream().flatMap(gl -> gl.changes.stream()).anyMatch(c -> c.name.equals("ADCFILTER_TPS") && Double.valueOf(0.0).equals(c.value));
        check("v2: FW v3.0 bloqueia Stage B e pede ADCFILTER_TPS=0", stageBBlocked && wantsFilterZero, stageBBlocked + "/" + wantsFilterZero);
        s30.setOption("m52ItbLoadEnable", "Enabled");
        boolean armBlockedOnItb30 = false;
        try {
            t30.arm(2.0);
        } catch (IllegalStateException ex) {
            armBlockedOnItb30 = ex.getMessage().contains("v3.1");
        }
        check("v2: FW v3.0 bloqueia armar ITB/Stage B", armBlockedOnItb30, armBlockedOnItb30);
        // AVR X-Tau exit path preserved even when both=true
        s30.setOption("m52ItbLoadEnable", "Disabled");
        s30.setOption("m52XTauEnable", "Enabled");
        t30.reloadSettings();
        String exitAct = "";
        for (Guide.Goal gl : g30.build(t30.knee.results()).get(5)) if (gl.title.startsWith("Enriquecimento")) exitAct = gl.action;
        check("v2: AVR mantém saída Voltar à tabela TPS quando xtau=true && both=true", exitAct.equals("Voltar à tabela TPS"), exitAct);

        // 6. Baro atomic pair (baroFuelBins + baroFuelValues) without DENSITY_MAP
        s30.setOption("m52XTauEnable", "Disabled");
        t30.offer(steady(t30, 1, 2000, 46, 1.0));
        List<Guide.Change> baroCh = new java.util.ArrayList<>();
        for (Guide.Goal gl : g30.build(t30.knee.results()).get(0)) if (gl.title.equals("Altitude")) baroCh.addAll(gl.changes);
        boolean hasBins = baroCh.stream().anyMatch(c -> c.name.equals("baroFuelBins") && ((double[]) c.value)[0] == 70.0);
        boolean hasVals = baroCh.stream().anyMatch(c -> c.name.equals("baroFuelValues") && ((double[]) c.value)[0] == 76.0);
        check("v2: curva barométrica unificada [70..112]->[76..122] atômica no Stage A", hasBins && hasVals, baroCh.size() + " changes");

        // 7. Sensor fault bit immediate disarm (BARO_FAULT = bit 7, WBO_FAULT = flags2 bit 0)
        Simulator sf = sim(2);
        Tuner tf = new Tuner(sf);
        for (int i = 0; i < 60; i++) tf.offer(steady(tf, i, 2200, 46, 1.0));
        tf.arm(5.0);
        Frame bf = steady(tf, 61, 2200, 46, 1.0);
        bf.flags = Frame.FLAG_BARO_FAULT;
        tf.offer(bf);
        check("v2: BARO_FAULT desarma imediatamente", !tf.armed && !tf.hold.isEmpty(), tf.hold);

        // 8. StateStore roundtrip + CRC/fingerprint fail-closed
        java.nio.file.Path tmp = java.nio.file.Files.createTempFile("m52_state_", ".bin");
        try {
            ConfigFingerprint fp = ConfigFingerprint.of(sf);
            StateStore st = new StateStore(tmp);
            st.saveNow(l, fp);
            st.close();
            Learner loaded = new Learner(g.with(v2), 14.7, false, Learner.RAIL_ODG);
            boolean okLoad = StateStore.load(tmp, loaded, fp);
            check("v2: StateStore UDU^T roundtrip exato", okLoad && loaded.observations == l.observations && Math.abs(loaded.x[k] - l.x[k]) < 1e-12 && Math.abs(loaded.sd(k) - l.sd(k)) < 1e-12, okLoad);
            // Corrupt 1 byte -> must fail closed
            byte[] raw = java.nio.file.Files.readAllBytes(tmp);
            raw[raw.length - 10] ^= 0x55;
            java.nio.file.Files.write(tmp, raw);
            Learner bad = new Learner(g.with(v2), 14.7, false, Learner.RAIL_ODG);
            check("v2: StateStore rejeita corrupção CRC-32", !StateStore.load(tmp, bad, fp) && bad.observations == 0, "rejeitado");
        } finally {
            java.nio.file.Files.deleteIfExists(tmp);
        }

        // 9. Pinned lean under load disarms and rolls back prePinnedSnap in <= 8 s
        Simulator sp = sim(3);
        Tuner tp = new Tuner(sp);
        for (int i = 0; i < 60; i++) tp.offer(steady(tp, i, 2200, 76, 1.0));
        tp.arm(5.0);
        double[][] beforePin = Grid.copy(tp.current.v);
        int idx = 61;
        for (int i = 0; i < 150; i++, idx++) { // ~9.9 s at pressureRatio=76/92=0.826 >= 0.70
            Frame f = steady(tp, idx, 2200, 76, 1.25);
            f.afr = 16.5;
            tp.offer(f);
        }
        check("v2: sonda presa em carga desarma e reverte em <=8s", !tp.armed && tp.current.same(beforePin), tp.hold);

        // 10. H3: live reqFuel edit inside same project resets Learner & disarms
        Simulator sCfg = sim(41);
        sCfg.tune.put("reqFuel", 6.7);
        Tuner tCfg = new Tuner(sCfg);
        for (int i = 0; i < 400; i++) tCfg.offer(sCfg.next(.066));
        tCfg.arm(sCfg.t);
        int cfgObsBefore = tCfg.learner.observations;
        sCfg.tune.put("reqFuel", 7.5);
        for (int i = 0; i < 30; i++) tCfg.offer(sCfg.next(.066));
        check("v2: troca de reqFuel ao vivo desarma e reinicia Learner", !tCfg.armed && cfgObsBefore > 0 && tCfg.learner.observations < cfgObsBefore, cfgObsBefore + " -> " + tCfg.learner.observations);

        // 11. H5: CSV packed status1/status2 bitmasks + quoted header
        File tmpCsv = File.createTempFile("m52_csv_h5_", ".csv");
        File tmpMsq = new File("dist/M52_StageA_ReadyToRun.msq");
        if (!tmpMsq.isFile()) tmpMsq = new File("../../dist/M52_StageA_ReadyToRun.msq");
        try {
            String csvBody = "\"Time\",\"RPM\",\"MAP\",\"Baro Pressure\",\"TPS\",\"FuelLoad\",\"AFR\",\"AFR Target\",\"Gego\",\"VE1\",\"PW\",\"Accel Enrich\",\"Gwarm\",\"CLT\",\"IAT\",\"Battery V\",\"Duty Cycle\",\"Advance _Current\",\"VVT1 Duty\",\"SecL\",\"Sync Loss #\",\"Engine\",\"status1\",\"status2\"\n"
                    + "0.000,2000,46,92,10,46,14.7,14.7,100,82,3.5,100,100,85,32,14.1,20,24,0,0,0,1,0,128\n"
                    + "0.066,2000,46,92,10,46,14.7,14.7,100,82,3.5,100,100,85,32,14.1,20,24,0,0,0,1,16,132\n"
                    + "0.132,2000,46,92,10,46,14.7,14.7,100,82,3.5,100,100,85,32,14.1,20,24,0,0,0,1,0,0\n";
            java.nio.file.Files.write(tmpCsv.toPath(), csvBody.getBytes(java.nio.charset.StandardCharsets.ISO_8859_1));
            LogFile lfCsv = new LogFile(tmpCsv, tmpMsq);
            Frame f0 = lfCsv.frames.get(0), f1 = lfCsv.frames.get(1), f2 = lfCsv.frames.get(2);
            check("v2: CSV status1/status2 bitmasks (0x10/0x80/0x04) e header com aspas",
                    f0.sync && !f0.dfco && !f0.hard
                            && f1.sync && f1.dfco && f1.hard
                            && !f2.sync && !f2.dfco && !f2.hard,
                    "frames=" + lfCsv.frames.size());
        } finally {
            tmpCsv.delete();
        }

        // 12. v2.1: Automatic async session log (StateStore.appendLog + Tuner.logSink)
        java.nio.file.Path logDir = java.nio.file.Files.createTempDirectory("m52_log_test_");
        try {
            java.nio.file.Path stateFile = logDir.resolve("state_test.bin");
            StateStore stLog = new StateStore(stateFile);
            Simulator sLog = sim(7);
            Tuner tLog = new Tuner(sLog);
            tLog.logSink = stLog::appendLog;
            for (int i = 0; i < 400; i++) tLog.offer(sLog.next(.066));
            tLog.arm(sLog.t);
            for (int i = 0; i < 600; i++) tLog.offer(sLog.next(.066));
            stLog.flushLogsNow();
            stLog.close();
            java.nio.file.Path logOut = stLog.logFile();
            String logTxt = java.nio.file.Files.isRegularFile(logOut)
                    ? new String(java.nio.file.Files.readAllBytes(logOut), java.nio.charset.StandardCharsets.UTF_8)
                    : "";
            check("v2.1: copilot_session.log gravado assincronamente com [INFO] e [WRITE]",
                    logTxt.contains("[INFO]") && logTxt.contains("[WRITE]") && logTxt.contains("cells="),
                    "len=" + logTxt.length());
        } finally {
            try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(logDir)) {
                walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> {
                    try { java.nio.file.Files.deleteIfExists(p); } catch (Exception ignored) { }
                });
            }
        }

        // 13. v2.1/v2.4.0: Coach explicit pause/disarm banners AND never mask safety holds behind orientation
        Session.View vHot = new Session.View();
        vHot.kind = Session.Kind.LIVE;
        vHot.connected = true;
        vHot.frame = steady(tf, 10, 2000, 46, 1.0);
        vHot.frame.clt = 104;
        Coach cHot = Coach.of(vHot, 3);
        vHot.frame.clt = 106;
        Coach cCrit = Coach.of(vHot, 3);
        vHot.frame.clt = 88;
        vHot.verified = true;
        vHot.proven = false;
        vHot.proveHave = 4;
        vHot.proveNeed = 10;
        vHot.hold = "Conferindo a tabela: varie um pouco o giro";
        Coach cProv = Coach.of(vHot, 3);
        // P1 regression: verified && !proven MUST NOT mask overheat hysteresis or sensor/O2 faults!
        vHot.settings = new Settings(98, 102, 75, true, 1);
        vHot.frame.clt = 96;
        vHot.thermalPaused = true;
        vHot.hold = "Água a 96 °C: aprendizado em pausa (libera < 95 °C)";
        Coach cHyst = Coach.of(vHot, 3);
        vHot.thermalPaused = false;
        vHot.settings = new Settings();
        vHot.frame.clt = 88;
        vHot.hold = "Falha de sensor na ECU";
        Coach cSens = Coach.of(vHot, 3);
        vHot.hold = "Sonda presa no limite pobre";
        Coach cPin = Coach.of(vHot, 3);
        check("v2.1/v2.4.0: Coach exibe banners claros (103/106/histerese) e nunca mascara falhas durante conferência",
                cHot.head.contains("PAUSADO") && cHot.head.contains("104")
                        && cCrit.head.contains("crítica") && cCrit.head.contains("106")
                        && cProv.head.contains("4/10")
                        && cHyst.head.contains("96 °C") && !cHyst.head.contains("Conferindo")
                        && cSens.head.contains("DESARMADO") && !cSens.head.contains("Conferindo")
                        && cPin.head.contains("DESARMADO") && cPin.head.contains("1,10") && cPin.sub.contains("8,6–17,3"),
                cHot.head + " | " + cCrit.head + " | " + cProv.head + " | " + cHyst.head + " | " + cSens.head + " | " + cPin.head);

        // 14. v2.2: Region focus filters Guide.next() and Tuner.write() while keeping Learner active and high-load lean protection ON
        Simulator sReg = sim(19);
        Tuner tReg = new Tuner(sReg);
        Guide gReg = new Guide(tReg);
        int rfIdx = 0;
        for (; rfIdx < 60; rfIdx++) tReg.offer(steady(tReg, rfIdx, 2000, 46, (rfIdx % 2 == 0) ? 0.99 : 1.01));
        tReg.arm(rfIdx * .066);
        tReg.setRegionFocus(rfIdx * .066, 1); // Cruzeiro only
        // Offer lean idle (700 RPM, 30 kPa), lean cruise (2700 RPM, 46 kPa), and lean WOT (4500 RPM, 92 kPa) on exact bins
        for (int i = 0; i < 40; i++, rfIdx++) {
            Frame idl = steady(tReg, rfIdx, 700, 30, (i % 2 == 0) ? 1.055 : 1.070);
            idl.tps = 0.5;
            tReg.offer(idl);
        }
        int nextAtIdle = gReg.next();
        boolean nextIsCruise = nextAtIdle >= 0 && gReg.region(nextAtIdle) == 1;
        for (int i = 0; i < 40; i++, rfIdx++) tReg.offer(steady(tReg, rfIdx, 2700, 46, (i % 2 == 0) ? 1.055 : 1.070));
        for (int i = 0; i < 40; i++, rfIdx++) {
            Frame wot = steady(tReg, rfIdx, 4500, 92, (i % 2 == 0) ? 1.065 : 1.080);
            wot.tps = 90;
            tReg.offer(wot);
        }
        int kIdle = tReg.base.nearest(700, 30);
        int kCruise = tReg.base.nearest(2700, 46);
        int kWot = tReg.base.nearest(4500, 92);
        boolean idleUntouched = tReg.current.cell(kIdle) == tReg.base.cell(kIdle);
        boolean cruiseRaised = tReg.current.cell(kCruise) > tReg.base.cell(kCruise);
        boolean wotProtected = tReg.current.cell(kWot) > tReg.base.cell(kWot);
        // Switching back to Todas (Auto) must immediately apply the already-learned idle correction!
        tReg.setRegionFocus(rfIdx * .066, -1);
        for (int i = 0; i < 35; i++, rfIdx++) {
            Frame idl = steady(tReg, rfIdx, 700, 30, (i % 2 == 0) ? 1.055 : 1.070);
            idl.tps = 0.5;
            tReg.offer(idl);
        }
        boolean idleAppliedAfterAuto = tReg.current.cell(kIdle) > tReg.base.cell(kIdle);
        check("v2.2: Faixa-alvo Cruzeiro foca guia/RAM, poupa lenta, protege WOT pobre e preserva aprendizado",
                nextIsCruise && idleUntouched && cruiseRaised && wotProtected && idleAppliedAfterAuto,
                "nextReg=" + (nextAtIdle >= 0 ? gReg.region(nextAtIdle) : -1)
                        + " idle=" + idleUntouched + "->" + idleAppliedAfterAuto
                        + " cruise=" + cruiseRaised + " wot=" + wotProtected);

        // 15. v2.2: Manual stage Coach cards (Stage B FW lock, high-load street guard, closed loop)
        Session.View vMan = new Session.View();
        vMan.kind = Session.Kind.LIVE;
        vMan.connected = true;
        vMan.verified = true;
        vMan.proven = true;
        vMan.armed = true;
        vMan.caps = FirmwareCaps.V3_0_AVR;
        vMan.frame = steady(tf, 20, 2200, 46, 1.0);
        vMan.rpm = tf.base.rpm;
        vMan.load = tf.base.load;
        vMan.region = new int[tf.base.size()];
        vMan.settled = new boolean[tf.base.size()];
        vMan.seconds = new double[tf.base.size()];
        vMan.sd = new double[tf.base.size()];
        Coach cStgB = Coach.of(vMan, 2);
        vMan.regionFocus = 3;
        vMan.track = false;
        Coach cHiStreet = Coach.of(vMan, 3);
        Coach cClosed = Coach.of(vMan, 4);
        check("v2.2: Coach manual mostra bloqueio Stage B (FW v3.0), proteção Carga alta rua e Malha fechada",
                cStgB.head.contains("bloqueado") && cStgB.head.contains("M52v3.0")
                        && cHiStreet.head.contains("Carga alta") && cHiStreet.sub.contains("Modo pista")
                        && cClosed.head.contains("malha fechada"),
                cStgB.head + " | " + cHiStreet.head + " | " + cClosed.head);
    }

    private static void v24Tests() throws Exception {
        // 1. Settings clamping & defaults
        Settings def = new Settings();
        check("v2.4 Settings defaults (103/106/100/75/autoRearm/15fps)",
                def.pauseTemp == 103 && def.criticalTemp == 106 && def.releaseTemp() == 100
                        && def.minClt == 75 && def.autoRearmGap && def.fluency == 1 && def.targetFps() == 15,
                def.summary());
        Settings clampedLo = new Settings(90, 95, 40, false, -3);
        Settings clampedHi = new Settings(104, 120, 99, true, 9);
        check("v2.4 Settings clamping (pause 98..104, crit pause+2..106, release pause-3)",
                clampedLo.pauseTemp == 98 && clampedLo.criticalTemp == 100 && clampedLo.releaseTemp() == 95
                        && clampedLo.minClt == 60 && clampedLo.fluency == 0 && clampedLo.targetFps() == 8
                        && clampedHi.pauseTemp == 104 && clampedHi.criticalTemp == 106 && clampedHi.releaseTemp() == 101
                        && clampedHi.minClt == 85 && clampedHi.fluency == 2 && clampedHi.targetFps() == 30,
                clampedLo.summary() + " | " + clampedHi.summary());

        // 2. Burn queue/reject while driving, idle 2s execution, burnPending confirmation, never auto-burn
        Simulator s = sim(21);
        Tuner q = new Tuner(s);
        double t = 0;
        for (int i = 0; i < 30; i++) {
            t = i * 0.1;
            Frame f = steady(q, i, 2200, 46, 1.0);
            f.t = t; f.tps = 15; f.volt = 13.8; f.burnPendingKnown = true; f.burnPending = false;
            q.offer(f);
        }
        check("v2.4 nunca faz Burn automático", s.burns == 0, s.burns);
        q.requestBurn(t);
        check("v2.4 Burn andando entra na fila sem executar", q.burnState == Tuner.BurnState.QUEUED && s.burns == 0, q.burnState + "/" + s.burns);
        // Cancel queued burn
        q.cancelBurn(t + 0.1, "cancelado");
        check("v2.4 cancelamento de fila de Burn", q.burnState == Tuner.BurnState.IDLE && s.burns == 0, q.burnState);
        // Expire queued burn after 10 min (600 s)
        q.requestBurn(t + 0.2);
        Frame fExp = steady(q, 99, 2200, 46, 1.0);
        fExp.t = t + 601.0; fExp.tps = 15; fExp.volt = 13.8; fExp.secl = (int) Math.floor(fExp.t) % 256;
        q.offer(fExp);
        check("v2.4 fila de Burn expira em 10 min", q.burnState == Tuner.BurnState.IDLE && s.burns == 0, q.burnState);

        // Queue while driving, drop to low voltage (<10.8V), then idle >= 2s with >=10.8V -> burns & confirms via burnPending
        q = new Tuner(sim(22));
        Simulator sb = (Simulator) q.ecu;
        sb.publishBurnPending = true;
        int idx = 0;
        for (; idx < 25; idx++) {
            Frame f = steady(q, idx, 2200, 46, 1.0);
            f.t = idx * 0.1; f.tps = 15; f.volt = 13.8; f.burnPendingKnown = true; f.burnPending = false;
            q.offer(f);
        }
        // Edit 1 cell so acceptAfterBurn rebase is observable
        double[][] edited = Grid.copy(q.current.v);
        edited[5][5] += 2;
        q.ecu.setTable("veTable", edited);
        q.current = q.read();
        q.requestBurn(idx * 0.1);
        // Low voltage at idle must NOT fire burn
        for (int k = 0; k < 30; k++, idx++) {
            Frame f = steady(q, idx, 900, 36, 1.0);
            f.t = idx * 0.1; f.tps = 0.5; f.volt = 10.4; f.burnPendingKnown = true; f.burnPending = false;
            q.offer(f);
        }
        boolean blockedLowV = sb.burns == 0 && q.burnState == Tuner.BurnState.QUEUED;
        // Now good voltage idle < 2s must NOT fire yet, >= 2s MUST fire!
        for (int k = 0; k < 15; k++, idx++) {
            Frame f = steady(q, idx, 900, 36, 1.0);
            f.t = idx * 0.1; f.tps = 0.5; f.volt = 12.6; f.burnPendingKnown = true; f.burnPending = false;
            q.offer(f);
        }
        boolean blockedShortIdle = sb.burns == 0 && q.burnState == Tuner.BurnState.QUEUED;
        for (int k = 0; k < 10; k++, idx++) {
            Frame f = steady(q, idx, 900, 36, 1.0);
            f.t = idx * 0.1; f.tps = 0.5; f.volt = 12.6; f.burnPendingKnown = true; f.burnPending = false;
            q.offer(f);
        }
        boolean firedAt2s = sb.burns == 1 && q.burnState == Tuner.BurnState.SENT;
        // Toggle burnPending 1 -> 0 -> confirmed "Gravado" + base accepted
        Frame fp1 = steady(q, idx++, 900, 36, 1.0);
        fp1.t = idx * 0.1; fp1.tps = 0.5; fp1.volt = 12.6; fp1.burnPendingKnown = true; fp1.burnPending = true;
        q.offer(fp1);
        Frame fp0 = steady(q, idx++, 900, 36, 1.0);
        fp0.t = idx * 0.1; fp0.tps = 0.5; fp0.volt = 12.6; fp0.burnPendingKnown = true; fp0.burnPending = false;
        q.offer(fp0);
        check("v2.4 Burn bloqueia <10.8V e <2s lenta; executa >=2s; confirma burnPending -> Gravado",
                blockedLowV && blockedShortIdle && firedAt2s && q.burnState == Tuner.BurnState.CONFIRMED
                        && "Gravado".equals(q.burnMessage) && q.base.same(q.current.v),
                "lowV=" + blockedLowV + " short=" + blockedShortIdle + " fired=" + firedAt2s + " state=" + q.burnState + " msg=" + q.burnMessage);

        // Fallback when burnPending channel is unavailable -> UNCONFIRMED without rebasing base
        Simulator sNoBp = sim(23);
        sNoBp.publishBurnPending = false;
        Tuner qNoBp = new Tuner(sNoBp);
        for (int k = 0; k < 30; k++) {
            Frame f = steady(qNoBp, k, 900, 36, 1.0);
            f.t = k * 0.1; f.tps = 0.5; f.volt = 12.8; f.burnPendingKnown = false;
            qNoBp.offer(f);
        }
        double[][] editedNoBp = Grid.copy(qNoBp.current.v);
        editedNoBp[5][5] += 3;
        sNoBp.setTable("veTable", editedNoBp);
        qNoBp.current = qNoBp.read();
        qNoBp.requestBurn(3.0);
        check("v2.4 Burn sem canal burnPending -> UNCONFIRMED sem rebase da base",
                sNoBp.burns == 1 && qNoBp.burnState == Tuner.BurnState.UNCONFIRMED
                        && "Burn não confirmado, repita.".equals(qNoBp.burnMessage)
                        && !qNoBp.base.same(qNoBp.current.v),
                qNoBp.burnState + " / " + qNoBp.burnMessage);

        // 3. Gap > 1.5s WITHOUT reboot: auto re-arms after re-verify + logs [DROP]/[RECONNECT]
        Simulator sGap = sim(24);
        Tuner qGap = new Tuner(sGap);
        java.util.ArrayList<String> connLog = new java.util.ArrayList<>();
        qGap.logSink = connLog::add;
        int gi = 0;
        for (; gi < 20; gi++) {
            Frame f = steady(qGap, gi, 2200, 46, 1.0);
            f.t = gi * 0.1; f.secl = 10 + Math.floor(f.t); f.volt = 13.7;
            qGap.offer(f);
        }
        qGap.arm(qGap.last.t);
        Frame fDrop = steady(qGap, gi++, 2200, 46, 1.0);
        fDrop.t = 4.5; fDrop.secl = 14; fDrop.volt = 13.7;
        qGap.offer(fDrop);
        boolean disarmedAtGap = !qGap.armed && qGap.rearmAfterGapPending;
        for (int k = 0; k < 30; k++, gi++) {
            Frame f = steady(qGap, gi, 2200, 46, 1.0);
            f.t = 4.6 + k * 0.1; f.secl = 14 + Math.floor(k * 0.1); f.volt = 13.7;
            qGap.offer(f);
        }
        boolean hasDrop = connLog.stream().anyMatch(l -> l.contains("[DROP]") && l.contains("wall=") && l.contains("gap=") && l.contains("secL=") && l.contains("reboot=false") && l.contains("rpm=") && l.contains("V=") && l.contains("sinceWrite="));
        boolean hasReconn = connLog.stream().anyMatch(l -> l.contains("[RECONNECT]") && l.contains("reboot=false") && l.contains("secL=11->14"));
        check("v2.4 gap >1.5s sem reboot: auto re-arm e log [DROP]/[RECONNECT] completo",
                disarmedAtGap && qGap.armed && hasDrop && hasReconn,
                "disarmed=" + disarmedAtGap + " rearmed=" + qGap.armed + " drop=" + hasDrop + " reconn=" + hasReconn);

        // 4. Reboot NEVER auto re-arms even with autoRearmGap=true
        connLog.clear();
        Frame fReb = steady(qGap, gi++, 2200, 46, 1.0);
        fReb.t = 8.0; fReb.secl = 0; fReb.volt = 13.5;
        qGap.offer(fReb);
        boolean blockedAfterReb = !qGap.armed && !qGap.rearmAfterGapPending && qGap.reboots == 1;
        for (int k = 0; k < 30; k++, gi++) {
            Frame f = steady(qGap, gi, 2200, 46, 1.0);
            f.t = 8.1 + k * 0.1; f.secl = Math.floor(k * 0.1); f.volt = 13.6;
            qGap.offer(f);
        }
        boolean hasRebLog = connLog.stream().anyMatch(l -> l.contains("[RECONNECT]") && l.contains("reboot=true"));
        check("v2.4 reboot NUNCA auto re-arma e loga reboot=true",
                blockedAfterReb && !qGap.armed && hasRebLog,
                "blocked=" + blockedAfterReb + " armed=" + qGap.armed + " log=" + hasRebLog);

        // 5. Configurable thermal thresholds (pauseTemp=98 -> learns at 97, pauses at 98, stays paused at 95, releases at 94)
        Tuner qTh = new Tuner(sim(25));
        qTh.applySettings(new Settings(98, 102, 70, true, 1));
        int o97 = 0;
        for (int k = 0; k < 25; k++) {
            Frame f = steady(qTh, k, 2200, 46, 1.0);
            f.t = k * 0.1; f.clt = 97;
            qTh.offer(f);
        }
        o97 = qTh.learner.observations;
        Frame f98 = steady(qTh, 25, 2200, 46, 1.0); f98.t = 2.5; f98.clt = 98; qTh.offer(f98);
        boolean paused98 = qTh.thermalPaused && qTh.hold.contains("98");
        Frame f95 = steady(qTh, 26, 2200, 46, 1.0); f95.t = 2.6; f95.clt = 95; qTh.offer(f95);
        boolean stayed95 = qTh.thermalPaused;
        Frame f94 = steady(qTh, 27, 2200, 46, 1.0); f94.t = 2.7; f94.clt = 94; qTh.offer(f94);
        boolean released94 = !qTh.thermalPaused;
        check("v2.4 temperatura configurável (pausa 98, segura 95, libera <95)",
                o97 > 0 && paused98 && stayed95 && released94,
                "o97=" + o97 + " p98=" + paused98 + " s95=" + stayed95 + " r94=" + released94);

        // 6. StateStore VE backup atomic save/load/diff + CRC rejection
        java.nio.file.Path tmpDir = java.nio.file.Files.createTempDirectory("m52_ve_bak_");
        try {
            ConfigFingerprint fp = ConfigFingerprint.of(qTh.ecu);
            java.nio.file.Path vePath = tmpDir.resolve("ve_good_" + fp.shortId() + ".bin");
            java.nio.file.Path stPath = tmpDir.resolve("state_" + fp.shortId() + ".bin");
            StateStore ss = new StateStore(stPath);
            double[][] modified = Grid.copy(qTh.current.v);
            modified[3][4] += 5;
            modified[6][7] -= 3;
            Grid good = qTh.current.with(modified);
            ss.saveVeNow(good, fp, 1_767_000_000_000L);
            ss.close();
            StateStore.VeBackup loadedB = StateStore.loadVeBackup(vePath, fp);
            Grid loaded = loadedB == null ? null : loadedB.grid;
            int diff = StateStore.diffCells(loaded, qTh.current);
            // Corrupt last byte -> must reject via CRC
            byte[] raw = java.nio.file.Files.readAllBytes(vePath);
            raw[raw.length - 1] ^= 0x55;
            java.nio.file.Files.write(vePath, raw);
            Grid bad = StateStore.loadVe(vePath, fp);
            check("v2.4 backup atômico VE (save/load/savedAtMs/diff=2/CRC rejeita)",
                    loaded != null && loadedB.savedAtMs == 1_767_000_000_000L && diff == 2 && bad == null,
                    "diff=" + diff + " ts=" + (loadedB == null ? 0 : loadedB.savedAtMs) + " corrupt=" + (bad != null));
        } finally {
            try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(tmpDir)) {
                walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> p.toFile().delete());
            }
        }

        // 7. Review Fix #1: Reboot kills QUEUED Burn (never fires after idle) and turns SENT into UNCONFIRMED (no acceptAfterBurn / no lastGoodVe overwrite)
        Simulator sRq = sim(28);
        Tuner qRq = new Tuner(sRq);
        int ri = 0;
        for (; ri < 30; ri++) {
            Frame f = steady(qRq, ri, 2200, 46, 1.0);
            f.t = ri * 0.1; f.secl = 20 + Math.floor(f.t); f.tps = 15; f.volt = 13.8; f.burnPendingKnown = true;
            qRq.offer(f);
        }
        Grid goodVeSaved = qRq.current.with(Grid.copy(qRq.current.v));
        qRq.lastGoodVe = goodVeSaved;
        qRq.requestBurn(ri * 0.1);
        Frame fRebQ = steady(qRq, ri++, 2200, 46, 1.0);
        fRebQ.t = 3.0; fRebQ.secl = 0; fRebQ.tps = 0.5; fRebQ.volt = 13.6;
        qRq.offer(fRebQ);
        boolean queuedKilled = qRq.burnState == Tuner.BurnState.IDLE && qRq.burnMessage.contains("reiniciou");
        for (int k = 0; k < 35; k++, ri++) {
            Frame f = steady(qRq, ri, 900, 36, 1.0);
            f.t = 3.1 + k * 0.1; f.secl = Math.floor(k * 0.1); f.tps = 0.5; f.volt = 13.6; f.burnPendingKnown = true;
            qRq.offer(f);
        }
        check("v2.4.0 fix #1a: reboot mata Burn QUEUED e não dispara após 2 s de lenta",
                queuedKilled && sRq.burns == 0 && qRq.burnState == Tuner.BurnState.IDLE,
                "killed=" + queuedKilled + " burns=" + sRq.burns + " state=" + qRq.burnState);

        Simulator sRs = sim(29);
        sRs.publishBurnPending = true;
        Tuner qRs = new Tuner(sRs);
        int si = 0;
        for (; si < 30; si++) {
            Frame f = steady(qRs, si, 900, 36, 1.0);
            f.t = si * 0.1; f.secl = 30 + Math.floor(f.t); f.tps = 0.5; f.volt = 13.6; f.burnPendingKnown = true;
            qRs.offer(f);
        }
        double[][] editedS = Grid.copy(qRs.current.v);
        editedS[4][4] += 3;
        qRs.ecu.setTable("veTable", editedS);
        qRs.current = qRs.read();
        Grid preSentGood = qRs.base;
        qRs.lastGoodVe = preSentGood;
        qRs.requestBurn(si * 0.1);
        boolean wasSent = qRs.burnState == Tuner.BurnState.SENT && sRs.burns == 1;
        Frame fRebS = steady(qRs, si++, 900, 36, 1.0);
        fRebS.t = 3.5; fRebS.secl = 0; fRebS.tps = 0.5; fRebS.volt = 13.6; fRebS.burnPendingKnown = true; fRebS.burnPending = false;
        qRs.offer(fRebS);
        boolean sentKilled = qRs.burnState == Tuner.BurnState.UNCONFIRMED
                && qRs.lastGoodVe == preSentGood
                && !qRs.base.same(qRs.current.v);
        check("v2.4.0 fix #1b: reboot em Burn SENT -> UNCONFIRMED sem rebase nem overwrite de lastGoodVe",
                wasSent && sentKilled,
                "wasSent=" + wasSent + " state=" + qRs.burnState + " baseUnchanged=" + !qRs.base.same(qRs.current.v));

        // 8. Review Fix #2: restore offer tracks delayed TunerStudio cache reload + !verified guard + lastGoodVe protection
        Simulator sRc = sim(30);
        Tuner qRc = new Tuner(sRc);
        double[][] preRebV = Grid.copy(qRc.current.v);
        double[][] newVe = Grid.copy(preRebV);
        newVe[5][5] += 4;
        newVe[6][6] -= 3;
        sRc.setTable("veTable", newVe);
        qRc.current = qRc.read();
        qRc.lastGoodVe = qRc.current;
        Grid goodSnap = qRc.lastGoodVe;
        for (int k = 0; k < 15; k++) {
            Frame f = steady(qRc, k, 2200, 46, 1.0);
            f.t = k * 0.1; f.secl = 10 + Math.floor(f.t);
            qRc.offer(f);
        }
        // Reboot while TunerStudio cache STILL shows the new VE
        Frame fRebC = steady(qRc, 15, 2200, 46, 1.0);
        fRebC.t = 1.6; fRebC.secl = 0;
        qRc.offer(fRebC);
        boolean initiallyZero = qRc.restoreDiffCount == 0 && qRc.restoreWatchAfterReboot;
        // Try restoreSavedVe while cache == backup AND !verified -> MUST throw "não confere"
        boolean threwUnverified = false;
        try {
            qRc.restoreSavedVe(1.7);
        } catch (IllegalStateException ex) {
            threwUnverified = ex.getMessage().contains("não confere");
        }
        // 3 s later, TunerStudio cache finally shows the old pre-burn VE
        sRc.setTable("veTable", preRebV);
        qRc.refresh(4.6);
        boolean appearedLater = qRc.restoreDiffCount == 2;
        // accept() while restore offer pending MUST NOT overwrite lastGoodVe
        qRc.accept(4.7);
        boolean protectedGood = qRc.lastGoodVe == goodSnap;
        check("v2.4.0 fix #2: oferta acompanha cache tardio, bloqueia !verified e protege lastGoodVe",
                initiallyZero && threwUnverified && appearedLater && protectedGood,
                "init0=" + initiallyZero + " unv=" + threwUnverified + " later=" + appearedLater + " prot=" + protectedGood);

        // 9. Review Fix #3: disk backup restore blocked above idle/TPS>=2%, allowed at idle
        Simulator sDk = sim(31);
        Tuner qDk = new Tuner(sDk);
        double[][] dkArr = Grid.copy(qDk.current.v);
        dkArr[3][3] += 5;
        qDk.offerSavedVe(qDk.current.with(dkArr), 1_767_000_000_000L, true);
        Frame fFast = steady(qDk, 0, 2200, 46, 1.0); fFast.t = 1.0; fFast.tps = 10; qDk.last = fFast;
        boolean blockedDriving = false;
        try {
            qDk.restoreSavedVe(1.0);
        } catch (IllegalStateException ex) {
            blockedDriving = ex.getMessage().contains("sessão anterior");
        }
        Frame fIdle = steady(qDk, 1, 900, 36, 1.0); fIdle.t = 1.2; fIdle.tps = 0.5; qDk.last = fIdle;
        qDk.restoreSavedVe(1.2);
        check("v2.4.0 fix #3: backup em disco bloqueia andando e restaura em lenta",
                blockedDriving && qDk.restoreDiffCount == 0 && qDk.current.v[3][3] == dkArr[3][3],
                "blocked=" + blockedDriving + " diff=" + qDk.restoreDiffCount);

        // 10. Review Fix #4: undo() updates lastGoodVe, clears restore offer and invokes onGoodVeSaved
        Simulator sUn = sim(32);
        Tuner qUn = new Tuner(sUn);
        int[] savedCount = {0};
        qUn.onGoodVeSaved = () -> savedCount[0]++;
        Grid origBase = qUn.base;
        double[][] modUn = Grid.copy(origBase.v);
        modUn[4][6] += 4;
        sUn.setTable("veTable", modUn);
        qUn.current = qUn.read();
        qUn.lastGoodVe = qUn.current;
        qUn.restoreDiffCount = 1;
        qUn.restoreWatchAfterReboot = true;
        qUn.undo(2.0);
        check("v2.4.0 fix #4: undo() atualiza lastGoodVe, limpa oferta e persiste",
                qUn.lastGoodVe.same(origBase.v) && qUn.restoreDiffCount == 0 && !qUn.restoreWatchAfterReboot && savedCount[0] == 1,
                "same=" + qUn.lastGoodVe.same(origBase.v) + " diff=" + qUn.restoreDiffCount + " saved=" + savedCount[0]);

        // 11. Review Fix #5: WARN at 100 °C independent of pauseTemp=103 (fires once, resets < 97 °C)
        Simulator sW = sim(33);
        Tuner qW = new Tuner(sW);
        qW.applySettings(new Settings(103, 106, 75, true, 1));
        int warnBefore = qW.events.size();
        Frame f99 = steady(qW, 0, 2200, 46, 1.0); f99.t = 0.1; f99.clt = 99; qW.offer(f99);
        Frame f100 = steady(qW, 1, 2200, 46, 1.0); f100.t = 0.2; f100.clt = 100; qW.offer(f100);
        Frame f101 = steady(qW, 2, 2200, 46, 1.0); f101.t = 0.3; f101.clt = 101; qW.offer(f101);
        long w100Count = qW.events.subList(warnBefore, qW.events.size()).stream()
                .filter(e -> e.level == Tuner.Level.WARN && e.text.contains("100")).count();
        boolean notPausedAt101 = !qW.thermalPaused;
        Frame f96 = steady(qW, 3, 2200, 46, 1.0); f96.t = 0.4; f96.clt = 96; qW.offer(f96);
        Frame f100b = steady(qW, 4, 2200, 46, 1.0); f100b.t = 25.0; f100b.secl = 25; f100b.clt = 100; qW.offer(f100b);
        long w100AfterReset = qW.events.subList(warnBefore, qW.events.size()).stream()
                .filter(e -> e.level == Tuner.Level.WARN && e.text.contains("≥ 100")).count();
        check("v2.4.0 fix #5: WARN a 100 °C independente de pauseTemp=103 (sem spam, histerese <97 °C)",
                w100Count == 1 && notPausedAt101 && w100AfterReset == 2,
                "w100=" + w100Count + " notPaused101=" + notPausedAt101 + " afterReset=" + w100AfterReset);

        // 12. Red-Team H1 + firmware no-flag UX:
        // (a) Healthy 3s window with no burnPending pulse (<= 15 bytes at idle or missed pulse) -> INFO + canAcceptNewBase (NO auto-rebase!)
        // (b) Unhealthy window (volt < 10.8V) -> WARN "Burn não confirmado, repita." + canAcceptNewBase=false
        // (c) Gap > 1.5s while SENT -> WARN "Burn não confirmado, repita." + canAcceptNewBase=false
        // (d) replay blocks Burn
        Simulator sH1 = sim(34);
        sH1.publishBurnPending = true;
        Tuner qH1 = new Tuner(sH1);
        int h1i = 0;
        for (; h1i < 30; h1i++) {
            Frame f = steady(qH1, h1i, 900, 36, 1.0);
            f.t = h1i * 0.1; f.secl = 10 + Math.floor(f.t); f.tps = 0.5; f.volt = 12.8; f.burnPendingKnown = true; f.burnPending = false;
            qH1.offer(f);
        }
        double[][] edH1 = Grid.copy(qH1.current.v);
        edH1[5][6] += 4;
        sH1.setTable("veTable", edH1);
        qH1.current = qH1.read();
        Grid baseH1 = qH1.base;
        Grid goodH1 = qH1.current.with(Grid.copy(baseH1.v));
        qH1.lastGoodVe = goodH1;
        int ev0 = qH1.events.size();
        qH1.requestBurn(h1i * 0.1);
        // Never assert burnPending=true for 3.5 s (healthy window: <= 15 bytes at idle / missed pulse)
        for (int k = 0; k < 35; k++, h1i++) {
            Frame f = steady(qH1, h1i, 900, 36, 1.0);
            f.t = h1i * 0.1; f.secl = 10 + Math.floor(f.t); f.tps = 0.5; f.volt = 12.8; f.burnPendingKnown = true; f.burnPending = false;
            qH1.offer(f);
        }
        boolean infoNoFlag = qH1.burnState == Tuner.BurnState.UNCONFIRMED
                && qH1.canAcceptNewBase
                && Tuner.BURN_NO_FLAG_MSG.equals(qH1.burnMessage)
                && qH1.base == baseH1 && qH1.lastGoodVe == goodH1
                && qH1.events.subList(ev0, qH1.events.size()).stream().anyMatch(e -> e.level == Tuner.Level.INFO && e.text.equals(Tuner.BURN_NO_FLAG_MSG));
        // canAcceptNewBase clears on new requestBurn, gap > 1.5s, reboot, and undo()
        qH1.requestBurn(h1i * 0.1);
        boolean clearedOnNewBurn = !qH1.canAcceptNewBase && qH1.burnState == Tuner.BurnState.SENT;
        // Gap > 1.5s while SENT -> WARN "Burn não confirmado, repita." without rebase or button
        Frame fGapH1 = steady(qH1, h1i, 900, 36, 1.0);
        fGapH1.t = h1i * 0.1 + 2.0; fGapH1.secl = 10 + Math.floor(fGapH1.t); fGapH1.tps = 0.5; fGapH1.volt = 12.8; fGapH1.burnPendingKnown = true; fGapH1.burnPending = false;
        qH1.offer(fGapH1);
        boolean h1GapOk = qH1.burnState == Tuner.BurnState.UNCONFIRMED && !qH1.canAcceptNewBase && "Burn não confirmado, repita.".equals(qH1.burnMessage) && qH1.base == baseH1;
        // Low voltage during 3s window -> WARN "Burn não confirmado, repita." without button
        for (int k = 0; k < 25; k++, h1i++) {
            Frame f = steady(qH1, h1i, 900, 36, 1.0);
            f.t = fGapH1.t + (k + 1) * 0.1; f.secl = 10 + Math.floor(f.t); f.tps = 0.5; f.volt = 12.8; f.burnPendingKnown = true; f.burnPending = false;
            qH1.offer(f);
        }
        double tLv0 = qH1.last.t;
        qH1.requestBurn(tLv0 + 0.05);
        for (int k = 0; k < 35; k++) {
            Frame f = steady(qH1, h1i++, 900, 36, 1.0);
            f.t = tLv0 + 0.1 + k * 0.1; f.secl = 10 + Math.floor(f.t); f.tps = 0.5;
            f.volt = k == 5 ? 10.4 : 12.8; // voltage dip breaks healthy window
            f.burnPendingKnown = true; f.burnPending = false;
            qH1.offer(f);
        }
        boolean lowVWarnOk = qH1.burnState == Tuner.BurnState.UNCONFIRMED && !qH1.canAcceptNewBase && "Burn não confirmado, repita.".equals(qH1.burnMessage) && qH1.base == baseH1;
        // Explicit acceptNewBase() after healthy no-flag window resets +-8% and hides button; undo() before click works too
        double tNb0 = qH1.last.t;
        qH1.requestBurn(tNb0 + 0.05);
        for (int k = 0; k < 35; k++) {
            Frame f = steady(qH1, h1i++, 900, 36, 1.0);
            f.t = tNb0 + 0.1 + k * 0.1; f.secl = 10 + Math.floor(f.t); f.tps = 0.5; f.volt = 12.8; f.burnPendingKnown = true; f.burnPending = false;
            qH1.offer(f);
        }
        boolean offerBeforeClick = qH1.canAcceptNewBase;
        qH1.acceptNewBase(qH1.last.t + 0.1);
        boolean acceptedManual = !qH1.canAcceptNewBase && qH1.base.same(qH1.current.v) && qH1.burnState == Tuner.BurnState.IDLE;
        // Clear canAcceptNewBase AND burnMessage on undo(), gap > 1.5s, reboot, logDrop(), refresh(), and RAM write (n > 0)
        qH1.canAcceptNewBase = true; qH1.burnState = Tuner.BurnState.UNCONFIRMED; qH1.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        qH1.undo(qH1.last.t + 0.2);
        boolean clearedOnUndo = !qH1.canAcceptNewBase && qH1.burnMessage.isEmpty() && qH1.burnState == Tuner.BurnState.IDLE;
        qH1.canAcceptNewBase = true; qH1.burnState = Tuner.BurnState.UNCONFIRMED; qH1.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        qH1.logDrop(2.0, qH1.last.secl, qH1.last.rpm, qH1.last.volt, qH1.last.t + 2.0);
        boolean clearedOnLogDrop = !qH1.canAcceptNewBase && qH1.burnMessage.isEmpty() && qH1.burnState == Tuner.BurnState.IDLE;
        qH1.liveDropLogged = false;
        qH1.canAcceptNewBase = true; qH1.burnState = Tuner.BurnState.UNCONFIRMED; qH1.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        Frame fGpClear = steady(qH1, h1i++, 900, 36, 1.0);
        fGpClear.t = qH1.last.t + 2.0; fGpClear.secl = 10 + Math.floor(fGpClear.t); fGpClear.volt = 12.8;
        qH1.offer(fGpClear);
        boolean clearedOnGap = !qH1.canAcceptNewBase && qH1.burnMessage.isEmpty();
        qH1.canAcceptNewBase = true; qH1.burnState = Tuner.BurnState.UNCONFIRMED; qH1.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        Frame fRbClear = steady(qH1, h1i++, 900, 36, 1.0);
        fRbClear.t = qH1.last.t + 0.1; fRbClear.secl = 0; fRbClear.volt = 12.8;
        qH1.offer(fRbClear);
        boolean clearedOnReb = !qH1.canAcceptNewBase && qH1.burnMessage.isEmpty();
        qH1.canAcceptNewBase = true; qH1.burnState = Tuner.BurnState.UNCONFIRMED; qH1.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        double[][] refEd = Grid.copy(qH1.current.v); refEd[2][3] += 2; sH1.setTable("veTable", refEd);
        qH1.refresh(qH1.last.t + 0.2);
        boolean clearedOnRefresh = !qH1.canAcceptNewBase && qH1.burnMessage.isEmpty() && qH1.burnState == Tuner.BurnState.IDLE;
        // Write (n > 0) clears pending base offer so post-Burn RAM edits cannot be accepted as burned!
        Simulator sWr = sim(38);
        Tuner qWr = new Tuner(sWr);
        for (int k = 0; k < 40; k++) qWr.offer(steady(qWr, k, 2200, 46, 1.10));
        qWr.arm(qWr.last.t);
        qWr.canAcceptNewBase = true; qWr.burnState = Tuner.BurnState.UNCONFIRMED; qWr.burnMessage = Tuner.BURN_NO_FLAG_MSG;
        int w0 = qWr.writes;
        for (int k = 40; k < 80 && qWr.writes == w0; k++) qWr.offer(steady(qWr, k, 2200, 46, 1.10));
        boolean clearedOnWrite = qWr.writes > w0 && !qWr.canAcceptNewBase && qWr.burnMessage.isEmpty() && qWr.burnState == Tuner.BurnState.IDLE;
        // Replay blocks requestBurn & readyToBurnNow
        final boolean[] isRep = {true};
        Ecu repEcu = new Ecu() {
            @Override public boolean online() { return true; }
            @Override public boolean replay() { return isRep[0]; }
            @Override public boolean canBurn() { return true; }
            @Override public boolean has(String n) { return sH1.has(n); }
            @Override public double[][] table(String n) { return sH1.table(n); }
            @Override public double[] array(String n) { return sH1.array(n); }
            @Override public double scalar(String n) { return sH1.scalar(n); }
            @Override public String option(String n) { return sH1.option(n); }
            @Override public void setTable(String n, double[][] v) { sH1.setTable(n, v); }
            @Override public void setArray(String n, double[] v) { sH1.setArray(n, v); }
            @Override public void setScalar(String n, double v) { sH1.setScalar(n, v); }
            @Override public void setOption(String n, String v) { sH1.setOption(n, v); }
            @Override public String label() { return "REPLAY"; }
        };
        Tuner qRep = new Tuner(repEcu);
        qRep.verified = true;
        boolean repBlocked = false;
        try { qRep.requestBurn(1.0); } catch (IllegalStateException ex) { repBlocked = ex.getMessage().contains("reprodução"); }
        check("Burn no-flag UX + H1: <=15 cél. INFO + botão; gap/lowV WARN; aceite manual; limpa em undo/logDrop/write/refresh/gap/reboot/novo Burn; replay bloqueia",
                infoNoFlag && clearedOnNewBurn && h1GapOk && lowVWarnOk && offerBeforeClick && acceptedManual
                        && clearedOnUndo && clearedOnLogDrop && clearedOnWrite && clearedOnRefresh && clearedOnGap && clearedOnReb && repBlocked,
                String.format("info=%s new=%s gap=%s lowV=%s offer=%s acc=%s undo=%s drop=%s wr=%s ref=%s gp=%s rb=%s rep=%s",
                        infoNoFlag, clearedOnNewBurn, h1GapOk, lowVWarnOk, offerBeforeClick, acceptedManual, clearedOnUndo, clearedOnLogDrop, clearedOnWrite, clearedOnRefresh, clearedOnGap, clearedOnReb, repBlocked));

        // 13. Red-Team H2: secl wraparound with gapS >= 10s AND gapS >= 3s with secl <= 2 trigger reboot!
        Tuner qH2 = new Tuner(sim(35));
        Frame fWrapStart = steady(qH2, 0, 2200, 46, 1.0); fWrapStart.t = 10.0; fWrapStart.secl = 252; qH2.offer(fWrapStart);
        Frame fWrapFast = steady(qH2, 1, 2200, 46, 1.0); fWrapFast.t = 12.0; fWrapFast.secl = 2; qH2.offer(fWrapFast);
        int rebAfterNormalWrap = qH2.reboots;
        Frame fWrapSlowStart = steady(qH2, 2, 2200, 46, 1.0); fWrapSlowStart.t = 20.0; fWrapSlowStart.secl = 252; qH2.offer(fWrapSlowStart);
        Frame fWrapSlow = steady(qH2, 3, 2200, 46, 1.0); fWrapSlow.t = 35.0; fWrapSlow.secl = 2; qH2.offer(fWrapSlow);
        int rebAfterLongGap = qH2.reboots;
        Frame fMidStart = steady(qH2, 4, 2200, 46, 1.0); fMidStart.t = 40.0; fMidStart.secl = 60; qH2.offer(fMidStart);
        Frame fMidReset = steady(qH2, 5, 2200, 46, 1.0); fMidReset.t = 45.0; fMidReset.secl = 1; qH2.offer(fMidReset);
        check("Red-Team H2: wrap rápido ok, wrap >=10s e gap >=3s secl<=2 detectam reboot",
                rebAfterNormalWrap == 0 && rebAfterLongGap == 1 && qH2.reboots == 2,
                "wrap=" + rebAfterNormalWrap + " long=" + rebAfterLongGap + " mid=" + qH2.reboots);

        // 14. Red-Team H3: reboot preserves restoreFromDisk=true, and last==null && online() blocks disk restore
        Tuner qH3 = new Tuner(sim(36));
        double[][] dk3 = Grid.copy(qH3.current.v);
        dk3[2][2] += 4;
        qH3.offerSavedVe(qH3.current.with(dk3), 1_767_000_000_000L, true);
        boolean blockedNoFrame = false;
        try { qH3.restoreSavedVe(0.0); } catch (IllegalStateException ex) { blockedNoFrame = ex.getMessage().contains("aguarde leitura"); }
        Frame h3a = steady(qH3, 0, 2200, 46, 1.0); h3a.t = 1.0; h3a.secl = 20; qH3.offer(h3a);
        Frame h3b = steady(qH3, 1, 2200, 46, 1.0); h3b.t = 1.5; h3b.secl = 0; qH3.offer(h3b);
        check("Red-Team H3: reboot preserva restoreFromDisk e bloqueia sem frame online",
                blockedNoFrame && qH3.reboots == 1 && qH3.restoreFromDisk,
                "blockedNull=" + blockedNoFrame + " fromDisk=" + qH3.restoreFromDisk);

        // 15. Red-Team H4/L3: StateStore rejects out-of-range [0..255] / NaN VE backup
        java.nio.file.Path tmpL3 = java.nio.file.Files.createTempDirectory("m52_ve_l3_");
        try {
            ConfigFingerprint fp3 = ConfigFingerprint.of(qH3.ecu);
            java.nio.file.Path veL3 = tmpL3.resolve("ve_bad.bin");
            double[][] badV = Grid.copy(qH3.current.v);
            badV[0][0] = 300.0;
            java.nio.file.Files.write(veL3, StateStore.serializeVe(qH3.current.with(badV), fp3, System.currentTimeMillis()));
            check("Red-Team L3: loadVeBackup rejeita célula fora de [0..255]",
                    StateStore.loadVeBackup(veL3, fp3) == null, "rejected");
        } finally {
            try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(tmpL3)) {
                walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> p.toFile().delete());
            }
        }

        // 16. Red-Team H5 & M1: burnCancelled aborts requestBurn; undo/refresh/reloadSettings cancel QUEUED Burn
        Simulator sM1 = sim(37);
        Tuner qM1 = new Tuner(sM1);
        for (int k = 0; k < 25; k++) {
            Frame f = steady(qM1, k, 2200, 46, 1.0); f.t = k * 0.1; f.tps = 15; f.volt = 13.8; qM1.offer(f);
        }
        qM1.burnCancelled = () -> true;
        qM1.requestBurn(2.6);
        boolean h5Aborted = qM1.burnState == Tuner.BurnState.IDLE && sM1.burns == 0;
        qM1.burnCancelled = () -> false;
        qM1.requestBurn(2.7);
        boolean q1 = qM1.burnState == Tuner.BurnState.QUEUED;
        qM1.undo(2.8);
        boolean cUndo = qM1.burnState == Tuner.BurnState.IDLE;
        qM1.verified = true;
        qM1.requestBurn(2.9);
        double[][] ext = Grid.copy(qM1.current.v); ext[3][3] += 2; sM1.setTable("veTable", ext);
        qM1.refresh(3.0);
        boolean cRefresh = qM1.burnState == Tuner.BurnState.IDLE;
        qM1.verified = true;
        qM1.requestBurn(3.1);
        sM1.setScalar("stoich", 14.0);
        qM1.reloadSettings();
        boolean cReload = qM1.burnState == Tuner.BurnState.IDLE;
        check("Red-Team H5/M1: burnCancelled aborta requestBurn; undo/refresh/reload cancelam QUEUED",
                h5Aborted && q1 && cUndo && cRefresh && cReload,
                "h5=" + h5Aborted + " undo=" + cUndo + " ref=" + cRefresh + " rel=" + cReload);

        // 17. Red-Team L6: MaybeSentException during burn -> UNCONFIRMED (not IDLE)
        Ecu maybeEcu = new Ecu() {
            @Override public boolean online() { return true; }
            @Override public boolean canBurn() { return true; }
            @Override public void burn() { throw new Ecu.MaybeSentException("timeout", null); }
            @Override public boolean has(String n) { return sM1.has(n); }
            @Override public double[][] table(String n) { return sM1.table(n); }
            @Override public double[] array(String n) { return sM1.array(n); }
            @Override public double scalar(String n) { return sM1.scalar(n); }
            @Override public String option(String n) { return sM1.option(n); }
            @Override public void setTable(String n, double[][] v) { sM1.setTable(n, v); }
            @Override public void setArray(String n, double[] v) { sM1.setArray(n, v); }
            @Override public void setScalar(String n, double v) { sM1.setScalar(n, v); }
            @Override public void setOption(String n, String v) { sM1.setOption(n, v); }
            @Override public String label() { return "MAYBE"; }
        };
        Tuner qL6 = new Tuner(maybeEcu);
        for (int k = 0; k < 30; k++) {
            Frame f = steady(qL6, k, 900, 36, 1.0); f.t = k * 0.1; f.tps = 0.5; f.volt = 12.8; qL6.offer(f);
        }
        qL6.requestBurn(3.0);
        check("Red-Team L6: MaybeSentException -> UNCONFIRMED (nunca IDLE)",
                qL6.burnState == Tuner.BurnState.UNCONFIRMED, qL6.burnState);

        // 18. v2.4.1: legacy renderQuality=0 without fluency migrates to FLUENCY_ECO ("Economia 8 fps (carro)")
        java.nio.file.Path tmpUi = java.nio.file.Files.createTempDirectory("m52_ui_mig_");
        try {
            java.nio.file.Path propsPath = tmpUi.resolve("ui.properties");
            java.nio.file.Files.write(propsPath, "renderQuality=0\npauseTemp=102\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
            Settings mig = Settings.loadFrom(propsPath);
            boolean migEco = mig.fluency == Settings.FLUENCY_ECO && mig.pauseTemp == 102
                    && "Economia 8 fps (carro)".equals(mig.fluencyLabel());
            // Explicit fluency wins over legacy renderQuality=0
            java.nio.file.Files.write(propsPath, "renderQuality=0\nfluency=2\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
            Settings exp = Settings.loadFrom(propsPath);
            check("v2.4.1: migração renderQuality=0 -> FLUENCY_ECO (fluency explícito prevalece)",
                    migEco && exp.fluency == Settings.FLUENCY_SMOOTH,
                    mig.fluencyLabel() + " | explicit=" + exp.fluency);
        } finally {
            try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(tmpUi)) {
                walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> p.toFile().delete());
            }
        }

        // 19. v2.4.1 (+ Red-Team H1/M1/L3): StateStore lazy dirty, exact presize (zero doubling),
        //     immediate flush on sleep() WITHOUT stop(), no redundant snapshot when clean, and stop() reloads M52UDU2
        java.nio.file.Path tmpSt = java.nio.file.Files.createTempDirectory("m52_lazy_st_");
        try {
            Simulator sLz = sim(39);
            ConfigFingerprint fpLz = ConfigFingerprint.of(sLz);
            java.nio.file.Path stFile = tmpSt.resolve("state_" + fpLz.shortId() + ".bin");
            Session ses = new Session(Session.Kind.LIVE, sLz, stFile);
            int estCap = StateStore.estimatedCapacity(ses.tuner.learner, fpLz);
            int exactLen = StateStore.serialize(ses.tuner.learner, fpLz).length;
            boolean noDoubling = exactLen <= estCap;
            for (int k = 0; k < 60; k++) {
                Frame f = steady(ses.tuner, k, 2200, 46, 1.05);
                f.t = k * 0.1; f.secl = Math.floor(f.t);
                ses.feed(f);
            }
            ses.start();
            Thread.sleep(500);
            long serDuringBurst = ses.stateSerializations();
            // Sleep queues snapshotNow() -> m52-io MUST flush to disk within ~1.5s WITHOUT calling stop()!
            ses.sleep();
            long sleepWaitStart = System.currentTimeMillis();
            boolean flushedWithoutStop = false;
            while (System.currentTimeMillis() - sleepWaitStart < 2000L) {
                if (java.nio.file.Files.isRegularFile(stFile)) {
                    flushedWithoutStop = true;
                    break;
                }
                Thread.sleep(50);
            }
            long serAfterSleep = ses.stateSerializations();
            // Stop stays non-blocking and closes store cleanly
            long tStop0 = System.nanoTime();
            ses.stop();
            long stopMs = (System.nanoTime() - tStop0) / 1_000_000L;
            Thread.sleep(300);
            Learner reloaded = new Learner(ses.tuner.base, 14.7);
            boolean loadedOk = StateStore.load(stFile, reloaded, fpLz);
            // Verify [H1] periodic cadence via lastSnapshotMs (not starved by lastSavedMs)
            java.nio.file.Path stCad = tmpSt.resolve("state_cadence.bin");
            StateStore cadStore = new StateStore(stCad);
            cadStore.markDirty();
            long tBase = System.currentTimeMillis();
            boolean dueBefore = cadStore.isSaveDue(tBase + 30_000L);
            cadStore.snapshotNow(reloaded, fpLz);
            boolean notDueRightAfter = !cadStore.isSaveDue(tBase + 1000L);
            Thread.sleep(1300L);
            boolean diskAdvanced = cadStore.lastSavedMs() > 0 && java.nio.file.Files.isRegularFile(stCad);
            cadStore.markDirty();
            boolean dueNext30s = cadStore.isSaveDue(tBase + 31_000L);
            cadStore.close();
            // Verify [L3]: loaded session with observations > 0 and zero new observations does NOT re-serialize on sleep/stop
            Session cleanSes = new Session(Session.Kind.LIVE, sim(40), stFile);
            cleanSes.start();
            Thread.sleep(200);
            cleanSes.sleep();
            Thread.sleep(200);
            cleanSes.stop();
            Thread.sleep(200);
            boolean noRedundantSer = cleanSes.stateSerializations() == 0;
            check("v2.4.1 (H1/M1/L3): presize exato (sem dobra), flush sleep() <1.5s sem stop(), cadência 30s sem starvation, sem re-serialização limpa",
                    noDoubling && serDuringBurst == 0 && flushedWithoutStop && serAfterSleep == 1 && stopMs < 200
                            && loadedOk && reloaded.observations > 0 && dueBefore && notDueRightAfter && diskAdvanced && dueNext30s && noRedundantSer,
                    String.format("len=%d/%d burst=%d sleepFlushed=%s ser=%d stopMs=%d loaded=%s obs=%d cad=%s/%s/%s/%s cleanSer=%d",
                            exactLen, estCap, serDuringBurst, flushedWithoutStop, serAfterSleep, stopMs, loadedOk, reloaded.observations,
                            dueBefore, notDueRightAfter, diskAdvanced, dueNext30s, cleanSes.stateSerializations()));
            // Also verify stop() on never-started Session finalizes cleanly
            java.nio.file.Path stNever = tmpSt.resolve("state_never.bin");
            Session neverStarted = new Session(Session.Kind.LIVE, sim(41), stNever);
            neverStarted.stop();
            check("v2.4.1: Session.stop() sem start() fecha StateStore com segurança", true, "ok");
            // [H1-R2] Rotating fingerprint MUST preserve state_<oldFp>.bin intact (never overwrite with new blank Learner!)
            Simulator sRot = sim(42);
            ConfigFingerprint oldFpRot = ConfigFingerprint.of(sRot);
            java.nio.file.Path oldRotFile = tmpSt.resolve("state_" + oldFpRot.shortId() + ".bin");
            Session rotSes = new Session(Session.Kind.LIVE, sRot, oldRotFile);
            for (int k = 0; k < 50; k++) {
                Frame f = steady(rotSes.tuner, k, 2200, 46, 1.05);
                f.t = k * 0.1; f.secl = Math.floor(f.t);
                rotSes.feed(f);
            }
            rotSes.start();
            Thread.sleep(400);
            rotSes.sleep();
            Thread.sleep(1300); // wait for oldFp file to land on disk
            Learner oldSaved = new Learner(rotSes.tuner.base, 14.7);
            boolean oldLoadedBefore = StateStore.load(oldRotFile, oldSaved, oldFpRot);
            int savedOldObs = oldSaved.observations;
            rotSes.wake();
            // Feed more frames so dirty=true, then change stoich & reloadSettings() so tuner.learner becomes blank under newFp
            for (int k = 50; k < 70; k++) {
                Frame f = steady(rotSes.tuner, k, 2200, 46, 1.05);
                f.t = k * 0.1; f.secl = Math.floor(f.t);
                rotSes.feed(f);
            }
            Thread.sleep(300);
            rotSes.post("rot", () -> {
                sRot.setScalar("stoich", 14.0);
                rotSes.tuner.reloadSettings();
            });
            Thread.sleep(500);
            rotSes.stop();
            Thread.sleep(300);
            Learner oldAfter = new Learner(rotSes.tuner.base, 14.7);
            boolean oldIntactAfter = StateStore.load(oldRotFile, oldAfter, oldFpRot) && oldAfter.observations == savedOldObs && savedOldObs > 0;
            check("v2.4.1 (H1-R2): rotação de fingerprint preserva state_<oldFp>.bin intacto",
                    oldLoadedBefore && oldIntactAfter,
                    "before=" + oldLoadedBefore + " obsBefore=" + savedOldObs + " obsAfter=" + oldAfter.observations);
        } finally {
            try (java.util.stream.Stream<java.nio.file.Path> walk = java.nio.file.Files.walk(tmpSt)) {
                walk.sorted(java.util.Comparator.reverseOrder()).forEach(p -> p.toFile().delete());
            }
        }
    }

    public static void main(String[] a) throws Exception {
        v2Invariants();
        v24Tests();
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
