/*
  P2P + V2G EV Energy Management System — Low-Voltage Supervisory Firmware
  ----------------------------------------------------------------------
  Controller : Arduino Uno

  Physical Bench Hardware:
    - 16x2 I2C LCD (0x27)
    - 2 x INA219 DC current/voltage sensors (0x40, 0x41)
    - 2 x 10k potentiometers (emulated/manual SOC input — NOT real BMS SOC)
    - 4 push buttons (MODE, EV1_EVENT, EV2_EVENT, EMERGENCY_RESET)
    - 2 x 5V active-LOW relay modules (charge-enable contactors only)
    - Buzzer
    - Laptop host via USB Serial (115200 baud)

  HONEST HARDWARE ARCHITECTURE NOTICE:
    Two single-pole relays CANNOT physically implement bidirectional AC/DC
    V2G inversion or arbitrary P2P DC-DC power routing.
    With BIDIRECTIONAL_HARDWARE_PRESENT = false (default), only OFF,
    CHARGE (relay ON), and EMERGENCY_STOP (all relays OFF) are physically
    actuable; DISCHARGE (V2G) and SOURCE (P2P) requests are explicitly rejected
    with NACK,...,UNSUPPORTED_HARDWARE so the host never falsely claims
    physical bidirectional power transfer.
*/

#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <Adafruit_INA219.h>
#include <math.h>

// ============================================================
// HARDWARE CAPABILITY & SAFETY CONFIGURATION
// ============================================================
#define BIDIRECTIONAL_HARDWARE_PRESENT false

const float HW_VOLTAGE_MIN_V      = 0.0f;
const float HW_VOLTAGE_MAX_V      = 26.0f;
const float HW_CURRENT_MAX_A      = 3.2f;

const unsigned long SENSOR_INTERVAL_MS          = 500UL;
const unsigned long SENSOR_STALE_TIMEOUT_MS     = 5000UL;
const unsigned long LCD_INTERVAL_MS             = 700UL;
const unsigned long STATE_INTERVAL_MS           = 2000UL;
const unsigned long DEBOUNCE_TIME_MS            = 250UL;
const unsigned long COMM_WATCHDOG_TIMEOUT_MS    = 10000UL;
const unsigned long PHYSICAL_RECOVERY_HOLD_MS   = 1500UL;

// ============================================================
// PIN DEFINITIONS
// ============================================================
const uint8_t PIN_SOC_EV1   = A0;  // Potentiometer-emulated SOC (not real BMS)
const uint8_t PIN_SOC_EV2   = A1;  // Potentiometer-emulated SOC (not real BMS)

const uint8_t PIN_MODE      = 2;
const uint8_t PIN_EV1_EVENT = 3;
const uint8_t PIN_EV2_EVENT = 4;
const uint8_t PIN_RESET     = 5;   // Emergency stop / physical recovery hold

const uint8_t PIN_RELAY_EV1 = 6;   // Active-LOW relay (LOW = energized, HIGH = open/safe)
const uint8_t PIN_RELAY_EV2 = 7;   // Active-LOW relay (LOW = energized, HIGH = open/safe)

const uint8_t PIN_BUZZER    = 8;

// ============================================================
// I2C ADDRESSES
// ============================================================
const uint8_t INA219_EV1_ADDRESS = 0x40;
const uint8_t INA219_EV2_ADDRESS = 0x41;
const uint8_t LCD_ADDRESS        = 0x27;

// ============================================================
// OBJECTS
// ============================================================
LiquidCrystal_I2C lcd(LCD_ADDRESS, 16, 2);
Adafruit_INA219 inaEV1(INA219_EV1_ADDRESS);
Adafruit_INA219 inaEV2(INA219_EV2_ADDRESS);

// ============================================================
// ENUMERATIONS
// ============================================================
enum SystemMode { MODE_NORMAL, MODE_P2P, MODE_V2G };
enum EVEvent { EVENT_NORMAL, EVENT_LATE, EVENT_EARLY };
enum GridCondition { GRID_OFFPEAK, GRID_NORMAL, GRID_PEAK };
enum EVCommand { CMD_OFF, CMD_CHARGE, CMD_DISCHARGE, CMD_SOURCE, CMD_SAFE };
enum LogicalOperatingState {
  OP_OFF,
  OP_CHARGE,
  OP_DISCHARGE,
  OP_SOURCE,
  OP_EMERGENCY_STOP
};

