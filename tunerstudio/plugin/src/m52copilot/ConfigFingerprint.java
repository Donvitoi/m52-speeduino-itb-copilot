package m52copilot;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Single fail-closed identity of a tune's fuel equation, axes, baro curve, firmware capabilities, and (in ITB mode)
 * switch/pedal curves. Shared across live sessions, log import ({@link Session#learnFrom}), binary state persistence
 * ({@link StateStore}), and offline CLI replay ({@link OfflineRunner}).
 */
final class ConfigFingerprint {
    private static final String[] SCALARS = {"reqFuel", "injOpen", "divider", "stoich"};
    private static final String[] OPTIONS = {"multiplyMAP", "includeAFR", "incorporateAFR", "injLayout", "alternate", "nInjectors", "nCylinders", "algorithm"};
    private static final String[] EXTRA_ARRAYS = {"injVoltageCorrectionValues", "airDenRates"};

    final FirmwareCaps caps;
    final boolean itb;
    final boolean nlTps;
    final double[] rpmBins;
    final double[] fuelLoadBins;
    final double[] baroBins;
    final double[] baroValues;
    final double[] itbRpmBins;
    final double[] itbSwitchTps;
    final double[] itbSwitchLoad;
    final double itbBaroSwitchPct;
    final double itbBlendBand;
    final Pedal itbPedal;
    final Map<String, Double> scalars;
    final Map<String, String> options;
    final Map<String, double[]> extraArrays;
    final String digest;

    private ConfigFingerprint(
            FirmwareCaps caps,
            boolean itb,
            boolean nlTps,
            double[] rpmBins,
            double[] fuelLoadBins,
            double[] baroBins,
            double[] baroValues,
            double[] itbRpmBins,
            double[] itbSwitchTps,
            double[] itbSwitchLoad,
            double itbBaroSwitchPct,
            double itbBlendBand,
            Pedal itbPedal,
            Map<String, Double> scalars,
            Map<String, String> options,
            Map<String, double[]> extraArrays) {
        this.caps = caps;
        this.itb = itb;
        this.nlTps = nlTps;
        this.rpmBins = rpmBins;
        this.fuelLoadBins = fuelLoadBins;
        this.baroBins = baroBins;
        this.baroValues = baroValues;
        this.itbRpmBins = itbRpmBins;
        this.itbSwitchTps = itbSwitchTps;
        this.itbSwitchLoad = itbSwitchLoad;
        this.itbBaroSwitchPct = itbBaroSwitchPct;
        this.itbBlendBand = itbBlendBand;
        this.itbPedal = itbPedal;
        this.scalars = scalars;
        this.options = options;
        this.extraArrays = extraArrays;
        this.digest = computeDigest();
    }

    static ConfigFingerprint of(Ecu ecu) throws Exception {
        FirmwareCaps caps = ecu.caps();
        boolean itb = ecu.has("m52ItbLoadEnable") && "Enabled".equals(ecu.option("m52ItbLoadEnable"));
        boolean nlTps = ecu.has("m52NlTpsEnable") && "Enabled".equals(ecu.option("m52NlTpsEnable"));
        double[] rpm = ecu.array("rpmBins");
        double[] load = ecu.array("fuelLoadBins");
        double[] bBins = ecu.has("baroFuelBins") ? ecu.array("baroFuelBins") : new double[0];
        double[] bVals = ecu.has("baroFuelValues") ? ecu.array("baroFuelValues") : new double[0];
        double[] iRpm = itb && ecu.has("itbRpmBins") ? ecu.array("itbRpmBins") : new double[0];
        double[] iSw = itb && ecu.has("itbSwitchTps") ? ecu.array("itbSwitchTps") : new double[0];
        double[] iLd = itb && ecu.has("itbSwitchLoad") ? ecu.array("itbSwitchLoad") : new double[0];
        double iBaro = itb && ecu.has("itbBaroSwitchPct") ? ecu.scalar("itbBaroSwitchPct") : 90.0;
        double iBand = itb && ecu.has("itbBlendBand") ? ecu.scalar("itbBlendBand") : 2.0;
        Pedal pedal = Pedal.itbLoad(ecu);
        Map<String, Double> sc = new LinkedHashMap<>();
        for (String k : SCALARS) if (ecu.has(k)) sc.put(k, ecu.scalar(k));
        Map<String, String> op = new LinkedHashMap<>();
        for (String k : OPTIONS) if (ecu.has(k)) op.put(k, ecu.option(k));
        Map<String, double[]> xa = new LinkedHashMap<>();
        for (String k : EXTRA_ARRAYS) if (ecu.has(k)) xa.put(k, ecu.array(k));
        return new ConfigFingerprint(caps, itb, nlTps, rpm, load, bBins, bVals, iRpm, iSw, iLd, iBaro, iBand, pedal, sc, op, xa);
    }

    double densityAt(double baro) {
        if (baroBins.length == 0 || baroValues.length != baroBins.length) return 1.0;
        return Learner.interp(baroBins, baroValues, baro) / 100.0;
    }

    /**
     * Checks whether observations from {@code source} (a recorded log) can be merged into this live/target config.
     * Returns empty string when compatible, or a short PT-BR explanation when incompatible.
     */
    String incompatibilityForLog(ConfigFingerprint source, double refBaro) {
        for (String k : SCALARS) {
            Double a = scalars.get(k), b = source.scalars.get(k);
            if ((a == null) != (b == null)) return k + " ausente";
            if (a != null && Math.abs(a - b) > .001) return k;
        }
        for (String k : OPTIONS) {
            String a = options.get(k), b = source.options.get(k);
            if ((a == null) != (b == null)) return k + " ausente";
            if (a != null && !a.equals(b)) return k;
        }
        for (String k : EXTRA_ARRAYS) {
            double[] a = extraArrays.get(k), b = source.extraArrays.get(k);
            if ((a == null) != (b == null)) return k + " ausente";
            if (a != null && !sameArray(a, b, .05)) return k;
        }
        double dMine = densityAt(refBaro), dTheirs = source.densityAt(refBaro);
        if (dMine <= 0 || dTheirs <= 0 || Math.abs(dTheirs / dMine - 1) > .015) return "correção de altitude";
        if (itb) {
            if (!source.itb) return "carga em kPa";
            if (!Arrays.equals(itbRpmBins, source.itbRpmBins)
                    || !Arrays.equals(itbSwitchTps, source.itbSwitchTps)
                    || !Arrays.equals(itbSwitchLoad, source.itbSwitchLoad)
                    || Math.abs(itbBaroSwitchPct - source.itbBaroSwitchPct) > .5
                    || Math.abs(itbBlendBand - source.itbBlendBand) > .2) {
                return "curva de virada";
            }
            for (double p = 0; p <= 100; p += .5) {
                if (Math.abs(itbPedal.map(p) - source.itbPedal.map(p)) > .3) return "curva de pedal";
            }
        }
        return "";
    }

    /** Strict equality required to reload a persisted {@link StateStore} UDU^T checkpoint. */
    boolean matchesExact(ConfigFingerprint other) {
        return other != null && digest.equals(other.digest);
    }

    String shortId() { return digest.substring(0, 12); }

    private String computeDigest() {
        StringBuilder sb = new StringBuilder();
        sb.append("fw=").append(caps.token).append("|itb=").append(itb).append("|nl=").append(nlTps);
        appendArray(sb, "|rpm=", rpmBins);
        appendArray(sb, "|load=", fuelLoadBins);
        appendArray(sb, "|bb=", baroBins);
        appendArray(sb, "|bv=", baroValues);
        for (Map.Entry<String, Double> e : scalars.entrySet()) {
            sb.append('|').append(e.getKey()).append('=').append(String.format(Locale.US, "%.4f", e.getValue()));
        }
        for (Map.Entry<String, String> e : options.entrySet()) {
            sb.append('|').append(e.getKey()).append('=').append(e.getValue());
        }
        for (Map.Entry<String, double[]> e : extraArrays.entrySet()) {
            appendArray(sb, "|" + e.getKey() + "=", e.getValue());
        }
        if (itb) {
            appendArray(sb, "|ir=", itbRpmBins);
            appendArray(sb, "|is=", itbSwitchTps);
            appendArray(sb, "|il=", itbSwitchLoad);
            sb.append(String.format(Locale.US, "|ib=%.2f|bd=%.2f", itbBaroSwitchPct, itbBlendBand));
            for (double p = 0; p <= 100; p += 10) {
                sb.append(String.format(Locale.US, ",%.2f", itbPedal.map(p)));
            }
        }
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] h = md.digest(sb.toString().getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(h.length * 2);
            for (byte b : h) hex.append(String.format(Locale.US, "%02x", b & 0xff));
            return hex.toString();
        } catch (Exception e) {
            throw new AssertionError(e);
        }
    }

    private static boolean sameArray(double[] a, double[] b, double tol) {
        if (a.length != b.length) return false;
        for (int i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > tol) return false;
        return true;
    }

    private static void appendArray(StringBuilder sb, String tag, double[] a) {
        sb.append(tag);
        for (int i = 0; i < a.length; i++) {
            if (i > 0) sb.append(',');
            sb.append(String.format(Locale.US, "%.3f", a[i]));
        }
    }
}
