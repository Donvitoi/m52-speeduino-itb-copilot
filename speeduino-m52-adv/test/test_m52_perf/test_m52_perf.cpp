#include <Arduino.h>
#include <unity.h>
#include <avr/sleep.h>
#include <stdio.h>
#include "m52_advanced.h"
#include "../timer.hpp"

static struct m52_adv_config_t s_cfg;
static volatile uint32_t s_sink = 0;

static void initBenchConfig(void) {
  s_cfg.m52AdvFlags = M52_FLAG_NL_TPS | M52_FLAG_ITB_LOAD | M52_FLAG_CHARGE_TEMP |
                      M52_FLAG_XTAU | M52_FLAG_EGO_DELAY | M52_FLAG_TPS_FAILSAFE |
                      M52_FLAG_ITB_IGN_VVT | M52_FLAG_REV_HYST;

  const uint8_t rawB[8] = {  0,  4, 10, 20, 40,  80, 140, 200 };
  const uint8_t outV[8] = {  0, 16, 36, 60, 96, 140, 176, 200 };
  for (uint8_t i = 0; i < 8; i++) { s_cfg.nlTpsRawBins[i] = rawB[i]; s_cfg.nlTpsOutVals[i] = outV[i]; }

  const uint8_t rpmB[6] = {  8, 15, 25, 40, 55, 70 };
  const uint8_t swT[6]  = {  8, 12, 18, 28, 40, 54 };
  const uint8_t swL[6]  = { 50, 50, 50, 50, 50, 50 };
  for (uint8_t i = 0; i < 6; i++) {
    s_cfg.itbRpmBins[i]    = rpmB[i];
    s_cfg.itbSwitchTps[i]  = swT[i];
    s_cfg.itbSwitchLoad[i] = swL[i];
  }
  s_cfg.itbBaroSwitchPct = 90;
  s_cfg.itbBlendBand     = 4;

  const uint8_t ctRpm[6] = {  8, 14, 22, 32, 45, 65 };
  const uint8_t ctLo[6]  = { 40, 32, 24, 15,  8,  4 };
  const uint8_t ctHi[6]  = { 15, 10,  6,  3,  2,  0 };
  for (uint8_t i = 0; i < 6; i++) {
    s_cfg.ctRpmBins[i]       = ctRpm[i];
    s_cfg.ctCltWeightLow[i]  = ctLo[i];
    s_cfg.ctCltWeightHigh[i] = ctHi[i];
  }

  const uint8_t xClt[4]  = { 60, 85, 110, 130 };
  const uint8_t xFrac[4] = { 48, 36,  26,  20 };
  const uint8_t xTau[4]  = { 65, 42,  26,  18 };
  const uint8_t xRpm[4]  = {  8, 20,  40,  65 };
  const uint8_t xMult[4] = {120, 100, 75,  55 };
  for (uint8_t i = 0; i < 4; i++) {
    s_cfg.xtauCltBins[i]    = xClt[i];
    s_cfg.xtauPuddleFrac[i] = xFrac[i];
    s_cfg.xtauEvapTime[i]   = xTau[i];
    s_cfg.xtauRpmBins[i]    = xRpm[i];
    s_cfg.xtauRpmMult[i]    = xMult[i];
  }
  s_cfg.xtauMaxAddPct = 80;
  s_cfg.xtauMaxCutPct = 35;

  const uint8_t eRpm[6] = {  8, 15, 25, 35, 50, 65 };
  const uint8_t eMs[6]  = { 48, 32, 22, 16, 12, 10 };
  for (uint8_t i = 0; i < 6; i++) { s_cfg.egoDelayRpmBins[i] = eRpm[i]; s_cfg.egoDelayMs[i] = eMs[i]; }

  s_cfg.tpsFailMinAdc      = 20;
  s_cfg.tpsFailMaxAdc      = 250;
  s_cfg.tpsFailFallbackPct = 0;
  s_cfg.revSoftFine10Rpm   = 5;
  s_cfg.revHardHyst10Rpm   = 12;
}

