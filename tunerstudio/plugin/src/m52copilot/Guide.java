package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;

/** The six calibration phases. Reads the tune and the live evidence; proposes setting changes but never applies them by itself. */
final class Guide {
    enum State { OK, TODO, WARN, INFO }

    static final String[] PHASES = {"Base MAP", "Virada ITB", "Montar ITB", "VE ao vivo", "Malha fechada", "Transientes"};
    static final String[] WHY = {
        "Isola o combustível em MAP e confere sensores antes de mexer na VE.",
        "Mede com quanto TPS o MAP chega a 90% do Baro em cada giro. Basta dirigir com pedal estável: não precisa de varredura perfeita.",
        "Converte o seu mapa MAP medido para carga híbrida, com a curva de virada medida. Só com o motor desligado.",
        "Ligue o acerto e varie giro e carga com calma. Cada trecho estável corrige as células em volta.",
        "Com a VE pronta, a sonda só faz ajuste fino. Se ela corrigir muito, volte para a VE.",
        "Aceleração, corte e ignição. Eu meço cada pisada e proponho um passo por vez, com o motor desligado. Ponto quem decide é você, com detonação monitorada.",
    };

    /** Names as printed on the TunerStudio screens. */
    private static final String[] LABELS = {
        "itbSwitchTps", "ITB Switchpoint Curve · Switch TPS %", "itbRpmBins", "ITB Switchpoint Curve · RPM", "itbSwitchLoad", "ITB Switch Load Curve · VE Switch Load %",
        "itbBaroSwitchPct", "Baro Saturation Threshold (%Baro)", "itbBlendBand", "Smooth Blend Half-Band (%TPS)", "fuelLoadBins", "VE Table · eixo de carga", "veTable", "VE Table",
        "loadBinsAFR", "AFR/Lambda Target Table · eixo de carga", "afrTable", "AFR/Lambda Target Table", "m52NlTpsEnable", "Non-Linear TPS Curve",
        "m52ItbIgnVvtEnable", "ITB Load on Ignition & VANOS", "m52ItbLoadEnable", "ITB Blended Load (Fuel VE/AFR)", "m52XTauEnable", "Wall-Wetting (X-Tau) Transients",
        "egoAlgorithm", "AFR/O2 · Algorithm", "egoCount", "AFR/O2 · Ignition Events per Step", "egoLimit", "AFR/O2 · Controller Auth +/-",
        "egoRPM", "AFR/O2 · Active Above RPM", "egoTPSMax", "AFR/O2 · Active Below TPS",
        "dfcoTPSThresh", "Deceleration Fuel Cutoff · TPS Threshold", "taeMinChange", "Acceleration Enrichment · TPS minimum change",
        "taeThresh", "Acceleration Enrichment · TPSdot Threshold", "taeBins", "TPS based AE · eixo %/s",
        "egoMAPMax", "AFR/O2 · Active Below MAP", "mapBins2", "Spark Table 2 · eixo de pedal", "baroFuelValues", "Barometric Correction",
        "idleAdvTPS", "Idle advance · TPS", "aeTime", "Acceleration Enrichment · Accel Time", "taeRates", "TPS based AE · coluna Added",
        "xtauPuddleFrac", "Wall-Wetting (X-Tau) · fração que molha a parede", "m52ChargeTempEnable", "Charge Temp Blending (IAT/CLT)",
        "m52EgoDelayEnable", "EGO Transport Delay", "m52TpsFailEnable", "TPS ADC Plausibility Failsafe", "m52RevHystEnable", "Rev Limiter Fine Soft + Hysteresis",
        "ADCFILTER_TPS", "Set analog sensor filters · Throttle Position sensor",
    };

    static final class Change {
        final String name, before, after;
        final Object value;

        String label() {
            for (int i = 0; i < LABELS.length; i += 2) if (LABELS[i].equals(name)) return LABELS[i + 1];
            return name;
        }

        Change(String name, String before, Object value) {
            this.name = name;
            this.before = before;
            this.value = value;
            after = value instanceof double[] ? join((double[]) value) : value instanceof double[][] ? "nova tabela" : value instanceof Double ? num((Double) value) : String.valueOf(value);
        }
    }

    static final class Goal {
        final State state;
        final String title, value, hint;
        final List<Change> changes = new ArrayList<>();
        String action = "";
        double done = -1;           // 0..1 draws a progress bar

        Goal(State state, String title, String value, String hint) {
            this.state = state;
            this.title = title;
            this.value = value;
            this.hint = hint;
        }

        Goal done(double part) {
            done = Math.max(0, Math.min(1, part));
            return this;
        }
    }

    /** Pedal opening at 90 % of Baro measured in the owner's 21-22 Dec logs; 5500 and 7000 RPM are extrapolated. */
    static final double[] LOGGED_KNEE = {8.5, 11, 14.5, 18, 20.5, 23};

    /** Pedal range to pass through slowly so the switch point at this RPM gets measured. */
    static String sweep(SwitchFinder.Result r, int i) {
        double tps = r.tps > 0 ? r.tps : LOGGED_KNEE[i];
        return String.format(Tuner.BR, "%.0f a %.0f%% de pedal", Math.max(3, tps * .8), Math.max(8, tps * 1.25));
    }

