package m52copilot;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.zip.CRC32;

/**
 * Atomic, CRC-32 verified binary persistence for the {@link Learner} Bierman UDU^T state,
 * gated strictly by {@link ConfigFingerprint}. Coalesces dirty writes every 30 s on a single
 * daemon thread ({@code m52-io}) so live tuning never blocks on disk I/O.
 */
final class StateStore {
    private static final byte[] MAGIC = {'M', '5', '2', 'U', 'D', 'U', '2', 0};
    private static final byte[] VE_MAGIC = {'M', '5', '2', 'V', 'E', '1', 0, 0};
    private static final int FORMAT_VERSION = 2;
    private static final int VE_FORMAT_VERSION = 2;
    private static final long COALESCE_MS = 30_000L;
    static final long SAVE_INTERVAL_MS = COALESCE_MS;

    static final class VeBackup {
        final Grid grid;
        final long savedAtMs;

        VeBackup(Grid grid, long savedAtMs) {
            this.grid = grid;
            this.savedAtMs = savedAtMs;
        }
    }
    private static final long VE_COALESCE_MS = 2_000L;
    private static final long LOG_ROTATE_BYTES = 2L * 1024L * 1024L;
    private static final int LOG_QUEUE_MAX = 512;

    private final Object ioLock = new Object();
    private final ConcurrentLinkedQueue<String> logQueue = new ConcurrentLinkedQueue<>();
    private final AtomicInteger logQueued = new AtomicInteger();
    private volatile Path file;
    private volatile Path veFile;
    private volatile Path logFile;
    private final AtomicReference<byte[]> pending = new AtomicReference<>();
    private final AtomicReference<byte[]> pendingVe = new AtomicReference<>();
    private final AtomicLong serializations = new AtomicLong();
    private volatile boolean dirty;
    private volatile long lastSnapshotMs;
    private volatile long lastSavedMs;
    private volatile long lastVeSavedMs;
    private volatile boolean stopped;
    private final Thread ioThread;

    StateStore(Path file) {
        this.file = file;
        this.veFile = veBackupPathFor(file);
        this.logFile = logPathFor(file);
        this.lastSnapshotMs = System.currentTimeMillis();
        this.ioThread = new Thread(this::ioLoop, "m52-io");
        this.ioThread.setDaemon(true);
        this.ioThread.start();
    }

    static Path defaultPath(ConfigFingerprint fp) {
        Path dir = Paths.get(System.getProperty("user.home", "."), ".m52copilot");
        return dir.resolve("state_" + fp.shortId() + ".bin");
    }

    static Path veBackupPath(ConfigFingerprint fp) {
        Path dir = Paths.get(System.getProperty("user.home", "."), ".m52copilot");
        return dir.resolve("ve_good_" + fp.shortId() + ".bin");
    }

    static Path veBackupPathFor(Path stateFile) {
        if (stateFile == null) return null;
        String name = stateFile.getFileName().toString();
        String veName = name.startsWith("state_") ? "ve_good_" + name.substring("state_".length()) : "ve_good_" + name;
        Path parent = stateFile.getParent();
        return parent != null ? parent.resolve(veName) : Paths.get(veName);
    }

    Path veFile() { return veFile; }

    static Path logPathFor(Path stateFile) {
        if (stateFile == null) return null;
        Path parent = stateFile.getParent();
        return parent != null ? parent.resolve("copilot_session.log") : Paths.get("copilot_session.log");
    }

    Path logFile() { return logFile; }

    /** Queues one timestamped diagnostic line for async append on {@code m52-io} (never blocks caller/EDT). */
    void appendLog(String line) {
        if (stopped || line == null || line.isEmpty() || logFile == null) return;
        if (logQueued.incrementAndGet() > LOG_QUEUE_MAX) {
            logQueued.decrementAndGet();
            return;
        }
        logQueue.add(Instant.now().toString() + " " + line.replace('\n', ' ').replace('\r', ' '));
    }

