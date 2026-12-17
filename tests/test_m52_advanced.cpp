#include <iostream>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include "../firmware/m52_advanced.h"

// UBSan only *reports* by default and the process still exits 0, so a signed overflow would not
// fail Gate 3. Make every UBSan finding fatal for this binary (spec xtau_dfco_hook I11).
extern "C" const char *__ubsan_default_options(void);
extern "C" const char *__ubsan_default_options(void) { return "halt_on_error=1:print_stacktrace=0"; }

// NDEBUG-proof check used by the xtau_dfco_hook suite (plain assert() is kept for the v3 tests).
#define M52_REQUIRE(cond)                                                                    \
  do {                                                                                       \
    if (!(cond)) {                                                                           \
      std::fprintf(stderr, "[FAIL] %s:%d: M52_REQUIRE(%s)\n", __FILE__, __LINE__, #cond);    \
      std::abort();                                                                          \
    }                                                                                        \
  } while (0)

static struct m52_adv_config_t makeDefaultM52Cfg() {
  struct m52_adv_config_t c = {};
  c.m52AdvFlags = M52_FLAG_NL_TPS | M52_FLAG_ITB_LOAD | M52_FLAG_CHARGE_TEMP |
                  M52_FLAG_XTAU | M52_FLAG_EGO_DELAY | M52_FLAG_TPS_FAILSAFE |
                  M52_FLAG_ITB_IGN_VVT | M52_FLAG_REV_HYST;

  uint8_t rawB[8] = {  0,  4, 10, 20, 40,  80, 140, 200 };
  uint8_t outV[8] = {  0, 16, 36, 60, 96, 140, 176, 200 };
  for (int i = 0; i < 8; i++) { c.nlTpsRawBins[i] = rawB[i]; c.nlTpsOutVals[i] = outV[i]; }

  uint8_t rpmB[6] = {  8, 15, 25, 40, 55, 70 };
  uint8_t swT[6]  = {  8, 12, 18, 28, 40, 54 };
  uint8_t swL[6]  = { 50, 50, 50, 50, 50, 50 };
  for (int i = 0; i < 6; i++) {
    c.itbRpmBins[i]    = rpmB[i];
    c.itbSwitchTps[i]  = swT[i];
    c.itbSwitchLoad[i] = swL[i];
  }
  c.itbBaroSwitchPct = 90;
  c.itbBlendBand     = 4;

  uint8_t ctRpm[6] = {  8, 14, 22, 32, 45, 65 };
  uint8_t ctLo[6]  = { 40, 32, 24, 15,  8,  4 };
  uint8_t ctHi[6]  = { 15, 10,  6,  3,  2,  0 };
  for (int i = 0; i < 6; i++) {
    c.ctRpmBins[i]       = ctRpm[i];
    c.ctCltWeightLow[i]  = ctLo[i];
    c.ctCltWeightHigh[i] = ctHi[i];
  }

  uint8_t xClt[4]  = { 60, 85, 110, 130 };
  uint8_t xFrac[4] = { 48, 36,  26,  20 };
  uint8_t xTau[4]  = { 65, 42,  26,  18 };
  uint8_t xRpm[4]  = {  8, 20,  40,  65 };
  uint8_t xMult[4] = {120, 100, 75,  55 };
  for (int i = 0; i < 4; i++) {
    c.xtauCltBins[i]    = xClt[i];
    c.xtauPuddleFrac[i] = xFrac[i];
    c.xtauEvapTime[i]   = xTau[i];
    c.xtauRpmBins[i]    = xRpm[i];
    c.xtauRpmMult[i]    = xMult[i];
  }
  c.xtauMaxAddPct = 80;
  c.xtauMaxCutPct = 35;

  uint8_t eRpm[6] = {  8, 15, 25, 35, 50, 65 };
  uint8_t eMs[6]  = { 48, 32, 22, 16, 12, 10 };
  for (int i = 0; i < 6; i++) { c.egoDelayRpmBins[i] = eRpm[i]; c.egoDelayMs[i] = eMs[i]; }

  c.tpsFailMinAdc      = 20;
  c.tpsFailMaxAdc      = 250;
  c.tpsFailFallbackPct = 0;

  // Catalyst-Safe Rev Limiter: 6600 + 50 = 6650 RPM Soft | 6800 RPM Hard w/ 120 RPM Hysteresis
  c.revSoftFine10Rpm   = 5;   // +50 RPM
  c.revHardHyst10Rpm   = 12;  // 120 RPM hysteresis (releases at <= 6680 RPM)
  return c;
}

// =============================================================================================
// xtau_dfco_hook suite -- docs/specs/xtau_dfco_hook.md, verification plan section 9 (T1..T13)
// =============================================================================================

static const int16_t  kHotClt  = 80;    // deg C -> X = 23 %, tau10ms = 22 with makeDefaultM52Cfg()
static const uint16_t kMidRpm  = 2500;  // cycleMs = 48
static const int32_t  kPuddleMax = 6000000L;

static bool xtauActiveFlag() { return (m52State.statusFlags & M52_STAT_XTAU_ACTIVE) != 0U; }

static bool xtauStateEqual(const struct m52_adv_state_t &a, const struct m52_adv_state_t &b) {
  return (a.xtauPuddle_us == b.xtauPuddle_us) && (a.xtauLastMs == b.xtauLastMs) &&
         (a.xtauRemNum == b.xtauRemNum) &&
         (a.xtauLastCorrPct == b.xtauLastCorrPct) &&
         ((a.statusFlags & M52_STAT_XTAU_ACTIVE) == (b.statusFlags & M52_STAT_XTAU_ACTIVE));
}

// The hook may only touch the X-Tau fields + the XTAU_ACTIVE bit (never rev latch / TPS / EGO state).
static bool nonXTauStateEqual(const struct m52_adv_state_t &a, const struct m52_adv_state_t &b) {
  const uint8_t otherBits = (uint8_t)(~M52_STAT_XTAU_ACTIVE);
  return (a.egoLastStepMs == b.egoLastStepMs) && (a.chargeTempC == b.chargeTempC) &&
         (a.nlTpsPct2 == b.nlTpsPct2) && (a.itbLoad == b.itbLoad) &&
         (a.tpsFaultCounter == b.tpsFaultCounter) && (a.revHardLatched == b.revHardLatched) &&
         ((a.statusFlags & otherBits) == (b.statusFlags & otherBits));
}

static bool xtauStateIsReset() {
  return (m52State.xtauPuddle_us == 0) && (m52State.xtauLastMs == 0U) && (m52State.xtauRemNum == 0) &&
         (m52State.xtauLastCorrPct == 0) && !xtauActiveFlag();
}

static uint32_t clamp65000(uint32_t base_us) { return (base_us > 65000UL) ? 65000UL : base_us; }

// Regression oracle: PW() behaviour BEFORE the fix (hook inside `if (intermediate != 0)` and blind
// to fuelChannelsOn) -> model frozen in DFCO, phantom deposit during a masked hard cut.
static uint16_t legacyXTauCall(const struct m52_adv_config_t *cfg, uint32_t base_us,
                               int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  if (base_us == 0U) { return 0U; }
  return m52ApplyXTau(cfg, (uint16_t)clamp65000(base_us), cltC, rpm, nowMs);
}

static uint8_t xtauXPctAt(const struct m52_adv_config_t &cfg, int16_t cltC) {
  int16_t off = (int16_t)(cltC + 40);
  if (off < 0) { off = 0; }
  if (off > 255) { off = 255; }
  return m52InterpU8((uint8_t)off, cfg.xtauCltBins, cfg.xtauPuddleFrac, 4U);
}

static uint32_t xtauUpperLim(const struct m52_adv_config_t &cfg, uint32_t base_us) {
  const uint32_t maxAdd = (cfg.xtauMaxAddPct > 0U) ? cfg.xtauMaxAddPct : 60U;
  const uint32_t lim = (clamp65000(base_us) * (100U + maxAdd)) / 100U;
  return (lim > 65000UL) ? 65000UL : lim;
}

static uint32_t xtauLowerLim(const struct m52_adv_config_t &cfg, uint32_t base_us) {
  uint32_t maxCut = (cfg.xtauMaxCutPct > 0U) ? cfg.xtauMaxCutPct : 30U;
  if (maxCut > 95U) { maxCut = 95U; }
  return (clamp65000(base_us) * (100U - maxCut)) / 100U;
}

// First fuelled injection on a completely dry wall (P == 0, model already running).
static uint32_t expectedDryWallPw(const struct m52_adv_config_t &cfg, uint32_t base_us, int16_t cltC) {
  const uint32_t x = xtauXPctAt(cfg, cltC);
  uint32_t req = (base_us * 100U) / (100U - x);
  const uint32_t up = xtauUpperLim(cfg, base_us);
  if (req > up) { req = up; }
  return req;
}

// Flat X-Tau tables -> X and tau independent of CLT/RPM, so the dry decay has an exact reference.
static struct m52_adv_config_t makeFlatXTauCfg(uint8_t xPct, uint8_t tau10ms, uint8_t rpmMult) {
  struct m52_adv_config_t c = makeDefaultM52Cfg();
  for (int i = 0; i < 4; i++) {
    c.xtauPuddleFrac[i] = xPct;
    c.xtauEvapTime[i]   = tau10ms;
    c.xtauRpmMult[i]    = rpmMult;
  }
  return c;
}

static uint32_t flatTauMs(uint8_t tau10ms, uint8_t rpmMult) {
  const uint32_t mult = (rpmMult < 20U) ? 20U : rpmMult;
  uint32_t tau = ((uint32_t)tau10ms * 10U * mult) / 100U;
  if (tau < 30U) { tau = 30U; }
  return tau;
}

// 64-bit reference of the dry decay step (spec 4.1): P' = max(0, P - max(1, floor(P*dt/tau))).
static int32_t refDryStep(int32_t puddle, uint32_t dtMs, uint32_t tauMs) {
  if (puddle <= 0) { return puddle; }
  if (puddle > kPuddleMax) { puddle = kPuddleMax; }
  uint64_t evap = ((uint64_t)puddle * (uint64_t)dtMs) / (uint64_t)tauMs;
  if (evap < 1U) { evap = 1U; }
  return (evap >= (uint64_t)puddle) ? 0 : (int32_t)((uint64_t)puddle - evap);
}

// --- T1 / T2 / T4 / T9: steady -> full DFCO dries the film -> tip-in re-wets it ------------------
static void testHookDfcoDryOutAndTipIn() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t base = 3000U;
  const uint32_t cycleMs = 120000UL / kMidRpm;
  static const uint32_t loopDtMs[3] = { 1U, 2U, 20U };

  for (int k = 0; k < 3; k++) {
    const uint32_t dt = loopDtMs[k];
    m52AdvInit();
    uint32_t t = 1000U;
    uint16_t out = 0U;

    // T1a: 2 s of steady state
    for (uint32_t i = 0; i < (2000U / dt); i++) {
      t += dt;
      out = m52XTauFuelHook(&cfg, base, false, kHotClt, kMidRpm, t);
      M52_REQUIRE(out >= xtauLowerLim(cfg, base) && out <= xtauUpperLim(cfg, base));
    }
    M52_REQUIRE(xtauActiveFlag());
    M52_REQUIRE(m52State.xtauLastCorrPct == 0);
    M52_REQUIRE(out >= base - 2U && out <= base + 2U);
    const int32_t wetPuddle = m52State.xtauPuddle_us;
    M52_REQUIRE(wetPuddle > 0);

    // T1b / T2: full DFCO (intermediate == 0) for 2 s -> output strictly 0, film dries to 0
    int32_t prevPuddle = wetPuddle;
    for (uint32_t i = 0; i < (2000U / dt); i++) {
      t += dt;
      out = m52XTauFuelHook(&cfg, 0U, false, kHotClt, kMidRpm, t);
      M52_REQUIRE(out == 0U);
      M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= prevPuddle);
      if (prevPuddle > 0) { M52_REQUIRE(m52State.xtauPuddle_us < prevPuddle); }
      M52_REQUIRE(m52State.xtauLastCorrPct == 0);
      M52_REQUIRE(!xtauActiveFlag());
      M52_REQUIRE(m52State.xtauLastMs == t);
      prevPuddle = m52State.xtauPuddle_us;

      // T9: loop faster than 1 kHz (dt == 0) -> still 0, state untouched (no double decay)
      const struct m52_adv_state_t before = m52State;
      M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, false, kHotClt, kMidRpm, t) == 0U);
      M52_REQUIRE(m52ApplyXTau(&cfg, 0U, kHotClt, kMidRpm, t) == 0U);
      M52_REQUIRE(xtauStateEqual(before, m52State));
    }
    M52_REQUIRE(m52State.xtauPuddle_us == 0);

    // T4: tip-in on the dry wall -> exact re-wetting enrichment, inside the clamp, decaying
    t += dt;
    out = m52XTauFuelHook(&cfg, base, false, kHotClt, kMidRpm, t);
    M52_REQUIRE(out == expectedDryWallPw(cfg, base, kHotClt));
    M52_REQUIRE(out > base);
    M52_REQUIRE(xtauActiveFlag());
    M52_REQUIRE(m52State.xtauLastCorrPct > 0 && m52State.xtauLastCorrPct <= (int8_t)cfg.xtauMaxAddPct);
    uint16_t prevOut = out;
    for (uint32_t i = 0; i < (3000U / dt); i++) {
      t += dt;
      out = m52XTauFuelHook(&cfg, base, false, kHotClt, kMidRpm, t);
      M52_REQUIRE(out >= base);                       // never lean while the wall re-wets
      M52_REQUIRE(out <= prevOut);                    // enrichment decays monotonically
      M52_REQUIRE(m52State.xtauLastCorrPct >= 0 && m52State.xtauLastCorrPct <= (int8_t)cfg.xtauMaxAddPct);
      M52_REQUIRE(m52State.xtauPuddle_us > 0 && m52State.xtauPuddle_us <= wetPuddle);
      prevOut = out;
    }
    // Converged back to base: since w02 (integrator with remainder) there is no dead-band left,
    // only the <= 3 us truncation of evap / reqInj / deposit, for every loop period.
    M52_REQUIRE((uint32_t)(out - base) <= 3U);
    M52_REQUIRE(cycleMs == 48U);
  }
  std::cout << "[PASS] xtau_dfco_hook T1/T2/T4/T9: DFCO returns 0, dries film to 0, tip-in re-wets within clamp.\n";
}

