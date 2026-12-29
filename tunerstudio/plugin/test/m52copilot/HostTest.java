package m52copilot;

import com.efiAnalytics.plugin.ecu.ControllerAccess;
import com.efiAnalytics.plugin.ecu.ControllerException;
import com.efiAnalytics.plugin.ecu.ControllerParameter;
import com.efiAnalytics.plugin.ecu.ControllerParameterChangeListener;
import com.efiAnalytics.plugin.ecu.MathException;
import com.efiAnalytics.plugin.ecu.OutputChannel;
import com.efiAnalytics.plugin.ecu.OutputChannelClient;
import com.efiAnalytics.plugin.ecu.servers.ControllerParameterServer;
import com.efiAnalytics.plugin.ecu.servers.OnlineExecution;
import com.efiAnalytics.plugin.ecu.servers.OutputChannelServer;
import java.awt.Graphics2D;
import java.awt.image.BufferedImage;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.swing.SwingUtilities;

/**
 * Loads the real plugin class into a stand-in for TunerStudio built on the published plugin interface, with the virtual engine behind it.
 * It proves the wiring (channels, table orientation, threads, read-back, undo, close and reopen). It is not TunerStudio itself.
 */
public final class HostTest {
    private static int failures, checks;

    private static void check(String what, boolean ok, Object detail) {
        checks++;
        if (!ok) failures++;
        System.out.println((ok ? "ok    " : "FALHA ") + what + "  [" + detail + "]");
    }

    /** What TunerStudio does for a plugin: a parameter store in user units and a thread that publishes one value per channel. */
    private static final class Host implements ControllerParameterServer, OutputChannelServer {
        final Simulator engine;
        final Map<String, List<OutputChannelClient>> clients = new LinkedHashMap<>();
        final List<String> channels = new ArrayList<>();
        int layout, burns, updates, offThread;
        volatile long burnPendingUntilNs;
        volatile boolean pulseBurnPending = true;
        volatile boolean run = true, silent, still, refuse, changesOnly, online = true, math = true;
        volatile int refuseAfter = -1;          // refuses one write after this many
        volatile long now = 1;
        String drop = "", deaf = "";            // a channel or parameter that does not exist; a parameter that ignores writes
        private final double[] sent = new double[40];

        Host(long seed) {
            Grid g = Simulator.practiceMap();
            engine = new Simulator(g, Simulator.hidden(g, seed), seed);
            for (String[] c : Frame.CHANNELS) channels.add(c[0].equals("coolant") || c[0].equals("iat") ? c[0] + "Raw" : c[0]);
            channels.add("coolant");
            channels.add("boost");
            Arrays.fill(sent, Double.NaN);
            TsEcu.clock = () -> now;
            Thread t = new Thread(this::publish, "comm");
            t.setDaemon(true);
            t.start();
        }

        private void publish() {
            while (run) {
                try {
                    Thread.sleep(4);
                } catch (InterruptedException e) {
                    return;
                }
                now += 66_000_000L;
                if (silent) continue;
                Frame f;
                synchronized (engine) { f = engine.next(.066); }
                if (still) {
                    f.rpm = 0;
                    f.map = 92;
                    f.tps = 0;
                    f.load = 92;
                    f.pw = 0;
                }
                boolean bp = f.burnPending || System.nanoTime() < burnPendingUntilNs;
                double[] v = {f.rpm, f.map, f.baro, f.tps, f.load, f.afr, f.target, f.ego, f.ve1, f.pw, f.ae, f.wue, f.clt + 40, f.iat + 40, f.volt, f.duty, f.advance, f.vvt, f.secl, f.syncLoss, f.engine, f.flags, f.dfco ? 1 : 0, f.sync ? 1 : 0, f.hard ? 1 : 0, f.flags2, bp ? 1 : 0, f.clt * 1.8 + 32, 0};
                for (int i = 0; i < channels.size(); i++) {
                    if (changesOnly && v[i] == sent[i]) continue;
                    sent[i] = v[i];
                    List<OutputChannelClient> to;
                    synchronized (clients) { to = new ArrayList<>(clients.getOrDefault(channels.get(i), Collections.emptyList())); }
                    for (OutputChannelClient c : to) c.setCurrentOutputChannelValue(channels.get(i), v[i]);
                    now += 20_000L;
                }
            }
        }

        private double[][] turned(double[][] a) {
            if (layout == 0) return Grid.copy(a);
            double[][] t = new double[a[0].length][a.length];
            for (int i = 0; i < a.length; i++) for (int j = 0; j < a[0].length; j++) t[j][i] = a[i][j];
            return t;
        }

        @Override public String[] getParameterNames(String ecu) {
            List<String> n = new ArrayList<>(engine.tune.keySet());
            n.remove(drop);
            return n.toArray(new String[0]);
        }

        @Override public ControllerParameter getControllerParameter(String ecu, String name) throws ControllerException {
            Object v;
            synchronized (engine) { v = engine.tune.get(name); }
            if (v == null) throw new ControllerException("Unknown parameter " + name);
            ControllerParameter p = new ControllerParameter();
            if (v instanceof double[][]) p.setArrayValues(turned((double[][]) v));
            else if (v instanceof double[]) {
                double[] a = (double[]) v;
                double[][] t = new double[a.length][1];
                for (int i = 0; i < a.length; i++) t[i][0] = a[i];
                p.setArrayValues(t);
            } else if (v instanceof Double) p.setScalarValue((Double) v);
            else {
                p.setStringValue("\"" + v + "\"");
                p.setOptionDescriptions(new ArrayList<>(Arrays.asList("\"Disabled\"", "\"Enabled\"", "\"Off\"", "\"PID\"", "\"" + v + "\"")));
            }
            return p;
        }

        private void seen(String name) throws ControllerException {
            updates++;
            if (!SwingUtilities.isEventDispatchThread()) offThread++;
            if (refuse || refuseAfter == 0) {
                refuseAfter = -1;
                throw new ControllerException("Controller offline");
            }
            if (refuseAfter > 0) refuseAfter--;
            if (engine.tune.get(name) == null) throw new ControllerException("Unknown parameter " + name);
        }

        @Override public void updateParameter(String ecu, String name, double v) throws ControllerException {
            seen(name);
            if (!name.equals(deaf)) synchronized (engine) { engine.tune.put(name, v); }
        }

