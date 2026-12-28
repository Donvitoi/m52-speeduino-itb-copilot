/**
 * @file m52_advanced.h
 * @brief M52B28 ITB Advanced Firmware Extensions v3 for Speeduino 202501.7
 * @target Pazi88 Speeduino v0.4.3 MS41 rev 1.3 (ATmega2560 6+3 Wasted COP & future STM32F407 6+6)
 *
 * Features (all fixed-point integer math, zero dynamic allocation, 22 bytes SRAM):
 *   1. Non-Linear TPS mapping (8-point curve, 0.5% TPS resolution)
 *   2. ITB Blended Load Mode (Fuel VE/AFR + separate Bit 6 switch for Ignition & VANOS)
 *   3. Charge Temp Blending (IAT/CLT airflow-weighted charge temperature estimation)
 *   4. Wall-Wetting / X-Tau Fuel Film Model (ethanol-ready port puddle dynamics + live corr % telemetry)
 *   5. EGO Closed-Loop Transport Delay + TPS ADC Plausibility Failsafe
 *   6. Catalyst-Safe Rev Limiter Extension (10 RPM Soft Limit fine offset -> 6650 RPM + 100-150 RPM Hard Cut Hysteresis)
 *
 * EEPROM Safety:
 *   All parameters reside in configPage15 bytes 106..199 (previously Unused15_106_255).
 *   Zero existing offsets are shifted. When EEPROM bytes are 0x00, all features stay OFF.
 */

#ifndef M52_ADVANCED_H
#define M52_ADVANCED_H

#include <stdint.h>
#include <stdbool.h>

// Bitmask flags stored in configPage15.m52AdvFlags (offset 106)
#define M52_FLAG_NL_TPS        (1U << 0)  // Bit 0: Enable Non-Linear TPS curve
#define M52_FLAG_ITB_LOAD      (1U << 1)  // Bit 1: Enable ITB Blended Load on Fuel (VE & AFR)
#define M52_FLAG_CHARGE_TEMP   (1U << 2)  // Bit 2: Enable IAT/CLT Charge Temp Blending
#define M52_FLAG_XTAU          (1U << 3)  // Bit 3: Enable Wall-Wetting (X-Tau) transient model
#define M52_FLAG_EGO_DELAY     (1U << 4)  // Bit 4: Enable EGO Transport Delay gating
#define M52_FLAG_TPS_FAILSAFE  (1U << 5)  // Bit 5: Enable TPS ADC Plausibility Failsafe
#define M52_FLAG_ITB_IGN_VVT   (1U << 6)  // Bit 6: Route ITB Blended Load to Ignition & VANOS too
#define M52_FLAG_REV_HYST      (1U << 7)  // Bit 7: Enable Fine Soft Limit + Hard Cut Hysteresis

// Runtime status bitmask (exposed for datalogging / diagnostics)
#define M52_STAT_ITB_AN_ZONE   (1U << 0)  // Currently in Alpha-N / Blend zone
#define M52_STAT_TPS_FAULT     (1U << 1)  // TPS sensor fault detected (failsafe active)
#define M52_STAT_XTAU_ACTIVE   (1U << 2)  // X-Tau film correction active
#define M52_STAT_EGO_WAITING   (1U << 3)  // EGO step held by transport delay
#define M52_STAT_ITB_IGN_ON    (1U << 4)  // ITB Load active on Ignition/VANOS
#define M52_STAT_REV_HARD_LATCH (1U << 5) // Hard Rev Cut currently latched inside hysteresis band
#define M52_STAT_EGO_HILOAD    (1U << 6)  // EGO inhibited at high load (state bit with 85/80 % hysteresis)
#define M52_STAT_BARO_FAULT    (1U << 7)  // External Baro sensor implausible (frozen on last valid kPa)

#define M52_TPS_SLEW_STEP      4U         // FW v3.1 linear TPS fault slew: 4 counts (2.0%) per read (~60%/s @ 30 Hz)

#define M52_TPS_LIMP_PCT2      6U         // 3.0 % limp TPS on latched fault in auto mode (> DFCO thr, << flood clear)
#define M52_ITB_MIN_BAND       2U         // min blend half-band (1.0 % TPS): no hard SD<->AN step
#define M52_CT_CLT_MAX_C       130        // CLT plausibility ceiling used by the charge-temp blend (deg C)
#define M52_CT_MAX_RISE_C      30         // max charge-temp rise above IAT (deg C) at load <= 70 %

// Catalyst interlock: "Spark Only" (fuel still injected, burns in the catalyst) is never executed by this fork.
#define M52_PROTECT_CUT_IGN    1U         // must equal PROTECT_CUT_IGN  (globals.h)
#define M52_PROTECT_CUT_FUEL   2U         // must equal PROTECT_CUT_FUEL (globals.h)
#define M52_EGO_HILOAD_ON_PCT  85U        // EGO open-loop (power enrichment) at load >= 85 %
#define M52_EGO_HILOAD_OFF_PCT 80U        // ...until load <= 80 %
static inline uint8_t m52CatalystSafeProtectType(uint8_t protectType) {
  return (protectType == M52_PROTECT_CUT_IGN) ? (uint8_t)M52_PROTECT_CUT_FUEL : protectType;
}