// --- T5: regression of bug B1 against the pre-fix call pattern -----------------------------------
struct M52ResumeResult {
  uint16_t out;
  int8_t   corrPct;
  int32_t  puddleAtResume;
};

static M52ResumeResult runDfcoThenResume(const struct m52_adv_config_t &cfg, bool fixedHook,
                                         uint32_t preBase, uint32_t dfcoMs, uint32_t resumeBase) {
  const uint16_t rpm = 3000U;
  m52AdvInit();
  uint32_t t = 1000U;
  for (uint32_t i = 0; i < 2000U; i++) {
    t++;
    if (fixedHook) { (void)m52XTauFuelHook(&cfg, preBase, false, kHotClt, rpm, t); }
    else           { (void)legacyXTauCall(&cfg, preBase, kHotClt, rpm, t); }
  }
  for (uint32_t i = 0; i < dfcoMs; i++) {
    t++;
    const uint16_t cutOut = fixedHook ? m52XTauFuelHook(&cfg, 0U, false, kHotClt, rpm, t)
                                      : legacyXTauCall(&cfg, 0U, kHotClt, rpm, t);
    M52_REQUIRE(cutOut == 0U);
  }
  M52ResumeResult r;
  r.puddleAtResume = m52State.xtauPuddle_us;
  t++;
  r.out = fixedHook ? m52XTauFuelHook(&cfg, resumeBase, false, kHotClt, rpm, t)
                    : legacyXTauCall(&cfg, resumeBase, kHotClt, rpm, t);
  r.corrPct = m52State.xtauLastCorrPct;
  return r;
}

static void testHookB1Regression() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();

  // Short DFCO (300 ms < 500 ms), resume on a lighter load: pre-fix leans out on a stale wet film.
  const M52ResumeResult oldShort = runDfcoThenResume(cfg, false, 6000U, 300U, 2500U);
  const M52ResumeResult newShort = runDfcoThenResume(cfg, true,  6000U, 300U, 2500U);
  M52_REQUIRE(oldShort.corrPct < 0 && oldShort.out < 2500U);            // documents B1 (lean spike)
  M52_REQUIRE(newShort.corrPct >= 0 && newShort.out >= 2500U);          // fixed
  M52_REQUIRE(newShort.out <= xtauUpperLim(cfg, 2500U));
  M52_REQUIRE(newShort.puddleAtResume > 0 && newShort.puddleAtResume < oldShort.puddleAtResume);

  // Same load before/after the 300 ms DFCO (spec T5 literal).
  const M52ResumeResult newSame = runDfcoThenResume(cfg, true, 3000U, 300U, 3000U);
  M52_REQUIRE(newSame.corrPct >= 0 && newSame.out >= 3000U && newSame.out <= xtauUpperLim(cfg, 3000U));

  // Long DFCO (700 ms > 500 ms): pre-fix re-initialises a steady film -> no re-wetting enrichment.
  const M52ResumeResult oldLong = runDfcoThenResume(cfg, false, 6000U, 700U, 2500U);
  const M52ResumeResult newLong = runDfcoThenResume(cfg, true,  6000U, 700U, 2500U);
  M52_REQUIRE(oldLong.corrPct == 0);                                    // documents B1 (no tip-in fuel)
  M52_REQUIRE(newLong.corrPct >= 10 && newLong.corrPct <= (int8_t)cfg.xtauMaxAddPct);
  M52_REQUIRE(newLong.out > oldLong.out && newLong.out <= xtauUpperLim(cfg, 2500U));
  M52_REQUIRE(newLong.puddleAtResume < newShort.puddleAtResume);

  std::cout << "[PASS] xtau_dfco_hook T5 (B1): post-DFCO corr old=" << (int)oldShort.corrPct << "%/"
            << (int)oldLong.corrPct << "% -> new=+" << (int)newShort.corrPct << "%/+"
            << (int)newLong.corrPct << "% (300 ms / 700 ms DFCO).\n";
}

// --- T3: masked hard cut (fuelChannelsOn == 0, PW != 0) ------------------------------------------
static void testHookMaskedCutDriesLikeDfco() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t base = 5000U;
  m52AdvInit();
  uint32_t t = 1000U;
  for (uint32_t i = 0; i < 2000U; i++) { t++; (void)m52XTauFuelHook(&cfg, base, false, kHotClt, kMidRpm, t); }
  const struct m52_adv_state_t wet = m52State;
  M52_REQUIRE(wet.xtauPuddle_us > 0);

  // Masked cut: PW keeps upstream semantics (base, UNCORRECTED), film dries, telemetry reports 0.
  int32_t prevPuddle = wet.xtauPuddle_us;
  uint32_t tm = t;
  for (uint32_t i = 0; i < 300U; i++) {
    tm++;
    M52_REQUIRE(m52XTauFuelHook(&cfg, base, true, kHotClt, kMidRpm, tm) == base);
    M52_REQUIRE(m52State.xtauPuddle_us < prevPuddle);
    M52_REQUIRE(m52State.xtauLastCorrPct == 0);
    M52_REQUIRE(!xtauActiveFlag());
    prevPuddle = m52State.xtauPuddle_us;
    // dt == 0 re-entry: still base, state untouched
    const struct m52_adv_state_t before = m52State;
    M52_REQUIRE(m52XTauFuelHook(&cfg, base, true, kHotClt, kMidRpm, tm) == base);
    M52_REQUIRE(xtauStateEqual(before, m52State));
  }
  const struct m52_adv_state_t afterMasked = m52State;

  // The same interval as a real DFCO (base == 0) must leave the film in the identical state.
  m52State = wet;
  uint32_t td = t;
  for (uint32_t i = 0; i < 300U; i++) { td++; M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, false, kHotClt, kMidRpm, td) == 0U); }
  M52_REQUIRE(xtauStateEqual(afterMasked, m52State));

  // base == 0 AND mask off at the same time -> strictly 0.
  M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, true, kHotClt, kMidRpm, td + 1U) == 0U);
  std::cout << "[PASS] xtau_dfco_hook T3: masked fuel cut returns base uncorrected and dries exactly like DFCO.\n";
}

// --- T11: Hard Rev Cut `Fuel Only` 6800 -> release 6680 (hyst 120) -------------------------------
struct M52RevCutResult {
  uint16_t cutRpm;
  uint16_t releaseRpm;
  uint32_t cutLoops;
  int32_t  puddleBeforeCut;
  int32_t  puddleAtRelease;
  uint16_t firstFuelledOut;
  int8_t   firstFuelledCorr;
};

static M52RevCutResult runRevCutSequence(const struct m52_adv_config_t &cfg, bool fixedHook, uint32_t base) {
  const int16_t clt = 90;
  M52RevCutResult r;
  m52AdvInit();
  uint32_t t = 1000U;
  uint16_t rpm = 6700U;
  bool fuelOff = false;   // fuelChannelsOn == 0 as decided by the PREVIOUS loop (PW() runs before the limiter)

  for (uint32_t i = 0; i < 1500U; i++) {
    t++;
    if (fixedHook) { (void)m52XTauFuelHook(&cfg, base, fuelOff, clt, rpm, t); }
    else           { (void)legacyXTauCall(&cfg, base, clt, rpm, t); }
    fuelOff = m52EvalHardRevCut(&cfg, rpm, 6800U);
    M52_REQUIRE(!fuelOff);
  }
  r.puddleBeforeCut = m52State.xtauPuddle_us;

  while (!fuelOff) {           // accelerate into the limiter
    t++;
    rpm = (uint16_t)(rpm + 10U);
    M52_REQUIRE(rpm <= 6800U);
    if (fixedHook) { (void)m52XTauFuelHook(&cfg, base, fuelOff, clt, rpm, t); }
    else           { (void)legacyXTauCall(&cfg, base, clt, rpm, t); }
    fuelOff = m52EvalHardRevCut(&cfg, rpm, 6800U);
  }
  r.cutRpm = rpm;

  r.cutLoops = 0U;
  int32_t prevPuddle = m52State.xtauPuddle_us;
  while (fuelOff) {            // fuel masked: RPM coasts 6800 -> 6680 in 200 ms
    t++;
    r.cutLoops++;
    M52_REQUIRE(r.cutLoops <= 200U);
    rpm = (uint16_t)(6800U - ((r.cutLoops * 120U) / 200U));
    if (fixedHook) {
      // PW keeps upstream semantics (non-zero, uncorrected); delivery is blocked by the mask.
      M52_REQUIRE(m52XTauFuelHook(&cfg, base, true, clt, rpm, t) == base);
      M52_REQUIRE(m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
      M52_REQUIRE(m52State.xtauPuddle_us <= prevPuddle);
      prevPuddle = m52State.xtauPuddle_us;
    } else {
      (void)legacyXTauCall(&cfg, base, clt, rpm, t);
    }
    fuelOff = m52EvalHardRevCut(&cfg, rpm, 6800U);
  }
  r.releaseRpm = rpm;
  r.puddleAtRelease = m52State.xtauPuddle_us;

  t++;                         // first loop that sees the mask back on
  r.firstFuelledOut = fixedHook ? m52XTauFuelHook(&cfg, base, false, clt, rpm, t)
                                : legacyXTauCall(&cfg, base, clt, rpm, t);
  r.firstFuelledCorr = m52State.xtauLastCorrPct;
  return r;
}

static void testHookRevLimiterFuelOnly() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t base = 12000U;
  const M52RevCutResult oldR = runRevCutSequence(cfg, false, base);
  const M52RevCutResult newR = runRevCutSequence(cfg, true, base);

  // Catalyst-safe limiter untouched: latch at 6800, release at 6680 (hyst 120).
  M52_REQUIRE(newR.cutRpm == 6800U && newR.releaseRpm == 6680U && newR.cutLoops == 200U);
  M52_REQUIRE(oldR.cutRpm == 6800U && oldR.releaseRpm == 6680U && oldR.cutLoops == 200U);
  M52_REQUIRE((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) == 0U);

  // B2: pre-fix keeps depositing phantom fuel during the cut; fixed model dries the film.
  M52_REQUIRE(oldR.puddleAtRelease >= oldR.puddleBeforeCut);
  M52_REQUIRE(oldR.firstFuelledCorr <= 0);
  M52_REQUIRE(newR.puddleBeforeCut == oldR.puddleBeforeCut);
  M52_REQUIRE(newR.puddleAtRelease > 0 && newR.puddleAtRelease < (newR.puddleBeforeCut / 2));
  M52_REQUIRE(newR.firstFuelledCorr > 0 && newR.firstFuelledCorr <= (int8_t)cfg.xtauMaxAddPct);
  M52_REQUIRE(newR.firstFuelledOut > base && newR.firstFuelledOut <= xtauUpperLim(cfg, base));

  std::cout << "[PASS] xtau_dfco_hook T11 (B2): rev cut 6800->6680 dries film " << newR.puddleBeforeCut
            << " -> " << newR.puddleAtRelease << " us, release corr old=" << (int)oldR.firstFuelledCorr
            << "% -> new=+" << (int)newR.firstFuelledCorr << "%.\n";
}

