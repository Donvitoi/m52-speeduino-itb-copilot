package m52copilot;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Live session: verifies that the table on screen is the one the ECU runs, learns, and (only when armed) writes small bounded steps to
 * RAM through TunerStudio. It never burns.
 */
final class Tuner {
    static final double AUTHORITY = .08;        // project rule: +-8 % of VE per accepted base
    static final double STEP = .03, INTERVAL = 2.0;
    static final Locale BR = new Locale("pt", "BR");

    enum Level { INFO, WARN, STOP }

    static final class Event {
        final double t;
        final Level level;
        final String text;

        Event(double t, Level level, String text) {
            this.t = t;
            this.level = level;
            this.text = text;
        }
    }

    final Ecu ecu;
    final double stoich, dutyLimit;
    Grid base, current;
    Learner learner;
    final SwitchFinder knee = new SwitchFinder();
    boolean armed, verified, itb;
    boolean trackMode;                          // off: never asks for high load, and there it may add fuel but never remove it
    String hold = "Aguardando dados";           // why writing is paused, empty when free to write
    Frame last;
    int writes, reboots, syncLosses, foreign;
    double maxClt = -99, leanSeconds;
    final List<Event> events = new ArrayList<>();
    int[] changed;                              // times each cell was written in this session

    private final ArrayDeque<Boolean> match = new ArrayDeque<>();
    private double lastWrite = -99, holdUntil = -99, leanSince = -1, lastCheck = -99, foreignAt = -99, settle = -99;
    private boolean hot, leanSaid;
    boolean proven;                             // VE1 showed that tables are read the right way round, and no other way fits
    private final List<Frame> doubt = new ArrayList<>();
    private double railTime, stuck, pinned, warm;

    Tuner(Ecu ecu) throws Exception {
        this.ecu = ecu;
        base = read();
        current = base;
        stoich = ecu.has("stoich") ? ecu.scalar("stoich") : 14.7;
        dutyLimit = ecu.has("dutyLim") ? ecu.scalar("dutyLim") : 100;
        restart(base, 0);
        reloadSettings();
    }

    /** Starts learning from zero on this table. */
    private void restart(Grid now, double t) {
        base = now;
        current = now;
        learner = new Learner(now, stoich);
        learner.warm = warm;
        changed = new int[now.size()];
        recheck(t, 1.2);
    }

    /** The next records must prove again that the ECU runs {@link #current}. */
    private void recheck(double t, double wait) {
        match.clear();
        doubt.clear();
        verified = false;
        settle = t + wait;
    }

    Grid read() throws Exception { return new Grid(ecu.array("rpmBins"), ecu.array("fuelLoadBins"), ecu.table("veTable")); }

    void reloadSettings() throws Exception {
        boolean hybrid = ecu.has("m52ItbLoadEnable") && "Enabled".equals(ecu.option("m52ItbLoadEnable"));
        if (hybrid != itb && last != null) {
            restart(read(), last.t);
            if (armed) disarm(last.t, "A carga mudou entre kPa e % ITB. Acerto desligado.");
        }
        itb = hybrid;
        knee.pedal = Pedal.of(ecu);
        learner.warm = warm = ecu.has("ego_sdelay") ? ecu.scalar("ego_sdelay") : 0;
    }

    /** Manifold pressure as a share of Baro on a load row. Hybrid load reads 50 where MAP reaches 90 % of Baro. */
    double ratio(double load) { return itb ? load <= 50 ? load * .018 : 1 : load / (last != null && last.baro > 60 ? last.baro : 92); }

    void event(double t, Level level, String text) {
        if (!events.isEmpty() && events.get(events.size() - 1).text.equals(text) && t - events.get(events.size() - 1).t < 20) return;
        events.add(new Event(t, level, text));
        if (events.size() > 400) events.remove(0);
    }

    boolean live() { return armed && hold.isEmpty(); }

