package m52copilot;

import java.io.InputStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.util.Locale;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Operator-configurable thermal, reconnect, and display preferences for M52 Co-Pilot v2.4.0.
 * Persisted atomically in {@code ~/.m52copilot/ui.properties}.
 */
final class Settings {
    static final int PAUSE_MIN = 98, PAUSE_MAX = 104, DEFAULT_PAUSE = 103;
    static final int CRITICAL_MAX = 106, DEFAULT_CRITICAL = 106;
    static final int MIN_CLT_MIN = 60, MIN_CLT_MAX = 85, DEFAULT_MIN_CLT = 75;
    static final int RELEASE_OFFSET = 3;
    static final int FLUENCY_ECO = 0, FLUENCY_NORMAL = 1, FLUENCY_SMOOTH = 2;
    static final int[] FLUENCY_FPS = {8, 15, 30};
    static final int[] FLUENCY_DELAY_MS = {125, 67, 33};
    static final String[] FLUENCY_LABELS = {"Economia 8 fps (carro)", "Normal 15 fps", "Suave 30 fps"};
    static final String[] FLUENCY_SHORT = {"8 fps", "15 fps", "30 fps"};
    static final int UNFOCUSED_DELAY_MS = 200;  // 5 fps when window is inactive/unfocused
    static final int MINIMIZED_DELAY_MS = 500;  // 2 fps timer check while minimized (zero repaints)

    private static final Object LOCK = new Object();
    private static final AtomicLong SEQ = new AtomicLong();

    int pauseTemp = DEFAULT_PAUSE;
    int criticalTemp = DEFAULT_CRITICAL;
    int minClt = DEFAULT_MIN_CLT;
    boolean autoRearmGap = true;
    int fluency = FLUENCY_NORMAL;

    Settings() { }

    Settings(int pauseTemp, int criticalTemp, int minClt, boolean autoRearmGap, int fluency) {
        this.pauseTemp = pauseTemp;
        this.criticalTemp = criticalTemp;
        this.minClt = minClt;
        this.autoRearmGap = autoRearmGap;
        this.fluency = fluency;
        normalize();
    }

    static int clamp(int v, int lo, int hi) { return Math.max(lo, Math.min(hi, v)); }

    void normalize() {
        pauseTemp = clamp(pauseTemp, PAUSE_MIN, PAUSE_MAX);
        criticalTemp = clamp(criticalTemp, Math.min(CRITICAL_MAX, pauseTemp + 2), CRITICAL_MAX);
        minClt = clamp(minClt, MIN_CLT_MIN, MIN_CLT_MAX);
        fluency = clamp(fluency, FLUENCY_ECO, FLUENCY_SMOOTH);
    }

    /** Hysteresis release / re-arm temperature: always {@code pauseTemp - 3 °C}. */
    int releaseTemp() { return pauseTemp - RELEASE_OFFSET; }

    int targetFps() { return FLUENCY_FPS[clamp(fluency, FLUENCY_ECO, FLUENCY_SMOOTH)]; }

    int targetDelayMs() { return FLUENCY_DELAY_MS[clamp(fluency, FLUENCY_ECO, FLUENCY_SMOOTH)]; }

    String fluencyLabel() { return FLUENCY_LABELS[clamp(fluency, FLUENCY_ECO, FLUENCY_SMOOTH)]; }

    Settings copy() { return new Settings(pauseTemp, criticalTemp, minClt, autoRearmGap, fluency); }

    void copyFrom(Settings o) {
        if (o == null) return;
        pauseTemp = o.pauseTemp;
        criticalTemp = o.criticalTemp;
        minClt = o.minClt;
        autoRearmGap = o.autoRearmGap;
        fluency = o.fluency;
        normalize();
    }

    static Path defaultFile() {
        if (java.awt.GraphicsEnvironment.isHeadless() || Boolean.getBoolean("m52copilot.noPersist")) return null;
        return Paths.get(System.getProperty("user.home", "."), ".m52copilot", "ui.properties");
    }

    static Settings loadFrom(Path file) {
        Settings s = new Settings();
        if (file == null || !Files.isRegularFile(file)) return s;
        Properties props = new Properties();
        try (InputStream in = Files.newInputStream(file)) {
            props.load(in);
            s.pauseTemp = Integer.parseInt(props.getProperty("pauseTemp", String.valueOf(DEFAULT_PAUSE)));
            s.criticalTemp = Integer.parseInt(props.getProperty("criticalTemp", String.valueOf(DEFAULT_CRITICAL)));
            s.minClt = Integer.parseInt(props.getProperty("minClt", String.valueOf(DEFAULT_MIN_CLT)));
            s.autoRearmGap = Boolean.parseBoolean(props.getProperty("autoRearmGap", "true"));
            String flProp = props.getProperty("fluency");
            if (flProp != null && !flProp.trim().isEmpty()) {
                s.fluency = Integer.parseInt(flProp.trim());
            } else if ("0".equals(props.getProperty("renderQuality", "").trim())) {
                // Legacy v2.3 migration: Turbo/low quality without explicit fluency defaults to Economia 8 fps (carro).
                s.fluency = FLUENCY_ECO;
            } else {
                s.fluency = FLUENCY_NORMAL;
            }
            s.normalize();
        } catch (Exception ignored) {
            return new Settings();
        }
        return s;
    }

    static void savePropertiesAsync(Path file, Properties merged) {
        if (file == null) return;
        final long seq = SEQ.incrementAndGet();
        Thread t = new Thread(() -> savePropertiesSync(file, merged, seq), "m52-ui-prefs");
        t.setDaemon(true);
        t.start();
    }

    static void savePropertiesSync(Path file, Properties merged) {
        savePropertiesSync(file, merged, SEQ.incrementAndGet());
    }

    private static void savePropertiesSync(Path file, Properties merged, long seq) {
        synchronized (LOCK) {
            if (seq != SEQ.get()) return;
            Path tmp = file.resolveSibling(file.getFileName().toString() + ".tmp");
            try {
                Path dir = file.getParent();
                if (dir != null) Files.createDirectories(dir);
                try (OutputStream out = Files.newOutputStream(tmp)) {
                    merged.store(out, "M52-CoPilot v2.4.1 preferences");
                }
                try {
                    Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
                } catch (Exception fallback) {
                    Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
                }
            } catch (Exception ignored) {
                try { Files.deleteIfExists(tmp); } catch (Exception ignored2) { }
            }
        }
    }

    void writeInto(Properties props) {
        normalize();
        props.setProperty("pauseTemp", String.valueOf(pauseTemp));
        props.setProperty("criticalTemp", String.valueOf(criticalTemp));
        props.setProperty("minClt", String.valueOf(minClt));
        props.setProperty("autoRearmGap", String.valueOf(autoRearmGap));
        props.setProperty("fluency", String.valueOf(fluency));
    }

    String summary() {
        return String.format(Locale.US, "pausa=%d°C crit=%d°C lib=%d°C min=%d°C autoRearm=%s fluidez=%s",
                pauseTemp, criticalTemp, releaseTemp(), minClt, autoRearmGap, FLUENCY_SHORT[fluency]);
    }
}