// --- T6 / T8: transparent bypass (EEPROM 0x00 / 0xFF / NULL / flag off / invalid bins / RPM < 400)
static void seedDirtyState(struct m52_adv_state_t &seed) {
  m52AdvInit();
  m52State.xtauPuddle_us   = 123456L;
  m52State.xtauLastMs      = 999U;
  m52State.xtauLastCorrPct = 17;
  m52State.xtauRemNum      = 123;
  m52State.egoLastStepMs   = 4242U;
  m52State.chargeTempC     = 61;
  m52State.nlTpsPct2       = 77U;
  m52State.itbLoad         = 55U;
  m52State.tpsFaultCounter = 3U;
  m52State.revHardLatched  = 1U;
  m52State.statusFlags     = (uint8_t)(M52_STAT_XTAU_ACTIVE | M52_STAT_TPS_FAULT | M52_STAT_REV_HARD_LATCH);
  seed = m52State;
}

static void testHookBypassIsTransparent() {
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t ffPartialCfg;                 // 0xFF everywhere but not "erased" signature
  std::memset(&ffPartialCfg, 0xFF, sizeof(ffPartialCfg));
  ffPartialCfg.revSoftFine10Rpm = 5U;
  struct m52_adv_config_t flagOffCfg = makeDefaultM52Cfg();
  flagOffCfg.m52AdvFlags = (uint8_t)(flagOffCfg.m52AdvFlags & (uint8_t)(~M52_FLAG_XTAU));
  struct m52_adv_config_t badBinsCfg = makeDefaultM52Cfg();
  badBinsCfg.xtauCltBins[3] = badBinsCfg.xtauCltBins[0];
  const struct m52_adv_config_t liveCfg = makeDefaultM52Cfg();

  struct BypassCase { const struct m52_adv_config_t *cfg; uint16_t rpm; };
  const BypassCase cases[] = {
    { &zeroCfg, 2500U }, { &ffCfg, 2500U }, { NULL, 2500U }, { &ffPartialCfg, 2500U },
    { &flagOffCfg, 2500U }, { &badBinsCfg, 2500U },
    { &liveCfg, 399U }, { &liveCfg, 250U }, { &liveCfg, 0U },      // T8: cranking / stall
  };
  const uint32_t bases[] = { 0UL, 1UL, 3500UL, 64999UL, 65000UL, 65001UL, 65535UL, 65536UL,
                             70000UL, 0x20000UL, 0xFFFF0000UL, 0xFFFFFFFFUL };

  for (size_t ci = 0; ci < (sizeof(cases) / sizeof(cases[0])); ci++) {
    for (size_t bi = 0; bi < (sizeof(bases) / sizeof(bases[0])); bi++) {
      for (int off = 0; off < 2; off++) {
        struct m52_adv_state_t seed;
        seedDirtyState(seed);
        const uint16_t out = m52XTauFuelHook(cases[ci].cfg, bases[bi], off != 0, 85, cases[ci].rpm, 5000U);
        M52_REQUIRE(out == clamp65000(bases[bi]));
        M52_REQUIRE(xtauStateIsReset());
        M52_REQUIRE(nonXTauStateEqual(seed, m52State));
        // I5: bit-identical to the pre-fix fork whenever the model is bypassed
        seedDirtyState(seed);
        M52_REQUIRE(legacyXTauCall(cases[ci].cfg, bases[bi], 85, cases[ci].rpm, 5000U) == out);
      }
    }
  }

  // T8 boundary: 400 RPM is NOT bypass -> DFCO dries instead of resetting the timestamp.
  struct m52_adv_state_t seed;
  seedDirtyState(seed);
  M52_REQUIRE(m52XTauFuelHook(&liveCfg, 0U, false, 85, 400U, 1010U) == 0U);
  M52_REQUIRE(m52State.xtauLastMs == 1010U);
  M52_REQUIRE(m52State.xtauPuddle_us > 0 && m52State.xtauPuddle_us < seed.xtauPuddle_us);
  M52_REQUIRE(m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
  M52_REQUIRE(nonXTauStateEqual(seed, m52State));
  std::cout << "[PASS] xtau_dfco_hook T6/T8: 0x00 / 0xFF / NULL / flag-off / bad-bins / RPM<400 bypass is transparent.\n";
}

// --- T7: uint32 hardening of the dry branch (M3) -------------------------------------------------
static void testHookDryBranchOverflow() {
  // Spec T7 literal: P = 6e6, dt = 499 ms, tau = 30 ms. 6e6 * 499 = 2.994e9 > INT32_MAX.
  const struct m52_adv_config_t tau30 = makeFlatXTauCfg(30U, 3U, 100U);
  M52_REQUIRE(flatTauMs(3U, 100U) == 30U);
  for (int masked = 0; masked < 2; masked++) {
    m52AdvInit();
    m52State.xtauPuddle_us = kPuddleMax;
    m52State.xtauLastMs    = 10000U;
    const uint32_t base = masked ? 5000U : 0U;
    M52_REQUIRE(m52XTauFuelHook(&tau30, base, masked != 0, kHotClt, kMidRpm, 10499U) == base);
    M52_REQUIRE(m52State.xtauPuddle_us == 0);
  }

  // Exhaustive dt sweep against a 64-bit reference, including dt in (357, 500] and corrupt puddles.
  struct TauCase { uint8_t tau10ms; uint8_t rpmMult; };
  const TauCase taus[] = { { 3U, 100U }, { 1U, 5U }, { 10U, 100U }, { 42U, 85U }, { 255U, 100U }, { 255U, 255U } };
  const int32_t puddles[] = { 0L, 1L, 29L, 30L, 31L, 4999999L, kPuddleMax - 1L, kPuddleMax, kPuddleMax + 1L, INT32_MAX };
  uint32_t maxTau = 0U;
  for (size_t ti = 0; ti < (sizeof(taus) / sizeof(taus[0])); ti++) {
    const struct m52_adv_config_t c = makeFlatXTauCfg(30U, taus[ti].tau10ms, taus[ti].rpmMult);
    const uint32_t tau = flatTauMs(taus[ti].tau10ms, taus[ti].rpmMult);
    if (tau > maxTau) { maxTau = tau; }
    for (size_t pi = 0; pi < (sizeof(puddles) / sizeof(puddles[0])); pi++) {
      for (uint32_t dt = 1U; dt <= 600U; dt++) {
        m52AdvInit();
        m52State.xtauPuddle_us = puddles[pi];
        m52State.xtauLastMs    = 10000U;
        M52_REQUIRE(m52XTauFuelHook(&c, 0U, false, kHotClt, kMidRpm, 10000U + dt) == 0U);
        const uint32_t effDt = (dt > 500U) ? 20U : dt;   // > 500 ms is treated as a re-sync (dt = 20)
        M52_REQUIRE(m52State.xtauPuddle_us == refDryStep(puddles[pi], effDt, tau));
        M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= kPuddleMax);
      }
    }
  }
  M52_REQUIRE(maxTau == 6502U);
  std::cout << "[PASS] xtau_dfco_hook T7: dry branch matches 64-bit reference for P<=6e6, dt 1..600, tau 30..6502 (0 UBSan).\n";
}

// --- T10: without any cut the hook is bit-identical to the pre-fix call (I6) ---------------------
static void testHookNoCutEquivalence() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  enum { kSteps = 6000 };
  static uint16_t ref[kSteps];
  struct m52_adv_state_t refState;

  for (int pass = 0; pass < 2; pass++) {
    m52AdvInit();
    uint32_t rng = 0x10C07E57UL;
    uint32_t t = 0xFFFFF000UL;      // crosses the millis() rollover mid-sequence
    for (int i = 0; i < kSteps; i++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint32_t base = ((rng >> 28) == 0U) ? (60000UL + (rng % 20000UL)) : (1UL + ((rng >> 4) % 24000UL));
      const uint16_t rpm = (uint16_t)(300U + ((rng >> 12) % 7200U));
      const int16_t clt = (int16_t)(-30 + (int16_t)((rng >> 20) % 140U));
      t += (rng >> 8) % 60U;
      if (pass == 0) {
        ref[i] = legacyXTauCall(&cfg, base, clt, rpm, t);
      } else {
        M52_REQUIRE(m52XTauFuelHook(&cfg, base, false, clt, rpm, t) == ref[i]);
      }
    }
    if (pass == 0) { refState = m52State; }
    else { M52_REQUIRE(xtauStateEqual(refState, m52State)); }
  }
  std::cout << "[PASS] xtau_dfco_hook T10: 6,000 cut-free steps bit-identical to the pre-fix path (I6).\n";
}