/**
 * Exact 94-byte parameter block placed at offset 106 inside struct config15.
 * Uses strictly 8-bit fields -> identical packing on 8-bit AVR and 32-bit ARM STM32.
 */
struct m52_adv_config_t {
  // Offset 106 (1 byte)
  uint8_t m52AdvFlags;

  // Offset 107..122 (16 bytes) - Non-Linear TPS (units: 0..200 => 0.0..100.0% TPS)
  uint8_t nlTpsRawBins[8];
  uint8_t nlTpsOutVals[8];

  // Offset 123..142 (20 bytes) - ITB Blended Load
  uint8_t itbRpmBins[6];       // RPM / 100 (e.g., 8 = 800 RPM)
  uint8_t itbSwitchTps[6];     // Switchpoint TPS in 0.5% steps (0..200)
  uint8_t itbSwitchLoad[6];    // VE table Load % at switchpoint (typical 50)
  uint8_t itbBaroSwitchPct;    // % of Baro at SD saturation (typical 90)
  uint8_t itbBlendBand;        // Smooth blend half-width in 0.5% TPS (typical 4 => +/-2.0% TPS)

  // Offset 143..160 (18 bytes) - Charge Temp Blending
  uint8_t ctRpmBins[6];        // RPM / 100
  uint8_t ctCltWeightLow[6];   // CLT weight % at low load (0..100)
  uint8_t ctCltWeightHigh[6];  // CLT weight % at high load (0..100)

  // Offset 161..182 (22 bytes) - X-Tau Wall-Wetting Model
  uint8_t xtauCltBins[4];      // CLT + 40 (-40..215 C)
  uint8_t xtauPuddleFrac[4];   // X: % of injected fuel sticking to port wall (0..80)
  uint8_t xtauEvapTime[4];     // Tau: evaporation time constant in 10ms units (1..255 => 10..2550 ms)
  uint8_t xtauRpmBins[4];      // RPM / 100
  uint8_t xtauRpmMult[4];      // Tau multiplier % by RPM (100 = 1.0x, <100 = faster evap at high RPM)
  uint8_t xtauMaxAddPct;       // Safety clamp: max enrichment % (e.g., 80 => up to +80%)
  uint8_t xtauMaxCutPct;       // Safety clamp: max enleanment % on decel (e.g., 35 => down to -35%)

  // Offset 183..194 (12 bytes) - EGO Transport Delay
  uint8_t egoDelayRpmBins[6];  // RPM / 100
  uint8_t egoDelayMs[6];       // Delay in 10ms units (e.g., 48 => 480 ms)

  // Offset 195..197 (3 bytes) - TPS ADC Plausibility Failsafe
  uint8_t tpsFailMinAdc;       // Valid lower raw 8-bit ADC bound (e.g., 20)
  uint8_t tpsFailMaxAdc;       // Valid upper raw 8-bit ADC bound (e.g., 250)
  uint8_t tpsFailFallbackPct;  // 0 = auto (ITB load from MAP; TPS channel -> M52_TPS_LIMP_PCT2); >0 = fixed TPS fallback (0.5% steps)

  // Offset 198..199 (2 bytes) - Catalyst-Safe Rev Limiter Fine Offset & Hysteresis
  uint8_t revSoftFine10Rpm;    // Fine offset added to SoftRevLim in 10 RPM units (5 => +50 RPM -> 6650 RPM)
  uint8_t revHardHyst10Rpm;    // Hard Rev Cut hysteresis in 10 RPM units (12 => 120 RPM; range 100..150 RPM)
};
// Total size = 94 bytes (offsets 106..199)
// Remaining free bytes in configPage15: 200..255 (56 bytes)

/**
 * Runtime state & live telemetry (22 bytes total SRAM on AVR)
 */
struct m52_adv_state_t {
  int32_t  xtauPuddle_us;      // Estimated fuel puddle mass in injector PW microseconds
  uint32_t xtauLastMs;         // Timestamp (ms) of last X-Tau update
  uint32_t egoLastStepMs;      // Timestamp (ms) of last permitted EGO PID step
  int16_t  chargeTempC;        // Telemetry: Blended charge temperature in deg C
  uint8_t  nlTpsPct2;          // Telemetry: Mapped non-linear TPS (0..200 = 0.0..100.0%)
  uint8_t  itbLoad;            // Telemetry: Computed ITB blended load (0..100)
  int8_t   xtauLastCorrPct;    // Telemetry: Last X-Tau delta % (-100..+127%)
  uint8_t  statusFlags;        // Telemetry & functional state: M52_STAT_* bitmask (bits 1, 6 are functional state)
  uint8_t  tpsFaultCounter;    // Consecutive out-of-range ADC reads for debounce
  uint8_t  revHardLatched;     // 1 while Hard Rev Cut is latched inside hysteresis band
  int16_t  xtauRemNum;         // X-Tau integrator remainder (us*ms, |rem| < cycleMs <= 300)
};