        @Override public void updateParameter(String ecu, String name, double[][] v) throws ControllerException {
            seen(name);
            synchronized (engine) {
                Object old = engine.tune.get(name);
                if (old instanceof double[][]) engine.tune.put(name, turned(v));
                else {
                    double[] a = new double[v.length];
                    if (v[0].length != 1) throw new ControllerException("Array size mismatch");
                    for (int i = 0; i < a.length; i++) a[i] = v[i][0];
                    engine.tune.put(name, a);
                }
            }
        }

        @Override public void updateParameter(String ecu, String name, String v) throws ControllerException {
            seen(name);
            if (!v.startsWith("\"")) throw new ControllerException("Invalid option " + v);
            synchronized (engine) { engine.tune.put(name, v.replace("\"", "")); }
        }

        @Override public void burnData(String ecu) { burns++; }

        @Override public void subscribe(String ecu, String name, ControllerParameterChangeListener l) { }

        @Override public void unsubscribe(ControllerParameterChangeListener l) { }

        @Override public String[] getOutputChannels(String ecu) {
            List<String> n = new ArrayList<>(channels);
            n.remove(drop);
            return n.toArray(new String[0]);
        }

        @Override public OutputChannel getOutputChannel(String ecu, String name) { return new OutputChannel(); }

        @Override public void subscribe(String ecu, String name, OutputChannelClient c) throws ControllerException {
            if (!channels.contains(name) || name.equals(drop)) throw new ControllerException("Unknown channel " + name);
            synchronized (clients) { clients.computeIfAbsent(name, k -> new ArrayList<>()).add(c); }
        }

        @Override public void unsubscribe(OutputChannelClient c) { synchronized (clients) { for (List<OutputChannelClient> l : clients.values()) l.remove(c); } }

        @Override public void unsubscribeConfiguration(String ecu) { synchronized (clients) { clients.clear(); } }

        int listeners() {
            int n = 0;
            synchronized (clients) { for (List<OutputChannelClient> l : clients.values()) n += l.size(); }
            return n;
        }

        /** Copy of every setting, for comparing. */
        Map<String, String> all() {
            Map<String, String> m = new LinkedHashMap<>();
            synchronized (engine) { for (Map.Entry<String, Object> e : engine.tune.entrySet()) m.put(e.getKey(), Arrays.deepToString(new Object[] {e.getValue()})); }
            return m;
        }

        double[][] ve() { synchronized (engine) { return Grid.copy((double[][]) engine.tune.get("veTable")); } }
    }

    private interface Test { boolean ok(); }

    private static boolean wait(double seconds, Test t) throws Exception {
        long end = System.nanoTime() + (long) (seconds * 1e9);
        while (System.nanoTime() < end) {
            if (t.ok()) return true;
            Thread.sleep(20);
        }
        return t.ok();
    }

    private static void edt(Runnable r) throws Exception { SwingUtilities.invokeAndWait(r); }

    private static Cockpit screen(CoPilotPlugin p) { return (Cockpit) p.getPluginPanel(); }

    private static void draw(CoPilotPlugin p) throws Exception {
        edt(() -> {
            Cockpit c = screen(p);
            c.setSize(1180, 740);
            BufferedImage b = new BufferedImage(1180, 740, BufferedImage.TYPE_INT_RGB);
            Graphics2D g = b.createGraphics();
            c.paint(g);
            g.dispose();
        });
    }

    /** Presses a control the way a click would, on Swing's thread, after painting the current state. */
    private static boolean press(CoPilotPlugin p, String id) throws Exception {
        draw(p);
        boolean[] ok = new boolean[1];
        edt(() -> ok[0] = screen(p).press(id));
        return ok[0];
    }

    /** Presses the first setting button of the phase on screen. */
    private static boolean action(CoPilotPlugin p) throws Exception {
        draw(p);
        for (String id : new ArrayList<>(screen(p).hits.keySet())) if (id.startsWith("acao")) return press(p, id);
        return false;
    }

    private static CoPilotPlugin open(Host h) throws Exception {
        CoPilotPlugin p = new CoPilotPlugin();
        ControllerAccess.initialize(h, h);
        ControllerAccess a = ControllerAccess.getInstance();
        a.setConfigurationNameProvider(() -> new String[] {"M52"});
        a.setBurnExecutor(c -> {
            h.burns++;
            // Realistic Speeduino firmware: burnPending only pulses when write does not fit in 1 pass (>15 bytes at idle)
            if (h.pulseBurnPending) h.burnPendingUntilNs = System.nanoTime() + 120_000_000L;
        });
        a.setMathExpressionEvaluator((c, e) -> {
            if (!h.math) throw new MathException("sem avaliador");
            return h.sent[h.channels.indexOf(e)];
        });
        a.setOnlineExecutor(new OnlineExecution() {
            @Override public void goOffline() { }

            @Override public void goOnline() { }

            @Override public boolean isOnline() { return h.online; }
        });
        edt(() -> p.initialize(a));
        return p;
    }

    private static Session.View view(CoPilotPlugin p) { return screen(p).session().view; }