// --- T12: cranking -> run ------------------------------------------------------------------------
static void testHookCranking() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t base = 9000U;
  const int16_t coldClt = 20;

  // Cranking below 400 RPM: bypass (base untouched, model held in reset), DFCO-style 0 stays 0.
  m52AdvInit();
  uint32_t t = 1000U;
  for (uint32_t i = 0; i < 1000U; i++) {
    t++;
    M52_REQUIRE(m52XTauFuelHook(&cfg, base, (i % 3U) == 0U, coldClt, 250U, t) == base);
    M52_REQUIRE(xtauStateIsReset());
  }
  M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, false, coldClt, 250U, ++t) == 0U);
  // Engine catches (900 RPM): first deposit and the following 2 s stay inside the clamps.
  for (uint32_t i = 0; i < 2000U; i++) {
    t++;
    const uint16_t out = m52XTauFuelHook(&cfg, base, false, coldClt, 900U, t);
    M52_REQUIRE(out >= xtauLowerLim(cfg, base) && out <= xtauUpperLim(cfg, base));
    M52_REQUIRE(m52State.xtauLastCorrPct >= -(int8_t)cfg.xtauMaxCutPct &&
                m52State.xtauLastCorrPct <= (int8_t)cfg.xtauMaxAddPct);
    M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= kPuddleMax);
    if (i == 0U) { M52_REQUIRE(out >= base - 2U && out <= base + 2U); }   // steady-film init, no spike
  }

  // Priming with injectors masked at >= 400 RPM (startRevolutions < StgCycles): wall stays dry,
  // PW untouched; first real injection is enriched but never beyond xtauMaxAddPct.
  m52AdvInit();
  t = 1000U;
  for (uint32_t i = 0; i < 300U; i++) {
    t++;
    M52_REQUIRE(m52XTauFuelHook(&cfg, base, true, coldClt, 450U, t) == base);
    M52_REQUIRE(m52State.xtauPuddle_us == 0 && !xtauActiveFlag());
  }
  uint16_t prevOut = 65535U;
  for (uint32_t i = 0; i < 2000U; i++) {
    t++;
    const uint16_t out = m52XTauFuelHook(&cfg, base, false, coldClt, 900U, t);
    if (i == 0U) { M52_REQUIRE(out == expectedDryWallPw(cfg, base, coldClt)); }
    M52_REQUIRE(out >= base && out <= xtauUpperLim(cfg, base) && out <= prevOut);
    M52_REQUIRE(m52State.xtauLastCorrPct >= 0 && m52State.xtauLastCorrPct <= (int8_t)cfg.xtauMaxAddPct);
    prevOut = out;
  }
  std::cout << "[PASS] xtau_dfco_hook T12: cranking bypass < 400 RPM, crank->run deposits stay inside the clamps.\n";
}

// --- 16-bit width / clamp boundaries -------------------------------------------------------------
static void testHookWidthAndClamps() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();

  // uint32 -> uint16 narrowing must clamp to 65000, never wrap (65536 would otherwise look like DFCO).
  const uint32_t wide[] = { 65000UL, 65001UL, 65535UL, 65536UL, 65537UL, 0x20000UL, 0xFFFF0000UL, 0xFFFFFFFFUL };
  for (size_t wi = 0; wi < (sizeof(wide) / sizeof(wide[0])); wi++) {
    struct m52_adv_state_t stA;
    uint16_t outA = 0U;
    for (int pass = 0; pass < 2; pass++) {
      m52AdvInit();
      uint32_t t = 1000U;
      uint16_t out = 0U;
      for (uint32_t i = 0; i < 400U; i++) {
        t += 5U;
        out = m52XTauFuelHook(&cfg, (pass == 0) ? 65000UL : wide[wi], false, kHotClt, kMidRpm, t);
        M52_REQUIRE(out > 0U && out <= 65000U);
        M52_REQUIRE(xtauActiveFlag());
      }
      if (pass == 0) { stA = m52State; outA = out; }
      else { M52_REQUIRE(out == outA && xtauStateEqual(stA, m52State)); }
    }
  }

  // Enrichment beyond +127 % must saturate the int8 telemetry instead of wrapping negative.
  struct m52_adv_config_t hot = makeFlatXTauCfg(80U, 40U, 100U);
  hot.xtauMaxAddPct = 255U;
  m52AdvInit();
  M52_REQUIRE(m52XTauFuelHook(&hot, 0U, false, kHotClt, kMidRpm, 1000U) == 0U);   // dry wall, model running
  M52_REQUIRE(m52XTauFuelHook(&hot, 1000U, false, kHotClt, kMidRpm, 1001U) == 3550U);
  M52_REQUIRE(m52State.xtauLastCorrPct == 127);
  m52AdvInit();
  M52_REQUIRE(m52XTauFuelHook(&hot, 0U, false, kHotClt, kMidRpm, 1000U) == 0U);
  M52_REQUIRE(m52XTauFuelHook(&hot, 60000U, false, kHotClt, kMidRpm, 1001U) == 65000U);
  M52_REQUIRE(m52State.xtauLastCorrPct == 127);

  // Extreme operating point: 16-bit RPM ceiling, coldest/hottest CLT, max PW, 500 ms gaps.
  static const int16_t clts[4] = { -40, -20, 130, 215 };
  static const uint16_t rpms[4] = { 400U, 7500U, 25500U, 65535U };
  for (int ci = 0; ci < 4; ci++) {
    for (int ri = 0; ri < 4; ri++) {
      m52AdvInit();
      uint32_t t = 0xFFFFFE00UL;
      for (uint32_t i = 0; i < 12U; i++) {
        t += 500U;
        const uint32_t base = ((i % 4U) == 3U) ? 0UL : 0xFFFFFFFFUL;
        const uint16_t out = m52XTauFuelHook(&cfg, base, false, clts[ci], rpms[ri], t);
        M52_REQUIRE((base == 0U) ? (out == 0U) : (out > 0U && out <= 65000U));
        M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= kPuddleMax);
      }
    }
  }
  std::cout << "[PASS] xtau_dfco_hook width: uint32->uint16 clamp (no wrap to DFCO), int8 corr saturation, extremes.\n";
}

// --- PW() tail contract (spec section 5, I1 / I3 / I5) -------------------------------------------
// Host mirror of the M4 block of PW() in speeduino.ino and of the injector gate
// `(PW1 >= inj_opentime_uS) && BIT_CHECK(fuelChannelsOn, INJn_CMD_BIT)`. avr-gcc's 16-bit
// `unsigned int` is emulated with uint16_t so the mask arithmetic is evaluated as on the ATmega2560.
static uint8_t pwInjMaskAvr(uint8_t maxInjOutputs) {
  return (maxInjOutputs >= 8U) ? (uint8_t)0xFFU
                               : (uint8_t)((uint16_t)((uint16_t)1U << maxInjOutputs) - (uint16_t)1U);
}

static uint16_t pwTailMirror(const struct m52_adv_config_t *cfg, uint32_t intermediate, uint8_t fuelChannelsOn,
                             uint8_t maxInjOutputs, uint16_t injOpen, int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  const uint8_t injMask = pwInjMaskAvr(maxInjOutputs);
  const bool allFuelOff = ((fuelChannelsOn & injMask) == 0U);
  intermediate = m52XTauFuelHook(cfg, intermediate, allFuelOff, cltC, rpm, nowMs);
  if (intermediate != 0U) {
    intermediate += injOpen;
    if (intermediate > UINT16_MAX) { intermediate = UINT16_MAX; }
  }
  return (uint16_t)intermediate;
}

static uint16_t pwTailLegacy(const struct m52_adv_config_t *cfg, uint32_t intermediate, uint16_t injOpen,
                             int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  if (intermediate != 0U) {
    intermediate = legacyXTauCall(cfg, intermediate, cltC, rpm, nowMs);
    intermediate += injOpen;
    if (intermediate > UINT16_MAX) { intermediate = UINT16_MAX; }
  }
  return (uint16_t)intermediate;
}

static uint8_t injectorsFiring(uint16_t pw, uint16_t injOpen, uint8_t fuelChannelsOn, uint8_t maxInjOutputs) {
  uint8_t n = 0U;
  for (uint8_t ch = 0U; ch < maxInjOutputs; ch++) {
    if ((pw >= injOpen) && (((fuelChannelsOn >> ch) & 1U) != 0U)) { n++; }
  }
  return n;
}

static void testPwTailContract() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  const uint16_t injOpen = 1000U;
  const uint8_t kInj = 6U;     // Pazi88 MS41: INJ_CHANNELS = 6

  // Mask arithmetic for every maxInjOutputs (16-bit int emulation).
  static const uint8_t expMask[10] = { 0x00U, 0x01U, 0x03U, 0x07U, 0x0FU, 0x1FU, 0x3FU, 0x7FU, 0xFFU, 0xFFU };
  for (uint8_t n = 0U; n < 10U; n++) { M52_REQUIRE(pwInjMaskAvr(n) == expMask[n]); }

  // I1: intermediate == 0 (DFCO) -> PW() == 0 exactly, for every config and every mask.
  const struct m52_adv_config_t *cfgs[4] = { &cfg, &zeroCfg, &ffCfg, NULL };
  for (int ci = 0; ci < 4; ci++) {
    for (uint16_t on = 0U; on <= 0xFFU; on++) {
      m52AdvInit();
      const uint16_t pw = pwTailMirror(cfgs[ci], 0U, (uint8_t)on, kInj, injOpen, kHotClt, kMidRpm, 2000U);
      M52_REQUIRE(pw == 0U);
      M52_REQUIRE(injectorsFiring(pw, injOpen, (uint8_t)on, kInj) == 0U);
    }
  }

  // Hard Fuel Cut / Rev Cut `Fuel Only`: fuelChannelsOn == 0 (or only bits above maxInjOutputs set,
  // as left by a 100 % rolling cut) -> delivered fuel strictly 0, film dries, PW() keeps upstream value.
  static const uint8_t offMasks[3] = { 0x00U, 0xC0U, 0x80U };
  for (int mi = 0; mi < 3; mi++) {
    m52AdvInit();
    uint32_t t = 1000U;
    for (uint32_t i = 0; i < 1500U; i++) { t++; (void)pwTailMirror(&cfg, 5000U, 0xFFU, kInj, injOpen, kHotClt, kMidRpm, t); }
    int32_t prevPuddle = m52State.xtauPuddle_us;
    M52_REQUIRE(prevPuddle > 0);
    for (uint32_t i = 0; i < 200U; i++) {
      t++;
      const uint16_t pw = pwTailMirror(&cfg, 5000U, offMasks[mi], kInj, injOpen, kHotClt, kMidRpm, t);
      M52_REQUIRE(pw == (uint16_t)(5000U + injOpen));
      M52_REQUIRE(injectorsFiring(pw, injOpen, offMasks[mi], kInj) == 0U);
      M52_REQUIRE(m52State.xtauPuddle_us < prevPuddle);
      M52_REQUIRE(m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
      prevPuddle = m52State.xtauPuddle_us;
    }
  }

  // Partial cut (any active injector bit still on) is treated as fuelled: correction applied.
  m52AdvInit();
  (void)pwTailMirror(&cfg, 0U, 0xFFU, kInj, injOpen, kHotClt, kMidRpm, 1000U);
  const uint16_t partial = pwTailMirror(&cfg, 5000U, 0x01U, kInj, injOpen, kHotClt, kMidRpm, 1001U);
  M52_REQUIRE(partial == (uint16_t)(expectedDryWallPw(cfg, 5000U, kHotClt) + injOpen));
  M52_REQUIRE(xtauActiveFlag() && injectorsFiring(partial, injOpen, 0x01U, kInj) == 1U);

  // I5: bypass configs -> PW() bit-identical to the pre-fix fork, for any mask, including the
  // 65000 / 65535 clamps (`intermediate + injOpen` must not wrap 16 bits).
  const uint32_t ims[] = { 0UL, 1UL, 2500UL, 64535UL, 64536UL, 65000UL, 65535UL, 65536UL, 200000UL, 0xFFFFFFFFUL };
  for (int ci = 1; ci < 4; ci++) {
    for (size_t ii = 0; ii < (sizeof(ims) / sizeof(ims[0])); ii++) {
      for (int mi = 0; mi < 2; mi++) {
        m52AdvInit();
        const uint16_t pwNew = pwTailMirror(cfgs[ci], ims[ii], (mi == 0) ? (uint8_t)0xFFU : (uint8_t)0x00U,
                                            kInj, injOpen, kHotClt, kMidRpm, 3000U);
        m52AdvInit();
        const uint16_t pwOld = pwTailLegacy(cfgs[ci], ims[ii], injOpen, kHotClt, kMidRpm, 3000U);
        M52_REQUIRE(pwNew == pwOld);
      }
    }
  }
  m52AdvInit();
  M52_REQUIRE(pwTailMirror(&zeroCfg, 70000UL, 0xFFU, kInj, injOpen, kHotClt, kMidRpm, 3000U) == 65535U);
  std::cout << "[PASS] xtau_dfco_hook PW() contract: I1 (0 stays 0), Fuel-Only cut delivers 0 + dries film, I5 bypass bit-identical.\n";
}