    private final Tuner q;
    private double koeo, idleGood, egoGood, lastT = -1, idleSpark = 99, idleTime, cappedRpm;
    private final ArrayDeque<double[]> aims = new ArrayDeque<>();       // time and target, back to what the sensor sees now
    private final ArrayDeque<double[]> stabs = new ArrayDeque<>();      // last quick openings: lean peak, seconds lean, seconds rich, seconds lean late
    private double stabWas, calm, stabTail, stabTailTime, stabEnd, stabStart, stabFrom, stabRise, stabMap, stabTop, stabPeak, stabLean, stabRich, stabLate, lastFoot, lastMap, cutAt = -99;
    private int cuts, stabOffVe;
    private boolean cutting;
    private String transientTune = "";
    private double[] table = {8, 115, 125, 158};        // last TPS based enrichment seen in use, to come back from X-Tau
    private int sweep, target = -1;
    private double egoLow = 200, egoHigh, targetSince, shutSince, farSince;
    private double[] later = new double[0];
    private boolean[] beyond = new boolean[0];      // cells this engine showed it cannot reach

    Guide(Tuner q) { this.q = q; }

    static String num(double v) { return v == Math.rint(v) ? String.valueOf((long) v) : String.format(Tuner.BR, "%.1f", v); }

    static String join(double[] a) {
        StringBuilder b = new StringBuilder();
        for (double v : a) b.append(b.length() > 0 ? " / " : "").append(num(v));
        return b.toString();
    }

    /** Tracks the few conditions that need time: key-on checks, idle, closed loop. */
    void offer(Frame f) {
        double dt = lastT < 0 ? 0 : Math.max(0, Math.min(.3, f.t - lastT));
        lastT = f.t;
        if (f.rpm == 0 && f.baro > 60 && Math.abs(f.map - f.baro) <= 5) {
            koeo += dt;
            if (sweep == 0 && f.tps <= 1) sweep = 1;
            if (sweep == 1 && f.tps >= 98) sweep = 2;
            if (sweep == 2 && f.tps <= 1) sweep = 3;
        }
        double lambda = f.afr / q.stoich, goal = f.target / q.stoich;
        if (f.running() && f.rpm < 1100 && f.tps < 1.5 && f.clt >= 75) {
            idleTime += dt;
            idleSpark = idleSpark == 99 ? f.advance : idleSpark + (f.advance - idleSpark) * Math.min(1, dt / 4);
        }
        if (f.running() && f.duty >= q.dutyLimit - .7 && (cappedRpm == 0 || f.rpm < cappedRpm)) cappedRpm = f.rpm;
        if (f.running() && f.rpm < 1100 && f.tps < 1.5 && f.clt >= 75 && !f.dfco) idleGood = Math.abs(lambda - goal) <= .024 ? idleGood + dt : Math.max(0, idleGood - dt / 2);
        if (f.running() && f.rpm > 1200 && f.tps > 2 && f.pressureRatio() < .8 && !f.dfco && Math.abs(f.ego - 100) < 12) {
            egoLow = Math.min(egoLow, f.ego);
            egoHigh = Math.max(egoHigh, f.ego);
            egoGood = f.ego >= 95 && f.ego <= 105 ? egoGood + dt : Math.max(0, egoGood - 3 * dt);
        }
        stab(f, dt);
    }

    /** Quick pedal openings that really fill the manifold, engine hot: how long the mixture stays lean or rich in the following 1.2 s. */
    private void stab(Frame f, double dt) {
        // The gas at the sensor was burnt a moment ago, for the target of that moment. Against today's target every opening would look lean.
        if (dt == 0) {
            aims.clear();
            calm = 0;
        }
        aims.addLast(new double[] {f.t, f.target / q.stoich});
        double[] aim = aims.peekFirst();
        while (aims.size() > 1 && aims.peekFirst()[0] <= f.t - Learner.lag(f.rpm)) aim = aims.removeFirst();
        aims.addFirst(aim);
        double off = f.afr / q.stoich - aim[1], prior = calm;
        calm += (off - calm) * Math.min(1, dt / .2);
        double foot = q.knee.pedal.linear(f.tps), was = lastFoot, before = lastMap, rate = dt > 0 ? (foot - was) / dt : 0;
        lastFoot = foot;
        lastMap = f.map;
        boolean cut = f.dfco || f.overrun();
        if (f.dfco && f.pw < .1 && !cutting) cuts++;
        cutting = f.dfco;
        if (cut) cutAt = f.t;
        if (stabEnd == 0) {
            if (rate < 25 || !f.running() || f.clt < 75 || f.t - cutAt < 1) return;         // right after a cut the sensor still reads air
            stabStart = f.t;
            stabEnd = f.t + 1.2;
            stabWas = prior;
            stabFrom = was;
            stabRise = foot - was;
            stabMap = before;
            stabTop = f.map;
            stabPeak = stabLean = stabRich = stabLate = stabTail = stabTailTime = 0;
        } else if (cut || !f.running() || dt >= .3) stabEnd = 0;           // lifted again, or data lost: says nothing
        else {
            stabPeak = Math.max(stabPeak, off);
            if (f.t - stabStart < .4) stabRise = Math.max(stabRise, foot - stabFrom);
            stabTop = Math.max(stabTop, f.map);
            if (off > .10) stabLean += dt;
            if (off > .10 && f.t - stabStart > .35) stabLate += dt;
            if (off < -.12) stabRich += dt;
            if (f.t - stabStart > .85) {
                stabTail += off * dt;
                stabTailTime += dt;
            }
            if (f.t < stabEnd) return;
            stabEnd = 0;
            if (stabRise < 5 || stabTop - stabMap < 12) return;         // with MAP already near Baro there is no film to fill
            if (Math.abs(stabWas) > .06 || stabTailTime > 0 && Math.abs(stabTail) > .05 * stabTailTime) {
                stabOffVe++;                                            // off target before the pedal moved or after the film settled: VE error, not AE
                return;
            }
            stabs.addLast(new double[] {stabPeak, stabLean, stabRich, stabLate});
            if (stabs.size() > 6) stabs.removeFirst();
        }
    }

