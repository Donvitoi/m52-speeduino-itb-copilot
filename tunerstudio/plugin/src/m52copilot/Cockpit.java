package m52copilot;

import java.awt.BasicStroke;
import java.awt.Color;
import java.awt.Cursor;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.Graphics;
import java.awt.Graphics2D;
import java.awt.Point;
import java.awt.RenderingHints;
import java.awt.Shape;
import java.awt.Toolkit;
import java.awt.datatransfer.StringSelection;
import java.awt.event.ActionEvent;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.event.MouseWheelEvent;
import java.awt.geom.Arc2D;
import java.awt.geom.Ellipse2D;
import java.awt.geom.Path2D;
import java.awt.geom.Rectangle2D;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.swing.AbstractAction;
import javax.swing.JComponent;
import javax.swing.JFileChooser;
import javax.swing.KeyStroke;
import javax.swing.SwingUtilities;
import javax.swing.Timer;
import javax.swing.UIManager;
import javax.swing.filechooser.FileNameExtensionFilter;

/** The whole screen as one painted component: same look and behaviour under any look and feel TunerStudio may be running. */
final class Cockpit extends JComponent {
    private static final String[] VIEWS = {"VE", "Erro %", "Mudou %"};
    private static final String[] VOICES = {"Voz desligada", "Voz: só alertas", "Voz: guia"};

    static final class Hit {
        final Rectangle2D area;
        final Runnable run;
        final String tip;

        Hit(Rectangle2D area, Runnable run, String tip) {
            this.area = area;
            this.run = run;
            this.tip = tip;
        }
    }

    /** In-window confirmation. Nothing that changes the ECU happens without one, except switching the live tune off. */
    private static final class Sheet {
        final String title, body;
        final List<String[]> rows = new ArrayList<>();
        String yes = "", also = "", blocked = "";
        Runnable run, alsoRun;

        Sheet(String title, String body) {
            this.title = title;
            this.body = body;
        }
    }

    final Map<String, Hit> hits = new LinkedHashMap<>();
    private Session live, other;
    private TsEcu ecu;
    private LogFile file;
    private String error = "", note = "", open = "", over = "", pressed = "", spoken = "";
    private Ink ink = Ink.NIGHT;
    private double s = 1, scroll, scrollMax, cost;
    private int phase = -1, mode, voiceLevel;
    private boolean briefed;
    private Sheet sheet;
    private Point mouse = new Point(-99, -99);
    private Voice voice;
    private boolean[] ready = {};
    private long[] flash = {};
    private long noteUntil, spokenAt;
    private File folder;
    private final Timer timer = new Timer(60, e -> tick());

    Cockpit() {
        setPreferredSize(new Dimension(1180, 740));
        setMinimumSize(new Dimension(760, 480));
        setFocusable(true);
        MouseAdapter m = new MouseAdapter() {
            @Override public void mouseMoved(MouseEvent e) { hover(e.getPoint()); }

            @Override public void mouseDragged(MouseEvent e) { hover(e.getPoint()); }

            @Override public void mouseExited(MouseEvent e) { hover(new Point(-99, -99)); }

            @Override public void mousePressed(MouseEvent e) {
                requestFocusInWindow();
                hover(e.getPoint());
                pressed = over;
            }

            @Override public void mouseReleased(MouseEvent e) {
                hover(e.getPoint());
                if (!over.isEmpty() && over.equals(pressed)) press(over);
                pressed = "";
            }

            @Override public void mouseWheelMoved(MouseWheelEvent e) {
                scroll = Math.max(0, Math.min(scrollMax, scroll + e.getPreciseWheelRotation() * 28 * s));
                repaint();
            }
        };
        addMouseListener(m);
        addMouseMotionListener(m);
        addMouseWheelListener(m);
        getInputMap(WHEN_IN_FOCUSED_WINDOW).put(KeyStroke.getKeyStroke("ESCAPE"), "fechar");
        getActionMap().put("fechar", new AbstractAction() {
            @Override public void actionPerformed(ActionEvent e) {
                sheet = null;
                repaint();
            }
        });
        // Solo-driver blind kill-switch: SPACE disarms immediately over every tab and even over an open Sheet modal.
        getInputMap(WHEN_IN_FOCUSED_WINDOW).put(KeyStroke.getKeyStroke("SPACE"), "desarmar");
        getActionMap().put("desarmar", new AbstractAction() {
            @Override public void actionPerformed(ActionEvent e) {
                Session active = session();
                if (active != null) {
                    boolean wasArmed = active.view != null && active.view.armed;
                    sheet = null;
                    active.disarmNow("Acerto desligado pela tecla ESPAÇO (parada rápida).");
                    if (wasArmed) tell("ESPAÇO: acerto desligado imediatamente.");
                    repaint();
                }
            }
        });
    }

    @Override public void addNotify() {
        super.addNotify();
        timer.start();
    }

    @Override public void removeNotify() {
        timer.stop();
        super.removeNotify();
    }

    void attach(Session session, TsEcu connection) {
        live = session;
        ecu = connection;
        error = "";
        speakFor(live);
        repaint();
    }

    void fail(Throwable e) {
        live = null;
        error = e.getMessage() == null ? e.toString() : e.getMessage();
        repaint();
    }

    void closed() {
        leave();
        sheet = null;
        if (voice != null) voice.silence();
        voiceLevel = 0;
    }

    /** Shows another session (practice, recorded log) without touching the live one, which is switched off first. */
    void show(Session q, LogFile log) {
        if (live != null) live.post("Treino", () -> { if (live.tuner.armed) live.tuner.disarm(live.now(), "Acerto desligado para abrir outra tela."); });
        if (other != null) other.stop();
        other = q;
        file = log;
        phase = -1;
        speakFor(q);
        q.start();
        repaint();
    }

    private void leave() {
        if (other != null) other.stop();
        other = null;
        file = null;
        phase = -1;
    }

    Session session() { return other != null ? other : live; }

    /** Runs the control with this name, exactly like a click. */
    boolean press(String id) {
        Hit h = hits.get(id);
        if (h == null || h.run == null) return false;
        h.run.run();
        repaint();
        return true;
    }

    private void hover(Point p) {
        mouse = p;
        String id = "";
        for (Map.Entry<String, Hit> e : hits.entrySet()) if (e.getValue().area.contains(p)) id = e.getKey();
        if (!id.equals(over)) {
            over = id;
            setCursor(Cursor.getPredefinedCursor(id.isEmpty() || hits.get(id).run == null ? Cursor.DEFAULT_CURSOR : Cursor.HAND_CURSOR));
        }
        repaint();
    }

    private void tell(String text) {
        note = text;
        noteUntil = System.currentTimeMillis() + 6000;
        repaint();
    }

    private void speakFor(Session q) {
        if (q != null) q.voice = t -> { if (voice != null && voiceLevel > 0) voice.say(t); };
    }

    private void tick() {
        if (!isShowing()) return;
        int pace = (int) Math.max(60, Math.min(300, cost * 8));        // on a slow laptop TunerStudio needs this thread more than we do
        if (Math.abs(pace - timer.getDelay()) > 15) timer.setDelay(pace);
        Session q = session();
        Session.View v = q == null ? null : q.view;
        if (v != null) {
            long t = System.currentTimeMillis();
            if (ready.length != v.settled.length) {
                ready = v.settled.clone();
                flash = new long[ready.length];
            }
            for (int k = 0; k < ready.length; k++) if (v.settled[k] != ready[k]) {
                ready[k] = v.settled[k];
                if (ready[k]) flash[k] = t;
            }
            if (voiceLevel == 2 && v.kind != Session.Kind.LOG) {
                Coach c = Coach.of(v, phase < 0 ? v.phase : phase);
                if (!c.head.equals(spoken)) {
                    spoken = c.head;
                    spokenAt = t + 2500;
                } else if (spokenAt > 0 && t > spokenAt) {
                    spokenAt = 0;
                    if (c.tone < Coach.WARN && voice != null) voice.say((c.head + (c.cell >= 0 && !v.learning ? ". " + c.sub.split("\\.")[0] : "")).replace(" · ", ", ").replace(".000", "000"), false);
                }
            }
        }
        repaint();
    }

