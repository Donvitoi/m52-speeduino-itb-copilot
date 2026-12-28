/**
 * @file m52_advanced.cpp
 * @brief Fixed-point implementation v3 of M52B28 ITB Advanced Extensions for Speeduino 202501.7
 */

#include "m52_advanced.h"
#include <stddef.h>

struct m52_adv_state_t m52State;

/**
 * Guard against NULL pointer or unprogrammed AVR EEPROM (all bytes 0xFF).
 * Ensures erased EEPROM behaves identically to 0x00 (100% transparent bypass).
 */
static inline bool m52CfgInvalidOrErased(const struct m52_adv_config_t *cfg) {
  return (cfg == NULL) ||
         ((cfg->m52AdvFlags == 0xFFU) &&
          (cfg->revSoftFine10Rpm == 0xFFU) &&
          (cfg->revHardHyst10Rpm == 0xFFU));
}

void m52AdvInit(void) {
  m52State.xtauPuddle_us   = 0;
  m52State.xtauLastMs      = 0;
  m52State.egoLastStepMs   = 0;
  m52State.chargeTempC     = 25;
  m52State.nlTpsPct2       = 0;
  m52State.itbLoad         = 0;
  m52State.xtauLastCorrPct = 0;
  m52State.statusFlags     = 0;
  m52State.tpsFaultCounter = 0;
  m52State.revHardLatched  = 0;
  m52State.xtauRemNum      = 0;
}

uint8_t m52InterpU8(uint8_t x, const uint8_t *xBins, const uint8_t *yVals, uint8_t len) {
  if (len == 0U) { return 0U; }
  if (x <= xBins[0]) { return yVals[0]; }
  if (x >= xBins[len - 1U]) { return yVals[len - 1U]; }

  for (uint8_t i = 0U; i < (uint8_t)(len - 1U); i++) {
    uint8_t x0 = xBins[i];
    uint8_t x1 = xBins[i + 1U];
    if (x <= x1) {
      if (x1 <= x0) { return yVals[i]; }
      int16_t y0 = (int16_t)yVals[i];
      int16_t y1 = (int16_t)yVals[i + 1U];
      int32_t num = (int32_t)(y1 - y0) * (int32_t)(x - x0);
      int16_t res = y0 + (int16_t)(num / (int32_t)(x1 - x0));
      if (res < 0) { res = 0; }
      if (res > 255) { res = 255; }
      return (uint8_t)res;
    }
  }
  return yVals[len - 1U];
}

bool m52TpsRawPlausible(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8) {
  if (m52CfgInvalidOrErased(cfg) || ((cfg->m52AdvFlags & M52_FLAG_TPS_FAILSAFE) == 0U) ||
      (cfg->tpsFailMaxAdc <= cfg->tpsFailMinAdc)) {
    return true;
  }
  return (rawTpsAdc8 >= cfg->tpsFailMinAdc) && (rawTpsAdc8 <= cfg->tpsFailMaxAdc);
}

