# P2P and V2G Electric Vehicle Energy Management System (MILP-Based)

## 1. Project Overview

This repository provides a **Mixed-Integer Linear Programming (MILP)** Energy Management System (EMS), physics-consistent software simulator, independent constraint validator, Streamlit dashboard, and low-voltage Arduino supervisory controller for a two-EV demonstration fleet supporting Grid-to-Vehicle (G2V), Vehicle-to-Grid (V2G), and Peer-to-Peer (P2P) energy coordination.

> **Terminology & Scope Notice:** Although the legacy repository title used "AI-Based", the optimization engine implemented here is a deterministic **time-indexed MILP** solved via SciPy/HiGHS (`scipy.optimize.milp`), **not** a trained machine-learning model. Additionally, the physical Arduino bench prototype uses two single-pole relays and therefore supports **charge enable/disable switching only** unless dedicated bidirectional converter hardware is installed.

---

## 2. System Architecture

The system is structured across two mutually exclusive operating modes:

1. **Simulation Mode (Software-in-the-Loop):**
   - `SimulationEngine` models EV terminal voltage, current, power ($P = V \cdot I$), energy ($\Delta E = P \cdot \Delta t$), and SOC updates ($\Delta \text{SOC} = 100 \cdot \Delta E_{\text{batt}} / C_{\text{bat}}$) with charging, discharging, and P2P efficiencies.
2. **Hardware Mode (Low-Voltage Arduino Supervisory Bench):**
   - Host laptop runs Streamlit, MILP optimization, validation, and `SerialManager` (115200 baud USB serial with priority queueing, `ACK`/`NACK` tracking, and timeouts).
   - Arduino Uno measures bus voltage/current via two INA219 sensors, reads **potentiometer-emulated SOC** (not real BMS SOC), drives two active-LOW charge-enable relays, enforces hardware safety limits and a communication watchdog, and renders status on a 16x2 I2C LCD.

---

## 3. Software Architecture

| Module | Responsibility |
| :--- | :--- |
| `config/config.py` | Central validated parameters (`EVConfig`, `SystemConfig`, tariffs, limits, tolerances, safety & serial constants) |
| `optimizer/milp_optimizer.py` | Time-indexed MILP (`scipy.optimize.milp` / HiGHS) + fair uncontrolled grid-only baseline |
| `optimizer/validator.py` | Independent numerical verification of all 12 physical, operational, and objective constraints |
| `optimizer/scenario_engine.py` | Pre-optimization scenario mutations (`NORMAL`, `LATE_ARRIVAL`, `EARLY_DEPARTURE`, simulation-only `SOC_MISMATCH`) |
| `optimizer/scheduler.py` | Connects live/simulated `HardwareState` and scenarios to `MILPOptimizer` |
| `simulation/simulation_engine.py` | Physics-consistent EV simulator implementing full serial command protocol |
| `hardware/arduino_protocol.py` | Strict formatting and validation of `STATE`, `ACK`, `NACK`, `EMERGENCY`, `FAULT`, and control commands |
| `hardware/serial_manager.py` | Thread-safe serial transport, `SAFE` priority queue, ACK tracking, stale detection, clean disconnect/reconnect |
| `hardware/data_models.py` | `EVState`, `HardwareState`, and `CommandRecord` dataclasses |
| `hardware/arduino_firmware.ino` | Arduino Uno supervisory controller with sensor checks, watchdog, energy integration, and E-stop lockout |
| `data_logging/data_logger.py` | Fixed 32-column CSV logger (`LOG_COLUMNS`) + legacy `ems_log.csv` recovery (`recover_legacy_csv`) |
| `dashboard/components.py`, `charts.py`, `power_flow.py` | Streamlit UI, Plotly horizon/live charts, baseline/scenario comparisons, honest power-flow banner |
| `app.py` | Streamlit application entry point |

---

## 4. Optimization Mathematical Formulation

For EVs $i \in \mathcal{I} = \{\text{EV1}, \text{EV2}\}$ and discrete intervals $t \in \mathcal{T} = \{0, \dots, N-1\}$ of duration $\Delta t$ hours (default $N = 24$, $\Delta t = 1.0\text{ h}$):

- **All power variables** are in $\text{kW}$.
- **All battery energy variables** are in $\text{kWh}$.
- **Time step $\Delta t$** is in $\text{h}$.
- **Efficiencies** $\eta_i^{\text{ch}}, \eta_i^{\text{dis}}, \eta_{\text{P2P}} \in (0, 1]$ are dimensionless.

