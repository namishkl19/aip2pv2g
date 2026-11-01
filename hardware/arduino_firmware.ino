/*
  AI-Based P2P + V2G Energy Management System
  ------------------------------------------------
  Controller : Arduino Uno

  Hardware:
    - 16x2 I2C LCD
    - 2 x INA219
    - 2 x 10k potentiometers
    - 4 push buttons
    - 2 x 5V active-LOW relay modules
    - Buzzer
    - Laptop via USB Serial

  IMPORTANT:
    This firmware is the HARDWARE EMS/SUPERVISOR.

    The laptop can run the actual optimization / AI / MILP
    and send decisions to the Arduino through USB serial.

    Current firmware also contains a rule-based fallback,
    so the hardware can operate without the laptop optimizer.
*/

#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <Adafruit_INA219.h>

// ============================================================
// PIN DEFINITIONS
// ============================================================
const uint8_t PIN_SOC_EV1   = A0;
const uint8_t PIN_SOC_EV2   = A1;

const uint8_t PIN_MODE      = 2;
const uint8_t PIN_EV1_EVENT = 3;
const uint8_t PIN_EV2_EVENT = 4;
const uint8_t PIN_RESET     = 5;

const uint8_t PIN_RELAY_EV1 = 6;
const uint8_t PIN_RELAY_EV2 = 7;

const uint8_t PIN_BUZZER    = 8;

// ============================================================
// I2C ADDRESSES
// ============================================================
const uint8_t INA219_EV1_ADDRESS = 0x40;
const uint8_t INA219_EV2_ADDRESS = 0x41;
const uint8_t LCD_ADDRESS = 0x27;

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

// ============================================================
// SYSTEM STATE
// ============================================================
SystemMode systemMode = MODE_NORMAL;
EVEvent ev1Event = EVENT_NORMAL;
EVEvent ev2Event = EVENT_NORMAL;
GridCondition gridCondition = GRID_NORMAL;
EVCommand ev1Command = CMD_OFF;
EVCommand ev2Command = CMD_OFF;

bool p2pActive = false;
bool v2gActive = false;
bool emergency = false;
bool ev1Connected = true;
bool ev2Connected = true;
bool inaEV1Available = false;
bool inaEV2Available = false;

// NEW: Flag to indicate laptop AI has taken over
bool remoteControlActive = false; 

// ============================================================
// MEASUREMENTS
// ============================================================
float ev1SOC = 0.0;
float ev2SOC = 0.0;
float ev1Voltage = 0.0;
float ev2Voltage = 0.0;
float ev1Current = 0.0;
float ev2Current = 0.0;
float ev1Power = 0.0;
float ev2Power = 0.0;
float ev1EnergyWh = 0.0;
float ev2EnergyWh = 0.0;

// ============================================================
// TIMERS
// ============================================================
unsigned long lastSensorRead = 0;
unsigned long lastLCDUpdate = 0;
unsigned long lastStateTransmit = 0;
unsigned long lastButtonMode = 0;
unsigned long lastButtonEV1 = 0;
unsigned long lastButtonEV2 = 0;
unsigned long lastButtonReset = 0;
unsigned long lastEnergyUpdate = 0;

const unsigned long SENSOR_INTERVAL = 500;
const unsigned long LCD_INTERVAL = 700;
const unsigned long STATE_INTERVAL = 2000;
const unsigned long DEBOUNCE_TIME = 250;

// ============================================================
// LCD PAGE
// ============================================================
uint8_t lcdPage = 0;
unsigned long lastPageSwitch = 0;
const unsigned long LCD_PAGE_TIME = 2500;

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

// ============================================================
// BUZZER
// ============================================================
void beep(uint16_t frequency, uint16_t duration) { tone(PIN_BUZZER, frequency, duration); }
void beepModeChange() { beep(1800, 100); delay(120); beep(2200, 100); }
void beepEvent() { beep(1500, 120); }
void beepP2P() { beep(1800, 100); delay(100); beep(1800, 100); }
void beepV2G() { beep(1200, 100); delay(100); beep(1600, 100); delay(100); beep(2000, 100); }
void beepEmergency() { beep(700, 300); }