uint8_t m52ProcessTPS(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8, uint8_t linearTpsPct2) {
  uint8_t lin = (linearTpsPct2 > 200U) ? 200U : linearTpsPct2;

  if (m52CfgInvalidOrErased(cfg)) {
    m52State.tpsFaultCounter = 0U;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_TPS_FAULT);
    m52State.nlTpsPct2       = lin;
    return lin;
  }

  const uint8_t prevOut = m52State.nlTpsPct2;          // last published TPS (0 after init)
  bool sampleBad = false;

  if (((cfg->m52AdvFlags & M52_FLAG_TPS_FAILSAFE) != 0U) && (cfg->tpsFailMaxAdc > cfg->tpsFailMinAdc)) {
    if ((rawTpsAdc8 < cfg->tpsFailMinAdc) || (rawTpsAdc8 > cfg->tpsFailMaxAdc)) {
      sampleBad = true;
      if (m52State.tpsFaultCounter < 20U) { m52State.tpsFaultCounter++; }
      if (m52State.tpsFaultCounter >= 5U) { m52State.statusFlags |= M52_STAT_TPS_FAULT; }
    } else {
      if (m52State.tpsFaultCounter > 0U) { m52State.tpsFaultCounter--; }
      if (m52State.tpsFaultCounter == 0U) { m52State.statusFlags &= (uint8_t)(~M52_STAT_TPS_FAULT); }
    }
  } else {                                              // failsafe off OR invalid window (S6)
    m52State.tpsFaultCounter = 0U;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_TPS_FAULT);
  }

  uint8_t out;
  if ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U) {          // S3: latched fault -> slew to limp/fallback
    uint8_t target = (cfg->tpsFailFallbackPct > 0U) ? cfg->tpsFailFallbackPct : M52_TPS_LIMP_PCT2;
    if (target > 200U) { target = 200U; }
    out = prevOut;
    if (out < target) { out++; } else if (out > target) { out--; }  // <= 1 count (0.5 %) per read
  } else if (sampleBad) {                                           // S2: pre-debounce sample -> hold
    out = prevOut;
  } else if (((cfg->m52AdvFlags & M52_FLAG_NL_TPS) != 0U) &&
             (cfg->nlTpsRawBins[7] > cfg->nlTpsRawBins[0])) {      // NL curve exactly as HEAD (no hysteresis, Rev. A1)
    out = m52InterpU8(lin, cfg->nlTpsRawBins, cfg->nlTpsOutVals, 8U);
  } else {
    out = lin;
  }

  if (out > 200U) { out = 200U; }
  m52State.nlTpsPct2 = out;
  return out;
}

uint8_t m52ProcessTPSLinear(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8,
                            uint8_t linearTpsPct2, uint8_t prevLinearTpsPct2) {
  const uint8_t lin = (linearTpsPct2 > 200U) ? 200U : linearTpsPct2;
  const uint8_t prev = (prevLinearTpsPct2 > 200U) ? 200U : prevLinearTpsPct2;
  const bool rawOk = m52TpsRawPlausible(cfg, rawTpsAdc8);

  // Always run m52ProcessTPS so debounce counter, M52_STAT_TPS_FAULT and m52State.nlTpsPct2 stay canonical.
  (void)m52ProcessTPS(cfg, rawTpsAdc8, lin);

  if (m52CfgInvalidOrErased(cfg)) {
    return lin;
  }
  if ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U) {
    uint8_t target = (cfg->tpsFailFallbackPct > 0U) ? cfg->tpsFailFallbackPct : M52_TPS_LIMP_PCT2;
    if (target > 200U) { target = 200U; }
    if (prev < target) {
      uint8_t diff = (uint8_t)(target - prev);
      return (uint8_t)(prev + ((diff > M52_TPS_SLEW_STEP) ? M52_TPS_SLEW_STEP : diff));
    }
    if (prev > target) {
      uint8_t diff = (uint8_t)(prev - target);
      return (uint8_t)(prev - ((diff > M52_TPS_SLEW_STEP) ? M52_TPS_SLEW_STEP : diff));
    }
    return prev;
  }
  if (!rawOk) {
    return prev;  // Pre-debounce implausible sample: hold last good linear TPS
  }
  return lin;     // Healthy: 100% linear global TPS for all 9+1 thresholds & telemetry
}

// ITB RPM axis must be strictly increasing; otherwise switchpoints are discontinuous.
static bool m52ItbBinsValid(const struct m52_adv_config_t *cfg) {
  for (uint8_t i = 0U; i < 5U; i++) {
    if (cfg->itbRpmBins[i + 1U] <= cfg->itbRpmBins[i]) { return false; }
  }
  return true;
}

static inline uint8_t m52CalcAnLoad(uint8_t tpsPct2, uint8_t swTps, uint8_t swLoad) {
  if (tpsPct2 >= 200U) { return 100U; }
  if (tpsPct2 <= swTps) { return swLoad; }
  uint8_t tpsSpan  = (uint8_t)(200U - swTps);
  uint8_t loadSpan = (uint8_t)(100U - swLoad);
  // (tpsPct2 - swTps) <= 197, loadSpan <= 90 -> product <= 17,730 (fits uint16_t)
  return (uint8_t)(swLoad + (uint8_t)(((uint16_t)(tpsPct2 - swTps) * (uint16_t)loadSpan) / (uint16_t)tpsSpan));
}

