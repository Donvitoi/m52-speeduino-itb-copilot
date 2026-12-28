/**
 * M52 integration suite (Wave 10, docs/specs/w10_simavr_full_ecu_suite.md, cases I1..I10).
 *
 * Runs the REAL firmware functions that carry `#if defined(M52_ADV_FORK)` hooks on the ATmega2560 (simavr @ 16 MHz),
 * built with the exact production flags of [env:m52_pazi88_mega2560] (+ -DSIMULATOR):
 *   PW() (X-Tau hook + injector mask), getVE1()/getAdvance1() (ITB load axis), checkRevLimit() (hysteresis + catalyst
 *   interlock), initialiseAll()/setPinMapping() (coil idle preload, BMW PnP on a blank EEPROM), freeRam()/m52PaintFreeRam().
 *
 * Only public firmware APIs are used; nothing under speeduino/ is modified by this suite.
 * Not covered here (spec section 6): the full loop() with a simulated trigger wheel and the ignition/injection ISRs.
 */
#include <Arduino.h>
#include <unity.h>
#include <avr/sleep.h>
#include <avr/interrupt.h>
#include <avr/pgmspace.h>
#include <stdio.h>
#include <string.h>
#include "globals.h"
#include "init.h"
#include "speeduino.h"
#include "corrections.h"
#include "engineProtection.h"
#include "scheduler.h"
#include "scheduledIO.h"
#include "storage.h"
#include "maths.h"
#include "m52_advanced.h"
#include "pages.h"
#include "logger.h"
#include "comms.h"
#include "comms_legacy.h"
#include "../test_utils.h"

#if defined(M52_ADV_FORK)

extern uint8_t fuelChannelsOn;        // speeduino.ino
extern int __heap_start, *__brkval;   // avr-libc

// ---------------------------------------------------------------------------------------------------------
// Shared fixtures
// ---------------------------------------------------------------------------------------------------------

// Reference M52 Page 15 image (94 B, offsets 106..199) == makeDefaultM52Cfg() of tests/test_m52_advanced.cpp
// (the host test compares this array byte by byte, so host golden values and AVR results use the same tune).
static const uint8_t M52I_CFG_IMAGE[94] PROGMEM = {
  255,
  0, 4, 10, 20, 40, 80, 140, 200,
  0, 16, 36, 60, 96, 140, 176, 200,
  8, 15, 25, 40, 55, 70,
  8, 12, 18, 28, 40, 54,
  50, 50, 50, 50, 50, 50,
  90, 4,
  8, 14, 22, 32, 45, 65,
  40, 32, 24, 15, 8, 4,
  15, 10, 6, 3, 2, 0,
  60, 85, 110, 130,
  48, 36, 26, 20,
  65, 42, 26, 18,
  8, 20, 40, 65,
  120, 100, 75, 55,
  80, 35,
  8, 15, 25, 35, 50, 65,
  48, 32, 22, 16, 12, 10,
  20, 250, 0,
  5, 12
};

static struct m52_adv_config_t *m52iCfg(void) { return (struct m52_adv_config_t *)&configPage15.m52AdvFlags; }

static void m52iLoadCfg(uint8_t flags)
{
  memcpy_P(m52iCfg(), M52I_CFG_IMAGE, sizeof(M52I_CFG_IMAGE));
  m52iCfg()->m52AdvFlags = flags;
  m52AdvInit();
}

// Same contract as prepareForInitialiseAll() of test_init: clean pages, then pick the board.
static void m52iPrepare(uint8_t boardId)
{
  resetConfigPages();
  configPage2.pinMapping = boardId;
  currentStatus.initialisationComplete = false;
}

// Boots the firmware the way the M52B28 tune does: BMW PnP board, 6 cyl, wasted COP, sequential fuel.
static void m52iBootTune(uint8_t igInv)
{
  m52iPrepare(31);
  configPage2.nCylinders = 6;
  configPage2.strokes = FOUR_STROKE;
  configPage2.engineType = EVEN_FIRE;
  configPage2.injLayout = INJ_SEQUENTIAL;
  configPage2.injTiming = true;
  configPage2.reqFuel = 86;
  configPage2.divider = 6;
  configPage4.sparkMode = IGN_MODE_WASTEDCOP;
  configPage4.IgInv = igInv;
  initialiseAll();
}

static void m52iPwDefaults(void)
{
  configPage2.multiplyMAP = 0;
  configPage2.includeAFR = 0;
  configPage2.incorporateAFR = 0;
  configPage2.aeApplyMode = 0;
  BIT_CLEAR(currentStatus.engine, BIT_ENGINE_ACC);
  currentStatus.RPM = 3000;
  currentStatus.RPMdiv100 = 30;
  currentStatus.coolant = 80;
  fuelChannelsOn = 0xFF;
  maxInjOutputs = 3;
}

// Independent copy of the firmware's uint16_t div100(): round-to-nearest in 16-bit arithmetic.
static uint16_t m52iDiv100(uint16_t n) { return (uint16_t)((uint16_t)(n + 50U) / 100U); }

// Upstream PW() arithmetic for the "no MAP multiply / no AFR / no AE" configuration, plus the one intentional
// fork divergence: the base is clamped to 65000 us by the X-Tau hook before injOpen is added (Wave 1).
static uint16_t m52iRefPw(uint16_t req, uint8_t ve, uint16_t corr, uint16_t injOpen, uint32_t *pBase)
{
  const uint16_t iVE = m52iDiv100((uint16_t)((uint16_t)ve << 7U));
  uint32_t inter = ((uint32_t)req * (uint32_t)iVE) >> 7U;
  if (corr < 512U)       { inter = (inter * (uint32_t)m52iDiv100((uint16_t)(corr << 7U))) >> 7U; }
  else if (corr < 1024U) { inter = (inter * (uint32_t)m52iDiv100((uint16_t)(corr << 6U))) >> 6U; }
  else                   { inter = (inter * (uint32_t)m52iDiv100((uint16_t)(corr << 5U))) >> 5U; }
  if (inter > 65000UL) { inter = 65000UL; }
  if (pBase != NULL) { *pBase = inter; }
  if (inter != 0UL)
  {
    inter += injOpen;
    if (inter > 65535UL) { inter = 65535UL; }
  }
  return (uint16_t)inter;
}

static uint16_t m52iHeapEnd(void)
{
  return (__brkval == 0) ? (uint16_t)(uintptr_t)&__heap_start : (uint16_t)(uintptr_t)__brkval;
}

// Upstream-style "instantaneous" free RAM at the caller's own stack depth.
#define M52I_INSTANT_FREE() ((uint16_t)(SP - m52iHeapEnd()))

// Test-only painter with a minimal guard (the production m52PaintFreeRam() keeps 64 B unpainted, which is more than
// the whole fuel path uses): everything between the heap end and this function's own frame becomes 0xA5, so that the
// production freeRam() scan resolves stack use to within a few bytes.
static void __attribute__((noinline)) m52iPaintTight(void)
{
  const uint8_t oldSREG = SREG;
  cli();
  uint8_t *p = (uint8_t *)(uintptr_t)m52iHeapEnd();
  uint8_t *end = (uint8_t *)(uintptr_t)(SP - 8U);
  while (p < end) { *p++ = 0xA5U; }
  SREG = oldSREG;
}

// Uses >= 32 B of stack per level and keeps every frame alive across the recursive call.
static void __attribute__((noinline)) m52iEatStack(uint8_t depth)
{
  volatile uint8_t pad[32];
  for (uint8_t i = 0; i < sizeof(pad); i++) { pad[i] = depth; }
  if (depth > 0U) { m52iEatStack((uint8_t)(depth - 1U)); }
  pad[0] = (uint8_t)(pad[0] + pad[31]);
}

// A 160 B frame of which only the lowest byte is ever written (an allocated-but-unused local buffer).
static uint8_t __attribute__((noinline)) m52iHoleFrame(void)
{
  volatile uint8_t big[160];
  big[0] = 0x5AU;
  return big[0];
}

// `depth` + 1 frames of m52iEatStack() size, then the hole frame at the bottom.
static void __attribute__((noinline)) m52iEatThenHole(uint8_t depth)
{
  volatile uint8_t pad[32];
  for (uint8_t i = 0; i < sizeof(pad); i++) { pad[i] = depth; }
  if (depth > 0U) { m52iEatThenHole((uint8_t)(depth - 1U)); } else { pad[1] = m52iHoleFrame(); }
  pad[0] = (uint8_t)(pad[0] + pad[31]);
}

static void m52iMsg(const char *fmt_P, long a, long b)
{
  char buf[64];
  snprintf_P(buf, sizeof(buf), fmt_P, a, b);
  TEST_MESSAGE(buf);
}

// ---------------------------------------------------------------------------------------------------------
// I9 - freeRam() is a stack high-water mark (Wave 8). Runs first: uses the paint done as the first statement of setup().
// ---------------------------------------------------------------------------------------------------------
static void test_m52i_I9_freeram_high_water(void)
{
  const uint16_t a = freeRam();
  TEST_ASSERT_TRUE(a <= M52I_INSTANT_FREE());           // W8-I3: never above the instantaneous value
  TEST_ASSERT_TRUE(a >= 520U);                          // room for the excursions below

  m52iEatStack(7);                                      // 8 frames of >= 35 B
  const uint16_t b = freeRam();
  TEST_ASSERT_TRUE((uint16_t)(b + 200U) <= a);          // spec I9: drop >= 200 B
  TEST_ASSERT_TRUE(b <= M52I_INSTANT_FREE());

  m52iEatStack(2);                                      // shallower excursion: the mark never recovers ...
  const uint16_t c = freeRam();
  TEST_ASSERT_TRUE(c <= b);
  TEST_ASSERT_TRUE((uint16_t)(c + 64U) >= b);           // ... and does not move either (ISR jitter allowance)

  m52iEatStack(10);                                     // deeper again
  const uint16_t d = freeRam();
  TEST_ASSERT_TRUE((uint16_t)(d + 80U) <= c);
  TEST_ASSERT_TRUE(freeRam() <= d);                     // monotonic

  // A deeper frame that is allocated but (almost) not written still counts as used: the scan stops at the lowest
  // byte ever touched and must not add the untouched bytes above it.
  m52iEatThenHole(10);
  const uint16_t e = freeRam();
  TEST_ASSERT_TRUE((uint16_t)(e + 150U) <= d);
  TEST_ASSERT_TRUE(freeRam() <= M52I_INSTANT_FREE());
  m52iMsg(PSTR("M52_FREERAM first=%ld after_excursions=%ld"), (long)a, (long)e);
}

// ---------------------------------------------------------------------------------------------------------
// I6 - coil / injector pins after boot (Wave 8 H1) and wasted-COP 6+3 schedule wiring
// ---------------------------------------------------------------------------------------------------------
static const uint8_t M52I_COIL_PINS[6] PROGMEM = { 40, 38, 52, 48, 36, 34 };
static const uint8_t M52I_INJ_PINS[6] PROGMEM = { 8, 9, 10, 11, 12, 50 };

static bool m52iPinIsOutput(uint8_t pin) { return (*portModeRegister(digitalPinToPort(pin)) & digitalPinToBitMask(pin)) != 0U; }
static bool m52iPinPortBit(uint8_t pin) { return (*portOutputRegister(digitalPinToPort(pin)) & digitalPinToBitMask(pin)) != 0U; }
// Back to what the MCU has after reset: input, PORT bit 0. The pin is first driven LOW for an instant because simavr
// keeps the last driven level on a floating input (a pin left HIGH by the previous test would otherwise still read 1
// and produce a bogus 1 -> 0 edge when the firmware makes it an output).
static void m52iPinToPowerOnState(uint8_t pin)
{
  const uint8_t oldSREG = SREG;
  cli();
  *portOutputRegister(digitalPinToPort(pin)) &= (uint8_t)~digitalPinToBitMask(pin);
  *portModeRegister(digitalPinToPort(pin)) |= digitalPinToBitMask(pin);
  *portModeRegister(digitalPinToPort(pin)) &= (uint8_t)~digitalPinToBitMask(pin);
  SREG = oldSREG;
}

