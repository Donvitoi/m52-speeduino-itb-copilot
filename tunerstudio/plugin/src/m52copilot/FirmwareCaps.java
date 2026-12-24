package m52copilot;

/**
 * Firmware capability contract negotiated from the controller version string or tune comment.
 *
 * <p>Fail-closed: unknown firmware disables linear-TPS Stage B assembly and X-Tau while keeping Stage A
 * (pure MAP / Speed Density) explicitly supported on the owner's current ATmega2560 Rev 1.3 running FW v3.0.
 */
final class FirmwareCaps {
    static final String TOKEN_V3_0_AVR = "M52v3.0-AVR";
    static final String TOKEN_V3_1_AVR = "M52v3.1-LTPS-AVR";
    static final String TOKEN_V3_1_STM32 = "M52v3.1-LTPS-STM32-XTAU";

    static final FirmwareCaps V3_0_AVR = new FirmwareCaps(TOKEN_V3_0_AVR, false, false, false, true);
    static final FirmwareCaps V3_1_AVR = new FirmwareCaps(TOKEN_V3_1_AVR, true, false, false, true);
    static final FirmwareCaps V3_1_STM32 = new FirmwareCaps(TOKEN_V3_1_STM32, true, true, true, true);
    static final FirmwareCaps UNKNOWN = new FirmwareCaps("UNKNOWN", false, false, false, false);

    final String token;
    final boolean linearTps;
    final boolean xtauSupported;
    final boolean canWideband;
    final boolean known;

    private FirmwareCaps(String token, boolean linearTps, boolean xtauSupported, boolean canWideband, boolean known) {
        this.token = token;
        this.linearTps = linearTps;
        this.xtauSupported = xtauSupported;
        this.canWideband = canWideband;
        this.known = known;
    }

    boolean linearTps() { return linearTps; }

    boolean xtauSupported() { return xtauSupported; }

    boolean canWideband() { return canWideband; }

    boolean known() { return known; }

    /** Rail threshold (lambda) above which the wideband is treated as right-censored. */
    double railLambda() { return canWideband ? Learner.RAIL_CAN : Learner.RAIL_ODG; }

    static FirmwareCaps parse(String raw) {
        if (raw == null) return UNKNOWN;
        String s = raw.trim();
        if (s.isEmpty()) return UNKNOWN;
        if (s.contains(TOKEN_V3_1_STM32)) return V3_1_STM32;
        if (s.contains(TOKEN_V3_1_AVR)) return V3_1_AVR;
        if (s.contains(TOKEN_V3_0_AVR) || s.contains("2025.01.7") || s.contains("M52v3")) return V3_0_AVR;
        return UNKNOWN;
    }

    @Override public String toString() { return token; }
}