    /** Switches target checkpoint path when the live tune's {@link ConfigFingerprint} changes. */
    void rotateTarget(Path nextFile) {
        synchronized (ioLock) {
            flushPending();
            flushPendingVe();
            dirty = false;
            lastSnapshotMs = System.currentTimeMillis();
            file = nextFile;
            veFile = veBackupPathFor(nextFile);
            logFile = logPathFor(nextFile);
        }
    }

    /** Marks learner state dirty in O(1) without serializing. Caller serializes lazily on worker when {@link #isSaveDue(long)}. */
    void markDirty() {
        if (!stopped) dirty = true;
    }

    boolean isDirty() { return dirty; }

    boolean isSaveDue(long nowMs) {
        return !stopped && dirty && nowMs - lastSnapshotMs >= COALESCE_MS;
    }

    long serializationCount() { return serializations.get(); }

    long lastSavedMs() { return lastSavedMs; }

    /** Serializes the learner on the owning worker thread ({@code m52-copilot}) and queues bytes for immediate write on {@code m52-io}. */
    void snapshotNow(Learner learner, ConfigFingerprint fp) {
        if (stopped || learner == null || fp == null) return;
        try {
            byte[] payload = serialize(learner, fp);
            serializations.incrementAndGet();
            dirty = false;
            lastSnapshotMs = System.currentTimeMillis();
            pending.set(payload);
        } catch (IOException ignored) {
            // fail-closed: keep previous good file on disk
        }
    }

    /** Legacy immediate-serialize helper (prefer {@link #markDirty()} + {@link #snapshotNow(Learner, ConfigFingerprint)}). */
    void markDirty(Learner learner, ConfigFingerprint fp) {
        snapshotNow(learner, fp);
    }

    /** Queues the last good RAM VE table for atomic persistence (at most every 2 s on {@code m52-io}). */
    void markVeDirty(Grid ve, ConfigFingerprint fp, long savedAtMs) {
        if (stopped || ve == null || fp == null) return;
        try {
            pendingVe.set(serializeVe(ve, fp, savedAtMs > 0 ? savedAtMs : System.currentTimeMillis()));
        } catch (IOException ignored) {
            // fail-closed: keep previous good backup on disk
        }
    }

    /** Synchronously writes the last good VE backup (used by unit tests). */
    void saveVeNow(Grid ve, ConfigFingerprint fp) throws IOException {
        saveVeNow(ve, fp, System.currentTimeMillis());
    }

    void saveVeNow(Grid ve, ConfigFingerprint fp, long savedAtMs) throws IOException {
        byte[] payload = serializeVe(ve, fp, savedAtMs);
        synchronized (ioLock) {
            writeAtomic(veFile, payload);
            pendingVe.set(null);
            lastVeSavedMs = System.currentTimeMillis();
        }
    }

    /** Synchronously writes a snapshot right now (used on unit tests). */
    void saveNow(Learner learner, ConfigFingerprint fp) throws IOException {
        byte[] payload = serialize(learner, fp);
        serializations.incrementAndGet();
        synchronized (ioLock) {
            writeAtomic(file, payload);
            pending.set(null);
            dirty = false;
            long now = System.currentTimeMillis();
            lastSnapshotMs = now;
            lastSavedMs = now;
        }
    }

    /** Non-blocking shutdown: signals the background {@code m52-io} thread to flush once and exit (safe on EDT). */
    void close() {
        stopped = true;
        ioThread.interrupt();
    }

    private void ioLoop() {
        while (!stopped) {
            try {
                Thread.sleep(1000L);
            } catch (InterruptedException e) {
                break;
            }
            long now = System.currentTimeMillis();
            flushLogs();
            if (pendingVe.get() != null && now - lastVeSavedMs >= VE_COALESCE_MS) {
                flushPendingVe();
            }
            // snapshotNow() already enforces COALESCE_MS for periodic saves; flush queued snapshots immediately.
            if (pending.get() != null) {
                flushPending();
            }
        }
        // Clear any lingering interrupt flag so final NIO writes never fail with ClosedByInterruptException
        Thread.interrupted();
        flushLogs();
        flushPendingVe();
        flushPending();
    }