static void emitPerf(const char *name, uint16_t iters, uint32_t total_us) {
  char buf[96];
  snprintf(buf, sizeof(buf), "M52_PERF %s iters=%u total_us=%lu", name, (unsigned)iters, (unsigned long)total_us);
  TEST_MESSAGE(buf);
}

static void test_m52_avr_functional_sanity(void) {
  TEST_ASSERT_EQUAL_UINT(94, sizeof(struct m52_adv_config_t));
  TEST_ASSERT_EQUAL_UINT(22, sizeof(struct m52_adv_state_t));

  m52AdvInit();
  TEST_ASSERT_EQUAL_UINT8(36, m52ProcessTPS(&s_cfg, 230, 10));
  TEST_ASSERT_EQUAL_UINT8(20, m52CalcITBLoad(&s_cfg, 34, 92, 800, 0));
  TEST_ASSERT_EQUAL_UINT8(50, m52CalcITBLoad(&s_cfg, 82, 92, 2500, 18));
  TEST_ASSERT_EQUAL_UINT8(100, m52CalcITBLoad(&s_cfg, 92, 92, 5500, 200));
  TEST_ASSERT_EQUAL_INT16(69, m52CalcChargeTemp(&s_cfg, 55, 90, 800, 22));
  TEST_ASSERT_EQUAL_UINT16(6650, m52GetEffectiveSoftRevLim(&s_cfg, 6600));
  TEST_ASSERT_TRUE(m52EvalHardRevCut(&s_cfg, 6800, 6800));
  TEST_ASSERT_TRUE(m52EvalHardRevCut(&s_cfg, 6700, 6800));
  TEST_ASSERT_FALSE(m52EvalHardRevCut(&s_cfg, 6680, 6800));

  m52AdvInit();
  uint16_t p0 = m52ApplyXTau(&s_cfg, 3000, 80, 2500, 1000UL);
  uint16_t p1 = m52ApplyXTau(&s_cfg, 6000, 80, 2500, 1020UL);
  TEST_ASSERT_GREATER_OR_EQUAL_UINT16(2950, p0);
  TEST_ASSERT_GREATER_THAN_UINT16(6600, p1);

  // W7-T11 (docs/specs/w07_ego_delay_corrections.md 7.2): EGO high-load inhibit + transport-delay
  // holdoff across the millis() rollover on the real 8-bit target; same numbers as the host test.
  m52AdvInit();
  TEST_ASSERT_FALSE(m52EgoHighLoadInhibit(&s_cfg, 84));
  TEST_ASSERT_TRUE(m52EgoHighLoadInhibit(&s_cfg, 85));                          // open loop from 85 % load
  TEST_ASSERT_TRUE(m52EgoHighLoadInhibit(&s_cfg, 82));                          // hysteresis
  TEST_ASSERT_TRUE(m52EgoHighLoadInhibit(&s_cfg, 81));
  TEST_ASSERT_FALSE(m52EgoHighLoadInhibit(&s_cfg, 80));                         // closed loop again at <= 80 %
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_EGO_HILOAD) == 0U);
  TEST_ASSERT_TRUE(m52EgoHoldoff(&s_cfg, 0xFFFFFFF0UL));
  TEST_ASSERT_FALSE(m52EgoStepAllowed(&s_cfg, 800, 0x00000100UL));              // 272 ms < 480 ms, across the wrap
  TEST_ASSERT_TRUE(m52EgoStepAllowed(&s_cfg, 800, 0x000001D0UL));               // 480 ms
  TEST_ASSERT_FALSE(m52EgoHoldoff(NULL, 1234UL));                               // module off: inert

  // W6-T9 (docs/specs/w06_rev_limiter_catalyst.md 7.2): catalyst interlock + rev limiter on the real
  // 8-bit target; same numbers as the host test (testW6AvrParityPoints).
  TEST_ASSERT_EQUAL_UINT8(0, m52CatalystSafeProtectType(0));                    // Off stays Off
  TEST_ASSERT_EQUAL_UINT8(2, m52CatalystSafeProtectType(1));                    // "Spark Only" -> "Fuel Only"
  TEST_ASSERT_EQUAL_UINT8(2, m52CatalystSafeProtectType(2));
  TEST_ASSERT_EQUAL_UINT8(3, m52CatalystSafeProtectType(3));
  m52AdvInit();
  TEST_ASSERT_EQUAL_UINT16(6650, m52GetEffectiveSoftRevLim(&s_cfg, 6600));
  TEST_ASSERT_FALSE(m52EvalHardRevCut(&s_cfg, 6750, 6800));
  TEST_ASSERT_TRUE(m52EvalHardRevCut(&s_cfg, 6800, 6800));                      // latch at 6800
  TEST_ASSERT_TRUE(m52EvalHardRevCut(&s_cfg, 6720, 6800));
  TEST_ASSERT_TRUE(m52EvalHardRevCut(&s_cfg, 6681, 6800));                      // still inside the 120 rpm hysteresis
  TEST_ASSERT_FALSE(m52EvalHardRevCut(&s_cfg, 6680, 6800));                     // released exactly at 6680
  TEST_ASSERT_FALSE(m52EvalHardRevCut(&s_cfg, 200, 6800));
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) == 0U);

  // W5-T13 (docs/specs/w05_charge_temp_airden.md 7.2): charge-temp blend on the real 8-bit target; same
  // numbers as the host test (testW5AvrParityPoints).
  TEST_ASSERT_EQUAL_INT16(82, m52CalcChargeTemp(&s_cfg, 66, 108, 800, 20));     // heat-soak idle: unchanged
  TEST_ASSERT_EQUAL_INT16(66, m52CalcChargeTemp(&s_cfg, 66, 108, 1500, 90));    // C1: WOT never leaner than IAT
  TEST_ASSERT_EQUAL_INT16(68, m52CalcChargeTemp(&s_cfg, 66, 108, 1500, 84));    // taper: cap 2 C at 84 % load
  TEST_ASSERT_EQUAL_INT16(60, m52CalcChargeTemp(&s_cfg, 30, 215, 800, 20));     // C3: CLT ceiling + 30 C rise cap
  TEST_ASSERT_EQUAL_INT16(44, m52CalcChargeTemp(&s_cfg, 60, 20, 800, 20));      // colder engine: rich side, not limited
  TEST_ASSERT_EQUAL_INT16(150, m52CalcChargeTemp(&s_cfg, 32767, -32768, 800, 20));   // C4: int16 extremes, no overflow
  TEST_ASSERT_EQUAL_INT16(-40, m52CalcChargeTemp(&s_cfg, -32768, 32767, 800, 20));
  TEST_ASSERT_EQUAL_UINT8(97, m52ChargeTempLoadPct(false, 0, 78, 80));          // C2: MAP / baro, not MAP kPa
  TEST_ASSERT_EQUAL_UINT8(100, m52ChargeTempLoadPct(true, 150, 78, 80));
  TEST_ASSERT_EQUAL_UINT8(100, m52ChargeTempLoadPct(false, 0, 700, 100));       // MAP clamp before the 16-bit x100
  TEST_ASSERT_EQUAL_UINT8(100, m52ChargeTempLoadPct(false, 0, 1000, 255));

  // W4-T12 (docs/specs/w04_itb_load_axis.md 7.2): ITB load axis on the real 8-bit target; same numbers
  // as the host test (testW4AvrParityPoints).
  {
    struct m52_adv_config_t c = s_cfg;                      // L2: swTps 190 + band 40 -> band clamped to 10
    for (uint8_t i = 0; i < 6U; i++) { c.itbSwitchTps[i] = 190U; }
    c.itbBlendBand = 40U;
    TEST_ASSERT_EQUAL_UINT8(100, m52CalcITBLoad(&c, 92, 92, 5500, 200));
    TEST_ASSERT_EQUAL_UINT8(62, m52CalcITBLoad(&c, 40, 92, 5500, 195));
    TEST_ASSERT_EQUAL_UINT8(24, m52CalcITBLoad(&c, 40, 92, 5500, 180));

    c = s_cfg;                                              // L3: internal bin inversion -> MAP-only load, 50 % switch load
    const uint8_t invBins[6] = { 8, 15, 12, 25, 40, 70 };
    for (uint8_t i = 0; i < 6U; i++) { c.itbRpmBins[i] = invBins[i]; c.itbSwitchLoad[i] = 30U; }
    TEST_ASSERT_TRUE(m52UseItbForFuel(&c));
    TEST_ASSERT_EQUAL_UINT8(28, m52CalcITBLoad(&c, 46, 92, 2500, 30));
    TEST_ASSERT_EQUAL_UINT8(75, m52CalcITBLoad(&c, 87, 92, 2500, 30));
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) == 0U);

    // v3.1: latched TPS fault. Same load as the healthy sensor at closed throttle up to 90 % of baro (82 kPa), then a
    // ramp to 100 % at MAP = baro; the (synthetic) TPS is ignored.
    c = s_cfg;
    c.itbSwitchLoad[0] = 40U;                               // 800 rpm: 40 %, 1500 rpm and above: 50 %
    TEST_ASSERT_EQUAL_UINT8(27, m52CalcITBLoad(&c, 45, 92, 2500, 0));
    m52State.statusFlags |= M52_STAT_TPS_FAULT;
    TEST_ASSERT_EQUAL_UINT8(27, m52CalcITBLoad(&c, 45, 92, 2500, 200));
    TEST_ASSERT_EQUAL_UINT8(21, m52CalcITBLoad(&c, 45, 92, 800, 200));
    TEST_ASSERT_EQUAL_UINT8(50, m52CalcITBLoad(&c, 82, 92, 2500, 0));
    TEST_ASSERT_EQUAL_UINT8(75, m52CalcITBLoad(&c, 87, 92, 2500, 0));
    TEST_ASSERT_EQUAL_UINT8(95, m52CalcITBLoad(&c, 91, 92, 2500, 0));
    TEST_ASSERT_EQUAL_UINT8(100, m52CalcITBLoad(&c, 92, 92, 2500, 0));
    TEST_ASSERT_EQUAL_UINT8(100, m52CalcITBLoad(&c, 65535U, 65535U, 2500, 0));
    TEST_ASSERT_EQUAL_UINT8(75, m52CalcITBLoad(&c, 62258U, 65535U, 2500, 0));   // 32-bit ramp product
    TEST_ASSERT_EQUAL_UINT8(90, m52CalcITBLoad(&c, 90, 92, 5500, 0));
    c.itbBaroSwitchPct = 98U;                               // the ramp starts at 90 % of baro at the latest
    TEST_ASSERT_EQUAL_UINT8(90, m52CalcITBLoad(&c, 90, 92, 5500, 0));
    c.itbBaroSwitchPct = 100U;
    TEST_ASSERT_EQUAL_UINT8(90, m52CalcITBLoad(&c, 90, 92, 5500, 0));
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) == 0U);
    m52State.statusFlags &= (uint8_t)(~M52_STAT_TPS_FAULT);
    TEST_ASSERT_EQUAL_UINT8(48, m52CalcITBLoad(&c, 90, 92, 5500, 0));          // working sensor: the setting counts in full

    c = s_cfg;                                              // widest blend (width 200) + 16/32-bit MAP branches
    for (uint8_t i = 0; i < 6U; i++) { c.itbSwitchTps[i] = 100U; }
    c.itbBlendBand = 100U;
    TEST_ASSERT_EQUAL_UINT8(98, m52CalcITBLoad(&c, 30, 100, 3000, 199));
    TEST_ASSERT_EQUAL_UINT8(33, m52CalcITBLoad(&c, 30, 100, 3000, 101));
    TEST_ASSERT_EQUAL_UINT8(41, m52CalcITBLoad(&c, 700, 1000, 3000, 50));
    TEST_ASSERT_EQUAL_UINT8(46, m52CalcITBLoad(&c, 800, 1000, 3000, 50));
  }

  // W3-T18 (docs/specs/w03_tps_baro_sensors.md 7.2): TPS failsafe hold -> limp -> recovery on the
  // real 8-bit target; same numbers as the host test (testW3AvrParitySequence).
  m52AdvInit();
  for (uint8_t i = 0; i < 3U; i++) { TEST_ASSERT_EQUAL_UINT8(0, m52ProcessTPS(&s_cfg, 240, 0)); }
  for (uint8_t i = 0; i < 4U; i++) {                       // short to GND on the inverted sensor: hold
    TEST_ASSERT_EQUAL_UINT8(0, m52ProcessTPS(&s_cfg, 0, 200));
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0U);
  }
  TEST_ASSERT_EQUAL_UINT8(1, m52ProcessTPS(&s_cfg, 0, 200)); // 5th bad sample latches, 1 count/read slew
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);
  for (uint8_t i = 0; i < 5U; i++) { TEST_ASSERT_EQUAL_UINT8((uint8_t)(2U + i), m52ProcessTPS(&s_cfg, 0, 200)); }
  TEST_ASSERT_EQUAL_UINT8(M52_TPS_LIMP_PCT2, m52State.nlTpsPct2);
  TEST_ASSERT_EQUAL_UINT8(10, m52State.tpsFaultCounter);
  for (uint8_t i = 0; i < 9U; i++) {                       // sensor back: limp kept while the counter drains
    TEST_ASSERT_EQUAL_UINT8(6, m52ProcessTPS(&s_cfg, 240, 0));
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);
  }
  TEST_ASSERT_EQUAL_UINT8(0, m52ProcessTPS(&s_cfg, 240, 0));
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_TPS_FAULT) == 0U);
  TEST_ASSERT_EQUAL_UINT8(0, m52State.tpsFaultCounter);
  TEST_ASSERT_TRUE(m52TpsRawPlausible(&s_cfg, 20) && m52TpsRawPlausible(&s_cfg, 250));
  TEST_ASSERT_FALSE(m52TpsRawPlausible(&s_cfg, 19) || m52TpsRawPlausible(&s_cfg, 251));
}