---

## 5. Objective Function

Minimize total fleet operating cost ($\$$) over the horizon:

$$\min \sum_{t=0}^{N-1} \left[ \pi_t^{\text{buy}} P_t^{\text{imp}} \Delta t - \pi_t^{\text{sell}} P_t^{\text{exp}} \Delta t + \sum_{i \in \mathcal{I}} c_i^{\text{deg}} \left( P_{i,t}^{\text{g2v}} + P_{i,t}^{\text{p2p,rec}} + P_{i,t}^{\text{v2g}} + P_{i,t}^{\text{p2p,sup}} \right) \Delta t \right]$$

where $\pi_t^{\text{buy}}, \pi_t^{\text{sell}}$ are time-dependent tariffs ($\$/\text{kWh}$) and $c_i^{\text{deg}}$ is battery degradation cost per $\text{kWh}$ throughput. Internal P2P settlement transfers are computed separately for economic reporting and cancel out at the aggregate fleet level (no double-counting).

---

## 6. Decision Variables

For each EV $i \in \{\text{EV1}, \text{EV2}\}$ and interval $t \in \{0, \dots, N-1\}$:

- $P_{i,t}^{\text{g2v}} \ge 0$ ($\text{kW}$): Grid-to-vehicle charging power.
- $P_{i,t}^{\text{v2g}} \ge 0$ ($\text{kW}$): Vehicle-to-grid discharging power.
- $P_{i,t}^{\text{p2p,sup}} \ge 0$ ($\text{kW}$): P2P power supplied by EV $i$ to the peer EV.
- $P_{i,t}^{\text{p2p,rec}} \ge 0$ ($\text{kW}$): P2P power received by EV $i$ from the peer EV.
- $z_{i,t}^{\text{ch}}, z_{i,t}^{\text{dis}} \in \{0, 1\}$: Binary charging and discharging mode indicators.
- $E_{i,t} \ge 0$ ($\text{kWh}$) for $t \in \{0, \dots, N\}$: Stored battery energy at boundary $t$.

At the fleet Point of Common Coupling (PCC) for $t \in \{0, \dots, N-1\}$:

- $P_t^{\text{imp}}, P_t^{\text{exp}} \ge 0$ ($\text{kW}$): Aggregate fleet grid import and export power.
- $u_t^{\text{imp}}, u_t^{\text{exp}} \in \{0, 1\}$: Binary PCC import and export indicators.

---

## 7. Constraints

1. **Initial Battery State:** $E_{i,0} = \frac{\text{SOC}_i^{\text{init}}}{100} C_i^{\text{bat}}$.
2. **Battery Energy Balance:**
   $$E_{i,t+1} = E_{i,t} + \Delta t \left[ \eta_i^{\text{ch}}\left(P_{i,t}^{\text{g2v}} + P_{i,t}^{\text{p2p,rec}}\right) - \frac{1}{\eta_i^{\text{dis}}}\left(P_{i,t}^{\text{v2g}} + P_{i,t}^{\text{p2p,sup}}\right) - P_{i,t}^{\text{drive}} - P_{i,t}^{\text{aux}} \right]$$
   *(When configured, driving energy $E_i^{\text{drive}}$ is distributed uniformly across unavailable intervals $a_{i,t}=0$; default is $0.0\text{ kWh}$.)*
3. **SOC / Energy Bounds:** $E_i^{\min} \le E_{i,t} \le E_i^{\max}$ (with configurable deep-discharge recovery when $E_i^{\text{init}} < E_i^{\min}$ in non-strict mode).
4. **Power Limits, Exclusivity & Availability:**
   $$P_{i,t}^{\text{g2v}} + P_{i,t}^{\text{p2p,rec}} \le P_i^{\text{ch},\max} z_{i,t}^{\text{ch}}, \qquad P_{i,t}^{\text{v2g}} + P_{i,t}^{\text{p2p,sup}} \le P_i^{\text{dis},\max} z_{i,t}^{\text{dis}}, \qquad z_{i,t}^{\text{ch}} + z_{i,t}^{\text{dis}} \le a_{i,t}$$
   where $a_{i,t} \in \{0, 1\}$ enforces zero charging/discharging while away (including overnight schedules).
