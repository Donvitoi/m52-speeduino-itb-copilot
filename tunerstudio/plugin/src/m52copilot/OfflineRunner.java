package m52copilot;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;

/**
 * Option A (C1) zero-serial Offline CLI bundled directly inside {@code tunerstudio/M52-CoPilot.jar}.
 *
 * <p>Uses the exact same {@link LogFile}, {@link Learner} (Bierman UDU^T + Tobit/Huber + Schur barriers),
 * {@link Tuner}, {@link SwitchFinder}, {@link ConfigFingerprint}, and {@link TableFile} engine as the live
 * TunerStudio plugin — zero mathematical duplication in Python.
 *
 * <p>Usage:
 * <pre>
 *   java -cp tunerstudio/M52-CoPilot.jar m52copilot.OfflineRunner \
 *     [--tune dist/M52_StageA_ReadyToRun.msq] \
 *     --logs log1.mlg [log2.mlg ...] \
 *     [--eval-log heldout.mlg] \
 *     [--out-json report.json] \
 *     [--out-table suggested.table] \
 *     [--max-bytes 67108864]
 * </pre>
 */
public final class OfflineRunner {
    static final String VERSION = "2.1.0";

    private OfflineRunner() { }

    static final class EvalStats {
        int samples;
        double seconds, railSeconds, mae, medianError, pctLeanOver5;
    }

    public static void main(String[] args) throws Exception {
        File tuneFile = null, evalFile = null, outJson = null, outTable = null;
        long maxBytes = LogFile.DEFAULT_MAX_BYTES;
        List<File> logFiles = new ArrayList<>();
        boolean trackMode = false;

        for (int i = 0; i < args.length; i++) {
            String a = args[i];
            if ("--tune".equals(a) && i + 1 < args.length) tuneFile = new File(args[++i]);
            else if ("--eval-log".equals(a) && i + 1 < args.length) evalFile = new File(args[++i]);
            else if ("--out-json".equals(a) && i + 1 < args.length) outJson = new File(args[++i]);
            else if ("--out-table".equals(a) && i + 1 < args.length) outTable = new File(args[++i]);
            else if ("--max-bytes".equals(a) && i + 1 < args.length) maxBytes = Long.parseLong(args[++i]);
            else if ("--track".equals(a)) trackMode = true;
            else if ("--logs".equals(a)) {
                while (i + 1 < args.length && !args[i + 1].startsWith("--")) logFiles.add(new File(args[++i]));
            } else if (!a.startsWith("--")) {
                logFiles.add(new File(a));
            }
        }
        if (logFiles.isEmpty()) {
            System.err.println("Uso: java -cp M52-CoPilot.jar m52copilot.OfflineRunner [--tune base.msq] --logs a.mlg [b.mlg ...] [--eval-log c.mlg] [--out-json out.json] [--out-table out.table]");
            System.exit(2);
        }

        // Load first log (passing tuneFile as fallback sidecar for CSV/MSL logs without embedded MSQ)
        LogFile firstLog = new LogFile(logFiles.get(0), tuneFile, maxBytes);
        Ecu targetEcu = tuneFile != null ? new MsqEcu(tuneFile) : firstLog;
        Tuner tuner = new Tuner(targetEcu);
        tuner.trackMode = trackMode;
        ConfigFingerprint targetFp = ConfigFingerprint.of(targetEcu);

        int totalFrames = 0, totalChecksumErrors = 0;
        List<String> skippedLogs = new ArrayList<>();
        List<LogFile> loaded = new ArrayList<>();
        for (int idx = 0; idx < logFiles.size(); idx++) {
            LogFile lf = idx == 0 ? firstLog : new LogFile(logFiles.get(idx), tuneFile, maxBytes);
            loaded.add(lf);
            totalFrames += lf.frames.size();
            totalChecksumErrors += lf.checksumErrors;

            // Always collect SwitchFinder knee points (manifold physics independent of VE)
            Pedal logTel = Pedal.telemetry(lf, lf.caps().linearTps());
            tuner.knee.fresh();
            tuner.knee.pedal = logTel;
            for (Frame f : lf.frames) tuner.knee.offer(f);
            tuner.knee.fresh();

            ConfigFingerprint lfFp = ConfigFingerprint.of(lf);
            double refBaro = lf.frames.get(lf.frames.size() / 2).baro;
            String why = targetFp.incompatibilityForLog(lfFp, refBaro);
            if (!why.isEmpty()) {
                skippedLogs.add(lf.name + ":" + why);
                continue;
            }
            double limit = lf.has("dutyLim") ? lf.scalar("dutyLim") : 100.0;
            Pedal targetTel = tuner.knee.pedal;
            tuner.learner.fresh();
            for (Frame f : lf.frames) {
                Frame x = f.copy();
                if (!tuner.itb) x.load = f.map;
                x.tps = targetTel.map(logTel.linear(f.tps));
                tuner.learner.offer(x, limit);
            }
            tuner.learner.fresh();
        }

        // Build suggested VE grid bounded by +-8% authority around base
        double[][] suggestedV = Grid.copy(tuner.base.v);
        int c = tuner.base.cols(), changedCells = 0;
        for (int k = 0; k < tuner.base.size(); k++) {
            double w = Math.max(1, Math.min(255, Math.rint(tuner.wanted(k))));
            suggestedV[k / c][k % c] = w;
            if (w != tuner.base.cell(k)) changedCells++;
        }
        Grid suggested = tuner.base.with(suggestedV);

        if (outTable != null) {
            Files.write(outTable.toPath(), TableFile.ve(suggested, "M52-CoPilot v" + VERSION + " OfflineRunner").getBytes(StandardCharsets.UTF_8));
        }

        // Evaluate both base and suggested VE on held-out eval log (or concatenated training logs)
        List<LogFile> evalSet = new ArrayList<>();
        if (evalFile != null) evalSet.add(new LogFile(evalFile, tuneFile, maxBytes));
        else evalSet.addAll(loaded);

        EvalStats baseEval = evaluate(evalSet, tuner.base, tuner.itb, tuner.stoich, tuner.caps.railLambda());
        EvalStats suggEval = evaluate(evalSet, suggested, tuner.itb, tuner.stoich, tuner.caps.railLambda());
        SwitchFinder.Result[] knee = tuner.knee.results();

        String json = toJson(targetFp, tuner, suggested, baseEval, suggEval, knee, totalFrames, totalChecksumErrors, skippedLogs, evalFile != null);
        if (outJson != null) Files.write(outJson.toPath(), json.getBytes(StandardCharsets.UTF_8));
        else System.out.println(json);
    }

