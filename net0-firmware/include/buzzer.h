// Non-blocking buzzer alert controller shared by gateway and node firmware.
//
// Hardware configuration (all overridable from platformio.ini build_flags):
//   PIN_BUZZER       GPIO for the buzzer (default 18; -1 disables the pin)
//   BUZZER_PASSIVE   Define for a passive piezo driven with tone()
//   BUZZER_FREQ_HZ   Tone frequency for a passive buzzer (default 2000)
//   ENABLE_BUZZER    Set to 0 to compile out all buzzer activity (default 1)
//
// Default hardware assumption: an ACTIVE buzzer module (or a transistor/MOSFET
// driver input) on PIN_BUZZER. A passive piezo needs -D BUZZER_PASSIVE=1.
// Do not drive a high-current electromagnetic/inductive buzzer directly from
// the ESP32 GPIO; use a transistor/MOSFET low-side driver with a flyback diode.
//
// All timing is a millis() state machine driven from loop() via updateIndicators().
// Trigger functions only set atomic flags, so they are safe to call from the
// BLE sender task or other tasks without blocking or touching the GPIO.
#pragma once
#include <Arduino.h>
#include <stdint.h>
#include <atomic>
#include "packet.h"

#ifndef ENABLE_BUZZER
#define ENABLE_BUZZER 1
#endif
#ifndef BUZZER_BEEP_MS
#define BUZZER_BEEP_MS 150
#endif
#ifndef BUZZER_GAP_MS
#define BUZZER_GAP_MS 150
#endif
#ifndef BUZZER_WARNING_ON_MS
#define BUZZER_WARNING_ON_MS 500
#endif
#ifndef BUZZER_WARNING_OFF_MS
#define BUZZER_WARNING_OFF_MS 500
#endif
#ifndef BUZZER_WARNING_CYCLES
#define BUZZER_WARNING_CYCLES 3
#endif

// Order is priority: higher value wins when events overlap.
enum BuzzerEvent : uint8_t {
  BUZZER_FORWARD_SUCCESS = 0,  // 1 short beep: SOS sent over BLE
  BUZZER_ACK_RECEIVED = 1,     // 2 short beeps: SOS acknowledgement received
  BUZZER_FORWARD_FAILED = 2,   // repeated warning beeps: SOS forwarding failed
  BUZZER_SOS_RECEIVED = 3,     // 3 short beeps: valid new SOS received
  BUZZER_EVENT_COUNT = 4
};

struct BuzzerPattern {
  uint16_t onMs;
  uint16_t offMs;
  uint8_t cycles;  // number of ON pulses
};

static const BuzzerPattern BUZZER_PATTERNS[BUZZER_EVENT_COUNT] = {
    {BUZZER_BEEP_MS, 0, 1},                                  // forward success: 1 beep
    {BUZZER_BEEP_MS, BUZZER_GAP_MS, 2},                      // ACK: 2 beeps
    {BUZZER_WARNING_ON_MS, BUZZER_WARNING_OFF_MS, BUZZER_WARNING_CYCLES},  // failure
    {BUZZER_BEEP_MS, BUZZER_GAP_MS, 3},                      // SOS received: 3 beeps
};

static bool buzzerReady = false;
static std::atomic<bool> buzzerPending[BUZZER_EVENT_COUNT];
static bool buzzerPatternActive = false;
static bool buzzerPhaseOn = false;
static uint8_t buzzerActiveEvent = BUZZER_FORWARD_SUCCESS;
static uint8_t buzzerOnRemaining = 0;
static uint32_t buzzerNextMs = 0;

static void buzzerWrite(bool on) {
#if PIN_BUZZER >= 0
  if (!buzzerReady) return;
#ifdef BUZZER_PASSIVE
  if (on) tone(PIN_BUZZER, BUZZER_FREQ_HZ);
  else noTone(PIN_BUZZER);
#else
  digitalWrite(PIN_BUZZER, on ? HIGH : LOW);
#endif
#else
  (void)on;
#endif
}

static void buzzerInit(bool enable) {
  for (uint8_t i = 0; i < BUZZER_EVENT_COUNT; i++) buzzerPending[i].store(false);
  buzzerPatternActive = false;
  buzzerPhaseOn = false;
  buzzerActiveEvent = BUZZER_FORWARD_SUCCESS;
  buzzerOnRemaining = 0;
  buzzerNextMs = 0;
  buzzerReady = enable && (ENABLE_BUZZER != 0) && (PIN_BUZZER >= 0);
#if PIN_BUZZER >= 0
  if (buzzerReady) {
    pinMode(PIN_BUZZER, OUTPUT);
    buzzerWrite(false);  // stay silent during boot
  }
#endif
}

// Safe from any task: only records an event; GPIO is driven by buzzerUpdate().
static void buzzerTrigger(BuzzerEvent event) {
  if (!buzzerReady || event >= BUZZER_EVENT_COUNT) return;
  buzzerPending[event].store(true);
}

static bool buzzerTakeHighestPending(uint8_t minPriority, uint8_t &outEvent) {
  for (int i = (int)BUZZER_EVENT_COUNT - 1; i >= (int)minPriority; i--) {
    if (buzzerPending[i].exchange(false)) {
      outEvent = (uint8_t)i;
      return true;
    }
  }
  return false;
}

static void buzzerStartPattern(uint8_t event, uint32_t now) {
  const BuzzerPattern &pat = BUZZER_PATTERNS[event];
  buzzerActiveEvent = event;
  buzzerPatternActive = true;
  buzzerPhaseOn = true;
  buzzerOnRemaining = pat.cycles ? pat.cycles : 1;
  buzzerNextMs = now + pat.onMs;
  buzzerWrite(true);
}

// Called from loop() only. Never blocks; a higher-priority event preempts a
// lower-priority pattern so critical SOS alerts are never delayed, while
// patterns themselves are strictly sequential (no overlapping state).
static void buzzerUpdate() {
  if (!buzzerReady) return;
  uint32_t now = millis();

  uint8_t nextEvent = 0;
  if (buzzerPatternActive) {
    if (buzzerTakeHighestPending(buzzerActiveEvent + 1, nextEvent)) {
      buzzerStartPattern(nextEvent, now);
      return;
    }
    if ((int32_t)(now - buzzerNextMs) < 0) return;
    const BuzzerPattern &pat = BUZZER_PATTERNS[buzzerActiveEvent];
    if (buzzerPhaseOn) {
      buzzerWrite(false);
      buzzerPhaseOn = false;
      buzzerOnRemaining--;
      if (buzzerOnRemaining == 0) {
        buzzerPatternActive = false;
        return;
      }
      buzzerNextMs = now + pat.offMs;
    } else {
      buzzerPhaseOn = true;
      buzzerWrite(true);
      buzzerNextMs = now + pat.onMs;
    }
    return;
  }

  if (buzzerTakeHighestPending(0, nextEvent)) buzzerStartPattern(nextEvent, now);
}