// H1 observer: coil 3 is on pin 52 = PB1 = PCINT1, the only coil pin with a pin-change interrupt. Every level change
// of the pin is counted, and separately those that happen while the pin is already an output: on an inverted
// ("Going High") driver such an edge is a charge -> idle transition, i.e. a stray spark at boot.
static volatile uint8_t s_coil3Edges;
static volatile uint8_t s_coil3EdgesAsOutput;
ISR(PCINT0_vect)
{
  s_coil3Edges++;
  if ((DDRB & _BV(PB1)) != 0U) { s_coil3EdgesAsOutput++; }
}
static void m52iCoil3WatchStart(void)
{
  const uint8_t oldSREG = SREG;
  cli();
  s_coil3Edges = 0U;
  s_coil3EdgesAsOutput = 0U;
  PCMSK0 = _BV(PCINT1);
  PCIFR = _BV(PCIF0);        // drop anything pending from before the watch
  PCICR |= _BV(PCIE0);
  SREG = oldSREG;
}
static void m52iCoil3WatchStop(void)
{
  PCICR &= (uint8_t)~_BV(PCIE0);
  PCMSK0 = 0U;
}

// H1 itself: right after setPinMapping() - i.e. before initialiseAll() reaches endCoilNCharge() - every coil pin is
// already an output at the idle level. (Upstream leaves PORT = 0 here, which is "charging" for a Going High driver.)
static void m52iCheckPreload(uint8_t igInv)
{
  char msg[24];
  for (uint8_t i = 0; i < 6U; i++) { m52iPinToPowerOnState(pgm_read_byte(&M52I_COIL_PINS[i])); }
  m52iPrepare(31);
  configPage2.nCylinders = 6;
  configPage4.sparkMode = IGN_MODE_WASTEDCOP;
  configPage4.IgInv = igInv;
  m52iCoil3WatchStart();
  setPinMapping(31);
  m52iCoil3WatchStop();
  for (uint8_t i = 0; i < 6U; i++)
  {
    const uint8_t coil = pgm_read_byte(&M52I_COIL_PINS[i]);
    snprintf_P(msg, sizeof(msg), PSTR("coil pin %u inv %u"), (unsigned)coil, (unsigned)igInv);
    TEST_ASSERT_TRUE_MESSAGE(m52iPinIsOutput(coil), msg);
    TEST_ASSERT_EQUAL_MESSAGE((igInv == GOING_HIGH), m52iPinPortBit(coil), msg);
  }
  m52iMsg(PSTR("M52_COIL3 preload edges=%ld as_output=%ld"), (long)s_coil3Edges, (long)s_coil3EdgesAsOutput);
  TEST_ASSERT_EQUAL_UINT8(0, s_coil3EdgesAsOutput);     // the level was loaded BEFORE the pin became an output
}
static void test_m52i_I6_coil_preload_going_low(void) { m52iCheckPreload(GOING_LOW); }
static void test_m52i_I6_coil_preload_going_high(void) { m52iCheckPreload(GOING_HIGH); }

static void m52iCheckBootPins(uint8_t igInv)
{
  char msg[24];
  for (uint8_t i = 0; i < 6U; i++)
  {
    m52iPinToPowerOnState(pgm_read_byte(&M52I_COIL_PINS[i]));
    m52iPinToPowerOnState(pgm_read_byte(&M52I_INJ_PINS[i]));
  }
  m52iCoil3WatchStart();
  m52iBootTune(igInv);
  m52iCoil3WatchStop();
  TEST_ASSERT_TRUE(currentStatus.initialisationComplete);
  // W8-I1 over the whole boot: coil 3 never changes level while it is an output (no charge -> idle edge = no spark).
  m52iMsg(PSTR("M52_COIL3 boot edges=%ld as_output=%ld"), (long)s_coil3Edges, (long)s_coil3EdgesAsOutput);
  TEST_ASSERT_EQUAL_UINT8(0, s_coil3EdgesAsOutput);

  TEST_ASSERT_EQUAL_UINT8(40, pinCoil1);
  TEST_ASSERT_EQUAL_UINT8(38, pinCoil2);
  TEST_ASSERT_EQUAL_UINT8(52, pinCoil3);
  TEST_ASSERT_EQUAL_UINT8(48, pinCoil4);
  TEST_ASSERT_EQUAL_UINT8(36, pinCoil5);
  TEST_ASSERT_EQUAL_UINT8(34, pinCoil6);
  for (uint8_t i = 0; i < 6U; i++)
  {
    const uint8_t coil = pgm_read_byte(&M52I_COIL_PINS[i]);
    snprintf_P(msg, sizeof(msg), PSTR("coil pin %u inv %u"), (unsigned)coil, (unsigned)igInv);
    TEST_ASSERT_TRUE_MESSAGE(m52iPinIsOutput(coil), msg);
    TEST_ASSERT_EQUAL_MESSAGE((igInv == GOING_HIGH), m52iPinPortBit(coil), msg);   // idle (non-charging) level
    const uint8_t inj = pgm_read_byte(&M52I_INJ_PINS[i]);
    snprintf_P(msg, sizeof(msg), PSTR("inj pin %u"), (unsigned)inj);
    TEST_ASSERT_TRUE_MESSAGE(m52iPinIsOutput(inj), msg);
    TEST_ASSERT_FALSE_MESSAGE(m52iPinPortBit(inj), msg);                           // injectors closed
  }

  // Wasted COP on 3 ignition channels: each schedule drives a coil pair.
  TEST_ASSERT_EQUAL_UINT8(3, maxIgnOutputs);
  TEST_ASSERT_EQUAL_UINT8(6, maxInjOutputs);
  TEST_ASSERT_TRUE(ignitionSchedule1.pStartCallback == beginCoil1and4Charge);
  TEST_ASSERT_TRUE(ignitionSchedule1.pEndCallback == endCoil1and4Charge);
  TEST_ASSERT_TRUE(ignitionSchedule2.pStartCallback == beginCoil2and5Charge);
  TEST_ASSERT_TRUE(ignitionSchedule2.pEndCallback == endCoil2and5Charge);
  TEST_ASSERT_TRUE(ignitionSchedule3.pStartCallback == beginCoil3and6Charge);
  TEST_ASSERT_TRUE(ignitionSchedule3.pEndCallback == endCoil3and6Charge);
  TEST_ASSERT_TRUE(ignitionSchedule4.pStartCallback == nullCallback);
  TEST_ASSERT_TRUE(ignitionSchedule4.pEndCallback == nullCallback);
#if IGN_CHANNELS >= 5
  TEST_ASSERT_TRUE(ignitionSchedule5.pStartCallback == nullCallback);
#endif
#if IGN_CHANNELS >= 6
  TEST_ASSERT_TRUE(ignitionSchedule6.pStartCallback == nullCallback);
#endif
}

static void test_m52i_I6_coil_boot_going_low(void) { m52iCheckBootPins(GOING_LOW); }
static void test_m52i_I6_coil_boot_going_high(void) { m52iCheckBootPins(GOING_HIGH); }

// ---------------------------------------------------------------------------------------------------------
// I7 - blank EEPROM -> BMW PnP map (Wave 8 H3); a stored board id is still honoured
// ---------------------------------------------------------------------------------------------------------
static void m52iClearPinGlobals(void)
{
  pinCoil1 = 0; pinCoil2 = 0; pinCoil3 = 0; pinCoil4 = 0; pinCoil5 = 0; pinCoil6 = 0;
  pinInjector1 = 0; pinInjector6 = 0; pinTrigger = 0;
}

static void m52iAssertBmwPnp(void)
{
  TEST_ASSERT_EQUAL_UINT8(40, pinCoil1);
  TEST_ASSERT_EQUAL_UINT8(38, pinCoil2);
  TEST_ASSERT_EQUAL_UINT8(52, pinCoil3);
  TEST_ASSERT_EQUAL_UINT8(48, pinCoil4);
  TEST_ASSERT_EQUAL_UINT8(36, pinCoil5);
  TEST_ASSERT_EQUAL_UINT8(34, pinCoil6);
  TEST_ASSERT_EQUAL_UINT8(8, pinInjector1);
  TEST_ASSERT_EQUAL_UINT8(50, pinInjector6);
  TEST_ASSERT_EQUAL_UINT8(19, pinTrigger);
}

static void test_m52i_I7_blank_eeprom_bmw_pnp(void)
{
  // 0xFF = erased AVR EEPROM, 0x00 = new FRAM; deliberately no prepare step (initialiseAll() must reset the pages itself).
  m52iClearPinGlobals();
  configPage2.pinMapping = 255;
  currentStatus.initialisationComplete = false;
  initialiseAll();
  TEST_ASSERT_TRUE(currentStatus.initialisationComplete);
  m52iAssertBmwPnp();

  m52iClearPinGlobals();
  configPage2.pinMapping = 0;
  currentStatus.initialisationComplete = false;
  initialiseAll();
  m52iAssertBmwPnp();

  // A valid stored map is untouched by the fork (v0.4 board: coil 4 on pin 50, coil 5 on 34).
  m52iClearPinGlobals();
  m52iPrepare(3);
  initialiseAll();
  TEST_ASSERT_EQUAL_UINT8(40, pinCoil1);
  TEST_ASSERT_EQUAL_UINT8(50, pinCoil4);
  TEST_ASSERT_EQUAL_UINT8(34, pinCoil5);
}

// ---------------------------------------------------------------------------------------------------------
// I1 / I2 / I3 - PW() with the X-Tau hook
// ---------------------------------------------------------------------------------------------------------
static void m52iWarmFilm(void)
{
  for (uint8_t i = 0; i < 25U; i++)
  {
    (void)PW(6000, 80, 100, 100, 1000);
    delay(2);
  }
}

static void test_m52i_I1_pw_dfco(void)
{
  m52iBootTune(GOING_LOW);
  m52iPwDefaults();
  m52iLoadCfg(0xFF);

  m52iWarmFilm();
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) != 0U);
  const int32_t wet = m52State.xtauPuddle_us;
  TEST_ASSERT_TRUE(wet > 0);

  // DFCO: corrections == 0 -> intermediate == 0. The result is strictly 0 (injOpen NOT added) and the film only dries.
  int32_t prev = wet;
  for (uint8_t i = 0; i < 12U; i++)
  {
    TEST_ASSERT_EQUAL_UINT16(0, PW(6000, 80, 100, 0, 1000));
    TEST_ASSERT_TRUE(m52State.xtauPuddle_us <= prev);
    TEST_ASSERT_TRUE(m52State.xtauPuddle_us >= 0);
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) == 0U);
    TEST_ASSERT_EQUAL_INT8(0, m52State.xtauLastCorrPct);
    prev = m52State.xtauPuddle_us;
    delay(2);
  }
  TEST_ASSERT_TRUE(prev < wet);

  // VE == 0 and REQ_FUEL == 0 are the other ways to an intermediate of 0.
  TEST_ASSERT_EQUAL_UINT16(0, PW(6000, 0, 100, 100, 1000));
  TEST_ASSERT_EQUAL_UINT16(0, PW(0, 80, 100, 100, 1000));
  // Erased / zeroed Page 15: upstream DFCO result, no state.
  m52iLoadCfg(0x00);
  TEST_ASSERT_EQUAL_UINT16(0, PW(6000, 80, 100, 0, 1000));
  TEST_ASSERT_EQUAL_INT32(0, m52State.xtauPuddle_us);
  memset(m52iCfg(), 0xFF, sizeof(struct m52_adv_config_t));
  m52AdvInit();
  TEST_ASSERT_EQUAL_UINT16(0, PW(6000, 80, 100, 0, 1000));
  TEST_ASSERT_EQUAL_UINT16(m52iRefPw(6000, 80, 100, 1000, NULL), PW(6000, 80, 100, 100, 1000));
  TEST_ASSERT_EQUAL_INT32(0, m52State.xtauPuddle_us);
}

