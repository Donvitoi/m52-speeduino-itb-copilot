package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;

/** The six calibration phases. Reads the tune and live evidence; proposes setting changes, never applies silently. */
final class Guide {
    enum State { OK, TODO, WARN, INFO }

    enum Phase { BASE_MAP, ITB_KNEE, ASSEMBLE_ITB, VE_LIVE, CLOSED_LOOP, TRANSIENTS }

    static final String[] PHASES = {"Base MAP", "Virada ITB", "Montar ITB", "VE ao vivo", "Malha fechada", "Transientes"};
    static final String[] WHY = {
        "Isola o combustível em MAP e confere sensores antes de mexer na VE.",
        "Mede com quanto TPS o MAP chega a 90% do Baro em cada giro. Basta dirigir com pedal estável: não precisa de varredura perfeita.",
        "Converte o seu mapa MAP medido para carga híbrida, com a curva de virada medida. Exige FW v3.1 (M52v3.1-LTPS) e motor desligado.",
        "Ligue o acerto e varie giro e carga com calma. Cada trecho estável corrige as células em volta.",
        "Com a VE pronta, a sonda só faz ajuste fino. Se ela corrigir muito, volte para a VE.",
        "Aceleração, corte e ignição. Eu meço cada pisada e proponho um passo por vez, com o motor desligado. Ponto quem decide é você, com detonação monitorada.",
    };

    /** Unified barometric compensation curve for BOTH Stage A and Stage B (multiplyMAP = "Baro", BARO_MIN = 70 kPa). */
    static final double[] BARO_BINS = {70, 76, 82, 88, 92, 98, 104, 112};
    static final double[] DENSITY = {76, 83, 89, 96, 100, 107, 113, 122};