// ============================================================
// SENSORS
// ============================================================
float readSOC(uint8_t pin) {
  int raw = analogRead(pin);
  float soc = (raw / 1023.0) * 100.0;
  if (soc < 0.0) soc = 0.0;
  if (soc > 100.0) soc = 100.0;
  return soc;
}

void readEnergySensors() {
  unsigned long now = millis();
  if (now - lastSensorRead < SENSOR_INTERVAL) return;
  lastSensorRead = now;

  ev1SOC = readSOC(PIN_SOC_EV1);
  ev2SOC = readSOC(PIN_SOC_EV2);

  if (inaEV1Available) {
    ev1Voltage = inaEV1.getBusVoltage_V();
    ev1Current = inaEV1.getCurrent_mA() / 1000.0;
    ev1Power = inaEV1.getPower_mW() / 1000.0;
  }
  
  if (inaEV2Available) {
    ev2Voltage = inaEV2.getBusVoltage_V();
    ev2Current = inaEV2.getCurrent_mA() / 1000.0;
    ev2Power = inaEV2.getPower_mW() / 1000.0;
  }
}

// ============================================================
// APPLY RELAY OUTPUTS
// ============================================================
void applyOutputs() {
  if (emergency) {
    digitalWrite(PIN_RELAY_EV1, HIGH);
    digitalWrite(PIN_RELAY_EV2, HIGH);
    return;
  }

  bool relayEV1 = false;
  bool relayEV2 = false;

  if (ev1Command == CMD_CHARGE || ev1Command == CMD_SOURCE || ev1Command == CMD_DISCHARGE) {
    relayEV1 = ev1Connected;
  }

  if (ev2Command == CMD_CHARGE || ev2Command == CMD_SOURCE || ev2Command == CMD_DISCHARGE) {
    relayEV2 = ev2Connected;
  }

  digitalWrite(PIN_RELAY_EV1, relayEV1 ? LOW : HIGH);
  digitalWrite(PIN_RELAY_EV2, relayEV2 ? LOW : HIGH);
}

// ============================================================
// LOCAL FALLBACK EMS
// ============================================================
void runLocalEMS() {
  if (emergency) {
    ev1Command = CMD_SAFE;
    ev2Command = CMD_SAFE;
    p2pActive = false;
    v2gActive = false;
    applyOutputs();
    return;
  }

  p2pActive = false;
  v2gActive = false;

  if (systemMode == MODE_NORMAL) {
    ev1Command = CMD_OFF;
    ev2Command = CMD_OFF;

    if (ev1Connected) {
      if (ev1SOC < 80.0) ev1Command = CMD_CHARGE;
      if (ev1SOC >= 95.0) ev1Command = CMD_OFF;
    }
    if (ev2Connected) {
      if (ev2SOC < 80.0) ev2Command = CMD_CHARGE;
      if (ev2SOC >= 95.0) ev2Command = CMD_OFF;
    }
    if (gridCondition == GRID_PEAK) {
      if (ev1SOC > 40.0) ev1Command = CMD_OFF;
      if (ev2SOC > 40.0) ev2Command = CMD_OFF;
    }
  }
  else if (systemMode == MODE_P2P) {
    ev1Command = CMD_OFF;
    ev2Command = CMD_OFF;
    if (ev1Connected && ev2Connected && ev1SOC >= 80.0 && ev2SOC <= 60.0 && (ev1SOC - ev2SOC) >= 15.0) {
      ev1Command = CMD_SOURCE;
      ev2Command = CMD_CHARGE;
      p2pActive = true;
    } else {
      if (ev1Connected && ev1SOC < 50.0) ev1Command = CMD_CHARGE;
      if (ev2Connected && ev2SOC < 80.0) ev2Command = CMD_CHARGE;
    }
  }
  else if (systemMode == MODE_V2G) {
    ev1Command = CMD_OFF;
    ev2Command = CMD_OFF;
    if (gridCondition == GRID_PEAK) {
      if (ev1Connected && ev1SOC >= 80.0) {
        ev1Command = CMD_DISCHARGE;
        v2gActive = true;
      } else if (ev2Connected && ev2SOC >= 80.0) {
        ev2Command = CMD_DISCHARGE;
        v2gActive = true;
      }
    } else {
      if (ev1Connected && ev1SOC < 80.0) ev1Command = CMD_CHARGE;
      if (ev2Connected && ev2SOC < 80.0) ev2Command = CMD_CHARGE;
    }
  }
  applyOutputs();
}