static void m52iAssertMaskedCut(uint8_t outputs, uint8_t channels, uint16_t expected)
{
  m52iWarmFilm();
  const int32_t wet = m52State.xtauPuddle_us;
  TEST_ASSERT_TRUE(wet > 0);
  maxInjOutputs = outputs;
  fuelChannelsOn = channels;
  int32_t prev = wet;
  for (uint8_t i = 0; i < 10U; i++)
  {
    TEST_ASSERT_EQUAL_UINT16(expected, PW(6000, 80, 100, 100, 1000));     // uncorrected base + injOpen
    TEST_ASSERT_TRUE(m52State.xtauPuddle_us <= prev);
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) == 0U);
    prev = m52State.xtauPuddle_us;
    delay(2);
  }
  TEST_ASSERT_TRUE(prev < wet);                                           // the film dried during the cut
  maxInjOutputs = 3;
  fuelChannelsOn = 0xFF;
}

static void m52iAssertNotMasked(uint8_t outputs, uint8_t channels, uint16_t uncorrected)
{
  maxInjOutputs = outputs;
  fuelChannelsOn = channels;
  // Right after a cut the film is below equilibrium: the model must be live again and enrich.
  const uint16_t pw = PW(6000, 80, 100, 100, 1000);
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) != 0U);
  TEST_ASSERT_TRUE(pw > uncorrected);
  maxInjOutputs = 3;
  fuelChannelsOn = 0xFF;
}

static void test_m52i_I2_pw_masked_cut(void)
{
  m52iBootTune(GOING_LOW);
  m52iPwDefaults();

  // Reference: the same input with X-Tau OFF (== upstream PW).
  m52iLoadCfg((uint8_t)(0xFFU & ~M52_FLAG_XTAU));
  const uint16_t plain = PW(6000, 80, 100, 100, 1000);
  TEST_ASSERT_EQUAL_UINT16(m52iRefPw(6000, 80, 100, 1000, NULL), plain);
  TEST_ASSERT_TRUE(plain > 1000U);

  m52iLoadCfg(0xFF);
  m52iAssertMaskedCut(3, 0x00, plain);      // every channel off
  m52iAssertNotMasked(3, 0x04, plain);      // one of the 3 active outputs still on -> not a cut
  m52iAssertMaskedCut(3, 0xF8, plain);      // only bits above maxInjOutputs set -> still a full cut
  m52iAssertNotMasked(3, 0x01, plain);
  m52iAssertMaskedCut(6, 0xC0, plain);      // production: sequential, 6 outputs
  m52iAssertNotMasked(6, 0x20, plain);
  m52iAssertMaskedCut(8, 0x00, plain);
  m52iAssertNotMasked(8, 0x80, plain);
}

static void test_m52i_I3_pw_limits(void)
{
  static const uint16_t reqs[4] PROGMEM = { 1060, 6000, 20000, 32767 };
  static const uint16_t corrs[6] PROGMEM = { 100, 511, 512, 1023, 1024, 1500 };
  static const uint16_t opens[3] PROGMEM = { 0, 1000, 2000 };
  char msg[40];

  m52iBootTune(GOING_LOW);
  m52iPwDefaults();
  for (uint8_t mode = 0; mode < 2U; mode++)
  {
    m52iLoadCfg((mode == 0U) ? 0x00U : (uint8_t)(0xFFU & ~M52_FLAG_XTAU));   // module zeroed / X-Tau flag off
    for (uint8_t r = 0; r < 4U; r++)
    {
      for (uint8_t c = 0; c < 6U; c++)
      {
        for (uint8_t o = 0; o < 3U; o++)
        {
          const uint16_t req = pgm_read_word(&reqs[r]);
          const uint16_t corr = pgm_read_word(&corrs[c]);
          const uint16_t open = pgm_read_word(&opens[o]);
          uint32_t base = 0;
          const uint16_t expected = m52iRefPw(req, 100, corr, open, &base);
          const uint16_t pw = PW((int)req, 100, 100, corr, (int)open);
          snprintf_P(msg, sizeof(msg), PSTR("req %u corr %u open %u"), (unsigned)req, (unsigned)corr, (unsigned)open);
          TEST_ASSERT_EQUAL_UINT16_MESSAGE(expected, pw, msg);
          TEST_ASSERT_TRUE_MESSAGE(base > 0UL, msg);
          TEST_ASSERT_TRUE_MESSAGE(pw >= open, msg);
          TEST_ASSERT_EQUAL_INT32_MESSAGE(0, m52State.xtauPuddle_us, msg);
        }
      }
    }
  }
  // The fork clamp: a base above 65000 us is 65000 before injOpen (upstream would return 65535 with injOpen 0).
  TEST_ASSERT_EQUAL_UINT16(65000U, PW(32767, 100, 100, 1500, 0));
  TEST_ASSERT_EQUAL_UINT16(65535U, PW(32767, 100, 100, 1500, 1000));
  TEST_ASSERT_EQUAL_UINT16(65534U, PW(32767, 100, 100, 1500, 534));
}

// ---------------------------------------------------------------------------------------------------------
// I4 - getVE1() / getAdvance1() on the ITB blended load axis (Wave 4)
// ---------------------------------------------------------------------------------------------------------
// RPM axis 500..8000 step 500, load axis 0..105 step 7, value = zBase + 7 * loadIndex (== zBase + load on the axis).
template <typename table3d_t>
static void m52iFillTable(table3d_t &table, uint8_t zBase)
{
  uint16_t x = 500U;
  for (table_axis_iterator it = table.axisX.begin(); !it.at_end(); ++it) { *it = x; x = (uint16_t)(x + 500U); }
  uint16_t y = 0U;
  for (table_axis_iterator it = table.axisY.begin(); !it.at_end(); ++it) { *it = y; y = (uint16_t)(y + 7U); }
  uint8_t row = 0U;
  for (table_value_iterator itZ = table.values.begin(); !itZ.at_end(); ++itZ)
  {
    for (table_row_iterator itRow = *itZ; !itRow.at_end(); ++itRow) { *itRow = (uint8_t)(zBase + (7U * row)); }
    row++;
  }
  invalidate_cache(&table.get_value_cache);
}

static void m52iSetOperatingPoint(uint16_t rpm, uint8_t mapKpa, uint8_t baro, uint8_t tpsPct2)
{
  currentStatus.RPM = rpm;
  currentStatus.RPMdiv100 = (uint8_t)(rpm / 100U);
  currentStatus.MAP = mapKpa;
  currentStatus.baro = baro;
  currentStatus.TPS = tpsPct2;
  m52State.nlTpsPct2 = tpsPct2;
}

static void test_m52i_I4_itb_load_axis(void)
{
  // { rpm, MAP, baro, TPS (0.5 %), expected ITB load } - expected values are the host results (tests/test_m52_advanced.cpp, W10-T7).
  static const uint16_t points[8][5] PROGMEM = {
    {  800,  34,  92,   0, 20 }, { 2500,  82,  92,  18, 50 }, { 5500,  92,  92, 200, 100 }, { 3000,  60, 100,  30, 52 },
    { 3000,  45, 100,  10, 25 }, { 6500, 100, 100, 120, 73 }, { 1500,  95,  95,  14, 50 }, { 4000,  30,  98,  27, 29 } };
  char msg[40];

  m52iBootTune(GOING_LOW);
  configPage2.fuelAlgorithm = LOAD_SOURCE_MAP;
  configPage2.ignAlgorithm = LOAD_SOURCE_MAP;
  m52iFillTable(fuelTable, 20);
  m52iFillTable(ignitionTable, (uint8_t)(OFFSET_IGNITION + 5));
  // Fill orientation self-check: value == 20 + load on the axis, flat across RPM.
  TEST_ASSERT_EQUAL_UINT8(20 + 49, get3DTableValue(&fuelTable, 49, 3000));
  TEST_ASSERT_EQUAL_UINT8(20 + 98, get3DTableValue(&fuelTable, 98, 6500));

  for (uint8_t i = 0; i < 8U; i++)
  {
    const uint16_t rpm = pgm_read_word(&points[i][0]);
    const uint8_t mapKpa = (uint8_t)pgm_read_word(&points[i][1]);
    const uint8_t baro = (uint8_t)pgm_read_word(&points[i][2]);
    const uint8_t tps = (uint8_t)pgm_read_word(&points[i][3]);
    const uint8_t golden = (uint8_t)pgm_read_word(&points[i][4]);
    snprintf_P(msg, sizeof(msg), PSTR("point %u"), (unsigned)i);
    m52iSetOperatingPoint(rpm, mapKpa, baro, tps);

    // ITB fuel ON (bit 1), ign/VVT ON (bit 6)
    m52iLoadCfg(0xFF);
    m52State.nlTpsPct2 = tps;
    uint8_t ve = getVE1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(golden, currentStatus.fuelLoad, msg);
    TEST_ASSERT_EQUAL_UINT8_MESSAGE(golden, m52State.itbLoad, msg);
    TEST_ASSERT_EQUAL_UINT8_MESSAGE(m52CalcITBLoad(M52_CFG, mapKpa, baro, rpm, tps), golden, msg);
    TEST_ASSERT_UINT8_WITHIN_MESSAGE(1, (uint8_t)(20U + golden), ve, msg);
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(golden, currentStatus.ignLoad, msg);
    TEST_ASSERT_TRUE_MESSAGE((m52State.statusFlags & M52_STAT_ITB_IGN_ON) != 0U, msg);

    // ITB fuel ON, ign/VVT OFF -> ignition stays on MAP
    m52iLoadCfg((uint8_t)(0xFFU & ~M52_FLAG_ITB_IGN_VVT));
    m52State.nlTpsPct2 = tps;
    (void)getVE1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(golden, currentStatus.fuelLoad, msg);
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.ignLoad, msg);
    TEST_ASSERT_TRUE_MESSAGE((m52State.statusFlags & M52_STAT_ITB_IGN_ON) == 0U, msg);

    // ITB fuel OFF (bit 6 alone must not route anything) -> upstream speed density on both
    m52iLoadCfg((uint8_t)(0xFFU & ~M52_FLAG_ITB_LOAD));
    ve = getVE1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.fuelLoad, msg);
    TEST_ASSERT_UINT8_WITHIN_MESSAGE(1, (uint8_t)(20U + mapKpa), ve, msg);
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.ignLoad, msg);

    // Erased EEPROM (0xFF) and zeroed page -> upstream
    memset(m52iCfg(), 0xFF, sizeof(struct m52_adv_config_t));
    m52AdvInit();
    (void)getVE1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.fuelLoad, msg);
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.ignLoad, msg);
    m52iLoadCfg(0x00);
    (void)getVE1();
    TEST_ASSERT_EQUAL_INT16_MESSAGE(mapKpa, currentStatus.fuelLoad, msg);
  }
}

// ---------------------------------------------------------------------------------------------------------
// I5 - checkRevLimit(): hard-cut hysteresis, soft-limit timeout, upstream-transparent bypass, catalyst interlock
// ---------------------------------------------------------------------------------------------------------
// RPM and RPMdiv100 exactly as loop() publishes them (speeduino.ino: RPMdiv100 = div100(RPM), which ROUNDS to nearest).
static void m52iSetRpm(uint16_t rpm)
{
  currentStatus.RPM = rpm;
  currentStatus.RPMdiv100 = (uint8_t)div100(rpm);
}

static bool m52iRevCut(uint16_t rpm)
{
  m52iSetRpm(rpm);
  const uint8_t limit = checkRevLimit();
  TEST_ASSERT_EQUAL_UINT8(68, limit);
  const bool hrd = BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM) != 0;
  TEST_ASSERT_EQUAL(hrd, BIT_CHECK(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_RPM) != 0);
  return hrd;
}

