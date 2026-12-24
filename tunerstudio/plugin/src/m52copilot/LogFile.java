package m52copilot;

import java.io.BufferedReader;
import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

/**
 * Unified read-only log reader implementing {@link Ecu}:
 * <ul>
 *   <li>TunerStudio MLG v2 binary logs (streamed via {@link FileChannel} up to {@value #DEFAULT_MAX_BYTES} B,
 *       configurable up to {@value #HARD_MAX_BYTES} B), with header bounds checks, per-record checksum verification,
 *       {@code Time = (read + add) * scale}, and embedded MSQ XML or external sidecar {@code .msq}.</li>
 *   <li>SD card {@code SPD_*.csv} / TunerStudio {@code .msl}/{@code .csv} logs paired with a sidecar {@code CurrentTune.msq}.</li>
 * </ul>
 */
final class LogFile implements Ecu {
    static final long DEFAULT_MAX_BYTES = 64L * 1024L * 1024L;
    static final long HARD_MAX_BYTES = 256L * 1024L * 1024L;
    private static final int CHUNK_BUF = 64 * 1024;

    final List<Frame> frames = new ArrayList<>();
    final Map<String, String> tune = new HashMap<>();
    final String name;
    int checksumErrors;
    private FirmwareCaps detectedCaps = FirmwareCaps.V3_0_AVR;

    LogFile(File file) throws IOException {
        this(file, null, DEFAULT_MAX_BYTES);
    }

    /** Creates a read-only ECU view directly from a standalone {@code .msq} tune file (zero temp files). */
    static LogFile fromMsqOnly(File msq) throws IOException {
        return new LogFile(msq, true);
    }

    private LogFile(File msq, boolean tuneOnly) throws IOException {
        if (msq == null || !msq.isFile()) throw new IOException("Arquivo .msq não encontrado.");
        name = msq.getName();
        loadMsqFile(msq);
    }

    LogFile(File file, File sidecarMsq) throws IOException {
        this(file, sidecarMsq, DEFAULT_MAX_BYTES);
    }

    LogFile(File file, File sidecarMsq, long maxBytes) throws IOException {
        if (file == null || !file.isFile()) throw new IOException("Arquivo de log não encontrado.");
        long cap = Math.max(1024L, Math.min(HARD_MAX_BYTES, maxBytes));
        long len = file.length();
        if (len <= 0) throw new IOException("Arquivo de log vazio.");
        if (len > cap) {
            throw new IOException("Log excede o limite de " + (cap / (1024 * 1024)) + " MiB (" + (len / (1024 * 1024)) + " MiB).");
        }
        name = file.getName();

        byte[] peek = new byte[8];
        try (FileChannel ch = FileChannel.open(file.toPath(), StandardOpenOption.READ)) {
            int got = ch.read(ByteBuffer.wrap(peek));
            if (got >= 6 && new String(peek, 0, 5, StandardCharsets.ISO_8859_1).equals("MLVLG")) {
                parseMlg(ch, len, file, sidecarMsq);
            } else {
                File msq = sidecarMsq != null ? sidecarMsq : findSidecarMsq(file);
                if (msq != null && msq.isFile()) loadMsqFile(msq);
                if (tune.isEmpty()) throw new IOException("Log CSV/MSL exige um arquivo CurrentTune.msq acompanhando.");
                parseCsv(file);
            }
        }
        if (frames.isEmpty()) throw new IOException("Log sem registros válidos.");
    }

    private static File findSidecarMsq(File logFile) {
        File dir = logFile.getParentFile();
        if (dir == null) return null;
        File cur = new File(dir, "CurrentTune.msq");
        return cur.isFile() ? cur : null;
    }