    int stabs() { return stabs.size(); }

    /** Middle value of the last quick openings: 0 lean peak, 1 seconds lean, 2 seconds rich, 3 seconds lean after the first .35 s. */
    private double middle(int what) {
        double[] a = new double[stabs.size()];
        int i = 0;
        for (double[] x : stabs) a[i++] = x[what];
        java.util.Arrays.sort(a);
        return a.length == 0 ? 0 : (a[(a.length - 1) / 2] + a[a.length / 2]) / 2;
    }

    private String opt(String k) {
        try {
            return q.ecu.has(k) ? q.ecu.option(k) : "?";
        } catch (Exception e) {
            return "?";
        }
    }

    private double val(String k) {
        try {
            return q.ecu.has(k) ? q.ecu.scalar(k) : Double.NaN;
        } catch (Exception e) {
            return Double.NaN;
        }
    }

    private void want(Goal g, String k, Object v) {
        try {
            if (!q.ecu.has(k)) return;
            String now = v instanceof double[] ? join(q.ecu.array(k)) : v instanceof Double ? num(q.ecu.scalar(k)) : v instanceof double[][] ? "tabela atual" : q.ecu.option(k);
            Change c = new Change(k, now, v);
            if (!c.before.equals(c.after)) g.changes.add(c);
        } catch (Exception e) {
            q.event(lastT, Tuner.Level.WARN, "Não li " + k + ": " + e.getMessage());
        }
    }

    private static State when(boolean ok) { return ok ? State.OK : State.TODO; }

    List<List<Goal>> build(SwitchFinder.Result[] knee) {
        List<List<Goal>> out = new ArrayList<>();
        out.add(base());
        out.add(knee(knee));
        out.add(assemble(knee));
        out.add(ve());
        out.add(closedLoop());
        out.add(transients());
        return out;
    }

    /** Share of light and part load that is ready, 1 when good enough to build the hybrid map from it. */
    private double half() {
        int[] a = progress(1), b = progress(2);
        return a[2] + b[2] == 0 ? 0 : (a[0] + b[0]) / (.6 * (a[2] + b[2]));
    }

    private static boolean open(List<Goal> phase) {
        for (Goal g : phase) if (g.state == State.TODO) return true;
        return false;
    }

    /** What to work on now. In kPa the VE comes before the hybrid map, because that map is built from it. */
    int suggested(List<List<Goal>> all) {
        if (open(all.get(0))) return 0;
        if (!q.itb) return half() < 1 ? 3 : open(all.get(1)) ? 1 : 2;
        return open(all.get(3)) ? 3 : open(all.get(4)) ? 4 : 5;
    }

