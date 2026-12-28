
#include "globals.h"
#include "engineProtection.h"
#include "maths.h"

byte oilProtStartTime = 0;

byte checkEngineProtect(void)
{
  byte protectActive = 0;
  if(checkBoostLimit() || checkOilPressureLimit() || checkAFRLimit() )
  {
    if( currentStatus.RPMdiv100 > configPage4.engineProtectMaxRPM ) { protectActive = 1; }
  }

  return protectActive;
}

byte checkRevLimit(void)
{
  //Hardcut RPM limit
  byte currentLimitRPM = UINT8_MAX; //Default to no limit (In case PROTECT_CUT_OFF is selected)
  BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_RPM);
  BIT_CLEAR(currentStatus.status2, BIT_STATUS2_HRDLIM);
  BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_COOLANT);

  if (configPage6.engineProtectType != PROTECT_CUT_OFF) 
  {
    if(configPage9.hardRevMode == HARD_REV_FIXED)
    {
      currentLimitRPM = configPage4.HardRevLim;
#if defined(M52_ADV_FORK)
      uint16_t hardLimRpm = (uint16_t)configPage4.HardRevLim * 100U;
      uint16_t effSoftLimRpm = m52GetEffectiveSoftRevLim(M52_CFG, (uint16_t)configPage4.SoftRevLim * 100U);
      const bool m52Hyst  = m52RevHystEnabled(M52_CFG);
      const bool m52Latch = m52EvalHardRevCut(M52_CFG, currentStatus.RPM, hardLimRpm);   // bypass: only clears latch/flag
      if ( m52Hyst
             ? ( m52Latch || ((configPage4.SoftLimMax > 0U) && (softLimitTime >= configPage4.SoftLimMax) && (currentStatus.RPM >= effSoftLimRpm)) )
             : ( (currentStatus.RPMdiv100 >= configPage4.HardRevLim) || ((softLimitTime > configPage4.SoftLimMax) && (currentStatus.RPMdiv100 >= configPage4.SoftRevLim)) ) )
#else
      if ( (currentStatus.RPMdiv100 >= configPage4.HardRevLim) || ((softLimitTime > configPage4.SoftLimMax) && (currentStatus.RPMdiv100 >= configPage4.SoftRevLim)) )
#endif
      { 
        BIT_SET(currentStatus.status2, BIT_STATUS2_HRDLIM); //Legacy and likely to be removed at some point
        BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_RPM);
      } 
      else { BIT_CLEAR(currentStatus.status2, BIT_STATUS2_HRDLIM); }
    }
    else if(configPage9.hardRevMode == HARD_REV_COOLANT )
    {
      currentLimitRPM = (int16_t)(table2D_getValue(&coolantProtectTable, currentStatus.coolant + CALIBRATION_TEMPERATURE_OFFSET));
#if defined(M52_ADV_FORK)
      const uint16_t effSoftLimRpm = m52GetEffectiveSoftRevLim(M52_CFG, (uint16_t)configPage4.SoftRevLim * 100U);
      const bool m52Hyst  = m52RevHystEnabled(M52_CFG);
      const bool m52Latch = m52EvalHardRevCut(M52_CFG, currentStatus.RPM, (uint16_t)((uint16_t)currentLimitRPM * 100U));
      const bool m52SoftEsc = (configPage4.SoftLimMax > 0U) && (softLimitTime >= configPage4.SoftLimMax) && (currentStatus.RPM >= effSoftLimRpm);
      if ( m52Hyst ? (m52Latch || m52SoftEsc) : (currentStatus.RPMdiv100 > currentLimitRPM) )
#else
      if(currentStatus.RPMdiv100 > currentLimitRPM)
#endif
      {
#if defined(M52_ADV_FORK)
        if (m52Hyst ? m52Latch : (currentStatus.RPMdiv100 > currentLimitRPM)) {
          BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_COOLANT);
        }
#else
        BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_COOLANT);