    private void parseMlg(FileChannel ch, long fileLen, File sourceFile, File sidecarMsq) throws IOException {
        ByteBuffer hdr = ByteBuffer.allocate(24).order(ByteOrder.BIG_ENDIAN);
        readFully(ch, hdr, 0);
        hdr.flip();
        byte[] magic = new byte[6];
        hdr.get(magic);
        if (!new String(magic, StandardCharsets.ISO_8859_1).startsWith("MLVLG")) {
            throw new IOException("Cabeçalho MLG inválido.");
        }
        int formatVer = hdr.getShort() & 0xffff;
        if (formatVer != 2) throw new IOException("Versão MLG não suportada: " + formatVer + " (esperado 2).");
        long start = hdr.getInt(16) & 0xffffffffL;
        int size = hdr.getShort(20) & 0xffff;
        int n = hdr.getShort(22) & 0xffff;
        if (n <= 0 || n > 1024 || size <= 0 || size > 8192) throw new IOException("Cabeçalho MLG fora dos limites.");
        long fieldsEnd = 24L + 89L * n;
        if (start < fieldsEnd || start > fileLen) throw new IOException("Offset de dados MLG inválido.");

        ByteBuffer fieldsBuf = ByteBuffer.allocate((int) (fieldsEnd - 24)).order(ByteOrder.BIG_ENDIAN);
        readFully(ch, fieldsBuf, 24);
        fieldsBuf.flip();

        int[] type = new int[n], offset = new int[n];
        double[] scale = new double[n], add = new double[n];
        String[] names = new String[n];
        int at = 0;
        for (int i = 0; i < n; i++) {
            int pos = i * 89;
            type[i] = fieldsBuf.get(pos) & 0xff;
            byte[] s = new byte[34];
            for (int k = 0; k < 34; k++) s[k] = fieldsBuf.get(pos + 1 + k);
            String t = new String(s, StandardCharsets.ISO_8859_1);
            names[i] = t.indexOf(0) >= 0 ? t.substring(0, t.indexOf(0)) : t;
            scale[i] = type[i] >= 10 ? 1.0 : fieldsBuf.getFloat(pos + 46);
            add[i] = type[i] >= 10 ? 0.0 : fieldsBuf.getFloat(pos + 50);
            if (!Double.isFinite(scale[i]) || !Double.isFinite(add[i])) throw new IOException("Escala MLG inválida em " + names[i]);
            offset[i] = at;
            at += width(type[i]);
        }
        if (at != size) throw new IOException("Registro MLG inconsistente (soma " + at + " != " + size + ").");

        int[] column = new int[Frame.CHANNELS.length];
        for (int c = 0; c < column.length; c++) {
            column[c] = -1;
            for (int i = 0; i < n; i++) if (names[i].equalsIgnoreCase(Frame.CHANNELS[c][1]) || names[i].equalsIgnoreCase(Frame.CHANNELS[c][0])) {
                column[c] = i;
                break;
            }
            if (column[c] < 0 && c < 9) throw new IOException("O log não tem o canal " + Frame.CHANNELS[c][1] + ".");
        }
        int timeIdx = -1;
        for (int i = 0; i < n; i++) if (names[i].equalsIgnoreCase("Time")) { timeIdx = i; break; }

        // Read embedded tune XML first; fall back to explicit sidecar or adjacent CurrentTune.msq only if absent
        int infoLen = (int) Math.min(4 * 1024 * 1024L, start - fieldsEnd);
        if (tune.isEmpty() && infoLen > 0) {
            ByteBuffer infoBuf = ByteBuffer.allocate(infoLen);
            readFully(ch, infoBuf, fieldsEnd);
            String info = new String(infoBuf.array(), StandardCharsets.ISO_8859_1);
            if (info.contains("<?xml") && info.contains("</msq>")) {
                parseTuneXml(info);
            }
        }
        if (tune.isEmpty()) {
            File auto = sidecarMsq != null ? sidecarMsq : findSidecarMsq(sourceFile);
            if (auto != null && auto.isFile()) loadMsqFile(auto);
        }
        if (tune.isEmpty()) throw new IOException("Este log não traz o mapa (.msq). Grave em .mlg completo ou informe um CurrentTune.msq.");

        // Stream data blocks through a bounded buffer using FileChannel
        int recBytes = 5 + size;
        int bufCap = Math.max(CHUNK_BUF, recBytes * 4);
        byte[] arr = new byte[bufCap];
        ByteBuffer bb = ByteBuffer.wrap(arr).order(ByteOrder.BIG_ENDIAN);
        int have = 0;
        long filePos = start;
        while (filePos < fileLen || have > 0) {
            if (have < Math.max(recBytes, 54) && filePos < fileLen) {
                int toRead = (int) Math.min(arr.length - have, fileLen - filePos);
                ByteBuffer slice = ByteBuffer.wrap(arr, have, toRead);
                int r = ch.read(slice, filePos);
                if (r <= 0) break;
                filePos += r;
                have += r;
            }
            int p = 0;
            while (p < have) {
                int marker = arr[p] & 0xff;
                if (marker == 1) {
                    if (have - p < 54) break;
                    p += 54;
                    continue;
                }
                if (marker != 0) throw new IOException("Bloco MLG inválido (marcador " + marker + ").");
                if (have - p < recBytes) break;

                // Verify MLG v2 8-bit sum checksum over payload bytes [p+4 .. p+4+size-1]
                int sum = 0;
                int payloadStart = p + 4;
                for (int k = 0; k < size; k++) sum += arr[payloadStart + k] & 0xff;
                int expectedCrc = arr[payloadStart + size] & 0xff;
                if ((sum & 0xff) != expectedCrc) {
                    checksumErrors++;
                    p += recBytes;
                    continue;
                }

                Frame f = new Frame();
                double ft = timeIdx < 0
                        ? frames.size() * .067
                        : (read(bb, payloadStart + offset[timeIdx], type[timeIdx]) + add[timeIdx]) * scale[timeIdx];
                if (Double.isFinite(ft)) {
                    f.t = ft;
                    for (int c = 0; c < column.length; c++) if (column[c] >= 0) {
                        int i = column[c];
                        double v = (read(bb, payloadStart + offset[i], type[i]) + add[i]) * scale[i];
                        f.set(c, v);
                    }
                    if (f.finiteCore()) frames.add(f);
                }
                p += recBytes;
            }
            if (p == 0) break;
            if (p < have) System.arraycopy(arr, p, arr, 0, have - p);
            have -= p;
        }
    }