bool m52UseItbForFuel(const struct m52_adv_config_t *cfg) {
  const bool on = !m52CfgInvalidOrErased(cfg) && ((cfg->m52AdvFlags & M52_FLAG_ITB_LOAD) != 0U);
  if (!on) {   // telemetry only: a live switch-off must not leave stale ITB load / Alpha-N bit on ch 130 / 133
    m52State.itbLoad      = 0U;
    m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_AN_ZONE);
  }
  return on;
}

bool m52UseItbForIgnAndVvt(const struct m52_adv_config_t *cfg) {
  bool on = m52UseItbForFuel(cfg) &&
            ((cfg->m52AdvFlags & M52_FLAG_ITB_IGN_VVT) != 0U);
  if (on) {
    m52State.statusFlags |= M52_STAT_ITB_IGN_ON;
  } else {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_IGN_ON);
  }
  return on;
}

bool m52RevHystEnabled(const struct m52_adv_config_t *cfg) {
  if (m52CfgInvalidOrErased(cfg)) {
    return false;
  }
  return ((cfg->m52AdvFlags & M52_FLAG_REV_HYST) != 0U);
}

uint8_t m52CalcITBLoad(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa,
                       uint16_t rpm, uint8_t tpsPct2) {
  if (baroKpa < 50U) { baroKpa = 100U; }

  if (m52CfgInvalidOrErased(cfg) || (cfg->m52AdvFlags == 0U)) {
    uint32_t sdOnly = ((uint32_t)mapKpa * 100U) / (uint32_t)baroKpa;
    if (sdOnly > 100U) { sdOnly = 100U; }
    m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_AN_ZONE);
    m52State.itbLoad = (uint8_t)sdOnly;
    return m52State.itbLoad;
  }

  // L1/L3: latched TPS fault or non-strictly-increasing RPM axis -> MAP-only on the %Load table scale:
  // speed-density line up to min(baroSw, 90%) of baro, then linear ramp to 100% at MAP = baro so WOT stays reachable.
  const bool axisOk  = m52ItbBinsValid(cfg);
  const bool mapOnly = !axisOk || ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);

  uint8_t rpm100 = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);

  uint8_t swTps  = m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchTps, 6U);
  uint8_t swLoad = axisOk ? m52InterpU8(rpm100, cfg->itbRpmBins, cfg->itbSwitchLoad, 6U) : 50U;

  if (swLoad < 10U) { swLoad = 10U; }
  if (swLoad > 90U) { swLoad = 90U; }
  if (swTps  < 2U)  { swTps  = 2U;  }
  if (swTps  > 190U){ swTps  = 190U;}

  uint8_t band = cfg->itbBlendBand;
  if (band < M52_ITB_MIN_BAND) { band = M52_ITB_MIN_BAND; }                        // L4: no hard switch
  if (((uint16_t)swTps + (uint16_t)band) > 200U) { band = (uint8_t)(200U - swTps); } // L2: full AN at WOT

  uint8_t lowEdge  = (swTps > band) ? (uint8_t)(swTps - band) : 0U;
  uint8_t highEdge = (uint8_t)((uint16_t)swTps + (uint16_t)band);                  // <= 200
  uint8_t finalLoad;

  // Skip SD divisions entirely in pure Alpha-N zone (tpsPct2 >= highEdge).
  if (!mapOnly && (tpsPct2 >= highEdge)) {
    finalLoad = m52CalcAnLoad(tpsPct2, swTps, swLoad);
    m52State.statusFlags |= M52_STAT_ITB_AN_ZONE;
  } else {
    uint8_t baroSw = (cfg->itbBaroSwitchPct >= 50U && cfg->itbBaroSwitchPct <= 100U)
                     ? cfg->itbBaroSwitchPct : 90U;
    if (mapOnly && (baroSw > 90U)) { baroSw = 90U; }   // a later ramp start would read full load as switch load
    uint16_t mapSwitchKpa = (baroKpa <= 655U)
                            ? (uint16_t)((uint16_t)(baroKpa * (uint16_t)baroSw) / 100U)
                            : (uint16_t)(((uint32_t)baroKpa * (uint32_t)baroSw) / 100UL);
    if (mapSwitchKpa < 20U) { mapSwitchKpa = 20U; }

    uint8_t sdLoad;
    if (mapKpa >= mapSwitchKpa) {
      sdLoad = swLoad;
    } else if (mapKpa <= 728U) {
      // 728 * 90 = 65,520 <= UINT16_MAX; exact 16-bit division on AVR
      sdLoad = (uint8_t)((uint16_t)(mapKpa * (uint16_t)swLoad) / mapSwitchKpa);
    } else {
      sdLoad = (uint8_t)(((uint32_t)mapKpa * (uint32_t)swLoad) / (uint32_t)mapSwitchKpa);
    }

    if (mapOnly) {
      finalLoad = sdLoad;
      if (mapKpa >= baroKpa) {
        finalLoad = 100U;
      } else if ((mapKpa > mapSwitchKpa) && (baroKpa > mapSwitchKpa)) {
        finalLoad = (uint8_t)(swLoad + (uint8_t)(((uint32_t)(mapKpa - mapSwitchKpa) * (uint32_t)(100U - swLoad)) /
                                                 (uint32_t)(baroKpa - mapSwitchKpa)));
      }
      m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_AN_ZONE);
    } else if (tpsPct2 <= lowEdge) {
      finalLoad = sdLoad;
      m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_AN_ZONE);
    } else {
      uint8_t anLoad   = m52CalcAnLoad(tpsPct2, swTps, swLoad);
      uint8_t width    = (uint8_t)(highEdge - lowEdge);                            // 2..200
      uint8_t pos      = (uint8_t)(tpsPct2 - lowEdge);                             // 1..width-1 (<= 198)
      // pos << 8 <= 50,688; sdLoad*(256-alpha) + anLoad*alpha + 128 <= 25,728 (both fit uint16_t)
      uint16_t alpha   = (uint16_t)(((uint16_t)pos << 8U) / (uint16_t)width);
      uint16_t blended = (uint16_t)((((uint16_t)sdLoad * (uint16_t)(256U - alpha)) +
                                     ((uint16_t)anLoad * alpha) + 128U) >> 8U);
      if (blended > 100U) { blended = 100U; }
      finalLoad = (uint8_t)blended;
      m52State.statusFlags |= M52_STAT_ITB_AN_ZONE;
    }
  }

  m52State.itbLoad = finalLoad;
  return finalLoad;
}