// ============================================================
// SYSTEM STATE
// ============================================================
SystemMode systemMode = MODE_NORMAL;
EVEvent ev1Event = EVENT_NORMAL;
EVEvent ev2Event = EVENT_NORMAL;
GridCondition gridCondition = GRID_NORMAL;
EVCommand ev1Command = CMD_OFF;
EVCommand ev2Command = CMD_OFF;
LogicalOperatingState opState = OP_OFF;

bool p2pActive = false;
bool v2gActive = false;
bool emergency = false;
bool ev1Connected = true;
bool ev2Connected = true;
bool inaEV1Available = false;
bool inaEV2Available = false;
bool ev1SensorHealthy = false;
bool ev2SensorHealthy = false;
bool remoteControlActive = false;
bool commWatchdogFault = false;
char activeFaultCode[24] = "NONE";

// ============================================================
// MEASUREMENTS
// ============================================================
float ev1SOC = 0.0f;       // Emulated via potentiometer A0
float ev2SOC = 0.0f;       // Emulated via potentiometer A1
float ev1Voltage = 0.0f;   // V (INA219)
float ev2Voltage = 0.0f;   // V (INA219)
float ev1Current = 0.0f;   // A (INA219)
float ev2Current = 0.0f;   // A (INA219)
float ev1Power = 0.0f;     // W = V * I
float ev2Power = 0.0f;     // W = V * I
float ev1EnergyWh = 0.0f;  // Cumulative Wh
float ev2EnergyWh = 0.0f;  // Cumulative Wh

// ============================================================
// TIMERS
// ============================================================
unsigned long lastSensorRead = 0;
unsigned long lastEV1ValidSensorMs = 0;
unsigned long lastEV2ValidSensorMs = 0;
unsigned long lastEnergyUpdate = 0;
unsigned long lastLCDUpdate = 0;
unsigned long lastStateTransmit = 0;
unsigned long lastButtonMode = 0;
unsigned long lastButtonEV1 = 0;
unsigned long lastButtonEV2 = 0;
unsigned long lastButtonReset = 0;
unsigned long resetHoldStartMs = 0;
unsigned long lastValidSerialRxMs = 0;

// ============================================================
// LCD PAGE
// ============================================================
uint8_t lcdPage = 0;
unsigned long lastPageSwitch = 0;
const unsigned long LCD_PAGE_TIME = 2500UL;

// ============================================================
// SERIAL INPUT
// ============================================================
char serialBuffer[96];
uint8_t serialIndex = 0;

// ============================================================
// HELPER FUNCTIONS
// ============================================================
const char* modeToText(SystemMode mode) {
  switch (mode) {
    case MODE_NORMAL: return "NORMAL";
    case MODE_P2P:    return "P2P";
    case MODE_V2G:    return "V2G";
  }
  return "NORMAL";
}

const char* gridToText(GridCondition grid) {
  switch (grid) {
    case GRID_OFFPEAK: return "OFFPEAK";
    case GRID_NORMAL:  return "NORMAL";
    case GRID_PEAK:    return "PEAK";
  }
  return "NORMAL";
}

const char* eventToText(EVEvent event) {
  switch (event) {
    case EVENT_NORMAL: return "NORMAL";
    case EVENT_LATE:   return "LATE";
    case EVENT_EARLY:  return "EARLY";
  }
  return "NORMAL";
}

const char* commandToText(EVCommand cmd) {
  switch (cmd) {
    case CMD_OFF:       return "OFF";
    case CMD_CHARGE:    return "CHARGE";
    case CMD_DISCHARGE: return "DISCHARGE";
    case CMD_SOURCE:    return "SOURCE";
    case CMD_SAFE:      return "SAFE";
  }
  return "OFF";
}

void setFault(const char* code) {
  strncpy(activeFaultCode, code, sizeof(activeFaultCode) - 1);
  activeFaultCode[sizeof(activeFaultCode) - 1] = '\0';
}

bool checkI2CPresent(uint8_t addr) {
  Wire.beginTransmission(addr);
  return (Wire.endTransmission() == 0);
}

void forceRelaysSafe() {
  digitalWrite(PIN_RELAY_EV1, HIGH);
  digitalWrite(PIN_RELAY_EV2, HIGH);
}

void triggerEmergencyStop(const char* faultCode) {
  emergency = true;
  remoteControlActive = false;
  ev1Command = CMD_SAFE;
  ev2Command = CMD_SAFE;
  p2pActive = false;
  v2gActive = false;
  opState = OP_EMERGENCY_STOP;
  setFault(faultCode);
  forceRelaysSafe();
  beep(700, 300);
  Serial.print("EMERGENCY,ACTIVE,");
  Serial.println(activeFaultCode);
}