static void test_m52i_I5_rev_limit(void)
{
  static const uint16_t seqRpm[6] PROGMEM = { 6750, 6800, 6720, 6681, 6680, 200 };
  static const uint8_t seqCut[6] PROGMEM = { 0, 1, 1, 1, 0, 0 };
  char msg[32];

  m52iBootTune(GOING_LOW);
  configPage6.engineProtectType = PROTECT_CUT_FUEL;
  configPage9.hardRevMode = HARD_REV_FIXED;
  configPage4.HardRevLim = 68;
  configPage4.SoftRevLim = 66;
  configPage4.SoftLimMax = 10;

  // Bit 7 ON (fine +50 rpm, hysteresis 120 rpm): trips at 6800, holds down to 6681, releases at 6680.
  m52iLoadCfg(0xFF);
  softLimitTime = 0;
  for (uint8_t i = 0; i < 6U; i++)
  {
    snprintf_P(msg, sizeof(msg), PSTR("seq %u"), (unsigned)i);
    TEST_ASSERT_EQUAL_MESSAGE(pgm_read_byte(&seqCut[i]) != 0U, m52iRevCut(pgm_read_word(&seqRpm[i])), msg);
  }
  TEST_ASSERT_EQUAL_UINT8(0, m52State.revHardLatched);
  // Soft-limit timeout with the fine soft limit (6650 rpm): needs time >= SoftLimMax AND rpm >= 6650.
  softLimitTime = 9;  TEST_ASSERT_FALSE(m52iRevCut(6700));
  softLimitTime = 10; TEST_ASSERT_FALSE(m52iRevCut(6649));
  softLimitTime = 10; TEST_ASSERT_TRUE(m52iRevCut(6650));
  softLimitTime = 0;  TEST_ASSERT_FALSE(m52iRevCut(6650));

  // Protection off: no cut flag, "no limit" returned.
  configPage6.engineProtectType = PROTECT_CUT_OFF;
  m52iLoadCfg(0xFF);
  currentStatus.RPM = 7500;
  currentStatus.RPMdiv100 = 75;
  TEST_ASSERT_EQUAL_UINT8(UINT8_MAX, checkRevLimit());
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM));
  configPage6.engineProtectType = PROTECT_CUT_FUEL;

  // Catalyst interlock (Wave 6): Spark Only is never honoured.
  TEST_ASSERT_EQUAL_UINT8(PROTECT_CUT_FUEL, m52CatalystSafeProtectType(PROTECT_CUT_IGN));
  TEST_ASSERT_EQUAL_UINT8(PROTECT_CUT_FUEL, m52CatalystSafeProtectType(PROTECT_CUT_FUEL));
  TEST_ASSERT_EQUAL_UINT8(PROTECT_CUT_BOTH, m52CatalystSafeProtectType(PROTECT_CUT_BOTH));
  TEST_ASSERT_EQUAL_UINT8(PROTECT_CUT_OFF, m52CatalystSafeProtectType(PROTECT_CUT_OFF));
}

// I5b - module off (Bit 7 clear), zeroed page, erased EEPROM: the limiter must be bit-identical to upstream 202501.7
// (Wave 6 W6-I3, AVR rule 6 "bypass 100 % transparent"). Upstream only looks at RPMdiv100, and loop() publishes
// RPMdiv100 = div100(RPM) with round-to-nearest, so upstream acts from (limit * 100 - 50) rpm.
extern int8_t correctionSoftRevLimit(int8_t advance);

static void m52iSelectBypass(uint8_t mode)
{
  if (mode == 0U) { m52iLoadCfg((uint8_t)(0xFFU & ~M52_FLAG_REV_HYST)); }
  else if (mode == 1U) { m52iLoadCfg(0x00); }
  else { memset(m52iCfg(), 0xFF, sizeof(struct m52_adv_config_t)); m52AdvInit(); }
}

static void m52iFailRev(const char *what_P, uint8_t mode, uint16_t rpm, uint8_t t)
{
  char msg[48];
  snprintf_P(msg, sizeof(msg), PSTR("%S mode %u rpm %u t %u"), what_P, (unsigned)mode, (unsigned)rpm, (unsigned)t);
  TEST_FAIL_MESSAGE(msg);
}

static void test_m52i_I5_rev_bypass_upstream(void)
{
  static const uint8_t gridTime[3] PROGMEM = { 0, 10, 11 };

  m52iBootTune(GOING_LOW);
  configPage4.HardRevLim = 68;
  configPage4.SoftRevLim = 66;
  configPage4.SoftLimMax = 10;
  configPage4.SoftLimRetard = 5;
  configPage2.SoftLimitMode = SOFT_LIMIT_FIXED;
  BIT_CLEAR(LOOP_TIMER, BIT_TIMER_10HZ);
  populate_2dtable(&coolantProtectTable, 68, 0);          // coolant-based limit: 6800 rpm at any temperature

  uint16_t hardEdges = 0;
  uint16_t softEdges = 0;
  for (uint8_t mode = 0; mode < 3U; mode++)
  {
    // Hard cut, fixed limit: RPMdiv100 >= HardRevLim || (softLimitTime > SoftLimMax && RPMdiv100 >= SoftRevLim)
    configPage6.engineProtectType = PROTECT_CUT_FUEL;
    configPage9.hardRevMode = HARD_REV_FIXED;
    m52iSelectBypass(mode);
    // A latch left over from a run with the module on must be dropped (and must not cut) once the module is off.
    m52State.revHardLatched = 1U;
    m52State.statusFlags |= M52_STAT_REV_HARD_LATCH;
    softLimitTime = 0;
    TEST_ASSERT_FALSE(m52iRevCut(6700));
    TEST_ASSERT_EQUAL_UINT8(0, m52State.revHardLatched);
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_REV_HARD_LATCH) == 0U);
    for (uint8_t t = 0; t < 3U; t++)
    {
      bool prev = false;
      for (uint16_t rpm = 6000U; rpm <= 7000U; rpm++)     // every rpm (spec W10-T9)
      {
        softLimitTime = pgm_read_byte(&gridTime[t]);
        m52iSetRpm(rpm);
        const bool upstream = (currentStatus.RPMdiv100 >= configPage4.HardRevLim) ||
                              ((softLimitTime > configPage4.SoftLimMax) && (currentStatus.RPMdiv100 >= configPage4.SoftRevLim));
        if (m52iRevCut(rpm) != upstream) { m52iFailRev(PSTR("fixed"), mode, rpm, softLimitTime); }
        if (m52State.revHardLatched != 0U) { m52iFailRev(PSTR("latch"), mode, rpm, softLimitTime); }
        if (upstream != prev)
        {
          // The upstream edge sits 50 rpm below the nominal limit (rounding of RPMdiv100): 6750, or 6550 after the soft timeout.
          if (rpm != ((pgm_read_byte(&gridTime[t]) > configPage4.SoftLimMax) ? 6550U : 6750U)) { m52iFailRev(PSTR("edge"), mode, rpm, softLimitTime); }
          hardEdges++;
          prev = upstream;
        }
      }
    }
    softLimitTime = 0;

    // Hard cut, coolant-based limit L: RPMdiv100 > L
    configPage9.hardRevMode = HARD_REV_COOLANT;
    m52State.revHardLatched = 1U;
    m52iSetRpm(6700);
    (void)checkRevLimit();
    TEST_ASSERT_EQUAL_UINT8(0, m52State.revHardLatched);
    TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM));
    for (uint16_t rpm = 6000U; rpm <= 7000U; rpm++)
    {
      m52iSetRpm(rpm);
      const bool upstream = (currentStatus.RPMdiv100 > 68U);
      if (checkRevLimit() != 68U) { m52iFailRev(PSTR("coolant limit"), mode, rpm, 0); }
      if ((BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM) != 0) != upstream) { m52iFailRev(PSTR("coolant"), mode, rpm, 0); }
      if ((BIT_CHECK(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_COOLANT) != 0) != upstream) { m52iFailRev(PSTR("coolant bit"), mode, rpm, 0); }
      if (upstream != (rpm >= 6850U)) { m52iFailRev(PSTR("coolant edge"), mode, rpm, 0); }
    }
    configPage9.hardRevMode = HARD_REV_FIXED;

    // Soft (spark-retard) limiter: only for Spark Only / Both, active when RPMdiv100 >= SoftRevLim
    for (uint16_t rpm = 6000U; rpm <= 7000U; rpm++)
    {
      m52iSetRpm(rpm);
      softLimitTime = 0;
      const bool upstream = (currentStatus.RPMdiv100 >= configPage4.SoftRevLim);
      configPage6.engineProtectType = PROTECT_CUT_IGN;
      if (correctionSoftRevLimit(20) != (upstream ? (int8_t)configPage4.SoftLimRetard : (int8_t)20)) { m52iFailRev(PSTR("soft"), mode, rpm, 0); }
      if ((BIT_CHECK(currentStatus.status2, BIT_STATUS2_SFTLIM) != 0) != upstream) { m52iFailRev(PSTR("sftlim"), mode, rpm, 0); }
      if (upstream != (rpm >= 6550U)) { m52iFailRev(PSTR("soft edge"), mode, rpm, 0); }
      if (upstream && (rpm == 6550U)) { softEdges++; }
      configPage6.engineProtectType = PROTECT_CUT_FUEL;                       // upstream: no spark retard on Fuel Only
      if (correctionSoftRevLimit(20) != 20) { m52iFailRev(PSTR("soft fuel-only"), mode, rpm, 0); }
      if (BIT_CHECK(currentStatus.status2, BIT_STATUS2_SFTLIM) != 0) { m52iFailRev(PSTR("sftlim fuel-only"), mode, rpm, 0); }
    }
  }
  softLimitTime = 0;
  TEST_ASSERT_EQUAL_UINT16(9, hardEdges);                 // 3 configurations x 3 soft-limit times, one edge each
  TEST_ASSERT_EQUAL_UINT16(3, softEdges);
}

// I5c - Bit 7 ON (the tune): exact-rpm limiter, unchanged by the bypass fix: trips at 6800, releases at <= 6680,
// fine soft limit at 6650 also on Fuel Only (every rpm, up then down).
static void test_m52i_I5_rev_hyst_sweep(void)
{
  m52iBootTune(GOING_LOW);
  configPage6.engineProtectType = PROTECT_CUT_FUEL;
  configPage9.hardRevMode = HARD_REV_FIXED;
  configPage4.HardRevLim = 68;
  configPage4.SoftRevLim = 66;
  configPage4.SoftLimMax = 10;
  configPage4.SoftLimRetard = 5;
  configPage2.SoftLimitMode = SOFT_LIMIT_FIXED;
  BIT_CLEAR(LOOP_TIMER, BIT_TIMER_10HZ);
  m52iLoadCfg(0xFF);
  softLimitTime = 0;
  for (uint16_t rpm = 6000U; rpm <= 7000U; rpm++)         // rising
  {
    if (m52iRevCut(rpm) != (rpm >= 6800U)) { m52iFailRev(PSTR("hyst up"), 9, rpm, 0); }
    if ((correctionSoftRevLimit(20) == 5) != (rpm >= 6650U)) { m52iFailRev(PSTR("soft up"), 9, rpm, 0); }
  }
  for (uint16_t rpm = 7000U; rpm >= 6000U; rpm--)         // falling: latched down to 6681
  {
    if (m52iRevCut(rpm) != (rpm > 6680U)) { m52iFailRev(PSTR("hyst down"), 9, rpm, 0); }
    if ((correctionSoftRevLimit(20) == 5) != (rpm >= 6650U)) { m52iFailRev(PSTR("soft down"), 9, rpm, 0); }
  }
  TEST_ASSERT_EQUAL_UINT8(0, m52State.revHardLatched);
  // Coolant-based limit with Bit 7 ON: same latch on L * 100 (6800 / 6680).
  configPage9.hardRevMode = HARD_REV_COOLANT;
  populate_2dtable(&coolantProtectTable, 68, 0);
  m52AdvInit();
  for (uint16_t rpm = 6600U; rpm <= 6900U; rpm++)
  {
    m52iSetRpm(rpm);
    (void)checkRevLimit();
    if ((BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM) != 0) != (rpm >= 6800U)) { m52iFailRev(PSTR("cool up"), 9, rpm, 0); }
  }
  for (uint16_t rpm = 6900U; rpm >= 6600U; rpm--)
  {
    m52iSetRpm(rpm);
    (void)checkRevLimit();
    if ((BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM) != 0) != (rpm > 6680U)) { m52iFailRev(PSTR("cool down"), 9, rpm, 0); }
  }
  configPage9.hardRevMode = HARD_REV_FIXED;
}