5. **Departure Target:** $E_{i,t_{\text{dep}}} \ge E_i^{\text{target}}$ at each departure checkpoint $t_{\text{dep}}$.
6. **Aggregate Fleet PCC Limits & Exclusivity:**
   $$P_t^{\text{imp}} - P_t^{\text{exp}} = \sum_{i \in \mathcal{I}} \left( P_{i,t}^{\text{g2v}} - P_{i,t}^{\text{v2g}} \right)$$
   $$P_t^{\text{imp}} \le P_{\text{grid}}^{\text{imp},\max} u_t^{\text{imp}}, \qquad P_t^{\text{exp}} \le P_{\text{grid}}^{\text{exp},\max} u_t^{\text{exp}}, \qquad u_t^{\text{imp}} + u_t^{\text{exp}} \le 1$$
   *(Note: These are aggregate fleet PCC limits, not AC/DC distribution feeder voltage or transformer thermal power-flow constraints.)*

---

## 8. P2P Energy Transfer Model

Directional conservation with link efficiency $\eta_{\text{P2P}}$ (default $0.95$) and bilateral availability:

$$P_{2,t}^{\text{p2p,rec}} = \eta_{\text{P2P}} P_{1,t}^{\text{p2p,sup}}, \qquad P_{1,t}^{\text{p2p,rec}} = \eta_{\text{P2P}} P_{2,t}^{\text{p2p,sup}}$$
$$0 \le P_{i,t}^{\text{p2p,sup}} \le P_{\text{P2P}}^{\max} \, a_{1,t} a_{2,t}$$

Because $z_{i,t}^{\text{ch}} + z_{i,t}^{\text{dis}} \le 1$, an EV cannot simultaneously supply and receive P2P power, nor simultaneously transfer in both directions.

---

## 9. V2G Operating Model

V2G export $P_{i,t}^{\text{v2g}}$ feeds the fleet PCC balance up to $P_{\text{grid}}^{\text{exp},\max}$ and earns $\pi_t^{\text{sell}}$ while accounting for $\eta_i^{\text{dis}}$ and battery degradation $c_i^{\text{deg}}$. V2G export is compared against an equivalent uncontrolled grid-only baseline (`allow_v2g=False`, `allow_p2p=False`) under identical mobility, battery, auxiliary, and tariff inputs.

---

## 10. Simulation Methodology

`SimulationEngine` executes in-memory electrical/battery dynamics decoupled from physical serial hardware:
- $I_i = (P_{\text{req},i} \cdot 1000) / V_i$ ($\text{A}$)
- $P_i = V_i \cdot I_i$ ($\text{W}$, matching optimizer kW setpoints)
- $\Delta E_{\text{terminal},i} = P_i \cdot \Delta t_{\text{h}}$ ($\text{Wh}$)
- $\Delta \text{SOC}_i = 100 \cdot \Delta E_{\text{batt},i} / C_i^{\text{bat}}$ ($\%$, scaled by $\eta_{\text{ch}}$ on charge and $1/\eta_{\text{dis}}$ on discharge)

---

## 11. Hardware Architecture

The physical bench uses a low-voltage DC Arduino Uno supervisor (`BIDIRECTIONAL_HARDWARE_PRESENT = false`):
- **Capabilities:** Read two INA219 bus voltage/current sensors (validated within $[0, 26]\text{ V}$ and $|I| \le 3.2\text{ A}$), integrate measured energy ($E_{\text{Wh}} = \sum V \cdot I \cdot \Delta t$), read two analog potentiometers as **emulated SOC**, switch two active-LOW relays for `CHARGE` vs `OFF`, enforce a $10\text{ s}$ serial communication watchdog, and lock out relays on physical or remote `EMERGENCY STOP` until a $1.5\text{ s}$ physical recovery hold on `PIN_RESET`.
- **Honest Limitation:** Two single-pole relays cannot physically route bidirectional V2G or P2P power. `DISCHARGE` and `SOURCE` commands are rejected by firmware with `NACK,...,UNSUPPORTED_BIDIRECTIONAL_HARDWARE`.

---

## 12. Arduino Wiring & Pin Mapping