// ============================================================
// BUZZER
// ============================================================
void beep(uint16_t frequency, uint16_t duration) { tone(PIN_BUZZER, frequency, duration); }
void beepModeChange() { beep(1800, 100); delay(120); beep(2200, 100); }
void beepEvent() { beep(1500, 120); }
void beepP2P() { beep(1800, 100); delay(100); beep(1800, 100); }
void beepV2G() { beep(1200, 100); delay(100); beep(1600, 100); delay(100); beep(2000, 100); }

// ============================================================
// SENSORS & ENERGY ACCUMULATION
// ============================================================
float readEmulatedPotSOC(uint8_t pin) {
  // NOTE: Reads analog potentiometer as manually emulated SOC (0-100%),
  // NOT an electrochemical BMS state-of-charge measurement.
  int raw = analogRead(pin);
  float soc = (raw / 1023.0f) * 100.0f;
  if (soc < 0.0f) soc = 0.0f;
  if (soc > 100.0f) soc = 100.0f;
  return soc;
}

bool validateINA219Reading(float v, float i) {
  if (isnan(v) || isnan(i) || isinf(v) || isinf(i)) return false;
  if (v < HW_VOLTAGE_MIN_V || v > HW_VOLTAGE_MAX_V) return false;
  if (fabs(i) > HW_CURRENT_MAX_A) return false;
  return true;
}

void readEnergySensors() {
  unsigned long now = millis();
  if (now - lastSensorRead < SENSOR_INTERVAL_MS) return;
  lastSensorRead = now;

  ev1SOC = readEmulatedPotSOC(PIN_SOC_EV1);
  ev2SOC = readEmulatedPotSOC(PIN_SOC_EV2);

  float dtHours = 0.0f;
  if (lastEnergyUpdate > 0) {
    unsigned long elapsedMs = now - lastEnergyUpdate;
    dtHours = ((float)elapsedMs) / 3600000.0f;
  }
  lastEnergyUpdate = now;

  // EV1 INA219 check & safety validation
  if (inaEV1Available && checkI2CPresent(INA219_EV1_ADDRESS)) {
    float v1 = inaEV1.getBusVoltage_V();
    float i1 = inaEV1.getCurrent_mA() / 1000.0f;
    if (validateINA219Reading(v1, i1)) {
      ev1Voltage = v1;
      ev1Current = i1;
      ev1Power = v1 * i1;  // P(t) = V(t) * I(t) in Watts
      ev1SensorHealthy = true;
      lastEV1ValidSensorMs = now;
      if (dtHours > 0.0f) {
        ev1EnergyWh += ev1Power * dtHours;
      }
    } else {
      ev1SensorHealthy = false;
      triggerEmergencyStop("EV1_RANGE_FAULT");
      return;
    }
  } else {
    ev1SensorHealthy = false;
    if (inaEV1Available && (now - lastEV1ValidSensorMs > SENSOR_STALE_TIMEOUT_MS)) {
      triggerEmergencyStop("EV1_SENSOR_STALE");
      return;
    }
  }

  // EV2 INA219 check & safety validation
  if (inaEV2Available && checkI2CPresent(INA219_EV2_ADDRESS)) {
    float v2 = inaEV2.getBusVoltage_V();
    float i2 = inaEV2.getCurrent_mA() / 1000.0f;
    if (validateINA219Reading(v2, i2)) {
      ev2Voltage = v2;
      ev2Current = i2;
      ev2Power = v2 * i2;  // P(t) = V(t) * I(t) in Watts
      ev2SensorHealthy = true;
      lastEV2ValidSensorMs = now;
      if (dtHours > 0.0f) {
        ev2EnergyWh += ev2Power * dtHours;
      }
    } else {
      ev2SensorHealthy = false;
      triggerEmergencyStop("EV2_RANGE_FAULT");
      return;
    }
  } else {
    ev2SensorHealthy = false;
    if (inaEV2Available && (now - lastEV2ValidSensorMs > SENSOR_STALE_TIMEOUT_MS)) {
      triggerEmergencyStop("EV2_SENSOR_STALE");
      return;
    }
  }
}

