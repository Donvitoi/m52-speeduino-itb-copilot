package m52copilot;

import java.awt.BasicStroke;
import java.awt.Color;
import java.awt.Cursor;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.Graphics;
import java.awt.Graphics2D;
import java.awt.GraphicsConfiguration;
import java.awt.GraphicsEnvironment;
import java.awt.Insets;
import java.awt.Point;
import java.awt.Rectangle;
import java.awt.RenderingHints;
import java.awt.Shape;
import java.awt.Toolkit;
import java.awt.Window;
import java.awt.datatransfer.StringSelection;
import java.awt.event.ActionEvent;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.awt.event.MouseWheelEvent;
import java.awt.event.WindowStateListener;
import java.awt.geom.Arc2D;
import java.awt.geom.Ellipse2D;
import java.awt.geom.Path2D;
import java.awt.geom.Rectangle2D;
import java.awt.image.BufferedImage;
import java.io.File;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import javax.swing.AbstractAction;
import javax.swing.JComponent;
import javax.swing.JFileChooser;
import javax.swing.KeyStroke;
import javax.swing.SwingUtilities;
import javax.swing.Timer;
import javax.swing.filechooser.FileNameExtensionFilter;

/** The whole screen as one painted component: same look and behaviour under any look and feel TunerStudio may be running. */
final class Cockpit extends JComponent {
    private static final String[] VIEWS = {"VE", "Erro %", "Mudou %"};
    private static final String[] VOICES = {"Voz desligada", "Voz: só alertas", "Voz: guia"};
    private static final String[] VOICES_SHORT = {"Voz: off", "Voz: alerta", "Voz: guia"};
    private static final int[][] PRESETS = {{900, 560}, {1180, 740}, {1360, 840}, {1600, 960}};
    static final double SCALE_MIN = 0.70, SCALE_MAX = 1.50;
    static final int RES_MIN_W = 800, RES_MIN_H = 500, RES_DEFAULT_MAX_W = 1920, RES_DEFAULT_MAX_H = 1080;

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
    private String error = "", note = "", open = "", over = "", pressed = "", spoken = "", dragSlider = "";
    /** Precomputed header KPIs & button strings/colors built once per snapshot (RPM rounded to 10 in header only). */
    private static final class HeaderModel {
        final String tag, btnTitle, btnSub;
        final Color tagCol, btnFill, btnEdge, btnTitleCol, btnSubCol;
        final String[] vals;
        final Color[] cols;
        final int hash;

        HeaderModel(String tag, Color tagCol, String[] vals, Color[] cols,
                    String btnTitle, String btnSub, Color btnFill, Color btnEdge, Color btnTitleCol, Color btnSubCol) {
            this.tag = tag;
            this.tagCol = tagCol;
            this.vals = vals;
            this.cols = cols;
            this.btnTitle = btnTitle;
            this.btnSub = btnSub;
            this.btnFill = btnFill;
            this.btnEdge = btnEdge;
            this.btnTitleCol = btnTitleCol;
            this.btnSubCol = btnSubCol;
            int h = tag.hashCode() * 31 + tagCol.getRGB();
            h = h * 31 + btnTitle.hashCode();
            h = h * 31 + btnSub.hashCode();
            h = h * 31 + btnFill.getRGB();
            h = h * 31 + btnEdge.getRGB();
            for (int i = 0; i < vals.length; i++) {
                h = h * 31 + vals[i].hashCode();
                h = h * 31 + (cols[i] == null ? 0 : cols[i].getRGB());
            }
            this.hash = h;
        }
    }

    private Ink ink = Ink.NIGHT;
    private final Settings settings = new Settings();
    private Settings draftSettings;
    private double s = 1, uiScale = 1.0, scroll, scrollMax, detectedDeviceScale = 1.0;
    private volatile double cost, fps = 15;
    private int phase = -1, mode, voiceLevel;
    private int prefW = 1180, prefH = 740, dragResW = 1180, dragResH = 740;
    private boolean briefed, displayOpen, settingsOpen, dirty = true, wasMinimized, hasPainted;
    private Window[] listenedWindows = new Window[0];
    private Session.View lastHeaderView;
    private Ink lastHeaderInk;
    private boolean lastHeaderHot;
    private HeaderModel cachedHeader;
    private long lastVisualSig = Long.MIN_VALUE;
    private long lastPaintNs;
    volatile int repaints, skippedRepaints;
    java.util.function.BooleanSupplier minimizedProbe;
    private boolean noteWasActive;
    private Sheet sheet;
    private Point mouse = new Point(-99, -99);
    private int lastHoverCell = -1, lastTipX = -99, lastTipY = -99;
    private Rectangle2D scaleTrack, resTrack, dragTrack;
    private BufferedImage gridCache, goalsCache;
    private long gridImmSig = Long.MIN_VALUE, gridTintSig = Long.MIN_VALUE, goalsSig = Long.MIN_VALUE;
    private long lastGridBuildNs;
    private int cacheW, cacheH, gCacheW, gCacheH;
    volatile int gridBuilds;
    private final List<String[]> cachedGoalHits = new ArrayList<>();
    private final List<Rectangle2D> cachedGoalRects = new ArrayList<>();
    private final List<Runnable> cachedGoalRuns = new ArrayList<>();
    private double cachedScrollMax;
    private Voice voice;
    private boolean[] ready = {};
    private long[] flash = {};
    private long noteUntil, spokenAt, lastFrameNs;
    private File folder;
    private final Timer timer = new Timer(Settings.FLUENCY_DELAY_MS[Settings.FLUENCY_NORMAL], e -> tick());
    private final WindowStateListener windowStateListener = e -> {
        boolean nowMin = isMinimized();
        if (!nowMin && wasMinimized) {
            wasMinimized = false;
            dirty = true;
            timer.setDelay(windowActive() ? settings.targetDelayMs() : Settings.UNFOCUSED_DELAY_MS);
            tickBody();
        } else if (nowMin && !wasMinimized) {
            wasMinimized = true;
            timer.setDelay(Settings.MINIMIZED_DELAY_MS);
        }
    };