    /** Processes one record; returns an event text that deserves the operator's ear, or null. */
    String offer(Frame f) {
        String say = guard(f);
        verify(f);
        maxClt = Math.max(maxClt, f.clt);
        boolean used = learner.offer(f, dutyLimit);
        // Steady driving with the sensor pinned lean: a hole in the map that filters based on "valid AFR" never show.
        railTime = used && f.afr / stoich >= Learner.RAIL ? railTime + (last == null ? 0 : Math.min(.2, f.t - last.t)) : 0;
        if (railTime > 1 && pinned < 20 && stuck < 1) {
            event(f.t, Level.WARN, String.format(BR, "Buraco pobre no mapa: sonda no limite a %d RPM / %d %s.", Math.round(f.rpm / 100) * 100, Math.round(f.load), itb ? "%" : "kPa"));
            railTime = -4;
        }
        knee.offer(f);
        last = f;
        if (ecu.online() && f.t - lastCheck > 1.0) {
            lastCheck = f.t;
            refresh(f.t);
        }
        if (live() && f.t - lastWrite >= INTERVAL) {
            try {
                write(f.t);
            } catch (Exception e) {
                disarm(f.t, "Não consegui gravar na RAM: " + e.getMessage());
                say = "Acerto desligado. Falha de gravação.";
            }
        }
        return say;
    }

    private String guard(Frame f) {
        String say = null, h = "";
        if (last != null) {
            if (f.secl < last.secl - 1 && !(last.secl >= 250 && f.secl <= 6)) {
                reboots++;
                verified = false;
                match.clear();
                settle = f.t + 1;
                boolean was = armed;
                armed = false;
                event(f.t, Level.STOP, "A ECU reiniciou" + (last.running() ? " com o motor a " + Math.round(last.rpm) + " RPM" : "") + ". O que não estava gravado em Burn se perdeu na ECU.");
                say = was ? "A central reiniciou. Acerto desligado." : "A central reiniciou.";
            }
            if (f.syncLoss != last.syncLoss && f.syncLoss != 0) {
                syncLosses++;
                holdUntil = f.t + 3;
                if (last.running() && f.running()) event(f.t, Level.WARN, "Perda de sincronismo a " + Math.round(f.rpm) + " RPM (contador em " + Math.round(f.syncLoss) + ").");
            }
            if (f.t - last.t > 1.5) holdUntil = Math.max(holdUntil, f.t + 1);
        }
        if (f.clt >= 103) {
            if (!hot) {
                event(f.t, Level.STOP, "Água a " + Math.round(f.clt) + " °C. Pare em segurança e desligue o motor.");
                say = "Temperatura crítica. Pare com segurança e desligue o motor.";
            }
            hot = true;
        } else if (hot && f.clt < 98) hot = false;
        double lambda = f.afr / stoich, goal = f.target / stoich, dt = last == null ? 0 : Math.max(0, Math.min(.2, f.t - last.t));
        // A sensor that dies inside its range looks like a perfectly steady engine, and one pinned lean like an endless hole in the map.
        stuck = last != null && f.running() && f.afr == last.afr && lambda < Learner.RAIL ? stuck + dt : 0;
        pinned = lambda < Learner.RAIL ? 0 : f.running() && !f.dfco && !f.overrun() && f.pw > 1.15 ? pinned + dt : pinned;
        if (stuck >= 3 && stuck - dt < 3 || pinned >= 20 && pinned - dt < 20) {
            event(f.t, Level.STOP, stuck >= 3 ? String.format(BR, "A sonda está parada em λ %.2f. Confira o sensor e o cabo antes de confiar no mapa.", lambda) : "Sonda no limite pobre por 20 s seguidos: ou ela falhou ou falta combustível de verdade. Alivie e confira.");
            say = stuck >= 3 ? "A sonda parou de responder." : "Sonda no limite pobre. Alivie o pé.";
            if (armed) say += " Acerto desligado.";
            armed = false;
        }
        // Sustained lean mixture under load is the one condition that hurts quickly: say it at once.
        boolean lean = f.running() && stuck < 1 && !f.dfco && !f.hard && f.pressureRatio() >= .85 && f.tps >= 15 && f.pw > 1.3 && Math.abs(f.ae - 100) <= 1 && lambda > goal + .10;
        if (!lean) {
            leanSince = -1;
            leanSaid = false;
        }
        else {
            if (leanSince < 0) leanSince = f.t;
            leanSeconds += dt;
            if (f.t - leanSince >= .8 && !leanSaid) {
                leanSaid = true;
                event(f.t, Level.WARN, String.format(BR, "Pobre em carga: λ %.2f para alvo %.2f a %d RPM / %d %s.", lambda, goal, Math.round(f.rpm), Math.round(f.load), itb ? "%" : "kPa"));
                if (say == null) say = "Mistura pobre em carga. Alivie o pé.";
            }
        }
        if (!f.running()) h = "Motor parado";
        else if (hot || f.clt >= 100) h = "Água a " + Math.round(f.clt) + " °C: aprendizado em pausa";
        else if (f.volt < 11.5 || f.volt > 15.8) h = String.format(BR, "Tensão em %.1f V", f.volt);
        else if (!f.sync) h = "Sem sincronismo";
        else if (stuck > 1) h = "Sonda parada: a leitura não varia";
        else if (pinned >= 20) h = "Sonda no limite pobre há mais de 20 s";
        else if (f.t < holdUntil) h = "Retomando após interrupção";
        else if (!verified) h = f.t < settle || match.size() < 10 ? "Conferindo a tabela" : "A VE da ECU não confere com a do TunerStudio";
        else if (!proven) h = "Conferindo a tabela: varie um pouco o giro";
        hold = h;
        return say;
    }