uint8_t m52ChargeTempLoadPct(bool itbFuelActive, int16_t fuelLoad, uint16_t mapKpa, uint8_t baroKpa) {
  if (itbFuelActive) {
    if (fuelLoad <= 0)  { return 0U; }
    if (fuelLoad >= 100) { return 100U; }
    return (uint8_t)fuelLoad;
  }
  if (baroKpa < 50U)  { baroKpa = 100U; }
  if (mapKpa > 255U)  { mapKpa = 255U; }
  uint16_t pct = (uint16_t)(((uint16_t)mapKpa * 100U) / (uint16_t)baroKpa);   // <= 25500 / 50
  return (pct > 100U) ? 100U : (uint8_t)pct;
}

int16_t m52CalcChargeTemp(const struct m52_adv_config_t *cfg, int16_t iatC, int16_t cltC,
                          uint16_t rpm, uint8_t loadPct) {
  bool binsOk = !m52CfgInvalidOrErased(cfg) && ((cfg->m52AdvFlags & M52_FLAG_CHARGE_TEMP) != 0U);
  if (binsOk) {                                                    // C5: strictly increasing RPM axis
    for (uint8_t i = 0U; i < 5U; i++) {
      if (cfg->ctRpmBins[i + 1U] <= cfg->ctRpmBins[i]) { binsOk = false; break; }
    }
  }
  if (!binsOk) {
    m52State.chargeTempC = iatC;
    return iatC;
  }

  uint8_t rpm100 = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
  uint8_t wLow   = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightLow, 6U);
  uint8_t wHigh  = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightHigh, 6U);

  if (wLow > 100U)  { wLow = 100U; }
  if (wHigh > 100U) { wHigh = 100U; }
  if (loadPct > 100U) { loadPct = 100U; }

  int16_t cltWeight;
  if (loadPct <= 25U) {
    cltWeight = (int16_t)wLow;
  } else if (loadPct >= 85U) {
    cltWeight = (int16_t)wHigh;
  } else {
    int32_t diff = (int32_t)wHigh - (int32_t)wLow;
    cltWeight = (int16_t)wLow + (int16_t)((diff * (int32_t)(loadPct - 25U)) / 60L);
  }

  // C3: CLT plausibility ceiling for the blend only (upstream CLT consumers untouched).
  int32_t cltB = (int32_t)cltC;
  if (cltB > (int32_t)M52_CT_CLT_MAX_C) { cltB = (int32_t)M52_CT_CLT_MAX_C; }
  if (cltB < -40L) { cltB = -40L; }

  // C4: all arithmetic in int32 before any narrowing.
  int32_t iat32 = (int32_t)iatC;
  int32_t rise  = ((cltB - iat32) * (int32_t)cltWeight) / 100L;   // <0 when engine colder than air (richer)

  // C1/C3: cap the enleaning rise; taper the cap to 0 between 70 % and 85 % load (never leaner than IAT at WOT).
  int32_t maxRise;
  if (loadPct >= 85U)      { maxRise = 0L; }
  else if (loadPct > 70U)  { maxRise = 2L * (int32_t)(85U - loadPct); }   // 70 -> 30, 84 -> 2
  else                     { maxRise = (int32_t)M52_CT_MAX_RISE_C; }
  if (rise > maxRise) { rise = maxRise; }

  int32_t ct = iat32 + rise;
  if (ct < -40L) { ct = -40L; }
  if (ct > 150L) { ct = 150L; }
  m52State.chargeTempC = (int16_t)ct;
  return (int16_t)ct;
}