| Arduino Pin | Function | Notes |
| :--- | :--- | :--- |
| `A0` | `PIN_SOC_EV1` | 10k potentiometer (emulated EV1 SOC) |
| `A1` | `PIN_SOC_EV2` | 10k potentiometer (emulated EV2 SOC) |
| `D2` | `PIN_MODE` | Push button (`INPUT_PULLUP`) |
| `D3` | `PIN_EV1_EVENT` | Push button (`INPUT_PULLUP`) |
| `D4` | `PIN_EV2_EVENT` | Push button (`INPUT_PULLUP`) |
| `D5` | `PIN_RESET` | Emergency stop / physical recovery hold ($\ge 1.5\text{ s}$) |
| `D6` | `PIN_RELAY_EV1` | 5V active-LOW relay (EV1 charge enable) |
| `D7` | `PIN_RELAY_EV2` | 5V active-LOW relay (EV2 charge enable) |
| `D8` | `PIN_BUZZER` | Audible alert buzzer |
| `A4` / `A5` | I2C `SDA` / `SCL` | LCD (`0x27`), INA219 EV1 (`0x40`), INA219 EV2 (`0x41`) |

---

## 13. Communication Protocol

115200 baud newline-terminated ASCII CSV frames:
- **Host $\to$ Arduino:** `PING`, `SAFE`, `RESET`, `GRID,<OFFPEAK|NORMAL|PEAK>`, `MODE,<NORMAL|P2P|V2G>`, `EVENT,<EV1|EV2>,<NORMAL|LATE|EARLY>`, `CONNECT,<EV1|EV2>`, `DISCONNECT,<EV1|EV2>`, `DECISION,<MODE>,<EV1_CMD>,<EV2_CMD>`
- **Arduino $\to$ Host:**
  - `ACK,<VERB>[,DETAIL]` / `NACK,<VERB>,<REASON>`
  - `EMERGENCY,ACTIVE,<FAULT>` / `EMERGENCY,CLEARED_PHYSICAL`
  - `FAULT,<CODE>`
  - `STATE,EV1SOC,EV2SOC,EV1V,EV1I,EV1P,EV2V,EV2I,EV2P,MODE,GRID,EV1EVENT,EV2EVENT,EV1CMD,EV2CMD,P2P,V2G,EV1EWH,EV2EWH,EMERG,FAULT`

---

## 14. Installation Instructions

```bash
pip install -r requirements.txt
```

Dependencies: `streamlit`, `pandas`, `numpy`, `scipy`, `plotly`, `pyserial` (for USB hardware mode), `pytest`.

---

## 15. Running Instructions

```bash
streamlit run app.py
```

Select **SIMULATION** (for software-only testing) or **HARDWARE** (with Arduino USB serial port selected; mutually exclusive).

---

## 16. Testing Instructions

Using `unittest` (standard library, works in all environments):

```bash
python3 -m unittest discover -s tests -v
```

Or using `pytest` (if installed):

```bash
pytest -v
```

---

## 17. Current Limitations & Capability Classification

### Implemented and Tested (Software Verified)
- Time-indexed 2-EV MILP formulation (`scipy.optimize.milp` / HiGHS) with binary charge/discharge and PCC exclusivity, availability windows, overnight handling, P2P efficiency losses, and degradation cost.
- Uncontrolled grid-only baseline comparison under matched energy/mobility requirements.
- Independent 12-check mathematical constraint validator (`optimizer/validator.py`).
- Physics-consistent `SimulationEngine` with full command ACK/rejection handling.
- Thread-safe `SerialManager` with priority `SAFE` queue, ACK/NACK/timeout tracking, stale-telemetry detection, and disconnect cleanup (verified via mock serial port tests).
- Fixed-schema `DataLogger` (`LOG_COLUMNS`) and safe recovery of all 5,453 records from the supplied malformed `ems_log.csv`.
- Streamlit dashboard & visualization suite (verified via `streamlit.testing.v1.AppTest`).

### Implemented but Not Physically Validated (Hardware Bench Pending)
- Updated `hardware/arduino_firmware.ino` (INA219 I2C health/range checks, Wh energy integration, 10 s comm watchdog, physical `PIN_RESET` emergency recovery hold, and `NACK` rejection of unsupported bidirectional modes) — implemented in source code, **not** compiled/flashed or tested on physical Arduino Uno + INA219 hardware in this software environment.
- Real USB serial communication against physical Arduino hardware (`pyserial` and physical bench absent in this environment).
- Physical bidirectional V2G / P2P power electronics transfer (bench hardware has 2 single-pole relays only).

### Proposed Future Work
- Integration of bidirectional DC-DC / AC-DC power converters for physical P2P and V2G hardware validation.
- Real BMS CAN/UART SOC telemetry replacing analog potentiometers.
- Rolling-horizon / Model Predictive Control (MPC) closed-loop re-optimization timer.
- Distribution feeder voltage/transformer constraints and real-time electricity price forecasting (if ML forecasting is added in future).