// ============================================================
// APPLY RELAY OUTPUTS (HONEST SINGLE-DIRECTION HARDWARE MAP)
// ============================================================
void applyOutputs() {
  if (emergency || commWatchdogFault) {
    forceRelaysSafe();
    opState = OP_EMERGENCY_STOP;
    return;
  }

  bool relayEV1 = false;
  bool relayEV2 = false;

  // On the 2-relay prototype (BIDIRECTIONAL_HARDWARE_PRESENT == false),
  // ONLY CMD_CHARGE physically closes the charge-enable relay, and ONLY
  // if the vehicle is connected and its INA219 sensor is healthy.
  if (ev1Command == CMD_CHARGE) {
    relayEV1 = ev1Connected && ev1SensorHealthy;
  } else if (BIDIRECTIONAL_HARDWARE_PRESENT && (ev1Command == CMD_DISCHARGE || ev1Command == CMD_SOURCE)) {
    relayEV1 = ev1Connected && ev1SensorHealthy;
  }

  if (ev2Command == CMD_CHARGE) {
    relayEV2 = ev2Connected && ev2SensorHealthy;
  } else if (BIDIRECTIONAL_HARDWARE_PRESENT && (ev2Command == CMD_DISCHARGE || ev2Command == CMD_SOURCE)) {
    relayEV2 = ev2Connected && ev2SensorHealthy;
  }

  digitalWrite(PIN_RELAY_EV1, relayEV1 ? LOW : HIGH);
  digitalWrite(PIN_RELAY_EV2, relayEV2 ? LOW : HIGH);

  if (ev1Command == CMD_DISCHARGE || ev2Command == CMD_DISCHARGE) opState = OP_DISCHARGE;
  else if (ev1Command == CMD_SOURCE || ev2Command == CMD_SOURCE) opState = OP_SOURCE;
  else if (ev1Command == CMD_CHARGE || ev2Command == CMD_CHARGE) opState = OP_CHARGE;
  else opState = OP_OFF;
}

// ============================================================
// LOCAL FALLBACK EMS
// ============================================================
void runLocalEMS() {
  if (emergency || commWatchdogFault) {
    ev1Command = CMD_SAFE;
    ev2Command = CMD_SAFE;
    p2pActive = false;
    v2gActive = false;
    applyOutputs();
    return;
  }

  p2pActive = false;
  v2gActive = false;
  ev1Command = CMD_OFF;
  ev2Command = CMD_OFF;

  // Local fallback executes safe unidirectional charging rules on 2-relay hardware.
  if (systemMode == MODE_NORMAL) {
    if (ev1Connected && ev1SensorHealthy && ev1SOC < 80.0f) ev1Command = CMD_CHARGE;
    if (ev2Connected && ev2SensorHealthy && ev2SOC < 80.0f) ev2Command = CMD_CHARGE;
    if (gridCondition == GRID_PEAK) {
      if (ev1SOC > 40.0f) ev1Command = CMD_OFF;
      if (ev2SOC > 40.0f) ev2Command = CMD_OFF;
    }
  } else if (BIDIRECTIONAL_HARDWARE_PRESENT && systemMode == MODE_P2P) {
    if (ev1Connected && ev2Connected && ev1SOC >= 80.0f && ev2SOC <= 60.0f && (ev1SOC - ev2SOC) >= 15.0f) {
      ev1Command = CMD_SOURCE;
      ev2Command = CMD_CHARGE;
      p2pActive = true;
    }
  } else if (BIDIRECTIONAL_HARDWARE_PRESENT && systemMode == MODE_V2G) {
    if (gridCondition == GRID_PEAK) {
      if (ev1Connected && ev1SOC >= 80.0f) { ev1Command = CMD_DISCHARGE; v2gActive = true; }
      else if (ev2Connected && ev2SOC >= 80.0f) { ev2Command = CMD_DISCHARGE; v2gActive = true; }
    }
  }
  applyOutputs();
}

// ============================================================
// EVENT & BUTTON HANDLING
// ============================================================
void cycleEV1Event() {
  if (ev1Event == EVENT_NORMAL) ev1Event = EVENT_LATE;
  else if (ev1Event == EVENT_LATE) ev1Event = EVENT_EARLY;
  else ev1Event = EVENT_NORMAL;
  beepEvent();
  Serial.print("EVENT,EV1,"); Serial.println(eventToText(ev1Event));
}

void cycleEV2Event() {
  if (ev2Event == EVENT_NORMAL) ev2Event = EVENT_LATE;
  else if (ev2Event == EVENT_LATE) ev2Event = EVENT_EARLY;
  else ev2Event = EVENT_NORMAL;
  beepEvent();
  Serial.print("EVENT,EV2,"); Serial.println(eventToText(ev2Event));
}