// ---------------------------------------------------------------------------------------------------------
// I8 - m52XTauFuelHook(): bit-exact parity with the host model over a deterministic drive cycle
// ---------------------------------------------------------------------------------------------------------
// Golden values printed by tests/test_m52_advanced.cpp (M52_PRINT_W10_GOLDEN=1) and checked there against this array.
static const uint16_t W10_I8_GOLDEN_PW[224] PROGMEM = {
  4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000,
  4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000,
  4000, 4000, 4000, 4000, 4000, 4000, 4000, 4000, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 11688, 11301, 10968, 10685,
  10441, 10233, 10055, 9903, 9774, 9662, 9566, 9484, 9414, 9354, 9303, 9259, 9223, 9190, 9163, 9140,
  9119, 9102, 9088, 9075, 9063, 9054, 9048, 9040, 9035, 9029, 9025, 9022, 9018, 9015, 9014, 9011,
  9010, 9009, 9007, 9006, 5000, 5000, 5000, 5000, 5000, 5000, 5000, 5000, 5000, 5000, 6970, 7100,
  7174, 7123, 7253, 6358, 6601, 6731, 6859, 6980, 3000, 3000, 3000, 3000, 3000, 12001, 12001, 12001,
  12001, 12001, 12000, 12000, 12000, 12000, 12000, 12000, 12000, 12000, 12000, 12000, 65000, 65000, 65000, 65000
};
// Wall-film mass (us) after steps 39, 139, 179, 189, 199 and 219.
static const int32_t W10_I8_GOLDEN_PUDDLE[6] PROGMEM = { 4439, 0, 10938, 3666, 8883, 42682 };

struct M52iStep { uint32_t base; uint16_t rpm; int16_t clt; uint16_t dt; bool allOff; };

// Keep identical to w10I8Step() in tests/test_m52_advanced.cpp.
static void m52iI8Step(uint16_t i, struct M52iStep &s)
{
  static const uint16_t dts[10] PROGMEM = { 0, 7, 23, 0, 150, 499, 501, 1, 20, 20 };
  s.dt = 20U; s.allOff = false; s.clt = 80; s.rpm = 3000U; s.base = 4000UL;          // 0..39: steady state
  if (i < 40U) { }
  else if (i < 140U) { s.base = 0UL; s.rpm = (uint16_t)(3000U - (10U * (i - 40U))); }  // DFCO, 2 s
  else if (i < 180U) { s.base = 9000UL; s.rpm = 3500U; }                               // tip-in
  else if (i < 190U) { s.base = 5000UL; s.allOff = true; }                             // masked fuel cut
  else if (i < 200U) { s.dt = pgm_read_word(&dts[i - 190U]); s.base = 6000UL + (100UL * (i - 190U)); s.rpm = 4200U; }   // irregular loop time
  else if (i < 205U) { s.base = 3000UL; s.rpm = 300U; }                                // cranking: bypass
  else if (i < 220U) { s.base = 12000UL; s.rpm = 1200U; s.clt = -10; }                 // cold re-entry
  else { s.base = 200000UL; s.rpm = 6000U; s.clt = 95; }                               // base above the 65000 us clamp
}

static void test_m52i_I8_xtau_hook_golden(void)
{
  char msg[24];
  m52iLoadCfg(0xFF);
  uint32_t nowMs = 1000UL;
  uint8_t puddleIdx = 0;
  for (uint16_t i = 0; i < 224U; i++)
  {
    struct M52iStep s;
    m52iI8Step(i, s);
    nowMs += s.dt;
    const uint16_t pw = m52XTauFuelHook(M52_CFG, s.base, s.allOff, s.clt, s.rpm, nowMs);
    snprintf_P(msg, sizeof(msg), PSTR("step %u"), (unsigned)i);
    TEST_ASSERT_EQUAL_UINT16_MESSAGE(pgm_read_word(&W10_I8_GOLDEN_PW[i]), pw, msg);
    if ((i == 39U) || (i == 139U) || (i == 179U) || (i == 189U) || (i == 199U) || (i == 219U))
    {
      TEST_ASSERT_EQUAL_INT32_MESSAGE((int32_t)pgm_read_dword(&W10_I8_GOLDEN_PUDDLE[puddleIdx]), m52State.xtauPuddle_us, msg);
      puddleIdx++;
    }
  }
  TEST_ASSERT_EQUAL_UINT8(6, puddleIdx);
}

// ---------------------------------------------------------------------------------------------------------
// I10 - stack depth of the main-loop fuel / ignition / protection path (spec S4, invariant freeRAM >= 250 B)
// ---------------------------------------------------------------------------------------------------------
#define M52I_STACK_LIMIT 450U    // 700 B free in production - 250 B margin of the Co-Pilot Burn lock

static void test_m52i_I10_loop_stack(void)
{
  m52iBootTune(GOING_LOW);
  m52iPwDefaults();
  maxInjOutputs = 6;
  configPage2.fuelAlgorithm = LOAD_SOURCE_MAP;
  configPage2.ignAlgorithm = LOAD_SOURCE_MAP;
  m52iFillTable(fuelTable, 20);
  m52iFillTable(ignitionTable, (uint8_t)(OFFSET_IGNITION + 5));
  // Neutral (100 %) fuel-correction curves: with zeroed tables correctionsFuel() returns 0 and PW() would only ever
  // take the DFCO branch.
  populate_2dtable(&WUETable, 100, 0);
  populate_2dtable(&injectorVCorrectionTable, 100, 0);
  populate_2dtable(&IATDensityCorrectionTable, 100, 0);
  populate_2dtable(&baroFuelTable, 100, 0);
  // Closed-loop EGO enabled so that the Wave 7 hooks are on the measured path.
  configPage6.egoType = EGO_TYPE_WIDE;
  configPage6.egoAlgorithm = EGO_ALGORITHM_SIMPLE;
  configPage6.egoLimit = 10;
  configPage6.egoCount = 1;
  configPage6.egoTemp = 60;
  configPage6.egoRPM = 10;
  configPage6.egoTPSMax = 200;
  configPage6.ego_max = 200;
  configPage6.ego_min = 70;
  configPage6.ego_sdelay = 5;
  configPage9.egoMAPMax = 100;
  configPage9.egoMAPMin = 0;
  configPage6.engineProtectType = PROTECT_CUT_FUEL;
  configPage9.hardRevMode = HARD_REV_FIXED;
  configPage4.HardRevLim = 68;
  configPage4.SoftRevLim = 66;
  configPage4.SoftLimMax = 10;
  currentStatus.runSecs = 100;
  currentStatus.O2ADC = 512U;
  currentStatus.O2 = 150;
  currentStatus.afrTarget = 147;
  currentStatus.egoCorrection = 100;
  currentStatus.IAT = 30;
  BIT_SET(currentStatus.engine, BIT_ENGINE_RUN);
  m52iSetOperatingPoint(3000, 60, 100, 30);
  m52iLoadCfg(0xFF);
  m52State.nlTpsPct2 = 30U;

  m52iPaintTight();                          // fresh paint with an ~8 B guard: measure this path only
  const uint16_t refSp = SP;
  const uint16_t painted = freeRam();
  TEST_ASSERT_TRUE(painted > 500U);          // a path deeper than this could not be measured
  const uint16_t floorB = (uint16_t)(refSp - (uint16_t)(m52iHeapEnd() + painted));     // unpainted gap = resolution
  TEST_ASSERT_TRUE(floorB <= 48U);

  for (uint8_t i = 0; i < 4U; i++)
  {
    if (i == 2U) { m52iSetOperatingPoint(6700, 95, 100, 200); }     // WOT near the limiter: AN zone, EGO hi-load, soft limit
    currentStatus.corrections = correctionsFuel();
    currentStatus.VE1 = getVE1();
    currentStatus.advance1 = getAdvance1();
    currentStatus.PW1 = PW(6000, currentStatus.VE1, currentStatus.MAP, currentStatus.corrections, 1000);
    (void)checkRevLimit();
    delay(2);
  }

  const uint16_t left = freeRam();
  TEST_ASSERT_TRUE(left < painted);          // the path really went below the paint guard: `used` is a measurement
  const uint16_t used = (uint16_t)(refSp - (uint16_t)(m52iHeapEnd() + left));
  m52iMsg(PSTR("M52_STACK used=%ld ref_sp=0x%04lX"), (long)used, (long)refSp);
  m52iMsg(PSTR("M52_STACK_FLOOR floor=%ld painted=%ld"), (long)floorB, (long)painted);
  TEST_ASSERT_TRUE(used > floorB);
  TEST_ASSERT_TRUE_MESSAGE(used <= M52I_STACK_LIMIT, "loop path stack above 450 B");
  // The hooks were on the path (fuel flowing, not the DFCO shortcut).
  m52iMsg(PSTR("M52_STACK_PATH corrections=%ld pw1=%ld"), (long)currentStatus.corrections, (long)currentStatus.PW1);
  TEST_ASSERT_TRUE(currentStatus.corrections >= 80U);
  TEST_ASSERT_TRUE(currentStatus.corrections <= 130U);
  TEST_ASSERT_TRUE(currentStatus.PW1 > 1000U);
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_XTAU_ACTIVE) != 0U);
  TEST_ASSERT_EQUAL_UINT8(100, m52State.itbLoad);
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_EGO_HILOAD) != 0U);
}

// ---------------------------------------------------------------------------------------------------------
// Wave 11 (W11-T3): the firmware's own serialReceive() / processSerialCommand() (comms.cpp, production flags), fed
// through the public pPrimarySerial seam. Nothing in production is made public for this: the wire below is a Stream
// that generates the request byte by byte and checks the reply on the fly (no 264 B buffers in the test's SRAM).
// Not covered here (host model + bench only): a valid 't' calibration load (EEPROM writes) and 'U' with RPM == 0 and
// reset control enabled (it blocks waiting for the next byte, then resets the MCU).
// ---------------------------------------------------------------------------------------------------------
extern uint32_t serialReceiveStartTime;   // comms.cpp

#define M52I_RC_OK       0x00U
#define M52I_RC_TIMEOUT  0x80U
#define M52I_RC_CRC_ERR  0x82U
#define M52I_RC_RANGE    0x84U
#define M52I_RC_BUSY     0x85U

#define M52I_CRC_GOOD    0U
#define M52I_CRC_BAD     1U
#define M52I_CRC_ABSENT  2U   // frame cut right after the payload bytes that were supplied
#define M52I_NO_BYTES    3U   // nothing at all on the wire

// Independent bitwise CRC-32 (IEEE 802.3, reflected) - not the FastCRC table the firmware uses.
static uint32_t m52iCrcStep(uint32_t crc, uint8_t b)
{
  crc ^= b;
  for (uint8_t k = 0; k < 8U; k++) { crc = ((crc & 1UL) != 0UL) ? ((crc >> 1U) ^ 0xEDB88320UL) : (crc >> 1U); }
  return crc;
}

class M52iWire : public Stream
{
public:
  // Request: 2-byte big-endian length + payload + CRC-32 (big endian).
  uint8_t  head[7];     // first payload bytes (command, page, offset, length)
  uint8_t  headLen;
  uint16_t declLen;     // length announced in the frame header
  uint16_t sentLen;     // payload bytes really supplied; byte i >= headLen is (uint8_t)(seed + i * 7)
  uint8_t  seed;
  uint8_t  crcMode;
  uint32_t reqCrc;
  uint16_t rxPos;
  uint16_t rxTotal;
  uint16_t rxArrived;   // bytes of the request that already reached the ECU (arm(): all of them)
  // Reply.
  uint16_t txCount;
  uint8_t  txFirst[4];  // length hi, length lo, return code, first data byte
  uint8_t  txTail[4];   // last four bytes == CRC field
  uint32_t txCrc;       // running CRC-32 of reply bytes [2, txCount - 4)
  uint8_t  expPage;     // page whose content the reply data must equal (0xFF = no comparison)
  uint16_t expOffset;
  uint16_t mismatches;

  uint8_t payloadByte(uint16_t i) const { return (i < headLen) ? head[i] : (uint8_t)(seed + (uint8_t)(i * 7U)); }

  uint8_t reqByte(uint16_t pos) const
  {
    if (pos == 0U) { return (uint8_t)(declLen >> 8U); }
    if (pos == 1U) { return (uint8_t)(declLen & 0xFFU); }
    pos = (uint16_t)(pos - 2U);
    if (pos < sentLen) { return payloadByte(pos); }
    pos = (uint16_t)(pos - sentLen);
    return (uint8_t)(reqCrc >> (8U * (3U - pos)));
  }