uint16_t m52ApplyXTau(const struct m52_adv_config_t *cfg, uint16_t basePw_us,
                      int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  if (m52CfgInvalidOrErased(cfg) ||
      ((cfg->m52AdvFlags & M52_FLAG_XTAU) == 0U) ||
      (rpm < 400U) ||
      (cfg->xtauCltBins[3] <= cfg->xtauCltBins[0])) {
    m52State.xtauPuddle_us   = 0;
    m52State.xtauRemNum      = 0;
    m52State.xtauLastMs      = 0U;
    m52State.xtauLastCorrPct = 0;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_XTAU_ACTIVE);
    return basePw_us;
  }

  bool firstStart = (m52State.xtauLastMs == 0U);
  uint32_t dtMs = firstStart ? 20U : (nowMs - m52State.xtauLastMs);
  m52State.xtauLastMs = nowMs;
  if (dtMs > 500U) {
    firstStart = true;
    dtMs = 20U;
  }

  int16_t cltOffset = cltC + 40;
  if (cltOffset < 0)   { cltOffset = 0; }
  if (cltOffset > 255) { cltOffset = 255; }

  uint8_t xPct    = m52InterpU8((uint8_t)cltOffset, cfg->xtauCltBins, cfg->xtauPuddleFrac, 4U);
  uint8_t tau10ms = m52InterpU8((uint8_t)cltOffset, cfg->xtauCltBins, cfg->xtauEvapTime, 4U);

  if ((xPct == 0U) || (xPct > 80U) || (tau10ms == 0U)) {
    m52State.xtauPuddle_us   = 0;
    m52State.xtauRemNum      = 0;
    m52State.xtauLastCorrPct = 0;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_XTAU_ACTIVE);
    return basePw_us;
  }

  uint8_t rpm100  = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
  uint8_t rpmMult = 100U;
  if (cfg->xtauRpmBins[3] > cfg->xtauRpmBins[0]) {
    rpmMult = m52InterpU8(rpm100, cfg->xtauRpmBins, cfg->xtauRpmMult, 4U);
    if (rpmMult < 20U) { rpmMult = 20U; }
  }

  uint32_t tauMs = ((uint32_t)tau10ms * 10U * (uint32_t)rpmMult) / 100U;
  if (tauMs < 30U) { tauMs = 30U; }

  if (basePw_us == 0U) {
    // DFCO / overrun fuel cut: decay residual wall puddle cleanly toward zero
    if ((dtMs != 0U) && (m52State.xtauPuddle_us > 0)) {
      if (m52State.xtauPuddle_us > 6000000L) { m52State.xtauPuddle_us = 6000000L; }
      uint32_t puddleU = (uint32_t)m52State.xtauPuddle_us;            // 1..6e6
      uint32_t dryEvap = (puddleU * dtMs) / tauMs;                     // <= 6e6*500 = 3.0e9 < 2^32
      if (dryEvap < 1UL) { dryEvap = 1UL; }
      m52State.xtauPuddle_us = (dryEvap >= puddleU) ? 0L : (int32_t)(puddleU - dryEvap);
    }
    m52State.xtauRemNum      = 0;
    m52State.xtauLastCorrPct = 0;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_XTAU_ACTIVE);
    return 0U;
  }

  uint32_t cycleMs = 120000UL / (uint32_t)rpm;
  if (cycleMs < 15U) { cycleMs = 15U; }

  if (firstStart) {
    uint32_t initDep = ((uint32_t)basePw_us * (uint32_t)xPct) / 100UL;
    uint32_t initPuddle = (initDep * tauMs) / cycleMs;
    if (initPuddle > 6000000UL) { initPuddle = 6000000UL; }
    m52State.xtauPuddle_us = (int32_t)initPuddle;
    m52State.xtauRemNum    = 0;
  }

  if (m52State.xtauPuddle_us > 6000000L) { m52State.xtauPuddle_us = 6000000L; }
  int32_t evap_us = (m52State.xtauPuddle_us * (int32_t)cycleMs) / (int32_t)tauMs;
  if (evap_us < 0) { evap_us = 0; }
  if (evap_us > 1000000L) { evap_us = 1000000L; }

  int32_t denom  = (int32_t)(100U - xPct);
  int32_t reqInj = (((int32_t)basePw_us - evap_us) * 100L) / denom;

  uint8_t maxAdd = (cfg->xtauMaxAddPct > 0U) ? cfg->xtauMaxAddPct : 60U;
  uint8_t maxCut = (cfg->xtauMaxCutPct > 0U) ? cfg->xtauMaxCutPct : 30U;

  int32_t upperLim = (int32_t)(((uint32_t)basePw_us * (uint32_t)(100U + maxAdd)) / 100UL);
  int32_t lowerLim = (int32_t)(((uint32_t)basePw_us * (uint32_t)(100U - (maxCut < 95U ? maxCut : 95U))) / 100UL);

  if (reqInj > upperLim) { reqInj = upperLim; }
  if (reqInj < lowerLim) { reqInj = lowerLim; }
  if (reqInj < 0)        { reqInj = 0; }

  if (dtMs != 0U) {
    int32_t deposited_us = (reqInj * (int32_t)xPct) / 100L;
    int32_t num = ((deposited_us - evap_us) * (int32_t)dtMs) + (int32_t)m52State.xtauRemNum;
    int32_t dM  = num / (int32_t)cycleMs;
    m52State.xtauRemNum = (int16_t)(num - (dM * (int32_t)cycleMs));   // |rem| < cycleMs <= 300
    m52State.xtauPuddle_us += dM;
    if (m52State.xtauPuddle_us < 0)        { m52State.xtauPuddle_us = 0;        m52State.xtauRemNum = 0; }
    if (m52State.xtauPuddle_us > 6000000L) { m52State.xtauPuddle_us = 6000000L; m52State.xtauRemNum = 0; }
  }

  int32_t corrPct = ((reqInj - (int32_t)basePw_us) * 100L) / (int32_t)basePw_us;
  if (corrPct > 127L)  { corrPct = 127L; }
  if (corrPct < -100L) { corrPct = -100L; }
  m52State.xtauLastCorrPct = (int8_t)corrPct;

  m52State.statusFlags |= M52_STAT_XTAU_ACTIVE;
  if (reqInj > 65000L) { reqInj = 65000L; }
  return (uint16_t)reqInj;
}

