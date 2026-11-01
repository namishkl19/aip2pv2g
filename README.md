# AI Based Peer to Peer and V2G Energy Management System for Electric Vehicles

This repository contains the software and dashboard side of a hardware-in-the-loop Energy Management System for EVs, developed using Streamlit and Python.

## Architecture

The system operates in a closed loop with an Arduino controller:
1. **Laptop Layer:** Runs Streamlit, optimization engine (MILP), scenario management, and UI.
2. **Hardware Layer (Arduino):** Controls relays, measures voltage/current via INA219, reads physical SOC potentiometers, and outputs to an I2C LCD.

## Installation

1. Install Python 3.9+.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

## Running the Dashboard

```bash
streamlit run app.py
```

## Modes of Operation

- **Hardware Mode:** Connect your Arduino via USB. Select the correct COM port and click "CONNECT". The dashboard reads real hardware measurements (SOC, Voltage, Current, Power) and overrides any software simulated inputs.
- **Simulation Mode:** If hardware is unavailable, select "SIMULATION" in the sidebar and click "START SIM". The software generates mocked metrics allowing you to test scenarios and the optimization engine offline.

## System Workflow

1. **Monitor:** Observe current EV states on the live dashboard.
2. **Scenario Injection:** Use the "Adaptive Scenario Engine" to simulate real-world non-compliance (Late Arrival, Early Departure, SOC Mismatch).
3. **Optimize:** Click "RUN AI OPTIMIZER" to recalculate the optimal charging/discharging schedule.
4. **Hardware Execution:** The optimal decision is parsed and transmitted to the Arduino. You can verify the execution in the "Live Measurement Charts".

## Limitations & Safety

- **Prototype Disclaimer:** This UI controls a low-voltage prototype. **DO NOT** connect the physical prototype directly to mains power.
- **P2P/V2G State:** The dashboard labels P2P and V2G actions as "CONTROL / OPTIMIZATION" decisions. Because the prototype hardware may not have physical bidirectional converters installed, the UI accurately reflects the *decision intent* rather than a false physical transfer.