// --- Static guard: the hook must stay reachable in the REAL PW() (the original bug was placement) -
static bool readTextFile(const std::string &path, std::string &out) {
  std::ifstream f(path.c_str(), std::ios::in | std::ios::binary);
  if (!f.good()) { return false; }
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

static std::string stripWhitespace(const std::string &in) {
  std::string out;
  out.reserve(in.size());
  for (size_t i = 0; i < in.size(); i++) {
    const char c = in[i];
    if ((c != ' ') && (c != '\t') && (c != '\r') && (c != '\n')) { out.push_back(c); }
  }
  return out;
}

static bool hasPlainAssignment(const std::string &body, const std::string &var) {
  size_t pos = 0;
  const std::string needle = var + "=";
  while ((pos = body.find(needle, pos)) != std::string::npos) {
    const size_t next = pos + needle.size();
    if ((next >= body.size()) || (body[next] != '=')) { return true; }
    pos = next;
  }
  return false;
}

static void testHookPlacementInFirmwareSources() {
  std::string root;
  const std::string self(__FILE__);
  const size_t tail = self.rfind("tests/test_m52_advanced.cpp");
  if (tail != std::string::npos) { root = self.substr(0, tail); }
  const std::string roots[3] = { root, std::string("./"), std::string("../") };

  std::string ino;
  std::string usedRoot;
  bool found = false;
  for (int i = 0; (i < 3) && !found; i++) {
    found = readTextFile(roots[i] + "speeduino-m52-adv/speeduino/speeduino.ino", ino);
    if (found) { usedRoot = roots[i]; }
  }
  M52_REQUIRE(found);   // fail closed: without the source the reachability of the hook is unproven

  // I10: the host tests compile firmware/, the ECU builds speeduino-m52-adv/speeduino/ -> must be identical.
  static const char *const mirrored[2] = { "m52_advanced.cpp", "m52_advanced.h" };
  for (int i = 0; i < 2; i++) {
    std::string a;
    std::string b;
    M52_REQUIRE(readTextFile(usedRoot + "firmware/" + mirrored[i], a));
    M52_REQUIRE(readTextFile(usedRoot + "speeduino-m52-adv/speeduino/" + mirrored[i], b));
    M52_REQUIRE(!a.empty() && (a == b));
  }

  const std::string s = stripWhitespace(ino);
  const size_t pwDef = s.find("uint16_tPW(intREQ_FUEL,byteVE,longMAP,uint16_tcorrections,intinjOpen){");
  M52_REQUIRE(pwDef != std::string::npos);
  const size_t pwEnd = s.find("return(unsignedint)(intermediate);", pwDef);
  M52_REQUIRE(pwEnd != std::string::npos);
  const std::string body = s.substr(pwDef, pwEnd - pwDef);

  // Exactly one hook call, inside PW(), and no direct m52ApplyXTau() left (would double-step the film).
  const size_t hook = body.find("intermediate=m52XTauFuelHook(M52_CFG,intermediate,m52AllFuelOff,");
  M52_REQUIRE(hook != std::string::npos);
  M52_REQUIRE(s.find("m52XTauFuelHook(") == pwDef + body.find("m52XTauFuelHook("));
  M52_REQUIRE(s.find("m52XTauFuelHook(", pwDef + hook + 30U) == std::string::npos);
  M52_REQUIRE(s.find("m52ApplyXTau(") == std::string::npos);

  // The hook runs BEFORE `if (intermediate != 0)` (so DFCO reaches it) and before injOpen is added.
  const size_t guard = body.find("if(intermediate!=0)");
  const size_t addOpen = body.find("intermediate+=injOpen;");
  M52_REQUIRE(guard != std::string::npos && addOpen != std::string::npos);
  M52_REQUIRE(hook < guard && guard < addOpen);

  // The cut flag is derived from fuelChannelsOn masked by maxInjOutputs, time base is millis().
  const size_t maskExpr = body.find("((fuelChannelsOn&m52InjMask)==0U)");
  M52_REQUIRE(maskExpr != std::string::npos && maskExpr < hook);
  M52_REQUIRE(body.find("(maxInjOutputs>=8U)?0xFFU:(uint8_t)((1U<<maxInjOutputs)-1U)") < maskExpr);
  const size_t hookEnd = body.find(");", hook);
  M52_REQUIRE(hookEnd != std::string::npos);
  const std::string hookCall = body.substr(hook, hookEnd - hook);
  M52_REQUIRE(hookCall.find("currentStatus.coolant") != std::string::npos);
  M52_REQUIRE(hookCall.find("currentStatus.RPM") != std::string::npos);
  M52_REQUIRE(hookCall.find("millis()") != std::string::npos);

  // I3: PW() never writes the output masks.
  M52_REQUIRE(!hasPlainAssignment(body, "fuelChannelsOn"));
  M52_REQUIRE(!hasPlainAssignment(body, "ignitionChannelsOn"));
  std::cout << "[PASS] xtau_dfco_hook source guard: hook reachable before `if (intermediate != 0)` in PW(), firmware mirror identical.\n";
}

// --- Fuzz: fuelled / DFCO / masked cut / dt==0 / config changes, all invariants, under UBSan ------
static void testHookFuzz() {
  struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  uint32_t rng = 0x0DFC0A11UL;
  uint32_t now = 0xFFFF8000UL;          // rolls over during the run
  uint32_t activeSteps = 0U;
  uint32_t cutSteps = 0U;
  uint32_t dryingSteps = 0U;
  uint32_t sameMsActiveSteps = 0U;

  for (uint32_t iter = 0; iter < 120000UL; iter++) {
    rng = rng * 1664525UL + 1013904223UL;
    if ((iter % 97U) == 0U) {
      const uint32_t kind = (rng >> 29) % 3U;
      cfg = makeDefaultM52Cfg();
      if (kind >= 1U) {
        uint8_t *raw = (kind == 1U) ? cfg.xtauCltBins : (uint8_t *)&cfg;
        const size_t len = (kind == 1U) ? 22U : sizeof(cfg);     // X-Tau block only, or all 94 bytes
        uint32_t r = rng;
        for (size_t i = 0; i < len; i++) {
          r = r * 1664525UL + 1013904223UL;
          raw[i] = (uint8_t)(r >> 24);
        }
        if (kind == 1U) {   // keep CLT bins ascending so most random X-Tau tables stay live
          cfg.xtauCltBins[0] = 40U; cfg.xtauCltBins[1] = 90U; cfg.xtauCltBins[2] = 130U; cfg.xtauCltBins[3] = 170U;
        }
      }
    }

    rng = rng * 1664525UL + 1013904223UL;
    const uint32_t a = rng;
    rng = rng * 1664525UL + 1013904223UL;
    const uint32_t b = rng;

    uint32_t base;
    switch ((a >> 28) & 0x7U) {
      case 0U: case 1U: base = 0UL; break;
      case 2U:          base = (a >> 4) % 300UL; break;
      case 6U:          base = 60000UL + ((a >> 4) % 12000UL); break;
      case 7U:          base = a; break;
      default:          base = 500UL + ((a >> 4) % 25000UL); break;
    }
    const bool fuelOff = (((b >> 27) % 5U) == 0U);
    uint16_t rpm;
    switch ((b >> 24) & 0x7U) {
      case 0U: rpm = (uint16_t)(b & 0xFFFFU); break;
      case 1U: rpm = (uint16_t)(398U + (b & 0x3U)); break;
      default: rpm = (uint16_t)(300U + ((b >> 4) % 7200U)); break;
    }
    const int16_t clt = (int16_t)(-40 + (int16_t)((a >> 12) % 256U));
    uint32_t dt;
    switch ((b >> 20) & 0xFU) {
      case 0U: case 1U: case 2U: dt = 0U; break;
      case 3U:                   dt = 4U + ((b >> 8) % 57U); break;
      case 4U:                   dt = 350U + ((b >> 8) % 400U); break;
      default:                   dt = 1U + ((b >> 8) % 3U); break;
    }
    now += dt;

    const struct m52_adv_state_t before = m52State;
    const bool sameMs = (before.xtauLastMs != 0U) && (now == before.xtauLastMs);
    const bool directDry = (((a >> 20) & 0xFU) == 0U);
    const bool cut = directDry || fuelOff || (base == 0U);
    const uint32_t clamped = clamp65000(base);

    uint16_t out;
    if (directDry) {
      out = m52ApplyXTau(&cfg, 0U, clt, rpm, now);     // I2: always 0
      M52_REQUIRE(out == 0U);
    } else {
      out = m52XTauFuelHook(&cfg, base, fuelOff, clt, rpm, now);
    }

    M52_REQUIRE(out <= 65000U);
    M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= kPuddleMax);   // I4
    M52_REQUIRE(m52State.xtauRemNum >= -299 && m52State.xtauRemNum <= 299);             // W2-I1
    M52_REQUIRE(nonXTauStateEqual(before, m52State));
    const bool filmUntouched = (m52State.xtauPuddle_us == before.xtauPuddle_us) &&
                               (m52State.xtauLastMs == before.xtauLastMs);

    if (cut) {
      cutSteps++;
      if (!directDry) { M52_REQUIRE(out == clamped); }            // 0 in DFCO, base uncorrected when masked
      M52_REQUIRE(m52State.xtauPuddle_us <= before.xtauPuddle_us);  // I4: never grows during a cut
      if (m52State.xtauPuddle_us < before.xtauPuddle_us) { dryingSteps++; }
      // Dry branch / bypass: remainder dropped and telemetry cleared on EVERY call (also dt == 0).
      M52_REQUIRE(m52State.xtauRemNum == 0);
      M52_REQUIRE(m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
      // W2-I2 (dry): no double decay inside the same millisecond (unless bypass / invalid X-tau reset).
      if (sameMs) { M52_REQUIRE(filmUntouched || (m52State.xtauPuddle_us == 0)); }
    } else {
      M52_REQUIRE(out >= xtauLowerLim(cfg, base) && out <= xtauUpperLim(cfg, base));   // W2-I3 incl. dt == 0
      if (sameMs) {
        // W2-I2 (fuelled): film, remainder and timestamp are not integrated twice in the same ms.
        M52_REQUIRE((filmUntouched && (m52State.xtauRemNum == before.xtauRemNum)) ||
                    ((m52State.xtauPuddle_us == 0) && (m52State.xtauRemNum == 0)));
      }
      if (xtauActiveFlag()) {
        activeSteps++;
        if (sameMs) { sameMsActiveSteps++; }
        const int maxAdd = (cfg.xtauMaxAddPct > 0U) ? cfg.xtauMaxAddPct : 60;
        int maxCut = (cfg.xtauMaxCutPct > 0U) ? cfg.xtauMaxCutPct : 30;
        if (maxCut > 95) { maxCut = 95; }
        const int corr = (int)m52State.xtauLastCorrPct;
        M52_REQUIRE(corr <= ((maxAdd > 127) ? 127 : maxAdd));   // I7
        if (clamped >= 200U) { M52_REQUIRE(corr >= -(maxCut + 1)); }
        // W2-I3: a non-zero reported correction is really applied (never the raw base, F1).
        if (corr > 0) { M52_REQUIRE((out > clamped) || (clamped == 65000UL)); }
        if (corr < 0) { M52_REQUIRE(out < clamped); }
      }
    }
  }
  M52_REQUIRE(sameMsActiveSteps > 2000U);
  M52_REQUIRE(activeSteps > 10000U && cutSteps > 30000U && dryingSteps > 5000U);   // fuzz is not vacuous
  std::cout << "[PASS] xtau_dfco_hook fuzz: 120,000 steps (" << activeSteps << " X-Tau active, " << cutSteps
            << " cut, " << dryingSteps << " drying, " << sameMsActiveSteps
            << " dt==0 corrected) -- I2/I4/I7 + W2-I1/I2/I3 hold, 0 UBSan issues.\n";
}

// =============================================================================================
// w02_xtau_deadband_perf suite -- docs/specs/w02_xtau_deadband_perf.md section 7.1 (W2-T1..T9)
// =============================================================================================

static const int16_t  kIdleClt = 85;
static const uint16_t kIdleRpm = 900;    // cycleMs = 133 -> worst dead-band of the old integrator

struct M52XTauParams {
  int32_t xPct;
  int32_t tauMs;
  int32_t cycleMs;
};

// Independent recomputation of X, tau and cycle time (spec xtau_dfco_hook 4 / w02 4).
static M52XTauParams xtauParamsAt(const struct m52_adv_config_t &cfg, int16_t cltC, uint16_t rpm) {
  int16_t off = (int16_t)(cltC + 40);
  if (off < 0) { off = 0; }
  if (off > 255) { off = 255; }
  M52XTauParams p;
  p.xPct = m52InterpU8((uint8_t)off, cfg.xtauCltBins, cfg.xtauPuddleFrac, 4U);
  const int32_t tau10ms = m52InterpU8((uint8_t)off, cfg.xtauCltBins, cfg.xtauEvapTime, 4U);
  const uint8_t rpm100 = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
  int32_t rpmMult = 100;
  if (cfg.xtauRpmBins[3] > cfg.xtauRpmBins[0]) {
    rpmMult = m52InterpU8(rpm100, cfg.xtauRpmBins, cfg.xtauRpmMult, 4U);
    if (rpmMult < 20) { rpmMult = 20; }
  }
  p.tauMs = (tau10ms * 10 * rpmMult) / 100;
  if (p.tauMs < 30) { p.tauMs = 30; }
  p.cycleMs = (int32_t)(120000UL / rpm);
  if (p.cycleMs < 15) { p.cycleMs = 15; }
  return p;
}

struct M52XTauExpect {
  int32_t evap;
  int32_t reqInj;
  int32_t dep;
  bool    clamped;
};

// White-box model of one fuelled call computed from the CURRENT film (before integration).
static M52XTauExpect expectFuelled(const struct m52_adv_config_t &cfg, const M52XTauParams &p,
                                   int32_t base, int32_t puddle) {
  M52XTauExpect e;
  e.evap = (int32_t)(((int64_t)puddle * p.cycleMs) / p.tauMs);
  if (e.evap < 0) { e.evap = 0; }
  if (e.evap > 1000000L) { e.evap = 1000000L; }
  e.reqInj = ((base - e.evap) * 100) / (100 - p.xPct);
  const int32_t maxAdd = (cfg.xtauMaxAddPct > 0U) ? cfg.xtauMaxAddPct : 60;
  int32_t maxCut = (cfg.xtauMaxCutPct > 0U) ? cfg.xtauMaxCutPct : 30;
  if (maxCut > 95) { maxCut = 95; }
  const int32_t up = (base * (100 + maxAdd)) / 100;
  const int32_t lo = (base * (100 - maxCut)) / 100;
  e.clamped = (e.reqInj > up) || (e.reqInj < lo) || (e.reqInj < 0);
  if (e.reqInj > up) { e.reqInj = up; }
  if (e.reqInj < lo) { e.reqInj = lo; }
  if (e.reqInj < 0)  { e.reqInj = 0; }
  e.dep = (e.reqInj * p.xPct) / 100;
  return e;
}

static int absInt(int v) { return (v < 0) ? -v : v; }

// --- W2-T1 / W2-T2: F5 -- no steady-state residual after DFCO or tip-out, for any loop period ----
static void testW2NoDeadBandResidual() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t base = 2000U;
  static const uint32_t loopDtMs[4] = { 1U, 2U, 5U, 10U };

  for (int k = 0; k < 4; k++) {
    const uint32_t dt = loopDtMs[k];

    // W2-T1: idle -> DFCO until the wall is dry -> 3 s back at idle (was +6 % at dt=1, +3 % at dt=2).
    m52AdvInit();
    uint32_t t = 1000U;
    uint16_t out = 0U;
    for (uint32_t i = 0; i < (3000U / dt); i++) { t += dt; out = m52XTauFuelHook(&cfg, base, false, kIdleClt, kIdleRpm, t); }
    const int32_t steadyPuddle = m52State.xtauPuddle_us;
    M52_REQUIRE(steadyPuddle > 0 && m52State.xtauLastCorrPct == 0);
    uint32_t dryCalls = 0U;
    while (m52State.xtauPuddle_us > 0) {
      t += dt;
      M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, false, kIdleClt, kIdleRpm, t) == 0U);
      M52_REQUIRE(++dryCalls < 100000U);
    }
    for (uint32_t i = 0; i < (3000U / dt); i++) {
      t += dt;
      out = m52XTauFuelHook(&cfg, base, false, kIdleClt, kIdleRpm, t);
      M52_REQUIRE(out >= base && out <= xtauUpperLim(cfg, base));
      M52_REQUIRE(m52State.xtauLastCorrPct >= 0);
    }
    M52_REQUIRE(absInt((int)m52State.xtauLastCorrPct) <= 1);          // spec criterion
    M52_REQUIRE(out <= base + 3U);                                     // truncation only, no dead-band
    M52_REQUIRE(absInt((int)(m52State.xtauPuddle_us - steadyPuddle)) <= 3);

    // W2-T2: tip-out without DFCO (6000 -> 2000 us): lean residual was -6 % at dt=1.
    m52AdvInit();
    t = 1000U;
    for (uint32_t i = 0; i < (3000U / dt); i++) { t += dt; (void)m52XTauFuelHook(&cfg, 6000U, false, kIdleClt, kIdleRpm, t); }
    M52_REQUIRE(m52State.xtauPuddle_us > steadyPuddle);
    int minCorr = 0;
    for (uint32_t i = 0; i < (3000U / dt); i++) {
      t += dt;
      out = m52XTauFuelHook(&cfg, base, false, kIdleClt, kIdleRpm, t);
      M52_REQUIRE(out >= xtauLowerLim(cfg, base) && out <= base);
      M52_REQUIRE((int)m52State.xtauLastCorrPct >= -(int)cfg.xtauMaxCutPct);
      if ((int)m52State.xtauLastCorrPct < minCorr) { minCorr = (int)m52State.xtauLastCorrPct; }
    }
    M52_REQUIRE(minCorr == -(int)cfg.xtauMaxCutPct);                   // the tip-out really hit the cut clamp
    M52_REQUIRE(absInt((int)m52State.xtauLastCorrPct) <= 1);
    M52_REQUIRE(out + 3U >= base);
    M52_REQUIRE(absInt((int)(m52State.xtauPuddle_us - steadyPuddle)) <= 3);
  }
  std::cout << "[PASS] w02 W2-T1/T2 (F5): post-DFCO and tip-out residual at idle is 0 % for dt = 1/2/5/10 ms.\n";
}

