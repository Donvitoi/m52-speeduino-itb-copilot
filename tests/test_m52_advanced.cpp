#include <iostream>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>
#include <set>
#include <cstddef>
#include <dirent.h>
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

// =============================================================================================
// w03_tps_baro_sensors suite -- docs/specs/w03_tps_baro_sensors.md section 7.1 (W3-T1..T16)
// =============================================================================================

static bool tpsFaultFlag() { return (m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U; }

static uint8_t nlOf(const struct m52_adv_config_t &cfg, uint8_t lin) {
  return m52InterpU8(lin, cfg.nlTpsRawBins, cfg.nlTpsOutVals, 8U);
}

static struct m52_adv_config_t makeTpsCfg(bool nlOn, uint8_t minAdc, uint8_t maxAdc, uint8_t fallback) {
  struct m52_adv_config_t c = makeDefaultM52Cfg();     // failsafe ON
  if (!nlOn) { c.m52AdvFlags = (uint8_t)(c.m52AdvFlags & (uint8_t)(~M52_FLAG_NL_TPS)); }
  c.tpsFailMinAdc = minAdc;
  c.tpsFailMaxAdc = maxAdc;
  c.tpsFailFallbackPct = fallback;
  return c;
}

// m52ProcessTPS() may only touch the TPS fields + the TPS_FAULT bit.
static bool nonTpsStateEqual(const struct m52_adv_state_t &a, const struct m52_adv_state_t &b) {
  const uint8_t otherBits = (uint8_t)(~M52_STAT_TPS_FAULT);
  return (a.xtauPuddle_us == b.xtauPuddle_us) && (a.xtauLastMs == b.xtauLastMs) &&
         (a.xtauRemNum == b.xtauRemNum) && (a.xtauLastCorrPct == b.xtauLastCorrPct) &&
         (a.egoLastStepMs == b.egoLastStepMs) && (a.chargeTempC == b.chargeTempC) &&
         (a.itbLoad == b.itbLoad) && (a.revHardLatched == b.revHardLatched) &&
         ((a.statusFlags & otherBits) == (b.statusFlags & otherBits));
}

// One m52ProcessTPS() call with every always-true invariant checked (W3-I1, W3-I2, W3-T13).
static uint8_t tpsStep(const struct m52_adv_config_t *cfg, uint8_t raw, uint8_t lin) {
  const struct m52_adv_state_t before = m52State;
  const uint8_t out = m52ProcessTPS(cfg, raw, lin);
  M52_REQUIRE(out <= 200U);                                               // W3-I1
  M52_REQUIRE(out == m52State.nlTpsPct2);
  M52_REQUIRE(m52State.tpsFaultCounter <= 20U);
  M52_REQUIRE(!tpsFaultFlag() || (m52State.tpsFaultCounter >= 1U));
  M52_REQUIRE(nonTpsStateEqual(before, m52State));
  if (!m52TpsRawPlausible(cfg, raw) || tpsFaultFlag()) {
    const int delta = (int)out - (int)before.nlTpsPct2;
    M52_REQUIRE(delta >= -1 && delta <= 1);                               // W3-I2
    M52_REQUIRE(((30 * ((delta < 0) ? -delta : delta)) / 2) <= 15);       // W3-T13: tpsDOT <= 15 %/s < taeThresh
  }
  return out;
}

// Pre-w03 (HEAD fe15215) m52ProcessTPS(), kept as regression oracle.
struct M52LegacyTps {
  uint8_t counter;
  bool    fault;
};

static uint8_t legacyProcessTps(const struct m52_adv_config_t &cfg, M52LegacyTps &st, uint8_t adc, uint8_t lin) {
  uint8_t out = lin;
  if ((cfg.m52AdvFlags & M52_FLAG_TPS_FAILSAFE) != 0U) {
    if (cfg.tpsFailMaxAdc > cfg.tpsFailMinAdc) {
      if ((adc < cfg.tpsFailMinAdc) || (adc > cfg.tpsFailMaxAdc)) {
        if (st.counter < 20U) { st.counter++; }
        if (st.counter >= 5U) {
          st.fault = true;
          if (cfg.tpsFailFallbackPct > 0U) { out = cfg.tpsFailFallbackPct; }
        }
      } else {
        if (st.counter > 0U) { st.counter--; }
        if (st.counter == 0U) { st.fault = false; }
      }
    }
  } else {
    st.counter = 0U;
    st.fault = false;
  }
  if (((cfg.m52AdvFlags & M52_FLAG_NL_TPS) != 0U) && !st.fault && (cfg.nlTpsRawBins[7] > cfg.nlTpsRawBins[0])) {
    out = nlOf(cfg, out);
  }
  return (out > 200U) ? (uint8_t)200U : out;
}

// Independent model of the w03 algorithm written from the spec text (3.2c), for differential fuzzing.
struct M52RefTps {
  uint8_t counter;
  bool    fault;
  uint8_t out;
};

static uint8_t refTpsStep(const struct m52_adv_config_t *c, M52RefTps &s, uint8_t raw, uint8_t linIn) {
  const uint8_t lin = (linIn > 200U) ? (uint8_t)200U : linIn;
  const bool erased = (c == NULL) ||
                      ((c->m52AdvFlags == 0xFFU) && (c->revSoftFine10Rpm == 0xFFU) && (c->revHardHyst10Rpm == 0xFFU));
  if (erased) {
    s.counter = 0U; s.fault = false; s.out = lin;
    return lin;
  }
  const bool armed = ((c->m52AdvFlags & M52_FLAG_TPS_FAILSAFE) != 0U) && (c->tpsFailMaxAdc > c->tpsFailMinAdc);
  const bool bad = armed && ((raw < c->tpsFailMinAdc) || (raw > c->tpsFailMaxAdc));
  if (!armed) {
    s.counter = 0U; s.fault = false;
  } else if (bad) {
    if (s.counter < 20U) { s.counter++; }
    if (s.counter >= 5U) { s.fault = true; }
  } else {
    if (s.counter > 0U) { s.counter--; }
    if (s.counter == 0U) { s.fault = false; }
  }
  int out;
  if (s.fault) {
    int target = (c->tpsFailFallbackPct > 0U) ? (int)c->tpsFailFallbackPct : 6;
    if (target > 200) { target = 200; }
    out = (int)s.out;
    if (out < target) { out++; } else if (out > target) { out--; }
  } else if (bad) {
    out = (int)s.out;
  } else if (((c->m52AdvFlags & M52_FLAG_NL_TPS) != 0U) && (c->nlTpsRawBins[7] > c->nlTpsRawBins[0])) {
    out = (int)m52InterpU8(lin, c->nlTpsRawBins, c->nlTpsOutVals, 8U);     // no hysteresis (Rev. A1)
  } else {
    out = (int)lin;
  }
  if (out > 200) { out = 200; }
  s.out = (uint8_t)out;
  return s.out;
}

// --- W3-T1 / W3-T11 (W3-I6): plausible samples, no latched fault -> identical to HEAD; bypass ------
static void testW3NormalSweepAndBypass() {
  static const uint8_t windows[2][2] = { { 15U, 252U }, { 20U, 250U } };
  for (int w = 0; w < 2; w++) {
    for (int nl = 0; nl < 2; nl++) {
      const struct m52_adv_config_t cfg = makeTpsCfg(nl != 0, windows[w][0], windows[w][1], 0U);
      M52LegacyTps legacy = { 0U, false };
      m52AdvInit();
      // W3-T1: 0 -> 200 -> 0 in 1-count and 2-count steps (inverted sensor: ADC 240 .. 45, in window)
      for (int stepSize = 1; stepSize <= 2; stepSize++) {
        const int n = 200 / stepSize;
        for (int i = 0; i <= (2 * n); i++) {
          const uint8_t lin = (uint8_t)(stepSize * ((i <= n) ? i : ((2 * n) - i)));
          const uint8_t raw = (uint8_t)(240U - (((uint16_t)lin * 195U) / 200U));
          const uint8_t out = tpsStep(&cfg, raw, lin);
          M52_REQUIRE(out == legacyProcessTps(cfg, legacy, raw, lin));
          M52_REQUIRE(out == ((nl != 0) ? nlOf(cfg, lin) : lin));
          M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());
        }
      }
      // 1-count jitter 0/1, 1/2, 199/200: NO hysteresis (Rev. A1) -> every sample is published exactly
      // as on HEAD, so a steady linear TPS can never carry a path-dependent offset.
      static const uint8_t jitterLow[3] = { 0U, 1U, 199U };
      for (int j = 0; j < 3; j++) {
        for (int i = 0; i < 100; i++) {
          const uint8_t lin = (uint8_t)(jitterLow[j] + (uint8_t)(i % 2));
          const uint8_t out = tpsStep(&cfg, 150U, lin);
          M52_REQUIRE(out == legacyProcessTps(cfg, legacy, 150U, lin));
          M52_REQUIRE(out == ((nl != 0) ? nlOf(cfg, lin) : lin));
        }
      }
      // Regression of the rev. 0 defect (board #37): closing 4 -> 3 -> 2 -> 1 and resting at 1 count must
      // publish NL(1), not NL(2) (which doubled the idle ITB load for 78 s in the street-log replay).
      static const uint8_t closing[4] = { 4U, 3U, 2U, 1U };
      for (int i = 0; i < 4; i++) { (void)tpsStep(&cfg, 150U, closing[i]); (void)legacyProcessTps(cfg, legacy, 150U, closing[i]); }
      for (int i = 0; i < 50; i++) {
        M52_REQUIRE(tpsStep(&cfg, 150U, 1U) == ((nl != 0) ? nlOf(cfg, 1U) : 1U));
      }
      // Random walk incl. large jumps and lin > 200: still bit-identical to HEAD.
      uint32_t rng = 0x4E4C7501UL + (uint32_t)(w * 2 + nl);
      int lin = 0;
      for (int i = 0; i < 20000; i++) {
        rng = rng * 1664525UL + 1013904223UL;
        const int step = (int)((rng >> 28) % 7U) - 3;
        lin += (((rng >> 20) & 0x3FU) == 0U) ? (step * 30) : step;
        if (lin < 0) { lin = 0; }
        if (lin > 255) { lin = 255; }
        const uint8_t raw = (uint8_t)(windows[w][0] + ((rng >> 8) % (uint32_t)(windows[w][1] - windows[w][0] + 1U)));
        const uint8_t out = tpsStep(&cfg, raw, (uint8_t)lin);
        M52_REQUIRE(out == legacyProcessTps(cfg, legacy, raw, (uint8_t)lin));
        M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());
      }
    }
  }
  const struct m52_adv_config_t nlCfg = makeTpsCfg(true, 15U, 252U, 0U);
  M52_REQUIRE(nlOf(nlCfg, 1U) == 4U && nlOf(nlCfg, 2U) == 8U);        // 4x NL gain near closed throttle

  // W3-T11: EEPROM 0x00 / 0xFF / NULL -> out == min(lin, 200), counter 0, flag clear.
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  const struct m52_adv_config_t *bypass[3] = { &zeroCfg, &ffCfg, NULL };
  for (int b = 0; b < 3; b++) {
    for (int lin = 0; lin <= 255; lin++) {
      for (int raw = 0; raw <= 255; raw += 51) {
        struct m52_adv_state_t seed;
        seedDirtyState(seed);
        const uint8_t expect = (lin > 200) ? (uint8_t)200U : (uint8_t)lin;
        M52_REQUIRE(m52TpsRawPlausible(bypass[b], (uint8_t)raw));
        M52_REQUIRE(tpsStep(bypass[b], (uint8_t)raw, (uint8_t)lin) == expect);
        M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());
      }
    }
  }

  // Failsafe OFF (NL on and off): identical to HEAD for ANY raw / lin input.
  for (int nl = 0; nl < 2; nl++) {
    struct m52_adv_config_t cfg = makeTpsCfg(nl != 0, 15U, 252U, 0U);
    cfg.m52AdvFlags = (uint8_t)(cfg.m52AdvFlags & (uint8_t)(~M52_FLAG_TPS_FAILSAFE));
    M52LegacyTps legacy = { 0U, false };
    m52AdvInit();
    uint32_t rng = 0x7B50FF01UL + (uint32_t)nl;
    for (int i = 0; i < 5000; i++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint8_t lin = (uint8_t)(rng >> 24);
      const uint8_t raw = (uint8_t)(rng >> 16);
      const uint8_t out = tpsStep(&cfg, raw, lin);
      M52_REQUIRE(out == legacyProcessTps(cfg, legacy, raw, lin));
      M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());
    }
  }

  // NL bins invalid (bins[7] <= bins[0]) -> NL bypassed, linear TPS published.
  struct m52_adv_config_t flat = nlCfg;
  flat.nlTpsRawBins[7] = flat.nlTpsRawBins[0];
  m52AdvInit();
  for (int l = 0; l <= 200; l++) { M52_REQUIRE(tpsStep(&flat, 150U, (uint8_t)l) == (uint8_t)l); }
  std::cout << "[PASS] w03 W3-T1/T11 (W3-I6): plausible samples identical to HEAD fe15215 (1/2-count sweeps, jitter, random walk, NL on/off), bypass transparent.\n";
}

// --- W3-T2 / T3 / T4 / T7 / T8: hard faults -> hold, then 1 count/read slew to limp or fallback --
static void runTpsHardFault(bool nlOn, uint8_t fallback, bool fromWot, uint8_t faultRaw, uint8_t faultLin) {
  const struct m52_adv_config_t cfg = makeTpsCfg(nlOn, 15U, 252U, fallback);
  const uint8_t goodRaw = fromWot ? (uint8_t)45U : (uint8_t)240U;
  const uint8_t goodLin = fromWot ? (uint8_t)200U : (uint8_t)0U;
  const uint8_t start = goodLin;                        // NL(0) == 0 and NL(200) == 200
  int target = (fallback > 0U) ? (int)fallback : (int)M52_TPS_LIMP_PCT2;
  if (target > 200) { target = 200; }

  m52AdvInit();
  for (int i = 0; i < 10; i++) { M52_REQUIRE(tpsStep(&cfg, goodRaw, goodLin) == start); }

  // Pre-debounce: the 4 first bad samples never reach the TPS channel (S2).
  for (int i = 1; i <= 4; i++) {
    M52_REQUIRE(tpsStep(&cfg, faultRaw, faultLin) == start);
    M52_REQUIRE(m52State.tpsFaultCounter == (uint8_t)i && !tpsFaultFlag());
  }
  // 5th bad sample latches the fault; from here exactly 1 count per read towards the target (S3).
  int expect = (int)start;
  for (int i = 5; i <= 260; i++) {
    if (expect < target) { expect++; } else if (expect > target) { expect--; }
    M52_REQUIRE((int)tpsStep(&cfg, faultRaw, faultLin) == expect);
    M52_REQUIRE(tpsFaultFlag());
    M52_REQUIRE(m52State.tpsFaultCounter == (uint8_t)((i < 20) ? i : 20));
  }
  M52_REQUIRE(expect == target);                         // W3-I4: converged exactly

  // W3-T7: recovery. The flag clears exactly when the counter is back to 0 (20 good reads), and only
  // then the real (NL-mapped) TPS is published again.
  const uint8_t backRaw = 150U;
  const uint8_t backLin = 92U;
  for (int i = 1; i <= 19; i++) {
    M52_REQUIRE((int)tpsStep(&cfg, backRaw, backLin) == target);
    M52_REQUIRE(tpsFaultFlag() && m52State.tpsFaultCounter == (uint8_t)(20 - i));
  }
  M52_REQUIRE(tpsStep(&cfg, backRaw, backLin) == (nlOn ? nlOf(cfg, backLin) : backLin));
  M52_REQUIRE(!tpsFaultFlag() && m52State.tpsFaultCounter == 0U);
}

static void testW3HardFaults() {
  for (int nl = 0; nl < 2; nl++) {
    // W3-T2 / T3: short to GND on the inverted sensor (raw 0 -> linear 200 = phantom WOT before w03)
    runTpsHardFault(nl != 0, 0U, false, 0U, 200U);
    runTpsHardFault(nl != 0, 0U, true, 0U, 200U);
    // W3-T4: short to 5 V (raw 255 -> linear 0)
    runTpsHardFault(nl != 0, 0U, false, 255U, 0U);
    runTpsHardFault(nl != 0, 0U, true, 255U, 0U);
    // Just outside the window on both sides (14 and 253 with window 15..252)
    runTpsHardFault(nl != 0, 0U, true, 14U, 200U);
    runTpsHardFault(nl != 0, 0U, false, 253U, 0U);
    // W3-T8: fixed fallback 40 and 255 (clamped to 200)
    runTpsHardFault(nl != 0, 40U, false, 0U, 200U);
    runTpsHardFault(nl != 0, 40U, true, 255U, 0U);
    runTpsHardFault(nl != 0, 255U, false, 0U, 200U);
    runTpsHardFault(nl != 0, 255U, true, 255U, 0U);
  }
  // Limp value sits above the DFCO threshold (2 counts) and far below flood clear (160) / launch (140).
  M52_REQUIRE(M52_TPS_LIMP_PCT2 == 6U);
  std::cout << "[PASS] w03 W3-T2/T3/T4/T7/T8: hard TPS fault holds 4 reads, then slews 1 count/read to limp 3 % / fallback; clean recovery.\n";
}

// --- W3-T5 / W3-T6: spikes and intermittent contact ----------------------------------------------
static void testW3SpikesAndIntermittent() {
  for (int nl = 0; nl < 2; nl++) {
    const struct m52_adv_config_t cfg = makeTpsCfg(nl != 0, 15U, 252U, 0U);
    const uint8_t raw = 180U;
    const uint8_t lin = 60U;                            // 30 % TPS
    const uint8_t steady = (nl != 0) ? nlOf(cfg, lin) : lin;

    // W3-T5: single-sample spike -> output untouched on the spike and after, no flag, counter back to 0.
    m52AdvInit();
    for (int i = 0; i < 10; i++) { M52_REQUIRE(tpsStep(&cfg, raw, lin) == steady); }
    for (int spike = 0; spike < 2; spike++) {
      M52_REQUIRE(tpsStep(&cfg, spike ? (uint8_t)255U : (uint8_t)0U, spike ? (uint8_t)0U : (uint8_t)200U) == steady);
      M52_REQUIRE(m52State.tpsFaultCounter == 1U && !tpsFaultFlag());
      M52_REQUIRE(tpsStep(&cfg, raw, lin) == steady);
      M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());
    }

    // W3-T6a: strict 1:1 bad/good alternation -> up/down counter toggles 1/0, the flag never latches,
    // bad samples are held and good samples are published (the channel never carries a bad value).
    m52AdvInit();
    for (int i = 0; i < 10; i++) { (void)tpsStep(&cfg, raw, lin); }
    for (int i = 0; i < 200; i++) {
      const bool bad = ((i % 2) == 0);
      M52_REQUIRE(tpsStep(&cfg, bad ? (uint8_t)0U : raw, bad ? (uint8_t)200U : lin) == steady);
      M52_REQUIRE(m52State.tpsFaultCounter == (bad ? 1U : 0U) && !tpsFaultFlag());
    }

    // W3-T6b: 50 % bad/good after a 5-sample dropout -> counter never returns to 0, fault stays latched
    // for all 200 reads and the output walks to the limp value 1 count/read and stays there.
    m52AdvInit();
    for (int i = 0; i < 10; i++) { (void)tpsStep(&cfg, raw, lin); }
    for (int i = 0; i < 4; i++) { M52_REQUIRE(tpsStep(&cfg, 0U, 200U) == steady); }
    int expect = (int)steady;
    for (int i = 0; i < 200; i++) {
      const bool bad = ((i % 2) == 0);
      if (expect > (int)M52_TPS_LIMP_PCT2) { expect--; } else if (expect < (int)M52_TPS_LIMP_PCT2) { expect++; }
      M52_REQUIRE((int)tpsStep(&cfg, bad ? (uint8_t)0U : raw, bad ? (uint8_t)200U : lin) == expect);
      M52_REQUIRE(tpsFaultFlag() && m52State.tpsFaultCounter == (bad ? 5U : 4U));
    }
    M52_REQUIRE(expect == (int)M52_TPS_LIMP_PCT2);

    // W3-T6c: bursts of 10 bad / 10 good -> fault set on the 5th bad, cleared on the 10th good; while
    // bad or latched the output never moves more than 1 count per read (checked inside tpsStep()).
    m52AdvInit();
    for (int i = 0; i < 10; i++) { (void)tpsStep(&cfg, raw, lin); }
    for (int i = 0; i < 200; i++) {
      const int phase = i % 20;
      const bool bad = (phase < 10);
      const uint8_t out = tpsStep(&cfg, bad ? (uint8_t)255U : raw, bad ? (uint8_t)0U : lin);
      M52_REQUIRE(tpsFaultFlag() == ((phase >= 4) && (phase <= 18)));
      if (phase == 19) { M52_REQUIRE(out == steady); }
      M52_REQUIRE(out <= steady && out + 15U >= steady);
    }
  }
  std::cout << "[PASS] w03 W3-T5/T6: single spikes invisible; intermittent contact held or latched, never > 1 count/read while bad.\n";
}

// --- W3-T9: live edit invalidating the window (or disabling the failsafe) with the fault latched --
static void testW3WindowInvalidated() {
  for (int mode = 0; mode < 3; mode++) {
    struct m52_adv_config_t cfg = makeTpsCfg(true, 15U, 252U, 0U);
    m52AdvInit();
    for (int i = 0; i < 10; i++) { (void)tpsStep(&cfg, 240U, 0U); }
    for (int i = 0; i < 30; i++) { (void)tpsStep(&cfg, 0U, 200U); }
    M52_REQUIRE(tpsFaultFlag() && m52State.tpsFaultCounter == 20U && m52State.nlTpsPct2 == M52_TPS_LIMP_PCT2);
    if (mode == 0) { cfg.tpsFailMaxAdc = cfg.tpsFailMinAdc; }                // max == min
    if (mode == 1) { cfg.tpsFailMinAdc = 200U; cfg.tpsFailMaxAdc = 100U; }   // max < min
    if (mode == 2) { cfg.m52AdvFlags = (uint8_t)(cfg.m52AdvFlags & (uint8_t)(~M52_FLAG_TPS_FAILSAFE)); }
    M52_REQUIRE(m52TpsRawPlausible(&cfg, 0U) && m52TpsRawPlausible(&cfg, 255U));
    M52_REQUIRE(tpsStep(&cfg, 0U, 60U) == nlOf(cfg, 60U));
    M52_REQUIRE(m52State.tpsFaultCounter == 0U && !tpsFaultFlag());            // S6 / W3-I5
  }
  std::cout << "[PASS] w03 W3-T9: invalid window / failsafe off clears a latched TPS fault (S6).\n";
}

// --- W3-T12: truth table of m52TpsRawPlausible() -------------------------------------------------
static void testW3RawPlausibleTruthTable() {
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t offCfg = makeTpsCfg(true, 15U, 252U, 0U);
  offCfg.m52AdvFlags = (uint8_t)(offCfg.m52AdvFlags & (uint8_t)(~M52_FLAG_TPS_FAILSAFE));
  const struct m52_adv_config_t eqCfg = makeTpsCfg(true, 100U, 100U, 0U);
  const struct m52_adv_config_t invCfg = makeTpsCfg(true, 200U, 100U, 0U);
  const struct m52_adv_config_t *alwaysTrue[6] = { NULL, &zeroCfg, &ffCfg, &offCfg, &eqCfg, &invCfg };
  static const uint8_t windows[4][2] = { { 15U, 252U }, { 20U, 250U }, { 0U, 255U }, { 100U, 101U } };

  for (int raw = 0; raw <= 255; raw++) {
    for (int i = 0; i < 6; i++) { M52_REQUIRE(m52TpsRawPlausible(alwaysTrue[i], (uint8_t)raw)); }
    for (int w = 0; w < 4; w++) {
      const struct m52_adv_config_t cfg = makeTpsCfg((raw & 1) != 0, windows[w][0], windows[w][1], (uint8_t)raw);
      const bool inside = (raw >= (int)windows[w][0]) && (raw <= (int)windows[w][1]);    // inclusive limits
      const struct m52_adv_state_t before = m52State;
      M52_REQUIRE(m52TpsRawPlausible(&cfg, (uint8_t)raw) == inside);
      M52_REQUIRE(nonTpsStateEqual(before, m52State) && (before.nlTpsPct2 == m52State.nlTpsPct2) &&
                  (before.tpsFaultCounter == m52State.tpsFaultCounter) &&
                  (before.statusFlags == m52State.statusFlags));                        // pure, no state
    }
  }
  std::cout << "[PASS] w03 W3-T12: m52TpsRawPlausible truth table (bypass / flag off / invalid window / inclusive limits).\n";
}

// --- readTPS() front end: host mirror of the M52 branch of sensors.cpp (W3-I3, S2, S3, S4) -------
struct M52TpsFrontEnd {
  uint8_t tpsADC;     // currentStatus.tpsADC
  uint8_t tps;        // currentStatus.TPS
};

static uint8_t lowPass8(uint8_t input, uint8_t alpha, uint8_t prior) {
  return (uint8_t)((((uint32_t)input * (256U - (uint32_t)alpha)) + ((uint32_t)prior * (uint32_t)alpha)) / 256U);
}

// Linear mapping of readTPS() for the real tune: tpsMin 240 / tpsMax 45 (reversed branch).
static uint8_t linFromInvertedAdc(uint8_t adc) {
  int v = 255 - (int)adc;
  if (v < 15) { v = 15; }
  if (v > 210) { v = 210; }
  return (uint8_t)(((v - 15) * 200) / 195);
}

static uint8_t readTpsMirror(const struct m52_adv_config_t *cfg, M52TpsFrontEnd &fe, uint8_t raw,
                             bool useFilter, uint8_t alpha) {
  if (m52TpsRawPlausible(cfg, raw)) {
    if (useFilter && (m52State.tpsFaultCounter == 0U)) { fe.tpsADC = lowPass8(raw, alpha, fe.tpsADC); }
    else { fe.tpsADC = raw; }
  }
  fe.tps = tpsStep(cfg, raw, linFromInvertedAdc(fe.tpsADC));
  return fe.tps;
}

// HEAD fe15215 front end: every sample enters the filter, the FILTERED ADC feeds the old failsafe.
static uint8_t readTpsLegacy(const struct m52_adv_config_t &cfg, M52LegacyTps &st, M52TpsFrontEnd &fe,
                             uint8_t raw, uint8_t alpha) {
  fe.tpsADC = lowPass8(raw, alpha, fe.tpsADC);
  fe.tps = legacyProcessTps(cfg, st, fe.tpsADC, linFromInvertedAdc(fe.tpsADC));
  return fe.tps;
}

static void testW3ReadTpsFrontEnd() {
  static const uint8_t alphas[5] = { 0U, 8U, 50U, 128U, 240U };
  const struct m52_adv_config_t cfg = makeTpsCfg(true, 15U, 252U, 0U);
  uint8_t legacyWorst = 0U;

  for (int a = 0; a < 5; a++) {
    const uint8_t alpha = alphas[a];

    // S2 / S3: idle, then TPS signal shorted to GND on the inverted sensor.
    m52AdvInit();
    M52TpsFrontEnd fe = { 240U, 0U };
    M52TpsFrontEnd feOld = { 240U, 0U };
    M52LegacyTps old = { 0U, false };
    for (int i = 0; i < 300; i++) {
      M52_REQUIRE(readTpsMirror(&cfg, fe, 240U, true, alpha) == 0U);
      (void)readTpsLegacy(cfg, old, feOld, 240U, alpha);
    }
    uint8_t newMax = 0U;
    uint8_t oldMax = 0U;
    for (int i = 0; i < 300; i++) {
      const uint8_t t = readTpsMirror(&cfg, fe, 0U, true, alpha);
      M52_REQUIRE(fe.tpsADC == 240U);                                    // W3-I3: filter never fed
      if (t > newMax) { newMax = t; }
      const uint8_t tOld = readTpsLegacy(cfg, old, feOld, 0U, alpha);
      if (tOld > oldMax) { oldMax = tOld; }
    }
    M52_REQUIRE(newMax == M52_TPS_LIMP_PCT2 && fe.tps == M52_TPS_LIMP_PCT2);   // never a phantom WOT
    M52_REQUIRE(oldMax >= 160U);                                         // pre-w03: flood-clear territory
    if (oldMax > legacyWorst) { legacyWorst = oldMax; }

    // Sensor reconnected at part throttle (ADC 150): the filter is re-seeded with the first good raw
    // sample (no filter-memory ghost), the limp value is kept until the counter is back to 0, and only
    // then the real TPS is published again.
    for (int i = 1; i <= 19; i++) {
      M52_REQUIRE(readTpsMirror(&cfg, fe, 150U, true, alpha) == M52_TPS_LIMP_PCT2);
      M52_REQUIRE(fe.tpsADC == 150U);
    }
    M52_REQUIRE(readTpsMirror(&cfg, fe, 150U, true, alpha) == nlOf(cfg, linFromInvertedAdc(150U)));
    M52_REQUIRE(fe.tpsADC == 150U && !tpsFaultFlag());

    // S4: single 0 V / 5 V spike at part throttle -> no ghost on the spike nor on any later sample.
    m52AdvInit();
    fe.tpsADC = 150U;
    fe.tps = 0U;
    feOld = fe;
    old.counter = 0U;
    old.fault = false;
    uint8_t steady = 0U;
    uint8_t steadyOld = 0U;
    for (int i = 0; i < 300; i++) {
      steady = readTpsMirror(&cfg, fe, 150U, true, alpha);
      steadyOld = readTpsLegacy(cfg, old, feOld, 150U, alpha);
    }
    M52_REQUIRE(steady == steadyOld && steady > 60U);
    for (int spike = 0; spike < 2; spike++) {
      bool oldGhost = false;
      M52_REQUIRE(readTpsMirror(&cfg, fe, spike ? (uint8_t)255U : (uint8_t)0U, true, alpha) == steady);
      if (readTpsLegacy(cfg, old, feOld, spike ? (uint8_t)255U : (uint8_t)0U, alpha) != steady) { oldGhost = true; }
      for (int i = 0; i < 100; i++) {
        M52_REQUIRE(readTpsMirror(&cfg, fe, 150U, true, alpha) == steady);
        M52_REQUIRE(fe.tpsADC == 150U);
        if (readTpsLegacy(cfg, old, feOld, 150U, alpha) != steady) { oldGhost = true; }
      }
      M52_REQUIRE(oldGhost);                                             // documents S4 on HEAD fe15215
    }

    // Key-on with a dead sensor: readTPS(false) must not report WOT (flood clear) at priming.
    m52AdvInit();
    M52TpsFrontEnd boot = { 0U, 0U };
    M52_REQUIRE(readTpsMirror(&cfg, boot, 0U, false, alpha) == 0U);
    M52_REQUIRE(readTpsMirror(&cfg, boot, 255U, false, alpha) == 0U);

    // Bypass (EEPROM 0x00): bit-identical to the upstream front end (always filtered, no gating).
    struct m52_adv_config_t zeroCfg;
    std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
    m52AdvInit();
    M52TpsFrontEnd feByp = { 0U, 0U };
    uint8_t upstreamAdc = 0U;
    uint32_t rng = 0xB1A55ED0UL + alpha;
    for (int i = 0; i < 3000; i++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint8_t raw = (uint8_t)(rng >> 24);
      upstreamAdc = lowPass8(raw, alpha, upstreamAdc);
      M52_REQUIRE(readTpsMirror(&zeroCfg, feByp, raw, true, alpha) == linFromInvertedAdc(upstreamAdc));
      M52_REQUIRE(feByp.tpsADC == upstreamAdc);
    }
  }
  std::cout << "[PASS] w03 readTPS() mirror (S2/S3/S4, W3-I3): GND short peaks at " << (int)M52_TPS_LIMP_PCT2
            << " counts (HEAD fe15215: " << (int)legacyWorst << "), no filter ghosts for ADCFILTER 0..240.\n";
}

// --- W3-T14: differential fuzz against the independent model --------------------------------------
static void testW3TpsFuzz() {
  struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const struct m52_adv_config_t *cfgPtr = &cfg;
  M52RefTps ref = { 0U, false, 0U };
  m52AdvInit();
  uint32_t rng = 0x7B5F0221UL;
  uint32_t badSteps = 0U;
  uint32_t faultSteps = 0U;
  uint32_t nlSteps = 0U;
  uint8_t stickyRaw = 128U;
  uint8_t stickyLin = 0U;

  for (uint32_t iter = 0; iter < 120000UL; iter++) {
    rng = rng * 1664525UL + 1013904223UL;
    if ((iter % 97U) == 0U) {
      const uint32_t kind = (rng >> 28) % 6U;
      cfg = makeDefaultM52Cfg();
      cfgPtr = &cfg;
      uint32_t r = rng;
      if (kind == 1U) {                               // fully random 94 bytes
        uint8_t *rawCfg = (uint8_t *)&cfg;
        for (size_t i = 0; i < sizeof(cfg); i++) { r = r * 1664525UL + 1013904223UL; rawCfg[i] = (uint8_t)(r >> 24); }
      } else if (kind == 2U) {                        // random window / fallback / flags
        r = r * 1664525UL + 1013904223UL; cfg.tpsFailMinAdc = (uint8_t)(r >> 24);
        r = r * 1664525UL + 1013904223UL; cfg.tpsFailMaxAdc = (uint8_t)(r >> 24);
        r = r * 1664525UL + 1013904223UL; cfg.tpsFailFallbackPct = (uint8_t)(r >> 24);
        r = r * 1664525UL + 1013904223UL; cfg.m52AdvFlags = (uint8_t)(r >> 24);
      } else if (kind == 3U) {
        std::memset(&cfg, ((r >> 8) & 1U) ? 0xFF : 0x00, sizeof(cfg));
      } else if (kind == 4U) {
        cfgPtr = NULL;
      } else {
        cfg.tpsFailMinAdc = 15U; cfg.tpsFailMaxAdc = 252U;   // real tune
        r = r * 1664525UL + 1013904223UL; cfg.tpsFailFallbackPct = ((r >> 30) == 0U) ? (uint8_t)(r >> 16) : (uint8_t)0U;
      }
    }

    rng = rng * 1664525UL + 1013904223UL;
    const uint32_t a = rng;
    // Mostly slow moving signals with dropouts, sometimes pure noise.
    switch ((a >> 28) & 0x7U) {
      case 0U: stickyRaw = 0U; break;
      case 1U: stickyRaw = 255U; break;
      case 2U: stickyRaw = (uint8_t)(a >> 8); break;
      case 3U: stickyRaw = (uint8_t)(45U + ((a >> 8) % 196U)); break;
      default: break;
    }
    switch ((a >> 24) & 0xFU) {
      case 0U: stickyLin = (uint8_t)(a >> 16); break;                 // may exceed 200
      case 1U: stickyLin = 0U; break;
      case 2U: stickyLin = 200U; break;
      case 3U: case 4U: case 5U: case 6U:
        stickyLin = (uint8_t)((stickyLin < 200U) ? (stickyLin + 1U) : 200U); break;
      case 7U: case 8U: case 9U: case 10U:
        stickyLin = (uint8_t)((stickyLin > 0U) ? (stickyLin - 1U) : 0U); break;
      default: break;
    }

    const bool plausible = m52TpsRawPlausible(cfgPtr, stickyRaw);
    const uint8_t out = tpsStep(cfgPtr, stickyRaw, stickyLin);       // W3-I1 / W3-I2 / counter / isolation inside
    const uint8_t expect = refTpsStep(cfgPtr, ref, stickyRaw, stickyLin);
    M52_REQUIRE(out == expect);
    M52_REQUIRE(m52State.tpsFaultCounter == ref.counter && tpsFaultFlag() == ref.fault);
    if (!plausible) { badSteps++; }
    if (tpsFaultFlag()) { faultSteps++; }
    if (plausible && !tpsFaultFlag() && (cfgPtr != NULL) && ((cfg.m52AdvFlags & M52_FLAG_NL_TPS) != 0U)) { nlSteps++; }
  }
  M52_REQUIRE(badSteps > 10000U && faultSteps > 10000U && nlSteps > 10000U);    // fuzz is not vacuous
  std::cout << "[PASS] w03 W3-T14 fuzz: 120,000 steps (" << badSteps << " bad samples, " << faultSteps
            << " latched) match the independent model; W3-I1/I2 hold, 0 UBSan issues.\n";
}

// --- W3-T15: source guards for the parts that only exist in sensors.cpp ---------------------------
static std::string stripCommentsAndWhitespace(const std::string &in) {
  std::string out;
  out.reserve(in.size());
  size_t i = 0;
  while (i < in.size()) {
    if ((in[i] == '/') && ((i + 1U) < in.size()) && (in[i + 1U] == '/')) {
      while ((i < in.size()) && (in[i] != '\n')) { i++; }
    } else if ((in[i] == '/') && ((i + 1U) < in.size()) && (in[i + 1U] == '*')) {
      i += 2U;
      while (((i + 1U) < in.size()) && !((in[i] == '*') && (in[i + 1U] == '/'))) { i++; }
      i += 2U;
    } else {
      const char c = in[i];
      if ((c != ' ') && (c != '\t') && (c != '\r') && (c != '\n')) { out.push_back(c); }
      i++;
    }
  }
  return out;
}

static std::string sliceBetween(const std::string &s, const std::string &from, const std::string &to) {
  const size_t a = s.find(from);
  M52_REQUIRE(a != std::string::npos);
  const size_t b = s.find(to, a + from.size());
  M52_REQUIRE(b != std::string::npos);
  return s.substr(a, b - a);
}

static size_t countOccurrences(const std::string &s, const std::string &needle) {
  size_t n = 0;
  size_t pos = 0;
  while ((pos = s.find(needle, pos)) != std::string::npos) { n++; pos += needle.size(); }
  return n;
}

static void testW3SensorSourceGuards() {
  std::string root;
  const std::string self(__FILE__);
  const size_t tail = self.rfind("tests/test_m52_advanced.cpp");
  if (tail != std::string::npos) { root = self.substr(0, tail); }
  const std::string roots[3] = { root, std::string("./"), std::string("../") };
  std::string raw;
  bool found = false;
  for (int i = 0; (i < 3) && !found; i++) {
    found = readTextFile(roots[i] + "speeduino-m52-adv/speeduino/sensors.cpp", raw);
  }
  M52_REQUIRE(found);                                   // fail closed
  const std::string s = stripCommentsAndWhitespace(raw);

  // readTPS(): raw sample gated by the plausibility check BEFORE the filter; the raw (unfiltered) ADC
  // goes to m52ProcessTPS(); upstream path preserved under #else.
  const std::string tps = sliceBetween(s, "voidreadTPS(booluseFilter){", "voidreadCLT(booluseFilter)");
  const size_t rawRead = tps.find("uint8_ttempTPS=(uint8_t)fastMap10Bit(readAnalogSensor(pinTPS),0U,255U);");
  const size_t gate = tps.find(
      "#ifdefined(M52_ADV_FORK)if(m52TpsRawPlausible(M52_CFG,tempTPS)){"
      "if((useFilter==true)&&(m52State.tpsFaultCounter==0U)){"
      "currentStatus.tpsADC=m52LowPassFilterU8Round(tempTPS,configPage4.ADCFILTER_TPS,currentStatus.tpsADC);}"
      "else{currentStatus.tpsADC=tempTPS;}}"
      "#else"
      "if(useFilter==true){currentStatus.tpsADC=(uint8_t)LOW_PASS_FILTER((uint16_t)tempTPS,configPage4.ADCFILTER_TPS,(uint16_t)currentStatus.tpsADC);}"
      "else{currentStatus.tpsADC=tempTPS;}"
      "#endif");
  const size_t linMap = tps.find("uint8_ttempADC=currentStatus.tpsADC;");
  const size_t process = tps.find("#ifdefined(M52_ADV_FORK)currentStatus.TPS=m52ProcessTPSLinear(M52_CFG,tempTPS,currentStatus.TPS,currentStatus.TPSlast);#endif");
  M52_REQUIRE(rawRead != std::string::npos && gate != std::string::npos);
  M52_REQUIRE(linMap != std::string::npos && process != std::string::npos);
  M52_REQUIRE(rawRead < gate && gate < linMap && linMap < process);
  M52_REQUIRE(countOccurrences(tps, "currentStatus.tpsADC=") == 4U);       // 2 gated (M52) + 2 upstream (#else)
  M52_REQUIRE(countOccurrences(s, "m52ProcessTPSLinear(") == 1U);
  M52_REQUIRE(countOccurrences(s, "m52TpsRawPlausible(") == 1U);
  M52_REQUIRE(tps.find("currentStatus.TPSlast=currentStatus.TPS;") < rawRead);

  // Baro limits single-sourced: FW v3.1 raises BARO_MIN to 70 kPa (matching baroFuelBins[0]).
  M52_REQUIRE(countOccurrences(s, "#ifdefined(M52_ADV_FORK)staticconstexpruint16_tBARO_MIN=70U;#elsestaticconstexpruint16_tBARO_MIN=65U;#endif") == 1U);
  M52_REQUIRE(countOccurrences(s, "staticconstexpruint16_tBARO_MAX=108U;") == 1U);
  M52_REQUIRE(s.find("return(baro>=BARO_MIN)&&(baro<=BARO_MAX);") != std::string::npos);

  // Rev. A2 (red-team #44): the external-baro plausibility is evaluated on the RAW 10-bit ADC, before
  // the low-pass filter. These three blocks must match the spec text exactly, because the behaviour
  // is verified on the host model below (testW3BaroRawGateModel) which mirrors them line by line.
  M52_REQUIRE(countOccurrences(s,
      "#ifdefined(M52_ADV_FORK)"
      "staticuint8_tm52BaroFaultCnt=0U;"
      "staticinlineboolm52BaroAdcPlausible(uint16_tadc){"
      "int16_tkpa=fastMap10Bit(adc,configPage2.baroMin,configPage2.baroMax);"
      "return(kpa>=0)&&(kpa<=(int16_t)UINT8_MAX)&&isValidBaro((uint8_t)kpa);}"
      "#endif") == 1U);
  M52_REQUIRE(countOccurrences(s,
      "staticinlinevoidsetBaroFromSensorReading(uint16_tsensorReading){"
      "#ifdefined(M52_ADV_FORK)"
      "if(m52BaroAdcPlausible(sensorReading)){"
      "currentStatus.baroADC=sensorReading;"
      "currentStatus.baro=(uint8_t)fastMap10Bit(sensorReading,configPage2.baroMin,configPage2.baroMax);}"
      "#else"
      "currentStatus.baroADC=sensorReading;"
      "int16_ttempValue=fastMap10Bit(currentStatus.baroADC,configPage2.baroMin,configPage2.baroMax);"
      "currentStatus.baro=(uint8_t)max((int16_t)0,tempValue);"
      "#endif}") == 1U);
  M52_REQUIRE(countOccurrences(s,
      "voidreadBaro(void){if(configPage6.useExtBaro!=0U){"
      "#ifdefined(M52_ADV_FORK)"
      "uint16_trawBaro=readMAPSensor(pinBaro);"
      "if(m52BaroAdcPlausible(rawBaro)){"
      "if(m52BaroFaultCnt>0U){m52BaroFaultCnt--;}"
      "if(m52BaroFaultCnt==0U){m52State.statusFlags&=(uint8_t)(~M52_STAT_BARO_FAULT);}"
      "uint16_tnextBaro=m52BaroAdcPlausible(currentStatus.baroADC)"
      "?LOW_PASS_FILTER(rawBaro,configPage4.ADCFILTER_BARO,currentStatus.baroADC)"
      ":rawBaro;"
      "setBaroFromSensorReading(nextBaro);}"
      "else{if(m52BaroFaultCnt<6U){m52BaroFaultCnt++;}"
      "if(m52BaroFaultCnt>=3U){m52State.statusFlags|=M52_STAT_BARO_FAULT;}}"
      "#else"
      "setBaroFromSensorReading(LOW_PASS_FILTER(readMAPSensor(pinBaro),configPage4.ADCFILTER_BARO,currentStatus.baroADC));"
      "#endif"
      "}elseif((currentStatus.RPM==0U)&&!engineIsRunning(micros()-MICROS_PER_SEC)){setBaroFromMAP();}else{}}") == 1U);
  M52_REQUIRE(countOccurrences(s, "m52BaroAdcPlausible(") == 4U);        // definition + setter + 2 in readBaro()

  // No other writer of baro / baroADC may appear in sensors.cpp (each one would bypass the guard):
  // setter (M52 + upstream #else), setBaroFromMAP (validated), 2 EEPROM/100 kPa seeds, 1 RAM-only MAP seed at boot.
  M52_REQUIRE(countOccurrences(s, "currentStatus.baro=") == 6U);
  M52_REQUIRE(countOccurrences(s, "currentStatus.baroADC=") == 2U);

  // initialiseMAPBaro(): plausible RAM-only seed (no EEPROM write during boot sag) BEFORE the first external reading.
  const std::string baroInit = sliceBetween(s, "voidinitialiseMAPBaro(void){", "voidresetMAPcycleAndEvent(void)");
  const size_t ext = baroInit.find("if(configPage6.useExtBaro!=0U){");
  const std::string seedStr =
      "#ifdefined(M52_ADV_FORK)m52BaroFaultCnt=0U;m52State.statusFlags&=(uint8_t)(~M52_STAT_BARO_FAULT);"
      "uint8_tlastBaro=readLastBaro();"
      "currentStatus.baro=isValidBaro(lastBaro)?lastBaro:100U;"
      "uint16_tmapSeed=mapADCToMAP(readMAPSensor(pinMAP),configPage2.mapMin,configPage2.mapMax);"
      "if((mapSeed<=255U)&&isValidBaro((uint8_t)mapSeed)){currentStatus.baro=(uint8_t)mapSeed;}#endif";
  const size_t seed = baroInit.find(seedStr);
  const size_t firstExt = baroInit.find("setBaroFromSensorReading(readMAPSensor(pinBaro));");
  M52_REQUIRE(ext != std::string::npos && seed != std::string::npos && firstExt != std::string::npos);
  M52_REQUIRE(ext < seed && seed < firstExt);
  M52_REQUIRE(firstExt == seed + seedStr.size());

  // MAP-derived baro still validated before use / EEPROM store.
  M52_REQUIRE(s.find("if(isValidBaro(tempReading)){currentStatus.baro=tempReading;storeLastBaro(currentStatus.baro);}")
              != std::string::npos);
  std::cout << "[PASS] w03 W3-T15 source guards: raw-gated TPS filter + raw ADC into m52ProcessTPS; external baro validated on the RAW ADC before the filter, seeded at boot.\n";
}

// --- W3-T15b (Rev. A2): host model of the external-baro path, identical to spec 3.3(c)/(e) ---------
// Same formulas as sensors.cpp (fastMap10Bit, LOW_PASS_FILTER_8BIT<uint16_t,uint32_t>, isValidBaro);
// the source guard above pins the production text to this model.
static int16_t fastMap10BitMirror(uint16_t value, int16_t rangeMin, int16_t rangeMax) {
  const uint16_t range = (uint16_t)(rangeMax - rangeMin);
  const uint16_t fromStart = (uint16_t)(((uint32_t)value * range) >> 10);
  return (int16_t)(rangeMin + (int16_t)fromStart);
}

static bool isValidBaroMirror(uint8_t baro) { return (baro >= 65U) && (baro <= 108U); }

static uint16_t lowPass16(uint16_t input, uint8_t alpha, uint16_t prior) {
  return (uint16_t)((((uint32_t)input * (256U - (uint32_t)alpha)) + ((uint32_t)prior * (uint32_t)alpha)) / 256U);
}

struct M52BaroModel {
  uint16_t baroADC;    // currentStatus.baroADC
  uint8_t  baro;       // currentStatus.baro
  int16_t  baroMin;    // configPage2.baroMin
  int16_t  baroMax;    // configPage2.baroMax
  uint8_t  alpha;      // configPage4.ADCFILTER_BARO
};

static bool baroAdcPlausibleModel(const M52BaroModel &m, uint16_t adc) {
  const int16_t kpa = fastMap10BitMirror(adc, m.baroMin, m.baroMax);
  return (kpa >= 0) && (kpa <= (int16_t)UINT8_MAX) && isValidBaroMirror((uint8_t)kpa);
}

static void setBaroModel(M52BaroModel &m, uint16_t reading) {
  if (baroAdcPlausibleModel(m, reading)) {
    m.baroADC = reading;
    m.baro = (uint8_t)fastMap10BitMirror(reading, m.baroMin, m.baroMax);
  }
}

static void readBaroModel(M52BaroModel &m, uint16_t raw) {
  if (baroAdcPlausibleModel(m, raw)) {
    const uint16_t next = baroAdcPlausibleModel(m, m.baroADC) ? lowPass16(raw, m.alpha, m.baroADC) : raw;
    setBaroModel(m, next);
  }
}

// Rev. 0 / A1 path rejected by the red-team (#44): filter first, store the ADC, validate afterwards.
static void readBaroRev0(M52BaroModel &m, uint16_t raw) {
  m.baroADC = lowPass16(raw, m.alpha, m.baroADC);
  const int16_t kpa = fastMap10BitMirror(m.baroADC, m.baroMin, m.baroMax);
  if ((kpa >= 0) && (kpa <= (int16_t)UINT8_MAX) && isValidBaroMirror((uint8_t)kpa)) { m.baro = (uint8_t)kpa; }
}

static uint16_t baroAdcForKpa(int16_t kpa) {          // real tune: baroMin 10 / baroMax 121
  for (uint16_t adc = 0U; adc <= 1023U; adc++) {
    if (fastMap10BitMirror(adc, 10, 121) == kpa) { return adc; }
  }
  M52_REQUIRE(false);
  return 0U;
}

static void testW3BaroRawGateModel() {
  M52_REQUIRE(fastMap10BitMirror(554U, 10, 121) == 70 && fastMap10BitMirror(757U, 10, 121) == 92);

  // The 5 red-team scenarios (#44). `rev0` documents the rejected behaviour with the red-team's own
  // numbers (validates the fidelity of this model); `fix` is the Rev. A2 path.
  struct Scenario { uint8_t alpha; uint16_t goodAdc; uint8_t goodKpa; uint16_t faultAdc; int faultReads; uint8_t rev0Kpa; };
  static const Scenario sc[4] = {
    {  64U, 554U, 70U, 1023U, 30, 108U },     // 5 V short at 70 kPa: rev. 0 latched 108 kPa (-35 % fuel at WOT)
    { 128U, 757U, 92U, 1023U, 30, 106U },     // 5 V short at 92 kPa: rev. 0 latched 106 kPa
    { 180U, 757U, 92U,    0U, 30,  67U },     // GND short at 92 kPa: rev. 0 latched 67 kPa (+37 % fuel)
    {  64U, 757U, 92U,    0U,  1,  76U },     // single GND spike: rev. 0 read 76 kPa on the NEXT good sample
  };
  for (int i = 0; i < 4; i++) {
    M52BaroModel fix = { sc[i].goodAdc, sc[i].goodKpa, 10, 121, sc[i].alpha };
    M52BaroModel rev0 = fix;
    for (int k = 0; k < sc[i].faultReads; k++) {
      readBaroModel(fix, sc[i].faultAdc);
      readBaroRev0(rev0, sc[i].faultAdc);
      M52_REQUIRE(fix.baro == sc[i].goodKpa && fix.baroADC == sc[i].goodAdc);        // frozen at last valid
    }
    if (sc[i].faultReads > 1) { M52_REQUIRE(rev0.baro == sc[i].rev0Kpa); }           // rev. 0 latch
    readBaroModel(fix, sc[i].goodAdc);                                               // sensor back
    readBaroRev0(rev0, sc[i].goodAdc);
    M52_REQUIRE(fix.baro == sc[i].goodKpa && fix.baroADC == sc[i].goodAdc);          // no recovery spike
    if (sc[i].faultReads == 1) { M52_REQUIRE(rev0.baro == sc[i].rev0Kpa); }          // rev. 0 spike
  }
  // 5th scenario: key-on with a dead sensor (baroADC still 0, baro seeded from EEPROM / MAP), then the
  // sensor reconnects while running: first good sample re-seeds the filter (rev. 0: 71 kPa, +29.6 %).
  {
    M52BaroModel fix = { 0U, 100U, 10, 121, 64U };
    M52BaroModel rev0 = fix;
    setBaroModel(fix, 0U);                                 // initialiseMAPBaro(): first raw reading
    for (int k = 0; k < 10; k++) { readBaroModel(fix, 0U); M52_REQUIRE(fix.baro == 100U && fix.baroADC == 0U); }
    readBaroModel(fix, 757U);
    readBaroRev0(rev0, 757U);
    M52_REQUIRE(fix.baro == 92U && fix.baroADC == 757U);
    M52_REQUIRE(rev0.baro == 71U);
  }

  // Sweep: filter strength x every plausible pressure x GND / 5 V / spike / just-outside values.
  static const uint8_t alphas[6] = { 0U, 8U, 64U, 128U, 180U, 240U };
  for (int a = 0; a < 6; a++) {
    for (int16_t kpa = 65; kpa <= 108; kpa++) {
      const uint16_t adc = baroAdcForKpa(kpa);
      const uint16_t faults[4] = { 0U, 1023U, (uint16_t)(baroAdcForKpa(65) - 1U), baroAdcForKpa(109) };
      for (int f = 0; f < 4; f++) {
        for (int reads = 1; reads <= 40; reads += 13) {
          M52BaroModel m = { adc, (uint8_t)kpa, 10, 121, alphas[a] };
          M52_REQUIRE(!baroAdcPlausibleModel(m, faults[f]));
          for (int k = 0; k < reads; k++) {
            readBaroModel(m, faults[f]);
            M52_REQUIRE(m.baro == (uint8_t)kpa && m.baroADC == adc);                 // W3-I9
          }
          readBaroModel(m, adc);
          M52_REQUIRE(m.baro == (uint8_t)kpa && m.baroADC == adc);                   // first read = real value
          // Real pressure changed while the sensor was away: converge monotonically, never overshoot.
          const int16_t other = (kpa <= 86) ? (int16_t)(kpa + 4) : (int16_t)(kpa - 4);
          const uint16_t otherAdc = baroAdcForKpa(other);
          uint8_t prev = m.baro;
          for (int k = 0; k < 400; k++) {
            readBaroModel(m, otherAdc);
            M52_REQUIRE((other > kpa) ? (m.baro >= prev && m.baro <= (uint8_t)other)
                                      : (m.baro <= prev && m.baro >= (uint8_t)other));
            prev = m.baro;
          }
          // Upstream integer filter floors, so an upward step may settle up to 256/(256-alpha) ADC
          // counts short (< 1 kPa for alpha <= 180); a downward step settles exactly.
          if (alphas[a] <= 200U) {
            M52_REQUIRE((m.baro == (uint8_t)other) || ((other > kpa) && ((uint8_t)(m.baro + 1U) == (uint8_t)other)));
          }
          if (alphas[a] == 0U) { M52_REQUIRE(m.baro == (uint8_t)other && m.baroADC == otherAdc); }
        }
      }
    }
  }

  // Fuzz incl. hostile calibrations (baroMin <= 0 -> 0 kPa / div-by-0 in PW(), U16 baroMax aliasing,
  // baroMax < baroMin): baro never leaves 65..108, baroADC only ever holds plausible values (W3-I7/I9).
  uint32_t rng = 0xBA50A2A2UL;
  uint32_t accepted = 0U;
  uint32_t rejected = 0U;
  M52BaroModel m = { 0U, 100U, 10, 121, 64U };
  for (uint32_t iter = 0; iter < 200000UL; iter++) {
    rng = rng * 1664525UL + 1013904223UL;
    if ((iter % 499U) == 0U) {
      const uint32_t kind = (rng >> 28) % 4U;
      m.baroMin = (kind == 1U) ? (int16_t)(-100 + (int16_t)((rng >> 8) % 130U)) : (int16_t)10;
      m.baroMax = (kind == 2U) ? (int16_t)(100 + (int16_t)((rng >> 8) % 400U))
                               : ((kind == 3U) ? (int16_t)((rng >> 8) % 60U) : (int16_t)121);
      m.alpha = (uint8_t)(rng >> 20);
      if (!baroAdcPlausibleModel(m, m.baroADC)) { m.baroADC = 0U; }      // as after a calibration edit
    }
    rng = rng * 1664525UL + 1013904223UL;
    uint16_t raw;
    switch ((rng >> 29) & 0x7U) {
      case 0U: raw = 0U; break;
      case 1U: raw = 1023U; break;
      case 2U: raw = (uint16_t)((rng >> 8) % 1024U); break;
      default: raw = (uint16_t)((m.baroADC + ((rng >> 8) % 41U) + 1004U) % 1024U); break;   // near the last value
    }
    const M52BaroModel before = m;
    const bool rawOk = baroAdcPlausibleModel(m, raw);
    const bool priorOk = baroAdcPlausibleModel(m, before.baroADC);
    readBaroModel(m, raw);
    M52_REQUIRE(m.baro >= 65U && m.baro <= 108U);                                      // W3-I7
    if (!rawOk) {
      rejected++;
      M52_REQUIRE(m.baro == before.baro && m.baroADC == before.baroADC);               // W3-I9
    } else {
      accepted++;
      M52_REQUIRE(baroAdcPlausibleModel(m, m.baroADC));
      M52_REQUIRE((int16_t)m.baro == fastMap10BitMirror(m.baroADC, m.baroMin, m.baroMax));
      if (priorOk) {
        const uint16_t lo = (raw < before.baroADC) ? raw : before.baroADC;
        const uint16_t hi = (raw < before.baroADC) ? before.baroADC : raw;
        M52_REQUIRE(m.baroADC >= lo && m.baroADC <= hi);                               // convex, no overshoot
      } else {
        M52_REQUIRE(m.baroADC == raw);                                                 // re-seed
      }
    }
  }
  M52_REQUIRE(accepted > 20000U && rejected > 20000U);
  // Narrowing guard: 356 kPa (U16 baroMax) must not alias to (uint8_t)100 and pass.
  M52BaroModel wide = { 0U, 96U, 10, 357, 0U };
  M52_REQUIRE(fastMap10BitMirror(1023U, 10, 357) == 356 && (uint8_t)356 == 100U);
  readBaroModel(wide, 1023U);
  M52_REQUIRE(wide.baro == 96U && wide.baroADC == 0U);
  std::cout << "[PASS] w03 W3-T15b baro model (A2): 5 red-team #44 scenarios frozen at last valid value, no latch / spike; "
               "alpha x 65..108 kPa sweep + 200k fuzz hold W3-I7 / W3-I9.\n";
}

// W3-T18 parity: exactly the sequence asserted on the ATmega2560 in test_m52_perf.cpp (simavr, Gate 4).
static void testW3AvrParitySequence() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();          // failsafe 20/250, NL ON, fallback auto
  m52AdvInit();
  for (int i = 0; i < 3; i++) { M52_REQUIRE(tpsStep(&cfg, 240U, 0U) == 0U); }
  for (int i = 0; i < 4; i++) { M52_REQUIRE(tpsStep(&cfg, 0U, 200U) == 0U && !tpsFaultFlag()); }
  M52_REQUIRE(tpsStep(&cfg, 0U, 200U) == 1U && tpsFaultFlag());
  for (int i = 0; i < 5; i++) { M52_REQUIRE(tpsStep(&cfg, 0U, 200U) == (uint8_t)(2 + i)); }
  M52_REQUIRE(m52State.nlTpsPct2 == M52_TPS_LIMP_PCT2 && m52State.tpsFaultCounter == 10U);
  for (int i = 0; i < 9; i++) { M52_REQUIRE(tpsStep(&cfg, 240U, 0U) == 6U && tpsFaultFlag()); }
  M52_REQUIRE(tpsStep(&cfg, 240U, 0U) == 0U && !tpsFaultFlag() && m52State.tpsFaultCounter == 0U);
  M52_REQUIRE(m52TpsRawPlausible(&cfg, 20U) && m52TpsRawPlausible(&cfg, 250U));
  M52_REQUIRE(!m52TpsRawPlausible(&cfg, 19U) && !m52TpsRawPlausible(&cfg, 251U));
  std::cout << "[PASS] w03 W3-T18 parity: host reproduces the simavr TPS failsafe sequence (0,0,0,0,1..6 | 6 x9 | 0).\n";
}

static void runW03TpsBaroSuite() {
  testW3NormalSweepAndBypass();
  testW3HardFaults();
  testW3SpikesAndIntermittent();
  testW3WindowInvalidated();
  testW3RawPlausibleTruthTable();
  testW3ReadTpsFrontEnd();
  testW3TpsFuzz();
  testW3SensorSourceGuards();
  testW3BaroRawGateModel();
  testW3AvrParitySequence();
}

// =============================================================================================
// w04_itb_load_axis suite -- docs/specs/w04_itb_load_axis.md section 7.1 (W4-T1..T10)
// =============================================================================================

static bool itbAnZoneFlag() { return (m52State.statusFlags & M52_STAT_ITB_AN_ZONE) != 0U; }

static void pokeTpsFaultFlag(bool on) {
  if (on) { m52State.statusFlags = (uint8_t)(m52State.statusFlags | M52_STAT_TPS_FAULT); }
  else    { m52State.statusFlags = (uint8_t)(m52State.statusFlags & (uint8_t)(~M52_STAT_TPS_FAULT)); }
}

static bool cfgErasedOrNull(const struct m52_adv_config_t *c) {
  return (c == NULL) ||
         ((c->m52AdvFlags == 0xFFU) && (c->revSoftFine10Rpm == 0xFFU) && (c->revHardHyst10Rpm == 0xFFU));
}

static uint8_t sdOnlyLoad(uint32_t mapKpa, uint32_t baroKpa) {
  if (baroKpa < 50U) { baroKpa = 100U; }
  const uint32_t v = (mapKpa * 100U) / baroKpa;
  return (v > 100U) ? (uint8_t)100U : (uint8_t)v;
}

// m52CalcITBLoad() exactly as on HEAD 3277582 (pre-w04), kept as regression oracle. `anZone` is the
// M52_STAT_ITB_AN_ZONE bit (in/out: HEAD leaves it untouched in the invalid-bins branch).
static uint8_t headCalcItbLoad(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa,
                               uint16_t rpm, uint8_t tpsPct2, bool tpsFault, bool &anZone) {
  if (baroKpa < 50U) { baroKpa = 100U; }
  if (cfgErasedOrNull(cfg)) { anZone = false; return sdOnlyLoad(mapKpa, baroKpa); }
  if (tpsFault && (cfg->tpsFailFallbackPct == 0U)) { anZone = false; return sdOnlyLoad(mapKpa, baroKpa); }
  const uint8_t rpm100 = (rpm >= 25500U) ? (uint8_t)255U : (uint8_t)(rpm / 100U);
  if (cfg->itbRpmBins[5] <= cfg->itbRpmBins[0]) { return sdOnlyLoad(mapKpa, baroKpa); }

  uint8_t swTps  = m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchTps, 6U);
  uint8_t swLoad = m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchLoad, 6U);
  const uint8_t baroSw = ((cfg->itbBaroSwitchPct >= 50U) && (cfg->itbBaroSwitchPct <= 100U)) ? cfg->itbBaroSwitchPct : (uint8_t)90U;
  if (swLoad < 10U) { swLoad = 10U; }
  if (swLoad > 90U) { swLoad = 90U; }
  if (swTps  < 2U)  { swTps  = 2U; }
  if (swTps  > 190U) { swTps = 190U; }

  uint16_t mapSwitchKpa = (uint16_t)(((uint32_t)baroKpa * (uint32_t)baroSw) / 100U);
  if (mapSwitchKpa < 20U) { mapSwitchKpa = 20U; }
  uint32_t sdLoad = ((uint32_t)mapKpa * (uint32_t)swLoad) / (uint32_t)mapSwitchKpa;
  if (sdLoad > (uint32_t)swLoad) { sdLoad = (uint32_t)swLoad; }
  uint32_t anLoad = swLoad;
  if (tpsPct2 > swTps) {
    const uint32_t tpsSpan  = (uint32_t)(200U - swTps);
    const uint32_t loadSpan = (uint32_t)(100U - swLoad);
    anLoad = (uint32_t)swLoad + (((uint32_t)(tpsPct2 - swTps) * loadSpan) / tpsSpan);
    if (anLoad > 100U) { anLoad = 100U; }
  }
  const uint8_t band = cfg->itbBlendBand;
  uint8_t finalLoad;
  if ((band == 0U) || (tpsPct2 <= ((swTps > band) ? (uint8_t)(swTps - band) : (uint8_t)0U))) {
    if (tpsPct2 <= swTps) { finalLoad = (uint8_t)sdLoad; anZone = false; }
    else                  { finalLoad = (uint8_t)anLoad; anZone = true; }
  } else if ((uint16_t)tpsPct2 >= (uint16_t)((uint16_t)swTps + (uint16_t)band)) {
    finalLoad = (uint8_t)anLoad; anZone = true;
  } else {
    const uint8_t lowEdge = (swTps > band) ? (uint8_t)(swTps - band) : (uint8_t)0U;
    const uint16_t width  = (uint16_t)((uint16_t)swTps + (uint16_t)band - (uint16_t)lowEdge);
    const uint16_t pos    = (uint16_t)(tpsPct2 - lowEdge);
    const uint32_t alpha  = ((uint32_t)pos * 256U) / (uint32_t)width;
    uint32_t blended = ((sdLoad * (256U - alpha)) + (anLoad * alpha) + 128U) >> 8;
    if (blended > 100U) { blended = 100U; }
    finalLoad = (uint8_t)blended; anZone = true;
  }
  return finalLoad;
}

// Independent model of the w04 SPEC (HEAD algorithm + exactly the edits of spec 3.2: strict bins,
// any latched TPS fault -> MAP load, effective band in [M52_ITB_MIN_BAND, 200 - swTps]), in plain
// 32/64-bit maths. The production code was restructured into 16-bit maths for the AVR cycle budget,
// so every result is checked against this model.
struct M52ItbSpec {
  uint8_t load;
  bool    anZone;
  bool    sdOnly;      // fault / invalid bins / bypass branch
  int     swTps;
  int     swLoad;
  int     bandEff;
  int     lowEdge;
  int     highEdge;
  int     sdLoad;
};

static int specAnLoad(int tps, int swTps, int swLoad) {
  if (tps <= swTps) { return swLoad; }
  const int an = swLoad + (((tps - swTps) * (100 - swLoad)) / (200 - swTps));
  return (an > 100) ? 100 : an;
}

static M52ItbSpec specCalcItbLoad(const struct m52_adv_config_t *cfg, uint32_t mapKpa, uint32_t baroKpa,
                                  uint32_t rpm, int tps, bool tpsFault) {
  M52ItbSpec r;
  std::memset(&r, 0, sizeof(r));
  if (baroKpa < 50U) { baroKpa = 100U; }
  if (cfgErasedOrNull(cfg) || (cfg->m52AdvFlags == 0U)) {
    r.sdOnly = true;
    r.load = sdOnlyLoad(mapKpa, baroKpa);
    return r;
  }
  bool binsOk = true;
  for (int i = 0; binsOk && (i < 5); i++) {
    if (cfg->itbRpmBins[i + 1] <= cfg->itbRpmBins[i]) { binsOk = false; }
  }
  const bool mapOnly = !binsOk || tpsFault;
  const uint8_t rpm100 = (rpm >= 25500U) ? (uint8_t)255U : (uint8_t)(rpm / 100U);
  r.swTps  = m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchTps, 6U);
  r.swLoad = binsOk ? m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchLoad, 6U) : 50;
  if (r.swLoad < 10) { r.swLoad = 10; }
  if (r.swLoad > 90) { r.swLoad = 90; }
  if (r.swTps < 2) { r.swTps = 2; }
  if (r.swTps > 190) { r.swTps = 190; }
  uint32_t baroSw = ((cfg->itbBaroSwitchPct >= 50U) && (cfg->itbBaroSwitchPct <= 100U)) ? cfg->itbBaroSwitchPct : 90U;
  if (mapOnly && (baroSw > 90U)) { baroSw = 90U; }
  uint64_t mapSwitch = ((uint64_t)baroKpa * baroSw) / 100U;
  if (mapSwitch < 20U) { mapSwitch = 20U; }
  uint64_t sd = ((uint64_t)mapKpa * (uint64_t)r.swLoad) / mapSwitch;
  if (sd > (uint64_t)r.swLoad) { sd = (uint64_t)r.swLoad; }
  r.sdLoad = (int)sd;
  if (mapOnly) {
    r.sdOnly = true;
    if (mapKpa >= baroKpa) { r.load = 100U; }
    else if ((mapKpa > mapSwitch) && (baroKpa > mapSwitch)) {
      r.load = (uint8_t)(r.swLoad + (uint8_t)(((uint64_t)(mapKpa - mapSwitch) * (uint64_t)(100 - r.swLoad)) / (uint64_t)(baroKpa - mapSwitch)));
    } else { r.load = (uint8_t)r.sdLoad; }
    r.anZone = false;
    return r;
  }

  r.bandEff = cfg->itbBlendBand;
  if (r.bandEff < (int)M52_ITB_MIN_BAND) { r.bandEff = (int)M52_ITB_MIN_BAND; }
  if ((r.swTps + r.bandEff) > 200) { r.bandEff = 200 - r.swTps; }
  r.lowEdge = (r.swTps > r.bandEff) ? (r.swTps - r.bandEff) : 0;
  r.highEdge = r.swTps + r.bandEff;

  const int an = specAnLoad(tps, r.swTps, r.swLoad);
  if (tps <= r.lowEdge) {
    r.load = (uint8_t)r.sdLoad; r.anZone = false;
  } else if (tps >= r.highEdge) {
    r.load = (uint8_t)an; r.anZone = true;
  } else {
    const int width = r.highEdge - r.lowEdge;
    const int alpha = ((tps - r.lowEdge) * 256) / width;
    int blended = ((r.sdLoad * (256 - alpha)) + (an * alpha) + 128) >> 8;
    if (blended > 100) { blended = 100; }
    r.load = (uint8_t)blended; r.anZone = true;
  }
  return r;
}

// One production call with the always-true invariants (W4-I1) and state isolation checked.
static uint8_t itbStep(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa, uint16_t rpm, uint8_t tps) {
  const struct m52_adv_state_t before = m52State;
  const uint8_t load = m52CalcITBLoad(cfg, mapKpa, baroKpa, rpm, tps);
  M52_REQUIRE(load <= 100U);                                              // W4-I1
  M52_REQUIRE(load == m52State.itbLoad);
  const uint8_t others = (uint8_t)(~M52_STAT_ITB_AN_ZONE);
  M52_REQUIRE((before.statusFlags & others) == (m52State.statusFlags & others));
  M52_REQUIRE(before.xtauPuddle_us == m52State.xtauPuddle_us && before.xtauLastMs == m52State.xtauLastMs &&
              before.xtauRemNum == m52State.xtauRemNum && before.nlTpsPct2 == m52State.nlTpsPct2 &&
              before.tpsFaultCounter == m52State.tpsFaultCounter && before.revHardLatched == m52State.revHardLatched &&
              before.chargeTempC == m52State.chargeTempC && before.egoLastStepMs == m52State.egoLastStepMs);
  return load;
}

static void itbCheckAgainstSpec(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa, uint16_t rpm, uint8_t tps) {
  const bool fault = tpsFaultFlag();
  const uint8_t load = itbStep(cfg, mapKpa, baroKpa, rpm, tps);
  const M52ItbSpec r = specCalcItbLoad(cfg, mapKpa, baroKpa, rpm, (int)tps, fault);
  M52_REQUIRE(load == r.load);
  M52_REQUIRE(itbAnZoneFlag() == r.anZone);
}

// --- W4-T1: full grid with the tune configuration -> bit-identical to HEAD 3277582 ----------------
static void testW4GridIdenticalToHead() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();      // band 4, swTps 8..54, strictly increasing bins
  m52AdvInit();
  bool headAn = false;
  uint32_t calls = 0U;
  uint32_t anCalls = 0U;
  for (int ri = 0; ri < 67; ri++) {
    const uint16_t rpm = (ri == 0) ? (uint16_t)0U : ((ri == 1) ? (uint16_t)400U :
                         ((ri == 65) ? (uint16_t)25500U : ((ri == 66) ? (uint16_t)65535U : (uint16_t)(800 + (100 * (ri - 2))))));
    for (uint16_t baro = 65U; baro <= 108U; baro++) {
      for (uint16_t map = 10U; map <= 120U; map++) {
        for (int tps = 0; tps <= 200; tps++) {
          const uint8_t load = m52CalcITBLoad(&cfg, map, baro, rpm, (uint8_t)tps);
          const uint8_t head = headCalcItbLoad(&cfg, map, baro, rpm, (uint8_t)tps, false, headAn);
          if ((load != head) || (itbAnZoneFlag() != headAn) || (m52State.itbLoad != load)) {
            std::fprintf(stderr, "W4-T1 mismatch rpm=%u baro=%u map=%u tps=%d: w04=%u head=%u\n",
                         (unsigned)rpm, (unsigned)baro, (unsigned)map, tps, (unsigned)load, (unsigned)head);
            M52_REQUIRE(false);
          }
          calls++;
          if (headAn) { anCalls++; }
        }
      }
    }
  }
  M52_REQUIRE(calls == (67UL * 44UL * 111UL * 201UL) && anCalls > (calls / 2U));
  std::cout << "[PASS] w04 W4-T1: " << calls << " grid points (MAP 10..120 x baro 65..108 x 67 RPM x TPS 0..200) bit-identical to HEAD 3277582.\n";
}

// --- W4-T2 (L1): latched TPS fault -> MAP-derived load whatever the fallback -----------------------
static void testW4TpsFaultUsesMapLoad() {
  static const uint8_t fallbacks[4] = { 0U, 20U, 100U, 200U };
  static const uint16_t rpms[4] = { 800U, 2500U, 5500U, 7000U };
  static const uint16_t baros[4] = { 65U, 92U, 100U, 108U };
  for (int f = 0; f < 4; f++) {
    struct m52_adv_config_t cfg = makeDefaultM52Cfg();
    cfg.tpsFailFallbackPct = fallbacks[f];
    m52AdvInit();
    for (int i = 0; i < 3; i++) { (void)tpsStep(&cfg, 240U, 0U); }
    for (int i = 0; i < 30; i++) { (void)tpsStep(&cfg, 0U, 200U); }       // real latch path (short to GND)
    M52_REQUIRE(tpsFaultFlag());
    m52State.statusFlags = (uint8_t)(m52State.statusFlags | M52_STAT_ITB_AN_ZONE);
    for (int r = 0; r < 4; r++) {
      for (int b = 0; b < 4; b++) {
        for (uint16_t map = 10U; map <= 120U; map = (uint16_t)(map + 5U)) {
          for (int tps = 0; tps <= 200; tps += 10) {
            const int t = (tps == 0) ? (int)m52State.nlTpsPct2 : tps;      // incl. the synthetic limp / fallback TPS
            M52_REQUIRE(itbStep(&cfg, map, baros[b], rpms[r], (uint8_t)t) == specCalcItbLoad(&cfg, map, baros[b], rpms[r], t, true).load);   // W4-I5
            M52_REQUIRE(!itbAnZoneFlag());
          }
        }
        M52_REQUIRE(itbStep(&cfg, baros[b], baros[b], rpms[r], m52State.nlTpsPct2) == 100U);             // WOT (MAP = baro)
      }
    }
    // Pre-w04: a fixed fallback TPS was used as load -> WOT read the 50..68 % VE rows (lean).
    if (fallbacks[f] > 0U) {
      bool an = false;
      const uint8_t head = headCalcItbLoad(&cfg, 100U, 100U, 5500U, fallbacks[f], true, an);
      M52_REQUIRE((fallbacks[f] == 200U) ? (head == 100U) : (head <= 68U));
    }
    // Sensor back: after the counter drains the blended ITB load is used again.
    for (int i = 0; i < 20; i++) { (void)tpsStep(&cfg, 150U, 92U); }
    M52_REQUIRE(!tpsFaultFlag());
    itbCheckAgainstSpec(&cfg, 60U, 100U, 2500U, m52State.nlTpsPct2);
    M52_REQUIRE(itbAnZoneFlag());
  }
  std::cout << "[PASS] w04 W4-T2 (L1): latched TPS fault -> MAP-only ITB-scale ramp (100 at WOT) for fallback 0/20/100/200.\n";
}

// --- W4-T3 (L2) / W4-T5 (L4): effective blend band --------------------------------------------------
static void testW4EffectiveBand() {
  static const uint8_t swTpsCases[6] = { 150U, 180U, 190U, 255U, 0U, 100U };
  static const uint8_t bands[8] = { 0U, 1U, 2U, 4U, 10U, 20U, 40U, 255U };
  static const uint16_t rpms[3] = { 800U, 3300U, 7000U };
  uint8_t headWorstWot = 100U;
  for (int s = 0; s < 6; s++) {
    for (int b = 0; b < 8; b++) {
      struct m52_adv_config_t cfg = makeDefaultM52Cfg();
      for (int i = 0; i < 6; i++) { cfg.itbSwitchTps[i] = swTpsCases[s]; }
      cfg.itbBlendBand = bands[b];
      struct m52_adv_config_t band2 = cfg;
      band2.itbBlendBand = 2U;
      m52AdvInit();
      for (int r = 0; r < 3; r++) {
        const M52ItbSpec info = specCalcItbLoad(&cfg, 50U, 100U, rpms[r], 0, false);
        M52_REQUIRE(info.bandEff >= 2 && info.bandEff <= (200 - info.swTps));      // band_eff in [2, 200 - swTps]
        M52_REQUIRE(info.swTps >= 2 && info.swTps <= 190 && info.highEdge <= 200);
        for (uint16_t map = 10U; map <= 120U; map = (uint16_t)(map + 5U)) {
          for (int tps = 0; tps <= 200; tps++) {
            itbCheckAgainstSpec(&cfg, map, 100U, rpms[r], (uint8_t)tps);
            if (bands[b] < 2U) {                                                    // W4-T5: band 0 / 1 == band 2
              M52_REQUIRE(m52State.itbLoad == m52CalcITBLoad(&band2, map, 100U, rpms[r], (uint8_t)tps));
            }
          }
          // W4-I2: full Alpha-N (100 %) is always reached at TPS 100 %, for any MAP.
          M52_REQUIRE(itbStep(&cfg, map, 100U, rpms[r], 200U) == 100U);
          M52_REQUIRE(itbStep(&cfg, map, 100U, rpms[r], 255U) == 100U);
          M52_REQUIRE(itbAnZoneFlag());
        }
        bool an = false;
        const uint8_t head = headCalcItbLoad(&cfg, 100U, 100U, rpms[r], 200U, false, an);
        if (head < headWorstWot) { headWorstWot = head; }
      }
    }
  }
  M52_REQUIRE(headWorstWot <= 81U);       // documents L2 on HEAD 3277582 (swTps 190 + band 40 -> 81 % at WOT)

  // W4-T5 hard-step regression: with band 0 one TPS count used to jump from sdLoad to swLoad.
  struct m52_adv_config_t zeroBand = makeDefaultM52Cfg();
  zeroBand.itbBlendBand = 0U;
  m52AdvInit();
  bool an = false;
  const int headStep = (int)headCalcItbLoad(&zeroBand, 30U, 100U, 2500U, 19U, false, an) -
                       (int)headCalcItbLoad(&zeroBand, 30U, 100U, 2500U, 18U, false, an);
  const int newStep = (int)m52CalcITBLoad(&zeroBand, 30U, 100U, 2500U, 19U) - (int)m52CalcITBLoad(&zeroBand, 30U, 100U, 2500U, 18U);
  M52_REQUIRE(headStep >= 30 && newStep <= 12);
  std::cout << "[PASS] w04 W4-T3/T5 (L2/L4): band_eff in [2, 200-swTps]; WOT always 100 % (HEAD worst " << (int)headWorstWot
            << " %); band 0 behaves as band 2 (1-count step " << headStep << " -> " << newStep << " load points).\n";
}

// --- W4-T4 (L3) / W4-T8: ITB RPM axis validation and bypass ----------------------------------------
static void testW4BinsValidationAndBypass() {
  static const uint8_t badBins[6][6] = {
    {  8U, 15U, 15U, 25U, 40U, 70U },     // repeated
    {  8U, 15U, 12U, 25U, 40U, 70U },     // internal inversion (HEAD accepted this one)
    { 70U, 15U, 25U, 40U, 55U,  8U },     // [5] <= [0]
    { 20U, 20U, 20U, 20U, 20U, 20U },     // all equal
    {  0U,  0U,  0U,  0U,  0U,  0U },     // zeroed block with the flag set
    {  8U, 15U, 25U, 40U, 55U, 55U },     // last two equal
  };
  for (int k = 0; k < 6; k++) {
    for (int bit6 = 0; bit6 < 2; bit6++) {
      struct m52_adv_config_t cfg = makeDefaultM52Cfg();
      for (int i = 0; i < 6; i++) { cfg.itbRpmBins[i] = badBins[k][i]; }
      if (bit6 == 0) { cfg.m52AdvFlags = (uint8_t)(cfg.m52AdvFlags & (uint8_t)(~M52_FLAG_ITB_IGN_VVT)); }
      m52AdvInit();
      // The ITB % axis stays selected (unit-consistent with the % table); Bit 6 keeps following the flag.
      M52_REQUIRE(m52UseItbForFuel(&cfg) == true);
      M52_REQUIRE(m52UseItbForIgnAndVvt(&cfg) == (bit6 != 0));
      M52_REQUIRE(((m52State.statusFlags & M52_STAT_ITB_IGN_ON) != 0U) == (bit6 != 0));
      for (uint16_t rpm = 0U; rpm <= 7200U; rpm = (uint16_t)(rpm + 800U)) {
        for (uint16_t map = 10U; map <= 120U; map = (uint16_t)(map + 5U)) {
          for (int tps = 0; tps <= 200; tps += 8) {
            m52State.statusFlags = (uint8_t)(m52State.statusFlags | M52_STAT_ITB_AN_ZONE);
            M52_REQUIRE(itbStep(&cfg, map, 92U, rpm, (uint8_t)tps) == specCalcItbLoad(&cfg, map, 92U, rpm, tps, false).load);      // W4-I6
            M52_REQUIRE(!itbAnZoneFlag());
          }
        }
      }
    }
  }
  // HEAD accepted the internal inversion and produced a load step along RPM (documents L3a).
  struct m52_adv_config_t inv = makeDefaultM52Cfg();
  for (int i = 0; i < 6; i++) { inv.itbRpmBins[i] = badBins[1][i]; }
  bool an = false;
  int headMaxRpmStep = 0;
  int prevHead = (int)headCalcItbLoad(&inv, 60U, 92U, 800U, 16U, false, an);
  for (uint16_t rpm = 900U; rpm <= 7000U; rpm = (uint16_t)(rpm + 100U)) {
    const int h = (int)headCalcItbLoad(&inv, 60U, 92U, rpm, 16U, false, an);
    if (absInt(h - prevHead) > headMaxRpmStep) { headMaxRpmStep = absInt(h - prevHead); }
    prevHead = h;
  }
  M52_REQUIRE(headMaxRpmStep >= 10);    // 1500 -> 1600 RPM: swTps 12 -> 21, load 51 -> 36 at TPS 8 %

  // W4-T8 / W4-I7: bypass -> ITB axis not selected at all (core untouched).
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t flagOff = makeDefaultM52Cfg();
  flagOff.m52AdvFlags = (uint8_t)(flagOff.m52AdvFlags & (uint8_t)(~M52_FLAG_ITB_LOAD));
  const struct m52_adv_config_t *off[4] = { &zeroCfg, &ffCfg, NULL, &flagOff };
  for (int i = 0; i < 4; i++) {
    m52AdvInit();
    M52_REQUIRE(m52UseItbForFuel(off[i]) == false);
    M52_REQUIRE(m52UseItbForIgnAndVvt(off[i]) == false);
    M52_REQUIRE((m52State.statusFlags & M52_STAT_ITB_IGN_ON) == 0U);
  }
  const struct m52_adv_config_t good = makeDefaultM52Cfg();
  M52_REQUIRE(m52UseItbForFuel(&good) == true && m52UseItbForIgnAndVvt(&good) == true);
  std::cout << "[PASS] w04 W4-T4/T8 (L3): non-strictly-increasing RPM bins -> MAP-only ITB-scale ramp (swLoad=50), AN flag cleared; bypass untouched.\n";
}

// --- W4-T6 / W4-T7 / W4-T9: monotonicity, continuity and extreme inputs under random configs -------
static void testW4MonotonicContinuousFuzz() {
  uint32_t rng = 0x17B10AD4UL;
  uint32_t blendCalls = 0U;
  uint32_t totalCalls = 0U;
  int worstStep = 0;
  for (int c = 0; c < 1500; c++) {
    struct m52_adv_config_t cfg = makeDefaultM52Cfg();
    rng = rng * 1664525UL + 1013904223UL;
    const bool inRange = ((rng >> 31) == 0U);          // inside the .ini ranges, or arbitrary EEPROM bytes
    uint8_t bin = (uint8_t)((rng >> 8) % 30U);
    for (int i = 0; i < 6; i++) {
      rng = rng * 1664525UL + 1013904223UL;
      cfg.itbRpmBins[i] = bin;
      bin = (uint8_t)(bin + 1U + ((rng >> 24) % 30U));                    // strictly increasing, <= 30 + 5*30
      rng = rng * 1664525UL + 1013904223UL;
      cfg.itbSwitchTps[i]  = inRange ? (uint8_t)(2U + ((rng >> 8) % 189U)) : (uint8_t)(rng >> 8);
      cfg.itbSwitchLoad[i] = inRange ? (uint8_t)(10U + ((rng >> 16) % 81U)) : (uint8_t)(rng >> 16);
    }
    rng = rng * 1664525UL + 1013904223UL;
    cfg.itbBaroSwitchPct = inRange ? (uint8_t)(50U + ((rng >> 8) % 51U)) : (uint8_t)(rng >> 8);
    cfg.itbBlendBand     = inRange ? (uint8_t)((rng >> 16) % 41U) : (uint8_t)(rng >> 16);
    cfg.tpsFailFallbackPct = (uint8_t)(rng >> 24);
    m52AdvInit();

    for (int rep = 0; rep < 2; rep++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint16_t rpm = (uint16_t)((rng >> 8) % 8000U);
      const uint16_t baro = (uint16_t)(65U + ((rng >> 24) % 44U));
      rng = rng * 1664525UL + 1013904223UL;
      const uint16_t map = (uint16_t)(10U + ((rng >> 8) % 111U));

      // TPS sweep at fixed MAP / RPM: non-decreasing (W4-I3) and no hard step (W4-I4).
      int prev = -1;
      for (int tps = 0; tps <= 200; tps++) {
        itbCheckAgainstSpec(&cfg, map, baro, rpm, (uint8_t)tps);
        const int load = (int)m52State.itbLoad;
        totalCalls++;
        if (prev >= 0) {
          M52_REQUIRE(load >= prev);
          const M52ItbSpec r = specCalcItbLoad(&cfg, map, baro, rpm, tps, false);
          const int width = r.highEdge - r.lowEdge;
          const int an = specAnLoad(tps, r.swTps, r.swLoad);
          const int bound = (((an - r.sdLoad) + width - 1) / width) +
                            (((100 - r.swLoad) + (200 - r.swTps) - 1) / (200 - r.swTps)) + 1;
          M52_REQUIRE((load - prev) <= bound);
          M52_REQUIRE(width >= 2);
          if ((tps > r.lowEdge) && (tps < r.highEdge)) { blendCalls++; }
          if ((load - prev) > worstStep) { worstStep = load - prev; }
        }
        prev = load;
      }
      M52_REQUIRE(prev == 100);                                              // W4-I2 at TPS 200

      // MAP sweep at fixed TPS / RPM: non-decreasing (W4-I3).
      rng = rng * 1664525UL + 1013904223UL;
      const uint8_t tpsFixed = (uint8_t)((rng >> 8) % 201U);
      prev = -1;
      for (uint16_t m = 5U; m <= 130U; m++) {
        itbCheckAgainstSpec(&cfg, m, baro, rpm, tpsFixed);
        totalCalls++;
        M52_REQUIRE((int)m52State.itbLoad >= prev);
        prev = (int)m52State.itbLoad;
      }
    }

    // W4-T9: hostile inputs (baro 0 / < 50, MAP > baro, full 16-bit MAP / baro / RPM, TPS > 200, latched fault).
    for (int k = 0; k < 200; k++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint32_t a = rng;
      rng = rng * 1664525UL + 1013904223UL;
      const uint32_t b = rng;
      uint16_t map;
      uint16_t baro;
      switch ((a >> 29) & 0x7U) {
        case 0U: map = (uint16_t)a; baro = (uint16_t)b; break;
        case 1U: map = (uint16_t)(a % 800U); baro = (uint16_t)(600U + (b % 200U)); break;     // 16/32-bit branch edges
        case 2U: map = (uint16_t)(700U + (a % 60U)); baro = (uint16_t)(b % 1200U); break;
        case 3U: map = (uint16_t)(a % 300U); baro = (uint16_t)(b % 60U); break;               // baro 0 / < 50
        default: map = (uint16_t)(a % 260U); baro = (uint16_t)(50U + (b % 70U)); break;
      }
      pokeTpsFaultFlag(((b >> 20) & 0xFU) == 0U);
      itbCheckAgainstSpec(&cfg, map, baro, (uint16_t)(b >> 12), (uint8_t)(a >> 16));
      totalCalls++;
    }
    pokeTpsFaultFlag(false);
  }
  M52_REQUIRE(totalCalls > 200000UL && blendCalls > 20000UL);
  std::cout << "[PASS] w04 W4-T6/T7/T9: " << totalCalls << " calls over 1,500 random configs match the spec model; load monotonic in TPS and MAP, "
               "max 1-count step " << worstStep << " (within W4-I4), hostile inputs <= 100.\n";
}

// W4-T12 parity: the exact points asserted on the ATmega2560 in test_m52_perf.cpp (simavr, Gate 4).
static void testW4AvrParityPoints() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  M52_REQUIRE(itbStep(&cfg, 34U, 92U, 800U, 0U) == 20U);
  M52_REQUIRE(itbStep(&cfg, 82U, 92U, 2500U, 18U) == 50U);
  M52_REQUIRE(itbStep(&cfg, 92U, 92U, 5500U, 200U) == 100U);
  struct m52_adv_config_t wide = cfg;
  for (int i = 0; i < 6; i++) { wide.itbSwitchTps[i] = 190U; }
  wide.itbBlendBand = 40U;
  M52_REQUIRE(itbStep(&wide, 92U, 92U, 5500U, 200U) == 100U);
  M52_REQUIRE(itbStep(&wide, 40U, 92U, 5500U, 195U) == 62U);      // blend: band clamped 40 -> 10 (180..200)
  M52_REQUIRE(itbStep(&wide, 40U, 92U, 5500U, 180U) == 24U);
  struct m52_adv_config_t inv = cfg;
  static const uint8_t invBins[6] = { 8U, 15U, 12U, 25U, 40U, 70U };
  for (int i = 0; i < 6; i++) { inv.itbRpmBins[i] = invBins[i]; }
  // FW v3.1: non-monotonic RPM bins -> MAP-only on the ITB % scale (swLoad=50, 46*50/82 = 28) and ramp to 100 at baro.
  M52_REQUIRE(itbStep(&inv, 46U, 92U, 2500U, 30U) == 28U);
  M52_REQUIRE(itbStep(&inv, 92U, 92U, 2500U, 30U) == 100U);
  struct m52_adv_config_t mid = cfg;
  for (int i = 0; i < 6; i++) { mid.itbSwitchTps[i] = 100U; }
  mid.itbBlendBand = 100U;                                         // width 200: largest alpha numerator
  M52_REQUIRE(itbStep(&mid, 30U, 100U, 3000U, 199U) == 98U);
  M52_REQUIRE(itbStep(&mid, 30U, 100U, 3000U, 101U) == 33U);
  M52_REQUIRE(itbStep(&mid, 700U, 1000U, 3000U, 50U) == 41U);      // 16-bit product edge (MAP 700 x swLoad)
  M52_REQUIRE(itbStep(&mid, 800U, 1000U, 3000U, 50U) == 46U);      // 32-bit branch (MAP > 728)
  std::cout << "[PASS] w04 W4-T12 parity: host reproduces the simavr ITB load points.\n";
}

static void runW04ItbLoadSuite() {
  testW4GridIdenticalToHead();
  testW4TpsFaultUsesMapLoad();
  testW4EffectiveBand();
  testW4BinsValidationAndBypass();
  testW4MonotonicContinuousFuzz();
  testW4AvrParityPoints();
}

// =============================================================================================
// w05_charge_temp_airden suite -- docs/specs/w05_charge_temp_airden.md section 7.1 (W5-T1..T11)
// =============================================================================================

// m52CalcChargeTemp() as on HEAD cd75f35 (pre-w05), regression oracle (valid for sensor-range inputs).
static int headChargeTemp(const struct m52_adv_config_t *cfg, int iat, int clt, uint16_t rpm, int load) {
  if (cfgErasedOrNull(cfg) || ((cfg->m52AdvFlags & M52_FLAG_CHARGE_TEMP) == 0U) ||
      (cfg->ctRpmBins[5] <= cfg->ctRpmBins[0])) {
    return iat;
  }
  const uint8_t rpm100 = (rpm >= 25500U) ? (uint8_t)255U : (uint8_t)(rpm / 100U);
  int wLow  = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightLow, 6U);
  int wHigh = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightHigh, 6U);
  if (wLow > 100)  { wLow = 100; }
  if (wHigh > 100) { wHigh = 100; }
  if (load > 100)  { load = 100; }
  int w;
  if (load <= 25)      { w = wLow; }
  else if (load >= 85) { w = wHigh; }
  else                 { w = wLow + (((wHigh - wLow) * (load - 25)) / 60); }
  int ct = iat + (((clt - iat) * w) / 100);
  if (ct < -40) { ct = -40; }
  if (ct > 150) { ct = 150; }
  return ct;
}

// Independent model of the w05 SPEC (3.2b) in 64-bit maths, exposing the intermediate terms.
struct M52CtSpec {
  bool    bypass;
  int     weight;
  int     maxRise;
  int64_t rise;        // after the cap
  int     ct;
};

static M52CtSpec specChargeTemp(const struct m52_adv_config_t *cfg, int iat, int clt, uint32_t rpm, int load) {
  M52CtSpec r;
  std::memset(&r, 0, sizeof(r));
  bool ok = !cfgErasedOrNull(cfg) && ((cfg->m52AdvFlags & M52_FLAG_CHARGE_TEMP) != 0U);
  for (int i = 0; ok && (i < 5); i++) {
    if (cfg->ctRpmBins[i + 1] <= cfg->ctRpmBins[i]) { ok = false; }
  }
  if (!ok) { r.bypass = true; r.ct = iat; return r; }
  const uint8_t rpm100 = (rpm >= 25500U) ? (uint8_t)255U : (uint8_t)(rpm / 100U);
  int wLow  = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightLow, 6U);
  int wHigh = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightHigh, 6U);
  if (wLow > 100)  { wLow = 100; }
  if (wHigh > 100) { wHigh = 100; }
  if (load > 100)  { load = 100; }
  if (load <= 25)      { r.weight = wLow; }
  else if (load >= 85) { r.weight = wHigh; }
  else                 { r.weight = wLow + (((wHigh - wLow) * (load - 25)) / 60); }
  int cltB = clt;
  if (cltB > 130) { cltB = 130; }
  if (cltB < -40) { cltB = -40; }
  r.rise = (((int64_t)cltB - (int64_t)iat) * (int64_t)r.weight) / 100;
  r.maxRise = (load >= 85) ? 0 : ((load > 70) ? (2 * (85 - load)) : 30);
  if (r.rise > (int64_t)r.maxRise) { r.rise = (int64_t)r.maxRise; }
  int64_t ct = (int64_t)iat + r.rise;
  if (ct < -40) { ct = -40; }
  if (ct > 150) { ct = 150; }
  r.ct = (int)ct;
  return r;
}

static int ctStep(const struct m52_adv_config_t *cfg, int16_t iat, int16_t clt, uint16_t rpm, uint8_t load) {
  const struct m52_adv_state_t before = m52State;
  const int16_t ct = m52CalcChargeTemp(cfg, iat, clt, rpm, load);
  M52_REQUIRE(ct == m52State.chargeTempC);
  M52_REQUIRE(before.statusFlags == m52State.statusFlags && before.itbLoad == m52State.itbLoad &&
              before.nlTpsPct2 == m52State.nlTpsPct2 && before.tpsFaultCounter == m52State.tpsFaultCounter &&
              before.xtauPuddle_us == m52State.xtauPuddle_us && before.xtauLastMs == m52State.xtauLastMs &&
              before.xtauRemNum == m52State.xtauRemNum && before.revHardLatched == m52State.revHardLatched &&
              before.egoLastStepMs == m52State.egoLastStepMs);
  return (int)ct;
}

// One grid point: w05 vs HEAD vs spec model, with the W5 invariants.
static void ctCheckPoint(const struct m52_adv_config_t &cfg, int iat, int clt, uint16_t rpm, int load,
                         uint32_t &identical, uint32_t &richer) {
  const int ct = (int)m52CalcChargeTemp(&cfg, (int16_t)iat, (int16_t)clt, rpm, (uint8_t)load);
  const int head = headChargeTemp(&cfg, iat, clt, rpm, load);
  const M52CtSpec r = specChargeTemp(&cfg, iat, clt, rpm, load);
  bool ok = (ct == r.ct) && (ct >= -40) && (ct <= 150);
  ok = ok && (ct <= head);                                                   // only ever on the rich side of HEAD
  if ((load <= 70) && (clt <= 130) && ((head - iat) <= 30)) { ok = ok && (ct == head); }    // W5-T1: unaffected regime
  if (load >= 85) { ok = ok && (ct <= ((iat < -40) ? -40 : iat)); }                          // W5-I1 (WOT)
  ok = ok && (ct <= (iat + r.maxRise));                                      // W5-I2 (iat >= -40 on the grid)
  if (!ok) {
    std::fprintf(stderr, "W5 grid mismatch iat=%d clt=%d rpm=%u load=%d: w05=%d head=%d spec=%d\n",
                 iat, clt, (unsigned)rpm, load, ct, head, r.ct);
    M52_REQUIRE(false);
  }
  if (ct == head) { identical++; } else { richer++; }
}

static uint16_t ctGridRpm(int i) {     // {0, 800..7000 step 100, 25500, 65535}
  if (i == 0) { return 0U; }
  if (i == 64) { return 25500U; }
  if (i == 65) { return 65535U; }
  return (uint16_t)(800 + (100 * (i - 1)));
}

// --- W5-T1 / W5-T2 / W5-T3: grid vs HEAD and vs the spec formula -----------------------------------
// The literal grid of the spec (IAT -40..150 x CLT -40..215 x 66 RPM x load 0..100 = 326 M points)
// takes ~1 min under UBSan, so by default it is covered in two exhaustive slices; set M52_FULL_GRID=1
// to run the literal grid (done once for this wave, see the swarm result).
static void testW5GridVsHeadAndSpec() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  uint32_t identical = 0U;
  uint32_t richer = 0U;
  const char *full = std::getenv("M52_FULL_GRID");
  if ((full != NULL) && (full[0] == '1')) {
    for (int ri = 0; ri < 66; ri++) {
      for (int load = 0; load <= 100; load++) {
        for (int iat = -40; iat <= 150; iat++) {
          for (int clt = -40; clt <= 215; clt++) { ctCheckPoint(cfg, iat, clt, ctGridRpm(ri), load, identical, richer); }
        }
      }
    }
  } else {
    // Slice A: every (RPM, load) pair of the grid x a coarse IAT / CLT lattice that includes all edges.
    for (int ri = 0; ri < 66; ri++) {
      for (int load = 0; load <= 100; load++) {
        for (int iat = -40; iat <= 150; iat += ((iat < 143) ? 7 : 1)) {
          for (int clt = -40; clt <= 215; clt += ((clt < 206) ? 9 : 1)) { ctCheckPoint(cfg, iat, clt, ctGridRpm(ri), load, identical, richer); }
        }
      }
    }
    // Slice B: the full IAT x CLT plane for every distinct (weight, rise cap) the grid can produce
    // (the result depends on RPM / load only through these two terms).
    static bool seen[101][31];
    std::memset(seen, 0, sizeof(seen));
    uint32_t planes = 0U;
    for (int ri = 0; ri < 66; ri++) {
      for (int load = 0; load <= 100; load++) {
        const M52CtSpec r = specChargeTemp(&cfg, 20, 90, ctGridRpm(ri), load);
        if (seen[r.weight][r.maxRise]) { continue; }
        seen[r.weight][r.maxRise] = true;
        planes++;
        for (int iat = -40; iat <= 150; iat++) {
          for (int clt = -40; clt <= 215; clt++) { ctCheckPoint(cfg, iat, clt, ctGridRpm(ri), load, identical, richer); }
        }
      }
    }
    M52_REQUIRE(planes >= 40U);
  }
  M52_REQUIRE(identical > 1000000UL && richer > 100000UL);

  // W5-T3 / W5-I3: continuity along the load axis (incl. the 70..85 % taper) over the sensor range.
  int worst = 0;
  static const uint16_t rpms[6] = { 0U, 800U, 1500U, 3200U, 6500U, 65535U };
  for (int ri = 0; ri < 6; ri++) {
    const int wLow  = specChargeTemp(&cfg, 0, 0, rpms[ri], 0).weight;
    const int wHigh = specChargeTemp(&cfg, 0, 0, rpms[ri], 100).weight;
    for (int iat = -40; iat <= 215; iat += 3) {
      for (int clt = -40; clt <= 215; clt += 3) {
        const int bound = (((absInt(clt - iat) * absInt(wHigh - wLow)) + 5999) / 6000) + 3;
        int prev = (int)m52CalcChargeTemp(&cfg, (int16_t)iat, (int16_t)clt, rpms[ri], 0U);
        for (int load = 1; load <= 100; load++) {
          const int ct = (int)m52CalcChargeTemp(&cfg, (int16_t)iat, (int16_t)clt, rpms[ri], (uint8_t)load);
          M52_REQUIRE(absInt(ct - prev) <= bound);
          if (absInt(ct - prev) > worst) { worst = absInt(ct - prev); }
          prev = ct;
        }
      }
    }
  }
  std::cout << "[PASS] w05 W5-T1/T2/T3: " << (identical + richer) << " grid points -- " << identical
            << " identical to HEAD cd75f35, " << richer << " cooler (richer) only; WOT never above IAT; max load step "
            << worst << " C (W5-I3).\n";
}

// --- W5-T4 / W5-T5 / W5-T7 / W5-T8: heat-soak table, CLT ceiling, bins, bypass ----------------------
static void testW5HeatSoakAndGuards() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  // W5-T4: measured heat-soak CLT 108 / IAT 66 (values from the spec formula; 800 rpm / 20 % = 82).
  static const uint16_t rpms[4] = { 800U, 1500U, 3200U, 6500U };
  static const uint8_t loads[5] = { 20U, 50U, 84U, 90U, 100U };
  static const int expect[4][5] = { { 82, 78, 68, 66, 66 }, { 79, 75, 68, 66, 66 }, { 72, 70, 67, 66, 66 }, { 67, 67, 66, 66, 66 } };
  for (int r = 0; r < 4; r++) {
    for (int l = 0; l < 5; l++) {
      M52_REQUIRE(ctStep(&cfg, 66, 108, rpms[r], loads[l]) == expect[r][l]);
      M52_REQUIRE(specChargeTemp(&cfg, 66, 108, rpms[r], loads[l]).ct == expect[r][l]);
    }
  }
  M52_REQUIRE(headChargeTemp(&cfg, 66, 108, 1500U, 90) > 66);       // C1 on HEAD: leaner than plain IAT at WOT

  // W5-T5 (C3): CLT above the 130 C ceiling behaves exactly as 130 C; the rise is capped at 30 C.
  static const int16_t hotClt[5] = { 215, 150, 131, 130, 32767 };
  for (int i = 0; i < 5; i++) {
    for (int iat = -40; iat <= 150; iat += 5) {
      for (int load = 0; load <= 100; load += 5) {
        const int ct = ctStep(&cfg, (int16_t)iat, hotClt[i], 800U, (uint8_t)load);
        M52_REQUIRE(ct == ctStep(&cfg, (int16_t)iat, 130, 800U, (uint8_t)load));
        M52_REQUIRE((ct - iat) <= 30);
      }
    }
  }
  M52_REQUIRE(ctStep(&cfg, 30, 215, 800U, 20U) == 60);                // spec example (HEAD: 104 C = -17 % fuel)
  M52_REQUIRE(headChargeTemp(&cfg, 30, 215, 800U, 20) == 104);
  // Engine colder than the air: negative rise is NOT limited (rich side).
  M52_REQUIRE(ctStep(&cfg, 60, 20, 800U, 20U) == 44);
  M52_REQUIRE(ctStep(&cfg, 60, -40, 800U, 20U) == 20 && ctStep(&cfg, 60, -32768, 800U, 20U) == 20);

  // W5-T7 (C5) + W5-T8: non-strictly-increasing RPM axis and bypass -> plain IAT (upstream behaviour).
  static const uint8_t badBins[5][6] = {
    { 8U, 14U, 14U, 32U, 45U, 65U }, { 8U, 14U, 12U, 32U, 45U, 65U }, { 65U, 14U, 22U, 32U, 45U, 8U },
    { 20U, 20U, 20U, 20U, 20U, 20U }, { 0U, 0U, 0U, 0U, 0U, 0U } };
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t flagOff = cfg;
  flagOff.m52AdvFlags = (uint8_t)(flagOff.m52AdvFlags & (uint8_t)(~M52_FLAG_CHARGE_TEMP));
  struct m52_adv_config_t bad[5];
  const struct m52_adv_config_t *plain[9] = { &zeroCfg, &ffCfg, NULL, &flagOff, &bad[0], &bad[1], &bad[2], &bad[3], &bad[4] };
  for (int k = 0; k < 5; k++) {
    bad[k] = cfg;
    for (int i = 0; i < 6; i++) { bad[k].ctRpmBins[i] = badBins[k][i]; }
  }
  static const int16_t iats[7] = { -32768, -41, -40, 35, 150, 151, 32767 };
  for (int c = 0; c < 9; c++) {
    for (int i = 0; i < 7; i++) {
      for (int load = 0; load <= 255; load += 51) {
        M52_REQUIRE(ctStep(plain[c], iats[i], 108, 2500U, (uint8_t)load) == (int)iats[i]);      // W5-I5
      }
    }
  }
  M52_REQUIRE(headChargeTemp(&bad[1], 66, 108, 1300U, 20) != 66);     // HEAD accepted the internal inversion
  std::cout << "[PASS] w05 W5-T4/T5/T7/T8: heat-soak table (800 rpm / 20 % = 82 C, WOT = IAT), CLT ceiling 130 C + 30 C rise cap, bad bins / bypass = IAT.\n";
}

// --- W5-T6: fuzz over the complete int16 / uint16 input space with random configs -------------------
static void testW5ChargeTempFuzz() {
  struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  uint32_t rng = 0xC7A1D05EUL;
  uint32_t active = 0U;
  uint32_t capped = 0U;
  for (uint32_t iter = 0; iter < 500000UL; iter++) {
    rng = rng * 1664525UL + 1013904223UL;
    if ((iter % 61U) == 0U) {
      const uint32_t kind = (rng >> 29) % 4U;
      cfg = makeDefaultM52Cfg();
      uint32_t r = rng;
      if (kind == 1U) {                                    // random weights on a valid axis
        for (int i = 0; i < 6; i++) {
          r = r * 1664525UL + 1013904223UL; cfg.ctCltWeightLow[i] = (uint8_t)(r >> 24);
          r = r * 1664525UL + 1013904223UL; cfg.ctCltWeightHigh[i] = (uint8_t)(r >> 24);
        }
      } else if (kind == 2U) {                             // fully random 94 bytes
        uint8_t *raw = (uint8_t *)&cfg;
        for (size_t i = 0; i < sizeof(cfg); i++) { r = r * 1664525UL + 1013904223UL; raw[i] = (uint8_t)(r >> 24); }
      } else if (kind == 3U) {                             // random weights, random strictly increasing axis
        uint8_t bin = (uint8_t)((r >> 8) % 20U);
        for (int i = 0; i < 6; i++) {
          r = r * 1664525UL + 1013904223UL;
          cfg.ctRpmBins[i] = bin;
          bin = (uint8_t)(bin + 1U + ((r >> 24) % 40U));
          cfg.ctCltWeightLow[i] = (uint8_t)(r >> 8);
          cfg.ctCltWeightHigh[i] = (uint8_t)(r >> 16);
        }
      }
    }
    rng = rng * 1664525UL + 1013904223UL;
    const uint32_t a = rng;
    rng = rng * 1664525UL + 1013904223UL;
    const uint32_t b = rng;
    int16_t iat;
    int16_t clt;
    if (((a >> 30) & 0x3U) == 0U) {                        // sensor range
      iat = (int16_t)(-40 + (int16_t)((a >> 8) % 256U));
      clt = (int16_t)(-40 + (int16_t)((b >> 8) % 256U));
    } else {                                               // complete int16 space incl. the extremes
      iat = (int16_t)(uint16_t)(a >> 8);
      clt = (int16_t)(uint16_t)(b >> 8);
      if (((a >> 26) & 0xFU) == 0U) { iat = (int16_t)(((b >> 31) != 0U) ? 32767 : -32768); }
      if (((b >> 26) & 0xFU) == 0U) { clt = (int16_t)(((a >> 31) != 0U) ? 32767 : -32768); }
    }
    const uint16_t rpm = (uint16_t)(b >> 4);
    const uint8_t load = (uint8_t)(a >> 2);

    const int ct = ctStep(&cfg, iat, clt, rpm, load);
    const M52CtSpec r = specChargeTemp(&cfg, (int)iat, (int)clt, rpm, (int)load);
    M52_REQUIRE(ct == r.ct);
    if (r.bypass) {
      M52_REQUIRE(ct == (int)iat);                                         // W5-I5
    } else {
      active++;
      M52_REQUIRE(ct >= -40 && ct <= 150);                                 // W5-I4
      const int eff = (load > 100U) ? 100 : (int)load;
      const int cap = (eff >= 85) ? 0 : ((eff > 70) ? (2 * (85 - eff)) : 30);
      int64_t top = (int64_t)iat + (int64_t)cap;                           // W5-I2 before the final clamp
      if (top < -40) { top = -40; }
      if (top > 150) { top = 150; }
      M52_REQUIRE((int64_t)ct <= top);
      if (eff >= 85) { M52_REQUIRE(ct <= (((int)iat < -40) ? -40 : (int)iat)); }      // W5-I1
      if (r.rise == (int64_t)r.maxRise) { capped++; }
    }
  }
  M52_REQUIRE(active > 300000UL && capped > 20000UL);
  std::cout << "[PASS] w05 W5-T6 fuzz: 500,000 calls (full int16 IAT / CLT, uint16 RPM, random configs; " << active
            << " active, " << capped << " at the rise cap) match the spec model; W5-I1/I2/I4, 0 UBSan issues.\n";
}

// --- W5-T9: load proxy for the charge-temp blend (C2) ---------------------------------------------
static void testW5LoadProxy() {
  // ITB fuel active: fuelLoad is already the ITB load in % -> clamp to 0..100.
  M52_REQUIRE(m52ChargeTempLoadPct(true, -1, 0U, 92U) == 0U && m52ChargeTempLoadPct(true, 0, 255U, 92U) == 0U);
  M52_REQUIRE(m52ChargeTempLoadPct(true, 50, 10U, 92U) == 50U && m52ChargeTempLoadPct(true, 100, 10U, 92U) == 100U);
  M52_REQUIRE(m52ChargeTempLoadPct(true, 150, 10U, 92U) == 100U && m52ChargeTempLoadPct(true, 32767, 10U, 0U) == 100U);
  M52_REQUIRE(m52ChargeTempLoadPct(true, -32768, 10U, 92U) == 0U);
  // ITB off: fuelLoad is MAP in kPa (or TPS x 2) -> use MAP / baro instead (fuelLoad ignored).
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 78U, 80U) == 97U);                  // spec: altitude WOT (was "78" -> leaner)
  M52_REQUIRE(m52ChargeTempLoadPct(false, 200, 78U, 80U) == 97U && m52ChargeTempLoadPct(false, -5, 78U, 80U) == 97U);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 92U, 92U) == 100U && m52ChargeTempLoadPct(false, 0, 0U, 92U) == 0U);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 78U, 0U) == 78U && m52ChargeTempLoadPct(false, 0, 78U, 49U) == 78U);   // baro < 50 -> 100
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 78U, 50U) == 100U && m52ChargeTempLoadPct(false, 0, 24U, 50U) == 48U);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 255U, 255U) == 100U && m52ChargeTempLoadPct(false, 0, 1000U, 255U) == 100U);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 1000U, 108U) == 100U && m52ChargeTempLoadPct(false, 0, 92U, 108U) == 85U);
  const struct m52_adv_state_t before = m52State;
  for (int fuelLoad = -32768; fuelLoad <= 32767; fuelLoad += 13) {
    const int expect = (fuelLoad <= 0) ? 0 : ((fuelLoad >= 100) ? 100 : fuelLoad);
    M52_REQUIRE((int)m52ChargeTempLoadPct(true, (int16_t)fuelLoad, (uint16_t)(fuelLoad & 0x3FF), (uint8_t)(fuelLoad & 0xFF)) == expect);
  }
  static const uint16_t maps[8] = { 0U, 1U, 78U, 92U, 255U, 256U, 1000U, 65535U };
  for (int baro = 0; baro <= 255; baro++) {
    for (int m = 0; m < 8; m++) {
      for (uint16_t extra = 0U; extra <= 300U; extra = (uint16_t)(extra + 7U)) {
        const uint32_t map = (m == 0) ? (uint32_t)extra : (uint32_t)maps[m];
        const uint32_t mapC = (map > 255U) ? 255U : map;
        const uint32_t baroC = (baro < 50) ? 100U : (uint32_t)baro;
        const uint32_t pct = (mapC * 100U) / baroC;
        M52_REQUIRE((uint32_t)m52ChargeTempLoadPct(false, (int16_t)extra, (uint16_t)map, (uint8_t)baro) == ((pct > 100U) ? 100U : pct));   // W5-I6
      }
    }
  }
  // Whole 16-bit MAP range: the 255 kPa clamp must come BEFORE the x100 (a 16-bit product on the AVR).
  for (uint32_t map = 0U; map <= 65535U; map += ((map < 1100U) ? 1U : 61U)) {
    for (int baro = 0; baro <= 255; baro += ((baro < 60) ? 1 : 5)) {
      const uint32_t mapC = (map > 255U) ? 255U : map;
      const uint32_t baroC = (baro < 50) ? 100U : (uint32_t)baro;
      const uint32_t pct = (mapC * 100U) / baroC;
      M52_REQUIRE((uint32_t)m52ChargeTempLoadPct(false, 0, (uint16_t)map, (uint8_t)baro) == ((pct > 100U) ? 100U : pct));
    }
  }
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 32768U, 50U) == 100U && m52ChargeTempLoadPct(false, 0, 700U, 100U) == 100U);
  M52_REQUIRE(std::memcmp(&before.xtauPuddle_us, &m52State.xtauPuddle_us, sizeof(before.xtauPuddle_us)) == 0 &&
              before.statusFlags == m52State.statusFlags && before.chargeTempC == m52State.chargeTempC);    // pure

  // End-to-end C2: StageA (ITB off) at altitude, WOT in heat-soak -> charge temp = IAT (never leaner).
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint8_t proxy = m52ChargeTempLoadPct(false, 78, 78U, 80U);
  M52_REQUIRE(ctStep(&cfg, 66, 108, 1500U, proxy) == 66);
  M52_REQUIRE(headChargeTemp(&cfg, 66, 108, 1500U, 78) > 66);                    // HEAD: MAP kPa used as "load 78 %"
  std::cout << "[PASS] w05 W5-T9 (C2): charge-temp load proxy = ITB % when ITB fuel is active, else MAP*100/baro (78 kPa @ baro 80 -> 97 %).\n";
}

// --- W5-T10: source guard for the hook in corrections.cpp -------------------------------------------
static void testW5CorrectionsSourceGuard() {
  std::string root;
  const std::string self(__FILE__);
  const size_t tail = self.rfind("tests/test_m52_advanced.cpp");
  if (tail != std::string::npos) { root = self.substr(0, tail); }
  const std::string roots[3] = { root, std::string("./"), std::string("../") };
  std::string raw;
  bool found = false;
  for (int i = 0; (i < 3) && !found; i++) {
    found = readTextFile(roots[i] + "speeduino-m52-adv/speeduino/corrections.cpp", raw);
  }
  M52_REQUIRE(found);                                   // fail closed
  const std::string s = stripCommentsAndWhitespace(raw);
  M52_REQUIRE(countOccurrences(s,
      "bytecorrectionIATDensity(void){byteIATValue=100;"
      "#ifdefined(M52_ADV_FORK)"
      "uint8_tm52LoadPct=m52ChargeTempLoadPct(m52UseItbForFuel(M52_CFG),currentStatus.fuelLoad,currentStatus.MAP,currentStatus.baro);"
      "int16_teffChargeTemp=m52CalcChargeTemp(M52_CFG,currentStatus.IAT,currentStatus.coolant,currentStatus.RPM,m52LoadPct);"
      "IATValue=table2D_getValue(&IATDensityCorrectionTable,effChargeTemp+CALIBRATION_TEMPERATURE_OFFSET);"
      "#else"
      "IATValue=table2D_getValue(&IATDensityCorrectionTable,currentStatus.IAT+CALIBRATION_TEMPERATURE_OFFSET);"
      "#endif"
      "returnIATValue;}") == 1U);
  // (the load proxy is also used by the w07 EGO high-load inhibit in correctionAFRClosedLoop())
  M52_REQUIRE(countOccurrences(s, "m52CalcChargeTemp(") == 1U && countOccurrences(s, "m52ChargeTempLoadPct(") == 2U);
  std::cout << "[PASS] w05 W5-T10 source guard: correctionIATDensity() feeds m52CalcChargeTemp with the unit-consistent load proxy; upstream #else intact.\n";
}

// W5-T13 parity: the exact points asserted on the ATmega2560 in test_m52_perf.cpp (simavr, Gate 4).
static void testW5AvrParityPoints() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  M52_REQUIRE(ctStep(&cfg, 55, 90, 800U, 22U) == 69);
  M52_REQUIRE(ctStep(&cfg, 66, 108, 800U, 20U) == 82);
  M52_REQUIRE(ctStep(&cfg, 66, 108, 1500U, 90U) == 66);
  M52_REQUIRE(ctStep(&cfg, 66, 108, 1500U, 84U) == 68);
  M52_REQUIRE(ctStep(&cfg, 30, 215, 800U, 20U) == 60);
  M52_REQUIRE(ctStep(&cfg, 60, 20, 800U, 20U) == 44);
  M52_REQUIRE(ctStep(&cfg, 32767, -32768, 800U, 20U) == 150 && ctStep(&cfg, -32768, 32767, 800U, 20U) == -40);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 78U, 80U) == 97U);
  M52_REQUIRE(m52ChargeTempLoadPct(true, 150, 78U, 80U) == 100U);
  M52_REQUIRE(m52ChargeTempLoadPct(false, 0, 700U, 100U) == 100U && m52ChargeTempLoadPct(false, 0, 1000U, 255U) == 100U);
  std::cout << "[PASS] w05 W5-T13 parity: host reproduces the simavr charge-temp points.\n";
}

static void runW05ChargeTempSuite() {
  testW5GridVsHeadAndSpec();
  testW5HeatSoakAndGuards();
  testW5ChargeTempFuzz();
  testW5LoadProxy();
  testW5CorrectionsSourceGuard();
  testW5AvrParityPoints();
}

// =============================================================================================
// w06_rev_limiter_catalyst suite -- docs/specs/w06_rev_limiter_catalyst.md section 7.1 (W6-T1..T8)
// =============================================================================================
// Host model of checkRevLimit() (engineProtection.cpp), of the soft limiter timer
// (corrections.cpp correctionSoftRevLimit) and of the Full / Rolling cut block of the main loop
// (speeduino.ino), fed by the REAL m52EvalHardRevCut / m52GetEffectiveSoftRevLim / m52RevHystEnabled /
// m52CatalystSafeProtectType. testW6SourceGuards() pins the production text to this model.

enum { kProtOff = 0, kProtIgn = 1, kProtFuel = 2, kProtBoth = 3 };          // PROTECT_CUT_*
enum { kRevNone = 0, kRevFixed = 1, kRevCoolant = 2 };                        // HARD_REV_*
enum { kCutFull = 0, kCutRolling = 1 };                                       // HARD_CUT_*
enum { kVarUpstream = 0, kVarHead = 1, kVarW06 = 2, kVarF1ce = 3 };           // #else / HEAD a6e3264 fork / current code (W6 + W10 Rev A1) / W6 as committed up to 74d5ab1

struct M52RevPages {
  uint8_t engineProtectType;
  uint8_t hardRevMode;
  uint8_t hardCutType;
  uint8_t SoftRevLim;            // RPM / 100
  uint8_t HardRevLim;            // RPM / 100
  uint8_t SoftLimMax;            // 0.1 s
  uint8_t SoftLimRetard;         // deg (relative mode)
  uint8_t coolantLimit;          // table2D_getValue(&coolantProtectTable, ...)
  uint8_t engineProtectMaxRPM;   // RPM / 100
  uint8_t lnchHardLim;           // RPM / 100
  uint8_t StgCycles;
  int8_t  rollingDelta0;         // rollingProtRPMDelta[0] (RPM / 10, negative)
  uint8_t rollingCutPercent;     // rollingCutTable lookup below the limit
  bool    nonSequential4Stroke;  // revolutionsToCut == 4 (wasted COP 6+3)
};

struct M52RevSim {
  uint8_t  softLimitTime;
  bool     hrdlim;               // BIT_STATUS2_HRDLIM
  bool     sftlim;               // BIT_STATUS2_SFTLIM
  bool     protRpm;              // ENGINE_PROTECT_BIT_RPM
  bool     protCoolant;          // ENGINE_PROTECT_BIT_COOLANT
  uint8_t  fuelChannelsOn;
  uint8_t  ignitionChannelsOn;
  uint8_t  ignitionChannelsPending;
  uint32_t startRevolutions;
  uint32_t rollingCutLastRev;
  uint32_t rnd;
};

struct M52RevInputs {
  uint16_t rpm;
  bool     tick10Hz;
  bool     protectLimitActive;   // checkBoostLimit() || checkOilPressureLimit() || checkAFRLimit()
  bool     launchingHard;
  bool     flatShiftingHard;
  uint16_t clutchEngagedRPM;
};

static M52RevPages makeTuneRevPages() {       // all project tunes
  M52RevPages pg;
  std::memset(&pg, 0, sizeof(pg));
  pg.engineProtectType = kProtFuel;
  pg.hardRevMode = kRevFixed;
  pg.hardCutType = kCutFull;
  pg.SoftRevLim = 66U;
  pg.HardRevLim = 68U;
  pg.SoftLimMax = 10U;
  pg.SoftLimRetard = 6U;
  pg.coolantLimit = 255U;
  pg.engineProtectMaxRPM = 16U;
  pg.lnchHardLim = 40U;
  pg.StgCycles = 0U;
  pg.rollingDelta0 = -30;
  pg.rollingCutPercent = 50U;
  pg.nonSequential4Stroke = true;
  return pg;
}

static void revSimInit(M52RevSim &sim) {
  std::memset(&sim, 0, sizeof(sim));
  sim.fuelChannelsOn = 0xFFU;
  sim.ignitionChannelsOn = 0xFFU;
  sim.startRevolutions = 100U;
  sim.rnd = 0x52D10001UL;
}

static uint8_t simRandom1to100(M52RevSim &sim) {
  sim.rnd = sim.rnd * 1664525UL + 1013904223UL;
  return (uint8_t)(1U + ((sim.rnd >> 16) % 100U));
}

// currentStatus.RPMdiv100 exactly as loop() publishes it: div100() ROUNDS to nearest in 16-bit arithmetic
// (maths.h UDIV_ROUND_CLOSEST), so the upstream limiters act from (limit * 100 - 50) rpm. Until Wave 10 this model
// used rpm / 100 (floor), which hid a 50 rpm bypass mismatch of HRDLIM / SFTLIM on the real firmware (W10 S5).
static uint8_t simRpmDiv100(uint16_t rpm) { return (uint8_t)((uint16_t)(rpm + 50U) / 100U); }

// correctionSoftRevLimit(): returns the ignition advance after the soft limiter.
static int simSoftRevLimit(const struct m52_adv_config_t *cfg, const M52RevPages &pg, M52RevSim &sim,
                           const M52RevInputs &in, int advance, int variant) {
  sim.sftlim = false;
  bool enabled;
  bool atLimit;
  if (variant == kVarUpstream) {
    enabled = (pg.engineProtectType == kProtIgn) || (pg.engineProtectType == kProtBoth);
    atLimit = (simRpmDiv100(in.rpm) >= pg.SoftRevLim);
  } else {
    enabled = (pg.engineProtectType == kProtIgn) || (pg.engineProtectType == kProtBoth) ||
              (m52RevHystEnabled(cfg) && (pg.engineProtectType == kProtFuel));
    const bool exactRpm = (in.rpm >= m52GetEffectiveSoftRevLim(cfg, (uint16_t)((uint16_t)pg.SoftRevLim * 100U)));
    if (variant == kVarW06) {                             // W10 Rev A1: bypass == upstream literal on RPMdiv100
      atLimit = m52RevHystEnabled(cfg) ? exactRpm : (simRpmDiv100(in.rpm) >= pg.SoftRevLim);
    } else {
      atLimit = exactRpm;
    }
  }
  if (enabled) {
    if (atLimit) {
      sim.sftlim = true;
      if (sim.softLimitTime < pg.SoftLimMax) {
        advance -= (int)pg.SoftLimRetard;                 // SOFT_LIMIT_RELATIVE
        if (in.tick10Hz) { sim.softLimitTime++; }
      }
    } else if (in.tick10Hz) {
      sim.softLimitTime = 0U;
    }
  }
  return advance;
}

// checkRevLimit(): returns currentLimitRPM (RPM / 100), sets HRDLIM / protect bits.
static uint8_t simCheckRevLimit(const struct m52_adv_config_t *cfg, const M52RevPages &pg, M52RevSim &sim,
                                uint16_t rpm, int variant) {
  uint8_t currentLimitRPM = 255U;
  const uint8_t rpmDiv100 = simRpmDiv100(rpm);
  sim.protRpm = false;
  sim.hrdlim = false;
  sim.protCoolant = false;
  if (pg.engineProtectType != kProtOff) {
    if (pg.hardRevMode == kRevFixed) {
      currentLimitRPM = pg.HardRevLim;
      bool cut;
      if (variant == kVarUpstream) {
        cut = (rpmDiv100 >= pg.HardRevLim) || ((sim.softLimitTime > pg.SoftLimMax) && (rpmDiv100 >= pg.SoftRevLim));
      } else {
        const uint16_t hardLimRpm = (uint16_t)((uint16_t)pg.HardRevLim * 100U);
        const uint16_t effSoftLimRpm = m52GetEffectiveSoftRevLim(cfg, (uint16_t)((uint16_t)pg.SoftRevLim * 100U));
        const bool m52Timeout = (pg.SoftLimMax > 0U) && (sim.softLimitTime >= pg.SoftLimMax) && (rpm >= effSoftLimRpm);
        if (variant == kVarHead) {
          cut = m52EvalHardRevCut(cfg, rpm, hardLimRpm) || m52Timeout;
        } else if (variant == kVarF1ce) {
          cut = m52EvalHardRevCut(cfg, rpm, hardLimRpm) ||
                (m52RevHystEnabled(cfg) ? m52Timeout
                                        : ((sim.softLimitTime > pg.SoftLimMax) && (rpmDiv100 >= pg.SoftRevLim)));
        } else {                                          // W10 Rev A1
          const bool m52Hyst = m52RevHystEnabled(cfg);
          const bool m52Latch = m52EvalHardRevCut(cfg, rpm, hardLimRpm);          // bypass: only clears latch / flag
          cut = m52Hyst ? (m52Latch || m52Timeout)
                        : ((rpmDiv100 >= pg.HardRevLim) || ((sim.softLimitTime > pg.SoftLimMax) && (rpmDiv100 >= pg.SoftRevLim)));
        }
      }
      if (cut) { sim.hrdlim = true; sim.protRpm = true; }
      else { sim.hrdlim = false; }
    } else if (pg.hardRevMode == kRevCoolant) {
      currentLimitRPM = pg.coolantLimit;
      bool cut;
      if (variant == kVarUpstream) {
        cut = (rpmDiv100 > currentLimitRPM);
      } else if (variant == kVarHead) {
        cut = m52EvalHardRevCut(cfg, rpm, (uint16_t)((uint16_t)currentLimitRPM * 100U));
      } else if (variant == kVarF1ce) {
        const uint16_t m52CoolLimRpm = m52RevHystEnabled(cfg) ? (uint16_t)((uint16_t)currentLimitRPM * 100U)
                                                              : (uint16_t)(((uint16_t)currentLimitRPM + 1U) * 100U);
        cut = m52EvalHardRevCut(cfg, rpm, m52CoolLimRpm);
      } else {                                            // W10 Rev A1
        const bool m52Hyst = m52RevHystEnabled(cfg);
        const bool m52Latch = m52EvalHardRevCut(cfg, rpm, (uint16_t)((uint16_t)currentLimitRPM * 100U));
        cut = m52Hyst ? m52Latch : (rpmDiv100 > currentLimitRPM);
      }
      if (cut) { sim.protCoolant = true; sim.hrdlim = true; sim.protRpm = true; }
    }
  }
  return currentLimitRPM;
}

// Main-loop block: maxAllowedRPM chain, Full / Rolling cut, release. Returns true when a cut branch ran.
static bool simCutBlock(const struct m52_adv_config_t *cfg, const M52RevPages &pg, M52RevSim &sim,
                        const M52RevInputs &in, int variant) {
  const uint16_t rpm = in.rpm;
  uint16_t maxAllowedRPM = simCheckRevLimit(cfg, pg, sim, rpm, variant);
  const bool protectActive = in.protectLimitActive && (simRpmDiv100(rpm) > pg.engineProtectMaxRPM);       // checkEngineProtect()
  if (protectActive && (pg.engineProtectMaxRPM < maxAllowedRPM)) { maxAllowedRPM = pg.engineProtectMaxRPM; }
  if (in.launchingHard && (pg.lnchHardLim < maxAllowedRPM)) { maxAllowedRPM = pg.lnchHardLim; }
  maxAllowedRPM = (uint16_t)(maxAllowedRPM * 100U);
  if (in.flatShiftingHard && (in.clutchEngagedRPM < maxAllowedRPM)) { maxAllowedRPM = in.clutchEngagedRPM; }

  bool fullCut;
  if (variant == kVarUpstream)   { fullCut = (pg.hardCutType == kCutFull) && (rpm > maxAllowedRPM); }
  else if (variant == kVarHead)  { fullCut = (pg.hardCutType == kCutFull) && ((rpm > maxAllowedRPM) || sim.hrdlim); }
  else                           { fullCut = (pg.hardCutType == kCutFull) &&
                                             ((rpm > maxAllowedRPM) || (m52RevHystEnabled(cfg) && sim.hrdlim)); }
  const uint8_t switchType = ((variant == kVarW06) || (variant == kVarF1ce)) ? m52CatalystSafeProtectType(pg.engineProtectType) : pg.engineProtectType;

  if (fullCut) {
    switch (switchType) {
      case kProtOff:  sim.ignitionChannelsOn = 0xFFU; sim.fuelChannelsOn = 0xFFU; break;
      case kProtIgn:  sim.ignitionChannelsOn = 0U; break;
      case kProtFuel: sim.fuelChannelsOn = 0U; break;
      case kProtBoth: sim.ignitionChannelsOn = 0U; sim.fuelChannelsOn = 0U; break;
      default:        sim.ignitionChannelsOn = 0U; sim.fuelChannelsOn = 0U; break;
    }
    return true;
  }
  if ((pg.hardCutType == kCutRolling) && ((int32_t)rpm > ((int32_t)maxAllowedRPM + ((int32_t)pg.rollingDelta0 * 10)))) {
    const uint8_t revolutionsToCut = pg.nonSequential4Stroke ? (uint8_t)4U : (uint8_t)2U;
    if (sim.rollingCutLastRev == 0U) { sim.rollingCutLastRev = sim.startRevolutions; }
    if ((sim.startRevolutions >= (sim.rollingCutLastRev + revolutionsToCut)) || (rpm > maxAllowedRPM)) {
      const int16_t rpmDelta = (int16_t)(rpm - maxAllowedRPM);
      const uint8_t cutPercent = (rpmDelta >= 0) ? (uint8_t)100U : pg.rollingCutPercent;
      for (uint8_t x = 0U; x < 6U; x++) {                               // max(maxIgnOutputs 3, maxInjOutputs 6)
        if ((cutPercent == 100U) || (simRandom1to100(sim) < cutPercent)) {
          switch (switchType) {
            case kProtOff:  sim.ignitionChannelsOn = 0xFFU; sim.fuelChannelsOn = 0xFFU; break;
            case kProtIgn:  sim.ignitionChannelsOn = (uint8_t)(sim.ignitionChannelsOn & (uint8_t)(~(1U << x))); break;
            case kProtFuel: sim.fuelChannelsOn = (uint8_t)(sim.fuelChannelsOn & (uint8_t)(~(1U << x))); break;
            default:        sim.ignitionChannelsOn = (uint8_t)(sim.ignitionChannelsOn & (uint8_t)(~(1U << x)));
                            sim.fuelChannelsOn = (uint8_t)(sim.fuelChannelsOn & (uint8_t)(~(1U << x))); break;
          }
        } else {
          if ((revolutionsToCut == 4U) && ((sim.fuelChannelsOn & (1U << x)) == 0U) && (pg.engineProtectType == kProtBoth)) {
            sim.ignitionChannelsPending = (uint8_t)(sim.ignitionChannelsPending | (1U << x));
          } else {
            sim.ignitionChannelsOn = (uint8_t)(sim.ignitionChannelsOn | (1U << x));
          }
          sim.fuelChannelsOn = (uint8_t)(sim.fuelChannelsOn | (1U << x));
        }
      }
      sim.rollingCutLastRev = sim.startRevolutions;
    }
    if ((sim.ignitionChannelsPending > 0U) && (sim.startRevolutions >= (sim.rollingCutLastRev + 2U))) {
      sim.ignitionChannelsOn = sim.fuelChannelsOn;
      sim.ignitionChannelsPending = 0U;
    }
    return true;
  }
  if (sim.startRevolutions >= pg.StgCycles) {
    sim.ignitionChannelsOn = 0xFFU;
    sim.fuelChannelsOn = 0xFFU;
  }
  return false;
}

// One main-loop iteration with sync and RPM > 0: ignition corrections first, then the limiter / cut block.
static int revSimLoop(const struct m52_adv_config_t *cfg, const M52RevPages &pg, M52RevSim &sim,
                      const M52RevInputs &in, int variant, bool *cutBranch) {
  const int advance = simSoftRevLimit(cfg, pg, sim, in, 20, variant);
  const bool cut = simCutBlock(cfg, pg, sim, in, variant);
  if (cutBranch != NULL) { *cutBranch = cut; }
  sim.startRevolutions++;
  return advance;
}

static M52RevInputs revIn(uint16_t rpm, bool tick) {
  M52RevInputs in;
  std::memset(&in, 0, sizeof(in));
  in.rpm = rpm;
  in.tick10Hz = tick;
  return in;
}

// --- W6-T1: RPM sweep with the tune configuration (Soft 6650 / Hard 6800 / Hyst 120, Fuel Only) ----
static void testW6TuneSweep() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();       // Bit 7 on, +50 rpm fine, 120 rpm hysteresis
  const M52RevPages pg = makeTuneRevPages();
  M52_REQUIRE(m52GetEffectiveSoftRevLim(&cfg, 6600U) == 6650U && m52RevHystEnabled(&cfg));

  // (a) fast sweep 0 -> 7200 -> 0 (10 rpm per loop, 1 rpm steps around the release point)
  m52AdvInit();
  M52RevSim sim;
  revSimInit(sim);
  bool latched = false;
  uint32_t loops = 0U;
  uint32_t cutLoops = 0U;
  int rpm = 10;
  int dir = 10;
  while (rpm > 0) {
    const M52RevInputs in = revIn((uint16_t)rpm, (loops % 100U) == 99U);
    const uint8_t timeBefore = sim.softLimitTime;
    const int advance = revSimLoop(&cfg, pg, sim, in, kVarW06, NULL);
    if (rpm >= 6800) { latched = true; }
    if (rpm <= 6680) { latched = false; }
    const bool timeout = (sim.softLimitTime >= 10U) && (rpm >= 6650);
    M52_REQUIRE((sim.fuelChannelsOn == 0U) == (latched || timeout));           // W6-I2
    M52_REQUIRE(sim.fuelChannelsOn == 0U || sim.fuelChannelsOn == 0xFFU);
    M52_REQUIRE(sim.ignitionChannelsOn == 0xFFU);                              // spark never cut (Fuel Only)
    M52_REQUIRE(sim.sftlim == (rpm >= 6650));
    M52_REQUIRE((advance == 14) == ((rpm >= 6650) && (timeBefore < 10U)));     // 6 deg soft retard, <= 1 s
    M52_REQUIRE(sim.hrdlim == (latched || timeout));
    if (sim.fuelChannelsOn == 0U) { cutLoops++; }
    loops++;
    if ((dir > 0) && (rpm >= 7200)) { dir = -10; }
    if (dir < 0) { dir = ((rpm <= 6700) && (rpm > 6660)) ? -1 : -10; }
    rpm += dir;
  }
  M52_REQUIRE(cutLoops > 80U && sim.fuelChannelsOn == 0xFFU && !latched);

  // Exact latch / release points: 6799 no cut, 6800 cut, 6681 still cut, 6680 released.
  static const uint16_t seq[8] = { 6790U, 6799U, 6800U, 6750U, 6690U, 6681U, 6680U, 6679U };
  static const bool expectCut[8] = { false, false, true, true, true, true, false, false };
  m52AdvInit();
  revSimInit(sim);
  for (int i = 0; i < 8; i++) {
    (void)revSimLoop(&cfg, pg, sim, revIn(seq[i], false), kVarW06, NULL);
    M52_REQUIRE((sim.fuelChannelsOn == 0U) == expectCut[i]);
    M52_REQUIRE(sim.ignitionChannelsOn == 0xFFU);
  }

  // (b) soft-limit timeout: hold 6700 rpm -> 6 deg retard for 10 ticks (1 s), then fuel cut while >= 6650.
  m52AdvInit();
  revSimInit(sim);
  uint32_t ticks = 0U;
  for (uint32_t i = 0; i < 3000U; i++) {
    const bool tick = ((i % 100U) == 99U);
    const uint8_t timeBefore = sim.softLimitTime;
    const int advance = revSimLoop(&cfg, pg, sim, revIn(6700U, tick), kVarW06, NULL);
    if (tick && (ticks < 10U)) { ticks++; }
    M52_REQUIRE(sim.softLimitTime == (uint8_t)ticks);
    M52_REQUIRE((advance == 14) == (timeBefore < 10U));
    M52_REQUIRE((sim.fuelChannelsOn == 0U) == (sim.softLimitTime >= 10U));     // cut starts in the loop of the 10th tick
    M52_REQUIRE(sim.ignitionChannelsOn == 0xFFU);
  }
  (void)revSimLoop(&cfg, pg, sim, revIn(6649U, false), kVarW06, NULL);         // below 6650: fuel back at once (R3)
  M52_REQUIRE(sim.fuelChannelsOn == 0xFFU && sim.softLimitTime == 10U);
  (void)revSimLoop(&cfg, pg, sim, revIn(6649U, true), kVarW06, NULL);          // timer reset on the next 10 Hz tick
  M52_REQUIRE(sim.softLimitTime == 0U);
  std::cout << "[PASS] w06 W6-T1: tune sweep -- soft retard >= 6650 for <= 1 s, fuel cut after 10 ticks, latch >= 6800, release exactly at 6680, spark never cut.\n";
}

// --- W6-T2 (R1): catalyst interlock across protect types, cut types and cut sources ----------------
struct M52RevTrace {
  uint8_t fuel[1200];
  uint8_t ign[1200];
  uint8_t pending[1200];
  bool    hrdlim[1200];
  uint8_t softTime[1200];
  int     loops;
  bool    anyFuelCut;
  bool    anyIgnCut;
  bool    ignCutWithFuelOn;       // an ignition channel off while its fuel channel is on (raw fuel to the catalyst)
};

static void runRevScenario(const struct m52_adv_config_t *cfg, M52RevPages pg, int source, int variant, M52RevTrace &tr) {
  M52RevInputs in = revIn(0U, false);
  int lo = 6000;
  int hi = 7100;
  if (source == 1) { pg.hardRevMode = kRevCoolant; pg.coolantLimit = 50U; lo = 4500; hi = 5300; }      // CLT-based limit
  if (source == 2) { in.launchingHard = true; lo = 3500; hi = 4300; }                                   // launch (4000)
  if (source == 3) { in.flatShiftingHard = true; in.clutchEngagedRPM = 5000U; lo = 4500; hi = 5400; }   // flat shift
  if (source == 4) { in.protectLimitActive = true; lo = 1000; hi = 2200; }                              // oil / AFR / boost (1600)
  m52AdvInit();
  M52RevSim sim;
  revSimInit(sim);
  std::memset(&tr, 0, sizeof(tr));
  int rpm = lo;
  int dir = 5;
  for (int i = 0; i < 1200; i++) {
    in.rpm = (uint16_t)rpm;
    in.tick10Hz = ((i % 50) == 49);
    const M52RevSim before = sim;
    (void)revSimLoop(cfg, pg, sim, in, variant, NULL);
    tr.fuel[i] = sim.fuelChannelsOn; tr.ign[i] = sim.ignitionChannelsOn; tr.pending[i] = sim.ignitionChannelsPending;
    tr.hrdlim[i] = sim.hrdlim; tr.softTime[i] = sim.softLimitTime;
    if ((sim.fuelChannelsOn & 0x3FU) != 0x3FU) { tr.anyFuelCut = true; }
    if ((sim.ignitionChannelsOn & 0x3FU) != 0x3FU) { tr.anyIgnCut = true; }
    if (((uint8_t)(~sim.ignitionChannelsOn) & sim.fuelChannelsOn & 0x3FU) != 0U) { tr.ignCutWithFuelOn = true; }
    if (variant == kVarW06) {
      // W6-I1: an ignition channel is never switched off while its fuel channel stays on.
      const uint8_t ignLost = (uint8_t)(before.ignitionChannelsOn & (uint8_t)(~sim.ignitionChannelsOn));
      M52_REQUIRE((ignLost & sim.fuelChannelsOn) == 0U);
      if (pg.engineProtectType != kProtBoth) { M52_REQUIRE(ignLost == 0U && sim.ignitionChannelsOn == 0xFFU); }
    }
    rpm += dir;
    if (rpm >= hi) { dir = -5; }
    if (rpm <= lo) { dir = 5; }
  }
  tr.loops = 1200;
}

static void testW6CatalystInterlock() {
  // W6-T6: only "Spark Only" (1) is remapped, to "Fuel Only" (2).
  for (int t = 0; t <= 255; t++) {
    M52_REQUIRE(m52CatalystSafeProtectType((uint8_t)t) == ((t == 1) ? 2U : (uint8_t)t));
  }
  M52_REQUIRE(M52_PROTECT_CUT_IGN == (unsigned)kProtIgn && M52_PROTECT_CUT_FUEL == (unsigned)kProtFuel);

  const struct m52_adv_config_t on = makeDefaultM52Cfg();
  struct m52_adv_config_t off = on;
  off.m52AdvFlags = (uint8_t)(off.m52AdvFlags & (uint8_t)(~M52_FLAG_REV_HYST));
  static M52RevTrace spark;
  static M52RevTrace fuel;
  static M52RevTrace other;
  uint32_t headSparkRawFuel = 0U;
  bool bothRollingPendingWindow = false;

  for (int bit7 = 0; bit7 < 2; bit7++) {
    const struct m52_adv_config_t *cfg = (bit7 != 0) ? &on : &off;
    for (int cutType = kCutFull; cutType <= kCutRolling; cutType++) {
      for (int nonSeq = 0; nonSeq < 2; nonSeq++) {
        for (int source = 0; source < 5; source++) {
          M52RevPages pg = makeTuneRevPages();
          pg.hardCutType = (uint8_t)cutType;
          pg.nonSequential4Stroke = (nonSeq != 0);

          // "Spark Only" executes exactly as "Fuel Only": injectors cut, coils keep firing.
          pg.engineProtectType = kProtIgn;
          runRevScenario(cfg, pg, source, kVarW06, spark);
          pg.engineProtectType = kProtFuel;
          runRevScenario(cfg, pg, source, kVarW06, fuel);
          M52_REQUIRE(std::memcmp(spark.fuel, fuel.fuel, sizeof(fuel.fuel)) == 0);
          M52_REQUIRE(std::memcmp(spark.ign, fuel.ign, sizeof(fuel.ign)) == 0);
          M52_REQUIRE(std::memcmp(spark.pending, fuel.pending, sizeof(fuel.pending)) == 0);
          M52_REQUIRE(std::memcmp(spark.hrdlim, fuel.hrdlim, sizeof(fuel.hrdlim)) == 0);
          if (bit7 != 0) { M52_REQUIRE(std::memcmp(spark.softTime, fuel.softTime, sizeof(fuel.softTime)) == 0); }
          M52_REQUIRE(spark.anyFuelCut && !spark.anyIgnCut && !spark.ignCutWithFuelOn);     // the cut really happened
          M52_REQUIRE(fuel.anyFuelCut && !fuel.anyIgnCut);

          // HEAD a6e3264 executed "Spark Only" literally: coils off, injectors on (documents R1).
          pg.engineProtectType = kProtIgn;
          runRevScenario(cfg, pg, source, kVarHead, other);
          M52_REQUIRE(other.anyIgnCut && other.ignCutWithFuelOn && !other.anyFuelCut);
          headSparkRawFuel++;

          // "Off": never any cut. "Both": coils and injectors go off together.
          pg.engineProtectType = kProtOff;
          runRevScenario(cfg, pg, source, kVarW06, other);
          if (source <= 1) { M52_REQUIRE(!other.anyFuelCut && !other.anyIgnCut); }             // rev / CLT limits disabled
          M52_REQUIRE(!other.anyIgnCut);
          pg.engineProtectType = kProtBoth;
          runRevScenario(cfg, pg, source, kVarW06, other);
          M52_REQUIRE(other.anyFuelCut && other.anyIgnCut);
          if (cutType == kCutFull) { M52_REQUIRE(!other.ignCutWithFuelOn); }
          if ((cutType == kCutRolling) && (nonSeq != 0) && other.ignCutWithFuelOn) { bothRollingPendingWindow = true; }
        }
      }
    }
  }
  M52_REQUIRE(headSparkRawFuel == 40U);
  // Known upstream behaviour OUTSIDE this wave (not used by the tunes: they are Full + Fuel Only):
  // "Both" + Rolling on a non-sequential 4-stroke re-enables fuel one cycle before the spark
  // (ignitionChannelsPending), i.e. unburnt fuel reaches the exhaust. Kept visible here on purpose.
  M52_REQUIRE(bothRollingPendingWindow);
  std::cout << "[PASS] w06 W6-T2/T6 (R1): \"Spark Only\" runs exactly as \"Fuel Only\" for rev / CLT / launch / flat-shift / protect cuts (Full + Rolling); "
               "spark is never cut without fuel.\n";
}

// --- W6-T3 / W6-T4: bypass == upstream 202501.7, Bit 7 on == HEAD a6e3264 ---------------------------
struct M52RevDecision {
  bool    hrdlim;
  bool    protRpm;
  bool    protCoolant;
  bool    cutBranch;
  uint8_t fuel;
  uint8_t ign;
};

static M52RevDecision revDecide(const struct m52_adv_config_t *cfg, const M52RevPages &pg, uint8_t softLimitTime,
                                uint16_t rpm, int variant) {
  M52RevSim sim;
  revSimInit(sim);
  sim.softLimitTime = softLimitTime;
  M52RevDecision d;
  d.cutBranch = simCutBlock(cfg, pg, sim, revIn(rpm, false), variant);
  d.hrdlim = sim.hrdlim; d.protRpm = sim.protRpm; d.protCoolant = sim.protCoolant;
  d.fuel = sim.fuelChannelsOn; d.ign = sim.ignitionChannelsOn;
  return d;
}

static bool revDecisionEqual(const M52RevDecision &a, const M52RevDecision &b) {
  return (a.hrdlim == b.hrdlim) && (a.protRpm == b.protRpm) && (a.protCoolant == b.protCoolant) &&
         (a.cutBranch == b.cutBranch) && (a.fuel == b.fuel) && (a.ign == b.ign);
}

static void testW6BypassAndHeadEquivalence() {
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t bit7Off = makeDefaultM52Cfg();
  bit7Off.m52AdvFlags = (uint8_t)(bit7Off.m52AdvFlags & (uint8_t)(~M52_FLAG_REV_HYST));
  const struct m52_adv_config_t bit7On = makeDefaultM52Cfg();
  const struct m52_adv_config_t *bypass[4] = { &bit7Off, &zeroCfg, &ffCfg, NULL };
  static const uint8_t softTimesFull[9] = { 0U, 1U, 9U, 10U, 11U, 100U, 101U, 254U, 255U };
  static const uint8_t softTimesFast[6] = { 0U, 1U, 9U, 10U, 11U, 255U, };
  // Default: every 100-rpm bucket of 0..25 500 + all edges around the configured limits (soft, soft + 50,
  // hard, hard - 120, CLT limit). M52_FULL_GRID=1 sweeps all three edges of every bucket (literal spec grid).
  const char *fullEnv = std::getenv("M52_FULL_GRID");
  const bool fullGrid = (fullEnv != NULL) && (fullEnv[0] == '1');
  const uint8_t *softTimes = fullGrid ? softTimesFull : softTimesFast;
  const int nSoftTimes = fullGrid ? 9 : 6;
  static const int fineOffsets[12] = { -51, -50, -49, -1, 0, 1, 49, 50, 51, 79, 80, 81 };   // -50: RPMdiv100 rounding edge
  static const uint8_t limits[5] = { 0U, 1U, 66U, 68U, 255U };
  static const uint8_t coolantL[4] = { 0U, 50U, 68U, 255U };
  uint32_t points = 0U;
  uint32_t headDiffers = 0U;

  for (int type = kProtOff; type <= kProtBoth; type++) {
    for (int mode = kRevFixed; mode <= kRevCoolant; mode++) {
      for (int cutType = kCutFull; cutType <= kCutRolling; cutType++) {
        for (int si = 0; si < 5; si++) {
          for (int hi = 0; hi < 5; hi++) {
            if ((mode == kRevCoolant) && ((si > 0) || (hi >= 4))) { continue; }      // Coolant: hi indexes L
            M52RevPages pg = makeTuneRevPages();
            pg.engineProtectType = (uint8_t)type;
            pg.hardRevMode = (uint8_t)mode;
            pg.hardCutType = (uint8_t)cutType;
            pg.SoftRevLim = limits[si];
            pg.HardRevLim = limits[hi];
            if (mode == kRevCoolant) { pg.coolantLimit = coolantL[hi]; }
            for (int ti = 0; ti < nSoftTimes; ti++) {
              for (int mi = 0; mi < nSoftTimes; mi++) {
                pg.SoftLimMax = softTimes[mi];
                for (uint32_t k = 0U; k <= 255U; k++) {                              // RPM 0 .. 25 500
                  const int lim = (mode == kRevCoolant) ? (int)pg.coolantLimit : (int)pg.HardRevLim;
                  const bool nearLimit = (absInt((int)k - lim) <= 2) || (absInt((int)k - (int)pg.SoftRevLim) <= 2) ||
                                         (absInt((int)k - (int)pg.lnchHardLim) <= 1) || (k <= 1U) || (k >= 254U);
                  const int nEdges = nearLimit ? 12 : (fullGrid ? 3 : 1);
                  for (int ei = 0; ei < nEdges; ei++) {
                    const int e = nearLimit ? fineOffsets[ei] : (fullGrid ? (ei - 1) : 0);
                    const int32_t r = ((int32_t)k * 100) + e;
                    if ((r < 0) || (r > 25500)) { continue; }
                    const uint16_t rpm = (uint16_t)r;
                    // W6-T3: module disabled / Page 15 erased -> exactly the upstream decision.
                    m52AdvInit();
                    const M52RevDecision up = revDecide(NULL, pg, softTimes[ti], rpm, kVarUpstream);
                    for (int b = 0; b < 4; b++) {
                      m52AdvInit();
                      m52State.revHardLatched = 1U;                                  // a stale latch must not matter
                      M52RevDecision d = revDecide(bypass[b], pg, softTimes[ti], rpm, kVarW06);
                      if (type == kProtIgn) {
                        // Interlock is unconditional: same decision, but injectors are cut instead of coils.
                        M52_REQUIRE(d.hrdlim == up.hrdlim && d.cutBranch == up.cutBranch && d.protRpm == up.protRpm);
                        M52_REQUIRE(d.ign == 0xFFU && (d.fuel == 0xFFU) == (up.ign == 0xFFU));
                      } else {
                        M52_REQUIRE(revDecisionEqual(d, up));
                      }
                      // (with "Off" the limiter is not evaluated at all, so the stale latch is simply ignored: R4)
                      if (type != kProtOff) { M52_REQUIRE(m52State.revHardLatched == 0U); }
                    }
                    // HEAD fork in bypass was NOT upstream (documents R2).
                    m52AdvInit();
                    const M52RevDecision headByp = revDecide(&bit7Off, pg, softTimes[ti], rpm, kVarHead);
                    if (!revDecisionEqual(headByp, up)) { headDiffers++; }
                    // W6-T4: Bit 7 on -> exactly HEAD a6e3264, with a released and with a held latch.
                    for (int latch = 0; latch < 2; latch++) {
                      m52AdvInit();
                      m52State.revHardLatched = (uint8_t)latch;
                      const M52RevDecision head = revDecide(&bit7On, pg, softTimes[ti], rpm, kVarHead);
                      const uint8_t latchAfterHead = m52State.revHardLatched;
                      m52AdvInit();
                      m52State.revHardLatched = (uint8_t)latch;
                      const M52RevDecision now = revDecide(&bit7On, pg, softTimes[ti], rpm, kVarW06);
                      M52_REQUIRE(m52State.revHardLatched == latchAfterHead);
                      if (type == kProtIgn) {
                        M52_REQUIRE(now.hrdlim == head.hrdlim && now.cutBranch == head.cutBranch);
                        M52_REQUIRE(now.ign == 0xFFU && (now.fuel == 0xFFU) == (head.ign == 0xFFU));
                      } else {
                        M52_REQUIRE(revDecisionEqual(now, head));
                      }
                    }
                    points++;
                  }
                }
              }
            }
          }
        }
      }
    }
  }
  M52_REQUIRE(points > 1000000UL && headDiffers > 50000UL);
  std::cout << "[PASS] w06 W6-T3/T4 (R2): " << points << " (RPM, softLimitTime, SoftLimMax, limits, mode, type) points -- Bit 7 off / 0x00 / 0xFF / NULL "
               "== upstream 202501.7 (HEAD differed in " << headDiffers << "), Bit 7 on == HEAD a6e3264.\n";
}

// --- W6-T5: stall / cranking with a held latch -------------------------------------------------------
static void testW6StallAndCranking() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const M52RevPages pg = makeTuneRevPages();
  static const uint16_t restart[4] = { 200U, 400U, 6680U, 1U };
  for (int i = 0; i < 4; i++) {
    m52AdvInit();
    M52RevSim sim;
    revSimInit(sim);
    (void)revSimLoop(&cfg, pg, sim, revIn(6850U, false), kVarW06, NULL);
    M52_REQUIRE(sim.fuelChannelsOn == 0U && m52State.revHardLatched == 1U);
    // Sync lost at the limiter: the stall block zeroes both masks, checkRevLimit() is not evaluated.
    sim.fuelChannelsOn = 0U;
    sim.ignitionChannelsOn = 0U;
    sim.startRevolutions = 0U;
    M52_REQUIRE(m52State.revHardLatched == 1U);                    // latch still held while stalled
    // Engine cranks again: the first evaluation releases the latch, no residual fuel cut (W6-I4).
    (void)revSimLoop(&cfg, pg, sim, revIn(restart[i], false), kVarW06, NULL);
    M52_REQUIRE(m52State.revHardLatched == 0U && !sim.hrdlim);
    M52_REQUIRE(sim.fuelChannelsOn == 0xFFU && sim.ignitionChannelsOn == 0xFFU);
  }
  // Never a latch-driven cut at or below the release point, whatever the history.
  m52AdvInit();
  M52RevSim sim;
  revSimInit(sim);
  uint32_t rng = 0x57A11C0DUL;
  bool latched = false;
  for (int i = 0; i < 200000; i++) {
    rng = rng * 1664525UL + 1013904223UL;
    uint16_t rpm = (uint16_t)(6500U + ((rng >> 8) % 500U));
    if (((rng >> 28) & 0x7U) == 0U) { rpm = (uint16_t)((rng >> 8) % 7500U); }
    (void)simCutBlock(&cfg, pg, sim, revIn(rpm, false), kVarW06);
    if (rpm >= 6800U) { latched = true; }
    if (rpm <= 6680U) { latched = false; }
    M52_REQUIRE((sim.fuelChannelsOn == 0U) == latched);
    M52_REQUIRE(sim.ignitionChannelsOn == 0xFFU);
    if (rpm <= 6680U) { M52_REQUIRE(sim.fuelChannelsOn == 0xFFU && !sim.hrdlim); }
  }
  std::cout << "[PASS] w06 W6-T5: latch held through a stall is released on the first evaluation at cranking speed; no cut at or below 6680 rpm.\n";
}

// --- W6-T7: source guards pinning the model to the production text ----------------------------------
static std::string readFirmwareSourceStripped(const char *relPath) {
  std::string root;
  const std::string self(__FILE__);
  const size_t tail = self.rfind("tests/test_m52_advanced.cpp");
  if (tail != std::string::npos) { root = self.substr(0, tail); }
  const std::string roots[3] = { root, std::string("./"), std::string("../") };
  std::string raw;
  bool found = false;
  for (int i = 0; (i < 3) && !found; i++) { found = readTextFile(roots[i] + relPath, raw); }
  M52_REQUIRE(found);                                   // fail closed
  return stripCommentsAndWhitespace(raw);
}

static void testW6SourceGuards() {
  const std::string ino = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/speeduino.ino");
  const std::string prot = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/engineProtection.cpp");
  const std::string corr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/corrections.cpp");
  const std::string m52 = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/m52_advanced.cpp");
  const std::string glob = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/globals.h");
  const std::string hdr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/m52_advanced.h");

  // Constants the interlock and the model rely on.
  M52_REQUIRE(glob.find("#definePROTECT_CUT_OFF0#definePROTECT_CUT_IGN1#definePROTECT_CUT_FUEL2#definePROTECT_CUT_BOTH3") != std::string::npos);
  M52_REQUIRE(glob.find("#defineHARD_CUT_FULL0#defineHARD_CUT_ROLLING1") != std::string::npos);
  M52_REQUIRE(countOccurrences(ino,
      "static_assert((PROTECT_CUT_IGN==M52_PROTECT_CUT_IGN)&&(PROTECT_CUT_FUEL==M52_PROTECT_CUT_FUEL),"
      "\"M52catalystinterlockconstantsoutofsync\");") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "#defineM52_PROTECT_CUT_IGN1U#defineM52_PROTECT_CUT_FUEL2U") == 1U);
  M52_REQUIRE(countOccurrences(hdr,
      "staticinlineuint8_tm52CatalystSafeProtectType(uint8_tprotectType){"
      "return(protectType==M52_PROTECT_CUT_IGN)?(uint8_t)M52_PROTECT_CUT_FUEL:protectType;}") == 1U);

  // speeduino.ino: limit chain, Full condition (R2), both interlocked switches (R1), release.
  M52_REQUIRE(countOccurrences(ino,
      "uint16_tmaxAllowedRPM=checkRevLimit();"
      "if(checkEngineProtect()&&(configPage4.engineProtectMaxRPM<maxAllowedRPM)){maxAllowedRPM=configPage4.engineProtectMaxRPM;}"
      "if((currentStatus.launchingHard==true)&&(configPage6.lnchHardLim<maxAllowedRPM)){maxAllowedRPM=configPage6.lnchHardLim;}"
      "maxAllowedRPM=maxAllowedRPM*100;"
      "if((currentStatus.flatShiftingHard==true)&&(currentStatus.clutchEngagedRPM<maxAllowedRPM)){maxAllowedRPM=currentStatus.clutchEngagedRPM;}"
      "#ifdefined(M52_ADV_FORK)"
      "if((configPage2.hardCutType==HARD_CUT_FULL)&&((currentStatus.RPM>maxAllowedRPM)||(m52RevHystEnabled(M52_CFG)&&BIT_CHECK(currentStatus.status2,BIT_STATUS2_HRDLIM))))"
      "#else"
      "if((configPage2.hardCutType==HARD_CUT_FULL)&&(currentStatus.RPM>maxAllowedRPM))"
      "#endif"
      "{"
      "#ifdefined(M52_ADV_FORK)"
      "switch(m52CatalystSafeProtectType(configPage6.engineProtectType))"
      "#else"
      "switch(configPage6.engineProtectType)"
      "#endif"
      "{casePROTECT_CUT_OFF:ignitionChannelsOn=0xFF;fuelChannelsOn=0xFF;currentStatus.engineProtectStatus=0;break;"
      "casePROTECT_CUT_IGN:ignitionChannelsOn=0;break;"
      "casePROTECT_CUT_FUEL:fuelChannelsOn=0;break;"
      "casePROTECT_CUT_BOTH:ignitionChannelsOn=0;fuelChannelsOn=0;break;"
      "default:ignitionChannelsOn=0;fuelChannelsOn=0;break;}}"
      "elseif((configPage2.hardCutType==HARD_CUT_ROLLING)&&(currentStatus.RPM>(maxAllowedRPM+(configPage15.rollingProtRPMDelta[0]*10))))") == 1U);
  M52_REQUIRE(countOccurrences(ino,
      "if((cutPercent==100)||(random1to100()<cutPercent)){"
      "#ifdefined(M52_ADV_FORK)"
      "switch(m52CatalystSafeProtectType(configPage6.engineProtectType))"
      "#else"
      "switch(configPage6.engineProtectType)"
      "#endif"
      "{casePROTECT_CUT_OFF:ignitionChannelsOn=0xFF;fuelChannelsOn=0xFF;break;"
      "casePROTECT_CUT_IGN:BIT_CLEAR(ignitionChannelsOn,x);disablePendingIgnSchedule(x);break;"
      "casePROTECT_CUT_FUEL:BIT_CLEAR(fuelChannelsOn,x);disablePendingFuelSchedule(x);break;"
      "casePROTECT_CUT_BOTH:BIT_CLEAR(ignitionChannelsOn,x);BIT_CLEAR(fuelChannelsOn,x);disablePendingFuelSchedule(x);disablePendingIgnSchedule(x);break;"
      "default:BIT_CLEAR(ignitionChannelsOn,x);BIT_CLEAR(fuelChannelsOn,x);break;}}") == 1U);
  M52_REQUIRE(countOccurrences(ino,
      "else{currentStatus.engineProtectStatus=0;if(currentStatus.startRevolutions>=configPage4.StgCycles){ignitionChannelsOn=0xff;fuelChannelsOn=0xff;}}") == 1U);
  // No other place may switch the coils off: 2 interlocked switches (their IGN case is now dead code,
  // BOTH / default cut fuel too) + the stall block.
  M52_REQUIRE(countOccurrences(ino, "switch(m52CatalystSafeProtectType(configPage6.engineProtectType))") == 2U);
  M52_REQUIRE(countOccurrences(ino, "switch(configPage6.engineProtectType)") == 2U);
  M52_REQUIRE(countOccurrences(ino, "ignitionChannelsOn=0;") == 4U);
  M52_REQUIRE(countOccurrences(ino, "BIT_CLEAR(ignitionChannelsOn,x);") == 3U);
  M52_REQUIRE(countOccurrences(ino, "ignitionChannelsOn=fuelChannelsOn;") == 1U);
  M52_REQUIRE(ino.find("ignitionCount=0;ignitionChannelsOn=0;fuelChannelsOn=0;") != std::string::npos);     // stall block

  // engineProtection.cpp: the whole checkRevLimit().
  M52_REQUIRE(countOccurrences(prot,
      "bytecheckRevLimit(void){bytecurrentLimitRPM=UINT8_MAX;"
      "BIT_CLEAR(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_RPM);"
      "BIT_CLEAR(currentStatus.status2,BIT_STATUS2_HRDLIM);"
      "BIT_CLEAR(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_COOLANT);"
      "if(configPage6.engineProtectType!=PROTECT_CUT_OFF){"
      "if(configPage9.hardRevMode==HARD_REV_FIXED){currentLimitRPM=configPage4.HardRevLim;"
      "#ifdefined(M52_ADV_FORK)"
      "uint16_thardLimRpm=(uint16_t)configPage4.HardRevLim*100U;"
      "uint16_teffSoftLimRpm=m52GetEffectiveSoftRevLim(M52_CFG,(uint16_t)configPage4.SoftRevLim*100U);"
      "constboolm52Hyst=m52RevHystEnabled(M52_CFG);"
      "constboolm52Latch=m52EvalHardRevCut(M52_CFG,currentStatus.RPM,hardLimRpm);"
      "if(m52Hyst"
      "?(m52Latch||((configPage4.SoftLimMax>0U)&&(softLimitTime>=configPage4.SoftLimMax)&&(currentStatus.RPM>=effSoftLimRpm)))"
      ":((currentStatus.RPMdiv100>=configPage4.HardRevLim)||((softLimitTime>configPage4.SoftLimMax)&&(currentStatus.RPMdiv100>=configPage4.SoftRevLim))))"
      "#else"
      "if((currentStatus.RPMdiv100>=configPage4.HardRevLim)||((softLimitTime>configPage4.SoftLimMax)&&(currentStatus.RPMdiv100>=configPage4.SoftRevLim)))"
      "#endif"
      "{BIT_SET(currentStatus.status2,BIT_STATUS2_HRDLIM);BIT_SET(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_RPM);}"
      "else{BIT_CLEAR(currentStatus.status2,BIT_STATUS2_HRDLIM);}}"
      "elseif(configPage9.hardRevMode==HARD_REV_COOLANT){"
      "currentLimitRPM=(int16_t)(table2D_getValue(&coolantProtectTable,currentStatus.coolant+CALIBRATION_TEMPERATURE_OFFSET));"
      "#ifdefined(M52_ADV_FORK)"
      "constuint16_teffSoftLimRpm=m52GetEffectiveSoftRevLim(M52_CFG,(uint16_t)configPage4.SoftRevLim*100U);"
      "constboolm52Hyst=m52RevHystEnabled(M52_CFG);"
      "constboolm52Latch=m52EvalHardRevCut(M52_CFG,currentStatus.RPM,(uint16_t)((uint16_t)currentLimitRPM*100U));"
      "constboolm52SoftEsc=(configPage4.SoftLimMax>0U)&&(softLimitTime>=configPage4.SoftLimMax)&&(currentStatus.RPM>=effSoftLimRpm);"
      "if(m52Hyst?(m52Latch||m52SoftEsc):(currentStatus.RPMdiv100>currentLimitRPM))"
      "#else"
      "if(currentStatus.RPMdiv100>currentLimitRPM)"
      "#endif"
      "{#ifdefined(M52_ADV_FORK)if(m52Hyst?m52Latch:(currentStatus.RPMdiv100>currentLimitRPM))"
      "{BIT_SET(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_COOLANT);}"
      "#elseBIT_SET(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_COOLANT);#endif"
      "BIT_SET(currentStatus.status2,BIT_STATUS2_HRDLIM);"
      "BIT_SET(currentStatus.engineProtectStatus,ENGINE_PROTECT_BIT_RPM);}}}returncurrentLimitRPM;}") == 1U);
  M52_REQUIRE(prot.find("bytecheckEngineProtect(void){byteprotectActive=0;if(checkBoostLimit()||checkOilPressureLimit()||checkAFRLimit()){"
                        "if(currentStatus.RPMdiv100>configPage4.engineProtectMaxRPM){protectActive=1;}}returnprotectActive;}") != std::string::npos);

  // corrections.cpp: soft limiter timer mirrored by simSoftRevLimit().
  M52_REQUIRE(countOccurrences(corr,
      "#ifdefined(M52_ADV_FORK)"
      "boolsoftProtEnabled=(configPage6.engineProtectType==PROTECT_CUT_IGN)||(configPage6.engineProtectType==PROTECT_CUT_BOTH)||"
      "(m52RevHystEnabled(M52_CFG)&&(configPage6.engineProtectType==PROTECT_CUT_FUEL));"
      "uint16_teffSoftLimRpm=m52GetEffectiveSoftRevLim(M52_CFG,(uint16_t)configPage4.SoftRevLim*100U);"
      "if(softProtEnabled){if(m52RevHystEnabled(M52_CFG)?(currentStatus.RPM>=effSoftLimRpm):(currentStatus.RPMdiv100>=configPage4.SoftRevLim))"
      "#else"
      "if(configPage6.engineProtectType==PROTECT_CUT_IGN||configPage6.engineProtectType==PROTECT_CUT_BOTH){"
      "if(currentStatus.RPMdiv100>=configPage4.SoftRevLim)"
      "#endif"
      "{BIT_SET(currentStatus.status2,BIT_STATUS2_SFTLIM);if(softLimitTime<configPage4.SoftLimMax){"
      "if(configPage2.SoftLimitMode==SOFT_LIMIT_RELATIVE){ignSoftRevValue=ignSoftRevValue-configPage4.SoftLimRetard;}"
      "elseif(configPage2.SoftLimitMode==SOFT_LIMIT_FIXED){ignSoftRevValue=configPage4.SoftLimRetard;}"
      "if(BIT_CHECK(LOOP_TIMER,BIT_TIMER_10HZ)){softLimitTime++;}}}"
      "elseif(BIT_CHECK(LOOP_TIMER,BIT_TIMER_10HZ)){softLimitTime=0;}}") == 1U);

  // m52_advanced.cpp: Module 6 untouched by this wave (limits 6650 / 6800 / 120 come from here).
  M52_REQUIRE(countOccurrences(m52,
      "boolm52RevHystEnabled(conststructm52_adv_config_t*cfg){if(m52CfgInvalidOrErased(cfg)){returnfalse;}"
      "return((cfg->m52AdvFlags&M52_FLAG_REV_HYST)!=0U);}") == 1U);
  M52_REQUIRE(countOccurrences(m52,
      "uint16_tm52GetEffectiveSoftRevLim(conststructm52_adv_config_t*cfg,uint16_tbaseSoftLimRpm){"
      "if(!m52RevHystEnabled(cfg)){returnbaseSoftLimRpm;}"
      "uint16_tfine=(uint16_t)cfg->revSoftFine10Rpm*10U;if(fine>90U){fine=90U;}"
      "return(uint16_t)(baseSoftLimRpm+fine);}") == 1U);
  M52_REQUIRE(countOccurrences(m52,
      "boolm52EvalHardRevCut(conststructm52_adv_config_t*cfg,uint16_trpm,uint16_thardLimRpm){"
      "if(!m52RevHystEnabled(cfg)){m52State.revHardLatched=0U;m52State.statusFlags&=(uint8_t)(~M52_STAT_REV_HARD_LATCH);return(rpm>=hardLimRpm);}"
      "uint16_thyst=(uint16_t)cfg->revHardHyst10Rpm*10U;if(hyst>500U){hyst=500U;}"
      "uint16_treleaseRpm=(hardLimRpm>hyst)?(uint16_t)(hardLimRpm-hyst):0U;"
      "if(rpm>=hardLimRpm){m52State.revHardLatched=1U;}elseif(rpm<=releaseRpm){m52State.revHardLatched=0U;}"
      "if(m52State.revHardLatched!=0U){m52State.statusFlags|=M52_STAT_REV_HARD_LATCH;returntrue;}"
      "m52State.statusFlags&=(uint8_t)(~M52_STAT_REV_HARD_LATCH);returnfalse;}") == 1U);
  std::cout << "[PASS] w06 W6-T7 source guards: static_assert + interlocked switches (Full / Rolling), R2 conditions, checkRevLimit(), soft limiter and Module 6 text pinned.\n";
}

// W6-T9 parity: the exact points asserted on the ATmega2560 in test_m52_perf.cpp (simavr, Gate 4).
static void testW6AvrParityPoints() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  m52AdvInit();
  M52_REQUIRE(m52CatalystSafeProtectType(0U) == 0U && m52CatalystSafeProtectType(1U) == 2U);
  M52_REQUIRE(m52CatalystSafeProtectType(2U) == 2U && m52CatalystSafeProtectType(3U) == 3U);
  M52_REQUIRE(m52GetEffectiveSoftRevLim(&cfg, 6600U) == 6650U);
  static const uint16_t rpm[6] = { 6750U, 6800U, 6720U, 6681U, 6680U, 200U };
  static const bool cut[6] = { false, true, true, true, false, false };
  for (int i = 0; i < 6; i++) { M52_REQUIRE(m52EvalHardRevCut(&cfg, rpm[i], 6800U) == cut[i]); }
  std::cout << "[PASS] w06 W6-T9 parity: host reproduces the simavr rev-limiter / interlock points.\n";
}

static void runW06RevLimiterSuite() {
  testW6TuneSweep();
  testW6CatalystInterlock();
  testW6BypassAndHeadEquivalence();
  testW6StallAndCranking();
  testW6SourceGuards();
  testW6AvrParityPoints();
}

// =============================================================================================
// w07_ego_delay_corrections suite -- docs/specs/w07_ego_delay_corrections.md section 7.1 (W7-T1..T9)
// =============================================================================================
// Host model of correctionAFRClosedLoop() (corrections.cpp) fed by the REAL m52EgoStepAllowed /
// m52EgoHoldoff / m52EgoHighLoadInhibit / m52ChargeTempLoadPct. testW7SourceGuards() pins the
// production text to this model. The PID library is replaced by a small integrator with output limits.

enum { kEgoVarUpstream = 0, kEgoVarHead = 1, kEgoVarW07 = 2 };        // #else / HEAD de743e1 fork / this wave
enum { kEgoAlgSimple = 0, kEgoAlgPid = 2, kEgoAlgNone = 3 };          // EGO_ALGORITHM_*

struct M52EgoPages {
  uint8_t egoType;         // 0 off, 2 wideband
  uint8_t egoAlgorithm;
  uint8_t egoLimit;        // % authority
  uint8_t egoCount;        // ignition events between steps
  uint8_t egoTemp;         // CLT + 40
  uint8_t egoRPM;          // RPM / 100
  uint8_t egoTPSMax;       // 0.5 % counts
  uint8_t ego_min;         // AFR x 10
  uint8_t ego_max;
  uint8_t ego_sdelay;      // s
  uint8_t egoMAPMax;       // kPa / 2
  uint8_t egoMAPMin;
};

struct M52EgoSim {
  uint8_t  egoCorrection;  // currentStatus.egoCorrection
  uint16_t AFRnextCycle;
  uint16_t ignitionCount;
  int      pidITerm;       // simplified PID integrator (frozen while Compute() is not called)
  bool     stepped;        // an EGO algorithm step (Simple / PID) ran in this call
  bool     blockedEval;    // this call restarted the transport-delay timer (DFCO / high load / failed conditions)
  bool     pidComputed;
};

struct M52EgoInputs {
  int16_t  coolant;
  uint16_t rpm;
  uint8_t  tps;
  uint8_t  o2;             // AFR x 10
  uint8_t  afrTarget;
  uint8_t  runSecs;
  bool     dfco;
  uint16_t map;
  uint8_t  baro;
  int16_t  fuelLoad;
  bool     itbFuel;        // m52UseItbForFuel(M52_CFG)
  uint32_t nowMs;
};

static M52EgoPages makeTuneEgoPages() {      // StageA values (the permissive ones: EGO allowed up to WOT)
  M52EgoPages pg;
  pg.egoType = 2U; pg.egoAlgorithm = kEgoAlgPid; pg.egoLimit = 16U; pg.egoCount = 6U;
  pg.egoTemp = 110U; pg.egoRPM = 10U; pg.egoTPSMax = 200U; pg.ego_min = 90U; pg.ego_max = 190U;
  pg.ego_sdelay = 40U; pg.egoMAPMax = 53U; pg.egoMAPMin = 13U;
  return pg;
}

static M52EgoInputs makeEgoInputs(uint16_t rpm, int16_t loadPct, uint32_t nowMs) {
  M52EgoInputs in;
  std::memset(&in, 0, sizeof(in));
  in.coolant = 90; in.rpm = rpm; in.tps = 40U; in.o2 = 147U; in.afrTarget = 147U; in.runSecs = 200U;
  in.dfco = false; in.map = 60U; in.baro = 100U; in.fuelLoad = loadPct; in.itbFuel = true; in.nowMs = nowMs;
  return in;
}

static void egoSimInit(M52EgoSim &sim) {
  std::memset(&sim, 0, sizeof(sim));
  sim.egoCorrection = 100U;
}

// Returns AFRValue; the caller stores it in egoCorrection (corrections.cpp: correctionsFuel()).
static uint8_t simAfrClosedLoop(const struct m52_adv_config_t *cfg, const M52EgoPages &pg, M52EgoSim &sim,
                                const M52EgoInputs &in, int variant) {
  uint8_t AFRValue = 100U;
  sim.stepped = false;
  sim.blockedEval = false;
  sim.pidComputed = false;
  bool hiLoad = false;
  if (variant == kEgoVarW07) {
    const uint8_t load = m52ChargeTempLoadPct(in.itbFuel, in.fuelLoad, in.map, in.baro);
    hiLoad = m52EgoHighLoadInhibit(cfg, load);
  }
  if ((pg.egoType > 0U) && !in.dfco) {
    AFRValue = sim.egoCorrection;
    if ((variant == kEgoVarW07) && hiLoad) {
      AFRValue = 100U;
      sim.blockedEval = m52EgoHoldoff(cfg, in.nowMs);
      sim.AFRnextCycle = sim.ignitionCount;                   // E5: ATOMIC() { AFRnextCycle = ignitionCount; }
    } else if (((uint16_t)(sim.ignitionCount - sim.AFRnextCycle)) < 0x8000U) {
      sim.AFRnextCycle = (uint16_t)(sim.ignitionCount + pg.egoCount);
      if ((in.coolant > ((int)pg.egoTemp - 40)) && (in.rpm > ((unsigned int)pg.egoRPM * 100U)) && (in.tps <= pg.egoTPSMax) &&
          (in.o2 < pg.ego_max) && (in.o2 > pg.ego_min) && (in.runSecs > pg.ego_sdelay) && !in.dfco &&
          (in.map <= ((unsigned int)pg.egoMAPMax * 2U)) && (in.map >= ((unsigned int)pg.egoMAPMin * 2U))) {
        if ((variant != kEgoVarUpstream) && !m52EgoStepAllowed(cfg, in.rpm, in.nowMs)) {
          AFRValue = sim.egoCorrection;
        } else if (pg.egoAlgorithm == kEgoAlgSimple) {
          sim.stepped = true;
          if (in.o2 > in.afrTarget) {
            if (sim.egoCorrection < (100 + pg.egoLimit)) { AFRValue = (uint8_t)(sim.egoCorrection + 1U); }
            else { AFRValue = sim.egoCorrection; }
          } else if (in.o2 < in.afrTarget) {
            if (sim.egoCorrection > (100 - pg.egoLimit)) { AFRValue = (uint8_t)(sim.egoCorrection - 1U); }
            else { AFRValue = sim.egoCorrection; }
          } else {
            AFRValue = sim.egoCorrection;
          }
        } else if (pg.egoAlgorithm == kEgoAlgPid) {
          sim.stepped = true;
          sim.pidComputed = true;
          const int err = (int)in.o2 - (int)in.afrTarget;           // lean -> positive -> add fuel (REVERSE)
          sim.pidITerm += (err > 0) ? 1 : ((err < 0) ? -1 : 0);
          if (sim.pidITerm > (int)pg.egoLimit) { sim.pidITerm = (int)pg.egoLimit; }
          if (sim.pidITerm < -(int)pg.egoLimit) { sim.pidITerm = -(int)pg.egoLimit; }
          int out = sim.pidITerm + (err / 8);
          if (out > (int)pg.egoLimit) { out = (int)pg.egoLimit; }
          if (out < -(int)pg.egoLimit) { out = -(int)pg.egoLimit; }
          AFRValue = (uint8_t)(100 + out);
        } else {
          AFRValue = 100U;
        }
      } else {
        if (variant == kEgoVarW07) { sim.blockedEval = m52EgoHoldoff(cfg, in.nowMs); }
        AFRValue = 100U;
      }
    }
  } else if (variant == kEgoVarW07) {
    if (m52EgoHoldoff(cfg, in.nowMs)) {                       // E5: only with the module active
      sim.AFRnextCycle = sim.ignitionCount;
      sim.blockedEval = true;
    }
  }
  if (AFRValue < (100U - pg.egoLimit)) { AFRValue = (uint8_t)(100U - pg.egoLimit); }
  if (AFRValue > (100U + pg.egoLimit)) { AFRValue = (uint8_t)(100U + pg.egoLimit); }
  return AFRValue;
}

// One main-loop pass: `events` ignition events happened since the previous pass.
static uint8_t egoLoop(const struct m52_adv_config_t *cfg, const M52EgoPages &pg, M52EgoSim &sim,
                       const M52EgoInputs &in, int variant, uint16_t events) {
  sim.ignitionCount = (uint16_t)(sim.ignitionCount + events);
  sim.egoCorrection = simAfrClosedLoop(cfg, pg, sim, in, variant);
  return sim.egoCorrection;
}

static uint32_t egoDelayMsAt(const struct m52_adv_config_t &cfg, uint16_t rpm) {
  const uint8_t rpm100 = (rpm >= 25500U) ? (uint8_t)255U : (uint8_t)(rpm / 100U);
  return (uint32_t)m52InterpU8(rpm100, cfg.egoDelayRpmBins, cfg.egoDelayMs, 6U) * 10UL;
}

static bool egoHiLoadFlag() { return (m52State.statusFlags & M52_STAT_EGO_HILOAD) != 0U; }

// Ignition events per millisecond for the wasted-COP 6+3 (3 events / rev), with fractional carry.
static uint16_t egoEventsThisMs(uint16_t rpm, uint32_t &carry) {
  carry += (uint32_t)rpm * 3U;
  const uint16_t n = (uint16_t)(carry / 60000U);
  carry %= 60000U;
  return n;
}

// --- W7-T1 (E1): load ramp with the sensor asking to lean out --------------------------------------
static void testW7HighLoadOpenLoop() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();       // Bit 4 on
  for (int alg = 0; alg < 2; alg++) {
    M52EgoPages pg = makeTuneEgoPages();
    pg.egoAlgorithm = (alg == 0) ? (uint8_t)kEgoAlgPid : (uint8_t)kEgoAlgSimple;
    for (int itb = 0; itb < 2; itb++) {
      m52AdvInit();
      M52EgoSim sim;
      egoSimInit(sim);
      M52EgoSim head;
      egoSimInit(head);
      struct m52_adv_state_t headM52 = m52State;                  // the HEAD model keeps its own module state
      uint32_t now = 100000U;
      uint32_t carry = 0U;
      bool inhibit = false;
      uint8_t headMinAtWot = 100U;
      uint32_t reopenedAfterMs = 0U;
      uint32_t lastInhibitMs = 0U;
      bool sawTrimBelow85 = false;
      // 0 -> 100 -> 0 % in 0.5 % / 20 ms steps (20 s up, 20 s down) at 3000 rpm, O2 rich of target.
      for (int phase = 0; phase < 2; phase++) {
        for (int step = 0; step <= 200; step++) {
          const int load = (phase == 0) ? (step / 2) : (100 - (step / 2));
          for (int ms = 0; ms < 20; ms++) {
            now++;
            M52EgoInputs in = makeEgoInputs(3000U, (int16_t)load, now);
            in.o2 = 130U;                                             // reads rich -> controller removes fuel
            in.itbFuel = (itb != 0);
            if (itb == 0) { in.map = (uint16_t)load; in.baro = 100U; in.fuelLoad = 250; }   // ITB off: MAP / baro is the load
            const uint16_t ev = egoEventsThisMs(3000U, carry);
            const uint8_t out = egoLoop(&cfg, pg, sim, in, kEgoVarW07, ev);
            const struct m52_adv_state_t keep = m52State;
            m52State = headM52;
            const uint8_t hOut = egoLoop(&cfg, pg, head, in, kEgoVarHead, ev);
            headM52 = m52State;
            m52State = keep;
            if (load >= 85) { inhibit = true; }
            if (load <= 80) { inhibit = false; }
            M52_REQUIRE(egoHiLoadFlag() == inhibit);                  // W7-I2: 85 % on / 80 % off
            if (inhibit) {
              M52_REQUIRE(out == 100U && !sim.stepped && !sim.pidComputed);     // W7-I1: open loop, PID frozen
              lastInhibitMs = now;
              if (hOut < headMinAtWot) { headMinAtWot = hOut; }
            } else {
              M52_REQUIRE(out >= (uint8_t)(100U - pg.egoLimit) && out <= 100U);
              if (out < 100U) { sawTrimBelow85 = true; }
              if (sim.stepped && (phase == 1) && (reopenedAfterMs == 0U)) { reopenedAfterMs = now - lastInhibitMs; }
            }
          }
        }
      }
      M52_REQUIRE(sawTrimBelow85);                                    // closed loop really works at part load
      M52_REQUIRE(headMinAtWot == (uint8_t)(100U - pg.egoLimit));     // HEAD: -16 % fuel at WOT (documents E1)
      // Loop re-opens one transport delay (140 ms @ 3000 rpm) after the load fell to 80 %, not before.
      M52_REQUIRE(reopenedAfterMs >= egoDelayMsAt(cfg, 3000U));
      M52_REQUIRE(reopenedAfterMs <= egoDelayMsAt(cfg, 3000U) + 60U);
    }
  }
  std::cout << "[PASS] w07 W7-T1 (E1): load >= 85 % -> EGO = 100 (open loop, PID frozen), hysteresis 85 / 80 %, re-opens after one transport delay; HEAD leaned 16 % at WOT.\n";
}

// --- W7-T2 / W7-T3 (E2): DFCO exit and conditions coming back --------------------------------------
static void testW7HoldoffAfterBlock() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  static const uint16_t rpms[2] = { 1500U, 3500U };
  for (int r = 0; r < 2; r++) {
    const uint32_t delay = egoDelayMsAt(cfg, rpms[r]);
    // kind 0: DFCO; 1: TPS above egoTPSMax; 2: MAP below egoMAPMin; 3: CLT below egoTemp; 4: egoType off
    for (int kind = 0; kind < 5; kind++) {
      for (int variant = kEgoVarHead; variant <= kEgoVarW07; variant++) {
        M52EgoPages pg = makeTuneEgoPages();
        pg.egoTPSMax = 140U;
        m52AdvInit();
        M52EgoSim sim;
        egoSimInit(sim);
        uint32_t now = 500000U;
        uint32_t carry = 0U;
        for (int ms = 0; ms < 3000; ms++) {                        // settled closed loop on target
          now++;
          (void)egoLoop(&cfg, pg, sim, makeEgoInputs(rpms[r], 40, now), variant, egoEventsThisMs(rpms[r], carry));
        }
        M52_REQUIRE(sim.egoCorrection == 100U);
        uint32_t lastBlockedEval = 0U;
        for (int ms = 0; ms < 2000; ms++) {                        // 2 s blocked
          now++;
          M52EgoInputs in = makeEgoInputs(rpms[r], 40, now);
          M52EgoPages cur = pg;
          if (kind == 0) { in.dfco = true; }
          if (kind == 1) { in.tps = 150U; }
          if (kind == 2) { in.map = 20U; }
          if (kind == 3) { in.coolant = 60; }
          if (kind == 4) { cur.egoType = 0U; }
          M52_REQUIRE(egoLoop(&cfg, cur, sim, in, variant, egoEventsThisMs(rpms[r], carry)) == 100U);
          M52_REQUIRE(!sim.stepped);
          if (sim.blockedEval) { lastBlockedEval = now; }
        }
        // Block ends; the sensor still reads the lean gas of the cut for one transport delay.
        const uint32_t exitMs = now;
        uint32_t firstStepAfter = 0U;
        uint8_t firstStepOut = 100U;
        for (int ms = 0; (ms < 2000) && (firstStepAfter == 0U); ms++) {
          now++;
          M52EgoInputs in = makeEgoInputs(rpms[r], 40, now);
          in.o2 = ((now - exitMs) < delay) ? (uint8_t)170U : (uint8_t)147U;
          const uint8_t out = egoLoop(&cfg, pg, sim, in, variant, egoEventsThisMs(rpms[r], carry));
          if (sim.stepped) { firstStepAfter = now - exitMs; firstStepOut = out; }
        }
        M52_REQUIRE(firstStepAfter > 0U);
        if (variant == kEgoVarW07) {
          M52_REQUIRE(lastBlockedEval > 0U);
          M52_REQUIRE((exitMs + firstStepAfter - lastBlockedEval) >= delay);          // W7-I3
          M52_REQUIRE(firstStepAfter <= delay + 200U);                                 // ... and not much later
          if ((kind == 0) || (kind == 4)) {                    // blocked on every loop -> full delay after the exit
            M52_REQUIRE(firstStepAfter >= delay);
            M52_REQUIRE(firstStepOut == 100U);                 // stale lean gas already gone: no rich overshoot
          }
        } else {
          M52_REQUIRE(firstStepAfter < delay);                 // HEAD: first step while the sensor still reads lean
          M52_REQUIRE(firstStepOut > 100U);                    // -> enrichment that is not needed (documents E2)
        }
      }
    }
  }
  std::cout << "[PASS] w07 W7-T2/T3 (E2): after DFCO / failed conditions the first EGO step waits one transport delay (HEAD stepped at once on stale lean gas).\n";
}

// --- W7-T12 (A1, E5): the loop re-opens one transport delay after a block of ANY length ------------
// `AFRnextCycle` must follow `ignitionCount` while closed loop is held open; otherwise
// `(uint16_t)(ignitionCount - AFRnextCycle) < 0x8000` stays false for up to 32768 further ignitions.
static uint32_t egoFirstStepAfterBlock(const struct m52_adv_config_t *cfg, const M52EgoPages &pg, int variant,
                                       uint16_t rpm, int kind, uint32_t blockEvents) {
  m52AdvInit();
  M52EgoSim sim;
  egoSimInit(sim);
  uint32_t now = 1000U;
  uint32_t carry = 0U;
  for (int ms = 0; ms < 2000; ms++) { now++; (void)egoLoop(cfg, pg, sim, makeEgoInputs(rpm, 40, now), variant, egoEventsThisMs(rpm, carry)); }
  uint32_t events = 0U;
  while (events < blockEvents) {
    now++;
    M52EgoInputs in = makeEgoInputs(rpm, (kind == 0) ? (int16_t)95 : (int16_t)40, now);     // kind 0: load >= 85 %, 1: DFCO
    in.dfco = (kind == 1);
    const uint16_t ev = egoEventsThisMs(rpm, carry);
    events += ev;
    (void)egoLoop(cfg, pg, sim, in, variant, ev);
  }
  const uint32_t exitMs = now;
  for (uint32_t ms = 0U; ms < 400000UL; ms++) {
    now++;
    (void)egoLoop(cfg, pg, sim, makeEgoInputs(rpm, 40, now), variant, egoEventsThisMs(rpm, carry));
    if (sim.stepped) { return now - exitMs; }
  }
  return 0xFFFFFFFFUL;
}

static void testW7ReopenAfterLongInhibit() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const M52EgoPages pg = makeTuneEgoPages();
  static const uint32_t blockEvents[7] = { 100UL, 32000UL, 32767UL, 32768UL, 40000UL, 65536UL, 100000UL };
  static const uint16_t rpms[2] = { 3000U, 6000U };
  for (int r = 0; r < 2; r++) {
    const uint32_t delay = egoDelayMsAt(cfg, rpms[r]);
    const uint32_t egoCountMs = ((uint32_t)pg.egoCount * 60000UL) / ((uint32_t)rpms[r] * 3UL) + 2U;   // egoCount ignitions
    for (int kind = 0; kind < 2; kind++) {
      for (int n = 0; n < 7; n++) {
        const uint32_t first = egoFirstStepAfterBlock(&cfg, pg, kEgoVarW07, rpms[r], kind, blockEvents[n]);
        if ((first < delay) || (first > (delay + egoCountMs))) {                       // W7-I7
          std::fprintf(stderr, "W7 re-open after %s for %lu ignition events @ %u rpm: first EGO step after %lu ms (expected %lu..%lu ms)\n",
                       (kind == 0) ? "load >= 85 %" : "DFCO", (unsigned long)blockEvents[n], (unsigned)rpms[r],
                       (unsigned long)first, (unsigned long)delay, (unsigned long)(delay + egoCountMs));
          M52_REQUIRE(false);
        }
      }
    }
  }
  // Module off (Bit 4 off / erased Page 15): long DFCO behaves exactly as upstream 202501.7, including
  // its wrap-around wait (upstream limitation, documented; not changed in bypass).
  struct m52_adv_config_t bit4Off = cfg;
  bit4Off.m52AdvFlags = (uint8_t)(bit4Off.m52AdvFlags & (uint8_t)(~M52_FLAG_EGO_DELAY));
  static const uint32_t bypassEvents[3] = { 100UL, 40000UL, 65536UL };
  for (int n = 0; n < 3; n++) {
    const uint32_t up = egoFirstStepAfterBlock(NULL, pg, kEgoVarUpstream, 6000U, 1, bypassEvents[n]);
    M52_REQUIRE(egoFirstStepAfterBlock(&bit4Off, pg, kEgoVarW07, 6000U, 1, bypassEvents[n]) == up);
    M52_REQUIRE(egoFirstStepAfterBlock(NULL, pg, kEgoVarW07, 6000U, 1, bypassEvents[n]) == up);
    M52_REQUIRE((bypassEvents[n] == 40000UL) ? (up > 50000UL) : (up < 100U));
  }
  // Flag on but delay axis invalid: high-load inhibit works and the gate is still re-armed (no delay to wait).
  struct m52_adv_config_t badBins = cfg;
  badBins.egoDelayRpmBins[5] = badBins.egoDelayRpmBins[0];
  M52_REQUIRE(egoFirstStepAfterBlock(&badBins, pg, kEgoVarW07, 6000U, 0, 40000UL) <= 25U);
  std::cout << "[PASS] w07 W7-T12 (E5): closed loop re-opens one transport delay (+ <= egoCount ignitions) after high load / DFCO of 100 .. 100,000 ignitions; module off == upstream.\n";
}

// --- W7-T4: millis() rollover -------------------------------------------------------------------------
static void testW7MillisRollover() {
  const struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const uint32_t delay = egoDelayMsAt(cfg, 800U);               // 480 ms
  M52_REQUIRE(delay == 480U);
  for (uint32_t stepMs = 1U; stepMs <= 50U; stepMs += 7U) {
    for (int side = 0; side < 3; side++) {                      // holdoff before the wrap, exactly at 0, after it
      m52AdvInit();
      uint32_t now = 0xFFFFFF00UL;
      const uint32_t holdAt = (side == 0) ? 0xFFFFFFF0UL : ((side == 1) ? 0x00000000UL : 0x00000040UL);
      bool held = false;
      uint32_t waited = 0U;
      bool stepped = false;
      for (int i = 0; (i < 2000) && !stepped; i++) {
        now += stepMs;
        if (!held && ((uint32_t)(now - holdAt) < 0x80000000UL)) {       // reached holdAt (modular)
          M52_REQUIRE(m52EgoHoldoff(&cfg, holdAt));                        // module active -> true
          M52_REQUIRE(m52State.egoLastStepMs == holdAt && (m52State.statusFlags & M52_STAT_EGO_WAITING) == 0U);
          held = true;
        }
        if (held) {
          const bool ok = m52EgoStepAllowed(&cfg, 800U, now);
          waited = now - holdAt;                                           // uint32 modular
          M52_REQUIRE(ok == (waited >= delay));                            // exact, on both sides of the wrap
          M52_REQUIRE(((m52State.statusFlags & M52_STAT_EGO_WAITING) != 0U) == !ok);
          stepped = ok;
        }
      }
      M52_REQUIRE(stepped && waited >= delay && waited < (delay + stepMs));   // never blocked longer than the delay
    }
  }
  // AVR parity points (W7-T11).
  m52AdvInit();
  M52_REQUIRE(m52EgoHoldoff(&cfg, 0xFFFFFFF0UL));
  M52_REQUIRE(m52EgoStepAllowed(&cfg, 800U, 0x00000100UL) == false);      // 272 ms < 480
  M52_REQUIRE(m52EgoStepAllowed(&cfg, 800U, 0x000001D0UL) == true);       // 480 ms
  m52AdvInit();
  M52_REQUIRE(!m52EgoHighLoadInhibit(&cfg, 84U) && m52EgoHighLoadInhibit(&cfg, 85U));
  M52_REQUIRE(m52EgoHighLoadInhibit(&cfg, 82U) && m52EgoHighLoadInhibit(&cfg, 81U) && !m52EgoHighLoadInhibit(&cfg, 80U));
  M52_REQUIRE(!m52EgoHighLoadInhibit(&cfg, 84U) && m52EgoHighLoadInhibit(&cfg, 255U) && !m52EgoHighLoadInhibit(&cfg, 0U));
  std::cout << "[PASS] w07 W7-T4: transport-delay holdoff exact across the 49.7-day millis() rollover (steps 1..50 ms).\n";
}

// --- W7-T5 / W7-T6 / W7-T7: bypass, authority, fuzz ---------------------------------------------------
static void testW7BypassAuthorityFuzz() {
  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t bit4Off = makeDefaultM52Cfg();
  bit4Off.m52AdvFlags = (uint8_t)(bit4Off.m52AdvFlags & (uint8_t)(~M52_FLAG_EGO_DELAY));
  const struct m52_adv_config_t on = makeDefaultM52Cfg();
  struct m52_adv_config_t badBins = on;                         // flag on, delay axis invalid
  badBins.egoDelayRpmBins[5] = badBins.egoDelayRpmBins[0];
  const struct m52_adv_config_t *cfgs[6] = { &on, &bit4Off, &zeroCfg, &ffCfg, NULL, &badBins };

  // W7-T5: module off -> helpers are inert.
  for (int c = 1; c < 5; c++) {
    m52AdvInit();
    m52State.egoLastStepMs = 12345U;
    m52State.statusFlags = (uint8_t)(M52_STAT_EGO_HILOAD | M52_STAT_EGO_WAITING | M52_STAT_TPS_FAULT);
    M52_REQUIRE(!m52EgoHoldoff(cfgs[c], 99999U));                              // module off -> false, inert
    M52_REQUIRE(m52State.egoLastStepMs == 12345U);
    M52_REQUIRE((m52State.statusFlags & M52_STAT_EGO_WAITING) != 0U);          // untouched
    for (int load = 0; load <= 255; load++) { M52_REQUIRE(!m52EgoHighLoadInhibit(cfgs[c], (uint8_t)load) && !egoHiLoadFlag()); }
    M52_REQUIRE((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);
  }
  // Flag on but delay axis invalid: high-load inhibit still works, holdoff / delay are inert.
  m52AdvInit();
  m52State.egoLastStepMs = 777U;
  M52_REQUIRE(!m52EgoHoldoff(&badBins, 99999U));
  M52_REQUIRE(m52State.egoLastStepMs == 777U && m52EgoHighLoadInhibit(&badBins, 90U) && m52EgoStepAllowed(&badBins, 800U, 778U));

  // W7-T7 fuzz: six configs in lock-step with the upstream model (shared inputs).
  uint32_t rng = 0xE607F022UL;
  uint32_t steps = 0U;
  uint32_t inhibited = 0U;
  uint32_t wraps = 0U;
  for (int c = 0; c < 6; c++) {
    M52EgoPages pg = makeTuneEgoPages();
    m52AdvInit();
    M52EgoSim sim;
    egoSimInit(sim);
    M52EgoSim up;
    egoSimInit(up);
    uint32_t now = 0xFFFE0000UL;                                  // wraps during the run
    uint32_t lastBlockMs = now;
    bool everBlocked = false;
    uint16_t rpm = 2000U;
    int load = 40;
    bool dfco = false;
    bool condFail = false;
    for (uint32_t iter = 0; iter < 34000UL; iter++) {
      rng = rng * 1664525UL + 1013904223UL;
      const uint32_t a = rng;
      rng = rng * 1664525UL + 1013904223UL;
      const uint32_t b = rng;
      if ((iter % 257U) == 0U) {                                   // live edits of the EGO page
        pg.egoLimit = (uint8_t)(a >> 24);                          // W7-T6: 0..255
        pg.egoAlgorithm = (((a >> 20) & 1U) != 0U) ? (uint8_t)kEgoAlgPid : (uint8_t)kEgoAlgSimple;
        pg.egoCount = (uint8_t)(1U + ((a >> 12) % 12U));
        pg.egoType = (((a >> 8) & 0xFU) == 0U) ? (uint8_t)0U : (uint8_t)2U;
        sim.egoCorrection = (uint8_t)(b >> 24);                    // out-of-range starting correction
        up.egoCorrection = sim.egoCorrection;
        sim.pidITerm = 0; up.pidITerm = 0;
      }
      if (((a >> 28) & 0xFU) == 0U) { rpm = (uint16_t)(500U + ((a >> 8) % 6500U)); }
      if (((a >> 24) & 0xFU) < 3U) { load += (int)((b >> 28) % 9U) - 4; }
      if (((b >> 24) & 0x3FU) == 0U) { load = (int)((b >> 8) % 110U); }
      if (load < 0) { load = 0; }
      if (load > 100) { load = 100; }
      if (((a >> 16) & 0xFFU) < 3U) { dfco = !dfco; }
      if (((b >> 16) & 0xFFU) < 3U) { condFail = !condFail; }
      const uint32_t before = now;
      now += 1U + ((b >> 4) % 20U);
      if (now < before) { wraps++; }
      M52EgoInputs in = makeEgoInputs(rpm, (int16_t)load, now);
      in.dfco = dfco;
      if (condFail) { in.coolant = 20; }
      in.o2 = (uint8_t)(100U + ((a >> 4) % 90U));
      const uint16_t ev = (uint16_t)((b >> 12) % 4U);

      const uint8_t out = egoLoop(cfgs[c], pg, sim, in, kEgoVarW07, ev);
      const uint8_t upOut = egoLoop(NULL, pg, up, in, kEgoVarUpstream, ev);
      steps++;
      // W7-I4 (authority): the upstream clamps are byte / unsigned arithmetic, well defined for limit <= 100.
      if (pg.egoLimit <= 100U) { M52_REQUIRE(out >= (uint8_t)(100U - pg.egoLimit) && (unsigned)out <= (100U + pg.egoLimit)); }
      if ((c >= 1) && (c <= 4)) {
        M52_REQUIRE(out == upOut && sim.stepped == up.stepped && sim.AFRnextCycle == up.AFRnextCycle);    // W7-I5
        M52_REQUIRE(!egoHiLoadFlag());
      } else {
        const bool hi = egoHiLoadFlag();
        if (load >= 85) { M52_REQUIRE(hi); }
        if (load <= 80) { M52_REQUIRE(!hi); }
        if (hi) {
          inhibited++;
          M52_REQUIRE(!sim.stepped && !sim.pidComputed);                                    // W7-I1
          if (pg.egoLimit <= 100U) { M52_REQUIRE(out == 100U); }
        }
        if (c == 0) {
          if (sim.blockedEval) { lastBlockMs = now; everBlocked = true; }
          if (sim.stepped && everBlocked) {
            M52_REQUIRE((uint32_t)(now - lastBlockMs) >= egoDelayMsAt(on, rpm));            // W7-I3 (uint32 modular)
          }
        }
      }
    }
  }
  M52_REQUIRE(steps > 200000UL && inhibited > 3000UL && wraps >= 6U);                // fuzz is not vacuous
  std::cout << "[PASS] w07 W7-T5/T6/T7: bypass == upstream model, authority clamps, fuzz " << steps << " steps (" << inhibited
            << " high-load inhibited, " << wraps << " millis() wraps), W7-I1..I5, 0 UBSan issues.\n";
}

// --- W7-T8: source guards --------------------------------------------------------------------------------
static void testW7SourceGuards() {
  const std::string corr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/corrections.cpp");
  const std::string m52 = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/m52_advanced.cpp");
  M52_REQUIRE(countOccurrences(corr,
      "bytecorrectionAFRClosedLoop(void){byteAFRValue=100U;"
      "#ifdefined(M52_ADV_FORK)"
      "constuint8_tm52EgoLoad=m52ChargeTempLoadPct(m52UseItbForFuel(M52_CFG),currentStatus.fuelLoad,currentStatus.MAP,currentStatus.baro);"
      "constboolm52EgoHiLoad=m52EgoHighLoadInhibit(M52_CFG,m52EgoLoad);"
      "#endif"
      "if((configPage6.egoType>0)&&(BIT_CHECK(currentStatus.status1,BIT_STATUS1_DFCO)!=1)){"
      "AFRValue=currentStatus.egoCorrection;"
      "#ifdefined(M52_ADV_FORK)"
      "if(m52EgoHiLoad){AFRValue=100U;(void)m52EgoHoldoff(M52_CFG,millis());ATOMIC(){AFRnextCycle=ignitionCount;}}else"
      "#endif"
      "if(((uint16_t)(ignitionCount-AFRnextCycle))<UINT16_HALF_RANGE){"
      "AFRnextCycle=ignitionCount+configPage6.egoCount;"
      "#ifdefined(M52_ADV_FORK)"
      "if(((configPage2.canWBO!=0U)||m52EgoO2RailOk(M52_CFG,currentStatus.O2ADC))&&(currentStatus.coolant>(int)(configPage6.egoTemp-CALIBRATION_TEMPERATURE_OFFSET))&&(currentStatus.RPM>(unsignedint)(configPage6.egoRPM*100))"
      "&&(currentStatus.TPS<=configPage6.egoTPSMax)&&(currentStatus.O2<configPage6.ego_max)&&(currentStatus.O2>configPage6.ego_min)"
      "&&(currentStatus.runSecs>configPage6.ego_sdelay)&&(BIT_CHECK(currentStatus.status1,BIT_STATUS1_DFCO)==0)"
      "&&(currentStatus.MAP<=(configPage9.egoMAPMax*2))&&(currentStatus.MAP>=(configPage9.egoMAPMin*2)))"
      "#else"
      "if((currentStatus.coolant>(int)(configPage6.egoTemp-CALIBRATION_TEMPERATURE_OFFSET))&&(currentStatus.RPM>(unsignedint)(configPage6.egoRPM*100))"
      "&&(currentStatus.TPS<=configPage6.egoTPSMax)&&(currentStatus.O2<configPage6.ego_max)&&(currentStatus.O2>configPage6.ego_min)"
      "&&(currentStatus.runSecs>configPage6.ego_sdelay)&&(BIT_CHECK(currentStatus.status1,BIT_STATUS1_DFCO)==0)"
      "&&(currentStatus.MAP<=(configPage9.egoMAPMax*2))&&(currentStatus.MAP>=(configPage9.egoMAPMin*2)))"
      "#endif{"
      "#ifdefined(M52_ADV_FORK)"
      "if(!m52EgoStepAllowed(M52_CFG,currentStatus.RPM,millis())){AFRValue=currentStatus.egoCorrection;}else"
      "#endif"
      "if(configPage6.egoAlgorithm==EGO_ALGORITHM_SIMPLE){") == 1U);
  M52_REQUIRE(countOccurrences(corr,
      "boolPID_compute=egoPID.Compute();if(PID_compute==true){AFRValue=100+PID_output;}}"
      "else{AFRValue=100;}}"
      "else{"
      "#ifdefined(M52_ADV_FORK)"
      "(void)m52EgoHoldoff(M52_CFG,millis());"
      "#endif"
      "AFRValue=100;}}}"
      "#ifdefined(M52_ADV_FORK)"
      "else{if(m52EgoHoldoff(M52_CFG,millis())){ATOMIC(){AFRnextCycle=ignitionCount;}}}"
      "#endif"
      "if(AFRValue<(100U-configPage6.egoLimit)){AFRValue=(100U-configPage6.egoLimit);}"
      "if(AFRValue>(100U+configPage6.egoLimit)){AFRValue=(100U+configPage6.egoLimit);}"
      "returnAFRValue;}") == 1U);
  M52_REQUIRE(countOccurrences(corr, "m52EgoHighLoadInhibit(") == 1U && countOccurrences(corr, "m52EgoStepAllowed(") == 1U);
  M52_REQUIRE(countOccurrences(corr, "m52EgoHoldoff(") == 3U && countOccurrences(corr, "ATOMIC(){AFRnextCycle=ignitionCount;}") == 2U);
  M52_REQUIRE(countOccurrences(corr, "AFRnextCycle=") == 4U);            // init, 2 re-arms, upstream advance
  M52_REQUIRE(countOccurrences(corr, "#ifdefined(M52_ADV_FORK)#include<SimplyAtomic.h>#endif") == 1U);
  M52_REQUIRE(countOccurrences(m52,
      "boolm52EgoHoldoff(conststructm52_adv_config_t*cfg,uint32_tnowMs){"
      "if(m52CfgInvalidOrErased(cfg)||((cfg->m52AdvFlags&M52_FLAG_EGO_DELAY)==0U)||(cfg->egoDelayRpmBins[5]<=cfg->egoDelayRpmBins[0])){returnfalse;}"
      "m52State.egoLastStepMs=nowMs;m52State.statusFlags&=(uint8_t)(~M52_STAT_EGO_WAITING);returntrue;}") == 1U);
  M52_REQUIRE(countOccurrences(m52,
      "boolm52EgoHighLoadInhibit(conststructm52_adv_config_t*cfg,uint8_tloadPct){"
      "if(m52CfgInvalidOrErased(cfg)||((cfg->m52AdvFlags&M52_FLAG_EGO_DELAY)==0U)){m52State.statusFlags&=(uint8_t)(~M52_STAT_EGO_HILOAD);returnfalse;}"
      "if(loadPct>=M52_EGO_HILOAD_ON_PCT){m52State.statusFlags|=M52_STAT_EGO_HILOAD;}"
      "elseif(loadPct<=M52_EGO_HILOAD_OFF_PCT){m52State.statusFlags&=(uint8_t)(~M52_STAT_EGO_HILOAD);}"
      "return((m52State.statusFlags&M52_STAT_EGO_HILOAD)!=0U);}") == 1U);
  M52_REQUIRE(corr.find("currentStatus.egoCorrection=correctionAFRClosedLoop();") != std::string::npos);
  M52_REQUIRE(countOccurrences(m52,
      "boolm52EgoStepAllowed(conststructm52_adv_config_t*cfg,uint16_trpm,uint32_tnowMs){"
      "if(m52CfgInvalidOrErased(cfg)||((cfg->m52AdvFlags&M52_FLAG_EGO_DELAY)==0U)||(cfg->egoDelayRpmBins[5]<=cfg->egoDelayRpmBins[0])){"
      "m52State.statusFlags&=(uint8_t)(~M52_STAT_EGO_WAITING);returntrue;}"
      "uint8_trpm100=(rpm>=25500U)?255U:(uint8_t)(rpm/100U);"
      "uint8_tdelay10ms=m52InterpU8(rpm100,cfg->egoDelayRpmBins,cfg->egoDelayMs,6U);"
      "uint32_trequiredMs=(uint32_t)delay10ms*10UL;"
      "if((nowMs-m52State.egoLastStepMs)>=requiredMs){m52State.egoLastStepMs=nowMs;m52State.statusFlags&=(uint8_t)(~M52_STAT_EGO_WAITING);returntrue;}"
      "m52State.statusFlags|=M52_STAT_EGO_WAITING;returnfalse;}") == 1U);
  std::cout << "[PASS] w07 W7-T8 source guards: high-load inhibit, 3 holdoff points and 2 atomic AFRnextCycle re-arms in correctionAFRClosedLoop(); upstream conditions / clamps intact.\n";
}

static void runW07EgoSuite() {
  testW7HighLoadOpenLoop();
  testW7HoldoffAfterBlock();
  testW7MillisRollover();
  testW7BypassAuthorityFuzz();
  testW7SourceGuards();
  testW7ReopenAfterLongInhibit();
}

// =====================================================================================================
// w08_pazi88_hw_init_sram (docs/specs/w08_pazi88_hw_init_sram.md)
//   H1: coil pins pre-loaded with the idle level before they become outputs (no boot dwell / stray spark)
//   H2: blank EEPROM -> BMW PnP map (31), the only supported board
//   H3: freeRam() = stack high-water mark over a gap painted at the very start of setup()
// None of init.cpp / board_avr2560.cpp / speeduino.ino / platformio.ini compiles on the host, and the simavr
// unit-test env does not define M52_ADV_FORK (so W8-T8 cannot run there): this suite is exact-text guards on the
// real sources plus two small host models. Real-AVR truth = Gate 1 build + bench (W8-T9 / W8-T10).
// =====================================================================================================
static std::string w8RepoRoot() {
  const std::string self(__FILE__);
  const size_t tail = self.rfind("tests/test_m52_advanced.cpp");
  const std::string root = (tail != std::string::npos) ? self.substr(0, tail) : std::string();
  const std::string roots[3] = { root, std::string("./"), std::string("../") };
  for (int i = 0; i < 3; i++) {
    std::string probe;
    if (readTextFile(roots[i] + "speeduino-m52-adv/platformio.ini", probe)) { return roots[i]; }
  }
  const bool repoRootFound = false;
  M52_REQUIRE(repoRootFound);                                   // fail closed
  return std::string();
}

static std::vector<std::string> w8SplitTokens(const std::string &s) {
  std::vector<std::string> out;
  std::istringstream ss(s);
  std::string tok;
  while (ss >> tok) { out.push_back(tok); }
  return out;
}

static size_t w8CountToken(const std::vector<std::string> &v, const std::string &tok) {
  size_t n = 0;
  for (size_t i = 0; i < v.size(); i++) { if (v[i] == tok) { n++; } }
  return n;
}

static size_t w8CountPrefix(const std::vector<std::string> &v, const std::string &prefix) {
  size_t n = 0;
  for (size_t i = 0; i < v.size(); i++) { if (v[i].compare(0, prefix.size(), prefix) == 0) { n++; } }
  return n;
}

// Minimal PlatformIO .ini reader: value of `key` inside `[section]` (';' / '#' comments removed, indented
// continuation lines appended). Returns how many times the key is defined in that section.
static size_t w8IniValue(const std::string &ini, const std::string &section, const std::string &key,
                         std::string &value, size_t *sectionCount) {
  std::istringstream ss(ini);
  std::string line;
  bool inSection = false;
  bool inKey = false;
  size_t keyCount = 0;
  size_t secCount = 0;
  value.clear();
  while (std::getline(ss, line)) {
    if (!line.empty() && (line[line.size() - 1U] == '\r')) { line.erase(line.size() - 1U); }
    if (!line.empty() && ((line[0] == ';') || (line[0] == '#'))) { continue; }
    const size_t sc = line.find(" ;");
    if (sc != std::string::npos) { line.erase(sc); }
    if (line.find_first_not_of(" \t") == std::string::npos) { continue; }
    if (line[0] == '[') {
      inSection = (line.compare(0, section.size() + 2U, "[" + section + "]") == 0);
      if (inSection) { secCount++; }
      inKey = false;
      continue;
    }
    if (!inSection) { continue; }
    if ((line[0] == ' ') || (line[0] == '\t')) {
      if (inKey) { value += " " + line; }
      continue;
    }
    const size_t eq = line.find('=');
    if (eq == std::string::npos) { inKey = false; continue; }
    std::string k = line.substr(0, eq);
    while (!k.empty() && ((k[k.size() - 1U] == ' ') || (k[k.size() - 1U] == '\t'))) { k.erase(k.size() - 1U); }
    inKey = (k == key);
    if (inKey) { keyCount++; value += " " + line.substr(eq + 1U); }
  }
  if (sectionCount != NULL) { *sectionCount = secCount; }
  return keyCount;
}

// --- W8-T1 / W8-I4: production build flags and the Serial3 strip guards ---------------------------------
static void testW8BuildFlagsAndSerial3() {
  const std::string root = w8RepoRoot();
  std::string ini;
  M52_REQUIRE(readTextFile(root + "speeduino-m52-adv/platformio.ini", ini));
  const std::string env = "env:m52_pazi88_mega2560";
  std::string v;
  size_t secCount = 0;

  M52_REQUIRE(w8IniValue(ini, env, "build_flags", v, &secCount) == 1U);
  M52_REQUIRE(secCount == 1U);
  const std::vector<std::string> flags = w8SplitTokens(v);
  const char *required[5] = { "-O2", "-DINJ_CHANNELS=6", "-DIGN_CHANNELS=3", "-DM52_ADV_FORK=1", "-DM52_DISABLE_SERIAL3=1" };
  for (int i = 0; i < 5; i++) { M52_REQUIRE(w8CountToken(flags, required[i]) == 1U); }
  M52_REQUIRE(w8CountPrefix(flags, "-O") == 1U);                       // -O2 is the only optimisation level
  M52_REQUIRE(w8CountPrefix(flags, "-DINJ_CHANNELS") == 1U);           // no second, conflicting definition
  M52_REQUIRE(w8CountPrefix(flags, "-DIGN_CHANNELS") == 1U);
  M52_REQUIRE(w8CountPrefix(flags, "-DM52_ADV_FORK") == 1U);
  M52_REQUIRE(w8CountPrefix(flags, "-DM52_DISABLE_SERIAL3") == 1U);
  M52_REQUIRE(w8CountPrefix(flags, "-U") == 0U);                       // nothing undefined again
  M52_REQUIRE(v.find("${") == std::string::npos);                      // no flags inherited by interpolation

  M52_REQUIRE(w8IniValue(ini, env, "build_unflags", v, NULL) == 1U);
  const std::vector<std::string> unflags = w8SplitTokens(v);
  M52_REQUIRE(unflags.size() == 1U && unflags[0] == "-Os");            // framework default -Os removed, nothing else

  M52_REQUIRE(w8IniValue(ini, env, "platform", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "atmelavr");
  M52_REQUIRE(w8IniValue(ini, env, "board", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "megaatmega2560");
  M52_REQUIRE(w8IniValue(ini, env, "framework", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "arduino");
  // Other ways PlatformIO could silently change the flags of this env.
  M52_REQUIRE(w8IniValue(ini, env, "extends", v, NULL) == 0U);
  M52_REQUIRE(w8IniValue(ini, env, "build_src_flags", v, NULL) == 0U);
  M52_REQUIRE(w8IniValue(ini, "env", "build_flags", v, &secCount) == 0U && secCount == 0U);   // no global [env]

  // Serial3 is stripped by two preprocessor guards in the board header ...
  const std::string hdr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/board_avr2560.h");
  M52_REQUIRE(countOccurrences(hdr, "#ifnotdefined(__AVR_ATmega2561__)&&!defined(M52_DISABLE_SERIAL3)#defineUSE_SERIAL3#endif") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "#if(defined(__AVR_ATmega1280__)||defined(__AVR_ATmega2560__))&&!defined(M52_DISABLE_SERIAL3)"
                                    "#definesecondarySerial_AVAILABLE#endif") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "#defineUSE_SERIAL3") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "#definesecondarySerial_AVAILABLE") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "M52_DISABLE_SERIAL3") == 2U);
  M52_REQUIRE(countOccurrences(hdr, "Serial3") == 0U);                 // the header never names the object itself
  // ... and the only reference to the Serial3 object in the AVR board file sits behind the second guard.
  const std::string brd = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/board_avr2560.cpp");
  M52_REQUIRE(countOccurrences(brd, "#ifdefsecondarySerial_AVAILABLEpSecondarySerial=&Serial3;#endif") == 1U);
  M52_REQUIRE(countOccurrences(brd, "Serial3") == 1U);
}

// --- W8-T2: BMW PnP (Pazi88) AVR pin map untouched ---------------------------------------------------
static void testW8BmwPnpPinMap() {
  const std::string init = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/init.cpp");
  M52_REQUIRE(countOccurrences(init, "case31:") == 1U);
  const std::string avrMap = sliceBetween(init, "case31:", "#elifdefined(STM32F407xx)");
  M52_REQUIRE(avrMap ==
    "case31:#ifdefined(CORE_AVR)"
    "pinInjector1=8;pinInjector2=9;pinInjector3=10;pinInjector4=11;pinInjector5=12;pinInjector6=50;pinInjector7=39;pinInjector8=42;"
    "pinCoil1=40;pinCoil2=38;pinCoil3=52;pinCoil4=48;pinCoil5=36;pinCoil6=34;pinCoil7=46;pinCoil8=53;"
    "pinTrigger=19;pinTrigger2=18;pinTrigger3=20;"
    "pinTPS=A2;pinMAP=A3;pinEMAP=A15;pinIAT=A0;pinCLT=A1;pinO2=A8;pinBat=A4;pinBaro=A5;"
    "pinDisplayReset=41;pinTachOut=49;pinIdle1=5;pinIdle2=6;pinBoost=7;pinVVT_1=4;pinVVT_2=26;pinFuelPump=45;"
    "pinStepperDir=16;pinStepperStep=17;pinStepperEnable=24;pinFan=47;pinLaunch=51;pinFlex=2;pinResetControl=43;pinVSS=3;"
    "pinWMIEmpty=31;pinWMIIndicator=33;pinWMIEnabled=35;pinIdleUp=37;pinCTPS=A6;");
  // The 6 injector and 6 coil pins the Pazi88 6+3 hardware uses are 12 distinct Mega pins, none of them 0 / 1 (USB serial).
  const int used[12] = { 8, 9, 10, 11, 12, 50, 40, 38, 52, 48, 36, 34 };
  for (int i = 0; i < 12; i++) {
    M52_REQUIRE(used[i] > 1 && used[i] <= 53);
    for (int j = i + 1; j < 12; j++) { M52_REQUIRE(used[i] != used[j]); }
  }
}

// --- W8-T3 / W8-I1: coil idle level loaded into PORT before the pins become outputs ------------------
// Host model of one AVR GPIO pin (DDR / PORT bits) under the Arduino digitalWrite() / pinMode() semantics.
struct W8Pin {
  bool ddr;            // true = output
  bool port;           // output level, or pull-up enable while the pin is an input
  bool drivenLowSeen;  // the pin has actively driven LOW at some point
  bool drivenHighSeen;
};
static void w8PinTrack(W8Pin &p) {
  if (p.ddr) { if (p.port) { p.drivenHighSeen = true; } else { p.drivenLowSeen = true; } }
}
static void w8DigitalWrite(W8Pin &p, bool level) { p.port = level; w8PinTrack(p); }
static void w8PinModeOutput(W8Pin &p) { p.ddr = true; w8PinTrack(p); }

static void testW8CoilIdlePreload() {
  // Model: after reset every pin is an input with PORT = 0. "Going High" (IgInv = 1) drivers charge on LOW.
  for (int igInv = 0; igInv <= 1; igInv++) {
    const bool idle = (igInv == 1);                 // (configPage4.IgInv == GOING_HIGH) ? HIGH : LOW
    const bool charging = !idle;
    for (int h1 = 0; h1 <= 1; h1++) {
      W8Pin pin = { false, false, false, false };
      if (h1 == 1) { w8DigitalWrite(pin, idle); }   // H1 (M52): digitalWrite(pinCoilN, m52CoilIdle)
      w8PinModeOutput(pin);                         // upstream: pinMode(pinCoilN, OUTPUT)
      const bool chargedBeforeEnd = charging ? pin.drivenHighSeen : pin.drivenLowSeen;
      w8DigitalWrite(pin, idle);                    // upstream, later in initialiseAll(): endCoilNCharge()
      M52_REQUIRE(pin.ddr && (pin.port == idle));
      if (h1 == 1) {
        M52_REQUIRE(!chargedBeforeEnd);             // W8-I1: never at the charging level, either polarity
        M52_REQUIRE(charging ? !pin.drivenHighSeen : !pin.drivenLowSeen);
      } else {
        // Upstream alone: "Going High" coils charge from pinMode() until endCoilNCharge() and then fire (the defect);
        // "Going Low" was already clean, so H1 changes nothing for the shipped tunes.
        M52_REQUIRE(chargedBeforeEnd == (igInv == 1));
      }
    }
  }

  const std::string init = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/init.cpp");
  M52_REQUIRE(countOccurrences(init,
    "if(ignitionOutputControl==OUTPUT_CONTROL_DIRECT){"
    "#ifdefined(M52_ADV_FORK)"
    "constuint8_tm52CoilIdle=(configPage4.IgInv==GOING_HIGH)?HIGH:LOW;"
    "digitalWrite(pinCoil1,m52CoilIdle);digitalWrite(pinCoil2,m52CoilIdle);digitalWrite(pinCoil3,m52CoilIdle);"
    "digitalWrite(pinCoil4,m52CoilIdle);digitalWrite(pinCoil5,m52CoilIdle);digitalWrite(pinCoil6,m52CoilIdle);"
    "#endif"
    "pinMode(pinCoil1,OUTPUT);pinMode(pinCoil2,OUTPUT);pinMode(pinCoil3,OUTPUT);pinMode(pinCoil4,OUTPUT);"
    "#if(IGN_CHANNELS>=5)pinMode(pinCoil5,OUTPUT);"
    "#elseif((configPage4.sparkMode==IGN_MODE_WASTEDCOP)&&(configPage2.nCylinders>=6)){pinMode(pinCoil5,OUTPUT);}#endif"
    "#if(IGN_CHANNELS>=6)pinMode(pinCoil6,OUTPUT);"
    "#elseif((configPage4.sparkMode==IGN_MODE_WASTEDCOP)&&(configPage2.nCylinders>=6)){pinMode(pinCoil6,OUTPUT);}#endif") == 1U);
  // No other place makes a coil pin an output or writes it through digitalWrite().
  M52_REQUIRE(countOccurrences(init, "ignitionOutputControl==OUTPUT_CONTROL_DIRECT") == 1U);
  M52_REQUIRE(countOccurrences(init, "pinMode(pinCoil1,OUTPUT);") == 1U);
  M52_REQUIRE(countOccurrences(init, "pinMode(pinCoil") == 10U);       // 1..4, 5 x2, 6 x2, 7, 8
  M52_REQUIRE(countOccurrences(init, "digitalWrite(pinCoil") == 6U);
  M52_REQUIRE(countOccurrences(init, "m52CoilIdle") == 7U);
  // Polarity: H1 uses the same convention as the scheduler's own "stop charging" (and GOING_HIGH is still 1).
  const std::string glob = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/globals.h");
  M52_REQUIRE(countOccurrences(glob, "#defineGOING_LOW0#defineGOING_HIGH1") == 1U);
  const std::string sio = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/scheduledIO.h");
  for (int n = 1; n <= 6; n++) {
    const std::string c = std::string("coil") + (char)('0' + n);
    M52_REQUIRE(countOccurrences(sio, "#define" + c + "StopCharging_DIRECT()(configPage4.IgInv==GOING_HIGH?" + c + "High_DIRECT():" +
                                      c + "Low_DIRECT())") == 1U);
  }
  // Boot order inside initialiseAll(): pin mapping (H1) -> end all coil charges -> schedulers.
  const size_t posMap = init.find("else{setPinMapping(configPage2.pinMapping);}");
  const size_t posEnd = init.find("endCoil1Charge();endCoil2Charge();endCoil3Charge();endCoil4Charge();endCoil5Charge();"
                                  "#if(IGN_CHANNELS>=6)endCoil6Charge();"
                                  "#elseif((configPage4.sparkMode==IGN_MODE_WASTEDCOP)&&(configPage2.nCylinders>=6)){endCoil6Charge();}#endif");
  const size_t posSched = init.find("initialiseSchedulers();");
  M52_REQUIRE(posMap != std::string::npos && posEnd != std::string::npos && posSched != std::string::npos);
  M52_REQUIRE(posMap < posEnd && posEnd < posSched);
}

// --- W8-T4 / W8-I2: blank EEPROM -> BMW PnP map; a stored pinMapping is still honoured ----------------
static void testW8BlankEepromPinMap() {
  const std::string init = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/init.cpp");
  M52_REQUIRE(countOccurrences(init,
    "if((configPage2.pinMapping==255)||(configPage2.pinMapping==0)){"
    "resetConfigPages();"
    "#ifdefined(M52_ADV_FORK)setPinMapping(31);#elsesetPinMapping(3);#endif"
    "}else{setPinMapping(configPage2.pinMapping);}") == 1U);
  M52_REQUIRE(countOccurrences(init, "setPinMapping(31);") == 1U);
  M52_REQUIRE(countOccurrences(init, "setPinMapping(3);") == 1U);
  M52_REQUIRE(countOccurrences(init, "setPinMapping(") == 4U);         // the 3 calls above + the definition
  M52_REQUIRE(countOccurrences(init, "voidsetPinMapping(byteboardID){") == 1U);
}

// --- W8-T5 / W8-I3: stack high-water mark ------------------------------------------------------------
// Host mirror of m52PaintFreeRam() / freeRam() (M52) over a byte array standing in for the ATmega2560 SRAM.
struct W8Ram {
  uint8_t mem[0x2200];
  uint16_t heapEnd;    // __brkval, or &__heap_start while the heap is unused
  uint16_t sp;         // stack pointer (bytes at index >= sp are live stack)
};
static void w8Paint(W8Ram &r) {
  uint16_t p = r.heapEnd;
  const uint16_t end = (uint16_t)(r.sp - 64U);
  while (p < end) { r.mem[p++] = 0xA5U; }
}
static uint16_t w8FreeRam(const W8Ram &r) {
  uint16_t p = r.heapEnd;
  uint16_t n = 0U;
  while ((p < r.sp) && (r.mem[p] == 0xA5U)) { p++; n++; }
  return n;
}
static uint32_t w8Checksum(const W8Ram &r) {
  uint32_t h = 2166136261UL;
  for (size_t i = 0; i < sizeof(r.mem); i++) { h = (h ^ r.mem[i]) * 16777619UL; }
  return h;
}

static void testW8StackHighWaterModel() {
  const uint16_t HEAP = 0x1F44U;       // __heap_start of the production ELF (static SRAM 7,492 B)
  const uint16_t SP0 = 0x21F8U;        // stack pointer inside setup()
  static W8Ram r;
  uint32_t rng = 0xC0FFEE08UL;

  for (int boot = 0; boot < 3; boot++) {
    // boot 0: SRAM full of 0x00, boot 1: 0xFF, boot 2: warm reset (keeps the previous run's stack garbage + old paint)
    if (boot == 0) { std::memset(r.mem, 0x00, sizeof(r.mem)); }
    if (boot == 1) { std::memset(r.mem, 0xFF, sizeof(r.mem)); }
    r.heapEnd = HEAP;
    r.sp = SP0;
    if (boot != 2) { M52_REQUIRE(w8FreeRam(r) == 0U); }       // never painted -> reports 0 (fail-safe: Burn stays locked)
    for (uint16_t i = SP0; i < 0x2200U; i++) { r.mem[i] = (uint8_t)(0x11U + i); }     // live frames of main()/setup()
    const uint8_t staticProbe = r.mem[HEAP - 1U];
    w8Paint(r);
    M52_REQUIRE(r.mem[HEAP - 1U] == staticProbe);             // .data / .bss untouched
    for (uint16_t i = SP0; i < 0x2200U; i++) { M52_REQUIRE(r.mem[i] == (uint8_t)(0x11U + i)); }   // live stack untouched
    M52_REQUIRE(r.mem[HEAP] == 0xA5U && r.mem[SP0 - 65U] == 0xA5U);
    M52_REQUIRE(r.mem[SP0 - 64U] != 0xA5U);                  // 64 B guard below the painter's SP stays unpainted
    uint16_t last = w8FreeRam(r);
    M52_REQUIRE(last == (uint16_t)(SP0 - 64U - HEAP));        // 628 B: fresh high-water mark on every boot
    M52_REQUIRE(last <= (uint16_t)(SP0 - HEAP));              // <= upstream instantaneous value

    uint16_t minSp = SP0;                                     // deepest stack pointer since boot
    uint16_t minWritten = SP0;                                // lowest address the stack actually wrote
    for (int step = 0; step < 5000; step++) {
      rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
      // An excursion `depth` bytes deep; most are shallow, a few are deep, one in 4 leaves an unwritten hole
      // (a local buffer that is allocated but only partly written).
      uint16_t depth = (uint16_t)((rng >> 8) % 96U);
      if (((rng >> 20) & 0x3FU) == 0U) { depth = (uint16_t)((rng >> 8) % 660U); }
      const bool hole = (((rng >> 28) & 0x3U) == 0U) && (depth > 40U);
      const uint16_t low = (uint16_t)(SP0 - depth);
      for (uint16_t a = low; a < SP0; a++) {
        if (hole && (a >= (uint16_t)(low + 8U)) && (a < (uint16_t)(low + 32U))) { continue; }
        uint8_t b = (uint8_t)(rng >> ((a & 3U) * 8U));
        if (b == 0xA5U) { b = 0x5AU; }                        // (a stack byte equal to the paint is the documented blind spot)
        r.mem[a] = b;
      }
      if (low < minSp) { minSp = low; }
      if (low < minWritten) { minWritten = low; }
      // freeRam() is called from some depth between "now" and the deepest point of this excursion.
      r.sp = (uint16_t)(SP0 - ((rng >> 4) % (uint32_t)(depth + 1U)));
      const uint32_t before = w8Checksum(r);
      const uint16_t fr = w8FreeRam(r);
      M52_REQUIRE(w8Checksum(r) == before);                   // W8-I3: read only
      M52_REQUIRE(fr <= last);                                // W8-I3: monotonic non-increasing
      M52_REQUIRE(fr <= (uint16_t)(r.sp - HEAP));             // W8-I3: <= upstream instantaneous value at this point
      M52_REQUIRE(fr <= (uint16_t)(minSp - HEAP));            // never above the true minimum free RAM
      M52_REQUIRE(fr == (uint16_t)(((minWritten < (uint16_t)(SP0 - 64U)) ? minWritten : (uint16_t)(SP0 - 64U)) - HEAP));
      last = fr;
    }
    M52_REQUIRE(last >= 32U && last < 150U);                  // the deep excursions really happened
    // The heap growing (not used by this firmware) only lowers the report.
    r.sp = SP0;
    r.heapEnd = (uint16_t)(HEAP + 16U);
    M52_REQUIRE(w8FreeRam(r) == (uint16_t)(last - 16U));
    r.heapEnd = HEAP;
  }
  // Stack overflow down to the heap: reports 0 and never scans past the stack pointer.
  r.heapEnd = HEAP;
  r.sp = SP0;
  w8Paint(r);
  for (uint16_t a = HEAP; a < SP0; a++) { r.mem[a] = 0x77U; }
  M52_REQUIRE(w8FreeRam(r) == 0U);
  std::memset(r.mem, 0xA5, sizeof(r.mem));                    // pathological: everything looks painted
  r.sp = (uint16_t)(HEAP + 10U);
  M52_REQUIRE(w8FreeRam(r) == 10U);                           // bounded by SP
  r.sp = HEAP;
  M52_REQUIRE(w8FreeRam(r) == 0U);
  r.sp = (uint16_t)(HEAP + 30U);                              // less than the 64 B guard free: nothing is painted
  std::memset(r.mem, 0x00, sizeof(r.mem));
  w8Paint(r);
  M52_REQUIRE(w8FreeRam(r) == 0U);
  for (size_t i = 0; i < sizeof(r.mem); i++) { M52_REQUIRE(r.mem[i] == 0x00U); }
}

static size_t w8CountInFirmwareDir(const std::string &needle, size_t *filesWithHit) {
  const std::string dir = w8RepoRoot() + "speeduino-m52-adv/speeduino";
  DIR *d = opendir(dir.c_str());
  M52_REQUIRE(d != NULL);                                     // fail closed
  size_t total = 0;
  size_t files = 0;
  size_t scanned = 0;
  for (struct dirent *e = readdir(d); e != NULL; e = readdir(d)) {
    const std::string name(e->d_name);
    const size_t dot = name.rfind('.');
    if (dot == std::string::npos) { continue; }
    const std::string ext = name.substr(dot);
    if ((ext != ".cpp") && (ext != ".h") && (ext != ".ino") && (ext != ".hpp") && (ext != ".c")) { continue; }
    // PlatformIO drops a temporary "<sketch>.ino.cpp" copy of speeduino.ino here while a build is running (Gate 1 / 4
    // in parallel with Gate 3); it is not a source file and disappears when the build ends.
    if ((name.size() > 8U) && (name.compare(name.size() - 8U, 8U, ".ino.cpp") == 0)) { continue; }
    std::string raw;
    M52_REQUIRE(readTextFile(dir + "/" + name, raw));
    scanned++;
    const size_t n = countOccurrences(stripCommentsAndWhitespace(raw), needle);
    total += n;
    if (n > 0U) { files++; }
  }
  closedir(d);
  M52_REQUIRE(scanned > 50U);                                 // the real firmware tree, not an empty directory
  if (filesWithHit != NULL) { *filesWithHit = files; }
  return total;
}

static void testW8StackPaintSourceGuards() {
  const std::string ino = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/speeduino.ino");
  const std::string brd = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/board_avr2560.cpp");
  const std::string hdr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/board_avr2560.h");

  // The paint is the very first statement of setup(): before initialiseAll() and before anything else can use the stack.
  M52_REQUIRE(countOccurrences(ino,
    "voidsetup(void){"
    "#ifdefined(M52_ADV_FORK)&&defined(CORE_AVR)m52PaintFreeRam();#endif"
    "#ifdefined(M52_ADV_FORK)m52AdvInit();#endif"
    "currentStatus.initialisationComplete=false;initialiseAll();") == 1U);
  M52_REQUIRE(countOccurrences(ino, "voidsetup(void)") == 1U);
  // Exactly one call in the whole firmware (a second paint would reset the high-water mark): definition + prototype + call.
  size_t files = 0;
  M52_REQUIRE(w8CountInFirmwareDir("m52PaintFreeRam(", &files) == 3U && files == 3U);
  M52_REQUIRE(countOccurrences(ino, "m52PaintFreeRam(") == 1U);
  M52_REQUIRE(countOccurrences(brd, "m52PaintFreeRam(") == 1U);
  M52_REQUIRE(countOccurrences(hdr, "m52PaintFreeRam(") == 1U);
  M52_REQUIRE(countOccurrences(hdr,
    "voidinitBoard(void);uint16_tfreeRam(void);#ifdefined(M52_ADV_FORK)voidm52PaintFreeRam(void);#endifvoiddoSystemReset(void);") == 1U);

  // Painter + M52 freeRam() + untouched upstream freeRam() in the #else, exactly as mirrored by the model above.
  const std::string m52Block =
    "#ifdefined(M52_ADV_FORK)"
    "#defineM52_STACK_PAINT0xA5U#defineM52_PAINT_GUARD64U"
    "voidm52PaintFreeRam(void){externint__heap_start,*__brkval;uint8_tsreg=SREG;cli();"
    "uint8_t*p=(uint8_t*)((__brkval==0)?(uintptr_t)&__heap_start:(uintptr_t)__brkval);"
    "uint8_t*end=(uint8_t*)(uintptr_t)(SP-M52_PAINT_GUARD);"
    "while(p<end){*p++=M52_STACK_PAINT;}SREG=sreg;}";
  const std::string m52FreeRam =
    "uint16_tfreeRam(void){externint__heap_start,*__brkval;"
    "constuint8_t*p=(constuint8_t*)((__brkval==0)?(uintptr_t)&__heap_start:(uintptr_t)__brkval);"
    "constuint8_t*top=(constuint8_t*)(uintptr_t)SP;uint16_tn=0U;"
    "while((p<top)&&(*p==M52_STACK_PAINT)){p++;n++;}returnn;}";
  const std::string upstreamFreeRam =
    "uint16_tfreeRam(void){externint__heap_start,*__brkval;intcurrentVal;uint16_tv;"
    "if(__brkval==0){currentVal=(int)&__heap_start;}else{currentVal=(int)__brkval;}return(uint16_t)&v-currentVal;}";
  M52_REQUIRE(countOccurrences(brd, m52Block + m52FreeRam + "#else" + upstreamFreeRam + "#endifvoiddoSystemReset(void)") == 1U);
  M52_REQUIRE(countOccurrences(brd, "uint16_tfreeRam(void)") == 2U);
  // W8-T5: the M52 freeRam() is read-only - every pointer is const, the only '=' are the three initialisers and the
  // "==" of the scan loop (no assignment through a pointer, no array store), and it never masks interrupts.
  M52_REQUIRE(countOccurrences(m52FreeRam, "constuint8_t*") == 4U && countOccurrences(m52FreeRam, "uint8_t*") == 4U);
  const size_t scanPos = m52FreeRam.find("while(");
  M52_REQUIRE(scanPos != std::string::npos);
  const std::string scanLoop = m52FreeRam.substr(scanPos);
  M52_REQUIRE(scanLoop == "while((p<top)&&(*p==M52_STACK_PAINT)){p++;n++;}returnn;}");
  M52_REQUIRE(countOccurrences(scanLoop, "=") == 2U && countOccurrences(scanLoop, "==") == 1U);
  M52_REQUIRE(countOccurrences(m52FreeRam, "=") == 7U);                 // __brkval==0 (2), p=, top=, n=, *p== (2)
  M52_REQUIRE(m52FreeRam.find("]=") == std::string::npos && m52FreeRam.find("cli()") == std::string::npos);
  M52_REQUIRE(m52FreeRam.find("SREG") == std::string::npos);
  // freeRam() keeps feeding the same LiveData bytes (Co-Pilot Burn lock reads this channel).
  const std::string logger = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/logger.cpp");
  M52_REQUIRE(countOccurrences(logger, "currentStatus.freeRAM=freeRam();") == 5U);
}

static void runW08HwInitSuite() {
  testW8BuildFlagsAndSerial3();
  std::cout << "[PASS] w08 W8-T1: [env:m52_pazi88_mega2560] -O2 (only), -Os unflagged, INJ 6 / IGN 3, M52_ADV_FORK, "
               "M52_DISABLE_SERIAL3; both Serial3 strip guards intact.\n";
  testW8BmwPnpPinMap();
  std::cout << "[PASS] w08 W8-T2: BMW PnP (Pazi88) AVR pin map unchanged (inj 8,9,10,11,12,50; coils 40,38,52,48,36,34).\n";
  testW8CoilIdlePreload();
  std::cout << "[PASS] w08 W8-T3 (H1): coil idle level written before pinMode(OUTPUT) for the 6 coils, polarity == "
               "coilNStopCharging (source guard + pin model; real edges only on the bench, W8-T9).\n";
  testW8BlankEepromPinMap();
  std::cout << "[PASS] w08 W8-T4 (H2): blank EEPROM -> setPinMapping(31) under M52_ADV_FORK, upstream (3) in #else, stored map honoured.\n";
  testW8StackHighWaterModel();
  testW8StackPaintSourceGuards();
  std::cout << "[PASS] w08 W8-T5 (H3): m52PaintFreeRam() first statement of setup(), called once; freeRam() read-only "
               "high-water mark, monotonic, <= instantaneous (host mirror, 15000 excursions); upstream freeRam() in #else.\n";
}

// =====================================================================================================
// w09_logger_abi_eeprom (docs/specs/w09_logger_abi_eeprom.md)
//   G1: one freeRam() scan per LiveData packet, bytes 28/29 always from the same sample (no torn pair)
//   G2: 'r'/0x30 never writes past the live-data block / serialPayload (host-supplied offset + length)
//   G3: TunerStudio snippet template == real .ini
// logger.cpp / comms.cpp do not compile on the host: exact-text guards on the real sources + host models.
// =====================================================================================================

// --- W9-T1 / W9-T2 (G1): bytes 28/29 of the live-data block ------------------------------------------
static uint16_t w9FreeRamScript[4];
static size_t w9FreeRamLen = 0;
static size_t w9FreeRamPos = 0;
static uint32_t w9FreeRamCalls = 0;
static uint16_t w9FreeRamStub() {                   // freeRam(): a (non-increasing) high-water mark
  w9FreeRamCalls++;
  const uint16_t v = w9FreeRamScript[w9FreeRamPos];
  if ((w9FreeRamPos + 1U) < w9FreeRamLen) { w9FreeRamPos++; }
  return v;
}
static void w9FreeRamLoad(uint16_t a, uint16_t b, uint16_t c) {
  w9FreeRamScript[0] = a; w9FreeRamScript[1] = b; w9FreeRamScript[2] = c;
  w9FreeRamLen = 3; w9FreeRamPos = 0; w9FreeRamCalls = 0;
}
// Mirror of getTSLogEntry() for the two freeRAM bytes (m52Fork = true: Wave 9, false: upstream / HEAD 61ef135).
static uint8_t w9LogEntry(uint16_t &statusFreeRam, uint16_t byteNum, bool m52Fork) {
  uint8_t v;
  switch (byteNum) {
    case 28:
      statusFreeRam = w9FreeRamStub();
      v = (uint8_t)(statusFreeRam & 0xFFU);
      break;
    case 29:
      if (!m52Fork) { statusFreeRam = w9FreeRamStub(); }
      v = (uint8_t)(statusFreeRam >> 8U);
      break;
    default:
      v = (byteNum < 134U) ? (uint8_t)((byteNum * 7U) | 1U) : 0U;
      break;
  }
  return v;
}

static void testW9FreeRamPairModel() {
  // Spec example: the mark drops 256 -> 255 between the two bytes. HEAD sent low(256) + high(255) = 0 B
  // (Co-Pilot would refuse Burn); Wave 9 sends the value sampled for byte 28.
  uint16_t st = 0;
  w9FreeRamLoad(256, 255, 255);
  uint16_t pairHead = (uint16_t)w9LogEntry(st, 28, false);
  pairHead = (uint16_t)(pairHead | ((uint16_t)w9LogEntry(st, 29, false) << 8U));
  M52_REQUIRE(pairHead == 0U && w9FreeRamCalls == 2U);
  st = 0;
  w9FreeRamLoad(256, 255, 255);
  uint16_t pairW9 = (uint16_t)w9LogEntry(st, 28, true);
  pairW9 = (uint16_t)(pairW9 | ((uint16_t)w9LogEntry(st, 29, true) << 8U));
  M52_REQUIRE(pairW9 == 256U && w9FreeRamCalls == 1U);

  // Every (first, second) sample with second <= first up to 700 B: the Wave 9 pair is always the first sample.
  uint32_t headTorn = 0;
  uint32_t headZero = 0;
  for (uint16_t v1 = 0; v1 <= 700U; v1++) {
    for (uint16_t v2 = 0; v2 <= v1; v2++) {
      st = 0;
      w9FreeRamLoad(v1, v2, v2);
      uint16_t pair = (uint16_t)w9LogEntry(st, 28, true);
      pair = (uint16_t)(pair | ((uint16_t)w9LogEntry(st, 29, true) << 8U));
      M52_REQUIRE(pair == v1 && w9FreeRamCalls == 1U);            // W9-T2: == sample, never 0 / never above it
      st = 0;
      w9FreeRamLoad(v1, v2, v2);
      uint16_t head = (uint16_t)w9LogEntry(st, 28, false);
      head = (uint16_t)(head | ((uint16_t)w9LogEntry(st, 29, false) << 8U));
      if ((head != v1) && (head != v2)) { headTorn++; }
      if ((head == 0U) && (v2 != 0U)) { headZero++; }
    }
  }
  M52_REQUIRE(headTorn > 50000U && headZero == 510U);             // the defect was real: 256 / 512 -> any 1..255 reads 0 B

  // W9-I2: a whole packet (offset 0, 134 bytes) scans exactly once (HEAD: twice).
  for (int fork = 0; fork <= 1; fork++) {
    st = 0;
    w9FreeRamLoad(300, 299, 298);
    uint8_t pkt[134];
    for (uint16_t x = 0; x < 134U; x++) { pkt[x] = w9LogEntry(st, x, fork == 1); }
    M52_REQUIRE(w9FreeRamCalls == ((fork == 1) ? 1U : 2U));
    if (fork == 1) { M52_REQUIRE(((uint16_t)pkt[28] | ((uint16_t)pkt[29] << 8U)) == 300U); }
  }
  // Legacy 'A' path sliced between loops (TX buffer full after byte 28): byte 29 still belongs to the same sample.
  st = 0;
  w9FreeRamLoad(513, 400, 100);
  const uint8_t lo = w9LogEntry(st, 28, true);
  (void)w9LogEntry(st, 5, true);                                  // unrelated channels in between
  const uint8_t hi = w9LogEntry(st, 29, true);
  M52_REQUIRE((((uint16_t)hi << 8U) | lo) == 513U && w9FreeRamCalls == 1U);
  // A request that starts at byte 29 gets the high byte of the last sample (0 before the first one): no scan.
  st = 0;
  w9FreeRamLoad(600, 600, 600);
  M52_REQUIRE(w9LogEntry(st, 29, true) == 0U && w9FreeRamCalls == 0U);
  (void)w9LogEntry(st, 28, true);
  M52_REQUIRE(w9LogEntry(st, 29, true) == 2U && w9FreeRamCalls == 1U);
}

static void testW9LoggerSourceGuards() {
  const std::string logger = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/logger.cpp");
  // W9-T1: case 28 samples once; case 29 under M52_ADV_FORK only reads the stored value; upstream in the #else.
  M52_REQUIRE(countOccurrences(logger,
    "case28:currentStatus.freeRAM=freeRam();statusValue=lowByte(currentStatus.freeRAM);break;"
    "case29:#ifdefined(M52_ADV_FORK)statusValue=highByte(currentStatus.freeRAM);"
    "#elsecurrentStatus.freeRAM=freeRam();statusValue=highByte(currentStatus.freeRAM);#endifbreak;"
    "case30:") == 1U);
  const std::string tsBody = sliceBetween(logger, "bytegetTSLogEntry(uint16_tbyteNum)", "int16_tgetReadableLogEntry(");
  M52_REQUIRE(countOccurrences(tsBody, "freeRam()") == 2U);       // case 28 + the upstream #else of case 29
  M52_REQUIRE(countOccurrences(tsBody, "case28:") == 1U && countOccurrences(tsBody, "case29:") == 1U);
  const std::string m52Case29 = sliceBetween(tsBody, "case29:#ifdefined(M52_ADV_FORK)", "#else");
  M52_REQUIRE(m52Case29.find("freeRam(") == std::string::npos);
  M52_REQUIRE(m52Case29 == "case29:#ifdefined(M52_ADV_FORK)statusValue=highByte(currentStatus.freeRAM);");
  // W9-I1: the four M52 channels and the block size are untouched.
  M52_REQUIRE(countOccurrences(tsBody,
    "case129:statusValue=currentStatus.knockRetard;break;"
    "#ifdefined(M52_ADV_FORK)"
    "case130:statusValue=m52State.itbLoad;break;"
    "case131:statusValue=(byte)((int16_t)m52State.chargeTempC+CALIBRATION_TEMPERATURE_OFFSET);break;"
    "case132:statusValue=(byte)m52State.xtauLastCorrPct;break;"
    "case133:statusValue=m52State.statusFlags;break;"
    "#endifdefault:statusValue=0;}") == 1U);
  const std::string loggerH = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/logger.h");
  M52_REQUIRE(countOccurrences(loggerH,
    "#ifndefUNIT_TEST#ifdefined(M52_ADV_FORK)#defineLOG_ENTRY_SIZE134#else#defineLOG_ENTRY_SIZE130#endif"
    "#else#defineLOG_ENTRY_SIZE1#endif") == 1U);
  const std::string glob = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/globals.h");
  M52_REQUIRE(countOccurrences(glob, "#defineCALIBRATION_TEMPERATURE_OFFSET40") == 1U);
}

// --- W9-T3 (G2): 'r' / 0x30 bounds ---------------------------------------------------------------------
static const size_t W9_PAYLOAD_SIZE = 264U;          // AVR SERIAL_BUFFER_SIZE (256 + 7 + 1)
static const uint16_t W9_LOG_ENTRY_SIZE = 134U;
struct W9Comms {
  uint8_t mem[264U + 65536U + 16U];   // serialPayload[264] followed by what lives after it (.bss / heap / stack)
  uint32_t txLen;                     // bytes handed to the sender
  uint8_t txFirst;                    // first byte sent (return code)
  bool liveGenerated;                 // generateLiveValues() ran (secl reset on first request, VSS flag clear)
};
static uint8_t w9Channel(uint16_t byteNum) { return (byteNum < W9_LOG_ENTRY_SIZE) ? (uint8_t)((byteNum * 5U) | 0x80U) : 0U; }
static void w9GenerateLiveValues(W9Comms &c, uint16_t offset, uint16_t packetLength) {
  c.liveGenerated = true;
  c.mem[0] = 0x00U;                                                   // SERIAL_RC_OK
  for (uint16_t x = 0; x < packetLength; x++) { c.mem[(size_t)x + 1U] = w9Channel((uint16_t)(offset + x)); }
}
static void w9HandleOutputChannels(W9Comms &c, uint16_t offset, uint16_t length, bool m52Fork) {
  if (m52Fork && (((uint32_t)offset + (uint32_t)length) > (uint32_t)W9_LOG_ENTRY_SIZE)) {
    c.txLen = 1U;                                                     // sendReturnCodeMsg(): never touches serialPayload
    c.txFirst = 0x84U;                                                // SERIAL_RC_RANGE_ERR
  } else {
    w9GenerateLiveValues(c, offset, length);
    c.txLen = (uint32_t)length + 1U;
    c.txFirst = c.mem[0];
  }
}
static void w9CommsReset(W9Comms &c) {
  for (size_t i = 0; i < W9_PAYLOAD_SIZE; i++) { c.mem[i] = (uint8_t)(0x30U + (i & 0x0FU)); }   // the request still in the buffer
  std::memset(c.mem + W9_PAYLOAD_SIZE, 0xC5, sizeof(c.mem) - W9_PAYLOAD_SIZE);                  // canary
  c.txLen = 0U; c.txFirst = 0xEEU; c.liveGenerated = false;
}
static bool w9CanaryIntact(const W9Comms &c) {
  for (size_t i = W9_PAYLOAD_SIZE; i < sizeof(c.mem); i++) { if (c.mem[i] != 0xC5U) { return false; } }
  return true;
}
static void w9CheckRequest(W9Comms &c, uint16_t offset, uint16_t length) {
  const bool expectAccept = (((uint32_t)offset + (uint32_t)length) <= 134UL);
  w9CommsReset(c);
  w9HandleOutputChannels(c, offset, length, true);
  M52_REQUIRE(w9CanaryIntact(c));                                     // W9-I3, every case
  if (expectAccept) {
    M52_REQUIRE(c.liveGenerated && c.txFirst == 0x00U && c.txLen == ((uint32_t)length + 1U) && c.txLen <= 135U);
    for (uint16_t x = 0; x < length; x++) { M52_REQUIRE(c.mem[(size_t)x + 1U] == w9Channel((uint16_t)(offset + x))); }
    for (size_t i = (size_t)length + 1U; i < W9_PAYLOAD_SIZE; i++) { M52_REQUIRE(c.mem[i] == (uint8_t)(0x30U + (i & 0x0FU))); }
  } else {
    M52_REQUIRE(!c.liveGenerated && c.txFirst == 0x84U && c.txLen == 1U);
    for (size_t i = 0; i < W9_PAYLOAD_SIZE; i++) { M52_REQUIRE(c.mem[i] == (uint8_t)(0x30U + (i & 0x0FU))); }   // no side effect
  }
}

static void testW9OutputChannelBoundsModel() {
  static W9Comms c;
  // Spec list (offset, length) -> accepted only when offset + length <= 134.
  const uint16_t cases[13][3] = {
    { 0, 0, 1 }, { 0, 134, 1 }, { 133, 1, 1 }, { 134, 0, 1 }, { 0, 135, 0 }, { 1, 134, 0 }, { 0, 263, 0 }, { 0, 264, 0 },
    { 0, 65535, 0 }, { 65535, 1, 0 }, { 65535, 65535, 0 }, { 1, 65535, 0 }, { 65535, 0, 0 } };
  for (int i = 0; i < 13; i++) {
    M52_REQUIRE((((uint32_t)cases[i][0] + (uint32_t)cases[i][1]) <= 134UL) == (cases[i][2] == 1U));
    w9CheckRequest(c, cases[i][0], cases[i][1]);
  }
  // Exhaustive around the block, plus every 16-bit boundary crossed with itself.
  uint32_t accepted = 0;
  uint32_t rejected = 0;
  for (uint16_t o = 0; o <= 137U; o++) {
    for (uint16_t l = 0; l <= 137U; l++) {
      w9CheckRequest(c, o, l);
      if (((uint32_t)o + l) <= 134UL) { accepted++; } else { rejected++; }
    }
  }
  const uint16_t edges[16] = { 0, 1, 133, 134, 135, 255, 256, 263, 264, 265, 600, 32767, 32768, 65402, 65534, 65535 };
  for (int i = 0; i < 16; i++) { for (int j = 0; j < 16; j++) { w9CheckRequest(c, edges[i], edges[j]); } }
  M52_REQUIRE(accepted == (135UL * 136UL) / 2UL && rejected == (138UL * 138UL) - accepted);

  // HEAD 61ef135 (no check): 263 bytes still fit, 264 writes the first byte after serialPayload, 600 / 65535 run far past it.
  w9CommsReset(c);
  w9HandleOutputChannels(c, 0, 263, false);
  M52_REQUIRE(w9CanaryIntact(c));
  w9CommsReset(c);
  w9HandleOutputChannels(c, 0, 264, false);
  M52_REQUIRE(!w9CanaryIntact(c) && c.mem[264] == 0x00U);
  w9CommsReset(c);
  w9HandleOutputChannels(c, 0, 65535, false);
  M52_REQUIRE(!w9CanaryIntact(c) && c.mem[65535] == 0x00U && c.mem[65536] == 0xC5U);
  // Why the (uint32_t) casts are pinned below: with the AVR's 16-bit int, an uncast offset + length wraps, and
  // (1, 65535) would pass a "> 134" test and write 65535 bytes.
  M52_REQUIRE((uint16_t)((uint16_t)1U + (uint16_t)65535U) <= 134U);
  M52_REQUIRE(((uint32_t)1U + (uint32_t)65535U) > 134UL);
}

static void testW9CommsSourceGuards() {
  const std::string comms = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/comms.cpp");
  M52_REQUIRE(countOccurrences(comms,
    "case'r':{uint8_tcmd=serialPayload[2];uint16_toffset=word(serialPayload[4],serialPayload[3]);"
    "uint16_tlength=word(serialPayload[6],serialPayload[5]);"
    "#ifdefCOMMS_SDuint16_tSD_arg1=word(serialPayload[3],serialPayload[4]);uint16_tSD_arg2=word(serialPayload[5],serialPayload[6]);#endif"
    "if(cmd==SEND_OUTPUT_CHANNELS){"
    "#ifdefined(M52_ADV_FORK)"
    "if(((uint32_t)offset+(uint32_t)length)>(uint32_t)LOG_ENTRY_SIZE){sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);}else"
    "#endif"
    "{generateLiveValues(offset,length);sendSerialPayloadNonBlocking(length+1U);}}"
    "elseif(cmd==0x0fU)") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "staticuint8_tserialPayload[SERIAL_BUFFER_SIZE];"
    "#ifdefined(M52_ADV_FORK)static_assert((LOG_ENTRY_SIZE+1U)<=SERIAL_BUFFER_SIZE,\"live-datablockmustfitserialPayload\");#endif") == 1U);
  // The only other producer of the live block is 'A' with the fixed (0, LOG_ENTRY_SIZE).
  M52_REQUIRE(countOccurrences(comms, "generateLiveValues(") == 3U);
  M52_REQUIRE(countOccurrences(comms, "case'A':generateLiveValues(0,LOG_ENTRY_SIZE);break;") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "staticvoidgenerateLiveValues(uint16_toffset,uint16_tpacketLength){"
    "if(firstCommsRequest){firstCommsRequest=false;currentStatus.secl=0;}"
    "currentStatus.status2^=(-currentStatus.hasSync^currentStatus.status2)&(1U<<BIT_STATUS2_SYNC);"
    "serialPayload[0]=SERIAL_RC_OK;"
    "for(uint16_tx=0;x<packetLength;x++){serialPayload[x+1U]=getTSLogEntry(offset+x);}"
    "BIT_CLEAR(currentStatus.status3,BIT_STATUS3_VSS_REFRESH);}") == 1U);
  // The rejection path answers with the 1-byte return code and does not use serialPayload at all.
  M52_REQUIRE(countOccurrences(comms,
    "staticvoidsendReturnCodeMsg(bytereturnCode){serialWrite((uint16_t)sizeof(returnCode));"
    "writeByteReliableBlocking(returnCode);(void)serialWrite(CRC32_serial.crc32(&returnCode,sizeof(returnCode)));}") == 1U);
  M52_REQUIRE(countOccurrences(comms, "staticconstexprbyteSERIAL_RC_OK=0x00U;") == 1U);
  M52_REQUIRE(countOccurrences(comms, "staticconstexprbyteSERIAL_RC_RANGE_ERR=0x84U;") == 1U);
  M52_REQUIRE(countOccurrences(comms, "staticconstexpruint8_tSEND_OUTPUT_CHANNELS=48U;") == 1U);
  // Buffer size the model assumes (and the only place comms.cpp enlarges it is the SD build).
  const std::string hdr = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/board_avr2560.h");
  M52_REQUIRE(countOccurrences(hdr, "#defineSERIAL_BUFFER_SIZE(256+7+1)") == 1U);
  M52_REQUIRE(countOccurrences(comms, "#ifdefCOMMS_SD#undefSERIAL_BUFFER_SIZE#defineSERIAL_BUFFER_SIZE(2048+3)") == 1U);
  M52_REQUIRE(countOccurrences(comms, "SERIAL_BUFFER_SIZE(") == 1U);
}

// --- W9-T4: .ini parity, snippet subset, commented template == real lines -------------------------------
static std::string w9Norm(const std::string &line) {                  // collapse whitespace runs, trim
  std::istringstream ss(line);
  std::string tok;
  std::string out;
  while (ss >> tok) { if (!out.empty()) { out += ' '; } out += tok; }
  return out;
}
static std::string w9BeforeComment(const std::string &line) {
  const size_t p = line.find(';');
  return (p == std::string::npos) ? line : line.substr(0, p);
}
static std::vector<std::string> w9Lines(const std::string &text) {
  std::vector<std::string> out;
  std::istringstream ss(text);
  std::string line;
  while (std::getline(ss, line)) {
    if (!line.empty() && (line[line.size() - 1U] == '\r')) { line.erase(line.size() - 1U); }
    out.push_back(line);
  }
  return out;
}

static void testW9IniParityAndSnippet() {
  const std::string root = w8RepoRoot();
  std::string dist;
  std::string ref;
  std::string snippet;
  M52_REQUIRE(readTextFile(root + "dist/speeduino_m52_adv.ini", dist));
  M52_REQUIRE(readTextFile(root + "speeduino-m52-adv/reference/speeduino_m52_adv.ini", ref));
  M52_REQUIRE(readTextFile(root + "tunerstudio/m52_advanced_ini_snippet.ini", snippet));
  M52_REQUIRE(dist.size() > 100000U && dist == ref);                  // cmp dist reference: byte-identical

  std::multiset<std::string> iniLines;                                // whole lines, whitespace-normalised
  std::multiset<std::string> iniCode;                                 // the same with any trailing ';' comment removed
  const std::vector<std::string> distLines = w9Lines(dist);
  for (size_t i = 0; i < distLines.size(); i++) {
    iniLines.insert(w9Norm(distLines[i]));
    const std::string code = w9Norm(w9BeforeComment(distLines[i]));
    if (!code.empty()) { iniCode.insert(code); }
  }

  // Every non-comment line of the snippet exists verbatim (whitespace-normalised) in the shipped .ini, at least as
  // many times as the snippet uses it (generic lines such as "xAxis = 0, 8000, 9" repeat in several curves).
  const std::vector<std::string> snipLines = w9Lines(snippet);
  std::multiset<std::string> snipSeen;
  size_t snipCode = 0;
  for (size_t i = 0; i < snipLines.size(); i++) {
    const std::string n = w9Norm(snipLines[i]);
    if (n.empty() || (n[0] == ';')) { continue; }
    snipCode++;
    snipSeen.insert(n);
    if (iniLines.count(n) < snipSeen.count(n)) {
      std::fprintf(stderr, "[FAIL] snippet line %u: %u use(s) in the snippet, %u in dist .ini: %s\n", (unsigned)(i + 1U),
                   (unsigned)snipSeen.count(n), (unsigned)iniLines.count(n), n.c_str());
      M52_REQUIRE(iniLines.count(n) >= snipSeen.count(n));
    }
  }
  M52_REQUIRE(snipCode >= 120U);                                      // 132 today; not an emptied file

  // The live-data lines themselves (W9-I1), exactly once each.
  const char *live[6] = {
    "ochBlockSize = 134",
    "freeRAM = scalar, U16, 28, \"bytes\", 1.000, 0.000",
    "m52ItbLoad = scalar, U08, 130, \"%\", 1.000, 0.000",
    "m52ChargeTemp = scalar, U08, 131, \"\xC2\xB0""C\", 1.000, -40.000",
    "m52XTauCorrPct = scalar, S08, 132, \"%\", 1.000, 0.000",
    "m52StatusFlags = scalar, U08, 133, \"bits\", 1.000, 0.000" };
  for (int i = 0; i < 6; i++) { M52_REQUIRE(iniCode.count(live[i]) == 1U); }

  // G3: the commented [OutputChannels] / [Datalog] template now carries the real lines (offset / type / scale).
  bool inTemplate = false;
  size_t templateAssignments = 0;
  size_t templateLive = 0;
  size_t markers = 0;
  for (size_t i = 0; i < snipLines.size(); i++) {
    const std::string n = w9Norm(snipLines[i]);
    if (n == ";M52_ADV_OUTPUTS_TEMPLATE_START") { inTemplate = true; markers++; continue; }
    if (n == ";M52_ADV_OUTPUTS_TEMPLATE_END") { inTemplate = false; markers++; continue; }
    if (!inTemplate) { continue; }
    if (n.empty()) { continue; }
    M52_REQUIRE(n[0] == ';');                                         // the template stays a comment
    const std::string code = w9Norm(w9BeforeComment(n.substr(1)));
    if (code.empty() || (code[0] == '[') || (code.find('=') == std::string::npos)) { continue; }
    templateAssignments++;
    if (iniCode.count(code) != 1U) {
      std::fprintf(stderr, "[FAIL] snippet template line %u differs from dist .ini: %s\n", (unsigned)(i + 1U), code.c_str());
      M52_REQUIRE(iniCode.count(code) == 1U);
    }
    for (int k = 0; k < 6; k++) { if (code == live[k]) { templateLive++; } }
    M52_REQUIRE(code.find("N+") == std::string::npos);                // no placeholder offsets left
  }
  M52_REQUIRE(markers == 2U && !inTemplate);
  M52_REQUIRE(templateAssignments == 9U && templateLive == 5U);       // ochBlockSize + 4 channels, 4 datalog entries
}

// --- W9-T5: EEPROM cold boot (0x00, 0xFF, partial 0xFF, random patterns) --------------------------------
static uint32_t w9Rng(uint32_t &s) { s ^= s << 13; s ^= s >> 17; s ^= s << 5; return s; }

struct W9Inputs {
  uint8_t rawAdc, linTps, loadByte;
  uint16_t mapKpa, baroKpa, rpm, basePw, softBase, hardLim;
  int16_t iat, clt, fuelLoad;
  uint32_t inter;
  bool allOff, itbFuel;
};
static W9Inputs w9DrawInputs(uint32_t &rng) {
  W9Inputs in;
  uint32_t r = w9Rng(rng);
  in.rawAdc = (uint8_t)r;
  in.linTps = (uint8_t)(r >> 8);
  in.loadByte = (uint8_t)(r >> 16);
  in.allOff = (((r >> 24) & 7U) == 0U);
  in.itbFuel = (((r >> 27) & 1U) != 0U);
  r = w9Rng(rng);
  in.mapKpa = (uint16_t)(((r & 15U) == 0U) ? (r >> 8) : ((r >> 8) % 300U));
  r = w9Rng(rng);
  in.baroKpa = (uint16_t)(((r & 15U) == 0U) ? (r >> 8) : (((r & 15U) == 1U) ? ((r >> 8) % 60U) : (60U + ((r >> 8) % 51U))));
  r = w9Rng(rng);
  in.rpm = (uint16_t)(((r & 31U) == 0U) ? (r >> 8) : ((r >> 8) % 9000U));
  r = w9Rng(rng);
  in.iat = (int16_t)((int)((r >> 4) % 256U) - 40);                       // firmware range: (byte) - 40
  in.clt = (int16_t)((int)((r >> 16) % 256U) - 40);
  if ((r & 0xFU) == 0U) { in.clt = (int16_t)((((r >> 12) & 1U) != 0U) ? 32727 : -32768); }
  r = w9Rng(rng);
  in.fuelLoad = (int16_t)(r >> 8);
  const uint32_t sel = r & 7U;
  r = w9Rng(rng);
  in.basePw = (sel == 0U) ? 0U : ((sel == 1U) ? (uint16_t)r : (uint16_t)(500U + (r % 24500U)));
  in.inter = (sel == 0U) ? 0UL : ((sel == 1U) ? r : (uint32_t)in.basePw);
  r = w9Rng(rng);
  in.softBase = (uint16_t)((((r & 3U) == 0U) ? ((r >> 8) % 200U) : 66U) * 100U);
  in.hardLim = (uint16_t)((((r >> 2) & 3U) == 0U) ? (1000U + ((r >> 12) % 19000U)) : 6800U);
  return in;
}
static uint8_t w9SdOnlyLoad(uint16_t mapKpa, uint16_t baroKpa) {
  const uint32_t b = (baroKpa < 50U) ? 100UL : (uint32_t)baroKpa;
  const uint32_t l = ((uint32_t)mapKpa * 100UL) / b;
  return (l > 100UL) ? 100U : (uint8_t)l;
}

// Erased / NULL configuration: every module is an exact, state-free bypass.
static void w9CheckExactBypass(const struct m52_adv_config_t *cfg, uint32_t seed) {
  m52AdvInit();
  uint32_t rng = seed;
  uint32_t nowMs = w9Rng(rng);
  for (int i = 0; i < 3000; i++) {
    const W9Inputs in = w9DrawInputs(rng);
    nowMs += 1U + (w9Rng(rng) % 70U);
    const uint8_t lin = (in.linTps > 200U) ? 200U : in.linTps;
    M52_REQUIRE(m52TpsRawPlausible(cfg, in.rawAdc));
    M52_REQUIRE(m52ProcessTPS(cfg, in.rawAdc, in.linTps) == lin && m52State.nlTpsPct2 == lin);
    const uint8_t sd = w9SdOnlyLoad(in.mapKpa, in.baroKpa);
    M52_REQUIRE(m52CalcITBLoad(cfg, in.mapKpa, in.baroKpa, in.rpm, lin) == sd && m52State.itbLoad == sd);
    M52_REQUIRE(!m52UseItbForFuel(cfg) && !m52UseItbForIgnAndVvt(cfg) && !m52RevHystEnabled(cfg));
    M52_REQUIRE(m52CalcChargeTemp(cfg, in.iat, in.clt, in.rpm, in.loadByte) == in.iat && m52State.chargeTempC == in.iat);
    M52_REQUIRE(m52ApplyXTau(cfg, in.basePw, in.clt, in.rpm, nowMs) == in.basePw);
    const uint16_t base16 = (in.inter > 65000UL) ? 65000U : (uint16_t)in.inter;
    M52_REQUIRE(m52XTauFuelHook(cfg, in.inter, in.allOff, in.clt, in.rpm, nowMs) == base16);
    M52_REQUIRE(m52EgoStepAllowed(cfg, in.rpm, nowMs));
    M52_REQUIRE(!m52EgoHoldoff(cfg, nowMs) && !m52EgoHighLoadInhibit(cfg, in.loadByte));
    M52_REQUIRE(m52GetEffectiveSoftRevLim(cfg, in.softBase) == in.softBase);
    M52_REQUIRE(m52EvalHardRevCut(cfg, in.rpm, in.hardLim) == (in.rpm >= in.hardLim));
    M52_REQUIRE(m52State.statusFlags == 0U && m52State.tpsFaultCounter == 0U && m52State.revHardLatched == 0U);
    M52_REQUIRE(m52State.xtauPuddle_us == 0 && m52State.xtauRemNum == 0 && m52State.xtauLastCorrPct == 0);
    M52_REQUIRE(m52State.xtauLastMs == 0U && m52State.egoLastStepMs == 0U);
    // LiveData bytes 130..133 for an erased EEPROM: MAP load, IAT + 40 (no wrap), 0, 0.
    M52_REQUIRE(((int)m52State.chargeTempC + 40) >= 0 && ((int)m52State.chargeTempC + 40) <= 255);
  }
}

struct W9FuzzStats { uint32_t steps, xtauActive, anZone, tpsFault, egoWait, revLatch, hiLoad, ctBlend; };

// Any byte pattern: every output stays inside its documented clamp, no UB (UBSan is fatal in this binary).
static void w9FuzzClamps(const struct m52_adv_config_t &cfg, uint32_t seed, int steps, W9FuzzStats &st) {
  m52AdvInit();
  uint32_t rng = seed;
  uint32_t nowMs = w9Rng(rng);
  const uint8_t maxAdd = (cfg.xtauMaxAddPct > 0U) ? cfg.xtauMaxAddPct : 60U;
  const uint8_t maxCutRaw = (cfg.xtauMaxCutPct > 0U) ? cfg.xtauMaxCutPct : 30U;
  const uint8_t maxCut = (maxCutRaw < 95U) ? maxCutRaw : 95U;
  for (int i = 0; i < steps; i++) {
    const W9Inputs in = w9DrawInputs(rng);
    const uint32_t r = w9Rng(rng);
    nowMs += ((r & 0xFFU) == 0U) ? 100000UL : (((r & 0xF00U) == 0U) ? 0UL : (1UL + ((r >> 12) % 70UL)));

    const uint8_t tps = m52ProcessTPS(&cfg, in.rawAdc, in.linTps);
    M52_REQUIRE(tps <= 200U && m52State.nlTpsPct2 == tps && m52State.tpsFaultCounter <= 20U);
    (void)m52TpsRawPlausible(&cfg, in.rawAdc);

    const uint8_t load = m52CalcITBLoad(&cfg, in.mapKpa, in.baroKpa, in.rpm, tps);
    M52_REQUIRE(load <= 100U && m52State.itbLoad == load);
    const bool itbFuel = m52UseItbForFuel(&cfg);
    (void)m52UseItbForIgnAndVvt(&cfg);
    const uint8_t loadPct = m52ChargeTempLoadPct(itbFuel || in.itbFuel, in.fuelLoad, in.mapKpa, (uint8_t)in.baroKpa);
    M52_REQUIRE(loadPct <= 100U);

    const int16_t ct = m52CalcChargeTemp(&cfg, in.iat, in.clt, in.rpm, in.loadByte);
    M52_REQUIRE(ct == m52State.chargeTempC && ct >= -40 && ct <= 215);
    M52_REQUIRE((ct == in.iat) || (ct <= 150));                        // blend active -> [-40, 150]
    M52_REQUIRE(((int)ct + 40) >= 0 && ((int)ct + 40) <= 255);         // LiveData byte 131 never wraps
    if (ct != in.iat) { st.ctBlend++; }

    const uint16_t base16 = (in.inter > 65000UL) ? 65000U : (uint16_t)in.inter;
    const uint16_t pw = m52XTauFuelHook(&cfg, in.inter, in.allOff, in.clt, in.rpm, nowMs);
    if (base16 == 0U) {
      M52_REQUIRE(pw == 0U);                                           // DFCO / fuel cut: strictly 0
    } else if (in.allOff) {
      M52_REQUIRE(pw == base16);
    } else {
      const uint32_t upper = ((uint32_t)base16 * (uint32_t)(100U + maxAdd)) / 100UL;
      const uint32_t lower = ((uint32_t)base16 * (uint32_t)(100U - maxCut)) / 100UL;
      M52_REQUIRE(pw <= 65000U && (uint32_t)pw <= upper && (uint32_t)pw >= lower);
    }
    M52_REQUIRE(m52State.xtauPuddle_us >= 0 && m52State.xtauPuddle_us <= 6000000L);
    M52_REQUIRE(m52State.xtauLastCorrPct >= -100);                     // int8: upper bound 127 by type
    M52_REQUIRE(m52State.xtauRemNum > -300 && m52State.xtauRemNum < 300);

    const bool hiLoad = m52EgoHighLoadInhibit(&cfg, in.loadByte);
    const bool egoOk = m52EgoStepAllowed(&cfg, in.rpm, nowMs);
    if ((r & 0x30000UL) == 0UL) { (void)m52EgoHoldoff(&cfg, nowMs); }
    if ((cfg.m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U) { M52_REQUIRE(egoOk && !hiLoad); }

    const uint16_t soft = m52GetEffectiveSoftRevLim(&cfg, in.softBase);
    M52_REQUIRE(soft >= in.softBase && soft <= (uint16_t)(in.softBase + 90U));
    const bool cut = m52EvalHardRevCut(&cfg, in.rpm, in.hardLim);
    if (in.rpm >= in.hardLim) { M52_REQUIRE(cut); }                    // never fails to cut at / above the limit
    if (((uint32_t)in.rpm + 500UL) <= (uint32_t)in.hardLim) { M52_REQUIRE(!cut); }   // hysteresis <= 500 rpm

    M52_REQUIRE((m52State.statusFlags & 0x80U) == 0U);                 // LiveData byte 133: bits 0..6 only
    M52_REQUIRE((m52State.revHardLatched != 0U) == ((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) != 0U));
    st.steps++;
    if ((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) != 0U) { st.xtauActive++; }
    if ((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) != 0U) { st.anZone++; }
    if ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U) { st.tpsFault++; }
    if ((m52State.statusFlags & M52_STAT_EGO_WAITING) != 0U) { st.egoWait++; }
    if ((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) != 0U) { st.revLatch++; }
    if (hiLoad) { st.hiLoad++; }
  }
}

static void w9SortStrict(uint8_t *bins, int n, uint32_t &rng) {       // strictly increasing random axis
  uint8_t v = (uint8_t)(w9Rng(rng) % 40U);
  for (int i = 0; i < n; i++) { bins[i] = v; v = (uint8_t)(v + 1U + (w9Rng(rng) % 30U)); }
}

static void testW9EepromColdBoot() {
  M52_REQUIRE(sizeof(struct m52_adv_config_t) == 94U);                 // W9-I4 (Page 15 offsets 106..199)
  M52_REQUIRE((offsetof(struct m52_adv_state_t, xtauRemNum) + sizeof(int16_t)) == 22U);   // m52State payload (22 B on AVR)

  struct m52_adv_config_t zeroCfg;
  struct m52_adv_config_t ffCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  w9CheckExactBypass(NULL, 0x09000001UL);
  w9CheckExactBypass(&ffCfg, 0x09000002UL);
  w9CheckExactBypass(&zeroCfg, 0x09000003UL);

  W9FuzzStats st;
  std::memset(&st, 0, sizeof(st));

  // Partial erase 1: flags 0xFF + everything else valid == the reference tune with all 8 modules on: NOT a bypass.
  struct m52_adv_config_t tune = makeDefaultM52Cfg();
  tune.m52AdvFlags = 0xFFU;
  m52AdvInit();
  M52_REQUIRE(m52RevHystEnabled(&tune) && m52UseItbForFuel(&tune) && m52UseItbForIgnAndVvt(&tune));
  M52_REQUIRE(m52GetEffectiveSoftRevLim(&tune, 6600U) == 6650U);
  w9FuzzClamps(tune, 0x09000010UL, 20000, st);

  // Partial erase 2: all 0xFF except ONE byte of the erased-signature (flags / fine / hyst). The config is no longer
  // recognised as erased, so each module must reject its own 0xFF tables: TPS -> linear, ITB -> MAP load,
  // CT -> IAT, X-Tau -> base PW, EGO delay -> upstream; only the range-clamped scalars act (soft +90, hyst 500, EGO hi-load).
  for (int which = 0; which < 3; which++) {
    struct m52_adv_config_t p = ffCfg;
    if (which == 0) { p.m52AdvFlags = 0x7FU; }                         // REV_HYST bit cleared
    if (which == 1) { p.revSoftFine10Rpm = 5U; }
    if (which == 2) { p.revHardHyst10Rpm = 12U; }
    m52AdvInit();
    uint32_t rng = 0x09000020UL + (uint32_t)which;
    uint32_t nowMs = 5000U;
    for (int i = 0; i < 3000; i++) {
      const W9Inputs in = w9DrawInputs(rng);
      nowMs += 1U + (w9Rng(rng) % 70U);
      const uint8_t lin = (in.linTps > 200U) ? 200U : in.linTps;
      M52_REQUIRE(m52TpsRawPlausible(&p, in.rawAdc));
      M52_REQUIRE(m52ProcessTPS(&p, in.rawAdc, in.linTps) == lin);
      M52_REQUIRE(m52CalcITBLoad(&p, in.mapKpa, in.baroKpa, in.rpm, lin) == specCalcItbLoad(&p, in.mapKpa, in.baroKpa, in.rpm, lin, false).load);
      M52_REQUIRE(m52CalcChargeTemp(&p, in.iat, in.clt, in.rpm, in.loadByte) == in.iat);
      const uint16_t base16 = (in.inter > 65000UL) ? 65000U : (uint16_t)in.inter;
      M52_REQUIRE(m52XTauFuelHook(&p, in.inter, in.allOff, in.clt, in.rpm, nowMs) == base16);
      M52_REQUIRE(m52EgoStepAllowed(&p, in.rpm, nowMs) && !m52EgoHoldoff(&p, nowMs));
      M52_REQUIRE(m52State.xtauPuddle_us == 0 && (m52State.statusFlags & (M52_STAT_XTAU_ACTIVE | M52_STAT_ITB_AN_ZONE |
                                                                          M52_STAT_TPS_FAULT | M52_STAT_EGO_WAITING)) == 0U);
      const uint16_t soft = m52GetEffectiveSoftRevLim(&p, in.softBase);
      const bool cut = m52EvalHardRevCut(&p, in.rpm, in.hardLim);
      if (which == 0) {
        M52_REQUIRE(soft == in.softBase && cut == (in.rpm >= in.hardLim));
      } else {
        M52_REQUIRE(soft == (uint16_t)(in.softBase + ((which == 1) ? 50U : 90U)));
        if (in.rpm >= in.hardLim) { M52_REQUIRE(cut); }
        if (((uint32_t)in.rpm + ((which == 1) ? 500UL : 120UL)) <= (uint32_t)in.hardLim) { M52_REQUIRE(!cut); }
      }
    }
    w9FuzzClamps(p, 0x09000030UL + (uint32_t)which, 5000, st);
  }
  // Partial erase 3: tables zeroed (0x00) but flags 0xFF -> same per-module rejection; rev limiter == upstream.
  {
    struct m52_adv_config_t p = zeroCfg;
    p.m52AdvFlags = 0xFFU;
    m52AdvInit();
    uint32_t rng = 0x09000040UL;
    uint32_t nowMs = 5000U;
    for (int i = 0; i < 3000; i++) {
      const W9Inputs in = w9DrawInputs(rng);
      nowMs += 1U + (w9Rng(rng) % 70U);
      const uint8_t lin = (in.linTps > 200U) ? 200U : in.linTps;
      M52_REQUIRE(m52ProcessTPS(&p, in.rawAdc, in.linTps) == lin);
      M52_REQUIRE(m52CalcITBLoad(&p, in.mapKpa, in.baroKpa, in.rpm, lin) == specCalcItbLoad(&p, in.mapKpa, in.baroKpa, in.rpm, lin, false).load);
      M52_REQUIRE(m52CalcChargeTemp(&p, in.iat, in.clt, in.rpm, in.loadByte) == in.iat);
      const uint16_t base16 = (in.inter > 65000UL) ? 65000U : (uint16_t)in.inter;
      M52_REQUIRE(m52XTauFuelHook(&p, in.inter, in.allOff, in.clt, in.rpm, nowMs) == base16);
      M52_REQUIRE(m52EgoStepAllowed(&p, in.rpm, nowMs));
      M52_REQUIRE(m52GetEffectiveSoftRevLim(&p, in.softBase) == in.softBase);
      M52_REQUIRE(m52EvalHardRevCut(&p, in.rpm, in.hardLim) == (in.rpm >= in.hardLim));
    }
  }

  // Random patterns: 1,000 fully random 94-byte images, 1,000 reference tunes with 1..8 corrupted bytes,
  // 1,000 random images whose axes are made strictly increasing (so the modules actually run on garbage values).
  uint32_t rng = 0x09C01DB0UL;
  for (int n = 0; n < 3000; n++) {
    struct m52_adv_config_t c;
    uint8_t *raw = (uint8_t *)&c;
    if ((n % 3) == 1) {
      c = makeDefaultM52Cfg();
      const uint32_t k = 1U + (w9Rng(rng) % 8U);
      for (uint32_t j = 0; j < k; j++) {
        const uint32_t r = w9Rng(rng);
        raw[r % 94U] = (((r >> 8) & 3U) == 0U) ? 0xFFU : ((((r >> 8) & 3U) == 1U) ? 0x00U : (uint8_t)(r >> 16));
      }
    } else {
      for (size_t j = 0; j < 94U; j++) { raw[j] = (uint8_t)(w9Rng(rng) >> 11); }
      if ((n % 3) == 2) {
        w9SortStrict(c.nlTpsRawBins, 8, rng);
        w9SortStrict(c.itbRpmBins, 6, rng);
        w9SortStrict(c.ctRpmBins, 6, rng);
        w9SortStrict(c.xtauCltBins, 4, rng);
        w9SortStrict(c.xtauRpmBins, 4, rng);
        w9SortStrict(c.egoDelayRpmBins, 6, rng);
        c.m52AdvFlags = 0xFFU;
      }
    }
    w9FuzzClamps(c, w9Rng(rng), 200, st);
  }
  M52_REQUIRE(st.steps == (20000UL + 15000UL + 600000UL));
  // Non-vacuous: the modules were really active under garbage configurations.
  M52_REQUIRE(st.xtauActive > 100000U && st.anZone > 120000U && st.tpsFault > 50000U && st.egoWait > 150000U);
  M52_REQUIRE(st.revLatch > 60000U && st.hiLoad > 150000U && st.ctBlend > 100000U);

  const std::string ino = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/speeduino.ino");
  M52_REQUIRE(countOccurrences(ino, "static_assert(sizeof(structconfig15)==176U,\"config15sizemustremain176bytes\");") == 1U);
  M52_REQUIRE(countOccurrences(ino, "m52AdvInit();") == 1U);
}

static void runW09LoggerAbiSuite() {
  testW9FreeRamPairModel();
  testW9LoggerSourceGuards();
  std::cout << "[PASS] w09 W9-T1/T2 (G1): bytes 28/29 from one freeRam() sample (246,051 decreasing pairs == sample; HEAD sent 0 B "
               "at 256->255), one scan per packet; logger.cpp case 28/29 + channels 130..133 pinned.\n";
  testW9OutputChannelBoundsModel();
  testW9CommsSourceGuards();
  std::cout << "[PASS] w09 W9-T3 (G2): 'r'/0x30 accepted only when offset + length <= 134, else 0x84 with no side effect; "
               "264 B buffer + canary intact for 19,313 requests (HEAD overflowed at length 264); comms.cpp block + static_assert pinned.\n";
  testW9IniParityAndSnippet();
  std::cout << "[PASS] w09 W9-T4 (G3): dist == reference .ini, every snippet line in the .ini, commented template == real "
               "OutputChannels / Datalog lines (134; 130..133).\n";
  testW9EepromColdBoot();
  std::cout << "[PASS] w09 W9-T5: EEPROM cold boot - NULL / 0x00 / 0xFF exact bypass, partial 0xFF rejected per module, "
               "3,000 random / corrupted images x 200 steps inside every clamp, 0 UBSan issues.\n";
}

// =====================================================================================================
// w10_simavr_full_ecu_suite (docs/specs/w10_simavr_full_ecu_suite.md) - host side (W10-T7)
//   - generates the golden table of AVR case I8 (m52XTauFuelHook drive cycle) and checks that the PROGMEM copy in
//     speeduino-m52-adv/test/test_m52_integration/test_m52_integration.cpp is identical (Gate 4 then proves that the
//     ATmega2560 reproduces it bit for bit);
//   - pins the pieces Gate 4 depends on: production-flag simavr env, default suite list, stack limit, absolute caps.
// =====================================================================================================
struct W10Step { uint32_t base; uint16_t rpm; int16_t clt; uint16_t dt; bool allOff; };

// Keep identical to m52iI8Step() in the AVR suite.
static void w10I8Step(uint16_t i, W10Step &s) {
  static const uint16_t dts[10] = { 0, 7, 23, 0, 150, 499, 501, 1, 20, 20 };
  s.dt = 20U; s.allOff = false; s.clt = 80; s.rpm = 3000U; s.base = 4000UL;          // 0..39: steady state
  if (i < 40U) { }
  else if (i < 140U) { s.base = 0UL; s.rpm = (uint16_t)(3000U - (10U * (i - 40U))); }  // DFCO, 2 s
  else if (i < 180U) { s.base = 9000UL; s.rpm = 3500U; }                               // tip-in
  else if (i < 190U) { s.base = 5000UL; s.allOff = true; }                             // masked fuel cut
  else if (i < 200U) { s.dt = dts[i - 190U]; s.base = 6000UL + (100UL * (i - 190U)); s.rpm = 4200U; }   // irregular loop time
  else if (i < 205U) { s.base = 3000UL; s.rpm = 300U; }                                // cranking: bypass
  else if (i < 220U) { s.base = 12000UL; s.rpm = 1200U; s.clt = -10; }                 // cold re-entry
  else { s.base = 200000UL; s.rpm = 6000U; s.clt = 95; }                               // base above the 65000 us clamp
}

// All integers of the brace-enclosed initialiser that follows `marker` in comment- and whitespace-stripped C source.
static std::vector<long> w10ParseInitialiser(const std::string &stripped, const std::string &marker) {
  std::vector<long> out;
  const size_t at = stripped.find(marker);
  M52_REQUIRE(at != std::string::npos);
  M52_REQUIRE(stripped.find(marker, at + marker.size()) == std::string::npos);        // defined once
  size_t i = at + marker.size();
  M52_REQUIRE(i < stripped.size() && stripped[i] == '{');
  int depth = 0;
  for (; i < stripped.size(); i++) {
    const char c = stripped[i];
    if (c == '{') { depth++; }
    else if (c == '}') { depth--; if (depth == 0) { break; } }
    else if ((c == '-') || ((c >= '0') && (c <= '9'))) {
      size_t j = i + 1U;
      while ((j < stripped.size()) && (stripped[j] >= '0') && (stripped[j] <= '9')) { j++; }
      out.push_back(std::strtol(stripped.substr(i, j - i).c_str(), NULL, 10));
      i = j - 1U;
    } else {
      M52_REQUIRE(c == ',');                                                         // nothing but numbers
    }
  }
  M52_REQUIRE(depth == 0 && i < stripped.size());
  return out;
}

static void testW10GoldenTableAndAvrParity() {
  const std::string avr = readFirmwareSourceStripped("speeduino-m52-adv/test/test_m52_integration/test_m52_integration.cpp");

  // The AVR suite runs on the same reference tune as this file: its PROGMEM Page 15 image == makeDefaultM52Cfg().
  struct m52_adv_config_t cfg = makeDefaultM52Cfg();
  const std::vector<long> image = w10ParseInitialiser(avr, "staticconstuint8_tM52I_CFG_IMAGE[94]PROGMEM=");
  M52_REQUIRE(image.size() == sizeof(cfg) && sizeof(cfg) == 94U);
  const uint8_t *cfgBytes = (const uint8_t *)&cfg;
  for (size_t i = 0; i < image.size(); i++) { M52_REQUIRE(image[i] == (long)cfgBytes[i]); }

  // I8: golden drive cycle.
  uint16_t golden[224];
  long puddle[6];
  size_t puddleIdx = 0;
  m52AdvInit();
  uint32_t nowMs = 1000UL;
  for (uint16_t i = 0; i < 224U; i++) {
    W10Step s;
    w10I8Step(i, s);
    nowMs += s.dt;
    golden[i] = m52XTauFuelHook(&cfg, s.base, s.allOff, s.clt, s.rpm, nowMs);
    if ((i == 39U) || (i == 139U) || (i == 179U) || (i == 189U) || (i == 199U) || (i == 219U)) { puddle[puddleIdx++] = (long)m52State.xtauPuddle_us; }
  }
  M52_REQUIRE(puddleIdx == 6U);
  if (std::getenv("M52_PRINT_W10_GOLDEN") != NULL) {
    std::printf("static const uint16_t W10_I8_GOLDEN_PW[224] PROGMEM = {");
    for (uint16_t i = 0; i < 224U; i++) { std::printf("%s%u%s", ((i % 16U) == 0U) ? "\n  " : " ", (unsigned)golden[i], (i == 223U) ? "" : ","); }
    std::printf("\n};\nstatic const int32_t W10_I8_GOLDEN_PUDDLE[6] PROGMEM = { %ld, %ld, %ld, %ld, %ld, %ld };\n",
                puddle[0], puddle[1], puddle[2], puddle[3], puddle[4], puddle[5]);
  }
  // The cycle really exercises every branch of the hook (not a table of constants).
  for (uint16_t i = 0; i < 40U; i++) { M52_REQUIRE(golden[i] == 4000U); }              // seeded equilibrium
  for (uint16_t i = 40U; i < 140U; i++) { M52_REQUIRE(golden[i] == 0U); }              // DFCO: strictly 0
  M52_REQUIRE(puddle[0] > 0 && puddle[1] == 0);                                        // film fully dried in 2 s
  M52_REQUIRE(golden[140] > 11000U && golden[140] <= 16200U);                          // tip-in onto a dry wall: enrich, <= +80 %
  for (uint16_t i = 141U; i < 180U; i++) { M52_REQUIRE(golden[i] <= golden[i - 1U] && golden[i] > 9000U); }
  for (uint16_t i = 180U; i < 190U; i++) { M52_REQUIRE(golden[i] == 5000U); }          // masked cut: uncorrected
  M52_REQUIRE(puddle[3] < puddle[2] && puddle[3] > 0);                                 // ... while the film dries
  bool irregularDiffers = false;
  for (uint16_t i = 190U; i < 200U; i++) { if (golden[i] != (uint16_t)(6000U + (100U * (i - 190U)))) { irregularDiffers = true; } }
  M52_REQUIRE(irregularDiffers);
  for (uint16_t i = 200U; i < 205U; i++) { M52_REQUIRE(golden[i] == 3000U); }          // < 400 rpm: bypass
  for (uint16_t i = 205U; i < 220U; i++) { M52_REQUIRE(golden[i] >= 12000U && golden[i] <= 12001U); }
  for (uint16_t i = 220U; i < 224U; i++) { M52_REQUIRE(golden[i] == 65000U); }         // clamp

  const std::vector<long> avrPw = w10ParseInitialiser(avr, "staticconstuint16_tW10_I8_GOLDEN_PW[224]PROGMEM=");
  M52_REQUIRE(avrPw.size() == 224U);
  for (size_t i = 0; i < 224U; i++) {
    if (avrPw[i] != (long)golden[i]) {
      std::fprintf(stderr, "[FAIL] W10 I8 golden step %u: AVR table %ld, host %u (regenerate with M52_PRINT_W10_GOLDEN=1)\n",
                   (unsigned)i, avrPw[i], (unsigned)golden[i]);
      M52_REQUIRE(avrPw[i] == (long)golden[i]);
    }
  }
  const std::vector<long> avrPuddle = w10ParseInitialiser(avr, "staticconstint32_tW10_I8_GOLDEN_PUDDLE[6]PROGMEM=");
  M52_REQUIRE(avrPuddle.size() == 6U);
  for (size_t i = 0; i < 6U; i++) { M52_REQUIRE(avrPuddle[i] == puddle[i]); }
  M52_REQUIRE(countOccurrences(avr, "(i==39U)||(i==139U)||(i==179U)||(i==189U)||(i==199U)||(i==219U)") == 1U);

  // I4: the ITB load points asserted on the AVR are the host results.
  const std::vector<long> pts = w10ParseInitialiser(avr, "staticconstuint16_tpoints[8][5]PROGMEM=");
  M52_REQUIRE(pts.size() == 40U);
  bool sawAn = false;
  bool sawSd = false;
  for (size_t k = 0; k < 8U; k++) {
    m52AdvInit();
    const uint8_t load = m52CalcITBLoad(&cfg, (uint16_t)pts[(k * 5U) + 1U], (uint16_t)pts[(k * 5U) + 2U], (uint16_t)pts[k * 5U], (uint8_t)pts[(k * 5U) + 3U]);
    M52_REQUIRE((long)load == pts[(k * 5U) + 4U]);
    if ((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) != 0U) { sawAn = true; } else { sawSd = true; }
  }
  M52_REQUIRE(sawAn && sawSd);
}

static void testW10GateAndEnvGuards() {
  const std::string root = w8RepoRoot();

  // W10-I1: the simavr env compiles with exactly the production flags.
  std::string ini;
  M52_REQUIRE(readTextFile(root + "speeduino-m52-adv/platformio.ini", ini));
  const std::string prodEnv = "env:m52_pazi88_mega2560";
  const std::string simEnv = "env:m52_pazi88_mega2560_sim_unittest";
  std::string prodFlags;
  std::string simFlags;
  std::string v;
  size_t secCount = 0;
  M52_REQUIRE(w8IniValue(ini, prodEnv, "build_flags", prodFlags, NULL) == 1U);
  M52_REQUIRE(w8IniValue(ini, simEnv, "build_flags", simFlags, &secCount) == 1U && secCount == 1U);
  const std::vector<std::string> prodTok = w8SplitTokens(prodFlags);
  const std::vector<std::string> simTok = w8SplitTokens(simFlags);
  M52_REQUIRE(prodTok.size() == 10U && simTok == prodTok);
  M52_REQUIRE(w8IniValue(ini, simEnv, "build_unflags", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "-Os");
  M52_REQUIRE(w8IniValue(ini, simEnv, "extends", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "env:megaatmega2560_sim_unittest");
  M52_REQUIRE(w8IniValue(ini, simEnv, "build_src_flags", v, NULL) == 0U);
  M52_REQUIRE(w8IniValue(ini, simEnv, "build_type", v, NULL) == 0U);
  M52_REQUIRE(w8IniValue(ini, simEnv, "test_testing_command", v, NULL) == 0U);
  // ... and what it inherits: simavr runner, -DSIMULATOR, test build.
  const std::string baseSim = "env:megaatmega2560_sim_unittest";
  M52_REQUIRE(w8IniValue(ini, baseSim, "build_src_flags", v, NULL) == 1U && w8CountToken(w8SplitTokens(v), "-DSIMULATOR") == 1U);
  M52_REQUIRE(w8IniValue(ini, baseSim, "build_type", v, NULL) == 1U && w8SplitTokens(v).size() == 1U && w8SplitTokens(v)[0] == "test");
  M52_REQUIRE(w8IniValue(ini, baseSim, "test_testing_command", v, NULL) == 1U);
  const std::vector<std::string> runner = w8SplitTokens(v);
  M52_REQUIRE(runner.size() == 6U && runner[0] == "${platformio.packages_dir}/tool-simavr/bin/simavr" && runner[1] == "-m" &&
              runner[2] == "atmega2560" && runner[3] == "-f" && runner[4] == "16000000L" &&
              runner[5] == "${platformio.build_dir}/${this.__env__}/firmware.elf");

  // W10-T7: Gate 4 runs that env with the default suite list, the stack limit and the 15 integration cases.
  std::string gateRaw;
  M52_REQUIRE(readTextFile(root + "scripts/gates/gate4_simavr_cycles.py", gateRaw));
  const std::string gate = stripWhitespace(gateRaw);
  M52_REQUIRE(countOccurrences(gate, "ENV_NAME=\"m52_pazi88_mega2560_sim_unittest\"") == 1U);
  M52_REQUIRE(countOccurrences(gate, "ENV_NAME=") == 2U);                              // + PROD_ENV_NAME=
  M52_REQUIRE(countOccurrences(gate, "PROD_ENV_NAME=\"m52_pazi88_mega2560\"") == 1U);
  M52_REQUIRE(countOccurrences(gate, "DEFAULT_FILTERS=[\"test_m52_perf\",\"test_m52_integration\",\"test_fuel\",\"test_init\",\"test_schedules\"]") == 1U);
  M52_REQUIRE(countOccurrences(gate, "FULL_EXTRA_FILTERS=[\"test_schedule_calcs\",\"test_math\",\"test_tables\",\"test_sensors\",\"test_ign\",\"test_decoders\"]") == 1U);
  M52_REQUIRE(countOccurrences(gate, "STACK_LIMIT_BYTES=450PIO_TIMEOUT_S=1800") == 1U);
  M52_REQUIRE(countOccurrences(gate, "filters=list(DEFAULT_FILTERS)") == 1U);
  M52_REQUIRE(countOccurrences(gate, "cmd=[pio,\"test\",\"-e\",ENV_NAME,\"-v\"]") == 1U);
  M52_REQUIRE(countOccurrences(gate, "ifstack_used>STACK_LIMIT_BYTES:") == 1U);
  M52_REQUIRE(countOccurrences(gate, "failures.append(\"linhaM52_STACKausentenasaídadosimavr\")") == 1U);
  M52_REQUIRE(countOccurrences(gate, "iflimandus>lim:") == 1U);

  const std::string avr = readFirmwareSourceStripped("speeduino-m52-adv/test/test_m52_integration/test_m52_integration.cpp");
  const char *cases[15] = {
    "test_m52i_I1_pw_dfco", "test_m52i_I2_pw_masked_cut", "test_m52i_I3_pw_limits", "test_m52i_I4_itb_load_axis",
    "test_m52i_I5_rev_limit", "test_m52i_I5_rev_bypass_upstream", "test_m52i_I5_rev_hyst_sweep", "test_m52i_I6_coil_preload_going_low", "test_m52i_I6_coil_preload_going_high",
    "test_m52i_I6_coil_boot_going_low", "test_m52i_I6_coil_boot_going_high", "test_m52i_I7_blank_eeprom_bmw_pnp",
    "test_m52i_I8_xtau_hook_golden", "test_m52i_I9_freeram_high_water", "test_m52i_I10_loop_stack" };
  for (int i = 0; i < 15; i++) {
    const std::string name(cases[i]);
    M52_REQUIRE(countOccurrences(avr, "RUN_TEST_P(" + name + ");") == 1U);            // really run by the AVR suite
    M52_REQUIRE(countOccurrences(avr, "staticvoid" + name + "(void)") == 1U);
    M52_REQUIRE(countOccurrences(gate, "\"" + name + "\",") == 1U);                   // and required by the gate
  }
  M52_REQUIRE(countOccurrences(avr, "RUN_TEST_P(") == 22U);                            // 15 of Wave 10 + 3 of Wave 11 + 4 of FW v3.1
  M52_REQUIRE(countOccurrences(avr, "RUN_TEST_P(test_m52i_I9_freeram_high_water);RUN_TEST_P(test_m52i_I6_coil_preload_going_low);") == 1U);  // I9 first
  // The AVR suite paints exactly like production and reports / enforces the same stack limit as the gate.
  M52_REQUIRE(countOccurrences(avr, "voidsetup(){#ifdefined(M52_ADV_FORK)&&defined(CORE_AVR)m52PaintFreeRam();#endif") == 1U);
  M52_REQUIRE(countOccurrences(avr, "#defineM52I_STACK_LIMIT450U") == 1U);
  M52_REQUIRE(countOccurrences(avr, "PSTR(\"M52_STACKused=%ldref_sp=0x%04lX\")") == 1U);
  M52_REQUIRE(countOccurrences(avr, "TEST_ASSERT_TRUE_MESSAGE(used<=M52I_STACK_LIMIT,") == 1U);
  M52_REQUIRE(countOccurrences(avr, "currentStatus.corrections=correctionsFuel();currentStatus.VE1=getVE1();currentStatus.advance1=getAdvance1();"
                                    "currentStatus.PW1=PW(6000,currentStatus.VE1,currentStatus.MAP,currentStatus.corrections,1000);(void)checkRevLimit();") == 1U);

  // W10-I5: absolute cycle caps untouched; the % baseline is anchored to the production-flag env.
  std::string baseRaw;
  M52_REQUIRE(readTextFile(root + "scripts/gates/perf_baseline.json", baseRaw));
  const std::string base = stripWhitespace(baseRaw);
  M52_REQUIRE(countOccurrences(base,
    "\"hard_max_us_per_call\":{\"m52ProcessTPS\":70.0,\"m52CalcITBLoad\":260.0,\"m52CalcChargeTemp\":220.0,\"m52ApplyXTau\":650.0,"
    "\"m52FullLoopHook\":1100.0,\"m52XTauFuelHook\":660.0,\"m52XTauFuelHook_dry\":450.0,\"m52XTauFuelHook_dt0\":660.0}") == 1U);
  M52_REQUIRE(countOccurrences(base, "\"env\":\"m52_pazi88_mega2560_sim_unittest\"") == 1U);
  M52_REQUIRE(countOccurrences(base, "\"max_regression_pct\":15.0") == 1U);
  M52_REQUIRE(countOccurrences(base, "\"f_cpu_hz\":16000000") == 1U);
  const std::string baseline = sliceBetween(base, "\"baseline_us_per_call\":{", "}");
  const char *metrics[8] = { "m52ProcessTPS", "m52CalcITBLoad", "m52CalcChargeTemp", "m52ApplyXTau", "m52FullLoopHook",
                             "m52XTauFuelHook", "m52XTauFuelHook_dry", "m52XTauFuelHook_dt0" };
  for (int i = 0; i < 8; i++) { M52_REQUIRE(countOccurrences(baseline, std::string("\"") + metrics[i] + "\":") == 1U); }

  // Spec 2.5 triage of the upstream suites under the 6 + 3 channel build stays in place.
  const std::string dur = readFirmwareSourceStripped("speeduino-m52-adv/test/test_schedules/test_accuracy_duration.cpp");
  const std::string tmo = readFirmwareSourceStripped("speeduino-m52-adv/test/test_schedules/test_accuracy_timeout.cpp");
  M52_REQUIRE(countOccurrences(dur, "#ifIGN_CHANNELS>=4RUN_TEST(test_accuracy_duration_ign4);#endif") == 1U);
  M52_REQUIRE(countOccurrences(tmo, "#ifIGN_CHANNELS>=4RUN_TEST(test_accuracy_timeout_ign4);#endif") == 1U);
  M52_REQUIRE(countOccurrences(dur, "#ifIGN_CHANNELS>=6voidtest_accuracy_duration_ign6(void)") == 1U);
  const std::string fuelInit = readFirmwareSourceStripped("speeduino-m52-adv/test/test_init/test_fuel_schedule_init.cpp");
  M52_REQUIRE(countOccurrences(fuelInit,
    "staticvoidcylinder6_stroke4_seq_staged(void){configPage2.injLayout=INJ_SEQUENTIAL;configPage10.stagingEnabled=true;initialiseAll();"
    "#ifINJ_CHANNELS>=6constboolenabled[]={true,true,true,true,true,true,false,false};") == 1U);
}

// --- W10-T9 / W10-I6 (Rev A1, S5): bypass == upstream on the ROUNDED RPMdiv100, every rpm 0..25 500 ------------
static void testW10RevBypassRounding() {
  // The model's RPMdiv100 is the firmware's: loop() -> div100(uint16_t) -> round to nearest.
  M52_REQUIRE(simRpmDiv100(0U) == 0U && simRpmDiv100(49U) == 0U && simRpmDiv100(50U) == 1U);
  M52_REQUIRE(simRpmDiv100(6749U) == 67U && simRpmDiv100(6750U) == 68U && simRpmDiv100(6849U) == 68U && simRpmDiv100(6850U) == 69U);
  M52_REQUIRE(simRpmDiv100(25449U) == 254U && simRpmDiv100(25500U) == 255U);
  const std::string maths = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/maths.h");
  M52_REQUIRE(countOccurrences(maths, "staticinlineuint16_tdiv100(uint16_tn){returnUDIV_ROUND_CLOSEST(n,UINT16_C(100),uint16_t);}") == 1U);
  M52_REQUIRE(countOccurrences(maths, "#defineUDIV_ROUND_CLOSEST(n,d,t)((t)((n)+DIV_ROUND_CORRECT(d,t))/(t)(d))") == 1U);
  M52_REQUIRE(countOccurrences(maths, "#defineDIV_ROUND_CORRECT(d,t)((t)(((d)>>1U)+(t)DIV_ROUND_BEHAVIOR))") == 1U);
  M52_REQUIRE(countOccurrences(maths, "#defineDIV_ROUND_NEAREST0#defineDIV_ROUND_BEHAVIORDIV_ROUND_NEAREST") == 1U);
  const std::string ino = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/speeduino.ino");
  M52_REQUIRE(countOccurrences(ino, "currentStatus.RPM=currentStatus.longRPM;currentStatus.RPMdiv100=div100(currentStatus.RPM);") == 1U);

  struct m52_adv_config_t zeroCfg;
  std::memset(&zeroCfg, 0x00, sizeof(zeroCfg));
  struct m52_adv_config_t ffCfg;
  std::memset(&ffCfg, 0xFF, sizeof(ffCfg));
  struct m52_adv_config_t bit7Off = makeDefaultM52Cfg();
  bit7Off.m52AdvFlags = (uint8_t)(bit7Off.m52AdvFlags & (uint8_t)(~M52_FLAG_REV_HYST));
  const struct m52_adv_config_t bit7On = makeDefaultM52Cfg();
  const struct m52_adv_config_t *bypass[4] = { &bit7Off, &zeroCfg, &ffCfg, NULL };
  static const uint8_t times[3] = { 0U, 10U, 11U };
  static const uint8_t types[3] = { kProtIgn, kProtFuel, kProtBoth };

  uint32_t points = 0U;
  uint32_t oldHardDiffers = 0U;          // W6 code as committed (74d5ab1) vs upstream, module off
  uint32_t oldSoftDiffers = 0U;
  for (int mode = kRevFixed; mode <= kRevCoolant; mode++) {
    for (int ty = 0; ty < 3; ty++) {
      M52RevPages pg = makeTuneRevPages();          // Soft 66, Hard 68, SoftLimMax 10, Full cut
      pg.engineProtectType = types[ty];
      pg.hardRevMode = (uint8_t)mode;
      pg.coolantLimit = 68U;
      for (int ti = 0; ti < 3; ti++) {
        for (uint32_t r = 0U; r <= 25500U; r++) {
          const uint16_t rpm = (uint16_t)r;
          m52AdvInit();
          const M52RevDecision up = revDecide(NULL, pg, times[ti], rpm, kVarUpstream);
          for (int b = 0; b < 4; b++) {
            m52AdvInit();
            m52State.revHardLatched = 1U;                                   // a stale latch must not leak into bypass
            const M52RevDecision d = revDecide(bypass[b], pg, times[ti], rpm, kVarW06);
            M52_REQUIRE(d.hrdlim == up.hrdlim && d.protRpm == up.protRpm && d.protCoolant == up.protCoolant && d.cutBranch == up.cutBranch);
            M52_REQUIRE(m52State.revHardLatched == 0U);
          }
          m52AdvInit();
          const M52RevDecision old = revDecide(&bit7Off, pg, times[ti], rpm, kVarF1ce);
          if (old.hrdlim != up.hrdlim) {
            oldHardDiffers++;
            const uint16_t lo = (mode == kRevFixed) ? 6750U : 6850U;        // upstream edge = limit * 100 - 50
            M52_REQUIRE(rpm >= lo && rpm < (uint16_t)(lo + 50U) && up.hrdlim && !old.hrdlim);
          }
          // Bit 7 ON: identical to the committed W6 behaviour, with a released and with a held latch.
          for (uint8_t latch = 0U; latch < 2U; latch++) {
            m52AdvInit();
            m52State.revHardLatched = latch;
            const M52RevDecision was = revDecide(&bit7On, pg, times[ti], rpm, kVarF1ce);
            const uint8_t latchWas = m52State.revHardLatched;
            m52AdvInit();
            m52State.revHardLatched = latch;
            const M52RevDecision now = revDecide(&bit7On, pg, times[ti], rpm, kVarW06);
            M52_REQUIRE(revDecisionEqual(now, was) && m52State.revHardLatched == latchWas);
          }
          points++;
        }
      }
    }
  }
  // Soft (spark-retard) limiter: SFTLIM, advance and timer.
  for (int ty = 0; ty < 3; ty++) {
    M52RevPages pg = makeTuneRevPages();
    pg.engineProtectType = types[ty];
    for (int ti = 0; ti < 3; ti++) {
      for (int tick = 0; tick < 2; tick++) {
        for (uint32_t r = 0U; r <= 25500U; r++) {
          const M52RevInputs in = revIn((uint16_t)r, tick == 1);
          M52RevSim su; revSimInit(su); su.softLimitTime = times[ti];
          const int advUp = simSoftRevLimit(NULL, pg, su, in, 20, kVarUpstream);
          for (int b = 0; b < 4; b++) {
            M52RevSim sn; revSimInit(sn); sn.softLimitTime = times[ti];
            const int advNow = simSoftRevLimit(bypass[b], pg, sn, in, 20, kVarW06);
            M52_REQUIRE(advNow == advUp && sn.sftlim == su.sftlim && sn.softLimitTime == su.softLimitTime);
          }
          M52RevSim so; revSimInit(so); so.softLimitTime = times[ti];
          (void)simSoftRevLimit(&bit7Off, pg, so, in, 20, kVarF1ce);
          if (so.sftlim != su.sftlim) {
            oldSoftDiffers++;
            M52_REQUIRE(r >= 6550U && r < 6600U && su.sftlim && !so.sftlim && types[ty] != kProtFuel);
          }
          M52RevSim sw; revSimInit(sw); sw.softLimitTime = times[ti];
          const int advWas = simSoftRevLimit(&bit7On, pg, sw, in, 20, kVarF1ce);
          M52RevSim sx; revSimInit(sx); sx.softLimitTime = times[ti];
          const int advOn = simSoftRevLimit(&bit7On, pg, sx, in, 20, kVarW06);
          M52_REQUIRE(advOn == advWas && sx.sftlim == sw.sftlim && sx.softLimitTime == sw.softLimitTime);
          M52_REQUIRE(sx.sftlim == (r >= 6650U));                           // tune: fine soft limit, exact rpm, also on Fuel Only
          points++;
        }
      }
    }
  }
  // The pre-fix code was 50 rpm late exactly on the rounding band, and only there:
  //   fixed: 3 types x times {0, 10} x [6750, 6799] (after the soft timeout the cut is already on from 6550);
  //   coolant: 3 types x 3 times x [6850, 6899]; soft: Spark Only / Both x 3 times x 2 ticks x [6550, 6599].
  M52_REQUIRE(oldHardDiffers == ((3UL * 2UL * 50UL) + (3UL * 3UL * 50UL)));
  M52_REQUIRE(oldSoftDiffers == (2UL * 3UL * 2UL * 50UL));
  M52_REQUIRE(points == ((2UL * 3UL * 3UL * 25501UL) + (3UL * 3UL * 2UL * 25501UL)));
}

static void runW10SimavrSuite() {
  testW10GoldenTableAndAvrParity();
  std::cout << "[PASS] w10 W10-T7: I8 golden table (224 hook outputs + 6 film masses) generated and identical to the PROGMEM copy of "
               "the AVR suite; AVR tune image == makeDefaultM52Cfg(); AVR I4 points == host.\n";
  testW10RevBypassRounding();
  std::cout << "[PASS] w10 W10-T9 / W10-I6 (S5): module off == upstream on the rounded RPMdiv100 for every rpm 0..25500 (fixed / coolant "
               "HRDLIM, SFTLIM); the committed W6 code was 50 rpm late on 750 + 600 points; Bit 7 on unchanged.\n";
  testW10GateAndEnvGuards();
  std::cout << "[PASS] w10 W10-T7: Gate 4 pinned to env m52_pazi88_mega2560_sim_unittest (flags == production), default suites, "
               "15 integration cases, stack limit 450 B, absolute caps unchanged.\n";
}

// =====================================================================================================
// w11_speeduino_crc32_protocol (docs/specs/w11_speeduino_crc32_protocol.md) - firmware side (W11-T1 / W11-T2)
//   F1: frame header length 0 / > SERIAL_BUFFER_SIZE     F2: 'p' range     F3: 'M' range + data actually received
//   F4: 't' calibration ranges                            F5: 'U' with the engine turning     F6: ProgrammableIOGetData order
// comms.cpp does not compile on the host: a literal host model of the receive path and of 'p' / 'M' / 't' / 'U'
// (M52 branch and the upstream #else branch) over a 264 B serialPayload followed by canaries, plus exact-text guards
// that tie the model to the real source. The Co-Pilot side of this wave lives in tests/test_copilot_suite.py.
// =====================================================================================================
static const uint16_t W11_PAGE_SIZES[16] = { 0, 128, 288, 288, 128, 288, 128, 240, 384, 192, 192, 288, 192, 128, 288, 256 };
static const uint32_t W11_BUF = 264U;                 // AVR SERIAL_BUFFER_SIZE
enum { W11_RC_OK = 0x00, W11_RC_RANGE = 0x84, W11_RC_BUSY = 0x85, W11_RC_NONE = 0xEE };
enum { W11_CAL_CLT = 0, W11_CAL_IAT = 1, W11_CAL_O2 = 2 };

struct W11Ecu {
  uint8_t  mem[264U + 70000U];        // serialPayload[264], then whatever lives after it in RAM
  uint8_t  pages[16][384U + 8U];      // page images (largest page 384 B) + guard bytes
  uint8_t  o2Values[32U + 4200U];     // o2Calibration_values[32], then what follows
  uint16_t o2Bins[32U + 4200U];
  uint16_t tempValues[2][32];
  uint16_t serialPayloadLength;
  uint32_t serialBytesRxTx;
  bool     receiving;
  bool     rxFlushed;
  uint8_t  rc;                        // return code of the last reply (W11_RC_NONE: none)
  uint32_t txLen;                     // payload bytes handed to sendSerialPayloadNonBlocking()
  uint32_t commandsRun;               // processSerialCommand() invocations
  uint32_t pageWrites;                // setPageValue() calls inside a page
  uint32_t pageWritesOutside;         // setPageValue() calls with an offset outside the page
  uint32_t staleReads;                // serialPayload bytes used that were not part of the frame just received
  uint32_t o2Stores;
  uint32_t tempUpdates;
  uint16_t rpm;
  bool     resetControlEnabled;
  bool     mainLoopBlocked;           // 'U' reached the blocking `while (available() == 0) {}`
};

static uint16_t w11PageSize(uint8_t page) { return (page < 16U) ? W11_PAGE_SIZES[page] : (uint16_t)0xFFFFU; }   // upstream reads past the table
static uint16_t w11Word(uint8_t hi, uint8_t lo) { return (uint16_t)(((uint16_t)hi << 8U) | lo); }

static void w11Reset(W11Ecu &e) {
  for (uint32_t i = 0; i < W11_BUF; i++) { e.mem[i] = (uint8_t)(0x30U + (i % 7U)); }
  std::memset(e.mem + W11_BUF, 0xC5, sizeof(e.mem) - W11_BUF);
  for (int p = 0; p < 16; p++) {
    for (uint32_t i = 0; i < sizeof(e.pages[p]); i++) { e.pages[p][i] = (i < W11_PAGE_SIZES[p]) ? (uint8_t)((p * 16U) + (i % 13U)) : (uint8_t)0xC5U; }
  }
  std::memset(e.o2Values, 0xC5, sizeof(e.o2Values));
  for (uint32_t i = 0; i < (32U + 4200U); i++) { e.o2Bins[i] = 0xC5C5U; }
  std::memset(e.tempValues, 0, sizeof(e.tempValues));
  e.serialPayloadLength = 0U; e.serialBytesRxTx = 0U; e.receiving = false; e.rxFlushed = false;
  e.rc = W11_RC_NONE; e.txLen = 0U; e.commandsRun = 0U; e.pageWrites = 0U; e.pageWritesOutside = 0U; e.staleReads = 0U;
  e.o2Stores = 0U; e.tempUpdates = 0U; e.rpm = 0U; e.resetControlEnabled = false; e.mainLoopBlocked = false;
}

static bool w11CanariesIntact(const W11Ecu &e) {
  for (size_t i = W11_BUF; i < sizeof(e.mem); i++) { if (e.mem[i] != 0xC5U) { return false; } }
  for (int p = 0; p < 16; p++) {
    for (size_t i = W11_PAGE_SIZES[p]; i < sizeof(e.pages[p]); i++) { if (e.pages[p][i] != 0xC5U) { return false; } }
  }
  for (size_t i = 32U; i < sizeof(e.o2Values); i++) { if (e.o2Values[i] != 0xC5U) { return false; } }
  for (size_t i = 32U; i < (32U + 4200U); i++) { if (e.o2Bins[i] != 0xC5C5U) { return false; } }
  return true;
}

static uint8_t w11Payload(W11Ecu &e, uint32_t index) {              // read of serialPayload[index] by a command handler
  if (index >= (uint32_t)e.serialPayloadLength) { e.staleReads++; }
  return e.mem[index];
}

static void w11SetPageValue(W11Ecu &e, uint8_t page, uint16_t offset, uint8_t value) {
  if ((page < 16U) && (offset < W11_PAGE_SIZES[page])) { e.pages[page][offset] = value; e.pageWrites++; }
  else { e.pageWritesOutside++; }                                   // map_page_offset_to_entity(): no entity -> ignored
}

// processSerialCommand(): 'M', 'p', 't', 'U' (every other command only counts as executed).
static void w11Process(W11Ecu &e, bool m52) {
  e.commandsRun++;
  uint8_t *sp = e.mem;
  switch (sp[0]) {
    case 'M': {
      if (m52) {
        const uint16_t m52Len = w11Word(sp[6], sp[5]);
        if ((e.serialPayloadLength < 7U) || (sp[2] >= 16U) || (((uint32_t)m52Len + 7U) > (uint32_t)e.serialPayloadLength)) {
          e.rc = W11_RC_RANGE;
          break;
        }
      }
      const uint8_t page = w11Payload(e, 2);
      const uint16_t offset = w11Word(w11Payload(e, 4), w11Payload(e, 3));
      const uint16_t length = w11Word(w11Payload(e, 6), w11Payload(e, 5));
      // updatePageValues(): M52 sums in 32 bits; upstream's (offset + length) is a 16-bit int on the AVR.
      const bool inRange = m52 ? (((uint32_t)offset + (uint32_t)length) <= (uint32_t)w11PageSize(page))
                               : ((uint16_t)(offset + length) <= w11PageSize(page));
      if (inRange) {
        for (uint16_t i = 0; i < length; i++) { w11SetPageValue(e, page, (uint16_t)(offset + i), w11Payload(e, 7U + (uint32_t)i)); }
        e.rc = W11_RC_OK;
      } else {
        e.rc = W11_RC_RANGE;
      }
      break;
    }
    case 'p': {
      const uint16_t length = w11Word(sp[6], sp[5]);
      if (m52) {
        const uint16_t m52Offset = w11Word(sp[4], sp[3]);
        if ((e.serialPayloadLength < 7U) || (sp[2] >= 16U) ||
            (((uint32_t)m52Offset + (uint32_t)length) > (uint32_t)w11PageSize(sp[2])) ||
            (((uint32_t)length + 1U) > W11_BUF)) {
          e.rc = W11_RC_RANGE;
          break;
        }
      }
      const uint8_t page = w11Payload(e, 2);
      const uint16_t offset = w11Word(w11Payload(e, 4), w11Payload(e, 3));
      (void)w11Payload(e, 5); (void)w11Payload(e, 6);
      sp[0] = W11_RC_OK;
      for (uint16_t i = 0; i < length; i++) {                        // loadPageValuesToBuffer(page, offset, &serialPayload[1], length)
        const uint16_t o = (uint16_t)(offset + i);
        sp[1U + (uint32_t)i] = ((page < 16U) && (o < W11_PAGE_SIZES[page])) ? e.pages[page][o] : (uint8_t)0U;
      }
      e.txLen = (uint32_t)length + 1U;
      e.rc = W11_RC_OK;
      break;
    }
    case 't': {
      const uint8_t cmd = sp[2];
      const uint16_t offset = w11Word(sp[3], sp[4]);                 // big-endian here
      const uint16_t calibrationLength = w11Word(sp[5], sp[6]);
      if (m52) {
        if ((e.serialPayloadLength < 7U) || (((uint32_t)calibrationLength + 7U) > (uint32_t)e.serialPayloadLength) ||
            ((cmd == W11_CAL_O2) && (((uint32_t)offset + (uint32_t)calibrationLength) > 1024UL))) {
          e.rc = W11_RC_RANGE;
          break;
        }
      }
      for (uint32_t k = 2U; k <= 6U; k++) { (void)w11Payload(e, k); }
      if (cmd == W11_CAL_O2) {                                       // loadO2CalibrationChunk(offset, calibrationLength)
        uint16_t off = offset;
        for (uint16_t x = 0; x < calibrationLength; ++x, ++off) {
          const uint8_t b = w11Payload(e, (uint32_t)x + 7U);
          if ((x % 32U) == 0U) { e.o2Values[off / 32U] = b; e.o2Bins[off / 32U] = off; e.o2Stores++; }
        }
        e.rc = W11_RC_OK;
      } else if ((cmd == W11_CAL_IAT) || (cmd == W11_CAL_CLT)) {     // processTemperatureCalibrationTableUpdate()
        if (calibrationLength == 64U) {
          for (uint16_t x = 0; x < 32U; x++) {
            e.tempValues[cmd][x] = w11Word(w11Payload(e, (2U * (uint32_t)x) + 8U), w11Payload(e, (2U * (uint32_t)x) + 7U));
          }
          e.tempUpdates++;
          e.rc = W11_RC_OK;
        } else {
          e.rc = W11_RC_RANGE;
        }
      } else {
        e.rc = W11_RC_RANGE;
      }
      break;
    }
    case 'U':
      if (m52 && (e.rpm > 0U)) { e.rc = W11_RC_BUSY; break; }
      if (e.resetControlEnabled) { e.mainLoopBlocked = true; }       // while (primarySerial.available() == 0) { }
      break;
    default:
      break;
  }
}

// One CRC32 frame arriving on the wire: 2-byte length header, then `sent` payload bytes (the CRC is assumed valid).
static void w11ReceiveFrame(W11Ecu &e, uint16_t headerLen, const uint8_t *payload, uint32_t sent, bool m52) {
  e.serialPayloadLength = headerLen;
  if (m52 && ((headerLen == 0U) || ((uint32_t)headerLen > W11_BUF))) {
    e.rxFlushed = true;                                              // flushRXbuffer(); sendReturnCodeMsg(SERIAL_RC_RANGE_ERR)
    e.rc = W11_RC_RANGE;
    return;
  }
  e.serialBytesRxTx = 0U;
  e.receiving = true;
  for (uint32_t i = 0; (i < sent) && (e.serialBytesRxTx < (uint32_t)e.serialPayloadLength); i++) {
    e.mem[e.serialBytesRxTx] = payload[i];
    e.serialBytesRxTx++;
  }
  if (e.serialBytesRxTx == (uint32_t)e.serialPayloadLength) {         // CRC matches -> processSerialCommand()
    e.receiving = false;
    w11Process(e, m52);
  }
}

static std::vector<uint8_t> w11PageFrame(char cmd, uint8_t page, uint16_t offset, uint16_t length, uint32_t dataBytes) {
  std::vector<uint8_t> f;
  f.push_back((uint8_t)cmd); f.push_back(0U); f.push_back(page);
  f.push_back((uint8_t)(offset & 0xFFU)); f.push_back((uint8_t)(offset >> 8U));
  f.push_back((uint8_t)(length & 0xFFU)); f.push_back((uint8_t)(length >> 8U));
  for (uint32_t i = 0; i < dataBytes; i++) { f.push_back((uint8_t)(0xA0U + (i % 31U))); }
  return f;
}
static std::vector<uint8_t> w11CalFrame(uint8_t cal, uint16_t offset, uint16_t length, uint32_t dataBytes) {
  std::vector<uint8_t> f;
  f.push_back((uint8_t)'t'); f.push_back(0U); f.push_back(cal);
  f.push_back((uint8_t)(offset >> 8U)); f.push_back((uint8_t)(offset & 0xFFU));
  f.push_back((uint8_t)(length >> 8U)); f.push_back((uint8_t)(length & 0xFFU));
  for (uint32_t i = 0; i < dataBytes; i++) { f.push_back((uint8_t)(0x40U + (i % 29U))); }
  return f;
}
static void w11Send(W11Ecu &e, const std::vector<uint8_t> &f, bool m52) {
  M52_REQUIRE(f.size() <= 0xFFFFU);
  w11ReceiveFrame(e, (uint16_t)f.size(), f.empty() ? NULL : &f[0], (uint32_t)f.size(), m52);
}

// --- W11-T2: frame header (F1) -----------------------------------------------------------------------
static void testW11FrameHeader() {
  static W11Ecu e;
  static uint8_t wire[65535];
  for (size_t i = 0; i < sizeof(wire); i++) { wire[i] = (uint8_t)(0x51U + (i % 5U)); }
  wire[0] = (uint8_t)'Z';                                            // not a command the model executes
  const uint16_t lens[9] = { 0U, 1U, 7U, 263U, 264U, 265U, 1000U, 0x7200U, 65535U };
  for (int i = 0; i < 9; i++) {
    const bool valid = (lens[i] >= 1U) && (lens[i] <= 264U);
    w11Reset(e);
    w11ReceiveFrame(e, lens[i], wire, lens[i], true);
    M52_REQUIRE(w11CanariesIntact(e));                               // W11-I1: nothing outside serialPayload[0..263]
    if (valid) {
      M52_REQUIRE(e.commandsRun == 1U && !e.rxFlushed && e.serialBytesRxTx == lens[i]);
      for (uint32_t k = 0; k < lens[i]; k++) { M52_REQUIRE(e.mem[k] == wire[k]); }
    } else {
      M52_REQUIRE(e.rc == W11_RC_RANGE && e.rxFlushed && !e.receiving && e.commandsRun == 0U);
      for (uint32_t k = 0; k < W11_BUF; k++) { M52_REQUIRE(e.mem[k] == (uint8_t)(0x30U + (k % 7U))); }   // buffer untouched
    }
    // HEAD ec7fb42 / upstream: 265 already writes the first byte after the buffer; 0x7200 and 65535 run far beyond it.
    w11Reset(e);
    w11ReceiveFrame(e, lens[i], wire, lens[i], false);
    M52_REQUIRE(w11CanariesIntact(e) == (lens[i] <= 264U));
    if (lens[i] > 264U) { M52_REQUIRE(e.mem[264] == wire[264] && e.mem[lens[i] - 1U] == wire[lens[i] - 1U]); }
  }
  // Empty frame: upstream re-executes whatever command is still in the buffer (here an 'M' that writes 4 bytes again).
  for (int fork = 0; fork <= 1; fork++) {
    w11Reset(e);
    w11Send(e, w11PageFrame('M', 2, 10, 4, 4), fork == 1);
    M52_REQUIRE(e.rc == W11_RC_OK && e.commandsRun == 1U && e.pageWrites == 4U);
    e.pages[2][10] = 0x00U;                                          // e.g. changed by another client in the meantime
    e.rc = W11_RC_NONE;
    w11ReceiveFrame(e, 0U, NULL, 0U, fork == 1);
    if (fork == 1) {
      M52_REQUIRE(e.rc == W11_RC_RANGE && e.commandsRun == 1U && e.pageWrites == 4U && e.pages[2][10] == 0x00U);
    } else {
      M52_REQUIRE(e.commandsRun == 2U && e.pageWrites == 8U && e.pages[2][10] == 0xA0U);   // replayed
    }
  }
}

// --- W11-T2: 'p' (F2) ---------------------------------------------------------------------------------
static void w11CheckPageRead(W11Ecu &e, uint8_t page, uint16_t offset, uint16_t length, uint32_t frameBytes) {
  const bool expectAccept = (frameBytes >= 7U) && (page < 16U) &&
                            (((uint32_t)offset + (uint32_t)length) <= (uint32_t)W11_PAGE_SIZES[(page < 16U) ? page : 0U]) &&
                            (length <= 263U);
  std::vector<uint8_t> f = w11PageFrame('p', page, offset, length, 0U);
  f.resize(frameBytes);                                              // truncated frames carry fewer than 7 bytes
  w11Reset(e);
  static W11Ecu before;
  w11ReceiveFrame(e, (uint16_t)f.size(), &f[0], (uint32_t)f.size(), true);
  M52_REQUIRE(w11CanariesIntact(e) && e.pageWrites == 0U && e.pageWritesOutside == 0U && e.staleReads == 0U);
  if (expectAccept) {
    M52_REQUIRE(e.rc == W11_RC_OK && e.txLen == ((uint32_t)length + 1U) && e.txLen <= W11_BUF && e.mem[0] == W11_RC_OK);
    for (uint16_t i = 0; i < length; i++) { M52_REQUIRE(e.mem[1U + i] == (uint8_t)((page * 16U) + ((uint32_t)(offset + i) % 13U))); }
  } else {
    M52_REQUIRE(e.rc == W11_RC_RANGE && e.txLen == 0U);
    w11Reset(before);
    for (uint32_t k = 0; k < frameBytes; k++) { before.mem[k] = f[k]; }
    M52_REQUIRE(std::memcmp(e.mem, before.mem, W11_BUF) == 0);       // only the received frame is in the buffer
  }
}

static void testW11PageRead() {
  static W11Ecu e;
  // Spec list.
  w11CheckPageRead(e, 2, 0, 64, 7);            // Co-Pilot block
  w11CheckPageRead(e, 16, 0, 1, 7);            // page 16
  w11CheckPageRead(e, 255, 0, 1, 7);           // page 255
  w11CheckPageRead(e, 2, 280, 8, 7);           // offset + len == size
  w11CheckPageRead(e, 2, 281, 8, 7);           // size + 1
  w11CheckPageRead(e, 8, 0, 263, 7);           // largest reply that fits (264 B)
  w11CheckPageRead(e, 8, 0, 264, 7);           // reply would need 265 B
  w11CheckPageRead(e, 2, 0xFFFFU, 2, 7);       // 16-bit sum wraps to 1
  w11CheckPageRead(e, 2, 0, 4, 6);             // header fields missing
  w11CheckPageRead(e, 2, 0, 4, 1);
  uint32_t accepted = 0;
  uint32_t rejected = 0;
  const uint16_t offs[9] = { 0U, 1U, 100U, 127U, 128U, 287U, 288U, 0x8000U, 0xFFFFU };
  const uint16_t lens[12] = { 0U, 1U, 2U, 64U, 128U, 129U, 263U, 264U, 288U, 384U, 0x8000U, 0xFFFFU };
  for (uint32_t page = 0; page < 256U; page++) {
    if ((page > 17U) && (page < 250U)) { continue; }
    for (int oi = 0; oi < 9; oi++) {
      for (int li = 0; li < 12; li++) {
        w11CheckPageRead(e, (uint8_t)page, offs[oi], lens[li], 7);
        if (e.rc == W11_RC_OK) { accepted++; } else { rejected++; }
      }
    }
  }
  M52_REQUIRE(accepted > 150U && rejected > 1500U);
  // HEAD: page 2, length 300 -> 301 B written into a 264 B buffer; offset 0xFFFF + 2 accepted.
  w11Reset(e);
  w11Send(e, w11PageFrame('p', 2, 0, 300, 0), false);
  M52_REQUIRE(!w11CanariesIntact(e) && e.txLen == 301U);
}

// --- W11-T2: 'M' (F3) ---------------------------------------------------------------------------------
static void w11CheckPageWrite(W11Ecu &e, uint8_t page, uint16_t offset, uint16_t length, uint32_t dataBytes, uint32_t frameBytes) {
  std::vector<uint8_t> f = w11PageFrame('M', page, offset, length, dataBytes);
  if (frameBytes != 0U) { f.resize(frameBytes); }
  const uint32_t n = (uint32_t)f.size();
  const bool headerOk = (n >= 7U) && (page < 16U) && (((uint32_t)length + 7U) <= n);
  const bool expectWrite = headerOk && (((uint32_t)offset + (uint32_t)length) <= (uint32_t)W11_PAGE_SIZES[(page < 16U) ? page : 0U]);
  w11Reset(e);
  static W11Ecu ref;
  w11Reset(ref);
  w11ReceiveFrame(e, (uint16_t)n, &f[0], n, true);
  M52_REQUIRE(w11CanariesIntact(e) && e.pageWritesOutside == 0U && e.staleReads == 0U);   // W11-I2
  if (expectWrite) {
    M52_REQUIRE(e.rc == W11_RC_OK && e.pageWrites == length);
    for (uint16_t i = 0; i < length; i++) { ref.pages[page][offset + i] = f[7U + i]; }
  } else {
    M52_REQUIRE(e.rc == W11_RC_RANGE && e.pageWrites == 0U);
  }
  M52_REQUIRE(std::memcmp(e.pages, ref.pages, sizeof(e.pages)) == 0);   // exactly the requested bytes, nothing else
}

static void testW11PageWrite() {
  static W11Ecu e;
  w11CheckPageWrite(e, 2, 0, 64, 64, 0);       // Co-Pilot block
  w11CheckPageWrite(e, 2, 284, 4, 4, 0);       // ends exactly at the page size
  w11CheckPageWrite(e, 2, 285, 4, 4, 0);       // one past
  w11CheckPageWrite(e, 2, 0, 100, 4, 0);       // header says 100, only 4 data bytes received
  w11CheckPageWrite(e, 2, 0, 5, 4, 0);         // one byte short
  w11CheckPageWrite(e, 8, 0, 257, 257, 0);     // largest frame (264 B)
  w11CheckPageWrite(e, 8, 100, 257, 257, 0);
  w11CheckPageWrite(e, 16, 0, 4, 4, 0);        // page 16
  w11CheckPageWrite(e, 255, 0, 4, 4, 0);
  w11CheckPageWrite(e, 2, 0xFFFFU, 2, 2, 0);   // 16-bit sum wraps to 1
  w11CheckPageWrite(e, 2, 0xFF00U, 0x0100U, 0x0100U, 0);   // wraps to 0
  w11CheckPageWrite(e, 2, 0, 0, 0, 0);         // empty write: accepted, writes nothing
  w11CheckPageWrite(e, 2, 0, 4, 4, 6);         // truncated header
  w11CheckPageWrite(e, 2, 0, 4, 4, 1);
  const uint16_t offs[8] = { 0U, 1U, 127U, 128U, 255U, 287U, 288U, 0xFFF0U };
  const uint16_t lens[9] = { 0U, 1U, 16U, 64U, 128U, 255U, 257U, 300U, 0xFFFFU };
  uint32_t wrote = 0;
  for (uint32_t page = 0; page < 20U; page++) {
    for (int oi = 0; oi < 8; oi++) {
      for (int li = 0; li < 9; li++) {
        for (int data = 0; data < 3; data++) {                       // exactly the declared data, one byte short, max frame
          const uint32_t declared = lens[li];
          const uint32_t dataBytes = (data == 0) ? ((declared <= 257U) ? declared : 257U) : ((data == 1) ? ((declared > 0U) ? ((declared <= 258U) ? (declared - 1U) : 257U) : 0U) : 257U);
          w11CheckPageWrite(e, (uint8_t)page, offs[oi], lens[li], dataBytes, 0);
          if (e.pageWrites > 0U) { wrote++; }
        }
      }
    }
  }
  M52_REQUIRE(wrote > 300U);

  // HEAD ec7fb42: (1) declared length larger than the data received -> stale bytes of an earlier frame go into the table;
  //               (2) 16-bit sum: offset 0xFFFF + 2 wraps to 1 <= size -> byte 0 of the page is overwritten.
  w11Reset(e);
  w11Send(e, w11PageFrame('M', 2, 0, 100, 4), false);
  M52_REQUIRE(e.rc == W11_RC_OK && e.pageWrites == 100U && e.staleReads == 96U);
  w11Reset(e);
  w11Send(e, w11PageFrame('M', 2, 0xFFFFU, 2, 2), false);
  M52_REQUIRE(e.rc == W11_RC_OK && e.pageWrites == 1U && e.pages[2][0] == 0xA1U);
}

// --- W11-T2: 't' (F4) and 'U' (F5) ----------------------------------------------------------------------
static void w11CheckCal(W11Ecu &e, uint8_t cal, uint16_t offset, uint16_t length, uint32_t dataBytes) {
  const std::vector<uint8_t> f = w11CalFrame(cal, offset, length, dataBytes);
  const uint32_t n = (uint32_t)f.size();
  const bool headerOk = (((uint32_t)length + 7U) <= n) && !((cal == W11_CAL_O2) && (((uint32_t)offset + (uint32_t)length) > 1024UL));
  w11Reset(e);
  w11ReceiveFrame(e, (uint16_t)n, &f[0], n, true);
  M52_REQUIRE(w11CanariesIntact(e) && e.staleReads == 0U && e.pageWrites == 0U);          // W11-I2
  if (!headerOk) {
    M52_REQUIRE(e.rc == W11_RC_RANGE && e.o2Stores == 0U && e.tempUpdates == 0U);
    for (int i = 0; i < 32; i++) { M52_REQUIRE(e.o2Values[i] == 0xC5U && e.o2Bins[i] == 0xC5C5U); }
  } else if (cal == W11_CAL_O2) {
    M52_REQUIRE(e.rc == W11_RC_OK && e.o2Stores == (((uint32_t)length + 31U) / 32U));
  } else if (cal <= W11_CAL_IAT) {
    M52_REQUIRE((e.rc == W11_RC_OK) == (length == 64U) && e.tempUpdates == ((length == 64U) ? 1U : 0U));
  } else {
    M52_REQUIRE(e.rc == W11_RC_RANGE);
  }
}

static void testW11CalibrationAndReset() {
  static W11Ecu e;
  // O2: TunerStudio sends 4 chunks of 256 B at offsets 0 / 256 / 512 / 768.
  w11CheckCal(e, W11_CAL_O2, 0, 256, 256);
  w11CheckCal(e, W11_CAL_O2, 768, 256, 256);
  M52_REQUIRE(e.rc == W11_RC_OK && e.o2Bins[31] == 992U);
  w11CheckCal(e, W11_CAL_O2, 769, 256, 256);   // 1025
  w11CheckCal(e, W11_CAL_O2, 2047, 256, 256);
  w11CheckCal(e, W11_CAL_O2, 2047, 1, 1);
  w11CheckCal(e, W11_CAL_O2, 0, 257, 257);     // fits the buffer and the table (index 8)
  w11CheckCal(e, W11_CAL_O2, 768, 257, 257);   // 1025
  w11CheckCal(e, W11_CAL_O2, 0, 256, 255);     // one data byte short
  w11CheckCal(e, W11_CAL_O2, 0, 1000, 10);
  w11CheckCal(e, W11_CAL_O2, 0xFFFFU, 0xFFFFU, 257);
  w11CheckCal(e, W11_CAL_O2, 1023, 1, 1);
  w11CheckCal(e, W11_CAL_O2, 1024, 0, 0);
  w11CheckCal(e, W11_CAL_O2, 1024, 1, 1);
  // IAT / CLT: exactly 64 data bytes, all of them really received.
  w11CheckCal(e, W11_CAL_IAT, 0, 64, 64);
  w11CheckCal(e, W11_CAL_CLT, 0, 64, 64);
  w11CheckCal(e, W11_CAL_IAT, 0, 64, 20);      // header says 64, 20 received (upstream used 44 stale bytes)
  w11CheckCal(e, W11_CAL_CLT, 0, 64, 0);
  w11CheckCal(e, W11_CAL_IAT, 0, 63, 63);
  w11CheckCal(e, W11_CAL_IAT, 0, 65, 65);
  w11CheckCal(e, 3, 0, 64, 64);                // unknown table
  for (uint32_t off = 0; off <= 1100U; off += 37U) {
    for (uint32_t len = 0; len <= 260U; len += 13U) {
      w11CheckCal(e, W11_CAL_O2, (uint16_t)off, (uint16_t)len, (len <= 257U) ? len : 257U);
    }
  }
  // HEAD: offset 2047 writes o2Calibration_values[63] and beyond (array of 32).
  w11Reset(e);
  w11Send(e, w11CalFrame(W11_CAL_O2, 2047, 256, 256), false);
  M52_REQUIRE(!w11CanariesIntact(e) && e.o2Values[63] != 0xC5U);
  w11Reset(e);
  w11Send(e, w11CalFrame(W11_CAL_IAT, 0, 64, 20), false);
  M52_REQUIRE(e.rc == W11_RC_OK && e.staleReads == 44U);

  // 'U' (F5): with the engine turning the M52 build answers BUSY and never reaches the blocking wait.
  const uint8_t u[1] = { (uint8_t)'U' };
  for (int fork = 0; fork <= 1; fork++) {
    for (int reset = 0; reset <= 1; reset++) {
      const uint16_t rpms[4] = { 0U, 1U, 3000U, 65535U };
      for (int ri = 0; ri < 4; ri++) {
        w11Reset(e);
        e.rpm = rpms[ri];
        e.resetControlEnabled = (reset == 1);
        w11ReceiveFrame(e, 1U, u, 1U, fork == 1);
        if ((fork == 1) && (rpms[ri] > 0U)) {
          M52_REQUIRE(e.rc == W11_RC_BUSY && !e.mainLoopBlocked);    // W11-I3
        } else {
          M52_REQUIRE(e.rc == W11_RC_NONE && e.mainLoopBlocked == (reset == 1));   // upstream behaviour (engine stopped)
        }
      }
    }
  }
}

// --- W11-I1 / W11-I2: fuzz ------------------------------------------------------------------------------
static void testW11FrameFuzz() {
  static W11Ecu e;
  static uint8_t wire[65535];
  uint32_t rng = 0x11C0FFEEUL;
  uint32_t ok = 0;
  uint32_t range = 0;
  uint32_t headerRejected = 0;
  w11Reset(e);
  for (int n = 0; n < 60000; n++) {
    uint32_t r = w9Rng(rng);
    static const char cmds[6] = { 'p', 'M', 't', 'U', 'r', 'Z' };
    uint16_t headerLen;
    for (uint32_t i = 0; i < 300U; i++) { wire[i] = (uint8_t)(w9Rng(rng) >> 9); }
    if ((r & 3U) == 0U) {
      // Hostile frame: arbitrary header length (0, just above the buffer, huge) and arbitrary fields.
      const uint32_t sel = (r >> 2) & 3U;
      if (sel == 0U) { headerLen = 0U; }
      else if (sel == 1U) { headerLen = (uint16_t)(265U + ((r >> 8) % 4U)); }
      else if (sel == 2U) { headerLen = (uint16_t)(r >> 8); }
      else { headerLen = (uint16_t)(1U + ((r >> 8) % 264U)); }
      wire[0] = (uint8_t)cmds[(r >> 4) % 6U];
    } else {
      // Structured frame around the real limits (page 0..17, offsets up to size + 2, data sometimes one byte short).
      const char cmd = cmds[(r >> 2) % 6U];
      wire[0] = (uint8_t)cmd;
      wire[1] = 0U;
      const uint32_t r2 = w9Rng(rng);
      if (cmd == 't') {
        const uint8_t cal = (uint8_t)(r2 % 4U);
        const uint16_t off = (uint16_t)((((r2 >> 2) % 5U) * 256U) + (((r2 >> 5) & 7U) == 0U ? 1U : 0U));
        const uint16_t len = (uint16_t)((((r2 >> 8) & 1U) != 0U) ? 256U : 64U);
        wire[2] = cal; wire[3] = (uint8_t)(off >> 8U); wire[4] = (uint8_t)(off & 0xFFU); wire[5] = (uint8_t)(len >> 8U); wire[6] = (uint8_t)(len & 0xFFU);
        headerLen = (uint16_t)(7U + len - ((((r2 >> 9) & 7U) == 0U) ? 1U : 0U));
      } else if ((cmd == 'p') || (cmd == 'M')) {
        const uint8_t page = (uint8_t)(r2 % 18U);
        const uint32_t size = (page < 16U) ? W11_PAGE_SIZES[page] : 300U;
        const uint16_t off = (uint16_t)((r2 >> 5) % (size + 3U));
        const uint16_t len = (uint16_t)((r2 >> 15) % 80U);
        wire[2] = page; wire[3] = (uint8_t)(off & 0xFFU); wire[4] = (uint8_t)(off >> 8U); wire[5] = (uint8_t)(len & 0xFFU); wire[6] = (uint8_t)(len >> 8U);
        if (cmd == 'p') { headerLen = 7U; }
        else { headerLen = (uint16_t)(7U + len - (((((r2 >> 22) & 7U) == 0U) && (len > 0U)) ? 1U : 0U)); }
      } else {
        headerLen = (uint16_t)(1U + (r2 % 10U));
      }
    }
    const uint32_t sent = headerLen;                                 // the host really sends what it announced
    r = w9Rng(rng);
    // Keep page and calibration state across frames (reset only the per-frame counters).
    e.rc = W11_RC_NONE; e.txLen = 0U; e.rxFlushed = false;
    const uint32_t outsideBefore = e.pageWritesOutside;
    e.rpm = (uint16_t)(r >> 16);
    e.resetControlEnabled = true;
    e.mainLoopBlocked = false;
    w11ReceiveFrame(e, headerLen, wire, sent, true);
    M52_REQUIRE(e.pageWritesOutside == outsideBefore && e.staleReads == 0U && e.txLen <= W11_BUF);
    if ((e.rpm > 0U) && (wire[0] == (uint8_t)'U') && (headerLen >= 1U) && (headerLen <= 264U)) { M52_REQUIRE(!e.mainLoopBlocked && e.rc == W11_RC_BUSY); }
    if ((headerLen == 0U) || (headerLen > 264U)) { headerRejected++; M52_REQUIRE(e.rc == W11_RC_RANGE); }
    else if (e.rc == W11_RC_OK) { ok++; }
    else if (e.rc == W11_RC_RANGE) { range++; }
    if ((n % 500) == 499) { M52_REQUIRE(w11CanariesIntact(e)); }
  }
  M52_REQUIRE(w11CanariesIntact(e));
  if (std::getenv("M52_W11_STATS") != NULL) { std::fprintf(stderr, "w11 fuzz ok=%u range=%u hdr=%u\n", (unsigned)ok, (unsigned)range, (unsigned)headerRejected); }
  M52_REQUIRE(ok > 8000U && range > 10000U && headerRejected > 5000U);
}

// --- W11-T1: the six blocks, exactly, with their upstream #else branches --------------------------------
static void testW11FirmwareSourceGuards() {
  const std::string comms = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/comms.cpp");
  // F1 - receive header
  M52_REQUIRE(countOccurrences(comms,
    "serialReceiveStartTime=millis();"
    "#ifdefined(M52_ADV_FORK)serialPayloadLength=0U;serialBytesRxTx=0U;serialStatusFlag=SERIAL_RECEIVE_INPROGRESS;"
    "#elseserialPayloadLength=readSerialIntegralTimeout<uint16_t>();if(!isRxTimeout()){serialBytesRxTx=0U;serialStatusFlag=SERIAL_RECEIVE_INPROGRESS;}#endif}}"
    "while((primarySerial.available()>0)&&(serialStatusFlag==SERIAL_RECEIVE_INPROGRESS)){"
    "#ifdefined(M52_ADV_FORK)if(serialPayloadLength==0U){if(primarySerial.available()<(int)sizeof(serialPayloadLength)){break;}"
    "serialPayloadLength=readSerialIntegralTimeout<uint16_t>();if(isRxTimeout()){break;}"
    "if((serialPayloadLength==0U)||(serialPayloadLength>SERIAL_BUFFER_SIZE)){serialStatusFlag=SERIAL_INACTIVE;flushRXbuffer();sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);return;}}else#endif"
    "if(serialBytesRxTx<serialPayloadLength){serialPayload[serialBytesRxTx]=(byte)primarySerial.read();++serialBytesRxTx;}"
    "else{#ifdefined(M52_ADV_FORK)if(primarySerial.available()<(int)sizeof(crc_t)){break;}#endif"
    "uint32_tincomingCrc=readSerialIntegralTimeout<uint32_t>();serialStatusFlag=SERIAL_INACTIVE;"
    "if(!isRxTimeout()){if(incomingCrc==CRC32_serial.crc32(serialPayload,serialPayloadLength)){processSerialCommand();"
    "BIT_CLEAR(currentStatus.status4,BIT_STATUS4_ALLOW_LEGACY_COMMS);}else{sendReturnCodeMsg(SERIAL_RC_CRC_ERR);flushRXbuffer();}}"
    "#ifdefined(M52_ADV_FORK)else{flushRXbuffer();sendReturnCodeMsg(SERIAL_RC_TIMEOUT);}#endif}}") == 1U);
  M52_REQUIRE(countOccurrences(comms, "serialPayload[serialBytesRxTx]=") == 1U);       // the only store of received bytes
  // F2 - 'p'
  M52_REQUIRE(countOccurrences(comms,
    "case'p':{uint16_tlength=word(serialPayload[6],serialPayload[5]);"
    "#ifdefined(M52_ADV_FORK)"
    "constuint16_tm52Offset=word(serialPayload[4],serialPayload[3]);"
    "if((serialPayloadLength<7U)||(serialPayload[2]>=getPageCount())||"
    "(((uint32_t)m52Offset+(uint32_t)length)>(uint32_t)getPageSize(serialPayload[2]))||"
    "(((uint32_t)length+1U)>(uint32_t)SERIAL_BUFFER_SIZE)){sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);break;}"
    "#endif"
    "serialPayload[0]=SERIAL_RC_OK;"
    "loadPageValuesToBuffer(serialPayload[2],word(serialPayload[4],serialPayload[3]),&serialPayload[1],length);"
    "sendSerialPayloadNonBlocking(length+1U);break;}") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "staticvoidloadPageValuesToBuffer(uint8_tpageNum,uint16_toffset,byte*buffer,uint16_tlength){"
    "for(uint16_ti=0;i<length;i++){buffer[i]=getPageValue(pageNum,offset+i);}}") == 1U);
  M52_REQUIRE(countOccurrences(comms, "loadPageValuesToBuffer(") == 2U);
  // F3 - 'M' + updatePageValues()
  M52_REQUIRE(countOccurrences(comms,
    "case'M':{"
    "#ifdefined(M52_ADV_FORK)"
    "constuint16_tm52Len=word(serialPayload[6],serialPayload[5]);"
    "if((serialPayloadLength<7U)||(serialPayload[2]>=getPageCount())||(((uint32_t)m52Len+7U)>(uint32_t)serialPayloadLength))"
    "{sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);break;}"
    "#endif"
    "if(updatePageValues(serialPayload[2],word(serialPayload[4],serialPayload[3]),&serialPayload[7],word(serialPayload[6],serialPayload[5])))"
    "{sendReturnCodeMsg(SERIAL_RC_OK);}else{sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);}break;}") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "staticboolupdatePageValues(uint8_tpageNum,uint16_toffset,constbyte*buffer,uint16_tlength){"
    "#ifdefined(M52_ADV_FORK)"
    "if(((uint32_t)offset+(uint32_t)length)<=(uint32_t)getPageSize(pageNum))"
    "#else"
    "if((offset+length)<=getPageSize(pageNum))"
    "#endif"
    "{for(uint16_ti=0;i<length;i++){setPageValue(pageNum,(offset+i),buffer[i]);}") == 1U);
  M52_REQUIRE(countOccurrences(comms, "updatePageValues(") == 2U && countOccurrences(comms, "setPageValue(") == 1U);
  // F4 - 't'
  M52_REQUIRE(countOccurrences(comms,
    "case't':{uint8_tcmd=serialPayload[2];uint16_toffset=word(serialPayload[3],serialPayload[4]);"
    "uint16_tcalibrationLength=word(serialPayload[5],serialPayload[6]);"
    "#ifdefined(M52_ADV_FORK)"
    "if((serialPayloadLength<7U)||(((uint32_t)calibrationLength+7U)>(uint32_t)serialPayloadLength)||"
    "((cmd==O2_CALIBRATION_PAGE)&&(((uint32_t)offset+(uint32_t)calibrationLength)>1024UL))||"
    "((currentStatus.battery10>=15U)&&(currentStatus.battery10<108U)))"
    "{sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);break;}"
    "#endif"
    "if(cmd==O2_CALIBRATION_PAGE){loadO2CalibrationChunk(offset,calibrationLength);sendReturnCodeMsg(SERIAL_RC_OK);primarySerial.flush();}"
    "elseif(cmd==IAT_CALIBRATION_PAGE){processTemperatureCalibrationTableUpdate(calibrationLength,IAT_CALIBRATION_PAGE,iatCalibration_values,iatCalibration_bins);}"
    "elseif(cmd==CLT_CALIBRATION_PAGE){processTemperatureCalibrationTableUpdate(calibrationLength,CLT_CALIBRATION_PAGE,cltCalibration_values,cltCalibration_bins);}"
    "else{sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);}break;}") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "for(uint16_tx=0;x<chunkSize;++x,++offset){if((x%32U)==0U){o2Calibration_values[offset/32U]=serialPayload[x+7U];"
    "o2Calibration_bins[offset/32U]=offset;}") == 1U);
  M52_REQUIRE(countOccurrences(comms,
    "if(calibrationLength==64U){for(uint16_tx=0;x<32U;x++){values[x]=toTemperature(serialPayload[(2U*x)+7U],serialPayload[(2U*x)+8U]);") == 1U);
  M52_REQUIRE(countOccurrences(comms, "loadO2CalibrationChunk(") == 2U && countOccurrences(comms, "processTemperatureCalibrationTableUpdate(") == 3U);
  // F5 - 'U'
  M52_REQUIRE(countOccurrences(comms,
    "case'U':"
    "#ifdefined(M52_ADV_FORK)"
    "if(currentStatus.RPM>0U){sendReturnCodeMsg(SERIAL_RC_BUSY_ERR);break;}"
    "#endif"
    "if(resetControl!=RESET_CONTROL_DISABLED){") == 1U);
  M52_REQUIRE(countOccurrences(comms, "while(primarySerial.available()==0){}") == 1U);
  M52_REQUIRE(countOccurrences(comms, "staticconstexprbyteSERIAL_RC_BUSY_ERR=0x85U;") == 1U);
  // Constants the model uses.
  const std::string glob = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/globals.h");
  M52_REQUIRE(countOccurrences(glob, "#defineO2_CALIBRATION_PAGE2U#defineIAT_CALIBRATION_PAGE1U#defineCLT_CALIBRATION_PAGE0U") == 1U);
  M52_REQUIRE(countOccurrences(glob, "externuint16_to2Calibration_bins[32];externuint8_to2Calibration_values[32];") == 1U);
  const std::string pages = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/pages.cpp");
  const std::vector<long> sizes = w10ParseInitialiser(pages, "constexprconstuint16_tPROGMEMini_page_sizes[]=");
  M52_REQUIRE(sizes.size() == 16U);
  for (size_t i = 0; i < 16U; i++) { M52_REQUIRE(sizes[i] == (long)W11_PAGE_SIZES[i]); }
  M52_REQUIRE(countOccurrences(pages, "uint8_tgetPageCount(void){return_countof(ini_page_sizes);}"
                                      "uint16_tgetPageSize(bytepageNum){returnpgm_read_word(&(ini_page_sizes[pageNum]));}") == 1U);
  // F6 - ProgrammableIOGetData(): low byte first (it is the low byte that samples freeRAM, Wave 9).
  const std::string util = readFirmwareSourceStripped("speeduino-m52-adv/speeduino/utilities.cpp");
  M52_REQUIRE(countOccurrences(util,
    "int16_tProgrammableIOGetData(uint16_tindex){int16_tresult;if(index<LOG_ENTRY_SIZE){if(is2ByteEntry(index)){"
    "#ifdefined(M52_ADV_FORK)"
    "constuint8_tm52Lo=getTSLogEntry(index);constuint8_tm52Hi=getTSLogEntry(index+1U);result=word(m52Hi,m52Lo);"
    "#else"
    "result=word(getTSLogEntry(index+1),getTSLogEntry(index));"
    "#endif"
    "}else{result=getTSLogEntry(index);}") == 1U);
  // Same order on the Wave 9 pair model: low (28) first always yields the fresh sample, high first can tear.
  uint16_t st = 0x0105U;                                              // previous sample 261
  w9FreeRamLoad(250, 250, 250);
  const uint8_t lo = w9LogEntry(st, 28, true);
  const uint8_t hi = w9LogEntry(st, 29, true);
  M52_REQUIRE(w11Word(hi, lo) == 250U);
  st = 0x0105U;
  w9FreeRamLoad(250, 250, 250);
  const uint8_t hiFirst = w9LogEntry(st, 29, true);
  const uint8_t loSecond = w9LogEntry(st, 28, true);
  M52_REQUIRE(w11Word(hiFirst, loSecond) == 506U);                    // stale high byte + fresh low byte (the F6 hazard)
}

// --- W11-T3: the AVR suite drives the firmware's own serialReceive() through pPrimarySerial (run by Gate 4) ---
static void testW11AvrSuiteGuards() {
  const std::string avr = readFirmwareSourceStripped("speeduino-m52-adv/test/test_m52_integration/test_m52_integration.cpp");
  const char *cases[3] = { "test_m52i_W11_frame_header", "test_m52i_W11_page_read_write", "test_m52i_W11_calibration_and_reset" };
  for (int i = 0; i < 3; i++) {
    const std::string name(cases[i]);
    M52_REQUIRE(countOccurrences(avr, "RUN_TEST_P(" + name + ");") == 1U);
    M52_REQUIRE(countOccurrences(avr, "staticvoid" + name + "(void)") == 1U);
  }
  // Last in the list (they repaint page 2), after the stack measurement of Wave 10.
  M52_REQUIRE(countOccurrences(avr, "RUN_TEST_P(test_m52i_I10_loop_stack);RUN_TEST_P(test_m52i_W11_frame_header);"
                                    "RUN_TEST_P(test_m52i_W11_page_read_write);RUN_TEST_P(test_m52i_W11_calibration_and_reset);"
                                    "RUN_TEST_P(test_m52i_V31_serial_never_waits);RUN_TEST_P(test_m52i_V31_legacy_reset_guard);"
                                    "RUN_TEST_P(test_m52i_V31_itb_off_clears_telemetry);RUN_TEST_P(test_m52i_V31_linear_tps_and_coolant_esc);}}") == 1U);
  // The real receiver is what runs, on the wire object, and the wire is taken away before any assertion prints.
  M52_REQUIRE(countOccurrences(avr, "Stream*constsaved=pPrimarySerial;pPrimarySerial=&s_m52iWire;if(fromIdle){serialStatusFlag=SERIAL_INACTIVE;}"
                                    "serialReceive();for(uint8_ti=0;(i<8U)&&serialTransmitInProgress();i++){serialTransmit();}pPrimarySerial=saved;") == 1U);
  M52_REQUIRE(countOccurrences(avr, "#defineM52I_RC_OK0x00U#defineM52I_RC_TIMEOUT0x80U#defineM52I_RC_CRC_ERR0x82U#defineM52I_RC_RANGE0x84U#defineM52I_RC_BUSY0x85U") == 1U);
  M52_REQUIRE(countOccurrences(avr, "boolisRc(uint8_trc)const{returnframed()&&(txCount==7U)&&(txFirst[2]==rc);}") == 1U);
  M52_REQUIRE(countOccurrences(avr, "staticboolm52iGotRc(uint8_trc){m52iSend(true);returns_m52iWire.isRc(rc)&&m52iIdle();}") == 1U);
  // The decisive requests of each rule are still there.
  M52_REQUIRE(countOccurrences(avr, "badLen[6]PROGMEM={0U,265U,266U,1000U,0x7200U,65535U};") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('Q',0U,0U,0U,264U);") == 1U);
  M52_REQUIRE(countOccurrences(avr, "TEST_ASSERT_TRUE(m52iReadOk(2U,0U,263U));") == 2U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('p',2U,0U,264U,7U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('p',2U,281U,8U,7U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('p',16U,0U,1U,7U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('p',2U,0xFFFFU,2U,7U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('p',2U,0U,8U,3U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('M',2U,0U,9U,15U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('M',16U,0U,8U,15U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('M',2U,285U,4U,11U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReq('M',2U,0xFFFFU,2U,9U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "TEST_ASSERT_EQUAL_UINT16(sum,m52iPageSum(2U));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReqCal(O2_CALIBRATION_PAGE,769U,256U,263U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "m52iReqCal(O2_CALIBRATION_PAGE,0U,256U,262U);TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));") == 1U);
  M52_REQUIRE(countOccurrences(avr, "TEST_ASSERT_EQUAL_UINT16(calSum,calSum2);") == 1U);
  M52_REQUIRE(countOccurrences(avr, "TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_BUSY));") == 2U);
}

static void runW11ProtocolSuite() {
  testW11FrameHeader();
  std::cout << "[PASS] w11 W11-T2 (F1): frame header 0 / > 264 -> 0x84, RX flushed, nothing stored, last command not replayed; "
               "1..264 stored inside serialPayload (HEAD overflowed from 265 and replayed on 0).\n";
  testW11PageRead();
  testW11PageWrite();
  std::cout << "[PASS] w11 W11-T2 (F2/F3): 'p' / 'M' accept only page < 16, offset + length <= page size (32-bit sum), reply <= 264 B "
               "and data really received; canaries, other pages and stale bytes untouched.\n";
  testW11CalibrationAndReset();
  std::cout << "[PASS] w11 W11-T2 (F4/F5): 't' O2 offset + length <= 1024 and length <= received data (IAT / CLT too); "
               "'U' with RPM > 0 -> 0x85 without the blocking wait.\n";
  testW11FrameFuzz();
  testW11FirmwareSourceGuards();
  std::cout << "[PASS] w11 W11-T1: six M52 blocks (receive header, 'p', 'M' + updatePageValues, 't', 'U', ProgrammableIOGetData) "
               "pinned with their (uint32_t) casts and upstream #else branches; 60,000-frame fuzz: canaries intact.\n";
  testW11AvrSuiteGuards();
  std::cout << "[PASS] w11 W11-T3: AVR suite keeps its 3 comms cases (real serialReceive() through pPrimarySerial: F1-F5 on "
               "the ATmega2560 build; executed by Gate 4).\n";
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
  // FW v3.1: MAP-only fallback follows SD line (65*50/82 = 39) up to 90% baro, then ramps to 100 at MAP=baro
  assert(m52CalcITBLoad(&cfg, 65, 92, 2500, 0) == 39);
  assert(m52CalcITBLoad(&cfg, 92, 92, 2500, 0) == 100);
  // FW v3.1 m52ProcessTPSLinear: keeps linear TPS while updating mapped nlTpsPct2; slews on fault at 4 counts/read
  {
    uint8_t linSlew = m52ProcessTPSLinear(&cfg, 255, 0, 40); // latched fault -> slew 40 -> 36
    assert(linSlew == 36);
  }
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

  // 10) w03_tps_baro_sensors: TPS failsafe hold/limp, raw-gated filter, guarded external baro
  runW03TpsBaroSuite();

  // 11) w04_itb_load_axis: ITB blended load axis (fault -> MAP load, strict bins, effective band)
  // FW v3.1: m52ProcessTPSLinear keeps global TPS strictly linear while updating mapped nlTpsPct2; holds pre-debounce; slews 4/read on fault; recovers cleanly.
  {
    m52AdvInit();
    struct m52_adv_config_t lc = makeDefaultM52Cfg();
    uint8_t lin = m52ProcessTPSLinear(&lc, 230U, 10U, 0U);
    M52_REQUIRE(lin == 10U && m52State.nlTpsPct2 == 36U && !tpsFaultFlag());
    // Single bad spike before debounce -> hold previous linear TPS (10)
    uint8_t held = m52ProcessTPSLinear(&lc, 255U, 180U, 10U);
    M52_REQUIRE(held == 10U && !tpsFaultFlag());
    // 4 more bad reads latch fault; 5th read slews 10 -> 6 (4 counts/read toward M52_TPS_LIMP_PCT2=6)
    for (int i = 0; i < 4; i++) { held = m52ProcessTPSLinear(&lc, 255U, 180U, held); }
    M52_REQUIRE(tpsFaultFlag() && held == 6U);
    // Custom fallback 100 -> slews 6 -> 10 (+4/read)
    lc.tpsFailFallbackPct = 100U;
    M52_REQUIRE(m52ProcessTPSLinear(&lc, 255U, 0U, 6U) == 10U);
    // Map-only ramp clamp when baroSw=98 (>90): must start at 90% baro (90 kPa of 100)
    lc.itbBaroSwitchPct = 98U;
    M52_REQUIRE(m52CalcITBLoad(&lc, 95U, 100U, 2500U, 0U) == 75U);
    M52_REQUIRE(m52CalcITBLoad(&lc, 100U, 100U, 2500U, 0U) == 100U);
    // m52UseItbForFuel(false) clears stale itbLoad and AN_ZONE
    lc.m52AdvFlags = (uint8_t)(lc.m52AdvFlags & ~M52_FLAG_ITB_LOAD);
    m52State.itbLoad = 77U;
    m52State.statusFlags |= M52_STAT_ITB_AN_ZONE;
    M52_REQUIRE(!m52UseItbForFuel(&lc) && m52State.itbLoad == 0U && ((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) == 0U));
    // m52EgoO2RailOk: reject rail 0..3 / 1020..1023 when active; bypass when EGO_DELAY off or NULL/erased
    M52_REQUIRE(!m52EgoO2RailOk(&lc, 0U) && !m52EgoO2RailOk(&lc, 3U) && m52EgoO2RailOk(&lc, 4U) &&
                m52EgoO2RailOk(&lc, 1019U) && !m52EgoO2RailOk(&lc, 1020U) && !m52EgoO2RailOk(&lc, 1023U));
    lc.m52AdvFlags &= (uint8_t)(~M52_FLAG_EGO_DELAY);
    M52_REQUIRE(m52EgoO2RailOk(&lc, 0U) && m52EgoO2RailOk(NULL, 1023U));
    std::cout << "[PASS] fw_v3.1: m52ProcessTPSLinear isolation/hold/slew, baroSw<=90 map-only ramp, live ITB-off telemetry clear, O2 rail guard.\n";
  }
  runW04ItbLoadSuite();

  // 12) w05_charge_temp_airden: charge-temp blend (WOT never leaner than IAT, CLT ceiling, load proxy)
  runW05ChargeTempSuite();

  // 13) w06_rev_limiter_catalyst: catalyst interlock (Spark Only -> Fuel Only), upstream-transparent bypass
  runW06RevLimiterSuite();

  // 14) w07_ego_delay_corrections: EGO open loop at high load, transport-delay holdoff after DFCO
  runW07EgoSuite();

  // 15) w08_pazi88_hw_init_sram: coil idle preload, blank-EEPROM BMW PnP map, stack high-water freeRam()
  runW08HwInitSuite();

  // 16) w09_logger_abi_eeprom: single freeRam() sample per packet, 'r' bounds, .ini / snippet parity, EEPROM cold boot
  runW09LoggerAbiSuite();

  // 17) w10_simavr_full_ecu_suite: golden table for the AVR integration suite, Gate 4 env / suite / cap guards
  runW10SimavrSuite();

  // 18) w11_speeduino_crc32_protocol: firmware frame / page / calibration bounds (host model + source guards)
  runW11ProtocolSuite();

  std::cout << "\nALL v3 TESTS PASSED SUCCESSFULLY!\n";
  return 0;
}