    private void flushPendingVe() {
        synchronized (ioLock) {
            byte[] snap = pendingVe.getAndSet(null);
            Path target = veFile;
            if (snap == null || target == null) return;
            try {
                writeAtomic(target, snap);
                lastVeSavedMs = System.currentTimeMillis();
            } catch (IOException ignored) {
                // keep running without disturbing live ECU loop
            }
        }
    }

    static byte[] serializeVe(Grid ve, ConfigFingerprint fp, long savedAtMs) throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream(4096);
        DataOutputStream out = new DataOutputStream(bos);
        out.write(VE_MAGIC);
        out.writeInt(VE_FORMAT_VERSION);
        out.writeLong(savedAtMs);
        byte[] fpBytes = fp.digest.getBytes(StandardCharsets.UTF_8);
        out.writeInt(fpBytes.length);
        out.write(fpBytes);
        int rows = ve.rows(), cols = ve.cols();
        out.writeInt(rows);
        out.writeInt(cols);
        writeDoubles(out, ve.rpm);
        writeDoubles(out, ve.load);
        for (int j = 0; j < rows; j++) writeDoubles(out, ve.v[j]);
        out.flush();
        byte[] body = bos.toByteArray();
        CRC32 crc = new CRC32();
        crc.update(body);
        out.writeInt((int) crc.getValue());
        out.flush();
        return bos.toByteArray();
    }

    /** Loads the last persisted good VE table (with saved timestamp) if magic, version, CRC-32, and fingerprint match. */
    static VeBackup loadVeBackup(Path file, ConfigFingerprint expected) {
        if (file == null || expected == null || !Files.isRegularFile(file)) return null;
        try {
            byte[] raw = Files.readAllBytes(file);
            if (raw.length < VE_MAGIC.length + 20) return null;
            for (int i = 0; i < VE_MAGIC.length; i++) if (raw[i] != VE_MAGIC[i]) return null;
            int bodyLen = raw.length - 4;
            CRC32 crc = new CRC32();
            crc.update(raw, 0, bodyLen);
            DataInputStream in = new DataInputStream(new ByteArrayInputStream(raw));
            in.skipBytes(VE_MAGIC.length);
            int ver = in.readInt();
            if (ver != VE_FORMAT_VERSION) return null;
            long savedAtMs = in.readLong();
            int fpLen = in.readInt();
            if (fpLen <= 0 || fpLen > 128) return null;
            byte[] fpBytes = new byte[fpLen];
            in.readFully(fpBytes);
            String fpDigest = new String(fpBytes, StandardCharsets.UTF_8);
            if (!expected.digest.equals(fpDigest)) return null;
            int rows = in.readInt(), cols = in.readInt();
            if (rows < 2 || cols < 2 || rows > 64 || cols > 64) return null;
            double[] rpm = readDoubles(in, cols);
            double[] load = readDoubles(in, rows);
            double[][] v = new double[rows][cols];
            for (int j = 0; j < rows; j++) v[j] = readDoubles(in, cols);
            long storedCrc = in.readInt() & 0xffffffffL;
            if (storedCrc != crc.getValue() || in.available() != 0) return null;
            for (double r : rpm) if (!Double.isFinite(r)) return null;
            for (double l : load) if (!Double.isFinite(l)) return null;
            for (int j = 0; j < rows; j++) {
                for (int i = 0; i < cols; i++) {
                    double cell = v[j][i];
                    if (!Double.isFinite(cell) || cell < 0.0 || cell > 255.0) return null;
                }
            }
            return new VeBackup(new Grid(rpm, load, v), savedAtMs);
        } catch (Exception e) {
            return null;
        }
    }

    static Grid loadVe(Path file, ConfigFingerprint expected) {
        VeBackup b = loadVeBackup(file, expected);
        return b == null ? null : b.grid;
    }

    /** Returns count of cells differing by &gt; 0.5 VE, or -1 if axes do not match. */
    static int diffCells(Grid a, Grid b) {
        if (a == null || b == null || !a.sameAxes(b)) return -1;
        int n = 0;
        for (int k = 0; k < a.size(); k++) if (Math.abs(a.cell(k) - b.cell(k)) > 0.5) n++;
        return n;
    }

    void flushLogsNow() {
        flushLogs();
    }

    private void flushLogs() {
        synchronized (ioLock) {
            if (logQueue.isEmpty()) return;
            StringBuilder sb = new StringBuilder(512);
            String ln;
            while ((ln = logQueue.poll()) != null) {
                logQueued.decrementAndGet();
                sb.append(ln).append('\n');
            }
            if (sb.length() == 0) return;
            Path target = logFile;
            if (target == null) return;
            try {
                Path parent = target.getParent();
                if (parent != null) Files.createDirectories(parent);
                if (Files.isRegularFile(target) && Files.size(target) >= LOG_ROTATE_BYTES) {
                    Path rotated = target.resolveSibling(target.getFileName().toString() + ".1");
                    try {
                        Files.move(target, rotated, StandardCopyOption.REPLACE_EXISTING);
                    } catch (IOException ignored) {
                        // best-effort rotation
                    }
                }
                Files.write(target, sb.toString().getBytes(StandardCharsets.UTF_8), StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            } catch (IOException ignored) {
                // never disturb live ECU loop on disk I/O errors
            }
        }
    }

    private void flushPending() {
        synchronized (ioLock) {
            byte[] snap = pending.getAndSet(null);
            Path target = file;
            if (snap == null || target == null) return;
            try {
                writeAtomic(target, snap);
                lastSavedMs = System.currentTimeMillis();
            } catch (IOException ignored) {
                // keep running without disturbing live ECU loop
            }
        }
    }

    /** Loads checkpoint into {@code target} iff magic, version, CRC-32, dimensions, and fingerprint all match. */
    static boolean load(Path file, Learner target, ConfigFingerprint expected) {
        if (file == null || target == null || expected == null || !Files.isRegularFile(file)) return false;
        try {
            byte[] raw = Files.readAllBytes(file);
            if (raw.length < MAGIC.length + 12) return false;
            for (int i = 0; i < MAGIC.length; i++) if (raw[i] != MAGIC[i]) return false;
            int bodyLen = raw.length - 4;
            CRC32 crc = new CRC32();
            crc.update(raw, 0, bodyLen);
            DataInputStream in = new DataInputStream(new ByteArrayInputStream(raw));
            in.skipBytes(MAGIC.length);
            int ver = in.readInt();
            if (ver != FORMAT_VERSION) return false;
            int fpLen = in.readInt();
            if (fpLen <= 0 || fpLen > 128) return false;
            byte[] fpBytes = new byte[fpLen];
            in.readFully(fpBytes);
            String fpDigest = new String(fpBytes, StandardCharsets.UTF_8);
            if (!expected.digest.equals(fpDigest)) return false;

            int rows = in.readInt(), cols = in.readInt();
            int n = rows * cols;
            if (rows != target.base.rows() || cols != target.base.cols() || n != target.x.length) return false;

            double[] baseRpm = readDoubles(in, cols);
            double[] baseLoad = readDoubles(in, rows);
            double[][] baseV = new double[rows][cols];
            for (int j = 0; j < rows; j++) baseV[j] = readDoubles(in, cols);
            Grid savedBase = new Grid(baseRpm, baseLoad, baseV);
            if (!savedBase.sameAxes(target.base)) return false;

            int obs = in.readInt();
            double[] x = readDoubles(in, n);
            double[] d = readDoubles(in, n);
            double[][] u = new double[n][n];
            for (int i = 0; i < n; i++) {
                u[i][i] = 1.0;
                for (int j = i + 1; j < n; j++) u[i][j] = in.readDouble();
            }
            double[] sec = readDoubles(in, n);
            double[] uncen = readDoubles(in, n);
            double[] lean = readDoubles(in, n);
            double[] wide = readDoubles(in, n);
            double[] thirst = readDoubles(in, n);
            double[] peak = readDoubles(in, n);
            int[] visits = new int[n];
            for (int i = 0; i < n; i++) visits[i] = in.readInt();

            long storedCrc = in.readInt() & 0xffffffffL;
            if (storedCrc != crc.getValue() || in.available() != 0) return false;

            // Validate finiteness and positive D diagonal before mutating live learner
            for (int i = 0; i < n; i++) {
                if (!Double.isFinite(x[i]) || !Double.isFinite(d[i]) || d[i] < 1e-10) return false;
                for (int j = i + 1; j < n; j++) if (!Double.isFinite(u[i][j])) return false;
            }
            Grid currentBase = target.base;
            target.restoreState(savedBase, obs, x, u, d, sec, uncen, lean, wide, thirst, peak, visits);
            if (!savedBase.same(currentBase.v)) target.rebase(currentBase);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    static int estimatedCapacity(Learner l, ConfigFingerprint fp) {
        int rows = l.base.rows(), cols = l.base.cols(), n = l.x.length;
        // Exact upper-triangular UDU^T payload (~274 KiB / 280,928 B for 16x16):
        // magic+ver+fpLen(16) + fp + base axes/grid + u+d (n*(n+1)*4) + x+6 arrays+visits (n*60) + margin(256).
        int cap = 16 + fp.digest.length() + (rows + cols + rows * cols) * 8 + n * (n + 1) * 4 + n * 60 + 256;
        return Math.max(4096, cap);
    }

    static byte[] serialize(Learner l, ConfigFingerprint fp) throws IOException {
        int rows = l.base.rows(), cols = l.base.cols(), n = l.x.length;
        ByteArrayOutputStream bos = new ByteArrayOutputStream(estimatedCapacity(l, fp));
        DataOutputStream out = new DataOutputStream(bos);
        out.write(MAGIC);
        out.writeInt(FORMAT_VERSION);
        byte[] fpBytes = fp.digest.getBytes(StandardCharsets.UTF_8);
        out.writeInt(fpBytes.length);
        out.write(fpBytes);
        out.writeInt(rows);
        out.writeInt(cols);
        writeDoubles(out, l.base.rpm);
        writeDoubles(out, l.base.load);
        for (int j = 0; j < rows; j++) writeDoubles(out, l.base.v[j]);
        out.writeInt(l.observations);
        writeDoubles(out, l.x);
        writeDoubles(out, l.d);
        for (int i = 0; i < n; i++) for (int j = i + 1; j < n; j++) out.writeDouble(l.u[i][j]);
        writeDoubles(out, l.seconds);
        writeDoubles(out, l.uncensoredSeconds);
        writeDoubles(out, l.lean);
        writeDoubles(out, l.wide);
        writeDoubles(out, l.thirst);
        writeDoubles(out, l.peak);
        for (int i = 0; i < n; i++) out.writeInt(l.visits[i]);
        out.flush();
        byte[] body = bos.toByteArray();
        CRC32 crc = new CRC32();
        crc.update(body);
        out.writeInt((int) crc.getValue());
        out.flush();
        return bos.toByteArray();
    }

    private static void writeAtomic(Path target, byte[] data) throws IOException {
        Path parent = target.getParent();
        if (parent != null) Files.createDirectories(parent);
        Path tmp = Files.createTempFile(parent != null ? parent : Paths.get("."), target.getFileName().toString() + ".", ".tmp");
        try {
            Files.write(tmp, data);
            try {
                Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            } catch (IOException e) {
                Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING);
            }
        } catch (IOException e) {
            try { Files.deleteIfExists(tmp); } catch (IOException ignored) { }
            throw e;
        }
    }

    private static void writeDoubles(DataOutputStream out, double[] a) throws IOException {
        for (double v : a) out.writeDouble(v);
    }

    private static double[] readDoubles(DataInputStream in, int n) throws IOException {
        double[] a = new double[n];
        for (int i = 0; i < n; i++) a[i] = in.readDouble();
        return a;
    }
}