  void arm(void)
  {
    uint32_t crc = 0xFFFFFFFFUL;
    for (uint16_t i = 0; i < sentLen; i++) { crc = m52iCrcStep(crc, payloadByte(i)); }
    reqCrc = crc ^ 0xFFFFFFFFUL;
    if (crcMode == M52I_CRC_BAD) { reqCrc ^= 0x00010000UL; }
    rxPos = 0U;
    rxTotal = (crcMode == M52I_NO_BYTES) ? 0U : (uint16_t)(2U + sentLen + ((crcMode == M52I_CRC_ABSENT) ? 0U : 4U));
    rxArrived = rxTotal;
    txCount = 0U;
    txCrc = 0xFFFFFFFFUL;
    mismatches = 0U;
    memset(txFirst, 0, sizeof(txFirst));
    memset(txTail, 0, sizeof(txTail));
  }

  int available(void) { return (int)(rxArrived - rxPos); }
  int peek(void) { return (rxPos < rxArrived) ? (int)reqByte(rxPos) : -1; }
  int read(void)
  {
    if (rxPos >= rxArrived) { return -1; }
    const uint8_t b = reqByte(rxPos);
    rxPos++;
    return (int)b;
  }
  int availableForWrite(void) { return 64; }
  void flush(void) { }
  using Print::write;
  size_t write(uint8_t b)
  {
    if (txCount < 4U) { txFirst[txCount] = b; }
    if (txCount >= 2U)
    {
      if (txCount >= 6U)
      {
        // txTail is a 4-byte delay line: what falls out of it is reply payload, what stays at the end is the CRC.
        const uint8_t out = txTail[0];
        const uint16_t idx = (uint16_t)(txCount - 6U);
        txCrc = m52iCrcStep(txCrc, out);
        if ((expPage != 0xFFU) && (idx >= 1U) && (out != getPageValue(expPage, (uint16_t)(expOffset + idx - 1U)))) { mismatches++; }
      }
      txTail[0] = txTail[1]; txTail[1] = txTail[2]; txTail[2] = txTail[3]; txTail[3] = b;
    }
    txCount++;
    return 1U;
  }

  // One complete, self-consistent CRC frame and nothing else.
  bool framed(void) const
  {
    const uint32_t wireCrc = ((uint32_t)txTail[0] << 24U) | ((uint32_t)txTail[1] << 16U) | ((uint32_t)txTail[2] << 8U) | (uint32_t)txTail[3];
    return (txCount >= 7U) && (word(txFirst[0], txFirst[1]) == (uint16_t)(txCount - 6U)) && ((txCrc ^ 0xFFFFFFFFUL) == wireCrc);
  }
  // A frame carrying exactly one byte: the return code.
  bool isRc(uint8_t rc) const { return framed() && (txCount == 7U) && (txFirst[2] == rc); }
};

static M52iWire s_m52iWire;

static void m52iReq(uint8_t cmd, uint8_t page, uint16_t off, uint16_t len, uint16_t payloadLen)
{
  s_m52iWire.head[0] = cmd;
  s_m52iWire.head[1] = 0U;
  s_m52iWire.head[2] = page;
  s_m52iWire.head[3] = lowByte(off);
  s_m52iWire.head[4] = highByte(off);
  s_m52iWire.head[5] = lowByte(len);
  s_m52iWire.head[6] = highByte(len);
  s_m52iWire.headLen = (payloadLen < 7U) ? (uint8_t)payloadLen : 7U;
  s_m52iWire.declLen = payloadLen;
  s_m52iWire.sentLen = payloadLen;
  s_m52iWire.seed = 0x31U;
  s_m52iWire.crcMode = M52I_CRC_GOOD;
  s_m52iWire.expPage = 0xFFU;
  s_m52iWire.expOffset = 0U;
}

// 't' carries offset and length big-endian.
static void m52iReqCal(uint8_t calPage, uint16_t off, uint16_t len, uint16_t payloadLen)
{
  m52iReq('t', calPage, (uint16_t)((off >> 8U) | (off << 8U)), (uint16_t)((len >> 8U) | (len << 8U)), payloadLen);
}

// Runs the prepared request through the firmware. pPrimarySerial is back on Serial before any assertion prints.
static void m52iSend(bool fromIdle)
{
  s_m52iWire.arm();
  Stream *const saved = pPrimarySerial;
  pPrimarySerial = &s_m52iWire;
  if (fromIdle) { serialStatusFlag = SERIAL_INACTIVE; }
  serialReceive();
  for (uint8_t i = 0; (i < 8U) && serialTransmitInProgress(); i++) { serialTransmit(); }
  pPrimarySerial = saved;
}

static bool m52iIdle(void) { return serialStatusFlag == SERIAL_INACTIVE; }
static bool m52iGotRc(uint8_t rc) { m52iSend(true); return s_m52iWire.isRc(rc) && m52iIdle(); }

static bool m52iSignatureOk(void)
{
  m52iReq('Q', 0U, 0U, 0U, 1U);
  m52iSend(true);
  // "speeduino 202501": return code + 16 characters
  return s_m52iWire.framed() && (s_m52iWire.txCount == 23U) && (s_m52iWire.txFirst[2] == M52I_RC_OK) && (s_m52iWire.txFirst[3] == 's') && m52iIdle();
}

static bool m52iReadOk(uint8_t page, uint16_t off, uint16_t len)
{
  m52iReq('p', page, off, len, 7U);
  s_m52iWire.expPage = page;
  s_m52iWire.expOffset = off;
  m52iSend(true);
  return s_m52iWire.framed() && (s_m52iWire.txCount == (uint16_t)(len + 7U)) && (s_m52iWire.txFirst[2] == M52I_RC_OK)
         && (s_m52iWire.mismatches == 0U) && m52iIdle();
}

static uint16_t m52iPageSum(uint8_t page)
{
  uint16_t s = 0U;
  const uint16_t n = getPageSize(page);
  for (uint16_t i = 0; i < n; i++) { s = (uint16_t)((uint16_t)(s * 31U) + getPageValue(page, i)); }
  return s;
}

// F1: the 2-byte frame header is validated before a single payload byte is stored.
static void test_m52i_W11_frame_header(void)
{
  m52iBootTune(0);
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);   // as after the first CRC command of a session
  TEST_ASSERT_TRUE(m52iSignatureOk());

  static const uint16_t badLen[6] PROGMEM = { 0U, 265U, 266U, 1000U, 0x7200U, 65535U };
  for (uint8_t i = 0; i < 6U; i++)
  {
    m52iReq('Q', 0U, 0U, 0U, 1U);                      // a perfectly good 'Q' + CRC follows the bad header
    s_m52iWire.declLen = pgm_read_word(&badLen[i]);
    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));        // one RANGE_ERR frame, receiver idle again
    TEST_ASSERT_EQUAL_UINT16(s_m52iWire.rxTotal, s_m52iWire.rxPos);   // the rest of the junk was flushed, not parsed
    TEST_ASSERT_TRUE(m52iSignatureOk());               // and the very next command is answered normally
  }

  // 264 is the buffer size: a full-size frame is still accepted (the command byte decides, the padding is ignored).
  m52iReq('Q', 0U, 0U, 0U, 264U);
  s_m52iWire.headLen = 1U;
  m52iSend(true);
  TEST_ASSERT_TRUE(s_m52iWire.framed());
  TEST_ASSERT_EQUAL_UINT16(23U, s_m52iWire.txCount);
  TEST_ASSERT_EQUAL_UINT16(270U, s_m52iWire.rxPos);

  // Upstream behaviour that the resync of the Co-Pilot relies on: CRC error and receive timeout are reported.
  m52iReq('Q', 0U, 0U, 0U, 1U);
  s_m52iWire.crcMode = M52I_CRC_BAD;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_CRC_ERR));
  m52iReq('p', 2U, 0U, 8U, 7U);
  s_m52iWire.declLen = 20U;                            // 20 announced, 7 delivered, then silence
  s_m52iWire.crcMode = M52I_CRC_ABSENT;
  m52iSend(true);
  TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
  TEST_ASSERT_TRUE(serialStatusFlag == SERIAL_RECEIVE_INPROGRESS);
  serialReceiveStartTime = millis() - 500UL;           // 500 ms later
  s_m52iWire.crcMode = M52I_NO_BYTES;
  m52iSend(false);
  TEST_ASSERT_TRUE(s_m52iWire.isRc(M52I_RC_TIMEOUT));
  TEST_ASSERT_TRUE(m52iIdle());
  TEST_ASSERT_TRUE(m52iSignatureOk());
}

// F2 / F3: page reads and writes are bounded by the page table and by the bytes really received.
static void test_m52i_W11_page_read_write(void)
{
  m52iBootTune(0);
  m52iLoadCfg(0xFF);
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  TEST_ASSERT_EQUAL_UINT8(16U, getPageCount());
  TEST_ASSERT_EQUAL_UINT16(288U, getPageSize(2U));
  TEST_ASSERT_EQUAL_UINT16(256U, getPageSize(15U));
  TEST_ASSERT_EQUAL_UINT16(0U, getPageSize(0U));
  for (uint16_t i = 0; i < 288U; i++) { setPageValue(2U, i, (uint8_t)((uint8_t)(i * 5U) + 1U)); }
  TEST_ASSERT_EQUAL_UINT8(1U, getPageValue(2U, 0U));
  TEST_ASSERT_EQUAL_UINT8(6U, getPageValue(2U, 1U));

  // --- 'p' ---
  TEST_ASSERT_TRUE(m52iReadOk(2U, 0U, 263U));          // largest reply that fits the 264 B buffer
  TEST_ASSERT_EQUAL_UINT8(1U, s_m52iWire.txFirst[3]);
  TEST_ASSERT_TRUE(m52iReadOk(2U, 280U, 8U));          // up to the last byte of the page
  TEST_ASSERT_TRUE(m52iReadOk(2U, 288U, 0U));
  TEST_ASSERT_TRUE(m52iReadOk(15U, 106U, 94U));        // the M52 block
  TEST_ASSERT_EQUAL_UINT8(0xFFU, s_m52iWire.txFirst[3]);
  TEST_ASSERT_TRUE(m52iReadOk(15U, 0U, 256U));
  m52iReq('p', 2U, 0U, 264U, 7U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // reply would need 265 B
  m52iReq('p', 2U, 281U, 8U, 7U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // one byte past the page
  m52iReq('p', 2U, 289U, 0U, 7U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('p', 15U, 200U, 57U, 7U);   TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('p', 16U, 0U, 1U, 7U);      TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // page past the table
  m52iReq('p', 255U, 0U, 1U, 7U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('p', 0U, 0U, 1U, 7U);       TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // page 0 has no bytes
  m52iReq('p', 2U, 0xFFFFU, 2U, 7U);  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // offset + length wraps in 16 bit
  m52iReq('p', 2U, 0xFFF0U, 0x20U, 7U); TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));

  // --- 'M' ---
  uint16_t sum = m52iPageSum(2U);
  m52iReq('M', 2U, 100U, 8U, 15U);                     // 8 data bytes at payload index 7..14
  s_m52iWire.seed = 0xA0U;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_OK));
  for (uint8_t k = 0; k < 8U; k++) { TEST_ASSERT_EQUAL_UINT8((uint8_t)(0xA0U + (uint8_t)((7U + k) * 7U)), getPageValue(2U, (uint16_t)(100U + k))); }
  TEST_ASSERT_TRUE(m52iPageSum(2U) != sum);
  sum = m52iPageSum(2U);
  // The accepted 'M' left a valid (page 2, offset 100, length 8) in serialPayload (an error reply does not touch it):
  // a 'p' frame too short to carry its own arguments must not be served with those leftovers.
  m52iReq('p', 2U, 0U, 8U, 3U);       TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('p', 2U, 0U, 8U, 6U);       TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('M', 2U, 0U, 100U, 15U);    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // 100 announced, 8 received
  m52iReq('M', 2U, 0U, 9U, 15U);      TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // one more than received
  m52iReq('M', 2U, 0U, 0xFFF9U, 15U); TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // length + 7 wraps in 16 bit
  m52iReq('M', 16U, 0U, 8U, 15U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('M', 255U, 0U, 8U, 15U);    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('M', 2U, 285U, 4U, 11U);    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // one byte past the page
  m52iReq('M', 2U, 0xFFFFU, 2U, 9U);  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // offset + length wraps in 16 bit
  m52iReq('M', 2U, 0U, 8U, 5U);       TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // header cut short
  m52iReq('M', 2U, 0U, 8U, 6U);       TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  TEST_ASSERT_EQUAL_UINT16(sum, m52iPageSum(2U));      // none of the refused writes touched the page
  const uint16_t sum15 = m52iPageSum(15U);
  m52iReq('M', 15U, 255U, 2U, 9U);    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  TEST_ASSERT_EQUAL_UINT16(sum15, m52iPageSum(15U));

  m52iReq('M', 2U, 284U, 4U, 11U);                     // exactly up to the last byte
  s_m52iWire.seed = 0x40U;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_OK));
  TEST_ASSERT_EQUAL_UINT8((uint8_t)(0x40U + 10U * 7U), getPageValue(2U, 287U));
  m52iReq('M', 2U, 0U, 256U, 263U);                    // TunerStudio's largest block: 7 + 256 = 263 B
  s_m52iWire.seed = 0x11U;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_OK));
  uint16_t bad = 0U;
  for (uint16_t k = 0; k < 256U; k++) { if (getPageValue(2U, k) != (uint8_t)(0x11U + (uint8_t)((7U + k) * 7U))) { bad++; } }
  TEST_ASSERT_EQUAL_UINT16(0U, bad);
  TEST_ASSERT_TRUE(m52iReadOk(2U, 0U, 263U));          // and the read path returns what was written
  TEST_ASSERT_TRUE(m52iSignatureOk());
}