    private static void fullCycle() throws Exception {
        Host h = new Host(5);
        CoPilotPlugin p = open(h);
        check("aparece só para Speeduino", p.displayPlugin("speeduino 202501") && !p.displayPlugin("MS3 Format 0566.05 "), p.getDisplayName());
        check("confere a tabela por VE1", wait(5, () -> view(p).proven), view(p).hold);
        check("temperatura em °C mesmo com projeto em °F", Math.abs(view(p).frame.clt - 84) < 6, view(p).frame.clt);
        double[][] start = h.ve();
        check("não escreve antes de ligar", h.updates == 0, h.updates);
        press(p, "acerto");
        check("ligar pede confirmação", !view(p).armed && press(p, "sim"), "confirmado");
        check("grava na RAM do TunerStudio", wait(12, () -> view(p).writes >= 4 && !Arrays.deepEquals(start, h.ve())), view(p).writes);
        check("escreve na thread do Swing", h.offThread == 0 && h.updates > 0, h.updates + " escritas");
        double[][] now = h.ve();
        boolean inside = true;
        for (int j = 0; j < 16; j++) for (int i = 0; i < 16; i++) inside &= Math.abs(now[j][i] / start[j][i] - 1) <= .08 + 1e-9;
        check("dentro de ±8%", inside, "tabela do host");
        check("aplicar ajuste com motor girando é bloqueado", press(p, "etapa4") && action(p) && !press(p, "sim"), h.engine.tune.get("egoLimit"));
        press(p, "nao");
        List<Guide.Change> change = view(p).goals.get(4).get(0).changes;
        screen(p).session().apply("Teste", change);
        check("mesmo sem a tela, não aplica com motor girando", !change.isEmpty() && wait(3, () -> view(p).events.get(view(p).events.size() - 1).text.contains("desligue o motor")) && h.engine.tune.get("egoLimit").equals(0.0), h.engine.tune.get("egoLimit"));
        // Window closed and opened again during the same project.
        edt(p::close);
        check("fechar cancela as assinaturas", h.listeners() == 0, h.listeners());
        Thread.sleep(400);
        int before = view(p).writes;
        double seconds = Arrays.stream(view(p).seconds).sum();
        double[][] closed = h.ve();
        Thread.sleep(500);
        check("fechado não escreve", Arrays.deepEquals(closed, h.ve()), "tabela parada");
        ControllerAccess a = ControllerAccess.getInstance();
        edt(() -> p.initialize(a));
        edt(() -> p.initialize(a));
        check("abrir duas vezes não duplica assinaturas", h.listeners() == Frame.CHANNELS.length, h.listeners());
        check("reabrir mantém o que aprendeu e fica desligado", wait(4, () -> view(p).connected && !view(p).armed && Arrays.stream(view(p).seconds).sum() >= seconds) && view(p).writes == before, view(p).writes);
        press(p, "desfazer");
        press(p, "sim");
        check("desfazer devolve a tabela original", wait(4, () -> Arrays.deepEquals(start, h.ve())), "igual");
        // Engine stopped: settings may be applied, and are read back.
        h.still = true;
        wait(3, () -> !view(p).turning());
        press(p, "etapa4");
        action(p);
        check("ajuste com motor parado é aplicado", press(p, "sim") && wait(4, () -> h.engine.tune.get("egoLimit").equals(10.0)), h.engine.tune.get("egoLimit"));
        wait(4, () -> view(p).revert);
        press(p, "desfazer");
        check("reverter ajustes", press(p, "sim") && wait(4, () -> h.engine.tune.get("egoLimit").equals(0.0)), h.engine.tune.get("egoLimit"));
        press(p, "etapa2");
        action(p);
        check("Stage B montado com motor parado", press(p, "sim") && wait(6, () -> "Enabled".equals(h.engine.tune.get("m52ItbLoadEnable"))), Arrays.toString((double[]) h.engine.tune.get("itbSwitchTps")));
        check("nunca faz Burn", h.burns == 0, h.burns);
        edt(p::close);
        h.run = false;
    }

    private static void oddHosts() throws Exception {
        Host h = new Host(6);
        h.layout = 1;
        CoPilotPlugin p = open(h);
        check("descobre tabela transposta sozinho", wait(8, () -> view(p).verified), view(p).hold);
        double[][] start = h.ve();
        press(p, "acerto");
        press(p, "sim");
        wait(12, () -> view(p).writes >= 3);
        double[][] now = h.ve();
        boolean inside = true;
        for (int j = 0; j < 16; j++) for (int i = 0; i < 16; i++) inside &= Math.abs(now[j][i] / start[j][i] - 1) <= .08 + 1e-9;
        check("escreve na orientação certa", inside && view(p).writes >= 3, view(p).writes);
        h.refuse = true;
        check("falha de escrita desliga e avisa", wait(12, () -> !view(p).armed), view(p).events.get(view(p).events.size() - 1).text);
        h.refuse = false;
        h.silent = true;
        check("cabo solto aparece como sem dados", wait(5, () -> !view(p).connected && !view(p).live), view(p).hold);
        h.silent = false;
        wait(4, () -> view(p).verified);
        press(p, "acerto");
        press(p, "sim");
        wait(3, () -> view(p).armed);
        synchronized (h.engine) { h.engine.rebootNext = true; }
        check("reinício da ECU desliga o acerto", wait(5, () -> !view(p).armed && view(p).reboots == 1), view(p).reboots);
        edt(p::close);
        h.run = false;

        Host m = new Host(8);
        m.drop = "VE1";
        CoPilotPlugin q = open(m);
        draw(q);
        check("canal obrigatório ausente vira mensagem", screen(q).session() == null && m.listeners() == 0, "sem exceção");
        edt(q::close);
        m.run = false;
        Host n = new Host(9);
        n.drop = "m52StatusFlags";
        CoPilotPlugin r = open(n);
        check("canal opcional ausente não impede", wait(5, () -> view(r).verified), view(r).hold);
        edt(r::close);
        n.run = false;
    }

    private static String last(CoPilotPlugin p) {
        List<Tuner.Event> e = view(p).events;
        return e.isEmpty() ? "" : e.get(e.size() - 1).text;
    }

    /** Opens Stage B on screen and confirms it. */
    private static boolean stageB(CoPilotPlugin p) throws Exception {
        press(p, "etapa2");
        List<Guide.Goal> g = view(p).goals.get(2);
        for (int i = 0; i < g.size(); i++) if (g.get(i).title.startsWith("Montar")) return press(p, "acao" + i) && press(p, "sim");
        return false;
    }