#endif
        BIT_SET(currentStatus.status2, BIT_STATUS2_HRDLIM); //Legacy and likely to be removed at some point
        BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_RPM);
      } 
    }
  }

  return currentLimitRPM;
}

byte checkBoostLimit(void)
{
  byte boostLimitActive = 0;
  BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_MAP);
  BIT_CLEAR(currentStatus.status2, BIT_STATUS2_BOOSTCUT);
  BIT_CLEAR(currentStatus.status1, BIT_STATUS1_BOOSTCUT);

  if (configPage6.engineProtectType != PROTECT_CUT_OFF) {
    //Boost cutoff is very similar to launchControl, but with a check against MAP rather than a switch
    if( (configPage6.boostCutEnabled > 0) && (currentStatus.MAP > (configPage6.boostLimit * 2)) ) //The boost limit is divided by 2 to allow a limit up to 511kPa
    {
      boostLimitActive = 1;
      BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_MAP);
      /*
      switch(configPage6.boostCutType)
      {
        case 1:
          BIT_SET(currentStatus.status2, BIT_STATUS2_BOOSTCUT);
          BIT_CLEAR(currentStatus.status1, BIT_STATUS1_BOOSTCUT);
          BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_MAP);
          break;
        case 2:
          BIT_SET(currentStatus.status1, BIT_STATUS1_BOOSTCUT);
          BIT_CLEAR(currentStatus.status2, BIT_STATUS2_BOOSTCUT);
          break;
        case 3:
          BIT_SET(currentStatus.status2, BIT_STATUS2_BOOSTCUT);
          BIT_SET(currentStatus.status1, BIT_STATUS1_BOOSTCUT);
          break;
        default:
          //Shouldn't ever happen, but just in case, disable all cuts
          BIT_CLEAR(currentStatus.status1, BIT_STATUS1_BOOSTCUT);
          BIT_CLEAR(currentStatus.status2, BIT_STATUS2_BOOSTCUT);
      }
      */
    }
  }

  return boostLimitActive;
}

byte checkOilPressureLimit(void)
{
  byte oilProtectActive = 0;
  bool alreadyActive = BIT_CHECK(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_OIL);
  BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_OIL); //Will be set true below if required

  if (configPage6.engineProtectType != PROTECT_CUT_OFF) 
  {
    if( (configPage10.oilPressureProtEnbl == true) && (configPage10.oilPressureEnable == true) )
    {
      byte oilLimit = table2D_getValue(&oilPressureProtectTable, currentStatus.RPMdiv100);
      if(currentStatus.oilPressure < oilLimit)
      {
        //Check if this is the first time we've been below the limit
        if(oilProtStartTime == 0) { oilProtStartTime = div100(millis()); }

        /* Check if countdown has reached its target, if so then instruct to cut */
        if( (uint8_t(div100(millis())) >= (uint16_t((uint16_t)oilProtStartTime + configPage10.oilPressureProtTime)) ) || (alreadyActive > 0) )
        {
          BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_OIL);
          oilProtectActive = 1;
        }
        
      }
      else { oilProtStartTime = 0; } //Reset the timer
    }
  }

  return oilProtectActive;
}