    /** The ECU reports the VE it used (VE1). It must equal our own firmware-exact lookup, otherwise we would be tuning another map. */
    private void verify(Frame f) {
        if (!f.running() || f.rpm < current.rpm[0] || f.t < settle) return;        // beyond the other edges the firmware uses the border value, and so does q8
        match.addLast(Math.abs(current.q8(f.rpm, f.load) - f.ve1) <= 1);
        if (match.size() > 30) match.removeFirst();
        int ok = 0;
        for (boolean b : match) if (b) ok++;
        if (match.size() >= 10) verified = ok >= .85 * match.size();
        else if (match.size() - ok > 3) verified = false;       // right after a write the last proof stands until the ECU contradicts it
        if (proven) return;
        Frame p = doubt.isEmpty() ? null : doubt.get(doubt.size() - 1);
        if (p != null && Math.abs(f.rpm - p.rpm) < 40 && Math.abs(f.load - p.load) < 2) return;        // the same point again says nothing new
        doubt.add(f);
        if (doubt.size() < ecu.points()) return;
        try {
            int way = ecu.orient(doubt);
            if (way == 2) restart(read(), f.t);
            proven = way == 1 && verified;
            if (way != 0 || doubt.size() > 150) doubt.clear();
        } catch (Exception e) {
            event(f.t, Level.WARN, "Não li a tabela VE: " + e.getMessage());
            doubt.clear();
        }
    }

    /** Follows edits made elsewhere (by hand, another tune, VE Analyze Live). While armed, repeated edits switch the Co-Pilot off. */
    void refresh(double t) {
        try {
            Grid now = read();
            boolean axes = now.sameAxes(current);
            if (axes && now.same(current.v)) return;
            if (!axes) {
                restart(now, t);
                if (armed) disarm(t, "Os eixos da VE mudaram. Acerto desligado.");
                else event(t, Level.INFO, "VE com eixos novos: comecei a leitura de novo.");
                return;
            }
            learner.rebase(now);
            base = now;
            current = now;
            recheck(t, 1.2);
            if (!armed) return;
            foreign = t - foreignAt < 60 ? foreign + 1 : 1;
            foreignAt = t;
            if (foreign >= 3) disarm(t, "Outra ferramenta está mudando a VE. Desligue o VE Analyze Live e ligue de novo.");
            else event(t, Level.WARN, "A VE foi editada por fora. Refiz a base com os valores atuais.");
        } catch (Exception e) {
            if (armed) disarm(t, "Perdi o acesso à tabela VE: " + e.getMessage());
        }
    }

    void arm(double t) throws Exception {
        refresh(t);
        armed = true;
        foreign = 0;
        event(t, Level.INFO, "Acerto ao vivo ligado: até ±8% por célula, só em RAM.");
    }

    void disarm(double t, String why) {
        armed = false;
        event(t, Level.WARN, why);
    }

    /** Highest and lowest whole VE a cell may reach from this base; rounding never adds to the +-8 %. */
    private double top(int k) { return Math.floor(base.cell(k) * (1 + AUTHORITY) + 1e-9); }

    private double bottom(int k) { return Math.ceil(base.cell(k) * (1 - AUTHORITY) - 1e-9); }

