package m52copilot;

/** The firmware's optional pedal curve. When it is on, every TPS the ECU reports or compares (including itbSwitchTps) is the mapped one. */
final class Pedal {
    static final Pedal LINEAR = new Pedal(null, null);
    private final double[] in, out;

    Pedal(double[] in, double[] out) {
        this.in = in;
        this.out = out;
    }

    static Pedal of(Ecu ecu) throws Exception {
        return "Enabled".equals(ecu.has("m52NlTpsEnable") ? ecu.option("m52NlTpsEnable") : "") ? curve(ecu) : LINEAR;
    }

    /** The curve stored in the tune, whether or not it is switched on. */
    static Pedal curve(Ecu ecu) throws Exception { return ecu.has("nlTpsRawBins") ? new Pedal(ecu.array("nlTpsRawBins"), ecu.array("nlTpsOutVals")) : LINEAR; }

    double map(double linear) { return in == null ? linear : Learner.interp(in, out, linear); }

    double linear(double mapped) { return in == null ? mapped : Learner.interp(out, in, mapped); }
}