// --- W2-T3: exact conservation of the integrator (W2-I4) -----------------------------------------
static void testW2ExactConservation() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  static const uint16_t rpms[2] = { 2500U, 900U };
  static const int16_t  clts[2] = { 80, 85 };

  for (int s = 0; s < 2; s++) {
    const M52XTauParams p = xtauParamsAt(cfg, clts[s], rpms[s]);
    const int32_t mid = (s == 0) ? 3100 : 2000;
    m52AdvInit();
    uint32_t t = 1000U;
    uint32_t rng = 0xC0115E87UL + (uint32_t)s;
    (void)m52XTauFuelHook(&cfg, (uint32_t)mid, false, clts[s], rpms[s], ++t);     // steady-film init
    const int32_t p0 = m52State.xtauPuddle_us;
    const int32_t r0 = m52State.xtauRemNum;
    int64_t sumFlux = 0;
    uint32_t nonZeroRem = 0U;

    for (int i = 0; i < 500; i++) {
      rng = rng * 1664525UL + 1013904223UL;
      const int32_t base = mid - (mid / 6) + (int32_t)((rng >> 8) % (uint32_t)(mid / 3));
      // spec: dt in {1..3}; second scenario also mixes dt == 0 (must contribute exactly nothing)
      const uint32_t dt = (s == 0) ? (1U + ((rng >> 24) % 3U)) : ((rng >> 24) % 4U);
      const int32_t pBefore = m52State.xtauPuddle_us;
      const int32_t rBefore = m52State.xtauRemNum;
      const M52XTauExpect e = expectFuelled(cfg, p, base, pBefore);
      M52_REQUIRE(!e.clamped);

      t += dt;
      const uint16_t out = m52XTauFuelHook(&cfg, (uint32_t)base, false, clts[s], rpms[s], t);
      M52_REQUIRE((int32_t)out == e.reqInj);
      M52_REQUIRE(m52State.xtauPuddle_us > 0 && m52State.xtauPuddle_us < kPuddleMax);
      M52_REQUIRE(absInt((int)m52State.xtauRemNum) < p.cycleMs);

      const int64_t flux = (int64_t)(e.dep - e.evap) * (int64_t)dt;
      const int64_t stored = ((int64_t)(m52State.xtauPuddle_us - pBefore) * p.cycleMs) +
                             (int64_t)(m52State.xtauRemNum - rBefore);
      M52_REQUIRE(stored == flux);                                   // per-step identity (spec 4.1)
      sumFlux += flux;
      if (m52State.xtauRemNum != 0) { nonZeroRem++; }
    }
    const int64_t total = ((int64_t)(m52State.xtauPuddle_us - p0) * p.cycleMs) + (int64_t)(m52State.xtauRemNum - r0);
    M52_REQUIRE(total == sumFlux);
    M52_REQUIRE(nonZeroRem > 100U);                                  // the remainder is really exercised
  }
  std::cout << "[PASS] w02 W2-T3: integrator conserves (dep - evap) * dt exactly at every step (2500 & 900 RPM).\n";
}

// --- W2-T4: film trajectory independent of the loop period ---------------------------------------
static uint32_t w2ProfileBase(uint32_t ms) {
  if (ms < 300U)  { return 2000U; }
  if (ms < 600U)  { return 0U; }        // short DFCO
  if (ms < 1000U) { return 5000U; }     // tip-in
  return 2000U;                         // back to idle for 2 s
}