byte checkAFRLimit(void)
{
  static bool checkAFRLimitActive = false;
  static bool afrProtectCountEnabled = false;
  static unsigned long afrProtectCount = 0;
  static constexpr char X2_MULTIPLIER = 2;
  static constexpr char X100_MULTIPLIER = 100;

  /*
    To use this function, a wideband sensor is required.

    First of all, check whether engine protection is enabled,
    thereafter check whether AFR protection is enabled and at last
    if wideband sensor is used.
    
    After confirmation, the following conditions has to be met:
    - MAP above x kPa
    - RPM above x
    - TPS above x %
    - AFR threshold (AFR target + defined maximum deviation)
    - Time before cut

    See afrProtect variables in globals.h for more information.

    If all conditions above are true, a specified time delay is starting
    to count down in which leads to the engine protection function
    to be activated using selected protection cut method (e.g. ignition,
    fuel or both).

    For reactivation, the following condition has to be met:
    - TPS below x %
  */

  /*
    Do 3 checks here;
    - whether engine protection is enabled
    - whether AFR protection is enabled
    - whether wideband sensor is used
  */
  if(configPage6.engineProtectType != PROTECT_CUT_OFF && configPage9.afrProtectEnabled && configPage6.egoType == EGO_TYPE_WIDE) {
    /* Conditions */
    bool mapCondition = (currentStatus.MAP >= (configPage9.afrProtectMinMAP * X2_MULTIPLIER)) ? true : false;
    bool rpmCondition = (currentStatus.RPMdiv100 >= configPage9.afrProtectMinRPM) ? true : false;
    bool tpsCondition = (currentStatus.TPS >= configPage9.afrProtectMinTPS) ? true : false;

    /*
      Depending on selected mode, this could either be fixed AFR value or a
      value set to be the maximum deviation from AFR target table.

      1 = fixed value mode, 2 = target table mode
    */
    bool afrCondition;
    switch(configPage9.afrProtectEnabled)
    {
      case 1: afrCondition = (currentStatus.O2 >= configPage9.afrProtectDeviation) ? true : false; break; /* Fixed value */
      case 2: afrCondition = (currentStatus.O2 >= (currentStatus.afrTarget + configPage9.afrProtectDeviation)) ? true : false; break; /* Deviation from target table */
      default: afrCondition = false; /* Unknown mode. Shouldn't even get here */
    }

    /* Check if conditions above are fulfilled */
#if defined(M52_ADV_FORK)
    // M52 FW v3.1: do not count intentional Fuel-Only rev-limiter / DFCO cuts or cold O2 warm-up as lean.
    const bool m52CutActive = (BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM) != 0)
        || (BIT_CHECK(currentStatus.status1, BIT_STATUS1_DFCO) != 0)
        || ((configPage6.ego_sdelay > 0U) && (currentStatus.runSecs <= configPage6.ego_sdelay));
    if(!m52CutActive && mapCondition && rpmCondition && tpsCondition && afrCondition)
#else
    if(mapCondition && rpmCondition && tpsCondition && afrCondition) 
#endif
    {
      /* All conditions fulfilled - start counter for 'protection delay' */
      if(!afrProtectCountEnabled) 
      {
        afrProtectCountEnabled = true;
        afrProtectCount = millis();
      }

      /* Check if countdown has reached its target, if so then instruct to cut */
      if(millis() >= (afrProtectCount + (configPage9.afrProtectCutTime * X100_MULTIPLIER))) 
      {
        checkAFRLimitActive = true;
        BIT_SET(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_AFR);
      }
    } 
    else 
    {
      /* Conditions have presumably changed - deactivate and reset counter */
      if(afrProtectCountEnabled) 
      {
        afrProtectCountEnabled = false;
        afrProtectCount = 0;
      }
    }

    /* Check if condition for reactivation is fulfilled */
#if defined(M52_ADV_FORK)
    const bool m52TpsFault = ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);
    const bool m52Reactivate = m52TpsFault
        ? ((currentStatus.RPM == 0U) || (currentStatus.runSecs == 0U) || ((((uint32_t)currentStatus.MAP * 100UL) < ((uint32_t)currentStatus.baro * 45UL)) && (currentStatus.RPM < 2500U)))
        : (currentStatus.TPS <= configPage9.afrProtectReactivationTPS);
    if(checkAFRLimitActive && m52Reactivate)
#else
    if(checkAFRLimitActive && (currentStatus.TPS <= configPage9.afrProtectReactivationTPS)) 
#endif
    {
      checkAFRLimitActive = false;
      afrProtectCountEnabled = false;
      BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_AFR);
    }
  }
#if defined(M52_ADV_FORK)
  else
  {
    checkAFRLimitActive = false;
    afrProtectCountEnabled = false;
    afrProtectCount = 0UL;
    BIT_CLEAR(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_AFR);
  }
#endif

  return checkAFRLimitActive;
}

