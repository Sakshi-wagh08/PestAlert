/*
 * ============================================================================
 * PestAlert - Piezoelectric Sensing for Early Pest Detection
 * Embedded Vibration and Motion Sensing System with Edge Decision Logic
 * ============================================================================
 *
 * File        : firmware/PestAlert_ESP32.ino
 * Target MCU  : ESP32 DevKit (ESP32-WROOM-32 / Arduino-ESP32 Core 2.x or 3.x)
 * Baud Rate   : 115200 bps (newline-delimited JSON telemetry + ASCII commands)
 *
 * Pin Assignments (Verify against your ESP32 board before powering on):
 *   - PIEZO_ADC_PIN : GPIO34 (ADC1_CH6, input-only, conditioned 1.65V DC bias)
 *   - I2C_SDA_PIN   : GPIO21 (MPU6050 SDA, 3.3V logic)
 *   - I2C_SCL_PIN   : GPIO22 (MPU6050 SCL, 3.3V logic)
 *   - BUZZER_PIN    : GPIO25 (Active buzzer via NPN transistor low-side driver)
 *   - LED_PIN       : GPIO2  (Onboard LED on DevKit v1; use GPIO26 if external)
 *   - RESET_BTN_PIN : GPIO0  (Onboard BOOT button, active LOW, alert reset)
 *
 * Electrical Safety Summary:
 *   1. NEVER connect an unconditioned piezo disc directly to GPIO34.
 *      Use a 1 MOhm bleed resistor, 1 uF AC coupling cap, 100k/100k 1.65 V bias
 *      divider, 1 kOhm series resistor, and Schottky clamping diodes (BAT54S)
 *      to 3.3V and GND so GPIO34 stays strictly inside 0 - 3.3 V.
 *   2. Drive the active buzzer through an NPN transistor (2N2222/BC547) with a
 *      1 kOhm base resistor so GPIO25 current stays below 3 mA.
 *   3. Check your specific ESP32 board before wiring an external LED to GPIO2,
 *      since GPIO2 is also a boot-strapping pin on many ESP32 boards.
 *   4. Power MPU6050 from 3.3V so I2C lines remain at 3.3V logic.
 *
 * Disclaimer:
 *   Sensor agreement indicates vibration activity only, NOT confirmed insect
 *   species presence. Output is labeled POSSIBLE PEST ACTIVITY.
 */

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

// ----------------------------------------------------------------------------
// PIN CONFIGURATION
// ----------------------------------------------------------------------------
#define PIEZO_ADC_PIN       34
#define I2C_SDA_PIN         21
#define I2C_SCL_PIN         22
#define BUZZER_PIN          25
#define LED_PIN             2
#define RESET_BTN_PIN       0

// ----------------------------------------------------------------------------
// SAMPLING & SIGNAL PROCESSING CONSTANTS
// ----------------------------------------------------------------------------
#define SAMPLE_RATE_HZ            4000UL
#define SAMPLE_INTERVAL_US        (1000000UL / SAMPLE_RATE_HZ)  // 250 us
#define SUBWINDOW_SAMPLES         100     // 25 ms per sub-window
#define SUBWINDOWS_PER_FRAME      4       // 4 x 25 ms = 100 ms frame
#define FRAME_SAMPLES             (SUBWINDOW_SAMPLES * SUBWINDOWS_PER_FRAME)
#define REPORT_INTERVAL_MS        150UL   // ~6.6 Hz non-blocking JSON updates

// ----------------------------------------------------------------------------
// ADAPTIVE THRESHOLDING CONSTANTS
// ----------------------------------------------------------------------------
#define CALIBRATION_FRAMES        15      // ~1.5 s quiet background calibration
#define BASELINE_EMA_ALPHA        0.03f   // Slow adaptation during quiet periods
#define THRESHOLD_MULTIPLIER      2.35f
#define THRESHOLD_OFFSET_ADC      8.0f
#define MIN_THRESHOLD_ADC         14.0f