static void testW2LoopPeriodIndependence() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  static const uint32_t loopDtMs[4] = { 1U, 2U, 5U, 10U };
  int32_t refPuddle = 0;

  for (int k = 0; k < 4; k++) {
    const uint32_t dt = loopDtMs[k];
    m52AdvInit();
    uint32_t t = 1000U;
    uint16_t out = 0U;
    for (uint32_t ms = 0; ms < 3000U; ms += dt) {
      t += dt;
      out = m52XTauFuelHook(&cfg, w2ProfileBase(ms), false, kIdleClt, kIdleRpm, t);
    }
    M52_REQUIRE(absInt((int)m52State.xtauLastCorrPct) <= 1);
    M52_REQUIRE(absInt((int)out - 2000) <= 3);
    if (k == 0) { refPuddle = m52State.xtauPuddle_us; M52_REQUIRE(refPuddle > 100); }
    M52_REQUIRE(absInt((int)(m52State.xtauPuddle_us - refPuddle)) * 100 <= refPuddle);   // within 1 %
  }

  // Loop faster than 1 kHz (F1 + W2-I2): 3 extra PW() calls inside every millisecond must not move
  // the film at all -> identical (P, rem) trajectory to exactly one call per millisecond, and every
  // extra call returns the fully corrected pulse width.
  const M52XTauParams p = xtauParamsAt(cfg, kIdleClt, kIdleRpm);
  enum { kMs = 3000 };
  static int32_t refP[kMs];
  static int16_t refR[kMs];
  for (int pass = 0; pass < 2; pass++) {
    m52AdvInit();
    uint32_t t = 1000U;
    for (uint32_t ms = 0; ms < (uint32_t)kMs; ms++) {
      t++;
      const uint32_t base = w2ProfileBase(ms);
      (void)m52XTauFuelHook(&cfg, base, false, kIdleClt, kIdleRpm, t);
      if (pass == 1) {
        for (int rep = 0; rep < 3; rep++) {
          const uint16_t again = m52XTauFuelHook(&cfg, base, false, kIdleClt, kIdleRpm, t);
          if (base == 0U) {
            M52_REQUIRE(again == 0U);
          } else {
            M52_REQUIRE((int32_t)again == expectFuelled(cfg, p, (int32_t)base, m52State.xtauPuddle_us).reqInj);
          }
        }
        M52_REQUIRE(m52State.xtauPuddle_us == refP[ms] && m52State.xtauRemNum == refR[ms]);
      } else {
        refP[ms] = m52State.xtauPuddle_us;
        refR[ms] = m52State.xtauRemNum;
      }
    }
  }
  std::cout << "[PASS] w02 W2-T4: same film for dt = 1/2/5/10 ms (<= 1 %) and for 1 vs 4 PW() calls per millisecond.\n";
}

// --- W2-T5 / W2-T6: F1 -- dt == 0 returns the corrected PW without integrating the film ----------
static void testW2SameMillisecondCalls() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const M52XTauParams p = xtauParamsAt(cfg, kIdleClt, kIdleRpm);
  m52AdvInit();
  uint32_t t = 1000U;
  for (uint32_t i = 0; i < 3000U; i++) { t++; (void)m52XTauFuelHook(&cfg, 2000U, false, kIdleClt, kIdleRpm, t); }
  uint16_t out = 0U;
  for (uint32_t i = 0; i < 100U; i++) {             // tip-in: 100 fuelled calls with a live correction
    t++;
    out = m52XTauFuelHook(&cfg, 4000U, false, kIdleClt, kIdleRpm, t);
    M52_REQUIRE((int)m52State.xtauLastCorrPct >= 2);
  }
  while (m52State.xtauRemNum == 0) {                // make sure a remainder is pending
    t++;
    out = m52XTauFuelHook(&cfg, 4000U, false, kIdleClt, kIdleRpm, t);
    M52_REQUIRE((int)m52State.xtauLastCorrPct >= 2);
  }
  M52_REQUIRE(out > 4000U);

  // W2-T5: dt == 0 (same millis()) -> corrected value from the current film, film untouched.
  const struct m52_adv_state_t film = m52State;
  const M52XTauExpect e = expectFuelled(cfg, p, 4000, film.xtauPuddle_us);
  const uint16_t same1 = m52ApplyXTau(&cfg, 4000U, kIdleClt, kIdleRpm, t);
  M52_REQUIRE(same1 != 4000U);                                          // F1: never the raw base
  M52_REQUIRE((int32_t)same1 == e.reqInj);
  M52_REQUIRE(same1 >= xtauLowerLim(cfg, 4000U) && same1 <= xtauUpperLim(cfg, 4000U));
  M52_REQUIRE(xtauActiveFlag() && (int)m52State.xtauLastCorrPct >= 2);
  M52_REQUIRE(m52State.xtauPuddle_us == film.xtauPuddle_us && m52State.xtauRemNum == film.xtauRemNum &&
              m52State.xtauLastMs == film.xtauLastMs);
  const struct m52_adv_state_t after1 = m52State;
  M52_REQUIRE(m52XTauFuelHook(&cfg, 4000U, false, kIdleClt, kIdleRpm, t) == same1);   // idempotent
  M52_REQUIRE(xtauStateEqual(after1, m52State));

  // Base changing inside the same millisecond: correction follows the new base, film still untouched.
  const uint16_t same2 = m52XTauFuelHook(&cfg, 3000U, false, kIdleClt, kIdleRpm, t);
  M52_REQUIRE((int32_t)same2 == expectFuelled(cfg, p, 3000, film.xtauPuddle_us).reqInj);
  M52_REQUIRE(m52State.xtauPuddle_us == film.xtauPuddle_us && m52State.xtauRemNum == film.xtauRemNum &&
              m52State.xtauLastMs == film.xtauLastMs);

  // W2-T6: dry branch with dt == 0 -> 0, no decay, timestamp kept, remainder dropped, telemetry 0.
  M52_REQUIRE(film.xtauRemNum != 0);
  M52_REQUIRE(m52XTauFuelHook(&cfg, 0U, false, kIdleClt, kIdleRpm, t) == 0U);
  M52_REQUIRE(m52State.xtauPuddle_us == film.xtauPuddle_us && m52State.xtauLastMs == film.xtauLastMs);
  M52_REQUIRE(m52State.xtauRemNum == 0);
  M52_REQUIRE(m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
  // ... same for a masked cut inside the same millisecond (PW keeps base, uncorrected).
  m52State = film;
  M52_REQUIRE(m52XTauFuelHook(&cfg, 4000U, true, kIdleClt, kIdleRpm, t) == 4000U);
  M52_REQUIRE(m52State.xtauPuddle_us == film.xtauPuddle_us && m52State.xtauLastMs == film.xtauLastMs);
  M52_REQUIRE(m52State.xtauRemNum == 0 && m52State.xtauLastCorrPct == 0 && !xtauActiveFlag());
  std::cout << "[PASS] w02 W2-T5/T6 (F1): dt == 0 returns the corrected PW (" << same1
            << " us vs base 4000), idempotent, film not integrated twice.\n";
}

// --- W2-T7: every reset path drops the integrator remainder (W2-I1 / W2-I5) ----------------------
static void seedLiveFilm(int32_t puddle, int16_t rem, uint32_t lastMs) {
  m52AdvInit();
  m52State.xtauPuddle_us = puddle;
  m52State.xtauRemNum    = rem;
  m52State.xtauLastMs    = lastMs;
}

static void testW2RemainderResetPaths() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();

  // m52AdvInit()
  m52State.xtauRemNum = 123;
  m52AdvInit();
  M52_REQUIRE(m52State.xtauRemNum == 0);

  // Bypass paths are covered with a dirty remainder by testHookBypassIsTransparent() (seed rem = 123).

  // Invalid X / tau from the tables (X == 0, X > 80, tau == 0): film and remainder dropped.
  const struct m52_adv_config_t badCfgs[3] = { makeFlatXTauCfg(0U, 40U, 100U), makeFlatXTauCfg(81U, 40U, 100U),
                                               makeFlatXTauCfg(30U, 0U, 100U) };
  for (int i = 0; i < 3; i++) {
    for (int sameMs = 0; sameMs < 2; sameMs++) {
      seedLiveFilm(5000L, 123, 2000U);
      M52_REQUIRE(m52XTauFuelHook(&badCfgs[i], 3000U, false, kHotClt, kMidRpm, sameMs ? 2000U : 2001U) == 3000U);
      M52_REQUIRE(m52State.xtauPuddle_us == 0 && m52State.xtauRemNum == 0 && !xtauActiveFlag());
    }
  }

  // Dry branch (DFCO and masked cut), dt > 0 and dt == 0.
  for (int masked = 0; masked < 2; masked++) {
    for (int sameMs = 0; sameMs < 2; sameMs++) {
      seedLiveFilm(5000L, -77, 2000U);
      (void)m52XTauFuelHook(&cfg, masked ? 3000U : 0U, masked != 0, kHotClt, kMidRpm, sameMs ? 2000U : 2001U);
      M52_REQUIRE(m52State.xtauRemNum == 0);
      M52_REQUIRE(sameMs ? (m52State.xtauPuddle_us == 5000L) : (m52State.xtauPuddle_us < 5000L));
    }
  }

  // firstStart (very first call and re-sync after a > 500 ms gap): a stale remainder is not carried.
  static const uint32_t lastMsCases[2] = { 0U, 2000U };
  for (int i = 0; i < 2; i++) {
    seedLiveFilm(5000L, 0, lastMsCases[i]);
    const uint16_t outClean = m52XTauFuelHook(&cfg, 3000U, false, kHotClt, kMidRpm, 2601U);
    const struct m52_adv_state_t clean = m52State;
    seedLiveFilm(5000L, 123, lastMsCases[i]);
    M52_REQUIRE(m52XTauFuelHook(&cfg, 3000U, false, kHotClt, kMidRpm, 2601U) == outClean);
    M52_REQUIRE(xtauStateEqual(clean, m52State));
    M52_REQUIRE(absInt((int)m52State.xtauRemNum) < 48);
  }
  // ... whereas inside a normal step the remainder IS carried (otherwise the dead-band is back).
  seedLiveFilm(5000L, 0, 2000U);
  (void)m52XTauFuelHook(&cfg, 3000U, false, kHotClt, kMidRpm, 2001U);
  const struct m52_adv_state_t noRem = m52State;
  seedLiveFilm(5000L, 40, 2000U);
  (void)m52XTauFuelHook(&cfg, 3000U, false, kHotClt, kMidRpm, 2001U);
  M52_REQUIRE(!xtauStateEqual(noRem, m52State));

  // Puddle clamp at 0: tiny base, huge evaporation over dt > tau.
  const struct m52_adv_config_t tau30 = makeFlatXTauCfg(30U, 3U, 100U);
  seedLiveFilm(100000L, 123, 2000U);
  M52_REQUIRE(m52XTauFuelHook(&tau30, 1U, false, kHotClt, kMidRpm, 2400U) == 0U);
  M52_REQUIRE(m52State.xtauPuddle_us == 0 && m52State.xtauRemNum == 0);

  // Puddle clamp at 6e6: maximum deposit on a saturated film.
  struct m52_adv_config_t wet = makeFlatXTauCfg(80U, 255U, 255U);
  wet.xtauMaxAddPct = 255U;
  seedLiveFilm(kPuddleMax - 10L, -123, 2000U);
  M52_REQUIRE(m52XTauFuelHook(&wet, 65000U, false, kHotClt, 8000U, 2500U) == 65000U);
  M52_REQUIRE(m52State.xtauPuddle_us == kPuddleMax && m52State.xtauRemNum == 0);
  std::cout << "[PASS] w02 W2-T7: remainder dropped by init / invalid X-tau / dry branch / firstStart / puddle clamps.\n";
}

static void runW02DeadbandSuite() {
  testW2NoDeadBandResidual();
  testW2ExactConservation();
  testW2LoopPeriodIndependence();
  testW2SameMillisecondCalls();
  testW2RemainderResetPaths();
}

static void runXTauDfcoHookSuite() {
  testHookDfcoDryOutAndTipIn();
  testHookB1Regression();
  testHookMaskedCutDriesLikeDfco();
  testHookRevLimiterFuelOnly();
  testHookBypassIsTransparent();
  testHookDryBranchOverflow();
  testHookNoCutEquivalence();
  testHookCranking();
  testHookWidthAndClamps();
  testPwTailContract();
  testHookPlacementInFirmwareSources();
  testHookFuzz();
}