void handleButtons() {
  unsigned long now = millis();

  if (digitalRead(PIN_MODE) == LOW && now - lastButtonMode > DEBOUNCE_TIME_MS) {
    lastButtonMode = now;
    if (!emergency) {
      remoteControlActive = false;
      if (!BIDIRECTIONAL_HARDWARE_PRESENT) {
        systemMode = MODE_NORMAL;
        beepModeChange();
      } else {
        if (systemMode == MODE_NORMAL) { systemMode = MODE_P2P; beepP2P(); }
        else if (systemMode == MODE_P2P) { systemMode = MODE_V2G; beepV2G(); }
        else { systemMode = MODE_NORMAL; beepModeChange(); }
      }
      Serial.print("MODE,"); Serial.println(modeToText(systemMode));
    }
  }

  if (digitalRead(PIN_EV1_EVENT) == LOW && now - lastButtonEV1 > DEBOUNCE_TIME_MS) {
    lastButtonEV1 = now;
    cycleEV1Event();
  }

  if (digitalRead(PIN_EV2_EVENT) == LOW && now - lastButtonEV2 > DEBOUNCE_TIME_MS) {
    lastButtonEV2 = now;
    cycleEV2Event();
  }

  // PIN_RESET: short press triggers EMERGENCY STOP; holding >= 1.5s performs
  // physical safety recovery ONLY when sensors are healthy.
  if (digitalRead(PIN_RESET) == LOW) {
    if (resetHoldStartMs == 0) {
      resetHoldStartMs = now;
    }
    if (!emergency && (now - lastButtonReset > DEBOUNCE_TIME_MS)) {
      lastButtonReset = now;
      triggerEmergencyStop("PHYSICAL_ESTOP");
    } else if (emergency && (now - resetHoldStartMs >= PHYSICAL_RECOVERY_HOLD_MS)) {
      if ((!inaEV1Available || ev1SensorHealthy) && (!inaEV2Available || ev2SensorHealthy)) {
        emergency = false;
        commWatchdogFault = false;
        ev1Command = CMD_OFF;
        ev2Command = CMD_OFF;
        opState = OP_OFF;
        setFault("NONE");
        resetHoldStartMs = 0;
        lastButtonReset = now;
        beepModeChange();
        Serial.println("EMERGENCY,CLEARED_PHYSICAL");
      }
    }
  } else {
    resetHoldStartMs = 0;
  }
}

// ============================================================
// COMMUNICATION WATCHDOG
// ============================================================
void checkCommWatchdog() {
  if (!remoteControlActive) return;
  unsigned long now = millis();
  if (now - lastValidSerialRxMs > COMM_WATCHDOG_TIMEOUT_MS) {
    remoteControlActive = false;
    commWatchdogFault = true;
    p2pActive = false;
    v2gActive = false;
    ev1Command = CMD_SAFE;
    ev2Command = CMD_SAFE;
    setFault("COMM_WATCHDOG");
    forceRelaysSafe();
    opState = OP_EMERGENCY_STOP;
    Serial.println("FAULT,COMM_WATCHDOG_TIMEOUT");
  }
}

// ============================================================
// SERIAL COMMAND PROCESSING
// ============================================================
bool parseEVCommandToken(const char *tok, EVCommand &out) {
  if (strcmp(tok, "OFF") == 0) { out = CMD_OFF; return true; }
  if (strcmp(tok, "CHARGE") == 0) { out = CMD_CHARGE; return true; }
  if (strcmp(tok, "DISCHARGE") == 0) { out = CMD_DISCHARGE; return true; }
  if (strcmp(tok, "SOURCE") == 0) { out = CMD_SOURCE; return true; }
  return false;
}