    private List<Goal> base() {
        List<Goal> g = new ArrayList<>();
        Frame f = q.last;
        g.add(new Goal(when(q.verified && q.proven), "Tabela da ECU conferida", q.verified && q.proven ? "VE1 bate com a tabela" : q.hold, "Comparo a VE que a ECU usou com a tabela do TunerStudio. Sem isso não gravo nada. Ligue o motor."));
        boolean off = !"Enabled".equals(opt("m52ItbLoadEnable")) && !"Enabled".equals(opt("m52NlTpsEnable")) && !"Enabled".equals(opt("m52ItbIgnVvtEnable")) && !"Enabled".equals(opt("m52XTauEnable"));
        Goal mode = new Goal(off ? State.OK : q.itb ? State.INFO : State.TODO, "Modo Stage A (só MAP)", off ? "ITB, curva de TPS e X-Tau desligados" : "ITB: " + opt("m52ItbLoadEnable") + " · curva TPS: " + opt("m52NlTpsEnable"), "Para medir a virada e a VE em kPa. Se você já está em ITB e satisfeito, pule para VE ao vivo. Trocar o modo exige carregar também a VE de Stage A.");
        g.add(mode);
        Goal wish = new Goal(State.TODO, "", "", "");
        for (String k : new String[] {"m52ChargeTempEnable", "m52EgoDelayEnable", "m52TpsFailEnable", "m52RevHystEnable"}) want(wish, k, "Enabled");
        want(wish, "ADCFILTER_TPS", 8.0);
        boolean baro = !"No".equals(opt("useExtBaro"));
        Goal help = new Goal(wish.changes.isEmpty() && baro ? State.OK : State.TODO, "Funções de apoio do firmware", !baro ? "sensor de Baro externo desligado" : wish.changes.isEmpty() ? "ligadas" : wish.changes.size() + " fora do recomendado", baro ? "Temperatura de carga, atraso da sonda, falha do TPS, histerese do corte e filtro do TPS em 8%." : "Ligue em Tools, Calibrate Pressure Sensors: sem ele a virada e a altitude ficam erradas. Precisa de Burn e religar a ECU.");
        help.changes.addAll(wish.changes);
        if (!help.changes.isEmpty()) help.action = "Ajustar";
        g.add(help);
        boolean cut = "Fuel Only".equals(opt("engineProtectType")) && "Full".equals(opt("hardCutType")) && val("hardRevLim") <= 6800 && val("SoftRevLim") <= 6600;
        g.add(new Goal(cut ? State.OK : State.WARN, "Corte seguro para o catalisador", opt("engineProtectType") + " · " + num(val("SoftRevLim") + val("m52SoftLimFineRpm")) + " / " + num(val("hardRevLim")) + " RPM", "Corte por combustível, nunca por ignição. Fica em Tuning, Engine Protection."));
        boolean fresh = koeo > 1;
        g.add(new Goal(fresh && sweep == 3 ? State.OK : f != null && f.running() ? State.INFO : State.TODO, "Sensores com motor desligado", (fresh ? "MAP = Baro" : "ligue só a chave") + " · pedal " + sweep + "/3", "Chave ligada, motor parado: MAP e Baro devem marcar igual. Pise até o fundo e solte."));
        double hot = q.maxClt;
        g.add(new Goal(hot < 0 ? State.TODO : hot < 98 ? State.OK : State.WARN, "Temperatura sob controle", hot < 0 ? "sem dados" : "máxima " + Math.round(hot) + " °C", "Acima de 100 °C eu paro de aprender. Aos 103 °C pare e desligue. Ventoinha na ECU: " + opt("fanEnable") + "."));
        if (f != null && f.baro > 60) {
            boolean flat = flatBaro(), low = !q.itb && f.baro < 91, sea = f.baro > 95 && flat;
            Goal alt = new Goal(low || sea ? State.WARN : flat ? State.INFO : State.OK, "Altitude", Math.round(f.baro) + " kPa" + (flat ? " · correção plana" : " · correção ativa"),
                low ? "Este mapa em kPa foi medido com 92. Mais alto que isso, o pé no fundo lê uma linha mais pobre: não pise tudo aqui. No Stage B isso não acontece."
                    : sea ? "Aqui o ar é mais denso do que a tabela supõe e a mistura fica pobre. Ajuste a correção." : flat ? "Perto de 92 kPa não faz falta. Ajuste antes de descer para o litoral." : "A mistura acompanha a densidade do ar.");
            if (flat) {
                want(alt, "baroFuelValues", q.itb ? DENSITY : DENSITY_MAP);
                if (!alt.changes.isEmpty()) alt.action = "Ajustar altitude";
            }
            g.add(alt);
        }
        String reset = opt("resetControl");
        boolean loop = "Prevent When Running".equals(reset);
        g.add(new Goal(q.reboots > 0 || loop ? State.WARN : State.INFO, "ECU sem reinícios", q.reboots > 0 ? q.reboots + " reinício(s) nesta sessão" : loop ? "Reset Control: " + reset : "nenhum nesta sessão", loop ? "Esse modo segura o reset em nível baixo ao ligar. Troque para Serial Command antes de ligar o fio D43 ao RESET." : "Abrir a porta USB reinicia a placa. Conecte o TunerStudio antes da partida e nunca reconecte andando. A proteção de verdade é o fio entre D43 e RESET, com Reset Control em Serial Command."));
        g.add(new Goal(when(idleGood >= 10), "Lenta no alvo", String.format(Tuner.BR, "%.0f / 10 s", Math.min(10, idleGood)) + (f != null && f.running() ? String.format(Tuner.BR, " · λ %.2f", f.afr / q.stoich) : ""), "Motor quente, sem tocar no pedal. Com o acerto ligado eu corrijo as células de lenta.").done(idleGood / 10));
        if (idleTime > 8) g.add(new Goal(idleSpark < 8 ? State.WARN : State.OK, "Avanço em marcha lenta", Math.round(idleSpark) + "° com o motor quente", idleSpark < 8 ? "Pouco avanço esquenta o motor e deixa a lenta fraca. Confira Spark Table 2 (" + opt("spark2Mode") + " por " + opt("spark2Algorithm") + "): ela pode estar tirando ponto com o pedal solto." : "Ponto normal para lenta."));
        return g;
    }

    private List<Goal> knee(SwitchFinder.Result[] r) {
        List<Goal> g = new ArrayList<>();
        int solid = 0;
        double[] curve = new double[6];
        for (int i = 0; i < 6; i++) {
            curve[i] = Math.rint(r[i].tps * 2) / 2;
            if (i == 5) break;
            if (r[i].solid()) solid++;
            String v = r[i].measured ? String.format(Tuner.BR, "%.1f%% TPS  (±%.1f) · %d passagens", r[i].tps, r[i].error, r[i].episodes) : r[i].extrapolated ? String.format(Tuner.BR, "não medido · estimativa %.1f%%", r[i].tps) : "não medido";
            String hint = String.format(Tuner.BR, "Perto de %d RPM, passe devagar por %s. Abaixo do limiar: %d · acima: %d passagens.", (int) r[i].rpm, sweep(r[i], i), r[i].below, r[i].above);
            g.add(new Goal(r[i].solid() ? State.OK : State.TODO, (int) r[i].rpm + " RPM", v, i >= 3 ? hint + " Faça em dinamômetro ou pista." : hint).done(r[i].solid() ? 1 : Math.min(.9, Math.min(r[i].below, 3) / 6.0 + Math.min(r[i].above, 3) / 6.0)));
        }
        boolean ready = solid >= 3 && curve[5] > 0;
        for (int i = 1; i < 6; i++) ready &= curve[i] > curve[i - 1];
        if (q.itb) {            // the VE and AFR rows were built on the stored curve: another curve without new rows changes the fuel by tens of percent
            g.add(new Goal(State.INFO, "Curva em uso no mapa ITB", ready ? "medida: " + join(curve) + " %" : solid + " de 5 pontos firmes", "Com a carga ITB ligada eu só comparo. Trocar a curva muda o sentido das linhas da VE: para usar outra, volte ao Stage A e monte o Stage B de novo."));
            return g;
        }
        Goal save = new Goal(ready ? State.INFO : State.TODO, "Curva para o mapa ITB", ready ? join(curve) + " %" : solid + " de 5 pontos firmes (mínimo 3)", "7.000 RPM fica acima do corte: é sempre uma âncora estimada. Pontos não medidos usam a tendência dos medidos.");
        if (ready) {
            try {
                Pedal pedal = Pedal.of(q.ecu);
                double[] stored = new double[6];
                for (int i = 0; i < 6; i++) stored[i] = Math.rint(pedal.map(curve[i]) * 2) / 2;
                want(save, "itbRpmBins", SwitchFinder.ANCHORS);         // the six openings were measured at these speeds
                want(save, "itbSwitchTps", stored);
                if (!save.changes.isEmpty()) save.action = "Gravar curva";
            } catch (Exception e) {
                q.event(lastT, Tuner.Level.WARN, "Curva de TPS ilegível: " + e.getMessage());
            }
        }
        g.add(save);
        return g;
    }