    /** Desired value of a cell within authority, or its current value when evidence is not good enough. */
    double wanted(int k) {
        double now = current.cell(k), start = base.cell(k), sd = learner.sd(k), target = start * (1 + learner.x[k]);
        boolean high = ratio(base.load[k / base.cols()]) >= .84;
        if (high) target = Math.max(target, start * (1 + learner.thirst[k]));       // full throttle decides, not the average
        if (target > now) {
            if (sd > .045 || learner.seconds[k] < .5) return now;
            return Math.max(now, Math.min(top(k), target));
        }
        // Removing fuel needs more proof than adding it, and at high load the operator must allow it.
        if (sd > .03 || learner.seconds[k] < (learner.visits[k] < 2 ? 4 : 2)) return now;
        // With MAP as load the top rows are shared by part and full throttle: only full throttle may take fuel out of them.
        if (high && (!trackMode || !itb && learner.wide[k] < 1)) return now;
        return Math.min(now, Math.max(bottom(k), target));
    }

    private void write(double t) throws Exception {
        Grid seen = read();
        if (!seen.sameAxes(current) || !seen.same(current.v)) {        // never overwrite an edit made elsewhere since the last check
            refresh(t);
            return;
        }
        double[][] v = Grid.copy(current.v);
        int n = 0, c = base.cols();
        for (int k = 0; k < base.size(); k++) {
            double now = current.cell(k), d = wanted(k) - now, limit = Math.max(1, STEP * now);
            d = Math.max(-limit, Math.min(limit, d));
            double next = Math.max(1, Math.min(255, Math.rint(now + d)));
            if (Math.abs(d) < .6 || next == now) continue;
            v[k / c][k % c] = next;
            n++;
        }
        if (n == 0) return;
        Grid back = store(v);
        for (int k = 0; k < base.size(); k++) if (v[k / c][k % c] != current.cell(k)) changed[k]++;
        current = back;
        lastWrite = t;
        writes++;
        match.clear();
        settle = t + .6;
    }

    /** Sends the table and waits until TunerStudio shows exactly what was sent. */
    private Grid store(double[][] v) throws Exception {
        ecu.setTable("veTable", v);
        Grid back = read();
        for (int i = 0; i < 12 && !back.same(v); i++) {
            Thread.sleep(40);
            back = read();
        }
        if (back.same(v)) return back;
        current = back;
        throw new IllegalStateException("a tabela lida de volta é diferente da enviada");
    }

    /** Puts back the table that was in RAM when this base was accepted. */
    void undo(double t) throws Exception {
        armed = false;
        if (!read().sameAxes(base)) throw new IllegalStateException("o mapa aberto tem outros eixos");
        current = store(base.v);
        recheck(t, 1);
        event(t, Level.INFO, "VE restaurada para o início da sessão.");
    }

    /** Operator, parked, accepts the current map; the next +-8 % start from here. Still only RAM: Burn stays a TunerStudio action. */
    void accept(double t) {
        learner.rebase(current);
        base = current;
        event(t, Level.INFO, "Mapa aceito como nova base. Faça Burn no TunerStudio, parado, se quiser guardar.");
    }

    /** Cell that the corrections left standing out most from its neighbours, at least 6 % and more than before; -1 when the surface is as even as it was. */
    int spike() {
        int worst = -1, c = base.cols(), n = base.size();
        double top = .02;
        for (int k = 0; k < n; k++) {
            if (current.cell(k) == base.cell(k)) continue;
            double now = 0, was = 0;
            int m = 0;
            for (int z : new int[] {k - c, k + c, k % c > 0 ? k - 1 : -1, k % c < c - 1 ? k + 1 : -1}) if (z >= 0 && z < n) {
                now += current.cell(z);
                was += base.cell(z);
                m++;
            }
            double out = Math.abs(current.cell(k) * m / now - 1), more = out - Math.abs(base.cell(k) * m / was - 1);
            if (out > .06 && more > top) {
                top = more;
                worst = k;
            }
        }
        return worst;
    }

    int pending() {
        int n = 0;
        for (int k = 0; k < base.size(); k++) if (Math.abs(wanted(k) - current.cell(k)) >= .6) n++;
        return n;
    }

    /** Reached the +-8 % limit but still asks for more in the same direction: only a new base lets it continue. */
    boolean limited(int k) {
        double now = current.cell(k), more = base.cell(k) * (1 + learner.x[k]) - now, slack = Math.max(.6, .015 * now);
        return learner.sd(k) < .045 && (now >= top(k) && more > slack || now <= bottom(k) && more < -slack);
    }

    int atLimit() {
        int n = 0;
        for (int k = 0; k < base.size(); k++) if (limited(k)) n++;
        return n;
    }
}