void processSerialCommand(char *cmd) {
  lastValidSerialRxMs = millis();

  if (strcmp(cmd, "PING") == 0) {
    Serial.println("ACK,PING");
    return;
  }

  if (strcmp(cmd, "SAFE") == 0) {
    triggerEmergencyStop("REMOTE_ESTOP");
    Serial.println("ACK,SAFE");
    return;
  }

  if (strcmp(cmd, "RESET") == 0) {
    // Safety rule: ordinary remote RESET CANNOT bypass physical emergency recovery.
    if (emergency) {
      Serial.println("NACK,RESET,PHYSICAL_RECOVERY_REQUIRED");
      return;
    }
    commWatchdogFault = false;
    ev1Event = EVENT_NORMAL;
    ev2Event = EVENT_NORMAL;
    systemMode = MODE_NORMAL;
    p2pActive = false;
    v2gActive = false;
    ev1Command = CMD_OFF;
    ev2Command = CMD_OFF;
    remoteControlActive = false;
    setFault("NONE");
    applyOutputs();
    Serial.println("ACK,RESET");
    return;
  }

  // All ordinary operating commands are rejected during EMERGENCY_STOP
  if (emergency) {
    Serial.println("NACK,CMD,EMERGENCY_ACTIVE");
    return;
  }

  if (strncmp(cmd, "GRID,", 5) == 0) {
    char *value = cmd + 5;
    if (strcmp(value, "PEAK") == 0) gridCondition = GRID_PEAK;
    else if (strcmp(value, "OFFPEAK") == 0) gridCondition = GRID_OFFPEAK;
    else if (strcmp(value, "NORMAL") == 0) gridCondition = GRID_NORMAL;
    else {
      Serial.println("NACK,GRID,INVALID_VALUE");
      return;
    }
    Serial.print("ACK,GRID,"); Serial.println(gridToText(gridCondition));
    return;
  }

  if (strncmp(cmd, "MODE,", 5) == 0) {
    char *value = cmd + 5;
    if (strcmp(value, "NORMAL") == 0) {
      systemMode = MODE_NORMAL;
    } else if (strcmp(value, "P2P") == 0 || strcmp(value, "V2G") == 0) {
      if (!BIDIRECTIONAL_HARDWARE_PRESENT) {
        Serial.println("NACK,MODE,UNSUPPORTED_HARDWARE");
        return;
      }
      systemMode = (strcmp(value, "P2P") == 0) ? MODE_P2P : MODE_V2G;
    } else {
      Serial.println("NACK,MODE,INVALID_VALUE");
      return;
    }
    commWatchdogFault = false;
    remoteControlActive = false;
    Serial.print("ACK,MODE,"); Serial.println(modeToText(systemMode));
    return;
  }

  if (strncmp(cmd, "EVENT,", 6) == 0) {
    char *p = cmd + 6;
    char *comma = strchr(p, ',');
    if (comma == NULL) {
      Serial.println("NACK,EVENT,INVALID_ARGS");
      return;
    }
    *comma = '\0';
    char *evName = p;
    char *eventName = comma + 1;
    EVEvent selectedEvent = EVENT_NORMAL;
    if (strcmp(eventName, "NORMAL") == 0) selectedEvent = EVENT_NORMAL;
    else if (strcmp(eventName, "LATE") == 0) selectedEvent = EVENT_LATE;
    else if (strcmp(eventName, "EARLY") == 0) selectedEvent = EVENT_EARLY;
    else {
      Serial.println("NACK,EVENT,INVALID_VALUE");
      return;
    }
    if (strcmp(evName, "EV1") == 0) ev1Event = selectedEvent;
    else if (strcmp(evName, "EV2") == 0) ev2Event = selectedEvent;
    else {
      Serial.println("NACK,EVENT,INVALID_EV");
      return;
    }
    Serial.println("ACK,EVENT");
    return;
  }

  if (strncmp(cmd, "CONNECT,", 8) == 0) {
    char *value = cmd + 8;
    if (strcmp(value, "EV1") == 0) ev1Connected = true;
    else if (strcmp(value, "EV2") == 0) ev2Connected = true;
    else { Serial.println("NACK,CONNECT,INVALID_EV"); return; }
    Serial.println("ACK,CONNECT");
    return;
  }

  if (strncmp(cmd, "DISCONNECT,", 11) == 0) {
    char *value = cmd + 11;
    if (strcmp(value, "EV1") == 0) { ev1Connected = false; ev1Command = CMD_OFF; }
    else if (strcmp(value, "EV2") == 0) { ev2Connected = false; ev2Command = CMD_OFF; }
    else { Serial.println("NACK,DISCONNECT,INVALID_EV"); return; }
    applyOutputs();
    Serial.println("ACK,DISCONNECT");
    return;
  }

  if (strncmp(cmd, "DECISION,", 9) == 0) {
    char *p = cmd + 9;
    char *c1 = strchr(p, ',');
    if (c1 == NULL) { Serial.println("NACK,DECISION,INVALID_ARGS"); return; }
    *c1 = '\0';
    char *modeTextValue = p;
    char *remaining = c1 + 1;
    char *c2 = strchr(remaining, ',');
    if (c2 == NULL) { Serial.println("NACK,DECISION,INVALID_ARGS"); return; }
    *c2 = '\0';
    char *ev1Text = remaining;
    char *ev2Text = c2 + 1;

    SystemMode reqMode;
    if (strcmp(modeTextValue, "NORMAL") == 0) reqMode = MODE_NORMAL;
    else if (strcmp(modeTextValue, "P2P") == 0) reqMode = MODE_P2P;
    else if (strcmp(modeTextValue, "V2G") == 0) reqMode = MODE_V2G;
    else { Serial.println("NACK,DECISION,INVALID_MODE"); return; }

    EVCommand cEV1, cEV2;
    if (!parseEVCommandToken(ev1Text, cEV1) || !parseEVCommandToken(ev2Text, cEV2)) {
      Serial.println("NACK,DECISION,INVALID_EV_CMD");
      return;
    }

    // Reject physically unsupported bidirectional power-flow commands on 2-relay hardware
    if (!BIDIRECTIONAL_HARDWARE_PRESENT) {
      if (cEV1 == CMD_DISCHARGE || cEV1 == CMD_SOURCE || cEV2 == CMD_DISCHARGE || cEV2 == CMD_SOURCE) {
        Serial.println("NACK,DECISION,UNSUPPORTED_BIDIRECTIONAL_HARDWARE");
        return;
      }
    }

    // Reject CHARGE if requested channel sensor is unhealthy or disconnected
    if ((cEV1 == CMD_CHARGE && (!ev1Connected || !ev1SensorHealthy)) ||
        (cEV2 == CMD_CHARGE && (!ev2Connected || !ev2SensorHealthy))) {
      Serial.println("NACK,DECISION,CHANNEL_UNSAFE_OR_DISCONNECTED");
      return;
    }

    commWatchdogFault = false;
    setFault("NONE");
    remoteControlActive = true;
    systemMode = reqMode;
    ev1Command = cEV1;
    ev2Command = cEV2;
    p2pActive = (systemMode == MODE_P2P && (ev1Command == CMD_SOURCE || ev2Command == CMD_SOURCE));
    v2gActive = (systemMode == MODE_V2G && (ev1Command == CMD_DISCHARGE || ev2Command == CMD_DISCHARGE));
    applyOutputs();
    Serial.println("ACK,DECISION");
    return;
  }

  Serial.print("NACK,UNKNOWN,");
  Serial.println(cmd);
}