    private List<Goal> assemble(SwitchFinder.Result[] r) {
        List<Goal> g = new ArrayList<>();
        g.add(new Goal(q.itb ? State.OK : State.INFO, "Carga híbrida (ITB)", q.itb ? "ligada" : "desligada", "Até a virada a carga vem do MAP; depois, do pedal. O eixo vira % de carga."));
        if (!q.itb) {
            int[] a = progress(1), b2 = progress(2);
            double part = half();
            g.add(new Goal(part >= 1 ? State.OK : State.INFO, "VE em kPa medida", (a[0] + b2[0]) + " de " + (a[2] + b2[2]) + " células de cruzeiro e carga parcial prontas", "O Stage B nasce do seu Stage A. Quanto mais pronto ele estiver, menos sobra para corrigir depois.").done(part));
            double[] knee = LOGGED_KNEE.clone();
            int fresh = 0;
            for (int i = 0; i < 5; i++) if (r[i].solid()) fresh++;
            if (fresh >= 3) for (int i = 0; i < 6; i++) knee[i] = r[i].tps;
            Goal b = new Goal(State.TODO, "Montar o Stage B com o seu Stage A", fresh >= 3 ? "virada medida nesta sessão" : "virada dos seus logs de 21–22/12", "Uso a VE medida em kPa, os alvos de mistura atuais e a virada " + join(knee).replace(" / ", "/") + "% de pedal. " + (q.proven ? "Salve o tune antes e revise as tabelas antes de ligar o motor." : "Antes, ligue o motor uma vez: preciso conferir com a ECU que leio a tabela do jeito certo."));
            try {
                double baro = q.last != null && q.last.baro > 60 ? q.last.baro : 92;
                Pedal pedal = Pedal.curve(q.ecu);
                Grid afr = new Grid(q.ecu.array("rpmBinsAFR"), q.ecu.array("loadBinsAFR"), q.ecu.table("afrTable"));
                StageB s = new StageB(q.current, afr, SwitchFinder.ANCHORS, knee, pedal, baro);
                want(b, "fuelLoadBins", s.ve.load);
                want(b, "veTable", s.ve.v);
                want(b, "loadBinsAFR", s.target.load);
                want(b, "afrTable", s.target.v);
                want(b, "itbRpmBins", SwitchFinder.ANCHORS);
                want(b, "itbSwitchTps", s.switchTps);
                want(b, "itbSwitchLoad", new double[] {50, 50, 50, 50, 50, 50});         // the conversion counts on these three
                want(b, "itbBaroSwitchPct", 90.0);
                want(b, "itbBlendBand", 2.0);
                want(b, "m52ItbIgnVvtEnable", "Disabled");
                want(b, "m52NlTpsEnable", pedal == Pedal.LINEAR ? "Disabled" : "Enabled");
                if (pedal != Pedal.LINEAR && !"Enabled".equals(opt("m52NlTpsEnable"))) {
                    // The curve stretches small openings up to 4 times and every TPS threshold sees the stretched value.
                    want(b, "dfcoTPSThresh", 2.5);
                    want(b, "idleAdvTPS", 2.5);
                    want(b, "taeMinChange", 2.0);
                    want(b, "taeThresh", 65.0);
                    double[] rate = q.ecu.has("taeBins") ? q.ecu.array("taeBins") : new double[0];
                    for (int i = 0; i < rate.length; i++) rate[i] = Math.min(2550, Math.rint(rate[i] * .21) * 10);
                    if (rate.length > 0) want(b, "taeBins", rate);
                    if ("TPS".equals(opt("spark2Algorithm")) && q.ecu.has("mapBins2")) {       // same timing at the same foot position
                        double[] foot = q.ecu.array("mapBins2");
                        for (int i = 0; i < foot.length; i++) foot[i] = Math.rint(pedal.map(foot[i]) * 2) / 2;
                        want(b, "mapBins2", foot);
                    }
                }
                want(b, "egoMAPMax", 78.0);         // hybrid load reads 50 at 83 kPa, so the high load inhibit needs a real MAP limit
                if (flatBaro()) want(b, "baroFuelValues", DENSITY);
                want(b, "m52ItbLoadEnable", "Enabled");
                if (q.proven) b.action = "Montar Stage B";
            } catch (Exception e) {
                q.event(lastT, Tuner.Level.WARN, "Stage B indisponível: " + e.getMessage());
            }
            g.add(b);
        }
        boolean moved = "Enabled".equals(opt("m52ItbIgnVvtEnable"));
        Goal spark = new Goal(moved ? State.WARN : State.OK, "Ignição e VANOS em MAP", moved ? "ligados à carga ITB" : "como deve ficar", "O avanço segue o enchimento do cilindro, e ele segue o MAP, inclusive com a altitude. Passar para % ITB não traz ganho, e com eixo em kPa a linha 50 vira 83 kPa com ponto de cruzeiro.");
        if (moved) {
            want(spark, "m52ItbIgnVvtEnable", "Disabled");
            spark.action = "Voltar para MAP";
        }
        g.add(spark);
        return g;
    }