// F4 / F5: calibration loads are bounded, and 'U' never blocks or resets with the engine turning.
static void test_m52i_W11_calibration_and_reset(void)
{
  m52iBootTune(0);
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  uint16_t calSum = 0U;
  for (uint8_t i = 0; i < 32U; i++) { calSum = (uint16_t)((uint16_t)(calSum * 31U) + o2Calibration_values[i] + iatCalibration_values[i] + cltCalibration_values[i]); }

  m52iReqCal(O2_CALIBRATION_PAGE, 769U, 256U, 263U);  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // would end at 1025
  m52iReqCal(O2_CALIBRATION_PAGE, 1023U, 2U, 9U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReqCal(O2_CALIBRATION_PAGE, 0xFFFFU, 2U, 9U);   TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // wraps in 16 bit
  m52iReqCal(O2_CALIBRATION_PAGE, 0U, 256U, 262U);    TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // 256 announced, 255 received
  m52iReqCal(O2_CALIBRATION_PAGE, 0U, 0xFFF9U, 263U); TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // length + 7 wraps in 16 bit
  m52iReqCal(O2_CALIBRATION_PAGE, 0U, 256U, 4U);      TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // header cut short
  m52iReqCal(IAT_CALIBRATION_PAGE, 0U, 64U, 27U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));   // 64 announced, 20 received
  m52iReqCal(CLT_CALIBRATION_PAGE, 0U, 64U, 70U);     TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  uint16_t calSum2 = 0U;
  for (uint8_t i = 0; i < 32U; i++) { calSum2 = (uint16_t)((uint16_t)(calSum2 * 31U) + o2Calibration_values[i] + iatCalibration_values[i] + cltCalibration_values[i]); }
  TEST_ASSERT_EQUAL_UINT16(calSum, calSum2);

  const byte savedReset = resetControl;
  resetControl = RESET_CONTROL_DISABLED;               // upstream then only prints a text line: nothing can block
  m52iReq('U', 0U, 0U, 0U, 1U);
  currentStatus.RPM = 3000U;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_BUSY));
  m52iReq('U', 0U, 0U, 0U, 1U);
  currentStatus.RPM = 1U;
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_BUSY));
  m52iReq('U', 0U, 0U, 0U, 1U);
  currentStatus.RPM = 0U;                              // engine stopped: the upstream branch is reached unchanged
  m52iSend(true);
  TEST_ASSERT_FALSE(s_m52iWire.isRc(M52I_RC_BUSY));
  TEST_ASSERT_EQUAL_UINT8('R', s_m52iWire.txFirst[0]);  // "Reset control is currently disabled."
  TEST_ASSERT_EQUAL_UINT8('e', s_m52iWire.txFirst[1]);
  resetControl = savedReset;
  TEST_ASSERT_TRUE(m52iSignatureOk());
}

// ---------------------------------------------------------------------------------------------------------
// v3.1 - serialReceive() is called from loop(): while it waits, nothing schedules injection or ignition. An incomplete
// frame header or CRC is therefore left for a later pass. What must not change: a frame split over any number of
// passes is accepted, a stray byte is still timed out and flushed, single-byte commands need only that byte.
// ---------------------------------------------------------------------------------------------------------
#define M52I_PASS_MAX_MS 20U     // the old code waited SERIAL_TIMEOUT = 400 ms

// One pass of loop() with the first `arrived` bytes of the armed request on the wire. Returns the time spent (ms).
static uint16_t m52iPass(uint16_t arrived)
{
  Stream *const port = pPrimarySerial;
  s_m52iWire.rxArrived = arrived;
  pPrimarySerial = &s_m52iWire;
  const uint32_t t0 = millis();
  if (serialTransmitInProgress()) { serialTransmit(); }
  if ((s_m52iWire.available() > 0) || serialRecieveInProgress()) { serialReceive(); }      // same condition as loop()
  const uint16_t spent = (uint16_t)(millis() - t0);
  pPrimarySerial = port;
  return spent;
}

// Arms two raw bytes: no frame, no CRC.
static void m52iRaw(uint8_t first, uint8_t second)
{
  m52iReq(0U, 0U, 0U, 0U, 0U);
  s_m52iWire.declLen = word(first, second);
  s_m52iWire.crcMode = M52I_CRC_ABSENT;
  s_m52iWire.arm();
}

// Exactly one TIMEOUT reply, everything that had arrived was flushed, and the next request is answered.
static void m52iExpectTimeout(uint16_t arrived)
{
  delay(300);
  (void)m52iPass(arrived);
  TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);              // not before SERIAL_TIMEOUT
  delay(120);
  TEST_ASSERT_TRUE(m52iPass(arrived) < M52I_PASS_MAX_MS);
  TEST_ASSERT_TRUE(s_m52iWire.isRc(M52I_RC_TIMEOUT));
  TEST_ASSERT_EQUAL_UINT16(arrived, s_m52iWire.rxPos);
  TEST_ASSERT_TRUE(m52iIdle());
  TEST_ASSERT_TRUE(m52iSignatureOk());
}

static void test_m52i_V31_serial_never_waits(void)
{
  static const uint8_t stray[4] PROGMEM = { 0x00U, 0x01U, 0xFFU, 'Q' };
  m52iBootTune(0);
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  serialStatusFlag = SERIAL_INACTIVE;

  // A 'Q' frame (2 header + 1 payload + 4 CRC bytes) arriving one byte per pass, with an idle pass after each byte.
  // The start time left behind by the previous frame is 5 s old: it must not time out the new one.
  m52iReq('Q', 0U, 0U, 0U, 1U);
  s_m52iWire.arm();
  serialReceiveStartTime = millis() - 5000UL;
  for (uint16_t n = 1U; n < 7U; n++)
  {
    TEST_ASSERT_TRUE(m52iPass(n) < M52I_PASS_MAX_MS);
    TEST_ASSERT_TRUE(m52iPass(n) < M52I_PASS_MAX_MS);
    TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
  }
  TEST_ASSERT_TRUE(m52iPass(7U) < M52I_PASS_MAX_MS);
  TEST_ASSERT_TRUE(s_m52iWire.framed());
  TEST_ASSERT_EQUAL_UINT16(23U, s_m52iWire.txCount);
  TEST_ASSERT_TRUE(m52iIdle());

  // One stray byte, then silence: it must not wait, and it must not stay behind as half of the next header.
  for (uint8_t i = 0; i < sizeof(stray); i++)
  {
    m52iRaw(pgm_read_byte(&stray[i]), 0U);
    TEST_ASSERT_TRUE(m52iPass(1U) < M52I_PASS_MAX_MS);
    TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
    m52iExpectTimeout(1U);
  }

  // Last CRC byte lost.
  m52iReq('Q', 0U, 0U, 0U, 1U);
  s_m52iWire.arm();
  TEST_ASSERT_TRUE(m52iPass(6U) < M52I_PASS_MAX_MS);
  TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
  m52iExpectTimeout(6U);

  // The header is validated (Wave 11, F1) no matter how it arrives.
  m52iRaw(0x72U, 0x00U);
  (void)m52iPass(1U);
  TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
  (void)m52iPass(2U);
  TEST_ASSERT_TRUE(s_m52iWire.isRc(M52I_RC_RANGE));
  TEST_ASSERT_TRUE(m52iIdle());
  TEST_ASSERT_TRUE(m52iSignatureOk());

  // Single-byte traffic, one byte on the wire: DTR byte ignored, 'F' always answered, 'Q' while legacy is allowed.
  m52iRaw(0xF0U, 0U);
  (void)m52iPass(1U);
  TEST_ASSERT_EQUAL_UINT16(0U, s_m52iWire.txCount);
  TEST_ASSERT_EQUAL_UINT16(1U, s_m52iWire.rxPos);
  TEST_ASSERT_TRUE(m52iIdle());
  m52iRaw('F', 0U);
  TEST_ASSERT_TRUE(m52iPass(1U) < M52I_PASS_MAX_MS);
  TEST_ASSERT_EQUAL_UINT16(3U, s_m52iWire.txCount);              // "002"
  TEST_ASSERT_EQUAL_UINT8('2', s_m52iWire.txFirst[2]);
  TEST_ASSERT_TRUE(m52iIdle());
  BIT_SET(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  m52iRaw('Q', 0U);
  TEST_ASSERT_TRUE(m52iPass(1U) < M52I_PASS_MAX_MS);
  TEST_ASSERT_EQUAL_UINT16(16U, s_m52iWire.txCount);             // "speeduino 202501", no envelope
  TEST_ASSERT_EQUAL_UINT8('s', s_m52iWire.txFirst[0]);
  TEST_ASSERT_TRUE(m52iIdle());
  TEST_ASSERT_TRUE(m52iSignatureOk());                           // first CRC frame: legacy locked out again
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS));
}