void handleSerial() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (serialIndex > 0) {
        serialBuffer[serialIndex] = '\0';
        processSerialCommand(serialBuffer);
        serialIndex = 0;
      }
    } else {
      if (serialIndex < sizeof(serialBuffer) - 1) {
        serialBuffer[serialIndex++] = c;
      }
    }
  }
}

// ============================================================
// LCD MANAGER
// ============================================================
void printLCDLine(uint8_t row, const char *text) {
  char buffer[17];
  snprintf(buffer, sizeof(buffer), "%-16s", text);
  lcd.setCursor(0, row);
  lcd.print(buffer);
}

void showLCDPage0() {
  char line1[17]; char line2[17];
  snprintf(line1, sizeof(line1), "POT1:%3d POT2:%3d", (int)ev1SOC, (int)ev2SOC);
  if (remoteControlActive) snprintf(line2, sizeof(line2), "REM:%s", modeToText(systemMode));
  else snprintf(line2, sizeof(line2), "LOC:%s", modeToText(systemMode));
  printLCDLine(0, line1); printLCDLine(1, line2);
}

void showLCDPage1() {
  char line1[17]; char line2[17];
  snprintf(line1, sizeof(line1), "P1:%4.1fW", ev1Power);
  snprintf(line2, sizeof(line2), "P2:%4.1fW", ev2Power);
  printLCDLine(0, line1); printLCDLine(1, line2);
}

void showLCDPage2() {
  char line1[17]; char line2[17];
  snprintf(line1, sizeof(line1), "GRID:%s", gridToText(gridCondition));
  snprintf(line2, sizeof(line2), "FLT:%s", activeFaultCode);
  printLCDLine(0, line1); printLCDLine(1, line2);
}

void showLCDPage3() {
  char line1[17]; char line2[17];
  snprintf(line1, sizeof(line1), "EV1:%s", eventToText(ev1Event));
  snprintf(line2, sizeof(line2), "EV2:%s", eventToText(ev2Event));
  printLCDLine(0, line1); printLCDLine(1, line2);
}

void showLCDPage4() {
  char line1[17]; char line2[17];
  snprintf(line1, sizeof(line1), "E1:%s", commandToText(ev1Command));
  snprintf(line2, sizeof(line2), "E2:%s", commandToText(ev2Command));
  printLCDLine(0, line1); printLCDLine(1, line2);
}

void updateLCD() {
  unsigned long now = millis();
  if (now - lastLCDUpdate < LCD_INTERVAL_MS) return;
  lastLCDUpdate = now;

  if (now - lastPageSwitch >= LCD_PAGE_TIME) {
    lastPageSwitch = now;
    lcdPage = (lcdPage + 1) % 5;
  }

  if (emergency || commWatchdogFault) {
    printLCDLine(0, emergency ? "!!! EMERGENCY !!!" : "!! COMM FAULT !!");
    printLCDLine(1, activeFaultCode);
    return;
  }

  switch (lcdPage) {
    case 0: showLCDPage0(); break;
    case 1: showLCDPage1(); break;
    case 2: showLCDPage2(); break;
    case 3: showLCDPage3(); break;
    case 4: showLCDPage4(); break;
  }
}