// ----------------------------------------------------------------------------
// MPU6050 & SENSOR FUSION CONSTANTS
// ----------------------------------------------------------------------------
#define MPU_ADDR_PRIMARY          0x68
#define MPU_ADDR_ALT              0x69
#define MPU_ACCEL_SCALE_4G        8192.0f // +/-4g full-scale sensitivity (LSB/g)
#define DISTURBANCE_DELTA_G       0.35f   // Deviation from 1g or step jerk threshold
#define FUSION_DELTA_CONFIRM_G    0.045f  // Subtle coupled micro-vibration check
#define DISTURBANCE_HOLDOFF_MS    1500UL  // Hold-off after external container shock

// ----------------------------------------------------------------------------
// ROLLING EVENT WINDOW & ALERT CONSTANTS
// ----------------------------------------------------------------------------
#define EVENT_COOLDOWN_MS         450UL
#define ROLLING_WINDOW_MS         60000UL // 60-second rolling event window
#define MAX_STORED_EVENTS         128
#define POSSIBLE_EVENT_MIN_COUNT  2
#define ALERT_EVENTS_PER_MINUTE   10

// Non-blocking pulsed buzzer cadence
#define BUZZER_PULSE_PERIOD_MS    2000UL
#define BUZZER_PULSE_ON_MS        220UL

// ----------------------------------------------------------------------------
// GLOBAL RUNTIME STATE
// ----------------------------------------------------------------------------
static uint16_t adcBuffer[FRAME_SAMPLES];

static uint8_t  mpuAddress = 0;
static bool     mpuStatus = false;
static bool     piezoStatus = false;
static bool     monitoringActive = true;

static float    noiseBaseline = 8.0f;
static float    dynamicThreshold = MIN_THRESHOLD_ADC;
static uint16_t calibrationCount = 0;
static bool     baselineCalibrated = false;

static uint32_t eventTimestamps[MAX_STORED_EVENTS];
static uint16_t eventCountStored = 0;
static uint32_t lastEventMs = 0;
static uint32_t disturbanceHoldoffUntilMs = 0;

static bool     alertActive = false;
static bool     buzzerOutputState = false;
static bool     ledOutputState = false;
static uint32_t lastReportMs = 0;

static float    latestPiezoRms = 0.0f;
static uint16_t latestPiezoPeak = 0;
static float    latestWindowEnergy = 0.0f;
static float    latestAccelMagG = 1.0f;
static float    latestAccelDynG = 0.0f;
static float    prevAccelMagG = 1.0f;
static bool     latestDisturbance = false;
static String   latestMode = "NORMAL";

static String   serialCmdBuf = "";

// ----------------------------------------------------------------------------
// MPU6050 I2C HELPERS (Uses standard Wire.h - no external library required)
// ----------------------------------------------------------------------------
bool mpuWriteReg(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(val);
  return (Wire.endTransmission() == 0);
}

bool mpuReadBytes(uint8_t addr, uint8_t reg, uint8_t count, uint8_t* dest) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) {
    return false;
  }
  uint8_t received = Wire.requestFrom((int)addr, (int)count, (int)true);
  if (received != count) {
    return false;
  }
  for (uint8_t i = 0; i < count; i++) {
    dest[i] = Wire.read();
  }
  return true;
}

bool initMPU6050() {
  uint8_t candidates[2] = { MPU_ADDR_PRIMARY, MPU_ADDR_ALT };
  for (int i = 0; i < 2; i++) {
    uint8_t whoAmI = 0;
    if (mpuReadBytes(candidates[i], 0x75, 1, &whoAmI)) {
      if (whoAmI == 0x68 || whoAmI == 0x69 || whoAmI == 0x70 || whoAmI == 0x72) {
        mpuAddress = candidates[i];
        if (!mpuWriteReg(mpuAddress, 0x6B, 0x00)) return false; // Wake MPU6050
        delay(20);
        mpuWriteReg(mpuAddress, 0x1A, 0x03); // ~44 Hz DLPF
        mpuWriteReg(mpuAddress, 0x1C, 0x08); // +/-4g accelerometer range
        delay(10);
        return true;
      }
    }
  }
  return false;
}