    /** Parses Speeduino SD card SPD_*.csv or TunerStudio tab/comma-delimited .msl/.csv logs fail-closed. */
    private void parseCsv(File file) throws IOException {
        try (BufferedReader br = new BufferedReader(new InputStreamReader(Files.newInputStream(file.toPath()), StandardCharsets.ISO_8859_1))) {
            String header = null;
            String sep = ",";
            String line;
            while ((line = br.readLine()) != null) {
                String trimmed = line.trim();
                if (trimmed.isEmpty() || trimmed.startsWith("#") || trimmed.startsWith("Capture")) continue;
                if (trimmed.contains("\t")) sep = "\t";
                else if (trimmed.contains(";")) sep = ";";
                String[] cols = trimmed.split(sep, -1);
                if (cols.length >= 6 && hasColumn(cols, "RPM")) {
                    header = trimmed;
                    break;
                }
            }
            if (header == null) throw new IOException("Cabeçalho CSV/MSL sem coluna RPM.");
            String[] names = header.split(sep, -1);
            for (int i = 0; i < names.length; i++) names[i] = names[i].trim().replace("\"", "");

            int[] column = new int[Frame.CHANNELS.length];
            for (int c = 0; c < column.length; c++) {
                column[c] = -1;
                for (int i = 0; i < names.length; i++) {
                    if (names[i].equalsIgnoreCase(Frame.CHANNELS[c][1]) || names[i].equalsIgnoreCase(Frame.CHANNELS[c][0])) {
                        column[c] = i;
                        break;
                    }
                }
                if (column[c] < 0 && c < 9) throw new IOException("O log CSV não tem a coluna " + Frame.CHANNELS[c][1] + ".");
            }
            int timeIdx = -1;
            for (int i = 0; i < names.length; i++) if (names[i].equalsIgnoreCase("Time")) { timeIdx = i; break; }
            // Optional packed Speeduino 202501 bitfield columns (status1 bit 4 = DFCOOn; status2/spark bit 7 = sync, bit 2 = hardLimitOn)
            int status1Idx = findCol(names, "status1", "Status1");
            int status2Idx = findCol(names, "status2", "Status2", "spark", "Spark");

            while ((line = br.readLine()) != null) {
                String trimmed = line.trim();
                if (trimmed.isEmpty() || trimmed.startsWith("MARK")) continue;
                String[] parts = trimmed.split(sep, -1);
                if (parts.length < names.length) continue;
                double ft;
                try {
                    ft = timeIdx < 0 ? frames.size() * .0333 : Double.parseDouble(parts[timeIdx].trim());
                } catch (NumberFormatException unitsRow) {
                    continue; // skip units row directly under header (e.g. "s", "RPM", "kPa")
                }
                if (!Double.isFinite(ft)) continue;
                Frame f = new Frame();
                f.t = ft;
                // Fail-closed defaults if optional safety columns are missing in CSV
                f.sync = false;
                f.dfco = false;
                f.hard = false;
                boolean badRow = false;
                for (int c = 0; c < column.length; c++) {
                    if (column[c] < 0) continue;
                    try {
                        double v = Double.parseDouble(parts[column[c]].trim());
                        f.set(c, v);
                    } catch (NumberFormatException ex) {
                        badRow = true;
                        break;
                    }
                }
                if (badRow) continue;
                // Decode packed Speeduino 202501 status bitmasks fail-closed when discrete boolean columns are absent
                if (column[22] < 0 && status1Idx >= 0) {
                    try {
                        int st1 = (int) Math.round(Double.parseDouble(parts[status1Idx].trim()));
                        f.dfco = (st1 & 0x10) != 0;   // BIT_STATUS1_DFCO = bit 4
                    } catch (NumberFormatException ignored) {
                        f.dfco = true;                // fail-closed
                    }
                }
                if (column[23] < 0) {
                    if (status2Idx >= 0) {
                        try {
                            int st2 = (int) Math.round(Double.parseDouble(parts[status2Idx].trim()));
                            f.sync = (st2 & 0x80) != 0; // BIT_STATUS2_SYNC = bit 7
                        } catch (NumberFormatException ignored) {
                            f.sync = false;
                        }
                    } else {
                        f.sync = false;               // fail-closed without sync source
                    }
                }
                if (column[24] < 0) {
                    if (status2Idx >= 0) {
                        try {
                            int st2 = (int) Math.round(Double.parseDouble(parts[status2Idx].trim()));
                            f.hard = (st2 & 0x04) != 0; // BIT_STATUS2_HRDLIM = bit 2
                        } catch (NumberFormatException ignored) {
                            f.hard = true;            // fail-closed
                        }
                    } else {
                        f.hard = true;                // fail-closed without hard-limit source
                    }
                }
                if (column[15] < 0 && f.rpm > 0 && f.pw > 0) {
                    // Fail-closed duty estimate when Duty Cycle column omitted (semi-seq 6+3: 1 squirt/rev)
                    f.duty = f.pw / (60000.0 / Math.max(400.0, f.rpm)) * 100.0;
                }
                if (f.finiteCore()) frames.add(f);
            }
        }
    }