extern struct m52_adv_state_t m52State;

void m52AdvInit(void);
uint8_t m52InterpU8(uint8_t x, const uint8_t *xBins, const uint8_t *yVals, uint8_t len);
uint8_t m52ProcessTPS(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8, uint8_t linearTpsPct2);
// FW v3.1 global-linear TPS helper: updates m52State.nlTpsPct2 (mapped NL-TPS for ITB load)
// and returns fault-protected LINEAR TPS (0..200) for currentStatus.TPS and all 9+1 global thresholds.
uint8_t m52ProcessTPSLinear(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8,
                            uint8_t linearTpsPct2, uint8_t prevLinearTpsPct2);
// true when the raw 8-bit TPS ADC may enter the filter: cfg invalid/erased, failsafe off,
// window invalid (max <= min) or min <= raw <= max (inclusive). Pure, no state.
bool m52TpsRawPlausible(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8);
uint8_t m52CalcITBLoad(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa,
                       uint16_t rpm, uint8_t tpsPct2);
bool m52UseItbForFuel(const struct m52_adv_config_t *cfg);
bool m52UseItbForIgnAndVvt(const struct m52_adv_config_t *cfg);
bool m52RevHystEnabled(const struct m52_adv_config_t *cfg);
int16_t m52CalcChargeTemp(const struct m52_adv_config_t *cfg, int16_t iatC, int16_t cltC,
                          uint16_t rpm, uint8_t loadPct);
// Load proxy (0..100 %) for the charge-temp blend: ITB load when ITB fuel is active, else MAP/baro.
uint8_t m52ChargeTempLoadPct(bool itbFuelActive, int16_t fuelLoad, uint16_t mapKpa, uint8_t baroKpa);
uint16_t m52ApplyXTau(const struct m52_adv_config_t *cfg, uint16_t basePw_us,
                      int16_t cltC, uint16_t rpm, uint32_t nowMs);
// X-Tau hook for PW(): feeds the wall-film model with the fuel ACTUALLY delivered this loop.
//  baseIntermediate_us : PW() 'intermediate' before injOpen/AE (us, uint32)
//  allFuelChannelsOff  : true when every active injector output is masked (hard fuel cut,
//                        engine protect, launch/flat-shift full cut) -- fuelChannelsOn of last loop
// Returns the wall-corrected base PW in us (WITHOUT injOpen), clamped to 65000.
//  - base == 0 (DFCO / full fuel cut)   -> film dries, returns 0 (caller must NOT add injOpen)
//  - allFuelChannelsOff && base > 0     -> film dries, returns base UNCORRECTED (injection is
//                                          blocked by fuelChannelsOn; upstream PW semantics kept)
//  - otherwise                          -> m52ApplyXTau(base)
uint16_t m52XTauFuelHook(const struct m52_adv_config_t *cfg, uint32_t baseIntermediate_us,
                         bool allFuelChannelsOff, int16_t cltC, uint16_t rpm, uint32_t nowMs);
bool m52EgoStepAllowed(const struct m52_adv_config_t *cfg, uint16_t rpm, uint32_t nowMs);
// E2: while closed loop is blocked (DFCO, conditions not met, high load) restart the transport-delay timer,
// so the first EGO step after re-entry waits one full delay.
// Returns true when the delay module is active (holdoff applied), false in bypass.
bool m52EgoHoldoff(const struct m52_adv_config_t *cfg, uint32_t nowMs);
// E1: true while EGO must stay open loop at high load (85 % on / 80 % off). Module off -> always false.
bool m52EgoHighLoadInhibit(const struct m52_adv_config_t *cfg, uint8_t loadPct);
// FW v3.1: true when analog O2 ADC is inside plausible range (4..1019) or EGO delay module is disabled/bypassed.
bool m52EgoO2RailOk(const struct m52_adv_config_t *cfg, uint16_t o2Adc);

// Module 6: Catalyst-Safe Rev Limiter Fine Soft Limit & Hard Cut Hysteresis
// baseSoftLimRpm: SoftRevLim * 100 (e.g., 6600) -> returns 6650 when revSoftFine10Rpm == 5
uint16_t m52GetEffectiveSoftRevLim(const struct m52_adv_config_t *cfg, uint16_t baseSoftLimRpm);
// Evaluates Hard Cut latch with hysteresis (e.g., trips >= 6800 RPM, releases < 6680 RPM when hyst=120)
bool m52EvalHardRevCut(const struct m52_adv_config_t *cfg, uint16_t rpm, uint16_t hardLimRpm);

#endif // M52_ADVANCED_H