    /** Evaluates a candidate VE grid against steady-state frames using exact Speeduino Q8 lookup. */
    static EvalStats evaluate(List<LogFile> logs, Grid candidate, boolean itb, double stoich, double railLambda) throws Exception {
        EvalStats st = new EvalStats();
        ArrayList<Double> signedErrs = new ArrayList<>();
        double absSum = 0.0, lean5Sec = 0.0;
        for (LogFile lf : logs) {
            double limit = lf.has("dutyLim") ? lf.scalar("dutyLim") : 100.0;
            Learner gate = new Learner(candidate, stoich, itb, railLambda);
            Pedal logTel = Pedal.telemetry(lf, lf.caps().linearTps());
            Frame prev = null;
            for (Frame raw : lf.frames) {
                double dt = prev == null ? 0.066 : Math.max(0.01, Math.min(0.25, raw.t - prev.t));
                prev = raw;
                Frame f = raw.copy();
                if (!itb) f.load = raw.map;
                f.tps = logTel.linear(raw.tps);
                if (!gate.offer(f, limit)) continue;
                double lam = f.afr / stoich;
                double tgt = f.target / stoich;
                if (lam >= railLambda) {
                    st.railSeconds += dt;
                    continue;
                }
                // True required VE at this operating point = recorded VE1 * (measured_lambda / target_lambda) * (EGO / 100)
                double reqVe = f.ve1 * (lam / tgt) * (f.ego / 100.0);
                double candVe = candidate.q8(f.rpm, f.load);
                if (candVe <= 0 || reqVe <= 0) continue;
                double err = reqVe / candVe - 1.0; // >0 means candidate is lean
                st.samples++;
                st.seconds += dt;
                absSum += Math.abs(err) * dt;
                if (err > 0.05) lean5Sec += dt;
                signedErrs.add(err);
            }
        }
        if (st.seconds > 0) {
            st.mae = absSum / st.seconds;
            st.pctLeanOver5 = 100.0 * lean5Sec / st.seconds;
        }
        if (!signedErrs.isEmpty()) {
            double[] arr = new double[signedErrs.size()];
            for (int i = 0; i < arr.length; i++) arr[i] = signedErrs.get(i);
            Arrays.sort(arr);
            st.medianError = Learner.medianSorted(arr);
        }
        return st;
    }