    private static boolean hasColumn(String[] cols, String target) {
        for (String c : cols) if (c.trim().replace("\"", "").equalsIgnoreCase(target)) return true;
        return false;
    }

    private static int findCol(String[] cols, String... alts) {
        for (String a : alts) for (int i = 0; i < cols.length; i++) if (cols[i].equalsIgnoreCase(a)) return i;
        return -1;
    }

    private static void readFully(FileChannel ch, ByteBuffer dst, long pos) throws IOException {
        long p = pos;
        while (dst.hasRemaining()) {
            int r = ch.read(dst, p);
            if (r < 0) throw new IOException("Fim inesperado do arquivo MLG.");
            p += r;
        }
    }

    private static int width(int t) throws IOException {
        switch (t) {
            case 0: case 1: case 10: case 16: return 1;
            case 2: case 3: case 11: case 17: return 2;
            case 4: case 5: case 7: case 12: case 18: return 4;
            case 6: return 8;
            default: throw new IOException("Tipo MLG " + t);
        }
    }

    private static double read(ByteBuffer b, int p, int t) {
        switch (t) {
            case 1: return b.get(p);
            case 2: case 11: case 17: return b.getShort(p) & 0xffff;
            case 3: return b.getShort(p);
            case 4: case 12: case 18: return b.getInt(p) & 0xffffffffL;
            case 5: return b.getInt(p);
            case 6: return b.getLong(p);
            case 7: return b.getFloat(p);
            default: return b.get(p) & 0xff;
        }
    }