    Cockpit() {
        loadUiPrefs();
        dragResW = prefW;
        dragResH = prefH;
        setPreferredSize(new Dimension(prefW, prefH));
        setMinimumSize(new Dimension(760, 480));
        setOpaque(true);
        setDoubleBuffered(true);
        setFocusable(true);
        MouseAdapter m = new MouseAdapter() {
            @Override public void mouseMoved(MouseEvent e) { hover(e.getPoint()); }

            @Override public void mouseDragged(MouseEvent e) {
                if (!dragSlider.isEmpty()) {
                    updateSliderAt(dragSlider, e.getX(), false);
                    return;
                }
                hover(e.getPoint());
            }

            @Override public void mouseExited(MouseEvent e) { hover(new Point(-99, -99)); }

            @Override public void mousePressed(MouseEvent e) {
                requestFocusInWindow();
                hover(e.getPoint());
                if ("slider_escala".equals(over) || "slider_res".equals(over)) {
                    dragSlider = over;
                    dragTrack = "slider_escala".equals(over) ? scaleTrack : resTrack;
                    pressed = "";
                    updateSliderAt(dragSlider, e.getX(), false);
                    return;
                }
                pressed = over;
            }

            @Override public void mouseReleased(MouseEvent e) {
                if (!dragSlider.isEmpty()) {
                    String active = dragSlider;
                    updateSliderAt(active, e.getX(), true);
                    dragSlider = "";
                    dragTrack = null;
                    hover(e.getPoint());
                    return;
                }
                hover(e.getPoint());
                if (!over.isEmpty() && over.equals(pressed)) press(over);
                pressed = "";
            }

            @Override public void mouseWheelMoved(MouseWheelEvent e) {
                Hit bg = hits.get("display_bg");
                if (displayOpen && bg != null && bg.area.contains(e.getPoint())) return;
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
                dragSlider = "";
                dragTrack = null;
                if (sheet != null) sheet = null;
                else if (settingsOpen) settingsOpen = false;
                else if (displayOpen) displayOpen = false;
                dirty = true;
                repaint();
            }
        });
        // Solo-driver blind kill-switch: SPACE disarms immediately AND cancels any queued Burn over every tab/modal.
        getInputMap(WHEN_IN_FOCUSED_WINDOW).put(KeyStroke.getKeyStroke("SPACE"), "desarmar");
        getActionMap().put("desarmar", new AbstractAction() {
            @Override public void actionPerformed(ActionEvent e) {
                Session active = session();
                if (active != null) {
                    boolean wasArmed = active.view != null && active.view.armed;
                    boolean wasQueued = active.view != null && active.view.burnState == Tuner.BurnState.QUEUED;
                    sheet = null;
                    dragSlider = "";
                    dragTrack = null;
                    active.disarmNow("Acerto desligado pela tecla ESPAÇO (parada rápida).");
                    if (wasArmed && wasQueued) tell("ESPAÇO: acerto desligado e fila de Burn cancelada.");
                    else if (wasQueued) tell("ESPAÇO: fila de Burn cancelada.");
                    else if (wasArmed) tell("ESPAÇO: acerto desligado imediatamente.");
                    dirty = true;
                    repaint();
                }
            }
        });
    }

    private void syncWindowListener() {
        Window head = SwingUtilities.getWindowAncestor(this);
        int count = 0;
        boolean same = true;
        for (Window w = head; w != null; w = w.getOwner()) {
            if (count >= listenedWindows.length || listenedWindows[count] != w) same = false;
            count++;
        }
        if (same && count == listenedWindows.length) return;
        for (Window old : listenedWindows) old.removeWindowStateListener(windowStateListener);
        listenedWindows = new Window[count];
        int i = 0;
        for (Window w = head; w != null; w = w.getOwner()) {
            w.addWindowStateListener(windowStateListener);
            listenedWindows[i++] = w;
        }
    }

    @Override public void addNotify() {
        super.addNotify();
        syncWindowListener();
        timer.start();
    }

    @Override public void removeNotify() {
        timer.stop();
        for (Window old : listenedWindows) old.removeWindowStateListener(windowStateListener);
        listenedWindows = new Window[0];
        super.removeNotify();
    }

    void attach(Session session, TsEcu connection) {
        live = session;
        ecu = connection;
        error = "";
        if (live != null) {
            live.applySettings(settings);
            live.perfProvider = this::perfSnapshot;
        }
        speakFor(live);
        dirty = true;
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
        dragSlider = "";
        dragTrack = null;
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
        if (q != null) {
            q.applySettings(settings);
            q.perfProvider = this::perfSnapshot;
        }
        speakFor(q);
        q.start();
        dirty = true;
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

    double uiScale() { return uiScale; }

    int prefWidth() { return prefW; }

    int prefHeight() { return prefH; }

    Settings settings() { return settings.copy(); }

    int timerDelayMs() { return timer.getDelay(); }

    double deviceScale() { return detectedDeviceScale; }

    void applySettings(Settings next, boolean save) {
        if (next == null) return;
        settings.copyFrom(next);
        lastHeaderView = null;
        cachedHeader = null;
        if (live != null) live.applySettings(settings);
        if (other != null) other.applySettings(settings);
        timer.setDelay(isMinimized() ? Settings.MINIMIZED_DELAY_MS : windowActive() ? settings.targetDelayMs() : Settings.UNFOCUSED_DELAY_MS);
        dirty = true;
        if (save) saveUiPrefs();
        repaint();
    }

    double frameCostMs() { return cost; }

    int gridBuilds() { return gridBuilds; }

    int repaints() { return repaints; }

    int skippedRepaints() { return skippedRepaints; }

    Session.PerfSnapshot perfSnapshot() {
        return new Session.PerfSnapshot(fps, cost, repaints, skippedRepaints, gridBuilds);
    }

    static final long SAFETY_NET_NS = 1_000_000_000L;
    static final long TINT_REBUILD_INTERVAL_NS = 500_000_000L;

    static boolean shouldRepaint(long sig, long lastSig, boolean dirty, boolean animating, boolean noteChanged, long nowNs, long lastPaintNs, boolean hasPainted) {
        return dirty || !hasPainted || sig != lastSig || animating || noteChanged || (nowNs - lastPaintNs >= SAFETY_NET_NS);
    }

    boolean isMinimized() {
        if (minimizedProbe != null) return minimizedProbe.getAsBoolean();
        Window w = SwingUtilities.getWindowAncestor(this);
        while (w != null) {
            if (w instanceof java.awt.Frame && (((java.awt.Frame) w).getExtendedState() & java.awt.Frame.ICONIFIED) != 0) {
                return true;
            }
            w = w.getOwner();
        }
        return false;
    }

    private void invalidateCaches() {
        gridImmSig = Long.MIN_VALUE;
        gridTintSig = Long.MIN_VALUE;
        goalsSig = Long.MIN_VALUE;
        lastHeaderView = null;
        dirty = true;
    }

    static int[] maxWindowDims(Rectangle usable) {
        if (usable == null) return new int[] {RES_DEFAULT_MAX_W, RES_DEFAULT_MAX_H};
        return new int[] {Math.max(RES_MIN_W, usable.width), Math.max(RES_MIN_H, usable.height)};
    }

    static int[] sliderDims(double frac, Rectangle usable) {
        double f = Math.max(0.0, Math.min(1.0, frac));
        int[] max = maxWindowDims(usable);
        int rw = RES_MIN_W + (int) Math.round((f * (max[0] - RES_MIN_W)) / 20.0) * 20;
        int rh = RES_MIN_H + (int) Math.round((f * (max[1] - RES_MIN_H)) / 10.0) * 10;
        if (f >= 0.995) {
            rw = max[0];
            rh = max[1];
        } else {
            rw = Math.max(RES_MIN_W, Math.min(max[0], rw));
            rh = Math.max(RES_MIN_H, Math.min(max[1], rh));
        }
        return new int[] {rw, rh};
    }

    static String scaleLabel(double scale) {
        if (Math.abs(scale - Math.rint(scale)) < 0.05) {
            int k = (int) Math.rint(scale);
            return k >= 2 ? k + "x Retina" : k + "x";
        }
        return String.format(java.util.Locale.US, "%.1fx HiDPI", scale);
    }

    private double nativeScale(Graphics2D g) {
        double sc = 1.0;
        try {
            GraphicsConfiguration gc = getGraphicsConfiguration();
            if (gc != null && gc.getDefaultTransform() != null) sc = gc.getDefaultTransform().getScaleX();
        } catch (Throwable ignored) { }
        if (g != null && g.getTransform() != null) sc = Math.max(sc, g.getTransform().getScaleX());
        return Math.max(1.0, Math.min(3.0, sc));
    }

    private boolean windowActive() {
        Window win = SwingUtilities.getWindowAncestor(this);
        return win == null || win.isActive();
    }

    void setUiScale(double next, boolean save) {
        double clamped = Math.rint(Math.max(SCALE_MIN, Math.min(SCALE_MAX, next)) * 20.0) / 20.0;
        if (Math.abs(clamped - uiScale) > 1e-6) {
            uiScale = clamped;
            invalidateCaches();
            repaint();
        }
        if (save) saveUiPrefs();
    }

    void applyWindowSize(int w, int h) {
        Rectangle usable = usableScreenBounds();
        int[] max = maxWindowDims(usable);
        int cw = Math.max(RES_MIN_W, Math.min(max[0], w));
        int ch = Math.max(RES_MIN_H, Math.min(max[1], h));
        prefW = dragResW = cw;
        prefH = dragResH = ch;
        setPreferredSize(new Dimension(cw, ch));
        invalidateCaches();
        Window win = SwingUtilities.getWindowAncestor(this);
        if (win != null) {
            Insets ins = win.getInsets();
            int ww = cw + ins.left + ins.right;
            int wh = ch + ins.top + ins.bottom;
            if (usable != null) {
                ww = Math.min(ww, usable.width);
                wh = Math.min(wh, usable.height);
            }
            win.setSize(ww, wh);
            if (usable != null) {
                int nx = Math.max(usable.x, Math.min(win.getX(), usable.x + usable.width - ww));
                int ny = Math.max(usable.y, Math.min(win.getY(), usable.y + usable.height - wh));
                if (nx != win.getX() || ny != win.getY()) win.setLocation(nx, ny);
            }
            win.revalidate();
        } else {
            revalidate();
        }
        saveUiPrefs();
        repaint();
    }

    private void fitToScreen() {
        Rectangle usable = usableScreenBounds();
        int[] max = maxWindowDims(usable);
        applyWindowSize(max[0], max[1]);
        tell("Janela preenchida na área útil (" + prefW + "×" + prefH + ").");
    }

    private Rectangle usableScreenBounds() {
        if (GraphicsEnvironment.isHeadless()) return null;
        try {
            GraphicsConfiguration gc = getGraphicsConfiguration();
            if (gc == null) gc = GraphicsEnvironment.getLocalGraphicsEnvironment().getDefaultScreenDevice().getDefaultConfiguration();
            Rectangle b = new Rectangle(gc.getBounds());
            Insets in = Toolkit.getDefaultToolkit().getScreenInsets(gc);
            b.x += in.left;
            b.y += in.top;
            b.width = Math.max(RES_MIN_W, b.width - in.left - in.right);
            b.height = Math.max(RES_MIN_H, b.height - in.top - in.bottom);
            return b;
        } catch (Throwable ignored) {
            return null;
        }
    }

    private void updateSliderAt(String id, int mx, boolean done) {
        Rectangle2D track = (!dragSlider.isEmpty() && dragTrack != null)
                ? dragTrack
                : ("slider_escala".equals(id) ? scaleTrack : resTrack);
        if (track == null || track.getWidth() <= 1) return;
        double frac = Math.max(0.0, Math.min(1.0, (mx - track.getX()) / track.getWidth()));
        if ("slider_escala".equals(id)) {
            setUiScale(SCALE_MIN + frac * (SCALE_MAX - SCALE_MIN), done);
        } else {
            int[] dims = sliderDims(frac, usableScreenBounds());
            dragResW = dims[0];
            dragResH = dims[1];
            dirty = true;
            if (done) applyWindowSize(dims[0], dims[1]);
            else repaint();
        }
    }

    private static Path uiPrefsPath() {
        return Settings.defaultFile();
    }

    private void loadUiPrefs() {
        Path p = uiPrefsPath();
        if (p == null || !Files.isRegularFile(p)) return;
        settings.copyFrom(Settings.loadFrom(p));
        timer.setDelay(settings.targetDelayMs());
        Properties props = new Properties();
        try (InputStream in = Files.newInputStream(p)) {
            props.load(in);
            double sc = Double.parseDouble(props.getProperty("uiScale", "1.0"));
            if (Double.isFinite(sc)) uiScale = Math.rint(Math.max(SCALE_MIN, Math.min(SCALE_MAX, sc)) * 20.0) / 20.0;
            int w = Integer.parseInt(props.getProperty("prefW", "1180"));
            int h = Integer.parseInt(props.getProperty("prefH", "740"));
            int[] max = maxWindowDims(usableScreenBounds());
            prefW = Math.max(RES_MIN_W, Math.min(max[0], w));
            prefH = Math.max(RES_MIN_H, Math.min(max[1], h));
            if ("day".equals(props.getProperty("theme"))) ink = Ink.DAY;
        } catch (Exception ignored) {
            // fail-safe defaults
        }
    }

    private void saveUiPrefs() {
        Path p = uiPrefsPath();
        if (p == null) return;
        Properties props = new Properties();
        props.setProperty("uiScale", String.format(java.util.Locale.US, "%.2f", uiScale));
        props.setProperty("prefW", String.valueOf(prefW));
        props.setProperty("prefH", String.valueOf(prefH));
        props.setProperty("theme", ink == Ink.DAY ? "day" : "night");
        settings.writeInto(props);
        Settings.savePropertiesAsync(p, props);
    }

    private void hover(Point p) {
        mouse = p;
        String id = "";
        for (Map.Entry<String, Hit> e : hits.entrySet()) if (e.getValue().area.contains(p)) id = e.getKey();
        boolean changed = !id.equals(over);
        if (changed) {
            over = id;
            setCursor(Cursor.getPredefinedCursor(id.isEmpty() || hits.get(id).run == null ? Cursor.DEFAULT_CURSOR : Cursor.HAND_CURSOR));
        }
        // Avoid 120 Hz mouseMoved repaint storms on macOS: repaint only when hover target, map cell, or active tooltip moves meaningfully.
        if (changed) {
            lastHoverCell = -1;
            lastTipX = p.x;
            lastTipY = p.y;
            dirty = true;
            repaint();
            return;
        }
        if ("mapa".equals(id)) {
            Hit h = hits.get(id);
            Session q = session();
            Session.View v = q == null ? null : q.view;
            if (h != null && v != null && v.rpm != null && v.load != null) {
                int c = v.rpm.length, n = v.load.length;
                int ci = Math.max(0, Math.min(c - 1, (int) ((p.x - h.area.getX()) / h.area.getWidth() * c)));
                int cj = Math.max(0, Math.min(n - 1, (int) ((h.area.getMaxY() - p.y) / h.area.getHeight() * n)));
                int cell = cj * c + ci;
                if (cell != lastHoverCell || Math.abs(p.x - lastTipX) + Math.abs(p.y - lastTipY) >= 12) {
                    lastHoverCell = cell;
                    lastTipX = p.x;
                    lastTipY = p.y;
                    dirty = true;
                    repaint();
                }
            }
        } else if (!id.isEmpty()) {
            Hit h = hits.get(id);
            if (h != null && !h.tip.isEmpty() && Math.abs(p.x - lastTipX) + Math.abs(p.y - lastTipY) >= 12) {
                lastTipX = p.x;
                lastTipY = p.y;
                dirty = true;
                repaint();
            }
        }
    }

    private void tell(String text) {
        note = text;
        noteUntil = System.currentTimeMillis() + 6000;
        repaint();
    }

    private void speakFor(Session q) {
        if (q != null) q.voice = t -> { if (voice != null && voiceLevel > 0) voice.say(t); };
    }

    private HeaderModel headerModel(Session.View v) {
        boolean hot = over.equals("acerto");
        if (cachedHeader != null && v == lastHeaderView && ink == lastHeaderInk && hot == lastHeaderHot) {
            return cachedHeader;
        }
        String tag = v.kind == Session.Kind.LIVE ? !v.connected ? "sem conexão" : v.replay ? "log em reprodução?" : "ao vivo" : v.kind == Session.Kind.PRACTICE ? "treino: carro virtual" : v.source.toLowerCase();
        Color tagCol = v.kind == Session.Kind.PRACTICE ? ink.rich : v.kind == Session.Kind.LOG ? ink.lean : v.replay ? ink.warn : v.connected ? ink.good : ink.soft;
        Frame f = v.connected ? v.frame : null;
        String[] value = {"–", "–", "–", "–", "–", "–", "–"};
        Color[] c = new Color[7];
        if (f != null) {
            double l = f.afr / v.stoich, t = f.target / v.stoich, e = l / t - 1;
            long rpm10 = Math.round(f.rpm / 10.0) * 10L;
            value = new String[] {
                    Coach.rpm(rpm10),
                    String.valueOf(Math.round(f.load)),
                    String.format(Tuner.BR, "%.0f%%", v.pedal.linear(f.tps)),
                    String.format(Tuner.BR, "%.2f", l),
                    String.format(Tuner.BR, "%.2f", t),
                    Math.round(f.clt) + "°",
                    Math.round(f.ego) + "%"
            };
            if (f.running() && !f.dfco && !f.overrun()) c[3] = Math.abs(e) <= .03 ? ink.good : e > 0 ? ink.lean : ink.rich;
            c[5] = f.clt >= settings.pauseTemp ? ink.stop : (f.clt >= 100 || f.clt >= settings.releaseTemp()) ? ink.warn : null;
        }
        Color fill = v.live ? ink.accent : ink.panel;
        Color btnFill = hot ? Ink.mix(fill, ink.text, .08) : fill;
        Color btnEdge = v.armed && !v.live ? ink.warn : ink.accent;
        String btnTitle = v.live ? "ACERTANDO" : v.armed ? "EM PAUSA" : "LIGAR ACERTO";
        Color btnTitleCol = v.live ? ink.onAccent : v.armed ? ink.warn : ink.accent;
        String btnSub = v.live ? "toque para desligar"
                : v.armed && !v.hold.isEmpty() ? (v.hold.startsWith("Conferindo a tabela: varie") ? "Conferindo VE " + v.proveHave + "/" + v.proveNeed : v.hold)
                : v.armed ? "toque para desligar" : "corrige a VE em RAM";
        Color btnSubCol = v.live ? ink.onAccent : v.armed && !v.hold.isEmpty() ? ink.warn : ink.soft;
        cachedHeader = new HeaderModel(tag, tagCol, value, c, btnTitle, btnSub, btnFill, btnEdge, btnTitleCol, btnSubCol);
        lastHeaderView = v;
        lastHeaderInk = ink;
        lastHeaderHot = hot;
        return cachedHeader;
    }

    long currentVisualSignature() {
        Session q = session();
        Session.View v = q == null ? null : q.view;
        if (v == null) return error.hashCode() * 31L + (ink == Ink.NIGHT ? 1 : 2);
        int p = phase < 0 ? v.phase : phase;
        return visualSignature(q, v, p, headerModel(v));
    }

    private long visualSignature(Session q, Session.View v, int p, HeaderModel hm) {
        long h = 0xcbf29ce484222325L;
        // Layout & UI state
        h = (h ^ System.identityHashCode(q)) * 0x100000001b3L;
        h = (h ^ getWidth()) * 0x100000001b3L;
        h = (h ^ getHeight()) * 0x100000001b3L;
        h = (h ^ (int) Math.round(uiScale * 100)) * 0x100000001b3L;
        h = (h ^ (ink == Ink.NIGHT ? 1 : 2)) * 0x100000001b3L;
        h = (h ^ mode) * 0x100000001b3L;
        h = (h ^ p) * 0x100000001b3L;
        h = (h ^ phase) * 0x100000001b3L;
        h = (h ^ open.hashCode()) * 0x100000001b3L;
        h = (h ^ over.hashCode()) * 0x100000001b3L;
        h = (h ^ pressed.hashCode()) * 0x100000001b3L;
        h = (h ^ ((displayOpen ? 1 : 0) | (settingsOpen ? 2 : 0) | (sheet != null ? 4 : 0))) * 0x100000001b3L;
        h = (h ^ System.identityHashCode(sheet)) * 0x100000001b3L;
        h = (h ^ (int) Math.round(scroll)) * 0x100000001b3L;
        h = (h ^ dragSlider.hashCode()) * 0x100000001b3L;
        if (System.currentTimeMillis() < noteUntil) h = (h ^ note.hashCode()) * 0x100000001b3L;
        if (settingsOpen && draftSettings != null) {
            h = (h ^ draftSettings.summary().hashCode()) * 0x100000001b3L;
        }
        // Session & safety flags (EXACT, never quantized!)
        int flags = (v.armed ? 1 : 0) | (v.live ? 2 : 0) | (v.verified ? 4 : 0) | (v.proven ? 8 : 0)
                | (v.connected ? 16 : 0) | (v.replay ? 32 : 0) | (v.learning ? 64 : 0)
                | (v.thermalPaused ? 128 : 0) | (v.rearmPending ? 256 : 0)
                | (v.itb ? 512 : 0) | (v.track ? 1024 : 0) | (v.finished ? 2048 : 0)
                | (v.revert ? 4096 : 0) | (v.canBurn ? 8192 : 0) | (v.canAcceptNewBase ? 16384 : 0)
                | (v.restoreFromDisk ? 32768 : 0);
        h = (h ^ flags) * 0x100000001b3L;
        h = (h ^ v.kind.ordinal()) * 0x100000001b3L;
        h = (h ^ v.source.hashCode()) * 0x100000001b3L;
        h = (h ^ v.caps.token.hashCode()) * 0x100000001b3L;
        h = (h ^ v.hold.hashCode()) * 0x100000001b3L;
        h = (h ^ v.reason.hashCode()) * 0x100000001b3L;
        h = (h ^ v.burnState.ordinal()) * 0x100000001b3L;
        h = (h ^ v.burnMessage.hashCode()) * 0x100000001b3L;
        h = (h ^ v.restoreDiffCount) * 0x100000001b3L;
        h = (h ^ v.restoreSavedAtMs) * 0x100000001b3L;
        h = (h ^ v.regionFocus) * 0x100000001b3L;
        h = (h ^ v.edited) * 0x100000001b3L;
        h = (h ^ v.limit) * 0x100000001b3L;
        h = (h ^ v.spike) * 0x100000001b3L;
        h = (h ^ v.next) * 0x100000001b3L;
        h = (h ^ v.proveHave) * 0x100000001b3L;
        h = (h ^ v.proveNeed) * 0x100000001b3L;
        h = (h ^ v.writes) * 0x100000001b3L;
        h = (h ^ v.reboots) * 0x100000001b3L;
        h = (h ^ Math.round(v.steady * 100)) * 0x100000001b3L;
        h = (h ^ Math.round(v.played * 100)) * 0x100000001b3L;
        // Settings
        Settings st = v.settings != null ? v.settings : settings;
        h = (h ^ st.pauseTemp) * 0x100000001b3L;
        h = (h ^ st.criticalTemp) * 0x100000001b3L;
        h = (h ^ st.minClt) * 0x100000001b3L;
        h = (h ^ (st.autoRearmGap ? 1 : 0)) * 0x100000001b3L;
        h = (h ^ st.fluency) * 0x100000001b3L;
        // Header model (exact rendered strings & colors)
        h = (h ^ hm.hash) * 0x100000001b3L;
        // Coach fields
        Coach c = Coach.of(v, p);
        h = (h ^ c.tone) * 0x100000001b3L;
        h = (h ^ c.cell) * 0x100000001b3L;
        h = (h ^ c.head.hashCode()) * 0x100000001b3L;
        h = (h ^ c.sub.hashCode()) * 0x100000001b3L;
        h = (h ^ Math.round(c.part * 100)) * 0x100000001b3L;
        // Events (size + last 2 entries exact)
        int en = v.events == null ? 0 : v.events.size();
        h = (h ^ en) * 0x100000001b3L;
        for (int i = Math.max(0, en - 2); i < en; i++) {
            Tuner.Event ev = v.events.get(i);
            h = (h ^ ev.level.ordinal()) * 0x100000001b3L;
            h = (h ^ ev.text.hashCode()) * 0x100000001b3L;
            h = (h ^ Double.doubleToLongBits(ev.t)) * 0x100000001b3L;
        }
        // Lambda bar & map dot/trail quantized to 2 px
        Frame f = v.frame;
        if (f != null && v.connected) {
            h = (h ^ (f.dfco ? 1 : 0)) * 0x100000001b3L;
            h = (h ^ (f.overrun() ? 1 : 0)) * 0x100000001b3L;
            h = (h ^ Math.round(f.afr / v.stoich * 100)) * 0x100000001b3L;
            h = (h ^ Math.round(f.target / v.stoich * 100)) * 0x100000001b3L;
            if (f.running() && v.rpm != null && v.load != null && getWidth() > 0 && getHeight() > 0) {
                double w = getWidth(), hh = getHeight();
                double autoS = Math.max(.62, Math.min(1.35, Math.min(w / 1180.0, hh / 740.0)));
                double ls = Math.max(.58, Math.min(1.60, autoS * uiScale));
                double m = 12 * ls, side = Math.min(w * .42, Math.max(250 * ls, Math.min(430 * ls, w * .335)));
                boolean showFocus = v.kind != Session.Kind.LOG;
                double gw = Math.max(60, Math.max(300 * ls, w - 2 * m - side - 10 * ls) - 50 * ls);
                double body = Math.max(180 * ls, hh - (m + 108 * ls) - 36 * ls - 2 * m);
                double gh = Math.max(60, body - (showFocus ? 108 : 86) * ls);
                double cw = gw / v.rpm.length, ch = gh / v.load.length;
                int dx = (int) Math.floor((index(v.rpm, f.rpm) + .5) * cw / 2.0);
                int dy = (int) Math.floor((v.load.length - .5 - index(v.load, f.load)) * ch / 2.0);
                h = (h ^ dx) * 0x100000001b3L;
                h = (h ^ dy) * 0x100000001b3L;
                for (int i = 0; i < v.trail.length; i++) {
                    int ax = (int) Math.floor((index(v.rpm, v.trail[i][0]) + .5) * cw / 2.0);
                    int ay = (int) Math.floor((v.load.length - .5 - index(v.load, v.trail[i][1])) * ch / 2.0);
                    h = (h ^ ((ax << 16) ^ (ay & 0xffff))) * 0x100000001b3L;
                }
            }
        }
        // Grid & goals hashes (immediate + tint)
        h = (h ^ gridImmediateSignature(v, Math.max(16, getWidth()), Math.max(16, getHeight()), detectedDeviceScale)) * 0x100000001b3L;
        h = (h ^ gridTintSignature(v)) * 0x100000001b3L;
        h = (h ^ goalsSignature(q, v, p, Math.max(16, getWidth()), Math.max(16, getHeight()), detectedDeviceScale)) * 0x100000001b3L;
        if (lastHoverCell >= 0) h = (h ^ lastHoverCell) * 0x100000001b3L;
        return h;
    }

    private void tick() {
        if (!isShowing()) return;
        tickBody();
    }

    /** Package-private test hook for deterministic headless verification of tick/signature/minimized logic. */
    void tickForTest() {
        tickBody();
    }

    private void tickBody() {
        syncWindowListener();
        Session q = session();
        Session.View v = q == null ? null : q.view;
        long t = System.currentTimeMillis();
        long nowNs = System.nanoTime();
        boolean minimized = isMinimized();
        boolean active = windowActive();
        int targetDelay = minimized
                ? Settings.MINIMIZED_DELAY_MS
                : !dragSlider.isEmpty()
                ? Math.min(settings.targetDelayMs(), 33)
                : active ? settings.targetDelayMs() : Settings.UNFOCUSED_DELAY_MS;
        if (timer.getDelay() != targetDelay) timer.setDelay(targetDelay);

        boolean flashActive = false;
        boolean animating = !dragSlider.isEmpty();
        if (v != null) {
            if (ready.length != v.settled.length) {
                ready = v.settled.clone();
                flash = new long[ready.length];
            }
            for (int k = 0; k < ready.length; k++) {
                if (v.settled[k] != ready[k]) {
                    ready[k] = v.settled[k];
                    if (ready[k]) flash[k] = t;
                }
                if (t - flash[k] < 800) flashActive = true;
            }
            if (flashActive) animating = true;
            if (v.kind == Session.Kind.LOG && !v.finished) animating = true;
            // Always run voice-guide logic even while minimized!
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
        if (minimized) {
            wasMinimized = true;
            skippedRepaints++;
            return;
        }
        if (wasMinimized) {
            wasMinimized = false;
            dirty = true;
        }
        boolean noteActive = t < noteUntil;
        boolean noteChanged = noteActive != noteWasActive;
        noteWasActive = noteActive;
        long sig = v == null ? (error.hashCode() * 31L + (ink == Ink.NIGHT ? 1 : 2)) : visualSignature(q, v, phase < 0 ? v.phase : phase, headerModel(v));
        if (shouldRepaint(sig, lastVisualSig, dirty, animating, noteChanged, nowNs, lastPaintNs, hasPainted)) {
            dirty = false;
            lastVisualSig = sig;
            repaints++;
            repaint();
        } else {
            skippedRepaints++;
        }
    }

    // ---------------------------------------------------------------- painting

    @Override protected void paintComponent(Graphics g0) {
        if (isMinimized()) {
            skippedRepaints++;
            return;
        }
        lastPaintNs = System.nanoTime();
        hasPainted = true;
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
            long end = System.nanoTime();
            double ms = (end - begun) / 1e6;
            cost = cost <= 0 ? ms : cost + (ms - cost) * .20;
            if (lastFrameNs > 0) {
                double dt = (end - lastFrameNs) / 1e9;
                if (dt > 0.005 && dt < 1.0) fps += ((1.0 / dt) - fps) * .15;
            }
            lastFrameNs = end;
        }
    }

    private void draw(Graphics2D g) {
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
        g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
        g.setRenderingHint(RenderingHints.KEY_FRACTIONALMETRICS, RenderingHints.VALUE_FRACTIONALMETRICS_OFF);
        g.setRenderingHint(RenderingHints.KEY_STROKE_CONTROL, RenderingHints.VALUE_STROKE_DEFAULT);
        g.setRenderingHint(RenderingHints.KEY_RENDERING, RenderingHints.VALUE_RENDER_SPEED);
        detectedDeviceScale = nativeScale(g);
        double w = getWidth(), h = getHeight();
        double autoS = Math.max(.62, Math.min(1.35, Math.min(w / 1180.0, h / 740.0)));
        s = Math.max(.58, Math.min(1.60, autoS * uiScale));
        ink.s = s;
        hits.clear();
        g.setColor(ink.back);
        g.fillRect(0, 0, (int) w, (int) h);
        Session q = session();
        Session.View v = q == null ? null : q.view;
        double m = 12 * s;
        if (v == null) {
            blank(g, w, h);
            lastVisualSig = error.hashCode() * 31L + (ink == Ink.NIGHT ? 1 : 2);
        } else {
            int p = phase < 0 ? v.phase : phase;
            q.focus = p;
            HeaderModel hm = headerModel(v);
            header(g, q, v, hm, m, m, w - 2 * m, 50 * s);
            double y = m + 58 * s, foot = 36 * s;
            double side = Math.min(w * .42, Math.max(250 * s, Math.min(430 * s, w * .335)));
            rail(g, q, v, p, m, y, w - 2 * m, 40 * s);
            y += 50 * s;
            double body = Math.max(180 * s, h - y - foot - 2 * m);
            map(g, q, v, p, m, y, Math.max(300 * s, w - 2 * m - side - 10 * s), body);
            side(g, q, v, p, w - m - side, y, side, body);
            footer(g, q, v, m, h - m - foot, w - 2 * m, foot);
            if (displayOpen && !settingsOpen && sheet == null) {
                double barH = 92 * s;
                displayBar(g, m, Math.max(m + 60 * s, h - m - foot - barH - 8 * s), w - 2 * m, barH);
            }
        }
        if (settingsOpen && sheet == null) settingsSheet(g, w, h);
        else if (sheet != null) sheet(g, v, w, h);
        else if (dragSlider.isEmpty()) tip(g, v, w, h);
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

    private void header(Graphics2D g, Session q, Session.View v, HeaderModel hm, double x, double y, double w, double h) {
        stripes(g, x, y + 8 * s, 22 * s);
        double leftW = Math.min(196 * s, w * .22);
        double a = x + 34 * s;
        ink.put(g, "M52 Co-Pilot", a, y + 25 * s, Math.max(60, leftW - 36 * s), 0, ink.head(20), ink.text);
        ink.put(g, hm.tag, a, y + 41 * s, Math.max(60, leftW - 36 * s), 0, ink.text(11, true), hm.tagCol);
        double right = v.kind == Session.Kind.LOG ? 0 : Math.min(208 * s, w * .25);
        String[] label = {"RPM", v.itb ? "carga ITB" : "MAP kPa", "pedal", "λ", "alvo λ", "água", "correção"};
        double from = x + leftW, step = Math.max(28, (w - leftW - right) / 7);
        Font valFont = ink.head(Math.min(23, Math.max(13, (step / s) * .38)));
        for (int i = 0; i < 7; i++) {
            double cx = from + step * (i + .5);
            ink.put(g, hm.vals[i], cx, y + 27 * s, step - 4, .5, valFont, hm.cols[i] == null ? ink.text : hm.cols[i]);
            ink.put(g, label[i], cx, y + 42 * s, step - 2, .5, ink.text(10.5, false), ink.soft);
        }
        if (right == 0) return;
        double bw = Math.max(110, right - 12 * s), bx = x + w - bw;
        ink.box(g, bx, y + 2 * s, bw, h - 6 * s, 10, hm.btnFill, hm.btnEdge, 2);
        ink.put(g, hm.btnTitle, bx + bw / 2, y + 23 * s, bw - 14 * s, .5, ink.head(Math.min(17, bw / s * .10)), hm.btnTitleCol);
        ink.put(g, hm.btnSub, bx + bw / 2, y + 38 * s, bw - 10 * s, .5, ink.text(10.5, false), hm.btnSubCol);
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
        double left = x + 40 * s, top = y + (showFocusBar ? 62 : 40) * s, gw = Math.max(60, w - 50 * s), gh = Math.max(60, h - (showFocusBar ? 108 : 86) * s), cw = gw / c, ch = gh / n;
        drawCachedGrid(g, v, x + 2 * s, top - 2 * s, left, top, gw, gh, c, n, cw, ch);
        double phaseNow = (System.currentTimeMillis() % 1400) / 1400.0, pulse = .5 + .5 * Math.sin(phaseNow * 2 * Math.PI);
        for (int k = 0; k < flash.length && k < v.now.length; k++) {
            double age = (System.currentTimeMillis() - flash[k]) / 800.0;
            if (age >= 1) continue;
            double cx = left + (k % c + .5) * cw, cy = top + (n - .5 - k / c) * ch, r = (8 + 26 * age) * s;
            g.setColor(Ink.clear(ink.good, 1 - age));
            g.setStroke(ink.stroke(3.0));
            g.drawOval((int) Math.round(cx - r), (int) Math.round(cy - r), (int) Math.round(2 * r), (int) Math.round(2 * r));
        }
        if (v.next >= 0 && !v.learning && v.verified) {
            double cx = left + v.next % c * cw, cy = top + (n - 1 - v.next / c) * ch, grow = 2 * s + pulse * 2.5 * s;
            ink.box(g, cx - grow, cy - grow, cw + 2 * grow, ch + 2 * grow, 5, null, Ink.clear(ink.accent, .35 + .65 * pulse), 2.6);
        }
        Frame f = v.frame;
        if (f != null && v.connected && f.running() && v.kind != Session.Kind.LOG) {
            Shape clip = g.getClip();
            g.clipRect((int) (left - 4 * s), (int) (top - 4 * s), (int) (gw + 8 * s), (int) (gh + 8 * s));
            int px = Integer.MIN_VALUE, py = 0;
            g.setStroke(ink.stroke(2.4));
            for (int i = 0; i < v.trail.length; i++) {
                int ax = (int) Math.round(left + (index(v.rpm, v.trail[i][0]) + .5) * cw);
                int ay = (int) Math.round(top + (n - .5 - index(v.load, v.trail[i][1])) * ch);
                if (px != Integer.MIN_VALUE) {
                    g.setColor(Ink.clear(ink.accent, .55 * i / v.trail.length));
                    g.drawLine(px, py, ax, ay);
                }
                px = ax;
                py = ay;
            }
            double a = left + (index(v.rpm, f.rpm) + .5) * cw, b = top + (n - .5 - index(v.load, f.load)) * ch, r = (v.learning ? 9 + 2 * pulse : 8) * s;
            g.setColor(Ink.clear(v.learning ? ink.good : ink.accent, .3));
            g.fillOval((int) Math.round(a - r - 4 * s), (int) Math.round(b - r - 4 * s), (int) Math.round(2 * (r + 4 * s)), (int) Math.round(2 * (r + 4 * s)));
            g.setColor(ink.back);
            g.fillOval((int) Math.round(a - r), (int) Math.round(b - r), (int) Math.round(2 * r), (int) Math.round(2 * r));
            g.setColor(v.learning ? ink.good : ink.accent);
            g.fillOval((int) Math.round(a - r + 2.5 * s), (int) Math.round(b - r + 2.5 * s), (int) Math.round(2 * (r - 2.5 * s)), (int) Math.round(2 * (r - 2.5 * s)));
            g.setClip(clip);
        }
        double lx = left, ly = y + h - 11 * s;
        String[] name = mode == 2 ? new String[] {"acrescentou combustível", "retirou"} : new String[] {"falta combustível", "sobra", "no alvo", "sem medida"};
        Color[] key = {ink.lean, ink.rich, ink.good, ink.raised};
        for (int i = 0; i < name.length; i++) {
            ink.box(g, lx, ly - 9 * s, 11 * s, 11 * s, 3, key[i] == ink.raised ? ink.raised : Ink.mix(ink.raised, key[i], .7), key[i] == ink.raised ? ink.line : null, 1);
            lx += 16 * s + ink.put(g, name[i], lx + 16 * s, ly, 200 * s, 0, ink.text(11, false), ink.soft) + 14 * s;
        }
        ink.put(g, (v.itb ? "vertical: % de carga ITB" : "vertical: MAP em kPa") + " · horizontal: RPM", x + w - 14 * s, ly, Math.max(40, w - (lx - x) - 20 * s), 1, ink.text(11, false), ink.soft);
        hit("mapa", left, top, gw, gh, null, "");
    }

    /** Renders the 16x16 VE grid and axis labels into a cached offscreen image at native deviceScale (tint-only <= 2x/s). */
    private void drawCachedGrid(Graphics2D g, Session.View v, double ox, double oy, double left, double top, double gw, double gh, int c, int n, double cw, double ch) {
        double logicalW = Math.max(40, (left - ox) + gw + 8 * s);
        double logicalH = Math.max(40, (top - oy) + gh + 18 * s);
        double bufScale = nativeScale(g);
        int bw = Math.max(16, (int) Math.ceil(logicalW * bufScale));
        int bh = Math.max(16, (int) Math.ceil(logicalH * bufScale));
        long immSig = gridImmediateSignature(v, bw, bh, bufScale);
        long tintSig = gridTintSignature(v);
        long nowNs = System.nanoTime();
        boolean mustRebuild = gridCache == null || cacheW != bw || cacheH != bh || immSig != gridImmSig;
        boolean tintRebuild = !mustRebuild && tintSig != gridTintSig && (nowNs - lastGridBuildNs >= TINT_REBUILD_INTERVAL_NS);
        if (mustRebuild || tintRebuild) {
            if (gridCache == null || cacheW != bw || cacheH != bh) {
                gridCache = new BufferedImage(bw, bh, BufferedImage.TYPE_INT_RGB);
                cacheW = bw;
                cacheH = bh;
            }
            Graphics2D cg = gridCache.createGraphics();
            try {
                cg.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
                cg.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
                cg.setRenderingHint(RenderingHints.KEY_FRACTIONALMETRICS, RenderingHints.VALUE_FRACTIONALMETRICS_OFF);
                cg.setRenderingHint(RenderingHints.KEY_RENDERING, RenderingHints.VALUE_RENDER_SPEED);
                cg.scale(bufScale, bufScale);
                cg.setColor(ink.panel);
                cg.fillRect(0, 0, (int) Math.ceil(logicalW) + 2, (int) Math.ceil(logicalH) + 2);
                double gx = left - ox, gy = top - oy;
                Font number = ink.text(Math.min(13.5, Math.max(7.5, ch / s * .46)), true);
                Font axis = ink.text(10.5, false);
                Color dimText = Ink.mix(ink.panel, ink.soft, .55);
                Color focusEdge = Ink.clear(ink.warn, .45);
                for (int k = 0; k < v.now.length; k++) {
                    int i = k % c, j = k / c;
                    double cx = gx + i * cw, cy = gy + (n - 1 - j) * ch;
                    boolean outOfFocus = v.regionFocus >= 0 && v.region[k] != v.regionFocus;
                    boolean inFocus = v.regionFocus >= 0 && v.region[k] == v.regionFocus;
                    Color cellCol = shade(v, k);
                    cg.setColor(outOfFocus ? Ink.mix(cellCol, ink.panel, .48) : cellCol);
                    int rx = (int) Math.round(cx + .8 * s), ry = (int) Math.round(cy + .8 * s);
                    int rw = Math.max(1, (int) Math.round(cw - 1.6 * s)), rh = Math.max(1, (int) Math.round(ch - 1.6 * s));
                    cg.fillRect(rx, ry, rw, rh);
                    if (inFocus) {
                        cg.setColor(focusEdge);
                        cg.setStroke(ink.stroke(1.1));
                        cg.drawRect(rx, ry, Math.max(1, rw - 1), Math.max(1, rh - 1));
                    }
                    double shown = v.kind == Session.Kind.LOG && mode == 2 ? v.wanted[k] / v.base[k] - 1 : mode == 0 ? 0 : mode == 1 ? v.need[k] : v.now[k] / v.base[k] - 1;
                    boolean blank = mode == 1 && v.seconds[k] < .15 || mode == 2 && Math.abs(shown) < .002;
                    String text = mode == 0 ? String.valueOf(Math.round(v.now[k])) : blank ? "·" : Math.abs(shown) < .005 ? "0" : String.format(Tuner.BR, "%+.0f", shown * 100);
                    ink.put(cg, text, cx + cw / 2, cy + ch / 2 + number.getSize2D() * .36, cw, .5, number, (outOfFocus || (v.region[k] < 0 && v.seconds[k] < .15)) ? dimText : ink.text);
                    if (v.lean[k] > .5 && !v.settled[k]) {
                        cg.setColor(ink.lean);
                        cg.fillRect((int) Math.round(cx + 1.5 * s), (int) Math.round(cy + 1.5 * s), Math.max(2, (int) Math.round(3 * s)), Math.max(1, (int) Math.round(ch - 3 * s)));
                    }
                    if (v.settled[k]) {
                        cg.setColor(ink.good);
                        int dr = Math.max(3, (int) Math.round(4 * s));
                        cg.fillOval((int) Math.round(cx + cw - 7 * s), (int) Math.round(cy + 3 * s), dr, dr);
                    }
                }
                for (int j = 0; j < n; j++) ink.put(cg, String.valueOf((int) v.load[j]), gx - 7 * s, gy + (n - 1 - j) * ch + ch / 2 + 3.6 * s, 34 * s, 1, axis, ink.soft);
                for (int i = 0; i < c; i++) ink.put(cg, String.valueOf((int) v.rpm[i]), gx + i * cw + cw / 2, gy + gh + 13 * s, cw + 4 * s, .5, axis, ink.soft);
            } finally {
                cg.dispose();
            }
            gridImmSig = immSig;
            gridTintSig = tintSig;
            lastGridBuildNs = nowNs;
            gridBuilds++;
        }
        g.drawImage(gridCache, (int) Math.round(ox), (int) Math.round(oy), (int) Math.round(logicalW), (int) Math.round(logicalH), null);
    }

    /** Structural/value signature: always rebuilds gridCache immediately (VE value, settled, mode, theme, size, focus). */
    private long gridImmediateSignature(Session.View v, int bw, int bh, double bufScale) {
        long h = 0xcbf29ce484222325L;
        h = (h ^ bw) * 0x100000001b3L;
        h = (h ^ bh) * 0x100000001b3L;
        h = (h ^ (int) Math.round(bufScale * 100)) * 0x100000001b3L;
        h = (h ^ (int) Math.round(s * 100)) * 0x100000001b3L;
        h = (h ^ (ink == Ink.NIGHT ? 1 : 2)) * 0x100000001b3L;
        h = (h ^ mode) * 0x100000001b3L;
        h = (h ^ (v.regionFocus + 8)) * 0x100000001b3L;
        h = (h ^ v.kind.ordinal()) * 0x100000001b3L;
        h = (h ^ v.rpm.length) * 0x100000001b3L;
        h = (h ^ v.load.length) * 0x100000001b3L;
        for (double r : v.rpm) h = (h ^ (int) Math.round(r * 10)) * 0x100000001b3L;
        for (double l : v.load) h = (h ^ (int) Math.round(l * 10)) * 0x100000001b3L;
        for (int k = 0; k < v.now.length; k++) {
            int packed = ((int) Math.round(v.now[k]) & 0x1ff)
                    | ((v.settled[k] ? 1 : 0) << 9)
                    | ((v.lean[k] > .5 ? 1 : 0) << 10)
                    | (((v.region[k] + 2) & 7) << 11)
                    | ((v.seconds[k] >= .15 ? 1 : 0) << 14);
            h = (h ^ packed) * 0x100000001b3L;
            if (mode == 1) {
                h = (h ^ (int) Math.round(v.need[k] * 100)) * 0x100000001b3L;
            } else if (mode == 2) {
                h = (h ^ (int) Math.round(v.base[k] * 10)) * 0x100000001b3L;
                h = (h ^ (int) Math.round((v.kind == Session.Kind.LOG ? v.wanted[k] : v.now[k]) * 10)) * 0x100000001b3L;
            }
        }
        return h;
    }

    /** Tint-only signature (color shading in VE mode): rate-limited to at most 2 rebuilds/s. */
    private long gridTintSignature(Session.View v) {
        long h = 0xcbf29ce484222325L;
        for (int k = 0; k < v.now.length; k++) {
            int needQ = Math.max(0, Math.min(1023, (int) Math.round(v.need[k] * 100) + 512));
            int sdQ = Math.min(15, (int) Math.round(v.sd[k] * 50));
            h = (h ^ (needQ | (sdQ << 10))) * 0x100000001b3L;
        }
        return h;
    }

    /** Continuous position on a table axis, 0..n-1 (zero allocations, exact NaN parity with Learner.interp). */
    private static double index(double[] axis, double v) {
        int n = axis.length;
        if (n <= 1 || !Double.isFinite(v) || v <= axis[0]) return 0;
        if (v >= axis[n - 1]) return n - 1;
        for (int k = 1; k < n; k++) {
            if (v <= axis[k]) return (k - 1) + (v - axis[k - 1]) / Math.max(1e-9, axis[k] - axis[k - 1]);
        }
        return n - 1;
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
        boolean recentWarnOrStop = n > 0 && v.events.get(n - 1).level != Tuner.Level.INFO;
        if (System.currentTimeMillis() < noteUntil) ink.para(g, note, x + 14 * s, ey + 21 * s, w - 28 * s, 3, 16, ink.text(12.5, true), ink.accent);
        else if (!recentWarnOrStop && (v.burnState == Tuner.BurnState.QUEUED || !v.burnMessage.isEmpty()))
            ink.para(g, v.burnMessage, x + 14 * s, ey + 21 * s, w - 28 * s, 3, 16, ink.text(12.0, true),
                    v.burnState == Tuner.BurnState.CONFIRMED ? ink.good
                            : v.burnState == Tuner.BurnState.QUEUED ? ink.warn
                            : ink.accent);
        else if (n == 0) ink.para(g, "Avisos importantes aparecem aqui: reinício da ECU, temperatura, mistura pobre em carga e Burn.", x + 14 * s, ey + 21 * s, w - 28 * s, 3, 16, ink.text(11.5, false), ink.soft);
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

    private long goalsSignature(Session q, Session.View v, int p, int bw, int bh, double bufScale) {
        long h = 0xcbf29ce484222325L;
        h = (h ^ System.identityHashCode(q)) * 0x100000001b3L;
        h = (h ^ v.kind.ordinal()) * 0x100000001b3L;
        h = (h ^ bw) * 0x100000001b3L;
        h = (h ^ bh) * 0x100000001b3L;
        h = (h ^ (int) Math.round(bufScale * 100)) * 0x100000001b3L;
        h = (h ^ (int) Math.round(s * 100)) * 0x100000001b3L;
        h = (h ^ (ink == Ink.NIGHT ? 1 : 2)) * 0x100000001b3L;
        h = (h ^ p) * 0x100000001b3L;
        h = (h ^ (int) Math.round(scroll)) * 0x100000001b3L;
        h = (h ^ open.hashCode()) * 0x100000001b3L;
        h = (h ^ (over.startsWith("acao") ? over.hashCode() : 0)) * 0x100000001b3L;
        h = (h ^ (pressed.startsWith("acao") ? pressed.hashCode() : 0)) * 0x100000001b3L;
        h = (h ^ (v.track ? 1 : 0)) * 0x100000001b3L;
        List<Guide.Goal> list = v.goals.get(p);
        h = (h ^ list.size()) * 0x100000001b3L;
        for (Guide.Goal z : list) {
            h = (h ^ z.state.ordinal()) * 0x100000001b3L;
            h = (h ^ z.title.hashCode()) * 0x100000001b3L;
            h = (h ^ z.value.hashCode()) * 0x100000001b3L;
            h = (h ^ z.hint.hashCode()) * 0x100000001b3L;
            h = (h ^ z.action.hashCode()) * 0x100000001b3L;
            h = (h ^ (int) Math.round(z.done * 100)) * 0x100000001b3L;
        }
        return h;
    }

    private void goals(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
        double bufScale = nativeScale(g);
        int bw = Math.max(16, (int) Math.ceil(w * bufScale));
        int bh = Math.max(16, (int) Math.ceil(h * bufScale));
        long sig = goalsSignature(q, v, p, bw, bh, bufScale);
        if (goalsCache == null || gCacheW != bw || gCacheH != bh || sig != goalsSig) {
            if (goalsCache == null || gCacheW != bw || gCacheH != bh) {
                goalsCache = new BufferedImage(bw, bh, BufferedImage.TYPE_INT_RGB);
                gCacheW = bw;
                gCacheH = bh;
            }
            Map<String, Hit> savedHits = new LinkedHashMap<>(hits);
            hits.clear();
            Graphics2D cg = goalsCache.createGraphics();
            try {
                cg.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
                cg.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
                cg.setRenderingHint(RenderingHints.KEY_FRACTIONALMETRICS, RenderingHints.VALUE_FRACTIONALMETRICS_OFF);
                cg.setRenderingHint(RenderingHints.KEY_RENDERING, RenderingHints.VALUE_RENDER_SPEED);
                cg.scale(bufScale, bufScale);
                cg.setColor(ink.back);
                cg.fillRect(0, 0, (int) Math.ceil(w) + 2, (int) Math.ceil(h) + 2);
                drawGoalsBody(cg, q, v, p, 0, 0, w, h);
            } finally {
                cg.dispose();
            }
            cachedGoalHits.clear();
            cachedGoalRects.clear();
            cachedGoalRuns.clear();
            for (Map.Entry<String, Hit> e : hits.entrySet()) {
                cachedGoalHits.add(new String[] {e.getKey(), e.getValue().tip});
                cachedGoalRects.add(e.getValue().area);
                cachedGoalRuns.add(e.getValue().run);
            }
            cachedScrollMax = scrollMax;
            hits.clear();
            hits.putAll(savedHits);
            goalsSig = sig;
        }
        g.drawImage(goalsCache, (int) Math.round(x), (int) Math.round(y), (int) Math.round(w), (int) Math.round(h), null);
        scrollMax = cachedScrollMax;
        for (int i = 0; i < cachedGoalHits.size(); i++) {
            String[] meta = cachedGoalHits.get(i);
            Rectangle2D r = cachedGoalRects.get(i);
            hit(meta[0], x + r.getX(), y + r.getY(), r.getWidth(), r.getHeight(), cachedGoalRuns.get(i), meta[1]);
        }
    }

    private void drawGoalsBody(Graphics2D g, Session q, Session.View v, int p, double x, double y, double w, double h) {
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
        boolean compact = w < 1060 * s;
        boolean tight = w < 860 * s;
        double gap = (tight ? 4 : compact ? 5 : 7) * s;
        double r = x + w;
        String temaLbl = compact ? (ink == Ink.NIGHT ? "Dia" : "Noite") : (ink == Ink.NIGHT ? "Tela de dia" : "Tela de noite");
        r -= width(g, temaLbl, tight);
        button(g, "tema", temaLbl, r, y, h, 0, () -> {
            ink = ink == Ink.NIGHT ? Ink.DAY : Ink.NIGHT;
            invalidateCaches();
            saveUiPrefs();
        }, "Alternar tema claro/escuro", tight);
        String vozLbl = compact ? VOICES_SHORT[voiceLevel] : VOICES[voiceLevel];
        r -= gap + width(g, vozLbl, tight);
        button(g, "voz", vozLbl, r, y, h, 0, () -> {
            voiceLevel = (voiceLevel + 1) % 3;
            if (voice == null) voice = new Voice();
            if (voiceLevel == 0) voice.silence();
            else voice.on = true;
        }, "Alertas ou guia por voz", tight);
        String telaLbl = (tight ? "" : "Tela ") + Math.round(uiScale * 100) + "%";
        r -= gap + width(g, telaLbl, tight);
        button(g, "tela", telaLbl, r, y, h, displayOpen ? 2 : 0, () -> {
            displayOpen = !displayOpen;
            settingsOpen = false;
            dragResW = getWidth() >= RES_MIN_W ? getWidth() : prefW;
            dragResH = getHeight() >= RES_MIN_H ? getHeight() : prefH;
        }, "Ajustar escala, resolução e fluidez (" + scaleLabel(detectedDeviceScale) + ")", tight);
        String ajLbl = "Ajustes";
        r -= gap + width(g, ajLbl, tight);
        button(g, "ajustes", ajLbl, r, y, h, settingsOpen ? 2 : 0, () -> {
            draftSettings = settings.copy();
            settingsOpen = true;
            displayOpen = false;
        }, "Configurar temperaturas, auto re-arm e fluidez", tight);

        double maxLeft = r - gap;
        double a = x;
        if (v.kind == Session.Kind.LOG) {
            a += button(g, "usar", tight ? "Usar log" : "Usar no acerto ao vivo", a, y, h, 1, v.finished && live != null ? this::useLog : null, live == null ? "Precisa de um projeto aberto no TunerStudio" : "Soma o que este log mostrou ao mapa do carro", tight) + gap;
            a += button(g, "exportar", compact ? "Exportar" : "Exportar VE sugerida", a, y, h, 0, v.finished ? () -> export(q, v) : null, "", tight) + gap;
            if (a + width(g, compact ? "Resumo" : "Copiar resumo", tight) < maxLeft)
                a += button(g, "resumo", compact ? "Resumo" : "Copiar resumo", a, y, h, 0, () -> copy(v), "", tight) + gap;
            if (a + width(g, tight ? "Fechar" : "Fechar log", tight) <= maxLeft)
                button(g, "sair", tight ? "Fechar" : "Fechar log", a, y, h, 0, this::leave, "", tight);
        } else {
            a += button(g, "desfazer", "Desfazer", a, y, h, 0, v.edited > 0 || v.revert ? () -> undo(q, v) : null, "Volta a VE ao início desta base", tight) + gap;
            if (v.burnState == Tuner.BurnState.QUEUED) {
                a += button(g, "cancelar_burn", tight ? "Canc. Burn" : "Cancelar Burn", a, y, h, 2,
                        () -> q.post("Cancelar Burn", () -> q.tuner.cancelBurn(q.now(), "Fila de Burn cancelada pelo operador.")),
                        "Cancelar gravação na fila (ou pressione ESPAÇO)", tight) + gap;
            } else {
                String burnLbl = v.burnState == Tuner.BurnState.SENT ? "Enviando Burn…"
                        : v.limit > 0 ? "Burn (" + v.limit + ")" : tight ? "Burn" : compact ? "Gravar (Burn)" : "Gravar na ECU (Burn)";
                boolean canClickBurn = v.canBurn && v.connected && !v.replay && v.burnState != Tuner.BurnState.SENT && (v.edited > 0 || v.limit > 0);
                a += button(g, "aceitar", burnLbl, a, y, h, v.limit > 0 ? 2 : 0, canClickBurn ? () -> accept(q, v) : null,
                        "Grava a VE atual na ECU via Burn (parado ou lenta estável por 2 s)", tight) + (tight ? 1.2 : compact ? 1.5 : 2.0) * gap;
            }
            if (v.canAcceptNewBase) {
                String nbLbl = tight ? "Nova base" : "Usar como nova base";
                boolean nbReady = v.connected && !v.replay && v.verified;
                a += button(g, "usar_nova_base", nbLbl, a, y, h, 1,
                        nbReady ? () -> q.post("Usar como nova base", () -> q.tuner.acceptNewBase(q.now())) : null,
                        "Aceita o mapa atual como nova base (±8% reinicia). A ECU não mostrou burnPending (normal com poucas células).", tight) + gap;
            }
            if (v.restoreDiffCount > 0) {
                String whenTxt = formatBackupTime(v.restoreSavedAtMs);
                String restLbl = "Restaurar " + v.restoreDiffCount + (tight ? "" : v.restoreFromDisk && !whenTxt.isEmpty() ? " (" + whenTxt + ")" : " cél.");
                String restTip = v.restoreFromDisk
                        ? "Backup em disco de " + (whenTxt.isEmpty() ? "sessão anterior" : whenTxt) + " (exige motor parado ou lenta)"
                        : "Restaura a última VE boa desta sessão (com leitura de volta conferida)";
                a += button(g, "restaurar_ve", restLbl, a, y, h, 1, () -> restoreVe(q, v), restTip, tight) + gap;
            }
            if (v.kind == Session.Kind.PRACTICE) {
                a += button(g, "pausar", q.paused ? "Continuar" : "Pausar", a, y, h, 0, () -> q.paused = !q.paused, "", tight) + gap;
                a += button(g, "ritmo", "Ritmo " + (int) q.speed + "×", a, y, h, 0, () -> q.speed = q.speed >= 20 ? 1 : q.speed >= 6 ? 20 : 6, "Velocidade do carro virtual", tight) + gap;
                if (a + width(g, "Sair", tight) <= maxLeft) button(g, "sair", "Sair", a, y, h, 1, this::leave, "Sair do treino", tight);
            } else {
                a += button(g, "treinar", "Treinar", a, y, h, 0, this::practice, "Carro virtual: não toca na sua ECU", tight) + gap;
                if (a + width(g, compact ? "Log" : "Abrir log", tight) <= maxLeft)
                    a += button(g, "abrir", compact ? "Log" : "Abrir log", a, y, h, 0, this::chooseLog, "Log .mlg gravado pelo TunerStudio", tight) + gap;
                if (a + width(g, compact ? "Exportar" : "Exportar VE", tight) <= maxLeft)
                    a += button(g, "exportar", compact ? "Exportar" : "Exportar VE", a, y, h, 0, () -> export(q, v), "Salva um arquivo .table", tight) + gap;
                if (a + width(g, compact ? "Resumo" : "Copiar resumo", tight) <= maxLeft)
                    button(g, "resumo", compact ? "Resumo" : "Copiar resumo", a, y, h, 0, () -> copy(v), "Texto com medições, eventos e ajustes", tight);
            }
        }
    }

    /** Non-blocking floating bar for live UI scale, real-screen resolution slider, native scale readout, and Fluidez. */
    private void displayBar(Graphics2D g, double x, double y, double w, double h) {
        ink.box(g, x, y, w, h, 12, Ink.mix(ink.panel, ink.raised, .35), ink.accent, 1.6);
        hit("display_bg", x, y, w, h, null, "");
        double pad = 12 * s, gap = 12 * s;
        double halfW = (w - 2 * pad - gap) / 2.0;

        // Row 1 Left: Scale slider (70% .. 150%) — updates live during drag
        double sx = x + pad, sy = y + 22 * s;
        double fracScale = (uiScale - SCALE_MIN) / (SCALE_MAX - SCALE_MIN);
        double slblW = Math.min(118 * s, halfW * .42);
        ink.put(g, "Escala: " + Math.round(uiScale * 100) + "%", sx, sy, slblW, 0, ink.text(12, true), ink.text);
        scaleTrack = drawSlider(g, "slider_escala", sx + slblW + 6 * s, sy - 6 * s, Math.max(50 * s, halfW - slblW - 10 * s), fracScale,
                "Arraste para ampliar ou reduzir fontes, botões e mapa em tempo real (70%–150%)");

        // Row 1 Right: Resolution slider (800x500 .. real usable bounds without artificial margins)
        int[] maxD = maxWindowDims(usableScreenBounds());
        double rx = sx + halfW + gap;
        int showW = "slider_res".equals(dragSlider) ? dragResW : Math.max(RES_MIN_W, getWidth() > 0 ? getWidth() : prefW);
        int showH = "slider_res".equals(dragSlider) ? dragResH : Math.max(RES_MIN_H, getHeight() > 0 ? getHeight() : prefH);
        double fracRes = maxD[0] <= RES_MIN_W ? 1.0 : Math.max(0.0, Math.min(1.0, (showW - RES_MIN_W) / (double) (maxD[0] - RES_MIN_W)));
        double rlblW = Math.min(148 * s, halfW * .48);
        ink.put(g, "Resolução: " + showW + "×" + showH, rx, sy, rlblW, 0, ink.text(12, true), ink.text);
        resTrack = drawSlider(g, "slider_res", rx + rlblW + 6 * s, sy - 6 * s, Math.max(50 * s, halfW - rlblW - 10 * s), fracRes,
                "Até " + maxD[0] + "×" + maxD[1] + " (área útil real da tela; aplica ao soltar)");

        // Row 2: Right-aligned Reset/Close first, then Fluidez, Preencher tela, Presets, native scale & FPS readout
        boolean tight = w < 960 * s;
        double rowY = y + 52 * s, bh = 28 * s, bx = x + pad, bgap = (tight ? 4 : 6) * s;
        double rightX = x + w - pad;
        String closeLbl = "Fechar";
        rightX -= width(g, closeLbl, tight);
        button(g, "tela_fechar", closeLbl, rightX, rowY, bh, 0, () -> displayOpen = false, "Fechar ajustes de tela (ESC)", tight);
        String resetLbl = tight ? "Reset" : "Reset 100%";
        rightX -= bgap + width(g, resetLbl, tight);
        button(g, "tela_reset", resetLbl, rightX, rowY, bh, 0, () -> {
            uiScale = 1.0;
            settings.fluency = Settings.FLUENCY_NORMAL;
            applySettings(settings, false);
            applyWindowSize(1180, 740);
            tell("Escala e resolução restauradas (100% · 1180×740 · Normal 15 fps).");
        }, "Restaurar escala 100%, 1180×740 e Fluidez Normal (15 fps)", tight);

        double maxL = rightX - bgap;
        String fLbl = "Fluidez: " + settings.fluencyLabel();
        if (bx + width(g, fLbl, tight) <= maxL) {
            bx += button(g, "fluidez", fLbl, bx, rowY, bh, 2, () -> {
                settings.fluency = (settings.fluency + 1) % 3;
                applySettings(settings, true);
                tell("Fluidez: " + settings.fluencyLabel() + " (5 fps sem foco).");
            }, "Alternar Fluidez: Economia 8 fps / Normal 15 fps / Suave 30 fps", tight) + bgap;
        }
        String fitLbl = tight ? "Preencher" : "Preencher tela";
        if (bx + width(g, fitLbl, tight) <= maxL) {
            bx += button(g, "res_fit", fitLbl, bx, rowY, bh, 0, this::fitToScreen, "Usar toda a área útil real da tela", tight) + bgap;
        }
        String[] presetIds = {"res_900", "res_1180", "res_1360", "res_1600"};
        for (int i = 0; i < PRESETS.length; i++) {
            int pw = PRESETS[i][0], ph = PRESETS[i][1];
            if (pw > maxD[0] || ph > maxD[1]) continue;
            String plbl = pw + "×" + ph;
            if (bx + width(g, plbl, tight) > maxL) break;
            boolean cur = Math.abs(showW - pw) <= 24 && Math.abs(showH - ph) <= 24;
            bx += button(g, presetIds[i], plbl, bx, rowY, bh, cur ? 2 : 0, () -> applyWindowSize(pw, ph), "Redimensionar janela para " + plbl, tight) + bgap;
        }

        double perfSpace = maxL - bx - 4 * s;
        if (perfSpace > 80 * s) {
            String perf = String.format(Tuner.BR, "%s · %.1f ms · %.0f fps", scaleLabel(detectedDeviceScale), cost, Math.min(60, fps));
            ink.put(g, perf, bx + 4 * s, rowY + bh / 2 + 4 * s, perfSpace, 0, ink.text(11, false), ink.soft);
        }
    }

    private Rectangle2D drawSlider(Graphics2D g, String id, double x, double cy, double w, double frac, String tip) {
        double clamped = Math.max(0.0, Math.min(1.0, frac));
        double th = 6 * s;
        ink.box(g, x, cy - th / 2, w, th, 3, ink.back, ink.line, 1.0);
        if (clamped > 0.005) ink.box(g, x, cy - th / 2, Math.max(th, w * clamped), th, 3, ink.accent, null, 0);
        double kx = x + w * clamped, kr = (id.equals(dragSlider) || id.equals(over) ? 8.5 : 7.0) * s;
        g.setColor(ink.back);
        g.fillOval((int) Math.round(kx - kr - 1.5 * s), (int) Math.round(cy - kr - 1.5 * s), (int) Math.round(2 * (kr + 1.5 * s)), (int) Math.round(2 * (kr + 1.5 * s)));
        g.setColor(id.equals(dragSlider) ? ink.warn : ink.accent);
        g.fillOval((int) Math.round(kx - kr), (int) Math.round(cy - kr), (int) Math.round(2 * kr), (int) Math.round(2 * kr));
        Rectangle2D track = new Rectangle2D.Double(x, cy - 12 * s, w, 24 * s);
        hit(id, track.getX() - 8 * s, track.getY(), track.getWidth() + 16 * s, track.getHeight(), () -> updateSliderAt(id, mouse.x, true), tip);
        return track;
    }

    private double width(Graphics2D g, String label) { return width(g, label, false); }

    private double width(Graphics2D g, String label, boolean tight) {
        g.setFont(ink.text(tight ? 11.5 : 12.5, true));
        return g.getFontMetrics().stringWidth(label) + (tight ? 14 : 26) * s;
    }

    /** style 0 quiet, 1 main, 2 outlined. A null action draws it disabled. */
    private double button(Graphics2D g, String id, String label, double x, double y, double h, int style, Runnable run, String tip) {
        return button(g, id, label, x, y, h, style, run, tip, false);
    }

    private double button(Graphics2D g, String id, String label, double x, double y, double h, int style, Runnable run, String tip, boolean tight) {
        double w = width(g, label, tight);
        boolean hot = over.equals(id) && run != null;
        Color fill = run == null ? ink.panel : style == 1 ? ink.accent : style == 2 ? ink.panel : ink.raised;
        ink.box(g, x, y, w, h, 8, hot ? Ink.mix(fill, ink.text, pressed.equals(id) ? .22 : .12) : fill, style == 2 && run != null ? ink.accent : null, 1.4);
        ink.put(g, label, x + w / 2, y + h / 2 + 4.4 * s, w - 4 * s, .5, ink.text(tight ? 11.5 : 12.5, true), run == null ? Ink.mix(ink.panel, ink.soft, .5) : style == 1 ? ink.onAccent : style == 2 ? ink.accent : ink.text);
        hit(id, x, y, w, h, run, tip);
        return w;
    }

    private void hit(String id, double x, double y, double w, double h, Runnable run, String tip) { hits.put(id, new Hit(new Rectangle2D.Double(x, y, w, h), run, tip)); }

    /** Interactive modal sheet for operator-configurable thermal, auto re-arm, and fluency settings. */
    private void settingsSheet(Graphics2D g, double w, double h) {
        hits.clear();
        g.setColor(Ink.clear(ink.back, .78));
        g.fillRect(0, 0, (int) w, (int) h);
        if (draftSettings == null) draftSettings = settings.copy();
        Settings d = draftSettings;
        d.normalize();
        double pw = Math.min(w - 36 * s, 620 * s), ph = Math.min(h - 24 * s, 430 * s);
        double x = (w - pw) / 2, y = Math.max(8 * s, (h - ph) / 2);
        double a = x + 22 * s, inner = pw - 44 * s;
        ink.box(g, x, y, pw, ph, 14, ink.panel, ink.line, 1.2);
        double cy = y + 36 * s;
        ink.put(g, "Ajustes", a, cy, inner * .65, 0, ink.head(21), ink.text);
        ink.put(g, "Escala detectada: " + scaleLabel(detectedDeviceScale), a + inner, cy, inner * .38, 1, ink.text(11.5, false), ink.soft);
        cy += 24 * s;
        // Explicit warning about ECU coolantProtRPM at 98 °C
        double warnH = 38 * s;
        ink.box(g, a, cy - 12 * s, inner, warnH, 8, Ink.mix(ink.panel, ink.warn, .16), ink.warn, 1.0);
        ink.para(g, "AVISO: a própria ECU reduz o limite de giro progressivamente a partir de 98 °C (coolantProtRPM).", a + 10 * s, cy + 11 * s, inner - 20 * s, 2, 15, ink.text(11.5, true), ink.warn);
        cy += warnH + 14 * s;

        cy = settingStepper(g, a, cy, inner, "Pausa de aprendizado (98–104 °C)", "Aprende até " + (d.pauseTemp - 1) + " °C · libera < " + d.releaseTemp() + " °C",
                d.pauseTemp + " °C", "aj_pause_dec", () -> { d.pauseTemp--; d.normalize(); }, "aj_pause_inc", () -> { d.pauseTemp++; d.normalize(); });
        cy = settingStepper(g, a, cy, inner, "Temperatura crítica STOP (" + Math.min(106, d.pauseTemp + 2) + "–106 °C)", "Alerta sonoro/visual de parada segura",
                d.criticalTemp + " °C", "aj_crit_dec", () -> { d.criticalTemp--; d.normalize(); }, "aj_crit_inc", () -> { d.criticalTemp++; d.normalize(); });
        // Read-only release threshold derived as pause - 3 °C
        g.setColor(ink.line);
        g.fill(new Rectangle2D.Double(a, cy - 12 * s, inner, 1));
        ink.put(g, "Liberação / re-arm (pausa − 3 °C)", a, cy + 5 * s, inner * .7, 0, ink.text(12.5, true), ink.soft);
        ink.put(g, d.releaseTemp() + " °C", a + inner, cy + 5 * s, inner * .25, 1, ink.head(14), ink.good);
        cy += 34 * s;
        cy = settingStepper(g, a, cy, inner, "CLT mínima para aprender (60–85 °C)", "Abaixo disso o motor ainda está aquecendo",
                d.minClt + " °C", "aj_min_dec", () -> { d.minClt--; d.normalize(); }, "aj_min_inc", () -> { d.minClt++; d.normalize(); });
        // Auto re-arm toggle
        g.setColor(ink.line);
        g.fill(new Rectangle2D.Double(a, cy - 12 * s, inner, 1));
        ink.put(g, "Auto re-arm após gap > 1,5 s sem reboot", a, cy + 5 * s, inner * .68, 0, ink.text(12.5, true), ink.text);
        ink.put(g, "Após reboot da ECU nunca religo sozinho", a, cy + 20 * s, inner * .68, 0, ink.text(10.5, false), ink.soft);
        String togLbl = d.autoRearmGap ? "ON" : "OFF";
        double togW = width(g, togLbl) + 12 * s;
        button(g, "aj_rearm_tog", togLbl, a + inner - togW, cy - 6 * s, 28 * s, d.autoRearmGap ? 1 : 0, () -> d.autoRearmGap = !d.autoRearmGap, "Ativar/desativar auto re-arm pós-gap sem reinício");
        cy += 42 * s;
        // Fluency selector
        g.setColor(ink.line);
        g.fill(new Rectangle2D.Double(a, cy - 12 * s, inner, 1));
        ink.put(g, "Fluidez (cai p/ 5 fps sem foco)", a, cy + 6 * s, inner * .42, 0, ink.text(12.5, true), ink.text);
        double fx = a + inner;
        String[] fids = {"aj_fl_0", "aj_fl_1", "aj_fl_2"};
        for (int i = 2; i >= 0; i--) {
            String fl = Settings.FLUENCY_LABELS[i];
            double fw = width(g, fl, true);
            fx -= fw;
            int idx = i;
            button(g, fids[i], fl, fx, cy - 8 * s, 28 * s, d.fluency == i ? 1 : 0, () -> d.fluency = idx, "Taxa máxima de atualização com a janela ativa", true);
            fx -= 5 * s;
        }

        double by = y + ph - 46 * s, bx = x + pw - 22 * s;
        String saveLbl = "Salvar ajustes";
        bx -= width(g, saveLbl);
        button(g, "aj_salvar", saveLbl, bx, by, 32 * s, 1, () -> {
            applySettings(d, true);
            settingsOpen = false;
            draftSettings = null;
            tell("Ajustes salvos: " + settings.summary());
        }, "Salvar e aplicar imediatamente");
        bx -= 8 * s;
        String cancLbl = "Cancelar";
        bx -= width(g, cancLbl);
        button(g, "aj_cancelar", cancLbl, bx, by, 32 * s, 0, () -> {
            settingsOpen = false;
            draftSettings = null;
        }, "Fechar sem salvar");
        bx -= 8 * s;
        String defLbl = "Padrões";
        bx -= width(g, defLbl);
        button(g, "aj_padrao", defLbl, bx, by, 32 * s, 0, () -> draftSettings = new Settings(), "Restaurar padrões (103/106/75 °C, ON, Normal 15 fps)");
    }

    private double settingStepper(Graphics2D g, double x, double cy, double w, String label, String sub, String val, String decId, Runnable dec, String incId, Runnable inc) {
        g.setColor(ink.line);
        g.fill(new Rectangle2D.Double(x, cy - 12 * s, w, 1));
        ink.put(g, label, x, cy + 5 * s, w * .62, 0, ink.text(12.5, true), ink.text);
        ink.put(g, sub, x, cy + 20 * s, w * .62, 0, ink.text(10.5, false), ink.soft);
        double bw = 30 * s, bh = 26 * s, rx = x + w;
        rx -= bw;
        button(g, incId, "+", rx, cy - 6 * s, bh, 0, inc, "", true);
        double vw = 62 * s;
        rx -= vw;
        ink.put(g, val, rx + vw / 2, cy + 12 * s, vw - 4 * s, .5, ink.head(14), ink.accent);
        rx -= bw;
        button(g, decId, "−", rx, cy - 6 * s, bh, 0, dec, "", true);
        return cy + 38 * s;
    }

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
        Sheet z = new Sheet("Ligar o acerto ao vivo", (v.replay ? "• ATENÇÃO: o TunerStudio diz que não há ECU conectada. Se isto é um log em reprodução, cancele.\n" : "") + "• Pare o VE Analyze Live: só uma ferramenta pode mexer na VE.\n• Salve o tune atual em arquivo.\n• Eu mudo apenas a VE Table, em RAM, até 8% por base. Em carga alta só acrescento combustível.\n• Burn só acontece quando você clica em Gravar na ECU (Burn), parado ou em lenta.\n• Quem dirige não opera o notebook.");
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
        boolean idleNow = v.frame != null && (!v.frame.running() || (v.frame.rpm < Tuner.BURN_IDLE_RPM && v.frame.tps < Tuner.BURN_IDLE_TPS));
        boolean voltOk = v.frame != null && v.frame.volt >= Tuner.BURN_MIN_VOLT;
        String whenMsg = (!v.connected || !v.verified)
                ? "ATENÇÃO: precisa estar online e com a tabela conferida."
                : !voltOk
                ? String.format(Tuner.BR, "Bateria baixa (%.1f V < 10,8 V): o Burn ficará na fila até subir.", v.frame.volt)
                : idleNow
                ? "Se parado/lenta estável por 2 s, o Burn será enviado imediatamente e a nova base será aceita após confirmação."
                : "Você está em movimento: o Burn entrará na FILA e só será enviado após 2 s parado ou em lenta (< 1.200 RPM, < 2% TPS). Expira em 10 min; cancelável pelo botão ou tecla ESPAÇO.";
        Sheet z = new Sheet("Gravar na ECU (Burn)",
                (v.spike < 0 ? "" : "CONFIRA " + Coach.point(v, v.spike) + ": ficou destacada das vizinhas (" + Math.round(v.base[v.spike]) + " › " + Math.round(v.now[v.spike]) + "). Pode ser real num mapa de ITB, mas olhe antes.\n")
                        + v.edited + " células mudaram em RAM desde a última base.\n"
                        + whenMsg + "\n"
                        + "A nova base só é aceita quando confirmada via burnPending, ou pelo clique explícito em \"Usar como nova base\" quando a ECU não mostra a flag.");
        z.yes = "Gravar na ECU (Burn)";
        z.run = () -> q.post("Gravar na ECU (Burn)", () -> q.tuner.requestBurn(q.now()));
        if (!v.canBurn) z.blocked = "Burn indisponível nesta fonte.";
        else if (!v.connected) z.blocked = "Sem conexão com a ECU.";
        else if (v.replay) z.blocked = "Log em reprodução: Burn bloqueado.";
        else if (v.burnState == Tuner.BurnState.SENT) z.blocked = "Aguardando confirmação do Burn anterior.";
        else if (!v.verified) z.blocked = "Aguardando conferência da tabela com a ECU.";
        sheet = z;
    }

    private static String formatBackupTime(long ms) {
        if (ms <= 0) return "";
        try {
            return new java.text.SimpleDateFormat("dd/MM HH:mm", Tuner.BR).format(new java.util.Date(ms));
        } catch (Exception e) {
            return "";
        }
    }

    private void restoreVe(Session q, Session.View v) {
        if (v.restoreFromDisk) {
            String whenTxt = formatBackupTime(v.restoreSavedAtMs);
            boolean tooFast = v.frame != null && v.frame.running() && (v.frame.rpm >= Tuner.BURN_IDLE_RPM || v.frame.tps >= Tuner.BURN_IDLE_TPS);
            Sheet z = new Sheet("Restaurar backup de sessão anterior",
                    "Backup salvo em " + (whenTxt.isEmpty() ? "data desconhecida" : whenTxt) + " (" + v.restoreDiffCount + " células diferentes).\n"
                            + "Atenção: se você carregou outro tune de propósito, clique em Dispensar backup.\n"
                            + "A gravação só é feita com motor parado ou em lenta (< 1.200 RPM, < 2% TPS) e conferida na leitura de volta.");
            z.yes = "Restaurar " + v.restoreDiffCount + " células";
            z.run = () -> q.post("Restaurar VE", () -> q.tuner.restoreSavedVe(q.now()));
            z.also = "Dispensar backup";
            z.alsoRun = () -> q.post("Dispensar backup", () -> q.tuner.dismissRestoreOffer(q.now()));
            if (tooFast) z.blocked = "Pare o motor ou deixe em lenta (< 1.200 RPM, < 2% TPS).";
            sheet = z;
            return;
        }
        q.post("Restaurar VE", () -> q.tuner.restoreSavedVe(q.now()));
        tell("Restaurando " + v.restoreDiffCount + " células salvas com conferência de leitura de volta…");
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
