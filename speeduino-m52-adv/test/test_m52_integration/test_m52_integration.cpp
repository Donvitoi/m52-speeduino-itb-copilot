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
  currentStatus.O2 = 150;
  currentStatus.afrTarget = 147;
  currentStatus.egoCorrection = 100;
  currentStatus.IAT = 30;
  BIT_SET(currentStatus.engine, BIT_ENGINE_RUN);
  m52iSetOperatingPoint(3000, 60, 100, 30);
  m52iLoadCfg(0xFF);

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
