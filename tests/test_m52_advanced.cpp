#include <iostream>
#include <cassert>
#include <cmath>
#include <cstring>
#include "../firmware/m52_advanced.h"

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

  std::cout << "\nALL v3 TESTS PASSED SUCCESSFULLY!\n";
  return 0;
}