bool readMPU6050Accel(float& totalMagG, float& dynDeltaG) {
  if (!mpuStatus) {
    totalMagG = 0.0f;
    dynDeltaG = 0.0f;
    return false;
  }

  uint8_t raw[6];
  if (!mpuReadBytes(mpuAddress, 0x3B, 6, raw)) {
    mpuStatus = false;
    return false;
  }

  int16_t rx = (int16_t)((raw[0] << 8) | raw[1]);
  int16_t ry = (int16_t)((raw[2] << 8) | raw[3]);
  int16_t rz = (int16_t)((raw[4] << 8) | raw[5]);

  float ax = (float)rx / MPU_ACCEL_SCALE_4G;
  float ay = (float)ry / MPU_ACCEL_SCALE_4G;
  float az = (float)rz / MPU_ACCEL_SCALE_4G;

  totalMagG = sqrtf(ax * ax + ay * ay + az * az);
  float devFromGravity = fabsf(totalMagG - 1.0f);
  float stepDelta = fabsf(totalMagG - prevAccelMagG);
  prevAccelMagG = totalMagG;

  dynDeltaG = (devFromGravity > stepDelta) ? devFromGravity : stepDelta;
  return true;
}

// ----------------------------------------------------------------------------
// PIEZOELECTRIC INPUT DIAGNOSTIC & 4 kHz ACQUISITION
// ----------------------------------------------------------------------------
bool verifyPiezoInput() {
  uint32_t sum = 0;
  for (int i = 0; i < 32; i++) {
    sum += analogRead(PIEZO_ADC_PIN);
    delayMicroseconds(250);
  }
  float avgDc = (float)sum / 32.0f;
  Serial.print("# [INIT] Piezo GPIO34 DC bias avg: ");
  Serial.print(avgDc, 1);
  Serial.println(" ADC counts (conditioned midpoint ~2048)");

  // Flag stuck-at-rail wiring faults (near 0 or near 4095) as false
  if (avgDc < 40.0f || avgDc > 4055.0f) {
    Serial.println("# [WARN] Piezo DC bias near rail; check 1.65V biasing circuit");
    return false;
  }
  return true;
}

void acquireFrame(float& outLatestMagG, float& outPeakDynG) {
  outLatestMagG = prevAccelMagG;
  outPeakDynG = 0.0f;
  uint16_t idx = 0;

  for (int sw = 0; sw < SUBWINDOWS_PER_FRAME; sw++) {
    float magG = 0.0f;
    float dynG = 0.0f;
    if (readMPU6050Accel(magG, dynG)) {
      outLatestMagG = magG;
      if (dynG > outPeakDynG) {
        outPeakDynG = dynG;
      }
    }

    uint32_t nextSampleUs = micros();
    for (int s = 0; s < SUBWINDOW_SAMPLES; s++) {
      while ((int32_t)(micros() - nextSampleUs) < 0) {
        // Precise 250 us (~4 kHz) timing loop
      }
      adcBuffer[idx++] = (uint16_t)analogRead(PIEZO_ADC_PIN);
      nextSampleUs += SAMPLE_INTERVAL_US;
    }
  }
}

// ----------------------------------------------------------------------------
// ROLLING 60-SECOND EVENT BUFFER & RESET
// ----------------------------------------------------------------------------
void pruneExpiredEvents(uint32_t nowMs) {
  uint16_t writeIdx = 0;
  for (uint16_t i = 0; i < eventCountStored; i++) {
    if ((uint32_t)(nowMs - eventTimestamps[i]) <= ROLLING_WINDOW_MS) {
      eventTimestamps[writeIdx++] = eventTimestamps[i];
    }
  }
  eventCountStored = writeIdx;
}

void recordValidEvent(uint32_t nowMs) {
  pruneExpiredEvents(nowMs);
  if (eventCountStored < MAX_STORED_EVENTS) {
    eventTimestamps[eventCountStored++] = nowMs;
  } else {
    for (uint16_t i = 1; i < MAX_STORED_EVENTS; i++) {
      eventTimestamps[i - 1] = eventTimestamps[i];
    }
    eventTimestamps[MAX_STORED_EVENTS - 1] = nowMs;
  }
  lastEventMs = nowMs;
}