// v3.1 - the legacy 'U' (allowed from power-up to the first CRC frame) has the engine-turning guard of the CRC one.
static void test_m52i_V31_legacy_reset_guard(void)
{
  m52iBootTune(0);
  serialStatusFlag = SERIAL_INACTIVE;
  BIT_SET(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  const byte savedReset = resetControl;
  resetControl = RESET_CONTROL_SERIAL_COMMAND;
  pinMode(pinResetControl, OUTPUT);
  digitalWrite(pinResetControl, HIGH);

  // 'U' plus the byte that would trigger the reset (so that the old code fails here instead of hanging).
  static const uint16_t rpms[2] PROGMEM = { 1U, 3000U };
  for (uint8_t i = 0; i < 2U; i++)
  {
    currentStatus.RPM = pgm_read_word(&rpms[i]);
    m52iRaw('U', 0x00U);
    (void)m52iPass(2U);
    TEST_ASSERT_TRUE(m52iPinPortBit(pinResetControl));           // reset line still released
    TEST_ASSERT_EQUAL_UINT16(1U, s_m52iWire.rxPos);              // only the 'U' was consumed
    TEST_ASSERT_TRUE(m52iIdle());
    m52iRaw('U', 0x00U);
    TEST_ASSERT_TRUE(m52iPass(1U) < M52I_PASS_MAX_MS);           // alone: no wait for a second byte
    TEST_ASSERT_TRUE(m52iIdle());
  }
  // Engine stopped: unchanged, the byte after 'U' pulls the reset line.
  currentStatus.RPM = 0U;
  m52iRaw('U', 0x00U);
  (void)m52iPass(2U);
  TEST_ASSERT_FALSE(m52iPinPortBit(pinResetControl));
  digitalWrite(pinResetControl, HIGH);
  resetControl = savedReset;
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
}

// v3.1 - ITB fuel load switched off by a live page write (no reboot): channels 130 / 133 must not keep the last value.
static void test_m52i_V31_itb_off_clears_telemetry(void)
{
  m52iBootTune(GOING_LOW);
  configPage2.fuelAlgorithm = LOAD_SOURCE_MAP;
  configPage2.ignAlgorithm = LOAD_SOURCE_MAP;
  m52iFillTable(fuelTable, 20);
  m52iFillTable(ignitionTable, (uint8_t)(OFFSET_IGNITION + 5));
  m52iSetOperatingPoint(3000, 60, 100, 30);
  m52iLoadCfg(0xFF);
  m52State.nlTpsPct2 = 30U;
  for (uint8_t i = 0; i < 2U; i++)
  {
    m52iCfg()->m52AdvFlags = 0xFFU;
    (void)getVE1();
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16(52, currentStatus.fuelLoad);         // I4 point 4, blend zone
    TEST_ASSERT_EQUAL_INT16(52, currentStatus.ignLoad);
    TEST_ASSERT_EQUAL_UINT8(52, m52State.itbLoad);
    TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_ITB_AN_ZONE) != 0U);

    m52iCfg()->m52AdvFlags = (uint8_t)(0xFFU & ~M52_FLAG_ITB_LOAD);
    (void)getVE1();
    (void)getAdvance1();
    TEST_ASSERT_EQUAL_INT16(60, currentStatus.fuelLoad);         // back on MAP
    TEST_ASSERT_EQUAL_INT16(60, currentStatus.ignLoad);
    TEST_ASSERT_EQUAL_UINT8(0, m52State.itbLoad);
    TEST_ASSERT_TRUE((m52State.statusFlags & (M52_STAT_ITB_AN_ZONE | M52_STAT_ITB_IGN_ON)) == 0U);
  }
}

// v3.1 - linear global TPS isolation, HARD_REV_COOLANT SoftLimMax escalation, 'S' identity, 'b' brownout guard, O2 rail.
static void test_m52i_V31_linear_tps_and_coolant_esc(void)
{
  m52iBootTune(GOING_LOW);
  m52iLoadCfg(0xFF);
  configPage2.fuelAlgorithm = LOAD_SOURCE_MAP;
  m52iFillTable(fuelTable, 20);

  // 1) m52ProcessTPSLinear keeps global TPS linear (10 = 5.0 %) while nlTpsPct2 is mapped (36 = 18.0 %);
  //    getVE1() must feed m52State.nlTpsPct2 (not linear TPS 10) into m52CalcITBLoad.
  currentStatus.TPS = m52ProcessTPSLinear(M52_CFG, 230U, 10U, 0U);
  TEST_ASSERT_EQUAL_UINT8(10U, currentStatus.TPS);
  TEST_ASSERT_EQUAL_UINT8(36U, m52State.nlTpsPct2);
  currentStatus.RPM = 2500U;
  currentStatus.RPMdiv100 = 25U;
  currentStatus.MAP = 60U;
  currentStatus.baro = 92U;
  (void)getVE1();
  TEST_ASSERT_EQUAL_INT16((int16_t)m52CalcITBLoad(M52_CFG, 60U, 92U, 2500U, 36U), currentStatus.fuelLoad);
  TEST_ASSERT_TRUE(currentStatus.fuelLoad > 50);

  // Pre-debounce hold + latched 4-count slew toward limp target (6).
  uint8_t held = m52ProcessTPSLinear(M52_CFG, 255U, 180U, 10U);
  TEST_ASSERT_EQUAL_UINT8(10U, held);
  for (uint8_t i = 0; i < 4U; i++) { held = m52ProcessTPSLinear(M52_CFG, 255U, 180U, held); }
  TEST_ASSERT_TRUE((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U);
  TEST_ASSERT_EQUAL_UINT8(6U, held);

  // 2) HARD_REV_COOLANT escalates to hard cut after SoftLimMax at fine soft limit (6650 RPM), not at 6649 RPM.
  m52iLoadCfg(0xFF);
  configPage6.engineProtectType = PROTECT_CUT_FUEL;
  configPage9.hardRevMode = HARD_REV_COOLANT;
  configPage4.SoftRevLim = 66U;
  configPage4.SoftLimMax = 4U;
  populate_2dtable(&coolantProtectTable, 68, 0);
  softLimitTime = 4U;
  m52iSetRpm(6649U);
  (void)checkRevLimit();
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM));
  m52iSetRpm(6650U);
  (void)checkRevLimit();
  TEST_ASSERT_TRUE(BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM));
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_COOLANT));
  softLimitTime = 0U;
  m52iSetRpm(6650U);
  (void)checkRevLimit();
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM));
  configPage9.hardRevMode = HARD_REV_FIXED;

  // 2b) checkAFRLimit() ignores intentional HRDLIM fuel cuts (Opus M3) and clears latch when disabled mid-cut (Teamfood M2).
  configPage6.engineProtectType = PROTECT_CUT_FUEL;
  configPage6.egoType = EGO_TYPE_WIDE;
  configPage6.ego_sdelay = 0U;
  configPage9.afrProtectEnabled = 1U;
  configPage9.afrProtectMinMAP = 30U;
  configPage9.afrProtectMinRPM = 20U;
  configPage9.afrProtectMinTPS = 20U;
  configPage9.afrProtectDeviation = 140U;
  configPage9.afrProtectCutTime = 0U;
  configPage9.afrProtectReactivationTPS = 5U;
  currentStatus.MAP = 90U;
  currentStatus.RPM = 4000U;
  currentStatus.RPMdiv100 = 40U;
  currentStatus.TPS = 80U;
  currentStatus.O2 = 160U;
  BIT_SET(currentStatus.status2, BIT_STATUS2_HRDLIM);
  TEST_ASSERT_EQUAL_UINT8(0U, checkAFRLimit());
  BIT_CLEAR(currentStatus.status2, BIT_STATUS2_HRDLIM);
  configPage6.ego_sdelay = 15U;
  currentStatus.runSecs = 10U;
  TEST_ASSERT_EQUAL_UINT8(0U, checkAFRLimit());
  currentStatus.runSecs = 16U;
  TEST_ASSERT_EQUAL_UINT8(1U, checkAFRLimit());
  configPage9.afrProtectEnabled = 0U;
  TEST_ASSERT_EQUAL_UINT8(0U, checkAFRLimit());
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.engineProtectStatus, ENGINE_PROTECT_BIT_AFR));

  // 3) CRC 'S' returns "Speeduino 2025.01.7 M52v3.1-LTPS-AVR" (36 chars + RC = 37 payload -> 43 wire bytes),
  //    and 'b' burn rejects brownout sag (1.5 V <= Vbat < 10.8 V) with SERIAL_RC_RANGE_ERR without writing EEPROM.
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_ALLOW_LEGACY_COMMS);
  m52iReq('S', 0U, 0U, 0U, 1U);
  m52iSend(true);
  TEST_ASSERT_TRUE(s_m52iWire.framed());
  TEST_ASSERT_EQUAL_UINT16(43U, s_m52iWire.txCount);
  TEST_ASSERT_EQUAL_UINT8(M52I_RC_OK, s_m52iWire.txFirst[2]);
  TEST_ASSERT_EQUAL_UINT8('S', s_m52iWire.txFirst[3]);
  const uint8_t savedBat = currentStatus.battery10;
  currentStatus.battery10 = 90U;
  BIT_CLEAR(currentStatus.status4, BIT_STATUS4_COMMS_COMPAT);
  m52iReq('b', 2U, 0U, 0U, 3U);
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  m52iReq('B', 2U, 0U, 0U, 3U);
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  TEST_ASSERT_FALSE(BIT_CHECK(currentStatus.status4, BIT_STATUS4_COMMS_COMPAT));
  m52iReq('t', 2U, 0U, 0U, 7U);
  TEST_ASSERT_TRUE(m52iGotRc(M52I_RC_RANGE));
  currentStatus.battery10 = savedBat;

  // 4) O2 ADC rail guard + BARO_FAULT telemetry bit 7 (0x80) on channel 133.
  TEST_ASSERT_FALSE(m52EgoO2RailOk(M52_CFG, 0U));
  TEST_ASSERT_FALSE(m52EgoO2RailOk(M52_CFG, 3U));
  TEST_ASSERT_TRUE(m52EgoO2RailOk(M52_CFG, 4U));
  TEST_ASSERT_TRUE(m52EgoO2RailOk(M52_CFG, 512U));
  TEST_ASSERT_TRUE(m52EgoO2RailOk(M52_CFG, 1019U));
  TEST_ASSERT_FALSE(m52EgoO2RailOk(M52_CFG, 1020U));
  TEST_ASSERT_FALSE(m52EgoO2RailOk(M52_CFG, 1023U));
  m52iCfg()->m52AdvFlags = (uint8_t)(0xFFU & ~M52_FLAG_EGO_DELAY);
  TEST_ASSERT_TRUE(m52EgoO2RailOk(M52_CFG, 0U));
  m52State.statusFlags = M52_STAT_BARO_FAULT;
  TEST_ASSERT_EQUAL_UINT8(0x80U, getTSLogEntry(133U));
  m52State.statusFlags = 0U;
}

static void runM52IntegrationTests(void)
{
  SET_UNITY_FILENAME() {
    RUN_TEST_P(test_m52i_I9_freeram_high_water);
    RUN_TEST_P(test_m52i_I6_coil_preload_going_low);
    RUN_TEST_P(test_m52i_I6_coil_preload_going_high);
    RUN_TEST_P(test_m52i_I6_coil_boot_going_low);
    RUN_TEST_P(test_m52i_I6_coil_boot_going_high);
    RUN_TEST_P(test_m52i_I7_blank_eeprom_bmw_pnp);
    RUN_TEST_P(test_m52i_I1_pw_dfco);
    RUN_TEST_P(test_m52i_I2_pw_masked_cut);
    RUN_TEST_P(test_m52i_I3_pw_limits);
    RUN_TEST_P(test_m52i_I4_itb_load_axis);
    RUN_TEST_P(test_m52i_I5_rev_limit);
    RUN_TEST_P(test_m52i_I5_rev_bypass_upstream);
    RUN_TEST_P(test_m52i_I5_rev_hyst_sweep);
    RUN_TEST_P(test_m52i_I8_xtau_hook_golden);
    RUN_TEST_P(test_m52i_I10_loop_stack);
    RUN_TEST_P(test_m52i_W11_frame_header);
    RUN_TEST_P(test_m52i_W11_page_read_write);
    RUN_TEST_P(test_m52i_W11_calibration_and_reset);
    RUN_TEST_P(test_m52i_V31_serial_never_waits);
    RUN_TEST_P(test_m52i_V31_legacy_reset_guard);
    RUN_TEST_P(test_m52i_V31_itb_off_clears_telemetry);
    RUN_TEST_P(test_m52i_V31_linear_tps_and_coolant_esc);
  }
}

#else  // !M52_ADV_FORK

static void test_m52i_requires_production_flags(void)
{
  TEST_IGNORE_MESSAGE("test_m52_integration needs -DM52_ADV_FORK=1 (env m52_pazi88_mega2560_sim_unittest)");
}

static void runM52IntegrationTests(void)
{
  RUN_TEST(test_m52i_requires_production_flags);
}

#endif // M52_ADV_FORK

void setup()
{
#if defined(M52_ADV_FORK) && defined(CORE_AVR)
  m52PaintFreeRam();      // first statement, exactly as the production setup() (speeduino.ino)
#endif
  pinMode(LED_BUILTIN, OUTPUT);
#if !defined(SIMULATOR)
  delay(2000);
#endif

  UNITY_BEGIN();
  runM52IntegrationTests();
  UNITY_END();

#if defined(SIMULATOR)       // Tell SimAVR we are done
  cli();
  sleep_enable();
  sleep_cpu();
#endif
}

void loop()
{
}