    /** Settings: all of them or none, never on a turning engine, never before the table is known to be the right way round. */
    private static void settings() throws Exception {
        Host h = new Host(11);
        synchronized (h.engine) { h.engine.tune.put("m52ItbIgnVvtEnable", "Enabled"); }
        h.still = true;
        CoPilotPlugin p = open(h);
        wait(3, () -> view(p).connected);
        boolean offered = stageB(p);
        List<Guide.Change> b = new ArrayList<>();
        for (Guide.Goal g : view(p).goals.get(2)) if (g.title.startsWith("Montar")) b = g.changes;
        Map<String, String> before = h.all();
        List<Guide.Change> stage = b;
        screen(p).session().apply("Teste", stage);
        check("Stage B antes de conferir a tabela é recusado", !offered && stage.size() > 8 && wait(3, () -> last(p).contains("ligue o motor uma vez")) && h.all().equals(before), offered + " " + last(p));
        h.still = false;
        wait(6, () -> view(p).proven);
        h.silent = true;                        // the stream dies with the engine turning
        wait(4, () -> !view(p).connected);
        boolean pressed = stageB(p);
        screen(p).session().apply("Teste", stage);
        check("sem dados não quer dizer motor parado", !pressed && wait(3, () -> last(p).contains("desligue o motor")) && h.all().equals(before), last(p));
        press(p, "nao");
        h.silent = false;
        h.still = true;
        wait(4, () -> view(p).connected && !view(p).turning());
        for (int after = 0; after < 14; after += 5) {
            h.refuseAfter = after;
            int n = h.updates;
            stageB(p);
            boolean refused = wait(4, () -> h.refuseAfter < 0);
            Thread.sleep(600);
            check("recusa na " + (after + 1) + "ª gravação desfaz tudo", refused && h.updates > n + after && h.all().equals(before) && last(p).contains("Nada ficou alterado"), last(p));
        }
        h.deaf = "egoMAPMax";
        int n = view(p).events.size();
        stageB(p);
        check("ajuste que não pega desfaz tudo", wait(6, () -> view(p).events.size() > n) && h.all().equals(before) && last(p).contains("egoMAPMax"), last(p));
        h.deaf = "";
        stageB(p);
        wait(6, () -> last(p).contains("ajuste(s) na RAM"));
        Map<String, Object> t = h.engine.tune;
        check("Stage B completo", "Enabled".equals(t.get("m52ItbLoadEnable")) && "Disabled".equals(t.get("m52ItbIgnVvtEnable")) && "Enabled".equals(t.get("m52NlTpsEnable")) && t.get("dfcoTPSThresh").equals(1.0) && t.get("taeMinChange").equals(0.5) && t.get("taeThresh").equals(20.0) && t.get("egoMAPMax").equals(78.0), last(p));
        h.silent = true;
        check("conexão que cai logo depois é avisada", wait(6, () -> last(p).contains("reconecte")), last(p));
        h.silent = false;
        wait(4, () -> view(p).connected && view(p).revert && !view(p).turning());
        press(p, "desfazer");
        check("reverter devolve o Stage A inteiro", press(p, "sim") && wait(6, () -> h.all().equals(before)), last(p));
        // SPACE kill-switch must disarm immediately even over an open confirmation Sheet
        h.still = false;
        wait(4, () -> view(p).verified);
        press(p, "acerto");
        press(p, "sim");
        wait(4, () -> view(p).armed);
        press(p, "desfazer"); // opens Sheet modal
        edt(() -> screen(p).getActionMap().get("desarmar").actionPerformed(null));
        check("ESPAÇO desarma sobre Sheet aberto", wait(3, () -> !view(p).armed), last(p));
        edt(p::close);
        h.run = false;
        // The window closes while the settings are being written.
        int whole = 0, none = 0, torn = 0;
        for (int i = 0; i < 12; i++) {
            Host c = new Host(30 + i);
            CoPilotPlugin w = open(c);
            wait(6, () -> view(w).proven);
            c.still = true;
            wait(4, () -> !view(w).turning() && view(w).goals.get(2).stream().anyMatch(g -> g.action.startsWith("Montar")));
            Map<String, String> was = c.all();
            int expected = view(w).goals.get(2).stream().filter(g -> g.action.startsWith("Montar")).findFirst().get().changes.size();
            stageB(w);
            Thread.sleep(i * 6);
            edt(w::close);
            Thread.sleep(1500);
            Map<String, String> now = c.all();
            int moved = 0;
            for (String name : was.keySet()) if (!was.get(name).equals(now.get(name))) moved++;
            if (moved == 0) none++;
            else if (moved == expected) whole++;
            else torn++;
            c.run = false;
        }
        // One setting does not stick and the window closes before that is noticed: the rest still has to go back.
        Host k = new Host(50);
        CoPilotPlugin q = open(k);
        wait(6, () -> view(q).proven);
        k.still = true;
        wait(4, () -> !view(q).turning() && view(q).goals.get(2).stream().anyMatch(g -> g.action.startsWith("Montar")));
        Map<String, String> old = k.all();
        k.deaf = "egoMAPMax";
        int n0 = k.updates;
        stageB(q);
        boolean begun = wait(3, () -> k.updates > n0 + 6);
        long tClose0 = System.nanoTime();
        edt(q::close);
        long closeMs = (System.nanoTime() - tClose0) / 1_000_000L;
        check("fechar na EDT não bloqueia (< 500 ms)", closeMs < 500, closeMs + " ms");
        check("fechar antes de desfazer ainda desfaz", begun && wait(6, () -> k.all().equals(old)), k.updates - n0);
        k.run = false;
        check("fechar no meio nunca deixa pela metade", torn == 0 && whole > 0 && none > 0, whole + " completos, " + none + " intactos, " + torn + " pela metade");
    }