    private void loadMsqFile(File msq) throws IOException {
        if (!msq.isFile()) throw new IOException("Arquivo .msq não encontrado: " + msq);
        if (msq.length() > 16L * 1024L * 1024L) throw new IOException("Arquivo .msq grande demais.");
        parseTuneXml(new String(Files.readAllBytes(msq.toPath()), StandardCharsets.ISO_8859_1));
    }

    private void parseTuneXml(String info) throws IOException {
        int a = info.indexOf("<?xml"), z = info.indexOf("</msq>");
        if (a < 0 || z < a) throw new IOException("XML .msq ausente ou incompleto.");
        try {
            DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();
            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            Document doc = f.newDocumentBuilder().parse(new ByteArrayInputStream(info.substring(a, z + 6).getBytes(StandardCharsets.ISO_8859_1)));
            StringBuilder ver = new StringBuilder();
            NodeList vlist = doc.getElementsByTagName("versionInfo");
            if (vlist.getLength() > 0) ver.append(((Element) vlist.item(0)).getAttribute("firmwareInfo")).append(' ');
            NodeList blist = doc.getElementsByTagName("bibliography");
            if (blist.getLength() > 0) ver.append(((Element) blist.item(0)).getAttribute("tuneComment"));
            detectedCaps = FirmwareCaps.parse(ver.toString());

            NodeList list = doc.getElementsByTagName("constant");
            for (int i = 0; i < list.getLength(); i++) {
                Element e = (Element) list.item(i);
                tune.put(e.getAttribute("name"), e.getTextContent().trim().replace("\"", ""));
            }
            if (tune.containsKey("m52FwTarget")) {
                FirmwareCaps c = FirmwareCaps.parse(tune.get("m52FwTarget"));
                if (c.known()) detectedCaps = c;
            }
        } catch (IOException e) {
            throw e;
        } catch (Exception e) {
            throw new IOException("Mapa ilegível dentro do arquivo.", e);
        }
    }

    @Override public FirmwareCaps caps() { return detectedCaps; }

    @Override public boolean online() { return false; }

    @Override public boolean has(String k) { return tune.containsKey(k); }

    private String need(String k) throws IOException {
        String v = tune.get(k);
        if (v == null) throw new IOException("Falta " + k + " no mapa.");
        return v;
    }

    @Override public double[] array(String k) throws IOException {
        String[] s = need(k).split("\\s+");
        double[] r = new double[s.length];
        for (int i = 0; i < r.length; i++) r[i] = Double.parseDouble(s[i]);
        return r;
    }

    @Override public double[][] table(String k) throws IOException {
        double[] a = array(k);
        int n = (int) Math.round(Math.sqrt(a.length));
        double[][] r = new double[n][n];
        for (int i = 0; i < n * n; i++) r[i / n][i % n] = a[i];
        return r;
    }

    @Override public double scalar(String k) throws IOException { return Double.parseDouble(need(k)); }

    @Override public String option(String k) throws IOException { return need(k); }

    private static UnsupportedOperationException readOnly() { return new UnsupportedOperationException("Log gravado: só leitura."); }

    @Override public void setTable(String k, double[][] v) { throw readOnly(); }

    @Override public void setArray(String k, double[] v) { throw readOnly(); }

    @Override public void setScalar(String k, double v) { throw readOnly(); }

    @Override public void setOption(String k, String v) { throw readOnly(); }

    @Override public String label() { return "LOG " + name; }
}