    /** Baro / 92 for 80 to 115 kPa. With MAP as load, full throttle already loses VE below 92, so that map must not lose more. */
    private static final double[] DENSITY = {87, 92, 98, 103, 109, 114, 120, 125}, DENSITY_MAP = {100, 100, 100, 103, 109, 114, 120, 125};

    private boolean flatBaro() {
        try {
            if (!q.ecu.has("baroFuelBins")) return false;
            double[] x = q.ecu.array("baroFuelBins"), y = q.ecu.array("baroFuelValues");
            for (int i = 0; i < 8; i++) if (x[i] != 80 + 5 * i || y[i] != 100) return false;
            return x.length == 8;
        } catch (Exception e) {
            return false;
        }
    }

    /** Names of the map regions used for progress and prompts. */
    static final String[] REGIONS = {"Lenta", "Cruzeiro", "Carga parcial", "Carga alta"};

    int region(int k) {
        double r = q.base.rpm[k % q.base.cols()], y = q.ratio(q.base.load[k / q.base.cols()]);
        if (r < 600 || r > 6500 || y > 1.03 || k < beyond.length && beyond[k] && q.learner.seconds[k] < .15) return -1;
        if (r <= 1100) return y <= .5 && y >= .28 ? 0 : -1;             // more load than idle down here only lugs the engine
        if (r < 1700 && y >= .7 || r > 4600 && y < .85) return -1;
        return y < .2 ? -1 : y < .58 ? 1 : y < .85 ? 2 : 3;
    }

    /** High load, and a strong pull at high RPM, are only asked for on a track or dyno. If they happen on the street they still count. */
    private boolean askable(int k) {
        return q.trackMode || region(k) < 3 && (q.base.rpm[k % q.base.cols()] <= 3600 || q.ratio(q.base.load[k / q.base.cols()]) < .7);
    }

    /** Nothing left to do here. At high load a mixture on the rich side is finished work: only full throttle on a track may trim it. */
    boolean ready(int k) {
        double e = q.learner.error(k, q.current.cell(k));
        return q.learner.settled(k, q.current.cell(k)) || region(k) == 3 && q.learner.seconds[k] >= 1 && q.learner.sd(k) <= .03 && e < 0 && e > -.12;
    }

    int[] progress(int region) {
        int ok = 0, seen = 0, all = 0;
        for (int k = 0; k < q.base.size(); k++) if (region(k) == region) {
            if (region == 0 && q.learner.seconds[k] < .3) continue;     // the engine idles where it idles: only those cells matter
            all++;
            if (q.learner.seconds[k] >= .5) seen++;
            if (ready(k)) ok++;
        }
        return new int[] {ok, seen, all};
    }

    /** Cell to visit next: not ready, near where the car already is, light load first. Insists until it is ready, but not forever. */
    int next() {
        Frame f = q.last;
        if (f == null || !f.running()) return target = -1;
        int n = q.base.size(), c = q.base.cols(), here = q.base.nearest(f.rpm, f.load), best = -1;
        if (later.length != n) {
            later = new double[n];
            java.util.Arrays.fill(later, -1e9);
            beyond = new boolean[n];
            target = -1;
        }
        if (target >= 0) {
            boolean shut = f.tps < 1.5 && (f.overrun() || q.base.load[target / c] < f.load - 1.5) && Math.abs(q.base.rpm[target % c] - f.rpm) < .1 * f.rpm + 60;
            boolean far = Math.hypot(target % c - here % c, target / c - here / c) > 4;
            if (!shut) shutSince = f.t;
            if (!far) farSince = f.t;
            if (ready(target) || q.limited(target)) target = -1;
            else if (f.t - shutSince > 2.5) {       // blades shut and MAP still higher: this engine does not go there
                for (int k = target; k >= 0; k -= c) if (q.learner.seconds[k] < .15) beyond[k] = true;
                later[target] = f.t + 600;
                target = -1;
            } else if (f.t - targetSince > 15) {
                if (q.learner.seconds[target] < .15) beyond[target] = true;
                later[target] = f.t + 120;
                target = -1;
            } else if (f.t - farSince > 5) target = -1;
        }
        if (target >= 0) return target;
        double top = 0;
        for (int k = 0; k < n; k++) {
            int z = region(k);
            if (z < 0 || !askable(k) || later[k] > f.t || z == 0 && k != here || q.limited(k) || ready(k)) continue;
            double d = Math.hypot(k % c - here % c, (k / c - here / c) * .8);
            double score = (1 + 15 * Math.max(0, Math.abs(q.learner.error(k, q.current.cell(k))) - .02)) * (z == 3 ? .25 : z == 2 ? .8 : 1) / (1.2 + d);
            if (score > top) {
                top = score;
                best = k;
            }
        }
        target = best;
        targetSince = shutSince = farSince = f.t;
        return target;
    }