    /** Names as printed on the TunerStudio screens. */
    private static final String[] LABELS = {
        "itbSwitchTps", "ITB Switchpoint Curve · Switch TPS %", "itbRpmBins", "ITB Switchpoint Curve · RPM", "itbSwitchLoad", "ITB Switch Load Curve · VE Switch Load %",
        "itbBaroSwitchPct", "Baro Saturation Threshold (%Baro)", "itbBlendBand", "Smooth Blend Half-Band (%TPS)", "fuelLoadBins", "VE Table · eixo de carga", "veTable", "VE Table",
        "loadBinsAFR", "AFR/Lambda Target Table · eixo de carga", "afrTable", "AFR/Lambda Target Table", "m52NlTpsEnable", "Non-Linear TPS Curve",
        "m52ItbIgnVvtEnable", "ITB Load on Ignition & VANOS", "m52ItbLoadEnable", "ITB Blended Load (Fuel VE/AFR)", "m52XTauEnable", "Wall-Wetting (X-Tau) Transients",
        "egoAlgorithm", "AFR/O2 · Algorithm", "egoCount", "AFR/O2 · Ignition Events per Step", "egoLimit", "AFR/O2 · Controller Auth +/-",
        "egoKD", "AFR/O2 · PID D", "ego_min_afr", "AFR/O2 · Min AFR", "ego_min_lambda", "AFR/O2 · Min Lambda",
        "ego_max_afr", "AFR/O2 · Max AFR", "ego_max_lambda", "AFR/O2 · Max Lambda",
        "egoRPM", "AFR/O2 · Active Above RPM", "egoTPSMax", "AFR/O2 · Active Below TPS",
        "dfcoTPSThresh", "Deceleration Fuel Cutoff · TPS Threshold", "taeMinChange", "Acceleration Enrichment · TPS minimum change",
        "taeThresh", "Acceleration Enrichment · TPSdot Threshold", "taeBins", "TPS based AE · eixo %/s",
        "egoMAPMax", "AFR/O2 · Active Below MAP", "mapBins2", "Spark Table 2 · eixo de pedal",
        "baroFuelBins", "Barometric Correction · eixo kPa", "baroFuelValues", "Barometric Correction · %",
        "idleAdvTPS", "Idle advance · TPS", "aeTime", "Acceleration Enrichment · Accel Time", "taeRates", "TPS based AE · coluna Added",
        "xtauPuddleFrac", "Wall-Wetting (X-Tau) · fração que molha a parede", "m52ChargeTempEnable", "Charge Temp Blending (IAT/CLT)",
        "m52EgoDelayEnable", "EGO Transport Delay", "m52TpsFailEnable", "TPS ADC Plausibility Failsafe", "m52RevHystEnable", "Rev Limiter Fine Soft + Hysteresis",
        "ADCFILTER_TPS", "Set analog sensor filters · Throttle Position sensor (/256)",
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
        double done = -1;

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

    /** Pedal opening at 90 % of Baro consolidated from the owner's 22-27 Dec logs (200k frames; 7000 RPM extrapolated). */
    static final double[] LOGGED_KNEE = {9.0, 11.0, 14.5, 18.5, 22.5, 25.5};

    static String sweep(SwitchFinder.Result r, int i) {
        double tps = r.tps > 0 ? r.tps : LOGGED_KNEE[i];
        return String.format(Tuner.BR, "%.0f a %.0f%% de pedal", Math.max(3, tps * .8), Math.max(8, tps * 1.25));
    }

    private final Tuner q;
    private double koeo, idleGood, egoGood, lastT = -1, idleSpark = 99, idleTime, cappedRpm;
    private final ArrayDeque<double[]> aims = new ArrayDeque<>();
    private final ArrayDeque<double[]> stabs = new ArrayDeque<>();
    private double stabWas, calm, stabTail, stabTailTime, stabEnd, stabStart, stabFrom, stabRise, stabMap, stabTop, stabPeak, stabLean, stabRich, stabLate, lastFoot, lastMap, cutAt = -99;
    private int cuts, stabOffVe;
    private boolean cutting;
    private String transientTune = "";
    private double[] table = {8, 115, 125, 158};
    private int sweep, target = -1;
    private double egoLow = 200, egoHigh, targetSince, shutSince, farSince;
    private double[] later = new double[0];
    private boolean[] beyond = new boolean[0];

    Guide(Tuner q) { this.q = q; }

    static String num(double v) { return v == Math.rint(v) ? String.valueOf((long) v) : String.format(Tuner.BR, "%.1f", v); }

    static String join(double[] a) {
        StringBuilder b = new StringBuilder();
        for (double v : a) b.append(b.length() > 0 ? " / " : "").append(num(v));
        return b.toString();
    }

    void offer(Frame f) {
        if (f == null || !f.finiteCore()) return;
        double dt = lastT < 0 ? 0 : Math.max(0, Math.min(.3, f.t - lastT));
        lastT = f.t;
        if (f.rpm == 0 && f.baro > 60 && Math.abs(f.map - f.baro) <= 5) {
            koeo += dt;
            if (sweep == 0 && f.tps <= 1) sweep = 1;
            if (sweep == 1 && f.tps >= 98) sweep = 2;
            if (sweep == 2 && f.tps <= 1) sweep = 3;
        }
        double lambda = f.afr / q.stoich, goal = f.target / q.stoich;
        if (f.running() && f.rpm < 1100 && f.tps < 1.5 && f.clt >= q.settings.minClt) {
            idleTime += dt;
            idleSpark = idleSpark == 99 ? f.advance : idleSpark + (f.advance - idleSpark) * Math.min(1, dt / 4);
        }
        if (f.running() && f.duty >= q.dutyLimit - .7 && (cappedRpm == 0 || f.rpm < cappedRpm)) cappedRpm = f.rpm;
        if (f.running() && f.rpm < 1100 && f.tps < 1.5 && f.clt >= q.settings.minClt && !f.dfco) {
            idleGood = Math.abs(lambda - goal) <= .024 ? idleGood + dt : Math.max(0, idleGood - dt / 2);
        }
        if (f.running() && f.rpm > 1200 && f.tps > 2 && f.pressureRatio() < .8 && !f.dfco && Math.abs(f.ego - 100) < 12) {
            egoLow = Math.min(egoLow, f.ego);
            egoHigh = Math.max(egoHigh, f.ego);
            egoGood = f.ego >= 95 && f.ego <= 105 ? egoGood + dt : Math.max(0, egoGood - 3 * dt);
        }
        stab(f, dt);
    }

    private void stab(Frame f, double dt) {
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
            if (rate < 25 || !f.running() || f.clt < q.settings.minClt || f.t - cutAt < 1) return;
            stabStart = f.t;
            stabEnd = f.t + 1.2;
            stabWas = prior;
            stabFrom = was;
            stabRise = foot - was;
            stabMap = before;
            stabTop = f.map;
            stabPeak = stabLean = stabRich = stabLate = stabTail = stabTailTime = 0;
        } else if (cut || !f.running() || dt >= .3) stabEnd = 0;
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
            if (stabRise < 5 || stabTop - stabMap < 12) return;
            if (Math.abs(stabWas) > .06 || stabTailTime > 0 && Math.abs(stabTail) > .05 * stabTailTime) {
                stabOffVe++;
                return;
            }
            stabs.addLast(new double[] {stabPeak, stabLean, stabRich, stabLate});
            if (stabs.size() > 6) stabs.removeFirst();
        }
    }

    int stabs() { return stabs.size(); }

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

    private double half() {
        int[] a = progress(1), b = progress(2);
        return a[2] + b[2] == 0 ? 0 : (a[0] + b[0]) / (.6 * (a[2] + b[2]));
    }

    private static boolean open(List<Goal> phase) {
        for (Goal g : phase) if (g.state == State.TODO) return true;
        return false;
    }

    int suggested(List<List<Goal>> all) {
        if (open(all.get(0))) return 0;
        if (!q.itb) return half() < 1 ? 3 : open(all.get(1)) ? 1 : 2;
        return open(all.get(3)) ? 3 : open(all.get(4)) ? 4 : 5;
    }

    private List<Goal> base() {
        List<Goal> g = new ArrayList<>();
        Frame f = q.last;
        g.add(new Goal(when(q.verified && q.proven), "Tabela da ECU conferida", q.verified && q.proven ? "VE1 bate com a tabela (" + q.caps.token + ")" : q.hold, "Comparo a VE que a ECU usou com a tabela do TunerStudio. Sem isso não gravo nada. Ligue o motor."));
        boolean off = !"Enabled".equals(opt("m52ItbLoadEnable")) && !"Enabled".equals(opt("m52NlTpsEnable")) && !"Enabled".equals(opt("m52ItbIgnVvtEnable")) && !"Enabled".equals(opt("m52XTauEnable"));
        Goal mode = new Goal(off ? State.OK : q.itb ? State.INFO : State.TODO, "Modo Stage A (só MAP)", off ? "ITB, curva de TPS e X-Tau desligados" : "ITB: " + opt("m52ItbLoadEnable") + " · curva TPS: " + opt("m52NlTpsEnable"), "Para medir a virada e a VE em kPa. Se você já está em ITB (FW v3.1+) e satisfeito, pule para VE ao vivo.");
        g.add(mode);

        Goal wish = new Goal(State.TODO, "", "", "");
        for (String k : new String[] {"m52ChargeTempEnable", "m52EgoDelayEnable", "m52TpsFailEnable", "m52RevHystEnable"}) want(wish, k, "Enabled");
        // Gate ADCFILTER_TPS by firmware capability: 0 on FW v3.0 (avoids inverted-TPS ADC 239 lockup), 8 (/256) on FW v3.1+
        double wantFilter = q.caps.linearTps() ? 8.0 : 0.0;
        want(wish, "ADCFILTER_TPS", wantFilter);
        boolean baro = !"No".equals(opt("useExtBaro"));
        Goal help = new Goal(wish.changes.isEmpty() && baro ? State.OK : State.TODO, "Funções de apoio do firmware",
                !baro ? "sensor de Baro externo desligado" : wish.changes.isEmpty() ? "ligadas" : wish.changes.size() + " fora do recomendado",
                baro ? "Temperatura de carga, atraso da sonda, falha do TPS, histerese do corte e filtro do TPS em " + num(wantFilter) + "/256."
                     : "Ligue em Tools, Calibrate Pressure Sensors: sem ele a virada e a altitude ficam erradas. Precisa de Burn e religar a ECU.");
        help.changes.addAll(wish.changes);
        if (!help.changes.isEmpty()) help.action = "Ajustar";
        g.add(help);

        boolean cut = "Fuel Only".equals(opt("engineProtectType")) && "Full".equals(opt("hardCutType")) && val("hardRevLim") <= 6800 && val("SoftRevLim") <= 6600;
        g.add(new Goal(cut ? State.OK : State.WARN, "Corte seguro para o catalisador", opt("engineProtectType") + " · " + num(val("SoftRevLim") + val("m52SoftLimFineRpm")) + " / " + num(val("hardRevLim")) + " RPM", "Corte por combustível, nunca por ignição. Fica em Tuning, Engine Protection."));
        boolean fresh = koeo > 1;
        g.add(new Goal(fresh && sweep == 3 ? State.OK : f != null && f.running() ? State.INFO : State.TODO, "Sensores com motor desligado", (fresh ? "MAP = Baro" : "ligue só a chave") + " · pedal " + sweep + "/3", "Chave ligada, motor parado: MAP e Baro devem marcar igual. Pise até o fundo e solte."));
        double hot = q.maxClt;
        g.add(new Goal(hot < 0 ? State.TODO : hot < Math.min(100, q.settings.releaseTemp()) ? State.OK : State.WARN, "Temperatura sob controle", hot < 0 ? "sem dados" : "máxima " + Math.round(hot) + " °C", "Pausa em " + q.settings.pauseTemp + " °C (libera < " + q.settings.releaseTemp() + " °C), crítica em " + q.settings.criticalTemp + " °C. A ECU reduz o limite de giro a partir de 98 °C (coolantProtRPM). Ventoinha na ECU: " + opt("fanEnable") + "."));

        if (f != null && f.baro > 60) {
            boolean flat = flatBaro();
            boolean sea = f.baro > 95 && flat;
            Goal alt = new Goal(sea ? State.WARN : flat ? State.INFO : State.OK, "Altitude",
                    Math.round(f.baro) + " kPa" + (flat ? " · correção plana" : " · correção ativa"),
                    sea ? "Aqui o ar é mais denso do que a tabela plana supõe e a mistura fica pobre. Ajuste a curva barométrica."
                        : flat ? "Curva barométrica plana em 100%. Aplique a curva unificada [70..112 kPa] antes de viajar (serra ou litoral)."
                        : "A mistura acompanha a densidade do ar (multiplyMAP = Baro).");
            if (flat) {
                want(alt, "baroFuelBins", BARO_BINS.clone());
                want(alt, "baroFuelValues", DENSITY.clone());
                if (!alt.changes.isEmpty()) alt.action = "Ajustar altitude";
            }
            g.add(alt);
        }

        String reset = opt("resetControl");
        boolean loop = "Prevent When Running".equals(reset);
        g.add(new Goal(q.reboots > 0 || loop ? State.WARN : State.INFO, "ECU sem reinícios",
                q.reboots > 0 ? q.reboots + " reinício(s) nesta sessão" : loop ? "Reset Control: " + reset : "nenhum nesta sessão",
                loop ? "Esse modo segura o reset em nível baixo ao ligar. Troque para Serial Command antes de ligar D43 ao RESET."
                     : "Abrir a porta USB reinicia a placa. Conecte antes da partida e nunca reconecte andando. Proteção física: jumper removível D43→RESET com resistor >= 220 Ω (ou corte RESET-EN) e Reset Control em Serial Command, testado só em KOEO (0 RPM)."));
        g.add(new Goal(when(idleGood >= 10), "Lenta no alvo", String.format(Tuner.BR, "%.0f / 10 s", Math.min(10, idleGood)) + (f != null && f.running() ? String.format(Tuner.BR, " · λ %.2f", f.afr / q.stoich) : ""), "Motor quente, sem tocar no pedal. Com o acerto ligado eu corrijo as células de lenta.").done(idleGood / 10));
        if (idleTime > 8) g.add(new Goal(idleSpark < 8 ? State.WARN : State.OK, "Avanço em marcha lenta", Math.round(idleSpark) + "° com o motor quente", idleSpark < 8 ? "Pouco avanço esquenta o motor e deixa a lenta fraca. Confira Spark Table 2 (" + opt("spark2Mode") + " por " + opt("spark2Algorithm") + "): desligue e zere advTable2 para restaurar 10–12°." : "Ponto normal para lenta."));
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
        if (q.itb) {
            g.add(new Goal(State.INFO, "Curva em uso no mapa ITB", ready ? "medida: " + join(curve) + " %" : solid + " de 5 pontos firmes", "Com a carga ITB ligada eu só comparo. Trocar a curva muda o sentido das linhas da VE: para usar outra, volte ao Stage A e monte o Stage B de novo."));
            return g;
        }
        Goal save = new Goal(ready ? State.INFO : State.TODO, "Curva para o mapa ITB", ready ? join(curve) + " %" : solid + " de 5 pontos firmes (mínimo 3)", "7.000 RPM fica acima do corte: é sempre uma âncora estimada. Pontos não medidos usam a tendência dos medidos.");
        if (ready) {
            try {
                // itbSwitchTps is always compared against mapped nlTpsPct2 whenever NL-TPS is enabled (both v3.0 and v3.1).
                Pedal pedal = Pedal.itbLoad(q.ecu);
                double[] stored = new double[6];
                for (int i = 0; i < 6; i++) stored[i] = Math.rint(pedal.map(curve[i]) * 2) / 2;
                want(save, "itbRpmBins", SwitchFinder.ANCHORS);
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

            // Fail-closed: Stage B assembly is blocked unconditionally on FW v3.0 (!caps.linearTps())
            if (!q.caps.linearTps()) {
                g.add(new Goal(State.WARN, "Montar o Stage B bloqueado no FW atual (" + q.caps.token + ")",
                        "Exige FW v3.1 (M52v3.1-LTPS-AVR)",
                        "No FW v3.0 a curva NL-TPS distorce os 9 limiares globais de TPS. Acerte a VE em Stage A (kPa) agora; monte o Stage B somente após atualizar para o FW v3.1 com TPS linear global."));
            } else {
                double[] knee = LOGGED_KNEE.clone();
                int fresh = 0;
                for (int i = 0; i < 5; i++) if (r[i].solid()) fresh++;
                if (fresh >= 3) for (int i = 0; i < 6; i++) knee[i] = r[i].tps;
                Goal b = new Goal(State.TODO, "Montar o Stage B com o seu Stage A",
                        fresh >= 3 ? "virada medida nesta sessão" : "virada dos seus logs de 22–27/12",
                        "Uso a VE medida em kPa, os alvos atuais e a virada " + join(knee).replace(" / ", "/") + "% de pedal. Todos os limiares globais permanecem lineares (FW v3.1); apenas itbSwitchTps vai mapeado. "
                                + (q.proven ? "Salve o tune antes e revise as tabelas antes de ligar o motor."
                                            : "Antes, ligue o motor uma vez: preciso conferir com a ECU que leio a tabela do jeito certo."));
                try {
                    double baro = q.last != null && q.last.baro > 60 ? q.last.baro : 92.0;
                    Pedal pedal = Pedal.curve(q.ecu);
                    Grid afr = new Grid(q.ecu.array("rpmBinsAFR"), q.ecu.array("loadBinsAFR"), q.ecu.table("afrTable"));
                    StageB s = new StageB(q.current, afr, SwitchFinder.ANCHORS, knee, pedal, baro);
                    want(b, "fuelLoadBins", s.ve.load);
                    want(b, "veTable", s.ve.v);
                    want(b, "loadBinsAFR", s.target.load);
                    want(b, "afrTable", s.target.v);
                    want(b, "itbRpmBins", SwitchFinder.ANCHORS);
                    want(b, "itbSwitchTps", s.switchTps);
                    want(b, "itbSwitchLoad", new double[] {50, 50, 50, 50, 50, 50});
                    want(b, "itbBaroSwitchPct", 90.0);
                    want(b, "itbBlendBand", 2.0);
                    want(b, "m52ItbIgnVvtEnable", "Disabled");
                    want(b, "m52NlTpsEnable", pedal == Pedal.LINEAR ? "Disabled" : "Enabled");
                    // FW v3.1 linear-TPS contract: keep all global TPS thresholds strictly linear!
                    want(b, "dfcoTPSThresh", 1.0);
                    want(b, "idleAdvTPS", 1.0);
                    want(b, "taeMinChange", 0.5);
                    want(b, "taeThresh", 20.0);
                    want(b, "egoTPSMax", 70.0);
                    want(b, "egoMAPMax", 78.0);
                    if (flatBaro()) {
                        want(b, "baroFuelBins", BARO_BINS.clone());
                        want(b, "baroFuelValues", DENSITY.clone());
                    }
                    want(b, "m52ItbLoadEnable", "Enabled");
                    if (q.proven) b.action = "Montar Stage B";
                } catch (Exception e) {
                    q.event(lastT, Tuner.Level.WARN, "Stage B indisponível: " + e.getMessage());
                }
                g.add(b);
            }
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

    /** True for any 8-point barometric curve that is flat at 100% (legacy [80..115] or [70..112]). */
    private boolean flatBaro() {
        try {
            if (!q.ecu.has("baroFuelBins") || !q.ecu.has("baroFuelValues")) return false;
            double[] x = q.ecu.array("baroFuelBins"), y = q.ecu.array("baroFuelValues");
            if (x.length != 8 || y.length != 8) return false;
            for (int i = 0; i < 8; i++) if (Math.abs(y[i] - 100.0) > 0.5) return false;
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    static final String[] REGIONS = {"Lenta", "Cruzeiro", "Carga parcial", "Carga alta"};

    static int regionFor(double r, double l, double y, boolean itb) {
        if (r < 600 || r > 6500 || y > 1.03) return -1;
        if (r <= 1100) return y <= .5 && y >= .28 ? 0 : -1;
        if (itb) {
            // Stage B: <= 50% SD (0.20..0.58 cruise, 0.58..0.90 part), 50..66% Part-Load ITB (region 2), >= 70% WOT (region 3)
            if (l >= 70.0) return r < 1700 ? -1 : 3;
            if (l > 50.0) return r < 1700 ? -1 : 2;
            if (r > 4600 && l < 46.0) return -1;
            return y < .2 ? -1 : y < .58 ? 1 : 2;
        }
        if (r < 1700 && y >= .7 || r > 4600 && y < .85) return -1;
        return y < .2 ? -1 : y < .58 ? 1 : y < .85 ? 2 : 3;
    }

    int region(int k) {
        double r = q.base.rpm[k % q.base.cols()], l = q.base.load[k / q.base.cols()], y = q.ratio(l);
        if (k < beyond.length && beyond[k] && q.learner.seconds[k] < .15) return -1;
        return regionFor(r, l, y, q.itb);
    }

    private boolean askable(int k) {
        return q.trackMode || region(k) < 3 && (q.base.rpm[k % q.base.cols()] <= 3600 || q.ratio(q.base.load[k / q.base.cols()]) < .7);
    }

    boolean ready(int k) {
        double e = q.learner.error(k, q.current.cell(k));
        double sd = q.learner.sd(k);
        return q.learner.settled(k, q.current.cell(k))
                || region(k) == 3 && q.learner.uncensoredSeconds[k] >= 1 && sd <= .03 && e < 0 && e > -.12;
    }

    int[] progress(int region) {
        int ok = 0, seen = 0, all = 0;
        for (int k = 0; k < q.base.size(); k++) if (region(k) == region) {
            if (region == 0 && q.learner.seconds[k] < .3) continue;
            all++;
            if (q.learner.seconds[k] >= .5) seen++;
            if (ready(k)) ok++;
        }
        return new int[] {ok, seen, all};
    }

    void clearTarget() { target = -1; }

    int next() {
        Frame f = q.last;
        if (f == null || !f.running()) return target = -1;
        int n = q.base.size(), c = q.base.cols(), here = q.base.nearest(f.rpm, f.load), best = -1;
        int rf = q.regionFocus;
        if (later.length != n) {
            later = new double[n];
            java.util.Arrays.fill(later, -1e9);
            beyond = new boolean[n];
            target = -1;
        }
        if (target >= 0 && (rf >= 0 && region(target) != rf || !askable(target))) target = -1;
        if (target >= 0) {
            boolean shut = f.tps < 1.5 && (f.overrun() || q.base.load[target / c] < f.load - 1.5) && Math.abs(q.base.rpm[target % c] - f.rpm) < .1 * f.rpm + 60;
            boolean far = Math.hypot(target % c - here % c, target / c - here / c) > 4;
            if (!shut) shutSince = f.t;
            if (!far) farSince = f.t;
            if (ready(target) || q.limited(target)) target = -1;
            else if (f.t - shutSince > 2.5) {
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
            if (z < 0 || !askable(k) || later[k] > f.t || q.limited(k) || ready(k)) continue;
            if (rf >= 0 && z != rf) continue;
            if (z == 0 && k != here && (rf != 0 || region(here) == 0)) continue;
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
        g.add(new Goal(q.live() ? State.OK : State.TODO, "Acerto ao vivo", q.live() ? "gravando em RAM · " + q.writes + " atualizações" : q.armed ? "em pausa: " + q.hold : "desligado", "Correção máxima de ±8% por base. Burn só pelo botão, parado. Desfazer volta ao início. Tecla ESPAÇO desarma e cancela fila de Burn."));
        double[] need = {.8, .7, .6, .5};
        for (int i = 0; i < 4; i++) {
            int[] p = progress(i);
            g.add(new Goal(p[2] > 0 && p[0] >= need[i] * p[2] ? State.OK : State.TODO, REGIONS[i], p[0] + " de " + p[2] + " células prontas · " + p[1] + " visitadas", i == 3 ? q.trackMode ? "Modo pista ligado: guio também para carga alta. Só retiro combustível onde medi com o pedal no fundo." : "Na rua eu não peço carga alta. Se ela acontecer, acrescento combustível se faltar e nunca retiro." : "Pronta = medida sem saturação por 1 segundo ou mais e a até 2,4% do alvo.").done(p[2] == 0 ? 0 : p[0] / (need[i] * p[2])));
        }
        int limit = q.atLimit();
        if (limit > 0) g.add(new Goal(State.WARN, "Células no limite de ±8%", limit + " pedem mais correção", "Pare o carro, confira o mapa e toque em Gravar na ECU (Burn) para continuar a partir daqui."));
        double rail = 0;
        int where = -1;
        for (int k = 0; k < q.base.size(); k++) if (q.learner.lean[k] > rail) {
            rail = q.learner.lean[k];
            where = k;
        }
        if (cappedRpm > 0) g.add(new Goal(State.WARN, "Injetores no limite", "desde " + (int) cappedRpm + " RPM", "Acima daí o pulso é cortado em " + num(q.dutyLimit) + "% e a VE não manda mais. Em dia frio ou no litoral a mistura empobrece. Proibido WOT nessas condições até migrar para EV14."));
        if (rail >= .8) g.add(new Goal(State.WARN, "Buraco pobre", String.format(Tuner.BR, "%d RPM / %d · %.0f s no limite da sonda", (int) q.base.rpm[where % q.base.cols()], (int) q.base.load[where / q.base.cols()], rail), "A sonda satura (Tobit) e filtros comuns descartam essas leituras. Aqui elas empurram a VE para cima sem marcar a célula como pronta."));
        return g;
    }

    private List<Goal> closedLoop() {
        List<Goal> g = new ArrayList<>();
        boolean on = "PID".equals(opt("egoAlgorithm")) && val("egoLimit") > 0;
        Goal set = new Goal(when(on && val("egoLimit") == 10 && val("egoCount") == 8 && val("egoKD") == 0 && val("ego_max_afr") <= 15.8 && val("egoMAPMax") <= 78),
                "Correção da sonda",
                opt("egoAlgorithm") + " · autoridade " + num(val("egoLimit")) + "% · passo " + num(val("egoCount")) + " · máx " + num(val("ego_max_afr")) + " AFR",
                "Depois da VE pronta: PID (D=0), 8 eventos, ±10%, 10,8–15,8 AFR (0,735–1,075 λ), acima de 1.000 RPM, abaixo de 70% TPS e 78 kPa MAP.");
        want(set, "egoAlgorithm", "PID");
        want(set, "egoCount", 8.0);
        want(set, "egoLimit", 10.0);
        want(set, "egoKD", 0.0);
        want(set, "ego_min_afr", 10.8);
        want(set, "ego_min_lambda", 0.735);
        want(set, "ego_max_afr", 15.8);
        want(set, "ego_max_lambda", 1.075);
        want(set, "egoRPM", 1000.0);
        want(set, "egoTPSMax", 70.0);
        want(set, "egoMAPMax", 78.0);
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
            stabs.clear();
            stabOffVe = 0;
        }
        transientTune = now;
        boolean none = !xtau && sum == 0, both = xtau && sum > 0;
        boolean xtauOk = q.caps.xtauSupported();
        Goal how = new Goal(none || both || (xtau && !xtauOk) ? State.WARN : State.OK, "Enriquecimento de aceleração",
                none ? "X-Tau desligado E tabela zerada"
                     : both ? "X-Tau + tabela TPS somando"
                     : xtau ? (xtauOk ? "X-Tau" : "X-Tau ativo em AVR (desligue!)")
                     : "tabela TPS · " + num(time) + " ms" + (xtauOk ? "" : " (X-Tau reservado ao STM32)"),
                none ? "Sem nenhum dos dois o motor empobrece a cada pisada. Use a tabela TPS."
                     : !xtauOk ? "No ATmega2560 o X-Tau fica permanentemente OFF (orçamento de ciclos/CPU). Use a tabela TPS baseada em TPSdot; X-Tau só é liberado no STM32 rev 3.0."
                     : "Use um método só. X-Tau calcula o filme de etanol no duto: teste, compare as pisadas e fique com o melhor.");
        if (rates.length > 0 && q.ecu.has("m52XTauEnable")) {
            if (!xtauOk) {
                // AVR lock: NEVER offer "Testar X-Tau", but ALWAYS preserve the exit path ("Voltar à tabela TPS") when xtau == true (including both == true)
                if (xtau) {
                    want(how, "m52XTauEnable", "Disabled");
                    if (sum == 0 && table.length == rates.length) want(how, "taeRates", table.clone());
                    how.action = "Voltar à tabela TPS";
                } else if (none && table.length == rates.length) {
                    want(how, "taeRates", table.clone());
                    how.action = "Restaurar tabela TPS";
                }
            } else {
                boolean back = xtau && !both && table.length == rates.length;
                want(how, "taeRates", back ? table.clone() : new double[rates.length]);
                want(how, "m52XTauEnable", back ? "Disabled" : "Enabled");
                how.action = back ? "Voltar à tabela TPS" : both ? "Zerar a tabela TPS" : "Testar X-Tau";
            }
        }
        g.add(how);

        int n = stabs.size();
        double peak = middle(0), lean = middle(1), rich = middle(2);
        boolean short_ = lean > .15, over = !short_ && rich > .3;
        String stabVal = n > 0 ? String.format(Tuner.BR, "%s · %.2f s pobre (pico %+.2f λ) · %.2f s rica", n == 1 ? "1 medida" : n + " medidas", lean, peak, rich)
            : stabOffVe > 0 ? stabOffVe + " descartada(s): VE fora do alvo" : "nenhuma medida ainda";
        String stabHint = n < 4 ? (stabOffVe > 0 ? "A mistura estava fora do alvo antes ou depois da pisada (erro na VE). Acerte a VE nessa faixa primeiro e repita quatro pisadas rápidas de 5 para 25% perto de 2.000 RPM."
            : "Motor quente, 2ª ou 3ª, perto de 2.000 RPM: abra de 5 para 25% num golpe só e segure um segundo. Preciso de quatro.")
            : short_ ? "Falta combustível na abertura: a meta é até 0,15 s pobre. Eu aumento um passo, você repete as quatro pisadas e eu meço de novo." : over ? "Sobra combustível na abertura. Eu tiro um passo e você repete as pisadas." : "Abre sem buraco. Se ainda sentir tranco, o caminho é a curva do pedal, não o combustível.";
        Goal stab = new Goal(n < 4 ? State.TODO : short_ || over ? State.WARN : State.OK, "Pisadas rápidas", stabVal, stabHint).done(n / 4.0);
        if (n >= 4 && (short_ || over) && !both && !none) {
            if (xtau && xtauOk && puddle.length > 0) {
                double[] next = puddle.clone();
                for (int i = 0; i < next.length; i++) next[i] = Math.min(60, Math.rint(next[i] * (short_ ? 1.2 : .85)));
                want(stab, "xtauPuddleFrac", next);
            } else if (!xtau && !Double.isNaN(time) && rates.length == 4) {
                double[] next = rates.clone();
                if (short_) {
                    if (time < 100) {
                        want(stab, "aeTime", 100.0);
                        for (int i = 2; i < 4; i++) next[i] = Math.rint(Math.max(next[1], next[i] / Math.sqrt(100 / Math.max(10, time))));
                    } else if (middle(3) > .05 && time < 250) want(stab, "aeTime", Math.min(250, time + 50));
                    else {
                        if (rich > .25 && time > 60) want(stab, "aeTime", Math.max(60, time - 30));
                        for (int i = 0; i < 4; i++) next[i] = Math.min(i == 0 ? Math.max(30, rates[0]) : 250, Math.rint(next[i] * (lean > .22 ? 1.5 : 1.25) + 3));
                    }
                } else for (int i = 0; i < 4; i++) next[i] = Math.rint(next[i] * .85);
                want(stab, "taeRates", next);
            }
            if (!stab.changes.isEmpty()) stab.action = short_ ? "Dar mais um passo" : "Tirar um passo";
        }
        g.add(stab);
        String spark = sparkCheck();
        g.add(new Goal(spark.isEmpty() ? State.OK : State.WARN, "Ponto em carga alta ≤ 28°", spark.isEmpty() ? "tabela e interpolação dentro do teto" : spark, "Teto do projeto a partir de min(70, 0,85×Baro) até hardRevLim, somando Spark Table 2 se ativa. Detonação na ECU: " + opt("knock_mode") + "."));
        g.add(new Goal(cuts > 0 ? State.OK : State.INFO, "Corte em desaceleração", (cuts > 0 ? cuts + " visto(s) com pulso zero" : "ainda não visto") + " · " + opt("dfcoEnabled") + ", mínimo " + num(val("dfcoMinCLT")) + " °C", "Solte o pedal acima de 2.500 RPM: o pulso vai a zero e volta sem tranco."));
        return g;
    }

    /** Checks interpolated advTable1 (+ advTable2 when spark2Mode == Added) from min(70, floor(0.85*baro)) to min(7000, hardRevLim). */
    private String sparkCheck() {
        try {
            if (!q.ecu.has("advTable1")) return "";
            double[][] a = q.ecu.table("advTable1");
            double[][] biased = new double[a.length][a[0].length];
            for (int j = 0; j < a.length; j++) for (int i = 0; i < a[j].length; i++) biased[j][i] = a[j][i] + 40;
            Grid s = new Grid(q.ecu.array("rpmBins2"), q.ecu.array("mapBins1"), biased);

            Grid s2 = null;
            String s2m = opt("spark2Mode");
            boolean s2Active = !s2m.isEmpty() && !"Off".equals(s2m) && !"?".equals(s2m);
            if (s2Active && q.ecu.has("advTable2") && q.ecu.has("mapBins2")) {
                double[][] a2 = q.ecu.table("advTable2");
                double[][] b2 = new double[a2.length][a2[0].length];
                for (int j = 0; j < a2.length; j++) for (int i = 0; i < a2[j].length; i++) b2[j][i] = a2[j][i] + 40;
                double[] r2 = q.ecu.has("rpmBins3") ? q.ecu.array("rpmBins3") : q.ecu.array("rpmBins2");
                s2 = new Grid(r2, q.ecu.array("mapBins2"), b2);
            }

            double baro = q.last != null && q.last.baro > 60 ? q.last.baro : 92.0;
            double hr = val("hardRevLim");
            int rpmMax = (int) Math.min(7000, Double.isFinite(hr) && hr >= 2000 ? hr : 6800);
            boolean hybrid = q.itb && "Enabled".equals(opt("m52ItbIgnVvtEnable"));
            int loadMin = hybrid ? 47 : Math.min(70, (int) Math.floor(0.85 * baro));

            int worst = 0, r = 0, l = 0;
            for (int load = loadMin; load <= 100; load++) {
                for (int rpm = 1000; rpm <= rpmMax; rpm += 50) {
                    int v = s.q8(rpm, load) - 40;
                    if (s2 != null) {
                        if ("Added".equals(s2m)) {
                            int addMax = 0;
                            for (int j = 0; j < s2.rows(); j++) {
                                if (s2.load[j] >= 50.0) addMax = Math.max(addMax, s2.q8(rpm, s2.load[j]) - 40);
                            }
                            v += addMax;
                        } else if ("Multiplied %".equals(s2m)) {
                            int pctMax = 100;
                            for (int j = 0; j < s2.rows(); j++) {
                                if (s2.load[j] >= 50.0) pctMax = Math.max(pctMax, s2.q8(rpm, s2.load[j]) - 40);
                            }
                            v = (int) Math.round(v * (pctMax / 100.0));
                        } else {
                            // Switched secondary table: worst of table 1 or table 2 at this load/RPM
                            v = Math.max(v, s2.q8(rpm, load) - 40);
                        }
                    }
                    if (v > worst) {
                        worst = v;
                        r = rpm;
                        l = load;
                    }
                }
            }
            return worst > 28 ? worst + "° a " + r + " RPM / " + l : "";
        } catch (Exception e) {
            return "não consegui conferir";
        }
    }
}