    /** At idle two orientations may hold the same number. That proves nothing, and nothing may be written on it. */
    private static void orientation() throws Exception {
        for (int layout = 0; layout < 2; layout++) {
            Host h = new Host(14);
            h.layout = layout;
            h.silent = true;
            double[][] v = h.ve();
            for (int j = 0; j < 6; j++) for (int i = 0; i < 6; i++) v[j][i] = 80 + i + j;
            synchronized (h.engine) { h.engine.tune.put("veTable", v); }
            CoPilotPlugin p = open(h);
            TsEcu ecu = new TsEcu(ControllerAccess.getInstance());
            Grid g = h.engine.table();
            List<Frame> idle = new ArrayList<>(), road = new ArrayList<>();
            for (int k = 0; k < 40; k++) {
                Frame a = new Frame(), b = new Frame();
                a.rpm = 900 + k % 3 * 10;
                a.load = 30;
                a.ve1 = g.q8(a.rpm, a.load);
                b.rpm = 1200 + 90 * k;
                b.load = 30 + k * 7 % 60;
                b.ve1 = g.q8(b.rpm, b.load);
                idle.add(a);
                road.add(b);
            }
            int still = ecu.orient(idle), moving = ecu.orient(road), again = ecu.orient(road);
            check("orientação " + layout + ": lenta ambígua não prova nada, andando prova", still == 0 && moving == (layout == 0 ? 1 : 2) && again == 1 && ecu.layout == layout, still + " " + moving + " " + again);
            if (layout == 0) {
                List<Frame> noisy = new ArrayList<>();
                for (int k = 0; k < 40; k++) {
                    Frame f = new Frame();
                    f.rpm = road.get(k).rpm;
                    f.load = road.get(k).load;
                    f.ve1 = k < 24 ? road.get(k).ve1 : 3;       // 60% match: below 85% threshold
                    noisy.add(f);
                }
                check("orientação exige 85% e >=10 pontos", ecu.orient(noisy) == 0 && ecu.points() >= 10 && ecu.orient(road.subList(0, 10)) == 1, ecu.orient(noisy) + " / " + ecu.points());
                // P1 regression: 2-point RPM jitter (span < 300 RPM & < 10 kPa) must NEVER pass orientation
                List<Frame> jitter = new ArrayList<>();
                for (int k = 0; k < 25; k++) {
                    Frame jf = new Frame();
                    jf.rpm = (k % 2 == 0) ? 3480 : 3510;
                    jf.load = 56;
                    jf.ve1 = g.q8(jf.rpm, jf.load);
                    jitter.add(jf);
                }
                check("orientação rejeita oscilação estreita sem faixa útil", ecu.orient(jitter) == 0, ecu.orient(jitter));
            } else {
                // P1 regression: mutating layout (way==2) requires >= 25 points (10 points cannot flip layout)
                TsEcu freshEcu = new TsEcu(ControllerAccess.getInstance());
                check("troca de orientação exige >=25 pontos (10 não viram layout)", freshEcu.orient(road.subList(0, 10)) == 0 && freshEcu.layout == 0, freshEcu.orient(road.subList(0, 10)) + " / " + freshEcu.layout);
            }
            edt(p::close);
            h.run = false;
        }
    }

    /** Ways in which another application, or another version, may publish its data. */
    private static void odderHosts() throws Exception {
        Host h = new Host(12);
        h.changesOnly = true;
        Thread.sleep(300);              // the constant channels went out before anybody listened
        CoPilotPlugin p = open(h);
        check("funciona mesmo se só mudanças forem publicadas", wait(8, () -> view(p).verified) && view(p).frame.baro == 92 && view(p).frame.ego == 100, view(p).hold);
        h.online = false;
        check("log em reprodução é reconhecido", wait(4, () -> view(p).replay) && press(p, "acerto") && !view(p).armed, view(p).replay);
        edt(p::close);
        h.run = false;
        Host k = new Host(13);
        k.changesOnly = true;
        k.math = false;
        Thread.sleep(300);
        CoPilotPlugin q = open(k);
        check("canal que nunca chega é dito pelo nome", wait(6, () -> view(q).hold.contains("baro")), view(q).hold);
        edt(q::close);
        k.run = false;

        // v2.2: Auto/Manual stage selector & VE region focus pills
        Host r = new Host(15);
        CoPilotPlugin rp = open(r);
        wait(5, () -> view(rp).verified);
        boolean jumpCruise = press(rp, "faixa1") && wait(3, () -> view(rp).regionFocus == 1);
        draw(rp);
        boolean focusedVe = screen(rp).session().focus == 3;
        boolean manualTrans = press(rp, "etapa5");
        draw(rp);
        boolean focusedTrans = screen(rp).session().focus == 5;
        boolean backAuto = press(rp, "modo_etapa") && wait(3, () -> view(rp).regionFocus == -1);
        check("v2.2: seletor Auto/Manual de etapas e faixa-alvo Cruzeiro funcionam na tela",
                jumpCruise && focusedVe && manualTrans && focusedTrans && backAuto,
                "cruise=" + jumpCruise + " ve=" + focusedVe + " trans=" + focusedTrans + " auto=" + backAuto);

        // v2.4: Display Bar (Scale slider, Resolution slider/presets, Fluidez toggle, Reset) & VE grid cache perf
        boolean openedDisp = press(rp, "tela");
        draw(rp);
        Cockpit cp = screen(rp);
        boolean hasSliders = cp.hits.containsKey("display_bg") && cp.hits.containsKey("slider_escala") && cp.hits.containsKey("slider_res")
                && cp.hits.containsKey("fluidez") && cp.hits.containsKey("res_1360") && cp.hits.containsKey("tela_reset") && cp.hits.containsKey("res_fit");
        // P1 regression: dragging slider_escala monotonically right must never jump backwards!
        java.awt.geom.Rectangle2D sArea = cp.hits.get("slider_escala").area;
        boolean monoScale = true;
        int sx0 = (int) Math.round(sArea.getX() + 10), sx1 = (int) Math.round(sArea.getMaxX() - 10), sy0 = (int) Math.round(sArea.getCenterY());
        final double[] prevS = {0.0};
        final boolean[] monoArr = {true};
        edt(() -> {
            cp.dispatchEvent(new java.awt.event.MouseEvent(cp, java.awt.event.MouseEvent.MOUSE_PRESSED, System.currentTimeMillis(), 0, sx0, sy0, 1, false));
            prevS[0] = cp.uiScale();
            for (int mx = sx0; mx <= sx1; mx += 2) {
                cp.dispatchEvent(new java.awt.event.MouseEvent(cp, java.awt.event.MouseEvent.MOUSE_DRAGGED, System.currentTimeMillis(), 0, mx, sy0, 0, false));
                double curS = cp.uiScale();
                if (curS + 1e-9 < prevS[0]) monoArr[0] = false;
                prevS[0] = curS;
                BufferedImage b = new BufferedImage(1180, 740, BufferedImage.TYPE_INT_RGB);
                Graphics2D g = b.createGraphics();
                cp.paint(g);
                g.dispose();
            }
            cp.dispatchEvent(new java.awt.event.MouseEvent(cp, java.awt.event.MouseEvent.MOUSE_RELEASED, System.currentTimeMillis(), 0, sx1, sy0, 1, false));
        });
        monoScale = monoArr[0] && prevS[0] > 1.30;
        edt(() -> cp.setUiScale(1.25, false));
        boolean picked1360 = press(rp, "res_1360");
        boolean cycledFluency = press(rp, "fluidez");
        boolean scaledOk = Math.abs(cp.uiScale() - 1.25) < 1e-6 && cp.prefWidth() == 1360 && cp.prefHeight() == 840
                && cp.settings().fluency == Settings.FLUENCY_SMOOTH && cp.timerDelayMs() == 33;
        // Stress-paint at 760x480 with 150% scale and verify zero crash/overlap + reset restores 100%/1180x740/Normal 15fps
        edt(() -> {
            cp.setUiScale(1.50, false);
            cp.setSize(760, 480);
            BufferedImage sb = new BufferedImage(760, 480, BufferedImage.TYPE_INT_RGB);
            Graphics2D sg = sb.createGraphics();
            cp.paint(sg);
            sg.dispose();
        });
        boolean resetOk = press(rp, "tela_reset") && Math.abs(cp.uiScale() - 1.0) < 1e-6
                && cp.prefWidth() == 1180 && cp.prefHeight() == 740
                && cp.settings().fluency == Settings.FLUENCY_NORMAL && cp.timerDelayMs() == 67;
        press(rp, "tela_fechar");
        // Performance check: freeze host stream briefly and paint 20 frames -> gridCache builds only once!
        r.silent = true;
        Thread.sleep(60);
        draw(rp);
        int buildsBefore = cp.gridBuilds();
        long t0 = System.nanoTime();
        for (int f = 0; f < 20; f++) draw(rp);
        double avgMs = (System.nanoTime() - t0) / 20e6;
        int buildsDelta = cp.gridBuilds() - buildsBefore;
        check("v2.4: barra Tela/Escala/Resolução/Fluidez e cache VE rápido",
                openedDisp && hasSliders && monoScale && picked1360 && cycledFluency && scaledOk && resetOk && buildsDelta == 0 && avgMs < 25.0,
                String.format("sliders=%s mono=%s scaled=%s reset=%s cacheMiss=%d avg=%.2fms", hasSliders, monoScale, scaledOk, resetOk, buildsDelta, avgMs));

        // v2.4: Resolution slider reaches real usable 1680x1050 (no artificial -24/-48 or 921 cap!)
        java.awt.Rectangle r1680 = new java.awt.Rectangle(0, 0, 1680, 1050);
        int[] max1680 = Cockpit.maxWindowDims(r1680);
        int[] full1680 = Cockpit.sliderDims(1.0, r1680);
        check("v2.4: slider de resolução alcança área útil real 1680×1050 sem corte",
                max1680[0] == 1680 && max1680[1] == 1050 && full1680[0] == 1680 && full1680[1] == 1050,
                Arrays.toString(max1680) + " / " + Arrays.toString(full1680));

        // v2.4: Ajustes modal sheet opens, adjusts pauseTemp + fluency, saves & propagates to Session/Tuner
        boolean openAj = press(rp, "ajustes");
        draw(rp);
        boolean hasAjControls = cp.hits.containsKey("aj_pause_dec") && cp.hits.containsKey("aj_rearm_tog")
                && cp.hits.containsKey("aj_fl_0") && cp.hits.containsKey("aj_salvar");
        press(rp, "aj_pause_dec"); // 103 -> 102
        press(rp, "aj_fl_0");      // Economia 8 fps
        press(rp, "aj_salvar");
        boolean ajApplied = wait(3, () -> cp.settings().pauseTemp == 102 && cp.settings().fluency == 0
                && cp.timerDelayMs() == 125 && view(rp).settings.pauseTemp == 102);
        check("v2.4: folha Ajustes altera pausa e Fluidez 8 fps e propaga",
                openAj && hasAjControls && ajApplied,
                "pause=" + cp.settings().pauseTemp + " delay=" + cp.timerDelayMs());

        edt(rp::close);
        r.run = false;
    }

