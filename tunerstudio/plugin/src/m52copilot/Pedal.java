package m52copilot;

/**
 * Dual-domain Non-Linear TPS mapping helper.
 *
 * <p>On FW v3.0 ({@code linearTps == false}), {@code currentStatus.TPS} is already mapped by the NL-TPS curve when
 * {@code m52NlTpsEnable == "Enabled"}. On FW v3.1+ ({@code linearTps == true}), {@code currentStatus.TPS} is globally
 * 100% linear while {@code itbSwitchTps} remains in the mapped {@code nlTpsPct2} domain whenever NL-TPS is enabled.
 */
final class Pedal {
    static final Pedal LINEAR = new Pedal(null, null);
    private final double[] in, out;

    Pedal(double[] in, double[] out) {
        this.in = in;
        this.out = out;
    }

    /** Curve governing the {@code tps} telemetry channel (linear on FW v3.1+; mapped on FW v3.0 when NL-TPS is on). */
    static Pedal telemetry(Ecu ecu, boolean linearTps) throws Exception {
        if (linearTps) return LINEAR;
        return itbLoad(ecu);
    }

    /** Curve governing {@code itbSwitchTps} inside {@code m52CalcITBLoad} (mapped whenever NL-TPS is enabled, in both v3.0 and v3.1). */
    static Pedal itbLoad(Ecu ecu) throws Exception {
        return "Enabled".equals(ecu.has("m52NlTpsEnable") ? ecu.option("m52NlTpsEnable") : "") ? curve(ecu) : LINEAR;
    }

    /** Telemetry domain pedal curve for this ECU's negotiated capabilities. */
    static Pedal of(Ecu ecu) throws Exception {
        return telemetry(ecu, ecu.caps().linearTps());
    }

    /** The curve stored in the tune, whether or not it is switched on. */
    static Pedal curve(Ecu ecu) throws Exception {
        return ecu.has("nlTpsRawBins") && ecu.has("nlTpsOutVals")
                ? new Pedal(ecu.array("nlTpsRawBins"), ecu.array("nlTpsOutVals"))
                : LINEAR;
    }

    double map(double linear) { return in == null ? linear : Learner.interp(in, out, linear); }

    double linear(double mapped) { return in == null ? mapped : Learner.interp(out, in, mapped); }
}