// ============================================================
// EVENT HANDLING
// ============================================================
void cycleEV1Event() {
  if (ev1Event == EVENT_NORMAL) ev1Event = EVENT_LATE;
  else if (ev1Event == EVENT_LATE) ev1Event = EVENT_EARLY;
  else ev1Event = EVENT_NORMAL;
  beepEvent();
  Serial.print("EVENT,EV1,");
  Serial.println(eventToText(ev1Event));
}

void cycleEV2Event() {
  if (ev2Event == EVENT_NORMAL) ev2Event = EVENT_LATE;
  else if (ev2Event == EVENT_LATE) ev2Event = EVENT_EARLY;
  else ev2Event = EVENT_NORMAL;
  beepEvent();
  Serial.print("EVENT,EV2,");
  Serial.println(eventToText(ev2Event));
}

// ============================================================
// BUTTON HANDLING
// ============================================================
void handleButtons() {
  unsigned long now = millis();

  // MODE BUTTON - Manually overriding returns control to local EMS
  if (digitalRead(PIN_MODE) == LOW && now - lastButtonMode > DEBOUNCE_TIME) {
    lastButtonMode = now;
    remoteControlActive = false; // Break out of laptop AI mode
    if (systemMode == MODE_NORMAL) { systemMode = MODE_P2P; beepP2P(); }
    else if (systemMode == MODE_P2P) { systemMode = MODE_V2G; beepV2G(); }
    else { systemMode = MODE_NORMAL; beepModeChange(); }
    Serial.print("MODE,");
    Serial.println(modeToText(systemMode));
  }

  // EV1 EVENT
  if (digitalRead(PIN_EV1_EVENT) == LOW && now - lastButtonEV1 > DEBOUNCE_TIME) {
    lastButtonEV1 = now;
    cycleEV1Event();
  }

  // EV2 EVENT
  if (digitalRead(PIN_EV2_EVENT) == LOW && now - lastButtonEV2 > DEBOUNCE_TIME) {
    lastButtonEV2 = now;
    cycleEV2Event();
  }

  // RESET
  if (digitalRead(PIN_RESET) == LOW && now - lastButtonReset > DEBOUNCE_TIME) {
    lastButtonReset = now;
    emergency = true;
    remoteControlActive = false; // Break out of laptop AI mode
    ev1Command = CMD_SAFE;
    ev2Command = CMD_SAFE;
    p2pActive = false;
    v2gActive = false;
    digitalWrite(PIN_RELAY_EV1, HIGH);
    digitalWrite(PIN_RELAY_EV2, HIGH);
    beepEmergency();
    Serial.println("EMERGENCY,ACTIVE");
  }
}