void resetMonitoringState(bool recalibrate) {
  eventCountStored = 0;
  lastEventMs = 0;
  disturbanceHoldoffUntilMs = 0;
  alertActive = false;
  latestDisturbance = false;
  latestMode = "NORMAL";
  buzzerOutputState = false;
  ledOutputState = false;
  digitalWrite(BUZZER_PIN, LOW);
  digitalWrite(LED_PIN, LOW);

  if (recalibrate) {
    calibrationCount = 0;
    baselineCalibrated = false;
    noiseBaseline = 8.0f;
    dynamicThreshold = MIN_THRESHOLD_ADC;
  }
}

// ----------------------------------------------------------------------------
// NON-BLOCKING ACTUATOR CONTROL
// ----------------------------------------------------------------------------
void updateActuators(uint32_t nowMs, bool eventThisFrame, bool disturbanceNow) {
  if (!monitoringActive) {
    buzzerOutputState = false;
    ledOutputState = false;
  } else if (alertActive) {
    uint32_t phase = nowMs % BUZZER_PULSE_PERIOD_MS;
    buzzerOutputState = (phase < BUZZER_PULSE_ON_MS);
    ledOutputState = true;
  } else {
    buzzerOutputState = false;
    if (disturbanceNow) {
      ledOutputState = ((nowMs / 100UL) % 2 == 0);
    } else if (eventThisFrame) {
      ledOutputState = true;
    } else {
      ledOutputState = ((nowMs % 2000UL) < 100UL);
    }
  }

  digitalWrite(BUZZER_PIN, buzzerOutputState ? HIGH : LOW);
  digitalWrite(LED_PIN, ledOutputState ? HIGH : LOW);
}

// ----------------------------------------------------------------------------
// SERIAL JSON TELEMETRY & COMMAND PARSER
// ----------------------------------------------------------------------------
void emitJsonTelemetry() {
  Serial.print("{\"piezo_rms\":");
  Serial.print(latestPiezoRms, 2);
  Serial.print(",\"piezo_peak\":");
  Serial.print(latestPiezoPeak);
  Serial.print(",\"window_energy\":");
  Serial.print(latestWindowEnergy, 2);
  Serial.print(",\"acceleration\":");
  Serial.print(latestAccelMagG, 3);
  Serial.print(",\"accel_dynamic\":");
  Serial.print(latestAccelDynG, 3);
  Serial.print(",\"baseline\":");
  Serial.print(noiseBaseline, 2);
  Serial.print(",\"threshold\":");
  Serial.print(dynamicThreshold, 2);
  Serial.print(",\"events_per_minute\":");
  Serial.print(eventCountStored);
  Serial.print(",\"disturbance\":");
  Serial.print(latestDisturbance ? "true" : "false");
  Serial.print(",\"alert\":");
  Serial.print(alertActive ? "true" : "false");
  Serial.print(",\"mode\":\"");
  Serial.print(latestMode);
  Serial.print("\",\"piezo_status\":");
  Serial.print(piezoStatus ? "true" : "false");
  Serial.print(",\"mpu_status\":");
  Serial.print(mpuStatus ? "true" : "false");
  Serial.print(",\"buzzer\":");
  Serial.print(buzzerOutputState ? "true" : "false");
  Serial.print(",\"led\":");
  Serial.print(ledOutputState ? "true" : "false");
  Serial.print(",\"monitoring\":");
  Serial.print(monitoringActive ? "true" : "false");
  Serial.print(",\"calibrated\":");
  Serial.print(baselineCalibrated ? "true" : "false");
  Serial.println("}");
}