    private List<Goal> ve() {
        List<Goal> g = new ArrayList<>();
        g.add(new Goal(q.live() ? State.OK : State.TODO, "Acerto ao vivo", q.live() ? "gravando em RAM · " + q.writes + " atualizações" : q.armed ? "em pausa: " + q.hold : "desligado", "Correção máxima de ±8% por base. Nunca faço Burn. Desfazer volta ao início."));
        double[] need = {.8, .7, .6, .5};
        for (int i = 0; i < 4; i++) {
            int[] p = progress(i);
            g.add(new Goal(p[2] > 0 && p[0] >= need[i] * p[2] ? State.OK : State.TODO, REGIONS[i], p[0] + " de " + p[2] + " células prontas · " + p[1] + " visitadas", i == 3 ? q.trackMode ? "Modo pista ligado: guio também para carga alta. Só retiro combustível onde medi com o pedal no fundo." : "Na rua eu não peço carga alta. Se ela acontecer, acrescento combustível se faltar e nunca retiro." : "Pronta = medida por 1 segundo ou mais e a até 2,4% do alvo.").done(p[2] == 0 ? 0 : p[0] / (need[i] * p[2])));
        }
        int limit = q.atLimit();
        if (limit > 0) g.add(new Goal(State.WARN, "Células no limite de ±8%", limit + " pedem mais correção", "Pare o carro, confira o mapa e toque em Aceitar base para continuar a partir daqui."));
        double rail = 0;
        int where = -1;
        for (int k = 0; k < q.base.size(); k++) if (q.learner.lean[k] > rail) {
            rail = q.learner.lean[k];
            where = k;
        }
        if (cappedRpm > 0) g.add(new Goal(State.WARN, "Injetores no limite", "desde " + (int) cappedRpm + " RPM", "Acima daí o pulso é cortado em " + num(q.dutyLimit) + "% e a VE não manda mais. Em dia frio a mistura empobrece. Confira pressão e vazão antes de subir o limite."));
        if (rail >= .8) g.add(new Goal(State.WARN, "Buraco pobre", String.format(Tuner.BR, "%d RPM / %d · %.0f s no limite da sonda", (int) q.base.rpm[where % q.base.cols()], (int) q.base.load[where / q.base.cols()], rail), "A sonda satura e filtros comuns descartam essas leituras. Aqui elas contam como falta de combustível."));
        return g;
    }

    private List<Goal> closedLoop() {
        List<Goal> g = new ArrayList<>();
        boolean on = "PID".equals(opt("egoAlgorithm")) && val("egoLimit") > 0;
        Goal set = new Goal(when(on && val("egoLimit") == 10 && val("egoCount") == 8), "Correção da sonda", opt("egoAlgorithm") + " · autoridade " + num(val("egoLimit")) + "% · passo " + num(val("egoCount")), "Depois da VE pronta: PID, 8 eventos, ±10%, acima de 1.000 RPM e abaixo de 70% de pedal.");
        want(set, "egoAlgorithm", "PID");
        want(set, "egoCount", 8.0);
        want(set, "egoLimit", 10.0);
        want(set, "egoRPM", 1000.0);
        want(set, "egoTPSMax", 70.0);
        if (!set.changes.isEmpty()) set.action = "Ajustar";
        g.add(set);
        Goal off = new Goal(State.INFO, "Malha aberta para acertar a VE", "autoridade " + num(val("egoLimit")) + "%", "Eu desconto a correção da sonda no cálculo, então isso é opcional. Com 0% a leitura fica mais limpa.");
        want(off, "egoLimit", 0.0);
        if (!off.changes.isEmpty()) off.action = "Usar 0%";
        g.add(off);
        g.add(new Goal(when(on && egoGood >= 300 && egoHigh - egoLow >= 2), "Cruzeiro estável", String.format(Tuner.BR, "%.0f / 300 s · EGO %s", Math.min(300, egoGood), egoHigh < 1 ? "sem dados" : num(egoLow) + "–" + num(egoHigh) + "%"), "A correção precisa se mexer e ficar entre 95 e 105%. Parada em 100% não prova nada.").done(egoGood / 300));
        return g;
    }