    private static void v24HostBurnAndRestore() throws Exception {
        // Explicit Burn on Swing EDT while idle >= 2s
        Host h = new Host(26);
        h.still = true;
        CoPilotPlugin p = open(h);
        wait(4, () -> view(p).connected);
        // Force verified + 1 edited cell
        double[][] orig = h.ve();
        double[][] mod = Grid.copy(orig);
        mod[4][5] += 3;
        synchronized (h.engine) { h.engine.tune.put("veTable", mod); }
        screen(p).session().post("ed", () -> {
            screen(p).session().tuner.current = screen(p).session().tuner.read();
            screen(p).session().tuner.verified = true;
        });
        wait(3, () -> view(p).verified && view(p).edited > 0);
        // Wait >= 2.2s simulated idle (Host publishes at 15x real speed, 66ms per 4ms!)
        Thread.sleep(250);
        check("v2.4 Host: zero Burn antes do clique", h.burns == 0, h.burns);
        boolean clickedBurn = press(p, "aceitar") && press(p, "sim");
        check("v2.4 Host: botão Gravar na ECU (Burn) chama sendBurnCommand na EDT e confirma",
                clickedBurn && wait(4, () -> h.burns == 1 && view(p).burnState == Tuner.BurnState.CONFIRMED && h.offThread == 0),
                "burns=" + h.burns + " state=" + view(p).burnState + " offThread=" + h.offThread);
        // Red-Team H5: SPACE kill-switch posted right after requestBurn aborts Burn cleanly
        screen(p).session().post("resetBurn", () -> {
            screen(p).session().tuner.burnState = Tuner.BurnState.IDLE;
            screen(p).session().tuner.burnMessage = "";
        });
        wait(2, () -> view(p).burnState == Tuner.BurnState.IDLE);
        h.burns = 0;
        screen(p).session().post("burn", () -> screen(p).session().tuner.requestBurn(screen(p).session().now()));
        screen(p).session().disarmNow("ESPAÇO");
        Thread.sleep(250);
        check("Red-Team H5 Host: ESPAÇO cancela requestBurn enfileirado na mesma fatia",
                h.burns == 0 && view(p).burnState == Tuner.BurnState.IDLE,
                "burns=" + h.burns + " state=" + view(p).burnState);
        // Red-Team M2: WARN/STOP event renders cleanly with queued Burn active (keep driving so Burn stays QUEUED)
        h.still = false;
        h.engine.rpm = 2200;
        h.engine.tps = 15;
        Thread.sleep(60);
        screen(p).session().post("warn", () -> {
            screen(p).session().tuner.burnState = Tuner.BurnState.QUEUED;
            screen(p).session().tuner.burnMessage = "Burn na fila";
            screen(p).session().tuner.event(screen(p).session().now(), Tuner.Level.WARN, "Água a 100 °C");
        });
        wait(2, () -> view(p).burnState == Tuner.BurnState.QUEUED);
        draw(p);
        check("Red-Team M2 Host: botão Cancelar Burn visível mesmo com WARN recente",
                screen(p).hits.containsKey("cancelar_burn"), screen(p).hits.containsKey("cancelar_burn"));
        // Firmware UX: small burn (<= 15 bytes at idle) never pulses burnPending -> INFO + "Usar como nova base" button (NO auto-rebase!)
        h.still = true;
        h.pulseBurnPending = false;
        h.burns = 0;
        double[][] sm = h.ve();
        sm[4][5] += 2;
        synchronized (h.engine) { h.engine.tune.put("veTable", sm); }
        screen(p).session().post("smallBurnPrep", () -> {
            screen(p).session().tuner.burnState = Tuner.BurnState.IDLE;
            screen(p).session().tuner.burnMessage = "";
            screen(p).session().tuner.current = screen(p).session().tuner.read();
            screen(p).session().tuner.verified = true;
        });
        wait(2, () -> view(p).burnState == Tuner.BurnState.IDLE && view(p).edited > 0);
        Thread.sleep(200);
        boolean pressedSmall = press(p, "aceitar") && press(p, "sim");
        boolean gotNewBaseBtn = pressedSmall && wait(4, () -> h.burns == 1 && view(p).canAcceptNewBase && view(p).edited > 0);
        draw(p);
        boolean btnVisible = screen(p).hits.containsKey("usar_nova_base");
        boolean clickedNewBase = press(p, "usar_nova_base");
        boolean rebasedOk = clickedNewBase && wait(3, () -> !view(p).canAcceptNewBase && view(p).edited == 0);
        check("Firmware UX Host: burn pequeno sem burnPending -> botão 'Usar como nova base', sem rebase automático",
                gotNewBaseBtn && btnVisible && rebasedOk,
                "btn=" + btnVisible + " rebased=" + rebasedOk);
        edt(p::close);
        h.run = false;

        // Post-reboot 1-click restore on transposed host (layout == 1) with readback verification!
        Host ht = new Host(27);
        ht.layout = 1;
        CoPilotPlugin pt = open(ht);
        wait(8, () -> view(pt).verified);
        double[][] savedArr = ht.ve();
        savedArr[6][8] += 4;
        savedArr[7][9] -= 2;
        Grid savedGrid = new Grid((double[]) ht.engine.tune.get("rpmBins"), (double[]) ht.engine.tune.get("fuelLoadBins"), savedArr);
        screen(pt).session().post("offer", () -> screen(pt).session().tuner.offerSavedVe(savedGrid));
        check("v2.4 Host: oferece Restaurar 2 células em host transposto",
                wait(3, () -> view(pt).restoreDiffCount == 2), view(pt).restoreDiffCount);
        boolean clickedRest = press(pt, "restaurar_ve");
        check("v2.4 Host: Restaurar 2 células restaura orientação correta com readback",
                clickedRest && wait(4, () -> view(pt).restoreDiffCount == 0 && Arrays.deepEquals(savedArr, ht.ve())),
                "diff=" + view(pt).restoreDiffCount);
        // Disk backup restore opens confirmation sheet with timestamp & Dispensar backup button, blocked while running > idle
        double[][] dkArr = ht.ve();
        dkArr[5][5] += 5;
        Grid dkGrid = new Grid((double[]) ht.engine.tune.get("rpmBins"), (double[]) ht.engine.tune.get("fuelLoadBins"), dkArr);
        screen(pt).session().post("offerDisk", () -> screen(pt).session().tuner.offerSavedVe(dkGrid, 1_767_000_000_000L, true));
        wait(3, () -> view(pt).restoreDiffCount == 1 && view(pt).restoreFromDisk);
        press(pt, "restaurar_ve");
        draw(pt);
        boolean hasDismiss = screen(pt).hits.containsKey("tambem");
        press(pt, "tambem"); // Dispensar backup
        check("v2.4.0 Host fix #3: backup em disco abre confirmação com Dispensar e limpa oferta",
                hasDismiss && wait(3, () -> view(pt).restoreDiffCount == 0 && !view(pt).restoreFromDisk),
                "hasDismiss=" + hasDismiss + " diff=" + view(pt).restoreDiffCount);
        edt(pt::close);
        ht.run = false;
    }