// ============================================================
// TELEMETRY TRANSMISSION
// ============================================================
void sendStateToLaptop() {
  unsigned long now = millis();
  if (now - lastStateTransmit < STATE_INTERVAL_MS) return;
  lastStateTransmit = now;

  Serial.print("STATE,");
  Serial.print(ev1SOC, 1); Serial.print(",");
  Serial.print(ev2SOC, 1); Serial.print(",");
  Serial.print(ev1Voltage, 2); Serial.print(",");
  Serial.print(ev1Current, 3); Serial.print(",");
  Serial.print(ev1Power, 2); Serial.print(",");
  Serial.print(ev2Voltage, 2); Serial.print(",");
  Serial.print(ev2Current, 3); Serial.print(",");
  Serial.print(ev2Power, 2); Serial.print(",");
  Serial.print(modeToText(systemMode)); Serial.print(",");
  Serial.print(gridToText(gridCondition)); Serial.print(",");
  Serial.print(eventToText(ev1Event)); Serial.print(",");
  Serial.print(eventToText(ev2Event)); Serial.print(",");
  Serial.print(commandToText(ev1Command)); Serial.print(",");
  Serial.print(commandToText(ev2Command)); Serial.print(",");
  Serial.print(p2pActive ? 1 : 0); Serial.print(",");
  Serial.print(v2gActive ? 1 : 0); Serial.print(",");
  Serial.print(ev1EnergyWh, 3); Serial.print(",");
  Serial.print(ev2EnergyWh, 3); Serial.print(",");
  Serial.print(emergency ? 1 : 0); Serial.print(",");
  Serial.println(activeFaultCode);
}

// ============================================================
// INITIALIZATION
// ============================================================
void setup() {
  Serial.begin(115200);

  pinMode(PIN_MODE, INPUT_PULLUP);
  pinMode(PIN_EV1_EVENT, INPUT_PULLUP);
  pinMode(PIN_EV2_EVENT, INPUT_PULLUP);
  pinMode(PIN_RESET, INPUT_PULLUP);

  pinMode(PIN_RELAY_EV1, OUTPUT);
  pinMode(PIN_RELAY_EV2, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  forceRelaysSafe();

  lcd.init(); lcd.backlight();
  printLCDLine(0, "EV EMS STARTING"); printLCDLine(1, "Initializing..."); delay(1000);

  Wire.begin();

  inaEV1Available = checkI2CPresent(INA219_EV1_ADDRESS) && inaEV1.begin();
  if (inaEV1Available) {
    inaEV1.setCalibration_32V_2A();
    ev1SensorHealthy = true;
    lastEV1ValidSensorMs = millis();
  }

  inaEV2Available = checkI2CPresent(INA219_EV2_ADDRESS) && inaEV2.begin();
  if (inaEV2Available) {
    inaEV2.setCalibration_32V_2A();
    ev2SensorHealthy = true;
    lastEV2ValidSensorMs = millis();
  }

  lastValidSerialRxMs = millis();
  lastEnergyUpdate = millis();

  lcd.clear();
  printLCDLine(0, "EV1 INA:"); printLCDLine(1, inaEV1Available ? "CONNECTED" : "NOT FOUND"); delay(800);
  printLCDLine(0, "EV2 INA:"); printLCDLine(1, inaEV2Available ? "CONNECTED" : "NOT FOUND"); delay(800);
  lcd.clear();
  printLCDLine(0, "EMS READY"); printLCDLine(1, "SAFE STANDBY");

  Serial.println("READY,EMS");
  Serial.print("INA1,"); Serial.println(inaEV1Available ? "OK" : "FAIL");
  Serial.print("INA2,"); Serial.println(inaEV2Available ? "OK" : "FAIL");
  Serial.println("GRID,NORMAL");
  Serial.println("MODE,NORMAL");
}

// ============================================================
// MAIN LOOP
// ============================================================
void loop() {
  handleSerial();
  handleButtons();
  readEnergySensors();
  checkCommWatchdog();

  if (remoteControlActive) {
    if (emergency || commWatchdogFault) {
      ev1Command = CMD_SAFE;
      ev2Command = CMD_SAFE;
    }
    applyOutputs();
  } else {
    runLocalEMS();
  }

  updateLCD();
  sendStateToLaptop();
}