static void test_m52_avr_perf_benchmarks(void) {
  constexpr uint16_t ITERS = 100;
  timer t;
  uint32_t acc = 0;

  m52AdvInit();
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    uint8_t lin = (uint8_t)((i * 2U) % 201U);
    acc += m52ProcessTPS(&s_cfg, (uint8_t)(240U - (lin >> 1)), lin);
  }
  t.stop();
  emitPerf("m52ProcessTPS", ITERS, t.duration_micros());

  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    uint16_t rpm = (uint16_t)(800U + (i * 55U));
    uint8_t tps2 = (uint8_t)((i * 2U) % 201U);
    acc += m52CalcITBLoad(&s_cfg, (uint16_t)(34U + (i % 60U)), 92U, rpm, tps2);
  }
  t.stop();
  emitPerf("m52CalcITBLoad", ITERS, t.duration_micros());

  // Same load function with a latched TPS fault, MAP on the ramp (its most expensive branch).
  m52State.statusFlags |= M52_STAT_TPS_FAULT;
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    acc += m52CalcITBLoad(&s_cfg, (uint16_t)(83U + (i % 9U)), 92U, (uint16_t)(800U + (i * 55U)), 6U);
  }
  t.stop();
  m52State.statusFlags &= (uint8_t)(~M52_STAT_TPS_FAULT);
  emitPerf("m52CalcITBLoad_fault", ITERS, t.duration_micros());

  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    acc += (uint32_t)(m52CalcChargeTemp(&s_cfg, 45, 90, (uint16_t)(800U + i * 50U), (uint8_t)(i % 101U)) + 40);
  }
  t.stop();
  emitPerf("m52CalcChargeTemp", ITERS, t.duration_micros());

  m52AdvInit();
  uint32_t nowMs = 1000UL;
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 20UL;
    uint16_t pw = (i & 1U) ? 6200U : 3100U;
    acc += m52ApplyXTau(&s_cfg, pw, 85, (uint16_t)(1200U + i * 40U), nowMs);
  }
  t.stop();
  emitPerf("m52ApplyXTau", ITERS, t.duration_micros());

  m52AdvInit();
  nowMs = 5000UL;
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 20UL;
    uint8_t tps = m52ProcessTPS(&s_cfg, 180U, (uint8_t)(20U + (i % 80U)));
    uint8_t ld  = m52CalcITBLoad(&s_cfg, 78U, 92U, 3200U, tps);
    int16_t ct  = m52CalcChargeTemp(&s_cfg, 42, 90, 3200U, ld);
    uint16_t pw = m52ApplyXTau(&s_cfg, 4500U, 90, 3200U, nowMs);
    acc += (uint32_t)pw + (uint32_t)(ct + 40);
  }
  t.stop();
  emitPerf("m52FullLoopHook", ITERS, t.duration_micros());

  // T14 (docs/specs/w02_xtau_deadband_perf.md 7.2): m52XTauFuelHook as called by PW()
  // (a) fuelled, same stimulus as the m52ApplyXTau benchmark
  m52AdvInit();
  nowMs = 9000UL;
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 20UL;
    uint16_t pw = (i & 1U) ? 6200U : 3100U;
    acc += m52XTauFuelHook(&s_cfg, pw, false, 85, (uint16_t)(1200U + i * 40U), nowMs);
  }
  t.stop();
  const uint32_t hookFuelledUs = t.duration_micros();
  emitPerf("m52XTauFuelHook", ITERS, hookFuelledUs);

  // (b) DFCO / dry branch on a wet film (the drying division must really execute)
  m52AdvInit();
  nowMs = 9000UL;
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 20UL;
    acc += m52XTauFuelHook(&s_cfg, 4500U, false, 85, 3200U, nowMs);
  }
  TEST_ASSERT_TRUE(m52State.xtauPuddle_us > 0);
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 2UL;
    acc += m52XTauFuelHook(&s_cfg, 0U, false, 85, 3200U, nowMs);
  }
  t.stop();
  const uint32_t hookDryUs = t.duration_micros();
  TEST_ASSERT_TRUE(m52State.xtauPuddle_us > 0);
  emitPerf("m52XTauFuelHook_dry", ITERS, hookDryUs);

  // (c) loop faster than 1 kHz: same millis() -> corrected PW without film integration
  m52AdvInit();
  nowMs = 9000UL;
  for (uint16_t i = 0; i < ITERS; i++) {
    nowMs += 20UL;
    acc += m52XTauFuelHook(&s_cfg, 4500U, false, 85, 3200U, nowMs);
  }
  const int32_t dt0Puddle = m52State.xtauPuddle_us;
  t.start();
  for (uint16_t i = 0; i < ITERS; i++) {
    acc += m52XTauFuelHook(&s_cfg, 4500U, false, 85, 3200U, nowMs);
  }
  t.stop();
  const uint32_t hookDt0Us = t.duration_micros();
  TEST_ASSERT_TRUE(m52State.xtauPuddle_us == dt0Puddle);
  emitPerf("m52XTauFuelHook_dt0", ITERS, hookDt0Us);

  // simavr is cycle-accurate: a fuel cut must never cost more than the fuelled path already budgeted
  TEST_ASSERT_TRUE(hookDryUs < hookFuelledUs);

  s_sink = acc;
  TEST_ASSERT_NOT_EQUAL(0UL, s_sink);
}

void setup() {
  initBenchConfig();
  UNITY_BEGIN();
  RUN_TEST(test_m52_avr_functional_sanity);
  RUN_TEST(test_m52_avr_perf_benchmarks);
  UNITY_END();

#if defined(SIMULATOR)
  cli();
  sleep_enable();
  sleep_cpu();
#endif
}

void loop() {}
