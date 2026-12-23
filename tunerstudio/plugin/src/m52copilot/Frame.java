package m52copilot;

/** One realtime record. Same fields whether it came from TunerStudio, an MLG file or the simulator. */
final class Frame implements Cloneable {
    double t, rpm, map, baro, tps, load, afr, target, ego = 100, ve1, pw, ae = 100, wue = 100, clt, iat, volt = 14, duty, advance;
    double vvt, secl, syncLoss, engine, flags;
    boolean dfco, sync = true, hard;

    /** Order matters only for {@link #set}; names on the left are INI output channels, on the right MLG columns. */
    static final String[][] CHANNELS = {
        {"rpm", "RPM"}, {"map", "MAP"}, {"baro", "Baro Pressure"}, {"tps", "TPS"}, {"fuelLoad", "FuelLoad"}, {"afr", "AFR"},
        {"afrTarget", "AFR Target"}, {"egoCorrection", "Gego"}, {"VE1", "VE1"}, {"pulseWidth", "PW"}, {"accelEnrich", "Accel Enrich"},
        {"warmupEnrich", "Gwarm"}, {"coolant", "CLT"}, {"iat", "IAT"}, {"batteryVoltage", "Battery V"}, {"dutyCycle", "Duty Cycle"},
        {"advance", "Advance _Current"}, {"vvt1Duty", "VVT1 Duty"}, {"secl", "SecL"}, {"syncLossCounter", "Sync Loss #"},
        {"engine", "Engine"}, {"m52StatusFlags", "M52 Status Flags"}, {"DFCOOn", "DFCO"}, {"sync", "Sync status"}, {"hardLimitOn", "Hard Limiter"},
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
            default: throw new IllegalArgumentException("canal " + channel);
        }
    }

    boolean running() { return rpm >= 450; }

    /** Closed throttle above idle: the engine is being driven by the car, the mixture says nothing about VE. */
    boolean overrun() { return tps < 1 && rpm > 1350; }

    /** After-start enrichment still running (engine status bit 2): extra fuel the VE table knows nothing about. */
    boolean ase() { return ((int) engine & 4) != 0; }

    double pressureRatio() { return baro > 50 ? map / baro : 0; }

    Frame copy() {
        try {
            return (Frame) clone();
        } catch (CloneNotSupportedException e) {
            throw new AssertionError(e);
        }
    }
}