uint16_t m52XTauFuelHook(const struct m52_adv_config_t *cfg, uint32_t baseIntermediate_us,
                         bool allFuelChannelsOff, int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  uint16_t base = (baseIntermediate_us > 65000UL) ? 65000U : (uint16_t)baseIntermediate_us;
  if ((base == 0U) || allFuelChannelsOff) {
    (void)m52ApplyXTau(cfg, 0U, cltC, rpm, nowMs);   // dry decay (or transparent bypass reset)
    return base;                                     // 0 on DFCO; uncorrected on masked cut
  }
  return m52ApplyXTau(cfg, base, cltC, rpm, nowMs);
}

bool m52EgoStepAllowed(const struct m52_adv_config_t *cfg, uint16_t rpm, uint32_t nowMs) {
  if (m52CfgInvalidOrErased(cfg) ||
      ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U) ||
      (cfg->egoDelayRpmBins[5] <= cfg->egoDelayRpmBins[0])) {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_EGO_WAITING);
    return true;
  }

  uint8_t rpm100    = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
  uint8_t delay10ms = m52InterpU8(rpm100, cfg->egoDelayRpmBins, cfg->egoDelayMs, 6U);
  uint32_t requiredMs = (uint32_t)delay10ms * 10UL;

  if ((nowMs - m52State.egoLastStepMs) >= requiredMs) {
    m52State.egoLastStepMs = nowMs;
    m52State.statusFlags  &= (uint8_t)(~M52_STAT_EGO_WAITING);
    return true;
  }

  m52State.statusFlags |= M52_STAT_EGO_WAITING;
  return false;
}

