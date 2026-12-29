package m52copilot;

import java.awt.BasicStroke;
import java.awt.Color;
import java.awt.Font;
import java.awt.FontMetrics;
import java.awt.Graphics2D;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Colours, type and drawing helpers. Night is the amber-on-black of the E36 cluster; day is high contrast for direct sun. */
final class Ink {
    static final Ink NIGHT = new Ink(0x0D0C0B, 0x171513, 0x221F1C, 0x38332D, 0xF4EEE6, 0xA0968A, 0xFF8A1F, 0x1B0F02, 0x46C57F, 0x4FA6FF, 0xEE5F98, 0xFFC247, 0xFF4B3E);
    static final Ink DAY = new Ink(0xE9E4DC, 0xFFFFFF, 0xF3EFE8, 0xCFC7BB, 0x171310, 0x5F564C, 0xC85200, 0xFFFFFF, 0x157A44, 0x1561C4, 0xB8255F, 0x946200, 0xC9241A);
    private static final String HEAD = first("DIN Alternate", "Bahnschrift", "Avenir Next Condensed", "Roboto Condensed", "Liberation Sans Narrow");
    private static final String TEXT = first("Helvetica Neue", "Segoe UI", "Roboto", "Liberation Sans");
    private static final Font BASE_HEAD = new Font(HEAD, Font.BOLD, 12);
    private static final Font BASE_TEXT_PLAIN = new Font(TEXT, Font.PLAIN, 12);
    private static final Font BASE_TEXT_BOLD = new Font(TEXT, Font.BOLD, 12);

    // Bounded caches shared on EDT to avoid hundreds of native CoreText/Font2D, Color, and BasicStroke allocations per frame.
    private final Map<Integer, Font> fontCache = new HashMap<>(64);
    private final Map<Integer, BasicStroke> strokeCache = new HashMap<>(32);
    private static final Map<Long, Color> MIX_CACHE = new HashMap<>(256);

    final Color back, panel, raised, line, text, soft, accent, onAccent, good, lean, rich, warn, stop;
    double s = 1;

    private Ink(int... c) {
        back = new Color(c[0]);
        panel = new Color(c[1]);
        raised = new Color(c[2]);
        line = new Color(c[3]);
        text = new Color(c[4]);
        soft = new Color(c[5]);
        accent = new Color(c[6]);
        onAccent = new Color(c[7]);
        good = new Color(c[8]);
        lean = new Color(c[9]);
        rich = new Color(c[10]);
        warn = new Color(c[11]);
        stop = new Color(c[12]);
    }

    private static String first(String... names) {
        for (String n : names) if (new Font(n, Font.PLAIN, 12).getFamily().equalsIgnoreCase(n)) return n;
        return Font.SANS_SERIF;
    }

    private Font cachedFont(int kind, double px) {
        int q = Math.max(20, (int) Math.round(px * 4.0)); // 0.25 pt resolution
        int key = (q << 2) | kind;
        Font f = fontCache.get(key);
        if (f != null) return f;
        if (fontCache.size() > 160) fontCache.clear();
        Font base = kind == 2 ? BASE_HEAD : kind == 1 ? BASE_TEXT_BOLD : BASE_TEXT_PLAIN;
        f = base.deriveFont(q / 4.0f);
        fontCache.put(key, f);
        return f;
    }

    Font head(double size) { return cachedFont(2, size * s); }

    Font text(double size, boolean bold) { return cachedFont(bold ? 1 : 0, size * s); }

    BasicStroke stroke(double width) {
        int q = Math.max(2, (int) Math.round(width * s * 4.0));
        BasicStroke st = strokeCache.get(q);
        if (st != null) return st;
        if (strokeCache.size() > 64) strokeCache.clear();
        st = new BasicStroke(q / 4.0f);
        strokeCache.put(q, st);
        return st;
    }

    static Color mix(Color a, Color b, double k) {
        k = Math.max(0, Math.min(1, k));
        int qk = (int) Math.round(k * 64.0);
        long key = (((long) a.getRGB() & 0xffffffffL) << 32) ^ (((long) b.getRGB() & 0xffffffffL) * 31L + qk);
        Color hit = MIX_CACHE.get(key);
        if (hit != null) return hit;
        if (MIX_CACHE.size() > 512) MIX_CACHE.clear();
        double fq = qk / 64.0;
        hit = new Color((int) (a.getRed() + (b.getRed() - a.getRed()) * fq), (int) (a.getGreen() + (b.getGreen() - a.getGreen()) * fq), (int) (a.getBlue() + (b.getBlue() - a.getBlue()) * fq));
        MIX_CACHE.put(key, hit);
        return hit;
    }

    static Color clear(Color c, double alpha) { return new Color(c.getRed(), c.getGreen(), c.getBlue(), (int) (255 * Math.max(0, Math.min(1, alpha)))); }

    void box(Graphics2D g, double x, double y, double w, double h, double r, Color fill, Color edge, double width) {
        int ix = (int) Math.round(x), iy = (int) Math.round(y);
        int iw = Math.max(1, (int) Math.round(w)), ih = Math.max(1, (int) Math.round(h));
        int arc = Math.max(0, (int) Math.round(r * 2 * s));
        if (fill != null) {
            g.setColor(fill);
            if (arc > 0) g.fillRoundRect(ix, iy, iw, ih, arc, arc);
            else g.fillRect(ix, iy, iw, ih);
        }
        if (edge != null) {
            g.setColor(edge);
            g.setStroke(stroke(width));
            if (arc > 0) g.drawRoundRect(ix, iy, iw, ih, arc, arc);
            else g.drawRect(ix, iy, iw, ih);
        }
    }

    /** Draws at a baseline, shortened to fit; align 0 left, .5 centre, 1 right. Returns the width used. */
    double put(Graphics2D g, String t, double x, double y, double max, double align, Font f, Color c) {
        if (t == null || t.isEmpty()) return 0;
        g.setFont(f);
        g.setColor(c);
        FontMetrics m = g.getFontMetrics();
        int w = m.stringWidth(t);
        if (w > max) {
            int ell = m.stringWidth("…");
            int lo = 1, hi = t.length();
            while (lo < hi) {
                int mid = (lo + hi + 1) >>> 1;
                if (m.stringWidth(t.substring(0, mid)) + ell <= max) lo = mid;
                else hi = mid - 1;
            }
            t = t.substring(0, lo).trim() + "…";
            w = m.stringWidth(t);
        }
        g.drawString(t, (float) (x - w * align), (float) y);
        return w;
    }

    static List<String> wrap(FontMetrics m, String t, double max, int lines) {
        if (t == null || t.isEmpty()) return java.util.Collections.singletonList("");
        if (m.stringWidth(t) <= max) return java.util.Collections.singletonList(t);
        List<String> out = new ArrayList<>();
        String line = "";
        for (String word : t.split(" ")) {
            String next = line.isEmpty() ? word : line + " " + word;
            if (m.stringWidth(next) <= max || line.isEmpty()) line = next;
            else {
                out.add(line);
                line = word;
            }
        }
        out.add(line);
        while (out.size() > lines) {
            String tail = out.remove(out.size() - 1), last = out.get(out.size() - 1);
            if (out.size() == lines) out.set(lines - 1, last + " " + tail);
        }
        return out;
    }

    /** Wrapped paragraph; returns the y after the last line. */
    double para(Graphics2D g, String t, double x, double y, double max, int lines, double leading, Font f, Color c) {
        g.setFont(f);
        for (String l : wrap(g.getFontMetrics(), t, max, lines)) {
            put(g, l, x, y, max, 0, f, c);
            y += leading * s;
        }
        return y;
    }
}