    private static void v241PerfTests() throws Exception {
        // 1. Visual signature: unchanged -> 0 repaints; 1s monotonic ns safety net -> repaints; every safety field change -> immediate signature change
        boolean quiet = !Cockpit.shouldRepaint(123L, 123L, false, false, false, 1_500_000_000L, 1_000_000_000L, true);
        boolean net1s = Cockpit.shouldRepaint(123L, 123L, false, false, false, 2_000_000_001L, 1_000_000_000L, true);
        boolean sigChanged = Cockpit.shouldRepaint(124L, 123L, false, false, false, 1_050_000_000L, 1_000_000_000L, true);
        boolean firstPaint = Cockpit.shouldRepaint(123L, 123L, false, false, false, 100L, 0L, false);
        check("v2.4.1: shouldRepaint monotônico ns (inalterado=false, safety-net 1s=true, mudança=true, first=true)",
                quiet && net1s && sigChanged && firstPaint,
                "quiet=" + quiet + " net1s=" + net1s + " sigChanged=" + sigChanged + " first=" + firstPaint);

        Host h = new Host(41);
        h.still = true;
        CoPilotPlugin p = open(h);
        wait(4, () -> view(p).connected);
        draw(p);
        Cockpit cp = screen(p);
        // Freeze view & test every safety field flips visual signature
        Session.View origV = view(p);
        long baseSig = cp.currentVisualSignature();
        int safetyFlips = 0;
        String[] safetyNames = {"armed", "live", "verified", "proven", "connected", "replay", "learning", "thermalPaused", "hold", "reason", "canBurn", "canAcceptNewBase", "burnState", "burnMessage", "restoreDiffCount"};
        for (String fn : safetyNames) {
            java.lang.reflect.Field f = Session.View.class.getDeclaredField(fn);
            f.setAccessible(true);
            Object old = f.get(origV);
            if (old instanceof Boolean) f.setBoolean(origV, !((Boolean) old));
            else if (old instanceof Integer) f.setInt(origV, ((Integer) old) + 1);
            else if (old instanceof String) f.set(origV, old + "!");
            else if (old instanceof Tuner.BurnState) f.set(origV, Tuner.BurnState.QUEUED);
            if (cp.currentVisualSignature() != baseSig) safetyFlips++;
            f.set(origV, old);
        }
        check("v2.4.1: todo campo de segurança muda visualSignature imediatamente",
                safetyFlips == safetyNames.length,
                safetyFlips + "/" + safetyNames.length);

        // Unchanged tick -> skippedRepaints rises, repaints stays flat
        edt(cp::tickForTest); // sync lastVisualSig
        int r0 = cp.repaints(), sk0 = cp.skippedRepaints();
        for (int i = 0; i < 5; i++) edt(cp::tickForTest);
        boolean zeroRepaintUnchanged = cp.repaints() == r0 && cp.skippedRepaints() >= sk0 + 5;
        check("v2.4.1: assinatura inalterada -> 0 repaints extras",
                zeroRepaintUnchanged,
                "dRepaint=" + (cp.repaints() - r0) + " dSkip=" + (cp.skippedRepaints() - sk0));

        // [L1] applySettings clears header cache so pauseTemp change updates visualSignature immediately without a new View
        long sigBeforeTemp = cp.currentVisualSignature();
        double savedClt = origV.frame.clt;
        origV.frame.clt = 100.0;
        edt(() -> cp.applySettings(new Settings(103, 106, 75, true, 1), false));
        long sigAt103 = cp.currentVisualSignature();
        edt(() -> cp.applySettings(new Settings(99, 105, 75, true, 1), false));
        long sigAt99 = cp.currentVisualSignature();
        origV.frame.clt = savedClt;
        edt(() -> cp.applySettings(new Settings(103, 106, 75, true, 1), false));
        check("v2.4.1 (L1): applySettings invalida cache do cabeçalho (cor CLT muda imediatamente)",
                sigAt99 != sigAt103 && sigAt103 != sigBeforeTemp,
                "before=" + sigBeforeTemp + " at103=" + sigAt103 + " at99=" + sigAt99);

        // 2. Minimized (ICONIFIED): skips repaint & slows timer to 500ms while Session keeps reading/disarming
        final boolean[] min = {true};
        cp.minimizedProbe = () -> min[0];
        int rMin0 = cp.repaints(), skMin0 = cp.skippedRepaints();
        for (int i = 0; i < 4; i++) edt(cp::tickForTest);
        boolean minSkipped = cp.repaints() == rMin0 && cp.skippedRepaints() >= skMin0 + 4 && cp.timerDelayMs() == Settings.MINIMIZED_DELAY_MS;
        min[0] = false;
        edt(cp::tickForTest); // restore -> immediate repaint
        boolean restoredRepainted = cp.repaints() > rMin0;
        cp.minimizedProbe = null;
        check("v2.4.1: janela minimizada (ICONIFIED) pula repaints, desacelera timer (500ms) e repinta ao restaurar",
                minSkipped && restoredRepainted,
                "minSkip=" + minSkipped + " delay=" + Settings.MINIMIZED_DELAY_MS + " restored=" + restoredRepainted);

        // 3. Grid cache tint-only rate limit (<= 2x/s), immediate rebuild on VE value / settled / mode / theme / size
        h.silent = true;
        Thread.sleep(150);
        Session.View curV = view(p);
        draw(p);
        int gb0 = cp.gridBuilds();
        // Tint-only change within < 500ms MUST NOT rebuild
        double oldNeed = curV.need[50];
        curV.need[50] = oldNeed + 0.04;
        draw(p);
        boolean tintThrottled = cp.gridBuilds() == gb0;
        // VE integer value change MUST rebuild immediately!
        double oldVe = curV.now[50];
        curV.now[50] = oldVe + 2;
        draw(p);
        boolean veImmediate = cp.gridBuilds() == gb0 + 1;
        curV.need[50] = oldNeed;
        curV.now[50] = oldVe;
        check("v2.4.1: gridCache limita mudança só de cor (<=2x/s) e reconstrói imediato em valor VE",
                tintThrottled && veImmediate,
                "tintThrottled=" + tintThrottled + " veImmediate=" + veImmediate);

        // 4. EDT blocked 2 s -> Session worker still consumes frames & applies fail-closed sensor-fault disarm
        h.silent = false;
        h.still = false;
        wait(4, () -> view(p).verified);
        screen(p).session().post("arm", () -> screen(p).session().tuner.arm(screen(p).session().now()));
        wait(2, () -> view(p).armed);
        edt(() -> {
            try {
                // Inject TPS_FAULT while EDT is blocked for 2 s
                synchronized (h.engine) {
                    h.engine.tune.put("m52StatusFlags", 0);
                }
                h.silent = true; // triggers > 1.5 s USB silence disarm while EDT is completely frozen!
                Thread.sleep(2100);
            } catch (InterruptedException ignored) { }
        });
        boolean workerDisarmedWhileEdtBlocked = wait(2, () -> !view(p).armed);
        check("v2.4.1: EDT travada 2 s -> Session ainda desarma por segurança (>1.5s sem dados)",
                workerDisarmedWhileEdtBlocked, view(p).events.isEmpty() ? "" : last(p));

        // 5. SPACE under heavy repaint cancels queued Burn immediately
        h.silent = false;
        h.still = false;
        h.burns = 0;
        wait(3, () -> view(p).connected);
        screen(p).session().post("qburn", () -> screen(p).session().tuner.requestBurn(screen(p).session().now()));
        for (int i = 0; i < 6; i++) draw(p);
        edt(() -> screen(p).getActionMap().get("desarmar").actionPerformed(null));
        Thread.sleep(200);
        check("v2.4.1: ESPAÇO sob repaint intenso cancela Burn imediatamente",
                h.burns == 0 && view(p).burnState == Tuner.BurnState.IDLE,
                "burns=" + h.burns + " state=" + view(p).burnState);

        edt(p::close);
        h.run = false;
    }

    public static void main(String[] a) throws Exception {
        fullCycle();
        oddHosts();
        settings();
        orientation();
        odderHosts();
        v24HostBurnAndRestore();
        v241PerfTests();
        System.out.println(checks + " verificações, " + failures + " falhas");
        System.exit(failures > 0 ? 1 : 0);
    }
}
