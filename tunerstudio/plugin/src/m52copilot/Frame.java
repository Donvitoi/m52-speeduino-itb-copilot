package m52copilot;

/** One realtime record. Same fields whether it came from TunerStudio, an MLG/CSV file or the simulator. */
final class Frame implements Cloneable {
    static final int FLAG_TPS_FAULT = 1 << 1;
    static final int FLAG_XTAU_ACTIVE = 1 << 2;
    static final int FLAG_REV_HARD_LATCH = 1 << 5;
    static final int FLAG_BARO_FAULT = 1 << 7;
    static final int FLAG2_WBO_FAULT = 1 << 0;
    static final int FLAG2_CAM_FAULT = 1 << 1;

    double t, rpm, map, baro, tps, load, afr, target, ego = 100, ve1, pw, ae = 100, wue = 100, clt, iat, volt = 14, duty, advance;
    double vvt, secl, syncLoss, engine, flags, flags2;
    boolean dfco, sync = true, hard, burnPending, burnPendingKnown;

    /** Order matters only for {@link #set}; names on the left are INI output channels, on the right MLG/CSV columns. */
    static final String[][] CHANNELS = {
        {"rpm", "RPM"}, {"map", "MAP"}, {"baro", "Baro Pressure"}, {"tps", "TPS"}, {"fuelLoad", "FuelLoad"}, {"afr", "AFR"},
        {"afrTarget", "AFR Target"}, {"egoCorrection", "Gego"}, {"VE1", "VE1"}, {"pulseWidth", "PW"}, {"accelEnrich", "Accel Enrich"},
        {"warmupEnrich", "Gwarm"}, {"coolant", "CLT"}, {"iat", "IAT"}, {"batteryVoltage", "Battery V"}, {"dutyCycle", "Duty Cycle"},
        {"advance", "Advance _Current"}, {"vvt1Duty", "VVT1 Duty"}, {"secl", "SecL"}, {"syncLossCounter", "Sync Loss #"},
        {"engine", "Engine"}, {"m52StatusFlags", "M52 Status Flags"}, {"DFCOOn", "DFCO"}, {"sync", "Sync status"}, {"hardLimitOn", "Hard Limiter"},
        {"m52StatusFlags2", "M52 Status Flags 2"}, {"burnPending", "burnPending"},
    };

    void set(int channel, double v) {
        switch (channel) {
            case 0: rpm = v; break;
            case 1: map = v; break;
            case 2: baro = v; break;
            case 3: tps = v; break;
            case 4: load = v; break;
            case 5: afr = v; break;
            case 6: target = v; break;
            case 7: ego = v; break;
            case 8: ve1 = v; break;
            case 9: pw = v; break;
            case 10: ae = v; break;
            case 11: wue = v; break;
            case 12: clt = v; break;
            case 13: iat = v; break;
            case 14: volt = v; break;
            case 15: duty = v; break;
            case 16: advance = v; break;
            case 17: vvt = v; break;
            case 18: secl = v; break;
            case 19: syncLoss = v; break;
            case 20: engine = v; break;
            case 21: flags = v; break;
            case 22: dfco = v != 0; break;
            case 23: sync = v != 0; break;
            case 24: hard = v != 0; break;
            case 25: flags2 = v; break;
            case 26: burnPending = v != 0; burnPendingKnown = true; break;
            default: throw new IllegalArgumentException("canal " + channel);
        }
    }

    boolean finiteCore() {
        return Double.isFinite(t) && Double.isFinite(rpm) && Double.isFinite(map) && Double.isFinite(baro)
                && Double.isFinite(tps) && Double.isFinite(load) && Double.isFinite(afr) && Double.isFinite(target)
                && Double.isFinite(ego) && Double.isFinite(ve1) && Double.isFinite(pw) && Double.isFinite(ae)
                && Double.isFinite(wue) && Double.isFinite(clt) && Double.isFinite(volt) && Double.isFinite(duty);
    }

    boolean running() { return Double.isFinite(rpm) && rpm >= 450; }

    /** Closed throttle above idle: the engine is being driven by the car, the mixture says nothing about VE. */
    boolean overrun() { return tps < 1 && rpm > 1350; }

    /** After-start enrichment still running (engine status bit 2): extra fuel the VE table knows nothing about. */
    boolean ase() { return ((int) engine & 4) != 0; }

    boolean tpsFault() { return ((int) flags & FLAG_TPS_FAULT) != 0; }

    boolean baroFault() { return ((int) flags & FLAG_BARO_FAULT) != 0; }

    boolean wboFault() { return ((int) flags2 & FLAG2_WBO_FAULT) != 0; }

    boolean camFault() { return ((int) flags2 & FLAG2_CAM_FAULT) != 0; }

    boolean anySensorFault() { return tpsFault() || baroFault() || wboFault(); }

    double pressureRatio() { return Double.isFinite(map) && Double.isFinite(baro) && baro > 50 ? map / baro : 0; }

    Frame copy() {
        try {
            return (Frame) clone();
        } catch (CloneNotSupportedException e) {
            throw new AssertionError(e);
        }
    }
}