// ============================================================
// SERIAL COMMAND PROCESSING
// ============================================================
void processSerialCommand(char *cmd) {
  if (strcmp(cmd, "RESET") == 0) {
    emergency = false;
    ev1Event = EVENT_NORMAL;
    ev2Event = EVENT_NORMAL;
    systemMode = MODE_NORMAL;
    p2pActive = false;
    v2gActive = false;
    ev1Command = CMD_OFF;
    ev2Command = CMD_OFF;
    remoteControlActive = false; // Laptop explicitly releasing control
    Serial.println("ACK,RESET");
    return;
  }

  if (strcmp(cmd, "SAFE") == 0) {
    emergency = true;
    remoteControlActive = false; // Laptop triggers emergency
    ev1Command = CMD_SAFE;
    ev2Command = CMD_SAFE;
    digitalWrite(PIN_RELAY_EV1, HIGH);
    digitalWrite(PIN_RELAY_EV2, HIGH);
    Serial.println("ACK,SAFE");
    return;
  }

  if (strncmp(cmd, "GRID,", 5) == 0) {
    char *value = cmd + 5;
    if (strcmp(value, "PEAK") == 0) gridCondition = GRID_PEAK;
    else if (strcmp(value, "OFFPEAK") == 0) gridCondition = GRID_OFFPEAK;
    else gridCondition = GRID_NORMAL;
    Serial.print("ACK,GRID,");
    Serial.println(gridToText(gridCondition));
    return;
  }

  if (strncmp(cmd, "MODE,", 5) == 0) {
    char *value = cmd + 5;
    if (strcmp(value, "P2P") == 0) systemMode = MODE_P2P;
    else if (strcmp(value, "V2G") == 0) systemMode = MODE_V2G;
    else systemMode = MODE_NORMAL;
    emergency = false;
    remoteControlActive = false; // Explicit mode change reverts to local rules
    Serial.print("ACK,MODE,");
    Serial.println(modeToText(systemMode));
    return;
  }

  if (strncmp(cmd, "EVENT,", 6) == 0) {
    char *p = cmd + 6;
    char *comma = strchr(p, ',');
    if (comma != NULL) {
      *comma = '\0';
      char *evName = p;
      char *eventName = comma + 1;
      EVEvent selectedEvent = EVENT_NORMAL;
      if (strcmp(eventName, "LATE") == 0) selectedEvent = EVENT_LATE;
      else if (strcmp(eventName, "EARLY") == 0) selectedEvent = EVENT_EARLY;

      if (strcmp(evName, "EV1") == 0) ev1Event = selectedEvent;
      else if (strcmp(evName, "EV2") == 0) ev2Event = selectedEvent;
      Serial.println("ACK,EVENT");
    }
    return;
  }

  if (strncmp(cmd, "CONNECT,", 8) == 0) {
    char *value = cmd + 8;
    if (strcmp(value, "EV1") == 0) ev1Connected = true;
    else if (strcmp(value, "EV2") == 0) ev2Connected = true;
    Serial.println("ACK,CONNECT");
    return;
  }

  if (strncmp(cmd, "DISCONNECT,", 11) == 0) {
    char *value = cmd + 11;
    if (strcmp(value, "EV1") == 0) ev1Connected = false;
    else if (strcmp(value, "EV2") == 0) ev2Connected = false;
    Serial.println("ACK,DISCONNECT");
    return;
  }

  // ==========================================================
  // LAPTOP AI DECISION (TAKES OVER HARDWARE)
  // ==========================================================
  if (strncmp(cmd, "DECISION,", 9) == 0) {
    char *p = cmd + 9;
    char *c1 = strchr(p, ',');
    if (c1 == NULL) return;
    *c1 = '\0';
    char *modeTextValue = p;
    char *remaining = c1 + 1;
    char *c2 = strchr(remaining, ',');
    if (c2 == NULL) return;
    *c2 = '\0';
    char *ev1Text = remaining;
    char *ev2Text = c2 + 1;

    // Enter Remote AI Mode
    remoteControlActive = true; 

    if (strcmp(modeTextValue, "P2P") == 0) systemMode = MODE_P2P;
    else if (strcmp(modeTextValue, "V2G") == 0) systemMode = MODE_V2G;
    else systemMode = MODE_NORMAL;

    if (strcmp(ev1Text, "CHARGE") == 0) ev1Command = CMD_CHARGE;
    else if (strcmp(ev1Text, "DISCHARGE") == 0) ev1Command = CMD_DISCHARGE;
    else if (strcmp(ev1Text, "SOURCE") == 0) ev1Command = CMD_SOURCE;
    else ev1Command = CMD_OFF;

    if (strcmp(ev2Text, "CHARGE") == 0) ev2Command = CMD_CHARGE;
    else if (strcmp(ev2Text, "DISCHARGE") == 0) ev2Command = CMD_DISCHARGE;
    else if (strcmp(ev2Text, "SOURCE") == 0) ev2Command = CMD_SOURCE;
    else ev2Command = CMD_OFF;

    emergency = false;

    p2pActive = (systemMode == MODE_P2P && (ev1Command == CMD_SOURCE || ev2Command == CMD_SOURCE));
    v2gActive = (systemMode == MODE_V2G && (ev1Command == CMD_DISCHARGE || ev2Command == CMD_DISCHARGE));

    applyOutputs();
    Serial.println("ACK,DECISION");
    return;
  }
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
  snprintf(line1, sizeof(line1), "E1:%3d E2:%3d", (int)ev1SOC, (int)ev2SOC);
  
  if (remoteControlActive) {
      snprintf(line2, sizeof(line2), "AI: ACTIVE");
  } else {
      snprintf(line2, sizeof(line2), "M:%s", modeToText(systemMode));
  }
  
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
  if (p2pActive) snprintf(line2, sizeof(line2), "P2P:ACTIVE");
  else if (v2gActive) snprintf(line2, sizeof(line2), "V2G:ACTIVE");
  else snprintf(line2, sizeof(line2), "EMS:%s", modeToText(systemMode));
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
  if (now - lastLCDUpdate < LCD_INTERVAL) return;
  lastLCDUpdate = now;

  if (now - lastPageSwitch >= LCD_PAGE_TIME) {
    lastPageSwitch = now;
    lcdPage++;
    if (lcdPage > 4) lcdPage = 0;
  }

  if (emergency) {
    printLCDLine(0, "!!! EMERGENCY !!!");
    printLCDLine(1, "ALL OUTPUTS OFF");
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
// SEND DATA TO LAPTOP
// ============================================================
void sendStateToLaptop() {
  unsigned long now = millis();
  if (now - lastStateTransmit < STATE_INTERVAL) return;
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
  Serial.println(v2gActive ? 1 : 0);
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

  digitalWrite(PIN_RELAY_EV1, HIGH);
  digitalWrite(PIN_RELAY_EV2, HIGH);

  lcd.init(); lcd.backlight();
  printLCDLine(0, "EV EMS STARTING"); printLCDLine(1, "Initializing..."); delay(1500);

  Wire.begin();
  
  inaEV1Available = inaEV1.begin();
  if (inaEV1Available) inaEV1.setCalibration_32V_2A();
  
  inaEV2Available = inaEV2.begin();
  if (inaEV2Available) inaEV2.setCalibration_32V_2A();

  lcd.clear();
  printLCDLine(0, "EV1 INA:"); printLCDLine(1, inaEV1Available ? "CONNECTED" : "NOT FOUND"); delay(1200);
  printLCDLine(0, "EV2 INA:"); printLCDLine(1, inaEV2Available ? "CONNECTED" : "NOT FOUND"); delay(1200);

  lcd.clear();
  printLCDLine(0, "EMS READY"); printLCDLine(1, "USB OPTIMIZER"); delay(1500);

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

  // If the laptop AI has taken over via a DECISION command, we suspend the local autonomous rules
  // and only apply the relay outputs requested by the AI.
  if (remoteControlActive) {
    if (emergency) {
      ev1Command = CMD_SAFE;
      ev2Command = CMD_SAFE;
    }
    applyOutputs();
  } else {
    // If no AI command is active, or if a user manually broke out of AI mode, run local fallback logic
    runLocalEMS();
  }

  updateLCD();
  sendStateToLaptop();
}
