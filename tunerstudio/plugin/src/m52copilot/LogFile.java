package m52copilot;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

/** TunerStudio MLG v2 log together with the tune TunerStudio embeds in it. Implements {@link Ecu} so the same engine can replay it. */
final class LogFile implements Ecu {
    final List<Frame> frames = new ArrayList<>();
    final Map<String, String> tune = new HashMap<>();
    final String name;

    LogFile(File file) throws IOException {
        name = file.getName();
        ByteBuffer b = ByteBuffer.wrap(Files.readAllBytes(file.toPath()));
        byte[] magic = new byte[6];
        b.get(magic);
        if (!new String(magic, StandardCharsets.ISO_8859_1).startsWith("MLVLG") || b.getShort() != 2) throw new IOException("Esperado um log .mlg do TunerStudio.");
        int start = b.getInt(16), size = b.getShort(20) & 0xffff, n = b.getShort(22) & 0xffff, pos = 24;
        int[] type = new int[n], offset = new int[n];
        double[] scale = new double[n], add = new double[n];
        String[] names = new String[n];
        int at = 0;
        for (int i = 0; i < n; i++, pos += 89) {
            type[i] = b.get(pos) & 0xff;
            byte[] s = new byte[34];
            for (int k = 0; k < 34; k++) s[k] = b.get(pos + 1 + k);
            String t = new String(s, StandardCharsets.ISO_8859_1);
            names[i] = t.indexOf(0) >= 0 ? t.substring(0, t.indexOf(0)) : t;
            scale[i] = type[i] >= 10 ? 1 : b.getFloat(pos + 46);
            add[i] = type[i] >= 10 ? 0 : b.getFloat(pos + 50);
            offset[i] = at;
            at += width(type[i]);
        }
        if (at != size) throw new IOException("Registro MLG inconsistente.");
        int[] column = new int[Frame.CHANNELS.length];
        for (int c = 0; c < column.length; c++) {
            column[c] = -1;
            for (int i = 0; i < n; i++) if (names[i].equalsIgnoreCase(Frame.CHANNELS[c][1])) column[c] = i;
            if (column[c] < 0 && c < 9) throw new IOException("O log não tem o canal " + Frame.CHANNELS[c][1] + ".");
        }
        int time = -1;
        for (int i = 0; i < n; i++) if (names[i].equals("Time")) time = i;
        readTune(new String(b.array(), pos, Math.max(0, start - pos), StandardCharsets.ISO_8859_1));
        for (int r = start; r + 5 + size <= b.limit(); ) {
            int marker = b.get(r);
            if (marker == 1) {
                r += 54;
                continue;
            }
            if (marker != 0) throw new IOException("Bloco MLG inválido.");
            Frame f = new Frame();
            f.t = time < 0 ? frames.size() * .067 : read(b, r + 4 + offset[time], type[time]) * scale[time] + add[time];
            for (int c = 0; c < column.length; c++) if (column[c] >= 0) {
                int i = column[c];
                f.set(c, (read(b, r + 4 + offset[i], type[i]) + add[i]) * scale[i]);
            }
            if (!Double.isNaN(f.t)) frames.add(f);
            r += 5 + size;
        }
        if (frames.isEmpty()) throw new IOException("Log sem registros.");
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

    private void readTune(String info) throws IOException {
        int a = info.indexOf("<?xml"), z = info.indexOf("</msq>");
        if (a < 0 || z < a) throw new IOException("Este log não traz o mapa. Grave em .mlg pelo TunerStudio.");
        try {
            DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();
            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            NodeList list = f.newDocumentBuilder().parse(new ByteArrayInputStream(info.substring(a, z + 6).getBytes(StandardCharsets.ISO_8859_1))).getElementsByTagName("constant");
            for (int i = 0; i < list.getLength(); i++) {
                Element e = (Element) list.item(i);
                tune.put(e.getAttribute("name"), e.getTextContent().trim().replace("\"", ""));
            }
        } catch (IOException e) {
            throw e;
        } catch (Exception e) {
            throw new IOException("Mapa ilegível dentro do log.", e);
        }
    }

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