int main() {
  assert(sizeof(struct m52_adv_config_t) == 94);
  std::cout << "[PASS] sizeof(m52_adv_config_t) == " << sizeof(struct m52_adv_config_t)
            << " bytes, sizeof(m52_adv_state_t) == " << sizeof(struct m52_adv_state_t) << " bytes\n";

  // 1) Zeroed EEPROM safety
  m52AdvInit();
  struct m52_adv_config_t zeroCfg = {};
  assert(m52ProcessTPS(&zeroCfg, 240, 14) == 14);
  assert(m52UseItbForIgnAndVvt(&zeroCfg) == false);
  assert(m52CalcChargeTemp(&zeroCfg, 55, 90, 800, 35) == 55);
  assert(m52ApplyXTau(&zeroCfg, 3500, 85, 2000, 1000) == 3500);
  assert(m52EgoStepAllowed(&zeroCfg, 800, 1000) == true);
  assert(m52GetEffectiveSoftRevLim(&zeroCfg, 6600) == 6600);
  assert(m52EvalHardRevCut(&zeroCfg, 6799, 6800) == false);
  assert(m52EvalHardRevCut(&zeroCfg, 6800, 6800) == true);
  std::cout << "[PASS] Zeroed EEPROM is 100% transparent/bypassed.\n";

  // 2) Core v2 checks
  m52AdvInit();
  struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  assert(m52UseItbForIgnAndVvt(&cfg) == true);
  assert(m52ProcessTPS(&cfg, 230, 10) == 36);
  for (int i = 0; i < 5; i++) { m52ProcessTPS(&cfg, 255, 0); }
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0);
  assert(m52CalcITBLoad(&cfg, 65, 92, 2500, 0) == 70);
  for (int i = 0; i < 6; i++) { m52ProcessTPS(&cfg, 220, 10); }
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0);

  assert(m52CalcITBLoad(&cfg, 34, 92, 800, 0) == 20);
  assert(m52CalcITBLoad(&cfg, 82, 92, 2500, 18) == 50);
  assert(m52CalcITBLoad(&cfg, 92, 92, 5500, 200) == 100);
  assert(m52CalcChargeTemp(&cfg, 55, 90, 800, 22) == 69);
  assert(m52CalcChargeTemp(&cfg, 35, 90, 6500, 98) == 35);

  m52AdvInit();
  assert(m52ApplyXTau(&cfg, 3000, 80, 2500, 1000) >= 2950);
  assert(m52ApplyXTau(&cfg, 6000, 80, 2500, 1020) > 6600);
  for (uint32_t t = 1040; t <= 3000; t += 20) { m52ApplyXTau(&cfg, 6000, 80, 2500, t); }
  assert(m52ApplyXTau(&cfg, 2500, 80, 2500, 3020) < 2400);

  // Stress test 32-bit X-Tau: high PW (22000 us), cold CLT (10 C), low RPM (800 RPM), large dtMs (450 ms)
  m52AdvInit();
  uint16_t stressFirst = m52ApplyXTau(&cfg, 22000, 10, 800, 1000);
  assert(stressFirst >= 14000 && stressFirst <= 40000);
  assert(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= 6000000L);
  uint16_t stressStep = m52ApplyXTau(&cfg, 22000, 10, 800, 1450);
  assert(stressStep >= 14000 && stressStep <= 40000);
  assert(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= 6000000L);

  // 3) NEW v3 Catalyst-Safe Rev Limiter Fine Soft (6650) + Hard Hysteresis (6800 -> 6680)
  m52AdvInit();
  uint16_t effSoft = m52GetEffectiveSoftRevLim(&cfg, 6600);
  assert(effSoft == 6650);
  assert(m52EvalHardRevCut(&cfg, 6750, 6800) == false); // Rising below 6800 -> no cut
  assert(m52EvalHardRevCut(&cfg, 6800, 6800) == true);  // Hits 6800 -> Hard Fuel Cut latched!
  assert((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) != 0);
  assert(m52EvalHardRevCut(&cfg, 6720, 6800) == true);  // Still > 6680 -> stays latched!
  assert(m52EvalHardRevCut(&cfg, 6681, 6800) == true);  // Still > 6680 -> stays latched!
  assert(m52EvalHardRevCut(&cfg, 6680, 6800) == false); // Drops to 6680 -> clean release!
  assert((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) == 0);
  std::cout << "[PASS] Catalyst-Safe Rev Limiter: Soft=" << effSoft
            << " RPM, Hard=6800 RPM, Hysteresis=120 RPM (releases <= 6680 RPM).\n";

  // 4) ISO 26262 FMEA: Erased 0xFF EEPROM + NULL pointer fail-safe bypass
  m52AdvInit();
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  assert(m52UseItbForFuel(NULL) == false);
  assert(m52UseItbForFuel(&ffCfg) == false);
  assert(m52UseItbForIgnAndVvt(&ffCfg) == false);
  assert(m52RevHystEnabled(&ffCfg) == false);
  assert(m52ProcessTPS(&ffCfg, 240, 24) == 24);
  assert(m52ProcessTPS(NULL, 240, 24) == 24);
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0);
  assert(m52CalcITBLoad(&ffCfg, 46, 92, 2500, 30) == 50);
  assert(m52CalcChargeTemp(&ffCfg, 42, 90, 800, 25) == 42);
  assert(m52ApplyXTau(&ffCfg, 3800, 85, 2200, 1000) == 3800);
  assert(m52EgoStepAllowed(&ffCfg, 1200, 1000) == true);
  assert(m52GetEffectiveSoftRevLim(&ffCfg, 6600) == 6600);
  assert(m52EvalHardRevCut(&ffCfg, 6799, 6800) == false);
  assert(m52EvalHardRevCut(&ffCfg, 6800, 6800) == true);
  assert(m52EvalHardRevCut(&ffCfg, 6750, 6800) == false);
  std::cout << "[PASS] ISO 26262 FMEA: 0xFF erased EEPROM & NULL pointer 100% transparent/fail-safe.\n";

  // 5) Inverted BMW TPS bounds + Fault injection (tpsMin=240, tpsMax=45, minAdc=15, maxAdc=252)
  m52AdvInit();
  cfg.tpsFailMinAdc = 15;
  cfg.tpsFailMaxAdc = 252;
  assert(m52ProcessTPS(&cfg, 240, 0) == 0);
  assert(m52ProcessTPS(&cfg, 45, 200) == 200);
  assert(m52ProcessTPS(&cfg, 252, 0) == 0);
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0);
  for (int i = 0; i < 5; i++) { m52ProcessTPS(&cfg, 254, 0); }
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0);
  for (int i = 0; i < 5; i++) { m52ProcessTPS(&cfg, 240, 0); }
  assert((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0);

  // 6) uint32_t millis() 49.7-day rollover + DFCO wall drying + extreme bounds
  m52AdvInit();
  m52ApplyXTau(&cfg, 4500, 80, 3000, 0xFFFFFFF0UL);
  assert(m52ApplyXTau(&cfg, 6500, 80, 3000, 0x00000010UL) > 6600); // Wraparound dtMs == 32 ms
  int32_t beforeDry = m52State.xtauPuddle_us;
  assert(beforeDry > 0);
  for (uint32_t t = 50; t <= 1050; t += 20) {
    assert(m52ApplyXTau(&cfg, 0, 80, 2800, t) == 0U); // DFCO fuel cut dries puddle cleanly
  }
  assert(m52State.xtauPuddle_us < beforeDry);
  assert((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) == 0);
  // Post-DFCO tip-in must enrich meaningfully because puddle dried during DFCO
  assert(m52ApplyXTau(&cfg, 6000, 80, 2800, 1070) > 6300);

  // Extremes: cold -20 C, 400 RPM, max 65000 us PW
  m52AdvInit();
  uint16_t maxPwOut = m52ApplyXTau(&cfg, 65000, -20, 400, 100);
  assert(maxPwOut <= 65000 && m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= 6000000L);

  // EGO transport delay millis() wraparound
  m52AdvInit();
  assert(m52EgoStepAllowed(&cfg, 1000, 0xFFFFFF00UL) == true); // Initial step syncs egoLastStepMs
  assert(m52EgoStepAllowed(&cfg, 800, 0xFFFFFF80UL) == false); // 128 ms < 480 ms
  assert(m52EgoStepAllowed(&cfg, 800, 0x00000100UL) == true);  // 512 ms >= 480 ms across rollover

  // Engine stall while hard rev cut is latched must release cleanly
  assert(m52EvalHardRevCut(&cfg, 6850, 6800) == true);
  assert(m52EvalHardRevCut(&cfg, 0, 6800) == false);
  assert((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) == 0);
  std::cout << "[PASS] Rollover (millis 32-bit wrap), DFCO wall dry-out, stall-unlatch & TPS faults.\n";

  // 7) Deterministic 10,000-iteration fuzz loop under UBSan (-fsanitize=undefined)
  m52AdvInit();
  uint32_t rng = 0x52B28136UL;
  uint32_t nowMs = 1000UL;
  for (int iter = 0; iter < 10000; iter++) {
    rng = rng * 1664525UL + 1013904223UL;
    uint16_t rpm = (uint16_t)((rng >> 16) % 7500U);
    uint16_t mapKpa = (uint16_t)(15U + ((rng >> 8) % 100U));
    uint16_t baroKpa = (uint16_t)(70U + ((rng >> 20) % 40U));
    uint8_t rawAdc = (uint8_t)(rng & 0xFFU);
    uint8_t linTps = (uint8_t)((rng >> 12) % 201U);
    int16_t cltC = (int16_t)(-20 + (int16_t)((rng >> 4) % 145U));
    int16_t iatC = (int16_t)(-10 + (int16_t)((rng >> 9) % 110U));
    uint16_t basePw = (uint16_t)((rng % 30000U));
    nowMs += (uint32_t)(1U + ((rng >> 24) % 45U));

    uint8_t tpsOut = m52ProcessTPS(&cfg, rawAdc, linTps);
    uint8_t itbLoad = m52CalcITBLoad(&cfg, mapKpa, baroKpa, rpm, tpsOut);
    int16_t ct = m52CalcChargeTemp(&cfg, iatC, cltC, rpm, itbLoad);
    uint16_t xtauPw = m52ApplyXTau(&cfg, basePw, cltC, rpm, nowMs);
    bool egoOk = m52EgoStepAllowed(&cfg, rpm, nowMs);
    uint16_t soft = m52GetEffectiveSoftRevLim(&cfg, 6600);
    bool hard = m52EvalHardRevCut(&cfg, rpm, 6800);
    (void)egoOk;
    assert(tpsOut <= 200U);
    assert(itbLoad <= 100U);
    assert(ct >= -40 && ct <= 150);
    assert(xtauPw <= 65000U);
    assert(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= 6000000L);
    assert(soft == 6650U);
    if (rpm >= 6800U) { assert(hard == true); }
    if (rpm <= 6680U) { assert(hard == false); }
  }
  std::cout << "[PASS] 10,000-iteration fuzz & boundary stress test passed (0 UBSan issues).\n";

  // 8) xtau_dfco_hook: m52XTauFuelHook() in DFCO / Hard Fuel Cut / tip-in / cranking / bypass
  runXTauDfcoHookSuite();

  // 9) w02_xtau_deadband_perf: integrator remainder (F5) + corrected PW on dt == 0 (F1)
  runW02DeadbandSuite();

  std::cout << "\nALL v3 TESTS PASSED SUCCESSFULLY!\n";
  return 0;
}