void processSerialCommands() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      serialCmdBuf.trim();
      serialCmdBuf.toUpperCase();
      if (serialCmdBuf.length() > 0) {
        if (serialCmdBuf == "START") {
          monitoringActive = true;
          Serial.println("# [CMD] Monitoring started");
        } else if (serialCmdBuf == "STOP") {
          monitoringActive = false;
          updateActuators(millis(), false, false);
          Serial.println("# [CMD] Monitoring stopped");
        } else if (serialCmdBuf == "RESET") {
          resetMonitoringState(false);
          Serial.println("# [CMD] Alert and event counter reset");
        } else if (serialCmdBuf == "CALIBRATE") {
          resetMonitoringState(true);
          Serial.println("# [CMD] Baseline recalibration started");
        } else if (serialCmdBuf == "PING") {
          Serial.println("# [PONG] PestAlert ESP32 Ready");
        }
      }
      serialCmdBuf = "";
    } else if (serialCmdBuf.length() < 64) {
      serialCmdBuf += c;
    }
  }
}

// ----------------------------------------------------------------------------
// SETUP
// ----------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);

  Serial.println();
  Serial.println("# =========================================================");
  Serial.println("# PestAlert - Piezoelectric Vibration Analysis Edge Node");
  Serial.println("# =========================================================");

  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(LED_PIN, OUTPUT);
  pinMode(RESET_BTN_PIN, INPUT_PULLUP);
  digitalWrite(BUZZER_PIN, LOW);
  digitalWrite(LED_PIN, LOW);

  // Brief startup indicator test
  digitalWrite(LED_PIN, HIGH);
  digitalWrite(BUZZER_PIN, HIGH);
  delay(70);
  digitalWrite(BUZZER_PIN, LOW);
  digitalWrite(LED_PIN, LOW);

  // Initialize ADC
  analogReadResolution(12);
  analogSetPinAttenuation(PIEZO_ADC_PIN, ADC_11db);
  piezoStatus = verifyPiezoInput();
  Serial.print("# [INIT] Piezo Sensor (GPIO34): ");
  Serial.println(piezoStatus ? "OK" : "CHECK CONDITIONING CIRCUIT");

  // Initialize I2C and MPU6050
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  Wire.setClock(400000);
  mpuStatus = initMPU6050();
  Serial.print("# [INIT] MPU6050 (SDA=21, SCL=22): ");
  if (mpuStatus) {
    Serial.print("OK at 0x");
    Serial.println(mpuAddress, HEX);
    float magG, dynG;
    readMPU6050Accel(magG, dynG);
    latestAccelMagG = magG;
  } else {
    Serial.println("NOT DETECTED (running without accelerometer fusion)");
  }

  lastReportMs = millis();
  Serial.println("# [INIT] Calibrating noise baseline...");
}

