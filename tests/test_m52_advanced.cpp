#include <iostream>
#include <cassert>
#include <cmath>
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
  std::cout << "\nALL v3 TESTS PASSED SUCCESSFULLY!\n";
  return 0;
}