    private List<Goal> transients() {
        List<Goal> g = new ArrayList<>();
        boolean xtau = "Enabled".equals(opt("m52XTauEnable"));
        double[] rates = {}, puddle = {};
        double sum = 0, time = val("aeTime");
        try {
            if (q.ecu.has("taeRates")) rates = q.ecu.array("taeRates");
            if (q.ecu.has("xtauPuddleFrac")) puddle = q.ecu.array("xtauPuddleFrac");
        } catch (Exception e) {
            q.event(lastT, Tuner.Level.WARN, "Não li o enriquecimento de aceleração: " + e.getMessage());
        }
        for (double v : rates) sum += v;
        if (sum > 0) table = rates.clone();
        String now = xtau + " " + time + " " + join(rates) + " " + join(puddle);
        if (!transientTune.isEmpty() && !now.equals(transientTune)) {
            stabs.clear();         // measured with other settings
            stabOffVe = 0;
        }
        transientTune = now;
        boolean none = !xtau && sum == 0, both = xtau && sum > 0;
        Goal how = new Goal(none || both ? State.WARN : State.OK, "Enriquecimento de aceleração", none ? "X-Tau desligado E tabela zerada" : both ? "X-Tau + tabela TPS somando" : xtau ? "X-Tau" : "tabela TPS · " + num(time) + " ms", none ? "Sem nenhum dos dois o motor empobrece a cada pisada. Ligue um deles." : "Use um método só. X-Tau calcula o filme de etanol no duto com valores de partida, não medidos neste motor: teste, compare as pisadas e fique com o melhor.");
        if (rates.length > 0 && q.ecu.has("m52XTauEnable")) {
            boolean back = xtau && !both && table.length == rates.length;
            want(how, "taeRates", back ? table.clone() : new double[rates.length]);
            want(how, "m52XTauEnable", back ? "Disabled" : "Enabled");
            how.action = back ? "Voltar à tabela TPS" : both ? "Zerar a tabela TPS" : "Testar X-Tau";
        }
        g.add(how);
        int n = stabs.size();
        double peak = middle(0), lean = middle(1), rich = middle(2);
        boolean short_ = lean > .15, over = !short_ && rich > .3;       // the owner's logs: .2 s with the present 40 ms, .5 s with none
        String stabVal = n > 0 ? String.format(Tuner.BR, "%s · %.2f s pobre (pico %+.2f λ) · %.2f s rica", n == 1 ? "1 medida" : n + " medidas", lean, peak, rich)
            : stabOffVe > 0 ? stabOffVe + " descartada(s): VE fora do alvo" : "nenhuma medida ainda";
        String stabHint = n < 4 ? (stabOffVe > 0 ? "A mistura estava fora do alvo antes ou depois da pisada (erro na VE). Acerte a VE nessa faixa primeiro e repita quatro pisadas rápidas de 5 para 25% perto de 2.000 RPM."
            : "Motor quente, 2ª ou 3ª, perto de 2.000 RPM: abra de 5 para 25% num golpe só e segure um segundo. Preciso de quatro.")
            : short_ ? "Falta combustível na abertura: a meta é até 0,15 s pobre. Eu aumento um passo, você repete as quatro pisadas e eu meço de novo." : over ? "Sobra combustível na abertura. Eu tiro um passo e você repete as pisadas." : "Abre sem buraco. Se ainda sentir tranco, o caminho é a curva do pedal, não o combustível.";
        Goal stab = new Goal(n < 4 ? State.TODO : short_ || over ? State.WARN : State.OK, "Pisadas rápidas", stabVal, stabHint).done(n / 4.0);
        if (n >= 4 && (short_ || over) && !both && !none) {
            if (xtau && puddle.length > 0) {
                double[] next = puddle.clone();
                for (int i = 0; i < next.length; i++) next[i] = Math.min(60, Math.rint(next[i] * (short_ ? 1.2 : .85)));
                want(stab, "xtauPuddleFrac", next);
            } else if (!xtau && !Double.isNaN(time) && rates.length == 4) {
                double[] next = rates.clone();
                if (short_) {
                    if (time < 100) {       // shorter than one engine cycle it feeds only some of the cylinders; the hardest stabs already get plenty
                        want(stab, "aeTime", 100.0);
                        for (int i = 2; i < 4; i++) next[i] = Math.rint(Math.max(next[1], next[i] / Math.sqrt(100 / Math.max(10, time))));
                    } else if (middle(3) > .05 && time < 250) want(stab, "aeTime", Math.min(250, time + 50));      // it starts well and ends too soon
                    else {
                        if (rich > .25 && time > 60) want(stab, "aeTime", Math.max(60, time - 30));               // it starts lean and ends rich: shorter and stronger
                        for (int i = 0; i < 4; i++) next[i] = Math.min(i == 0 ? Math.max(30, rates[0]) : 250, Math.rint(next[i] * (lean > .22 ? 1.5 : 1.25) + 3));
                    }
                } else for (int i = 0; i < 4; i++) next[i] = Math.rint(next[i] * .85);
                want(stab, "taeRates", next);
            }
            if (!stab.changes.isEmpty()) stab.action = short_ ? "Dar mais um passo" : "Tirar um passo";
        }
        g.add(stab);
        String spark = sparkCheck();
        g.add(new Goal(spark.isEmpty() ? State.OK : State.WARN, "Ponto em carga alta ≤ 28°", spark.isEmpty() ? "tabela e interpolação dentro do teto" : spark, "Teto do projeto a partir de 85% do Baro, já com a interpolação que a ECU faz. Detonação na ECU: " + opt("knock_mode") + "."));
        g.add(new Goal(cuts > 0 ? State.OK : State.INFO, "Corte em desaceleração", (cuts > 0 ? cuts + " visto(s) com pulso zero" : "ainda não visto") + " · " + opt("dfcoEnabled") + ", mínimo " + num(val("dfcoMinCLT")) + " °C", "Solte o pedal acima de 2.500 RPM: o pulso vai a zero e volta sem tranco."));
        return g;
    }

    private String sparkCheck() {
        try {
            if (!q.ecu.has("advTable1")) return "";
            double[][] a = q.ecu.table("advTable1");
            double[][] biased = new double[a.length][a.length];
            for (int j = 0; j < a.length; j++) for (int i = 0; i < a.length; i++) biased[j][i] = a[j][i] + 40;
            Grid s = new Grid(q.ecu.array("rpmBins2"), q.ecu.array("mapBins1"), biased);
            int worst = 0, r = 0, l = 0;
            boolean hybrid = q.itb && "Enabled".equals(opt("m52ItbIgnVvtEnable"));       // then the axis is hybrid load and 85 % of Baro is row 47
            for (int load = hybrid ? 47 : 85; load <= 100; load++) for (int rpm = 1000; rpm <= 6650; rpm += 50) {
                int v = s.q8(rpm, load) - 40;
                if (v > worst) {
                    worst = v;
                    r = rpm;
                    l = load;
                }
            }
            return worst > 28 ? worst + "° a " + r + " RPM / " + l : "";
        } catch (Exception e) {
            return "não consegui conferir";
        }
    }
}