// ----------------------------------------------------------------------------
// MAIN LOOP
// ----------------------------------------------------------------------------
void loop() {
  processSerialCommands();

  // Physical BOOT button reset (active LOW)
  if (digitalRead(RESET_BTN_PIN) == LOW) {
    delay(30);
    if (digitalRead(RESET_BTN_PIN) == LOW) {
      resetMonitoringState(false);
      Serial.println("# [BTN] Counter and alert reset via GPIO0");
      while (digitalRead(RESET_BTN_PIN) == LOW) {
        delay(10);
      }
    }
  }

  uint32_t nowMs = millis();

  if (!monitoringActive) {
    updateActuators(nowMs, false, false);
    if ((uint32_t)(nowMs - lastReportMs) >= REPORT_INTERVAL_MS) {
      lastReportMs = nowMs;
      emitJsonTelemetry();
    }
    delay(25);
    return;
  }

  // 1. Acquire 400 piezo samples at ~4 kHz + interleaved MPU6050 checks
  float accelMagG = latestAccelMagG;
  float accelDynG = 0.0f;
  acquireFrame(accelMagG, accelDynG);
  nowMs = millis();

  // 2. Remove DC offset and compute peak amplitude, RMS, and window energy
  uint32_t sumRaw = 0;
  for (uint16_t i = 0; i < FRAME_SAMPLES; i++) {
    sumRaw += adcBuffer[i];
  }
  float dcMean = (float)sumRaw / (float)FRAME_SAMPLES;

  float sumSq = 0.0f;
  uint16_t peakAdc = 0;
  for (uint16_t i = 0; i < FRAME_SAMPLES; i++) {
    float ac = (float)adcBuffer[i] - dcMean;
    float absAc = fabsf(ac);
    if (absAc > (float)peakAdc) {
      peakAdc = (uint16_t)(absAc + 0.5f);
    }
    sumSq += ac * ac;
  }

  float windowEnergy = sumSq / (float)FRAME_SAMPLES;
  float piezoRms = sqrtf(windowEnergy);

  // 3. Prune rolling 60-second window
  pruneExpiredEvents(nowMs);

  // 4. Disturbance check & adaptive thresholding
  bool isDisturbanceSpike = mpuStatus && (accelDynG >= DISTURBANCE_DELTA_G);
  if (isDisturbanceSpike) {
    disturbanceHoldoffUntilMs = nowMs + DISTURBANCE_HOLDOFF_MS;
  }
  bool disturbanceActive = isDisturbanceSpike || ((int32_t)(disturbanceHoldoffUntilMs - nowMs) > 0);

  bool eventDetectedThisFrame = false;

  if (!baselineCalibrated) {
    if (!disturbanceActive) {
      if (calibrationCount == 0) {
        noiseBaseline = piezoRms;
      } else {
        noiseBaseline = 0.85f * noiseBaseline + 0.15f * piezoRms;
      }
      calibrationCount++;
      if (calibrationCount >= CALIBRATION_FRAMES) {
        baselineCalibrated = true;
        Serial.println("# [INIT] Baseline calibration complete");
      }
    }
  }

  float calcThreshold = noiseBaseline * THRESHOLD_MULTIPLIER + THRESHOLD_OFFSET_ADC;
  dynamicThreshold = (calcThreshold > MIN_THRESHOLD_ADC) ? calcThreshold : MIN_THRESHOLD_ADC;

  if (baselineCalibrated) {
    if (disturbanceActive) {
      // Reject external container movement from valid pest event counter
      latestMode = "EXTERNAL DISTURBANCE";
    } else {
      bool piezoTriggered = (piezoRms > dynamicThreshold) ||
                            ((float)peakAdc > dynamicThreshold * 2.4f);

      if (piezoTriggered) {
        if ((uint32_t)(nowMs - lastEventMs) >= EVENT_COOLDOWN_MS) {
          recordValidEvent(nowMs);
          eventDetectedThisFrame = true;
        }
      } else {
        // Update baseline only during quiet background intervals
        noiseBaseline = (1.0f - BASELINE_EMA_ALPHA) * noiseBaseline +
                        BASELINE_EMA_ALPHA * piezoRms;
        calcThreshold = noiseBaseline * THRESHOLD_MULTIPLIER + THRESHOLD_OFFSET_ADC;
        dynamicThreshold = (calcThreshold > MIN_THRESHOLD_ADC) ? calcThreshold : MIN_THRESHOLD_ADC;
      }

      if (eventCountStored >= ALERT_EVENTS_PER_MINUTE) {
        latestMode = "HIGH ACTIVITY";
        alertActive = true;
      } else if (eventCountStored >= POSSIBLE_EVENT_MIN_COUNT || eventDetectedThisFrame) {
        latestMode = "POSSIBLE PEST ACTIVITY";
      } else {
        latestMode = "NORMAL";
      }
    }
  } else {
    latestMode = "NORMAL";
  }

  latestPiezoRms = piezoRms;
  latestPiezoPeak = peakAdc;
  latestWindowEnergy = windowEnergy;
  latestAccelMagG = accelMagG;
  latestAccelDynG = accelDynG;
  latestDisturbance = disturbanceActive;

  updateActuators(nowMs, eventDetectedThisFrame, disturbanceActive);

  if ((uint32_t)(nowMs - lastReportMs) >= REPORT_INTERVAL_MS) {
    lastReportMs = nowMs;
    emitJsonTelemetry();
  }

  delay(1);
}