bool m52EgoHoldoff(const struct m52_adv_config_t *cfg, uint32_t nowMs) {
  if (m52CfgInvalidOrErased(cfg) ||
      ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U) ||
      (cfg->egoDelayRpmBins[5] <= cfg->egoDelayRpmBins[0])) {
    return false;                                     // delay module off: upstream behaviour
  }
  m52State.egoLastStepMs = nowMs;
  m52State.statusFlags  &= (uint8_t)(~M52_STAT_EGO_WAITING);
  return true;
}

bool m52EgoHighLoadInhibit(const struct m52_adv_config_t *cfg, uint8_t loadPct) {
  if (m52CfgInvalidOrErased(cfg) || ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U)) {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_EGO_HILOAD);
    return false;
  }
  if (loadPct >= M52_EGO_HILOAD_ON_PCT) {
    m52State.statusFlags |= M52_STAT_EGO_HILOAD;
  } else if (loadPct <= M52_EGO_HILOAD_OFF_PCT) {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_EGO_HILOAD);
  }
  return ((m52State.statusFlags & M52_STAT_EGO_HILOAD) != 0U);
}

bool m52EgoO2RailOk(const struct m52_adv_config_t *cfg, uint16_t o2Adc) {
  if (m52CfgInvalidOrErased(cfg) || ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U)) {
    return true;
  }
  return (o2Adc > 3U) && (o2Adc < 1020U);
}

uint16_t m52GetEffectiveSoftRevLim(const struct m52_adv_config_t *cfg, uint16_t baseSoftLimRpm) {
  if (!m52RevHystEnabled(cfg)) {
    return baseSoftLimRpm;
  }
  uint16_t fine = (uint16_t)cfg->revSoftFine10Rpm * 10U;
  if (fine > 90U) { fine = 90U; } // Max +90 RPM fine offset within a 100 RPM bucket
  return (uint16_t)(baseSoftLimRpm + fine);
}

bool m52EvalHardRevCut(const struct m52_adv_config_t *cfg, uint16_t rpm, uint16_t hardLimRpm) {
  if (!m52RevHystEnabled(cfg)) {
    m52State.revHardLatched = 0U;
    m52State.statusFlags &= (uint8_t)(~M52_STAT_REV_HARD_LATCH);
    return (rpm >= hardLimRpm);
  }

  uint16_t hyst = (uint16_t)cfg->revHardHyst10Rpm * 10U;
  if (hyst > 500U) { hyst = 500U; }
  uint16_t releaseRpm = (hardLimRpm > hyst) ? (uint16_t)(hardLimRpm - hyst) : 0U;

  if (rpm >= hardLimRpm) {
    m52State.revHardLatched = 1U;
  } else if (rpm <= releaseRpm) {
    m52State.revHardLatched = 0U;
  }

  if (m52State.revHardLatched != 0U) {
    m52State.statusFlags |= M52_STAT_REV_HARD_LATCH;
    return true;
  }
  m52State.statusFlags &= (uint8_t)(~M52_STAT_REV_HARD_LATCH);
  return false;
}