    private static String toJson(
            ConfigFingerprint fp, Tuner tuner, Grid suggested,
            EvalStats baseEval, EvalStats suggEval, SwitchFinder.Result[] knee,
            int totalFrames, int checksumErrors, List<String> skipped, boolean heldOut) {
        StringBuilder b = new StringBuilder();
        b.append("{\n");
        b.append("  \"version\": \"").append(VERSION).append("\",\n");
        b.append("  \"fw_caps\": \"").append(esc(tuner.caps.token)).append("\",\n");
        b.append("  \"fingerprint\": \"").append(esc(fp.digest)).append("\",\n");
        b.append("  \"itb_mode\": ").append(tuner.itb).append(",\n");
        b.append("  \"rail_lambda\": ").append(fmt(tuner.caps.railLambda(), 3)).append(",\n");
        b.append("  \"total_frames\": ").append(totalFrames).append(",\n");
        b.append("  \"checksum_errors\": ").append(checksumErrors).append(",\n");
        b.append("  \"observations\": ").append(tuner.learner.observations).append(",\n");
        b.append("  \"held_out_eval\": ").append(heldOut).append(",\n");
        int changed = 0, settled = 0;
        for (int k = 0; k < tuner.base.size(); k++) {
            if (suggested.cell(k) != tuner.base.cell(k)) changed++;
            if (tuner.learner.settled(k, suggested.cell(k))) settled++;
        }
        b.append("  \"cells_changed\": ").append(changed).append(",\n");
        b.append("  \"cells_settled\": ").append(settled).append(",\n");
        b.append("  \"base_eval\": ").append(evalJson(baseEval)).append(",\n");
        b.append("  \"suggested_eval\": ").append(evalJson(suggEval)).append(",\n");
        b.append("  \"skipped_logs\": [");
        for (int i = 0; i < skipped.size(); i++) {
            if (i > 0) b.append(", ");
            b.append('"').append(esc(skipped.get(i))).append('"');
        }
        b.append("],\n");
        b.append("  \"switch_knee\": [\n");
        for (int i = 0; i < knee.length; i++) {
            SwitchFinder.Result r = knee[i];
            b.append(String.format(Locale.US,
                    "    {\"rpm\": %.0f, \"tps\": %.2f, \"error\": %.2f, \"episodes\": %d, \"measured\": %s, \"solid\": %s}%s\n",
                    r.rpm, r.tps, r.error, r.episodes, r.measured, r.solid(), i + 1 < knee.length ? "," : ""));
        }
        b.append("  ]\n");
        b.append("}\n");
        return b.toString();
    }

    private static String evalJson(EvalStats s) {
        return String.format(Locale.US,
                "{\"samples\": %d, \"seconds\": %.2f, \"rail_seconds\": %.2f, \"mae_pct\": %.3f, \"median_err_pct\": %.3f, \"pct_lean_over_5\": %.2f}",
                s.samples, s.seconds, s.railSeconds, s.mae * 100.0, s.medianError * 100.0, s.pctLeanOver5);
    }

    private static String fmt(double v, int digits) {
        return String.format(Locale.US, "%." + digits + "f", v);
    }

    private static String esc(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    /** Read-only {@link Ecu} backed directly by a standalone {@code .msq} file. */
    static final class MsqEcu implements Ecu {
        private final LogFile backing;

        MsqEcu(File msq) throws Exception {
            backing = LogFile.fromMsqOnly(msq);
        }

        @Override public FirmwareCaps caps() { return backing.caps(); }
        @Override public boolean online() { return false; }
        @Override public boolean has(String k) { return backing.has(k); }
        @Override public double[][] table(String k) throws Exception { return backing.table(k); }
        @Override public double[] array(String k) throws Exception { return backing.array(k); }
        @Override public double scalar(String k) throws Exception { return backing.scalar(k); }
        @Override public String option(String k) throws Exception { return backing.option(k); }
        @Override public void setTable(String k, double[][] v) { throw new UnsupportedOperationException(); }
        @Override public void setArray(String k, double[] v) { throw new UnsupportedOperationException(); }
        @Override public void setScalar(String k, double v) { throw new UnsupportedOperationException(); }
        @Override public void setOption(String k, String v) { throw new UnsupportedOperationException(); }
        @Override public String label() { return "MSQ " + backing.name; }
    }
}