    // ---------------------------------------------------------------- painting

    @Override protected void paintComponent(Graphics g0) {
        Graphics2D g = (Graphics2D) g0.create();
        long begun = System.nanoTime();
        try {
            draw(g);
        } catch (RuntimeException e) {          // a blank window would hide the reason
            g.setColor(Color.RED);
            g.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 14));
            g.drawString("Erro ao desenhar: " + e, 20, 30);
        } finally {
            g.dispose();
            cost += ((System.nanoTime() - begun) / 1e6 - cost) * .15;
        }
    }

    private void draw(Graphics2D g) {
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
        g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
        g.setRenderingHint(RenderingHints.KEY_FRACTIONALMETRICS, RenderingHints.VALUE_FRACTIONALMETRICS_ON);
        g.setRenderingHint(RenderingHints.KEY_STROKE_CONTROL, RenderingHints.VALUE_STROKE_PURE);
        double w = getWidth(), h = getHeight();
        Font base = UIManager.getFont("Label.font");
        double wish = base == null ? 1 : Math.max(1, Math.min(2.2, base.getSize2D() / 13));
        s = Math.max(.62, Math.min(Math.max(wish, Math.min(w / 1180, h / 740)), Math.min(w / 980, h / 620)));
        ink.s = s;
        hits.clear();
        g.setColor(ink.back);
        g.fillRect(0, 0, (int) w, (int) h);
        Session q = session();
        Session.View v = q == null ? null : q.view;
        double m = 12 * s;
        if (v == null) blank(g, w, h);
        else {
            int p = phase < 0 ? v.phase : phase;
            q.focus = p;
            header(g, q, v, m, m, w - 2 * m, 50 * s);
            double y = m + 58 * s, foot = 36 * s, side = Math.max(310 * s, Math.min(430 * s, w * .335));
            rail(g, q, v, p, m, y, w - 2 * m, 40 * s);
            y += 50 * s;
            double body = h - y - foot - 2 * m;
            map(g, q, v, p, m, y, w - 2 * m - side - 10 * s, body);
            side(g, q, v, p, w - m - side, y, side, body);
            footer(g, q, v, m, h - m - foot, w - 2 * m, foot);
        }
        if (sheet != null) sheet(g, v, w, h);
        else tip(g, v, w, h);
    }

    private void blank(Graphics2D g, double w, double h) {
        double x = w / 2 - 260 * s, y = h / 2 - 90 * s;
        stripes(g, x, y - 22 * s, 24 * s);
        ink.put(g, "M52 Co-Pilot", x + 34 * s, y, 400 * s, 0, ink.head(24), ink.text);
        y = ink.para(g, error.isEmpty() ? "Abrindo o projeto…" : error, x, y + 34 * s, 520 * s, 4, 19, ink.text(14, false), error.isEmpty() ? ink.soft : ink.warn);
        double bx = x;
        bx += button(g, "treinar", "Treinar sem o carro", bx, y + 10 * s, 34 * s, 1, this::practice, "") + 8 * s;
        bx += button(g, "abrir", "Abrir log .mlg", bx, y + 10 * s, 34 * s, 0, this::chooseLog, "") + 8 * s;
        button(g, "resumo", "Copiar diagnóstico", bx, y + 10 * s, 34 * s, 0, () -> copy(null), "");
    }

    private void stripes(Graphics2D g, double x, double y, double h) {
        Color[] c = {new Color(0x7CC0EC), new Color(0x2F55A8), new Color(0xDC2A30)};
        for (int i = 0; i < 3; i++) {
            Path2D p = new Path2D.Double();
            double a = x + i * 8 * s, k = 6 * s;
            p.moveTo(a + k, y);
            p.lineTo(a + k + 5.5 * s, y);
            p.lineTo(a + 5.5 * s, y + h);
            p.lineTo(a, y + h);
            p.closePath();
            g.setColor(c[i]);
            g.fill(p);
        }
    }

    private void header(Graphics2D g, Session q, Session.View v, double x, double y, double w, double h) {
        stripes(g, x, y + 8 * s, 22 * s);
        double a = x + 34 * s;
        ink.put(g, "M52 Co-Pilot", a, y + 25 * s, 200 * s, 0, ink.head(20), ink.text);
        String tag = v.kind == Session.Kind.LIVE ? !v.connected ? "sem conexão" : v.replay ? "log em reprodução?" : "ao vivo" : v.kind == Session.Kind.PRACTICE ? "treino: carro virtual" : v.source.toLowerCase();
        ink.put(g, tag, a, y + 41 * s, 150 * s, 0, ink.text(11, true), v.kind == Session.Kind.PRACTICE ? ink.rich : v.kind == Session.Kind.LOG ? ink.lean : v.replay ? ink.warn : v.connected ? ink.good : ink.soft);
        double right = v.kind == Session.Kind.LOG ? 0 : 208 * s;
        Frame f = v.connected ? v.frame : null;
        String[] label = {"RPM", v.itb ? "carga ITB" : "MAP kPa", "pedal", "λ", "alvo λ", "água", "correção"};
        String[] value = new String[7];
        for (int i = 0; i < 7; i++) value[i] = "–";
        Color[] c = new Color[7];
        if (f != null) {
            double l = f.afr / v.stoich, t = f.target / v.stoich, e = l / t - 1;
            value = new String[] {Coach.rpm(f.rpm), String.valueOf(Math.round(f.load)), String.format(Tuner.BR, "%.0f%%", v.pedal.linear(f.tps)), String.format(Tuner.BR, "%.2f", l), String.format(Tuner.BR, "%.2f", t), Math.round(f.clt) + "°", Math.round(f.ego) + "%"};
            if (f.running() && !f.dfco && !f.overrun()) c[3] = Math.abs(e) <= .03 ? ink.good : e > 0 ? ink.lean : ink.rich;
            c[5] = f.clt >= 100 ? ink.stop : f.clt >= 96 ? ink.warn : null;
        }
        double from = x + 196 * s, step = (w - 196 * s - right) / 7;
        for (int i = 0; i < 7; i++) {
            double cx = from + step * (i + .5);
            ink.put(g, value[i], cx, y + 27 * s, step, .5, ink.head(23), c[i] == null ? ink.text : c[i]);
            ink.put(g, label[i], cx, y + 42 * s, step, .5, ink.text(10.5, false), ink.soft);
        }
        if (right == 0) return;
        double bx = x + w - 196 * s, bw = 196 * s;
        boolean hot = over.equals("acerto");
        Color fill = v.live ? ink.accent : ink.panel, edge = v.armed && !v.live ? ink.warn : ink.accent;
        ink.box(g, bx, y + 2 * s, bw, h - 6 * s, 10, hot ? Ink.mix(fill, ink.text, .08) : fill, edge, 2);
        ink.put(g, v.live ? "ACERTANDO" : v.armed ? "EM PAUSA" : "LIGAR ACERTO", bx + bw / 2, y + 23 * s, bw - 16 * s, .5, ink.head(17), v.live ? ink.onAccent : v.armed ? ink.warn : ink.accent);
        String sub = v.live ? "toque para desligar"
                : v.armed && !v.hold.isEmpty() ? (v.hold.startsWith("Conferindo a tabela: varie") ? "Conferindo VE " + v.proveHave + "/" + v.proveNeed : v.hold)
                : v.armed ? "toque para desligar" : "corrige a VE em RAM";
        ink.put(g, sub, bx + bw / 2, y + 38 * s, bw - 12 * s, .5, ink.text(10.5, false), v.live ? ink.onAccent : v.armed && !v.hold.isEmpty() ? ink.warn : ink.soft);
        hit("acerto", bx, y + 2 * s, bw, h - 6 * s, () -> toggle(q, v), "");
    }

    private void rail(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
        double gap = 5 * s, mw = 86 * s;
        boolean manual = phase >= 0;
        boolean mHot = over.equals("modo_etapa");
        Color mFill = manual ? ink.panel : ink.accent;
        Color mEdge = manual ? ink.warn : ink.accent;
        ink.box(g, x, y, mw, h, 8, mHot ? Ink.mix(mFill, ink.text, .1) : mFill, mEdge, 1.6);
        ink.put(g, manual ? "MANUAL" : "AUTO", x + mw / 2, y + 18 * s, mw - 10 * s, .5, ink.head(13), manual ? ink.warn : ink.onAccent);
        ink.put(g, manual ? "voltar p/ auto" : "segue o guia", x + mw / 2, y + 32 * s, mw - 8 * s, .5, ink.text(10, false), manual ? ink.soft : ink.onAccent);
        hit("modo_etapa", x, y, mw, h, () -> {
            if (phase >= 0) {
                phase = -1;
                q.setRegionFocus(-1);
                q.logStageMode(-1);
                tell("Modo automático: seguindo a progressão e todas as faixas.");
            } else {
                phase = v.phase;
                q.logStageMode(phase);
                tell("Modo manual: escolha qualquer etapa independente na barra.");
            }
            scroll = 0;
            open = "";
        }, manual ? "Voltar para o modo Automático (etapas e faixas)" : "Fixar etapa atual em modo Manual (ou clique direto em qualquer etapa)");

        double sx = x + mw + gap, sw = w - mw - gap;
        double step = (sw + gap) / 6;
        for (int i = 0; i < 6; i++) {
            double a = sx + i * step, b = step - gap;
            int ok = 0, all = 0;
            boolean warn = false;
            for (Guide.Goal z : v.goals.get(i)) {
                if (z.state == Guide.State.OK) ok++;
                if (z.state != Guide.State.INFO) all++;
                warn |= z.state == Guide.State.WARN;
            }
            boolean on = i == p, end = all > 0 && ok == all;
            boolean fwLock = i == 2 && !v.itb && !v.caps.linearTps();
            String id = "etapa" + i;
            ink.box(g, a, y, b, h, 8, on ? ink.raised : over.equals(id) ? Ink.mix(ink.panel, ink.raised, .6) : ink.panel, on ? (manual ? ink.warn : ink.accent) : null, 1.6);
            g.setColor(end ? ink.good : on ? (manual ? ink.warn : ink.accent) : ink.line);
            g.fill(new Ellipse2D.Double(a + 8 * s, y + 9 * s, 22 * s, 22 * s));
            if (end) check(g, a + 19 * s, y + 20 * s, 5.5 * s, ink.back);
            else ink.put(g, String.valueOf(i + 1), a + 19 * s, y + 25 * s, 20 * s, .5, ink.head(13), on ? ink.onAccent : ink.text);
            ink.put(g, Guide.PHASES[i], a + 36 * s, y + 18 * s, b - 40 * s, 0, ink.text(12.2, true), on || end ? ink.text : ink.soft);
            String badge = fwLock ? " · FW v3.1"
                    : warn ? " · atenção"
                    : manual && on ? " · manual"
                    : i == v.phase && !end ? (manual ? " · sugerida" : " · auto") : "";
            Color subCol = fwLock || warn ? ink.warn : (manual && on) ? ink.warn : i == v.phase ? ink.accent : ink.soft;
            ink.put(g, (all == 0 ? "" : ok + "/" + all) + badge, a + 36 * s, y + 32 * s, b - 40 * s, 0, ink.text(10.5, false), subCol);
            int n = i;
            hit(id, a, y, b, h, () -> {
                phase = n;
                scroll = 0;
                open = "";
                q.logStageMode(n);
            }, "Ir direto para " + Guide.PHASES[i] + " (modo Manual)");
        }
    }

    private void check(Graphics2D g, double x, double y, double r, Color c) {
        Path2D p = new Path2D.Double();
        p.moveTo(x - r, y);
        p.lineTo(x - r * .25, y + r * .7);
        p.lineTo(x + r, y - r * .7);
        g.setColor(c);
        g.setStroke(new BasicStroke((float) (2 * s), BasicStroke.CAP_ROUND, BasicStroke.JOIN_ROUND));
        g.draw(p);
    }

    private Color shade(Session.View v, int k) {
        double known = Math.max(0, 1 - v.sd[k] / Learner.PRIOR), e = v.need[k];
        if (mode == 2) {
            e = v.now[k] / v.base[k] - 1;
            if (v.kind == Session.Kind.LOG) e = v.wanted[k] / v.base[k] - 1;
            if (Math.abs(e) < .002) return ink.raised;
            return Ink.mix(ink.raised, e > 0 ? ink.lean : ink.rich, .25 + Math.min(.6, Math.abs(e) * 6));
        }
        if (v.seconds[k] < .15) known *= .25;
        if (Math.abs(e) <= .024) return Ink.mix(ink.raised, ink.good, known * (v.settled[k] ? .62 : .32));
        return Ink.mix(ink.raised, e > 0 ? ink.lean : ink.rich, known * (.3 + Math.min(.6, (Math.abs(e) - .024) * 5)));
    }

    private void map(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
        ink.box(g, x, y, w, h, 12, ink.panel, null, 0);
        int all = 0, ok = 0, c = v.rpm.length, n = v.load.length;
        for (int k = 0; k < v.now.length; k++) if (v.region[k] >= 0) {
            all++;
            if (v.settled[k]) ok++;
        }
        double t = ink.put(g, "VE", x + 14 * s, y + 25 * s, 60 * s, 0, ink.head(18), ink.text);
        ink.put(g, ok + " de " + all + " células prontas" + (v.edited > 0 ? " · " + v.edited + " alteradas" : "") + (v.kind == Session.Kind.LOG ? "" : " · " + Math.round(v.steady * 100) + "% do tempo aproveitado"), x + 24 * s + t, y + 24 * s, w - t - 250 * s, 0, ink.text(12, false), ink.soft);
        double bx = x + w - 12 * s;
        for (int i = 2; i >= 0; i--) {
            g.setFont(ink.text(11.5, true));
            double bw = g.getFontMetrics().stringWidth(VIEWS[i]) + 18 * s;
            bx -= bw;
            if (mode == i) ink.box(g, bx, y + 9 * s, bw, 22 * s, 6, ink.line, null, 0);
            ink.put(g, VIEWS[i], bx + bw / 2, y + 24.5 * s, bw, .5, ink.text(11.5, true), mode == i ? ink.text : ink.soft);
            int z = i;
            hit("ver" + i, bx, y + 9 * s, bw, 22 * s, () -> mode = z, "");
        }
        boolean showFocusBar = v.kind != Session.Kind.LOG;
        if (showFocusBar) {
            double fy = y + 35 * s, fh = 21 * s;
            double fx = x + 14 * s;
            fx += ink.put(g, "Faixa-alvo:", fx, fy + 14.5 * s, 80 * s, 0, ink.text(11, true), ink.soft) + 8 * s;
            String[] labels = {"Todas (Auto)", Guide.REGIONS[0], Guide.REGIONS[1], Guide.REGIONS[2], Guide.REGIONS[3]};
            String[] ids = {"faixa_auto", "faixa0", "faixa1", "faixa2", "faixa3"};
            int[] vals = {-1, 0, 1, 2, 3};
            g.setFont(ink.text(11, true));
            for (int i = 0; i < labels.length; i++) {
                double fw = g.getFontMetrics().stringWidth(labels[i]) + 14 * s;
                if (fx + fw > x + w - 10 * s) break;
                boolean sel = v.regionFocus == vals[i];
                boolean hot = over.equals(ids[i]);
                Color fill = sel ? (vals[i] < 0 ? ink.accent : ink.raised) : hot ? Ink.mix(ink.panel, ink.raised, .6) : ink.panel;
                Color edge = sel ? (vals[i] < 0 ? ink.accent : ink.warn) : ink.line;
                ink.box(g, fx, fy, fw, fh, 6, fill, edge, sel ? 1.5 : 1.0);
                ink.put(g, labels[i], fx + fw / 2, fy + 14.5 * s, fw - 4 * s, .5, ink.text(11, true), sel ? (vals[i] < 0 ? ink.onAccent : ink.warn) : ink.soft);
                int rv = vals[i];
                String lbl = labels[i];
                hit(ids[i], fx, fy, fw, fh, () -> {
                    q.setRegionFocus(rv);
                    if (rv >= 1 && (phase == 0 || (phase < 0 && v.phase == 0))) {
                        phase = 3;
                        q.logStageMode(3);
                        scroll = 0;
                        open = "";
                    }
                    tell(rv < 0 ? "Faixa-alvo: Todas (automático)." : rv == 0 ? "Faixa-alvo fixada em Lenta." : "Faixa-alvo fixada em " + lbl + " (sem esperar a lenta).");
                }, rv < 0 ? "Guiar e corrigir todas as faixas automaticamente" : "Focar guia e gravação em RAM em " + lbl + " (proteção de alta carga continua ativa)");
                fx += fw + 5 * s;
            }
        }
        double left = x + 40 * s, top = y + (showFocusBar ? 62 : 40) * s, gw = w - 50 * s, gh = h - (showFocusBar ? 108 : 86) * s, cw = gw / c, ch = gh / n;
        Font number = ink.text(Math.min(13.5, ch / s * .46), true), axis = ink.text(10.5, false);
        double max = 0;
        for (int k = 0; k < v.now.length; k++) {
            int i = k % c, j = k / c;
            double cx = left + i * cw, cy = top + (n - 1 - j) * ch;
            boolean outOfFocus = v.regionFocus >= 0 && v.region[k] != v.regionFocus;
            boolean inFocus = v.regionFocus >= 0 && v.region[k] == v.regionFocus;
            Color cellCol = shade(v, k);
            g.setColor(outOfFocus ? Ink.mix(cellCol, ink.panel, .48) : cellCol);
            g.fill(new Rectangle2D.Double(cx + .8 * s, cy + .8 * s, cw - 1.6 * s, ch - 1.6 * s));
            if (inFocus) {
                g.setColor(Ink.clear(ink.warn, .45));
                g.setStroke(new BasicStroke((float) (1.1 * s)));
                g.draw(new Rectangle2D.Double(cx + 1.2 * s, cy + 1.2 * s, cw - 2.4 * s, ch - 2.4 * s));
            }
            double shown = v.kind == Session.Kind.LOG && mode == 2 ? v.wanted[k] / v.base[k] - 1 : mode == 0 ? 0 : mode == 1 ? v.need[k] : v.now[k] / v.base[k] - 1;
            boolean blank = mode == 1 && v.seconds[k] < .15 || mode == 2 && Math.abs(shown) < .002;
            String text = mode == 0 ? String.valueOf(Math.round(v.now[k])) : blank ? "·" : Math.abs(shown) < .005 ? "0" : String.format(Tuner.BR, "%+.0f", shown * 100);
            ink.put(g, text, cx + cw / 2, cy + ch / 2 + number.getSize2D() * .36, cw, .5, number, (outOfFocus || (v.region[k] < 0 && v.seconds[k] < .15)) ? Ink.mix(ink.panel, ink.soft, .55) : ink.text);
            if (v.lean[k] > .5 && !v.settled[k]) {
                g.setColor(ink.lean);
                g.fill(new Rectangle2D.Double(cx + 1.5 * s, cy + 1.5 * s, 3 * s, ch - 3 * s));
            }
            if (v.settled[k]) {
                g.setColor(ink.good);
                g.fill(new Ellipse2D.Double(cx + cw - 7 * s, cy + 3 * s, 4 * s, 4 * s));
            }
            max = Math.max(max, v.seconds[k]);
        }
        for (int j = 0; j < n; j++) ink.put(g, String.valueOf((int) v.load[j]), left - 7 * s, top + (n - 1 - j) * ch + ch / 2 + 3.6 * s, 34 * s, 1, axis, ink.soft);
        for (int i = 0; i < c; i++) ink.put(g, String.valueOf((int) v.rpm[i]), left + i * cw + cw / 2, top + gh + 13 * s, cw + 4 * s, .5, axis, ink.soft);
        double phaseNow = (System.currentTimeMillis() % 1400) / 1400.0, pulse = .5 + .5 * Math.sin(phaseNow * 2 * Math.PI);
        for (int k = 0; k < flash.length && k < v.now.length; k++) {
            double age = (System.currentTimeMillis() - flash[k]) / 800.0;
            if (age >= 1) continue;
            double cx = left + (k % c + .5) * cw, cy = top + (n - .5 - k / c) * ch, r = (8 + 26 * age) * s;
            g.setColor(Ink.clear(ink.good, 1 - age));
            g.setStroke(new BasicStroke((float) (3 * s)));
            g.draw(new Ellipse2D.Double(cx - r, cy - r, 2 * r, 2 * r));
        }
        if (v.next >= 0 && !v.learning && v.verified) {
            double cx = left + v.next % c * cw, cy = top + (n - 1 - v.next / c) * ch, grow = 2 * s + pulse * 2.5 * s;
            ink.box(g, cx - grow, cy - grow, cw + 2 * grow, ch + 2 * grow, 5, null, Ink.clear(ink.accent, .35 + .65 * pulse), 2.6);
        }
        Frame f = v.frame;
        if (f != null && v.connected && f.running() && v.kind != Session.Kind.LOG) {
            Shape clip = g.getClip();
            g.clip(new Rectangle2D.Double(left - 4 * s, top - 4 * s, gw + 8 * s, gh + 8 * s));
            double px = -1, py = -1;
            for (int i = 0; i < v.trail.length; i++) {
                double a = left + (index(v.rpm, v.trail[i][0]) + .5) * cw, b = top + (n - .5 - index(v.load, v.trail[i][1])) * ch;
                if (px >= 0) {
                    g.setColor(Ink.clear(ink.accent, .55 * i / v.trail.length));
                    g.setStroke(new BasicStroke((float) (2.4 * s), BasicStroke.CAP_ROUND, BasicStroke.JOIN_ROUND));
                    g.draw(new java.awt.geom.Line2D.Double(px, py, a, b));
                }
                px = a;
                py = b;
            }
            double a = left + (index(v.rpm, f.rpm) + .5) * cw, b = top + (n - .5 - index(v.load, f.load)) * ch, r = (v.learning ? 9 + 2 * pulse : 8) * s;
            g.setColor(Ink.clear(v.learning ? ink.good : ink.accent, .3));
            g.fill(new Ellipse2D.Double(a - r - 4 * s, b - r - 4 * s, 2 * r + 8 * s, 2 * r + 8 * s));
            g.setColor(ink.back);
            g.fill(new Ellipse2D.Double(a - r, b - r, 2 * r, 2 * r));
            g.setColor(v.learning ? ink.good : ink.accent);
            g.fill(new Ellipse2D.Double(a - r + 2.5 * s, b - r + 2.5 * s, 2 * r - 5 * s, 2 * r - 5 * s));
            g.setClip(clip);
        }
        double lx = left, ly = y + h - 11 * s;
        String[] name = mode == 2 ? new String[] {"acrescentou combustível", "retirou"} : new String[] {"falta combustível", "sobra", "no alvo", "sem medida"};
        Color[] key = {ink.lean, ink.rich, ink.good, ink.raised};
        for (int i = 0; i < name.length; i++) {
            ink.box(g, lx, ly - 9 * s, 11 * s, 11 * s, 3, key[i] == ink.raised ? ink.raised : Ink.mix(ink.raised, key[i], .7), key[i] == ink.raised ? ink.line : null, 1);
            lx += 16 * s + ink.put(g, name[i], lx + 16 * s, ly, 200 * s, 0, ink.text(11, false), ink.soft) + 14 * s;
        }
        ink.put(g, (v.itb ? "vertical: % de carga ITB" : "vertical: MAP em kPa") + " · horizontal: RPM", x + w - 14 * s, ly, w - (lx - x) - 20 * s, 1, ink.text(11, false), ink.soft);
        hit("mapa", left, top, gw, gh, null, "");
    }

    /** Continuous position on a table axis, 0..n-1. */
    private static double index(double[] axis, double v) {
        double[] i = new double[axis.length];
        for (int k = 0; k < i.length; k++) i[k] = k;
        return Learner.interp(axis, i, v);
    }

    private void side(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
        Coach c = Coach.of(v, p);
        Color tone = c.tone == Coach.STOP ? ink.stop : c.tone == Coach.WARN ? ink.warn : c.tone == Coach.GO ? ink.good : ink.accent;
        double top = v.kind == Session.Kind.LOG ? 104 * s : 158 * s;
        ink.box(g, x, y, w, top, 12, c.tone == Coach.STOP ? Ink.mix(ink.panel, ink.stop, .28) : ink.panel, null, 0);
        g.setColor(tone);
        g.fill(new Rectangle2D.Double(x, y + 14 * s, 4 * s, 58 * s));
        double ring = c.part > 0 || c.cell >= 0 ? 62 * s : 0, tw = w - 32 * s - ring;
        g.setFont(ink.head(24));
        int lines = Ink.wrap(g.getFontMetrics(), c.head, tw, 2).size();
        double ty = ink.para(g, c.head, x + 16 * s, y + 33 * s, tw, 2, 25, ink.head(24), c.tone >= Coach.WARN ? tone : ink.text);
        ink.para(g, c.sub, x + 16 * s, ty - 3 * s, tw, lines > 1 ? 2 : 3, 16, ink.text(12.5, false), ink.soft);
        if (ring > 0) {
            double r = 25 * s, cx = x + w - 16 * s - r, cy = y + 42 * s;
            g.setStroke(new BasicStroke((float) (5 * s), BasicStroke.CAP_BUTT, BasicStroke.JOIN_MITER));
            g.setColor(ink.line);
            g.draw(new Ellipse2D.Double(cx - r, cy - r, 2 * r, 2 * r));
            g.setColor(c.part >= 1 ? ink.good : tone);
            g.draw(new Arc2D.Double(cx - r, cy - r, 2 * r, 2 * r, 90, -360 * Math.min(1, c.part), Arc2D.OPEN));
            if (c.part >= 1) check(g, cx, cy, 9 * s, ink.good);
            else ink.put(g, Math.round(c.part * 100) + "%", cx, cy + 5 * s, 2 * r, .5, ink.head(14), ink.text);
        }
        if (v.kind != Session.Kind.LOG) lambda(g, v, x + 16 * s, y + top - 40 * s, w - 32 * s);
        double news = 66 * s, gy = y + top + 10 * s, gh = h - top - news - 20 * s;
        goals(g, q, v, p, x, gy, w, gh);
        double ey = gy + gh + 10 * s;
        ink.box(g, x, ey, w, news, 12, ink.panel, null, 0);
        int n = v.events.size();
        if (System.currentTimeMillis() < noteUntil) ink.para(g, note, x + 14 * s, ey + 21 * s, w - 28 * s, 3, 16, ink.text(12.5, true), ink.accent);
        else if (n == 0) ink.para(g, "Avisos importantes aparecem aqui: reinício da ECU, temperatura, mistura pobre em carga e o que foi gravado.", x + 14 * s, ey + 21 * s, w - 28 * s, 3, 16, ink.text(11.5, false), ink.soft);
        else {
            Tuner.Event e = v.events.get(n - 1);
            double ny = ink.para(g, e.text, x + 14 * s, ey + 20 * s, w - 28 * s, n > 1 ? 2 : 3, 15, ink.text(12, true), e.level == Tuner.Level.STOP ? ink.stop : e.level == Tuner.Level.WARN ? ink.warn : ink.text);
            if (n > 1) ink.put(g, v.events.get(n - 2).text, x + 14 * s, Math.min(ny + 2 * s, ey + news - 9 * s), w - 28 * s, 0, ink.text(11, false), ink.soft);
        }
    }

    private void lambda(Graphics2D g, Session.View v, double x, double y, double w) {
        Frame f = v.frame;
        double lo = .75, hi = 1.25, t = f == null || f.target <= 0 ? 1 : f.target / v.stoich;
        ink.box(g, x, y + 12 * s, w, 8 * s, 4, ink.raised, null, 0);
        double a = x + (t * .976 - lo) / (hi - lo) * w, b = x + (t * 1.024 - lo) / (hi - lo) * w;
        ink.box(g, a, y + 10 * s, b - a, 12 * s, 3, ink.good, null, 0);
        ink.put(g, "rica", x, y + 34 * s, 60 * s, 0, ink.text(10.5, false), ink.soft);
        ink.put(g, "pobre", x + w, y + 34 * s, 60 * s, 1, ink.text(10.5, false), ink.soft);
        if (f == null || !v.connected || !f.running()) return;
        double l = f.afr / v.stoich, px = x + Math.max(0, Math.min(1, (l - lo) / (hi - lo))) * w, e = l / t - 1;
        boolean cut = f.dfco || f.overrun();
        Color c = cut ? ink.soft : Math.abs(e) <= .024 ? ink.good : e > 0 ? ink.lean : ink.rich;
        Path2D m = new Path2D.Double();
        m.moveTo(px, y + 11 * s);
        m.lineTo(px - 7 * s, y - 1 * s);
        m.lineTo(px + 7 * s, y - 1 * s);
        m.closePath();
        g.setColor(c);
        g.fill(m);
        g.fill(new Rectangle2D.Double(px - 1.3 * s, y + 6 * s, 2.6 * s, 18 * s));
        String say = cut ? "corte de combustível" : Math.abs(e) <= .024 ? "no alvo" : String.format(Tuner.BR, e > 0 ? "falta %.0f%% de combustível" : "sobra %.0f%% de combustível", Math.abs(e) * 100);
        ink.put(g, say, x + w / 2, y + 35 * s, w - 90 * s, .5, ink.text(11.5, true), c);
    }

    private void goals(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
        ink.box(g, x, y, w, h, 12, ink.panel, null, 0);
        Shape clip = g.getClip();
        g.clip(new Rectangle2D.Double(x, y + 4 * s, w, h - 8 * s));
        double a = x + 14 * s, tw = w - 28 * s, cy = y + 24 * s - scroll;
        ink.put(g, Guide.PHASES[p], a, cy, tw, 0, ink.head(17), ink.text);
        cy = ink.para(g, Guide.WHY[p], a, cy + 18 * s, tw, 4, 15, ink.text(11.5, false), ink.soft) + 4 * s;
        List<Guide.Goal> list = v.goals.get(p);
        String auto = "";
        for (Guide.Goal z : list) if (auto.isEmpty() && (z.state == Guide.State.WARN || z.state == Guide.State.TODO)) auto = z.title;
        for (int i = 0; i < list.size(); i++) {
            Guide.Goal z = list.get(i);
            double from = cy - 12 * s;
            boolean wide = open.isEmpty() ? z.title.equals(auto) : z.title.equals(open);
            double ix = a + 8 * s, iy = cy - 1 * s;
            Color c = z.state == Guide.State.OK ? ink.good : z.state == Guide.State.WARN ? ink.warn : z.state == Guide.State.TODO ? ink.accent : ink.soft;
            g.setStroke(new BasicStroke((float) (1.6 * s)));
            g.setColor(c);
            Ellipse2D dot = new Ellipse2D.Double(ix - 7.5 * s, iy - 7.5 * s, 15 * s, 15 * s);
            if (z.state == Guide.State.OK || z.state == Guide.State.WARN) g.fill(dot);
            else g.draw(dot);
            if (z.state == Guide.State.OK) check(g, ix, iy, 3.8 * s, ink.panel);
            else if (z.state != Guide.State.TODO) ink.put(g, z.state == Guide.State.WARN ? "!" : "i", ix, iy + 4 * s, 10 * s, .5, ink.text(11, true), z.state == Guide.State.WARN ? ink.panel : ink.soft);
            else if (z.done > 0) g.fill(new Arc2D.Double(ix - 5 * s, iy - 5 * s, 10 * s, 10 * s, 90, -360 * z.done, Arc2D.PIE));
            double bx = a + 24 * s, bw = tw - 24 * s;
            ink.put(g, z.title, bx, cy + 3 * s, bw, 0, ink.text(12.5, true), ink.text);
            cy += 18 * s;
            if (!z.value.isEmpty()) cy = ink.para(g, z.value, bx, cy, bw, 2, 15, ink.text(11.5, false), z.state == Guide.State.WARN ? ink.warn : ink.soft);
            if (z.done >= 0 && z.state != Guide.State.OK) {
                ink.box(g, bx, cy - 8 * s, bw, 4 * s, 2, ink.raised, null, 0);
                if (z.done > .01) ink.box(g, bx, cy - 8 * s, bw * z.done, 4 * s, 2, ink.accent, null, 0);
                cy += 8 * s;
            }
            if (wide) cy = ink.para(g, z.hint, bx, cy + 1 * s, bw, 6, 15, ink.text(11.5, false), Ink.mix(ink.soft, ink.text, .35)) + 2 * s;
            String id = "meta" + i, name = z.title;
            if (from < y + h && cy > y) hit(id, x, Math.max(y, from), w, Math.min(cy, y + h) - Math.max(y, from), () -> open = name.equals(open) ? "-" : name, "");
            boolean track = p == 3 && z.title.equals(Guide.REGIONS[3]);
            if (!z.action.isEmpty() || track) {
                String label = track ? v.track ? "Desligar modo pista" : "Estou em pista ou dinamômetro" : z.action;
                if (cy > y && cy + 26 * s < y + h + 40 * s) button(g, "acao" + i, label, bx, cy - 6 * s, 26 * s, 2, v.kind == Session.Kind.LOG ? null : track ? () -> track(q, v) : () -> review(q, z), "");
                cy += 28 * s;
            }
            cy += 11 * s;
        }
        scrollMax = Math.max(0, cy + scroll - (y + h) + 4 * s);
        if (scroll > scrollMax) scroll = scrollMax;
        g.setClip(clip);
        if (scrollMax > 1) {
            double bar = Math.max(24 * s, h * h / (h + scrollMax)), at = y + 6 * s + (h - 12 * s - bar) * (scroll / scrollMax);
            ink.box(g, x + w - 6 * s, at, 3 * s, bar, 1.5, ink.line, null, 0);
        }
    }

    private void footer(Graphics2D g, Session q, Session.View v, double x, double y, double w, double h) {
        double a = x, gap = 7 * s;
        if (v.kind == Session.Kind.LOG) {
            a += button(g, "usar", "Usar no acerto ao vivo", a, y, h, 1, v.finished && live != null ? this::useLog : null, live == null ? "Precisa de um projeto aberto no TunerStudio" : "Soma o que este log mostrou ao mapa do carro") + gap;
            a += button(g, "exportar", "Exportar VE sugerida", a, y, h, 0, v.finished ? () -> export(q, v) : null, "") + gap;
            a += button(g, "resumo", "Copiar resumo", a, y, h, 0, () -> copy(v), "") + gap;
            button(g, "sair", "Fechar log", a, y, h, 0, this::leave, "");
        } else {
            a += button(g, "desfazer", "Desfazer", a, y, h, 0, v.edited > 0 || v.revert ? () -> undo(q, v) : null, "Volta a VE ao início desta base") + gap;
            a += button(g, "aceitar", v.limit > 0 ? "Aceitar base (" + v.limit + " no limite)" : "Aceitar base", a, y, h, v.limit > 0 ? 2 : 0, v.edited > 0 ? () -> accept(q, v) : null, "O mapa atual vira o novo ponto de partida, com mais 8% para cada lado") + 3 * gap;
            if (v.kind == Session.Kind.PRACTICE) {
                a += button(g, "pausar", q.paused ? "Continuar" : "Pausar", a, y, h, 0, () -> q.paused = !q.paused, "") + gap;
                a += button(g, "ritmo", "Ritmo " + (int) q.speed + "×", a, y, h, 0, () -> q.speed = q.speed >= 20 ? 1 : q.speed >= 6 ? 20 : 6, "Velocidade do carro virtual") + gap;
                button(g, "sair", "Sair do treino", a, y, h, 1, this::leave, "");
            } else {
                a += button(g, "treinar", "Treinar", a, y, h, 0, this::practice, "Carro virtual: não toca na sua ECU") + gap;
                a += button(g, "abrir", "Abrir log", a, y, h, 0, this::chooseLog, "Log .mlg gravado pelo TunerStudio") + gap;
                a += button(g, "exportar", "Exportar VE", a, y, h, 0, () -> export(q, v), "Salva um arquivo .table") + gap;
                button(g, "resumo", "Copiar resumo", a, y, h, 0, () -> copy(v), "Texto com medições, eventos e ajustes") ;
            }
        }
        double r = x + w;
        r -= width(g, ink == Ink.NIGHT ? "Tela de dia" : "Tela de noite");
        button(g, "tema", ink == Ink.NIGHT ? "Tela de dia" : "Tela de noite", r, y, h, 0, () -> ink = ink == Ink.NIGHT ? Ink.DAY : Ink.NIGHT, "");
        r -= gap + width(g, VOICES[voiceLevel]);
        button(g, "voz", VOICES[voiceLevel], r, y, h, 0, () -> {
            voiceLevel = (voiceLevel + 1) % 3;
            if (voice == null) voice = new Voice();
            if (voiceLevel == 0) voice.silence();
            else voice.on = true;
        }, "");
    }

    private double width(Graphics2D g, String label) {
        g.setFont(ink.text(12.5, true));
        return g.getFontMetrics().stringWidth(label) + 26 * s;
    }

    /** style 0 quiet, 1 main, 2 outlined. A null action draws it disabled. */
    private double button(Graphics2D g, String id, String label, double x, double y, double h, int style, Runnable run, String tip) {
        double w = width(g, label);
        boolean hot = over.equals(id) && run != null;
        Color fill = run == null ? ink.panel : style == 1 ? ink.accent : style == 2 ? ink.panel : ink.raised;
        ink.box(g, x, y, w, h, 8, hot ? Ink.mix(fill, ink.text, pressed.equals(id) ? .22 : .12) : fill, style == 2 && run != null ? ink.accent : null, 1.4);
        ink.put(g, label, x + w / 2, y + h / 2 + 4.4 * s, w, .5, ink.text(12.5, true), run == null ? Ink.mix(ink.panel, ink.soft, .5) : style == 1 ? ink.onAccent : style == 2 ? ink.accent : ink.text);
        hit(id, x, y, w, h, run, tip);
        return w;
    }

    private void hit(String id, double x, double y, double w, double h, Runnable run, String tip) { hits.put(id, new Hit(new Rectangle2D.Double(x, y, w, h), run, tip)); }

    private void sheet(Graphics2D g, Session.View v, double w, double h) {
        hits.clear();
        g.setColor(Ink.clear(ink.back, .78));
        g.fillRect(0, 0, (int) w, (int) h);
        Sheet z = sheet;
        double pw = Math.min(w - 40 * s, 600 * s), inner = pw - 44 * s, x = (w - pw) / 2;
        g.setFont(ink.text(13, false));
        int lines = 0;
        for (String t : z.body.split("\n")) lines += Ink.wrap(g.getFontMetrics(), t, inner, 12).size();
        double ph = (96 + lines * 18 + z.rows.size() * 24 + (z.blocked.isEmpty() ? 0 : 24) + 50) * s, y = Math.max(8 * s, (h - ph) / 2);
        ink.box(g, x, y, pw, ph, 14, ink.panel, ink.line, 1);
        double a = x + 22 * s, cy = y + 38 * s;
        ink.put(g, z.title, a, cy, inner, 0, ink.head(21), ink.text);
        cy += 26 * s;
        for (String t : z.body.split("\n")) cy = ink.para(g, t, a, cy, inner, 12, 18, ink.text(13, false), ink.text);
        cy += 6 * s;
        for (String[] r : z.rows) {
            g.setColor(ink.line);
            g.fill(new Rectangle2D.Double(a, cy - 12 * s, inner, 1));
            ink.put(g, r[0], a, cy + 4 * s, inner * .5, 0, ink.text(12, true), ink.text);
            ink.put(g, r[1], a + inner, cy + 4 * s, inner * .48, 1, ink.text(12, false), ink.accent);
            cy += 24 * s;
        }
        if (!z.blocked.isEmpty()) ink.put(g, z.blocked, a, cy + 6 * s, inner, 0, ink.text(12.5, true), ink.warn);
        double by = y + ph - 48 * s, bx = x + pw - 22 * s;
        if (!z.yes.isEmpty()) {
            bx -= width(g, z.yes);
            button(g, "sim", z.yes, bx, by, 32 * s, 1, z.run == null || !z.blocked.isEmpty() ? null : () -> {
                sheet = null;
                z.run.run();
            }, "");
            bx -= 8 * s;
        }
        if (!z.also.isEmpty()) {
            bx -= width(g, z.also);
            button(g, "tambem", z.also, bx, by, 32 * s, 0, z.alsoRun == null ? null : () -> {
                sheet = null;
                z.alsoRun.run();
            }, "");
            bx -= 8 * s;
        }
        bx -= width(g, "Cancelar");
        button(g, "nao", "Cancelar", bx, by, 32 * s, 0, () -> sheet = null, "");
    }

    private void tip(Graphics2D g, Session.View v, double w, double h) {
        Hit t = hits.get(over);
        if (t == null || v == null) return;
        String head = t.tip, body = "";
        if (over.equals("mapa")) {
            int c = v.rpm.length, i = Math.min(c - 1, (int) ((mouse.x - t.area.getX()) / t.area.getWidth() * c)), j = Math.min(v.load.length - 1, (int) ((t.area.getMaxY() - mouse.y) / t.area.getHeight() * v.load.length));
            int k = Math.max(0, j) * c + Math.max(0, i);
            head = Coach.point(v, k);
            body = "VE " + Math.round(v.now[k]) + (v.now[k] != v.base[k] ? " (era " + Math.round(v.base[k]) + ")" : "") + (v.seconds[k] < .15 ? " · ainda não medida aqui" : String.format(Tuner.BR, " · pede %.0f (%+.0f%%, ±%.0f) · %.1f s medidos", v.now[k] * (1 + v.need[k]), v.need[k] * 100, v.sd[k] * 100, v.seconds[k]));
            if (v.lean[k] > .5) body += String.format(Tuner.BR, " · %.1f s com a sonda no limite pobre", v.lean[k]);
        }
        if (head.isEmpty()) return;
        g.setFont(ink.text(12, true));
        double tw = g.getFontMetrics().stringWidth(head);
        g.setFont(ink.text(11.5, false));
        if (!body.isEmpty()) tw = Math.max(tw, g.getFontMetrics().stringWidth(body));
        double bw = tw + 22 * s, bh = (body.isEmpty() ? 26 : 44) * s, x = Math.max(6 * s, Math.min(w - bw - 6 * s, mouse.x + 14 * s)), y = mouse.y - bh - 10 * s < 4 ? mouse.y + 20 * s : mouse.y - bh - 10 * s;
        ink.box(g, x, y, bw, bh, 8, ink.text, null, 0);
        ink.put(g, head, x + 11 * s, y + 17 * s, tw + 2, 0, ink.text(12, true), ink.back);
        if (!body.isEmpty()) ink.put(g, body, x + 11 * s, y + 34 * s, tw + 2, 0, ink.text(11.5, false), ink.back);
    }

    // ---------------------------------------------------------------- actions

    private void toggle(Session q, Session.View v) {
        if (v.armed) {
            q.post("Desligar", () -> q.tuner.disarm(q.now(), "Acerto desligado por você. A VE ficou como está."));
            return;
        }
        Runnable on = () -> q.post("Ligar", () -> q.tuner.arm(q.now()));
        if (briefed || v.kind == Session.Kind.PRACTICE) {
            on.run();
            return;
        }
        Sheet z = new Sheet("Ligar o acerto ao vivo", (v.replay ? "• ATENÇÃO: o TunerStudio diz que não há ECU conectada. Se isto é um log em reprodução, cancele.\n" : "") + "• Pare o VE Analyze Live: só uma ferramenta pode mexer na VE.\n• Salve o tune atual em arquivo.\n• Eu mudo apenas a VE Table, em RAM, até 8% por base. Em carga alta só acrescento combustível.\n• Nunca faço Burn. Se a ECU desligar antes do seu Burn, as mudanças somem.\n• Quem dirige não opera o notebook.");
        z.yes = "Ligar";
        z.run = () -> {
            briefed = true;
            on.run();
        };
        sheet = z;
    }

    private void undo(Session q, Session.View v) {
        Sheet z = new Sheet("Desfazer", (v.edited > 0 ? v.edited + " células da VE voltam ao valor do início desta base, na RAM. O acerto desliga." : "A VE não mudou nesta base.") + (v.revert ? "\nTambém posso reverter os últimos ajustes de configuração que apliquei." : ""));
        z.yes = v.edited > 0 ? "Restaurar VE" : "Reverter ajustes";
        z.run = v.edited > 0 ? () -> q.post("Desfazer", () -> q.tuner.undo(q.now())) : q::revertSettings;
        if (v.edited > 0 && v.revert) {
            z.also = "Reverter ajustes";
            z.alsoRun = v.turning() ? null : q::revertSettings;
        }
        if (v.edited == 0 && v.turning()) z.blocked = "Desligue o motor, só chave ligada.";
        sheet = z;
    }

    private void accept(Session q, Session.View v) {
        Sheet z = new Sheet("Aceitar o mapa atual como base", (v.spike < 0 ? "" : "CONFIRA " + Coach.point(v, v.spike) + ": ficou destacada das vizinhas (" + Math.round(v.base[v.spike]) + " › " + Math.round(v.now[v.spike]) + "). Pode ser real num mapa de ITB, mas olhe antes.\n") + v.edited + " células mudaram. O mapa de agora vira o novo ponto de partida e o limite de 8% passa a contar daqui. Desfazer deixa de voltar para antes disto.\nSe a mesma região já pediu 8% antes e pede de novo, procure a causa primeiro: fuga no escape antes da sonda, entrada de ar, pressão de combustível ou a própria sonda.\nOlhe o mapa no TunerStudio, salve o tune em arquivo e faça Burn parado se quiser guardar.");
        z.yes = "Aceitar base";
        z.run = () -> q.post("Aceitar base", () -> q.tuner.accept(q.now()));
        if (v.kind == Session.Kind.LIVE && v.turning() && v.frame.tps > 2) z.blocked = "Pare o carro primeiro: em marcha lenta ou desligado.";
        sheet = z;
    }

    private void review(Session q, Guide.Goal goal) {
        String body = goal.hint;
        if ("Correção da sonda".equals(goal.title) && q.view != null && q.view.progress != null && q.view.progress.length > 1) {
            int[] p1 = q.view.progress[1];
            if (p1[2] > 0 && p1[0] < 0.6 * p1[2]) {
                body = "AVISO DE DEPENDÊNCIA: Cruzeiro está com " + p1[0] + " de " + p1[2] + " células validadas nesta sessão. Recomendado acertar a VE antes do EGO PID (se a sua VE base já estiver próxima, você pode prosseguir).\n\n" + body;
            }
        }
        Sheet z = new Sheet(goal.action, body);
        for (Guide.Change c : goal.changes) {
            int n = c.value instanceof double[] ? ((double[]) c.value).length : 1;
            z.rows.add(new String[] {c.label(), c.value instanceof double[][] ? "nova tabela" : n > 8 ? "novo eixo" : n > 4 ? "›  " + c.after : c.before + "  ›  " + c.after});
        }
        z.yes = "Aplicar em RAM";
        z.run = () -> q.apply(goal.title, goal.changes);
        if (q.view.kind == Session.Kind.LIVE && q.view.turning()) z.blocked = "Desligue o motor, só chave ligada.";
        sheet = z;
    }

    private void track(Session q, Session.View v) {
        if (v.track) {
            q.post("Modo pista", () -> q.tuner.trackMode = false);
            return;
        }
        Sheet z = new Sheet("Modo pista", "Na rua eu não peço carga alta e, se ela acontecer, só acrescento combustível.\nNo modo pista eu guio você também para carga alta e retiro combustível, até 8%, só onde medir mistura rica com o pedal no fundo.\nUse só em pista fechada ou dinamômetro, com pressão de combustível conferida, detonação monitorada e água abaixo de 96 °C.");
        z.yes = "Ligar modo pista";
        z.run = () -> q.post("Modo pista", () -> q.tuner.trackMode = true);
        sheet = z;
    }

    private void practice() {
        try {
            Grid map = Simulator.practiceMap();
            Session q = new Session(Session.Kind.PRACTICE, new Simulator(map, Simulator.hidden(map, 7), 7));
            q.post("Ligar", () -> q.tuner.arm(0));
            show(q, null);
            phase = 3;
            tell("Carro virtual dirigindo pelas minhas instruções. Nada aqui toca na sua ECU.");
        } catch (Exception e) {
            tell("Treino indisponível: " + e.getMessage());
        }
    }

    private JFileChooser chooser(String title, String kind, String extension) {
        if (folder == null) for (String n : new String[] {"TunerStudioProjects", "Documents/TunerStudioProjects", ""}) {
            File d = new File(System.getProperty("user.home"), n);
            if (folder == null && d.isDirectory()) folder = d;
        }
        JFileChooser c = new JFileChooser(folder);
        c.setDialogTitle(title);
        c.setFileFilter(new FileNameExtensionFilter(kind, extension));
        return c;
    }

    private void chooseLog() {
        JFileChooser c = chooser("Abrir log do TunerStudio ou SD", "Logs (.mlg, .csv, .msl)", "mlg");
        c.setFileFilter(new FileNameExtensionFilter("Logs do TunerStudio / SD (.mlg, .csv, .msl)", "mlg", "csv", "msl"));
        if (c.showOpenDialog(this) != JFileChooser.APPROVE_OPTION) return;
        folder = c.getSelectedFile().getParentFile();
        openLog(c.getSelectedFile());
    }

    void openLog(File f) {
        tell("Abrindo " + f.getName() + "…");
        Thread t = new Thread(() -> {
            try {
                LogFile log = new LogFile(f);
                Session q = new Session(Session.Kind.LOG, log);
                SwingUtilities.invokeLater(() -> {
                    show(q, log);
                    phase = 3;
                    mode = 0;
                });
            } catch (Throwable e) {
                SwingUtilities.invokeLater(() -> tell("Não abri o log: " + (e.getMessage() == null ? e : e.getMessage())));
            }
        }, "m52-log");
        t.setDaemon(true);
        t.start();
    }

    private void useLog() {
        LogFile log = file;
        leave();
        phase = 3;
        live.learnFrom(log, log.frames, log.name);
        tell("Medidas do log somadas. Ligue o acerto com o motor funcionando e eu aplico em passos de até 3%.");
    }

    private void export(Session q, Session.View v) {
        JFileChooser c = chooser("Salvar tabela VE", "Tabela do TunerStudio (.table)", "table");
        c.setSelectedFile(new File(folder, "VE_M52_CoPilot.table"));
        if (c.showSaveDialog(this) != JFileChooser.APPROVE_OPTION) return;
        folder = c.getSelectedFile().getParentFile();
        try {
            save(v, c.getSelectedFile());
            tell("Salvo em " + c.getSelectedFile().getName() + ". No TunerStudio, abra a VE Table e importe a tabela.");
        } catch (Exception e) {
            tell("Não salvei: " + e.getMessage());
        }
    }

    static void save(Session.View v, File f) throws Exception {
        double[][] t = new double[v.load.length][v.rpm.length];
        for (int k = 0; k < v.now.length; k++) t[k / v.rpm.length][k % v.rpm.length] = Math.rint(v.kind == Session.Kind.LOG ? v.wanted[k] : v.now[k]);
        Files.write(f.toPath(), TableFile.ve(new Grid(v.rpm, v.load, t), v.kind == Session.Kind.LOG ? "Sugestão a partir de " + v.source : "Mapa em RAM").getBytes(StandardCharsets.UTF_8));
    }

    private void copy(Session.View v) {
        String text = Report.of(v, ecu) + (error.isEmpty() ? "" : "\nErro ao abrir: " + error + "\n");
        try {
            Toolkit.getDefaultToolkit().getSystemClipboard().setContents(new StringSelection(text), null);
            tell("Resumo copiado. Cole onde quiser.");
        } catch (Exception e) {
            tell("Não consegui copiar: " + e.getMessage());
        }
    }
}
