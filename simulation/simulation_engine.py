"""
Physics-consistent EV & Microgrid Simulation Engine.

Strictly separated from physical Arduino hardware measurements (`is_simulation=True`,
`soc_source="SIMULATED"`). Implements consistent electrical and battery energy
relationships:
  - P(t) = V(t) * I(t)                        [W]
  - Delta E = P_batt * Delta t                [kWh]
  - Delta SOC = 100 * Delta E / E_battery     [%]
including charging/discharging efficiencies and P2P link transfer efficiency.
"""

import copy
import threading
import time
from typing import Any, Dict, Optional

from config.config import (
    DEFAULT_BATTERY_CAPACITY_KWH,
    DEFAULT_CHARGE_EFFICIENCY,
    DEFAULT_DISCHARGE_EFFICIENCY,
    DEFAULT_MAX_CHARGE_KW,
    DEFAULT_MAX_DISCHARGE_KW,
    DEFAULT_P2P_EFFICIENCY,
    SIM_NOMINAL_VOLTAGE_V,
    SIM_TIME_SCALE,
    SIM_TIMESTEP_S,
    TARIFF,
    TARIFF_CATEGORY_EXISTING_PREMISES,
    TARIFF_EXPORT,
    SystemConfig,
    get_tod_slot,
)
from hardware.arduino_protocol import (
    VALID_EV_COMMANDS,
    VALID_EV_IDS,
    VALID_EVENTS,
    VALID_GRID_CONDITIONS,
    VALID_MODES,
    ArduinoProtocol,
)
from hardware.data_models import CommandRecord, EVState, HardwareState


class SimulationEngine:
    """
    Software-only EV fleet simulation supporting protocol commands,
    optimizer power tracking, and physically consistent SOC/energy evolution.
    """

    def __init__(
        self,
        config: Optional[SystemConfig] = None,
        nominal_voltage_v: float = SIM_NOMINAL_VOLTAGE_V,
        timestep_s: float = SIM_TIMESTEP_S,
        time_scale: float = SIM_TIME_SCALE,
    ):
        self.config = copy.deepcopy(config) if config is not None else SystemConfig()
        self.nominal_voltage_v = float(nominal_voltage_v)
        self.timestep_s = float(timestep_s)
        self.time_scale = float(time_scale)

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._next_cmd_id = 1
        self._last_step_time: Optional[float] = None

        self._ev1_connected = True
        self._ev2_connected = True
        # Target power magnitude (kW) per EV from optimizer or rating defaults
        self._ev_power_setpoint_kw: Dict[str, float] = {"EV1": 0.0, "EV2": 0.0}

        # Simulation clock and cumulative economic counters (₹)
        self.sim_elapsed_hours: float = 0.0
        self.cumulative_grid_import_kwh: float = 0.0
        self.cumulative_grid_export_kwh: float = 0.0
        self.cumulative_grid_import_cost_inr: float = 0.0
        self.cumulative_grid_export_revenue_inr: float = 0.0

        self.current_state = self._build_initial_state()

    def _build_initial_state(self) -> HardwareState:
        ev1_cfg, ev2_cfg = self.config.evs[0], self.config.evs[1]
        st = HardwareState(
            ev1=EVState(
                soc=ev1_cfg.initial_soc_pct,
                voltage=self.nominal_voltage_v,
                soc_source="SIMULATED",
                sensor_healthy=True,
            ),
            ev2=EVState(
                soc=ev2_cfg.initial_soc_pct,
                voltage=self.nominal_voltage_v,
                soc_source="SIMULATED",
                sensor_healthy=True,
            ),
            mode="NORMAL",
            grid_condition="NORMAL",
            connected=False,
            is_simulation=True,
            hardware_bidirectional_capable=True,
        )
        return st

    def start(self) -> None:
        with self._state_lock:
            self.current_state.connected = True
            self.current_state.is_simulation = True
            self.current_state.last_update = time.time()
            self._last_step_time = time.time()
        if not self._running:
            self._running = True
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        with self._state_lock:
            self.current_state.connected = False

    def is_running(self) -> bool:
        return self._running

    def set_time_scale(self, scale: float) -> None:
        if scale <= 0:
            raise ValueError("time_scale must be > 0.")
        with self._state_lock:
            self.time_scale = float(scale)

    def update_tariff_config(self, config: SystemConfig) -> None:
        """Update tariff category/start_hour/custom tariffs on the live simulator."""
        with self._state_lock:
            self.config.tariff_category = config.tariff_category
            self.config.premises_flat_tariff_inr_per_kwh = config.premises_flat_tariff_inr_per_kwh
            self.config.start_hour = config.start_hour
            self.config.buy_tariffs = list(config.buy_tariffs) if config.buy_tariffs is not None else None
            self.config.sell_tariffs = list(config.sell_tariffs) if config.sell_tariffs is not None else None
            self.config.p2p_internal_price_per_kwh = config.p2p_internal_price_per_kwh

    def _resolve_rates_for_hour(self, sim_hour: float) -> tuple[float, float, Dict[str, Any]]:
        """
        Return (import_rate_inr_kwh, export_rate_inr_kwh, tod_slot) for sim_hour.
        Export rate remains strictly separate from the TNPDCL import tariff.
        """
        slot = get_tod_slot(sim_hour)
        cond = slot["grid_condition"]

        if self.config.buy_tariffs is not None and self.config.time_step_hours > 0:
            step_idx = int(self.sim_elapsed_hours / self.config.time_step_hours) % len(self.config.buy_tariffs)
            import_rate = float(self.config.buy_tariffs[step_idx])
        elif self.config.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES:
            import_rate = float(self.config.premises_flat_tariff_inr_per_kwh or 0.0)
        else:
            import_rate = float(slot["rate_inr_per_kwh"])

        if self.config.sell_tariffs is not None and self.config.time_step_hours > 0:
            step_idx = int(self.sim_elapsed_hours / self.config.time_step_hours) % len(self.config.sell_tariffs)
            export_rate = float(self.config.sell_tariffs[step_idx])
        else:
            export_rate = float(TARIFF_EXPORT.get(cond, TARIFF["V2G_REVENUE"]))

        return import_rate, export_rate, slot

    def get_current_tariff_info(self) -> Dict[str, Any]:
        """Return current simulation timestamp tariff, assumption rates, and cost totals."""
        with self._state_lock:
            sim_hour = (self.config.start_hour + self.sim_elapsed_hours) % 24.0
            import_rate, export_rate, slot = self._resolve_rates_for_hour(sim_hour)
            return {
                "sim_hour": sim_hour,
                "sim_elapsed_hours": self.sim_elapsed_hours,
                "tariff_category": self.config.tariff_category,
                "import_tariff_inr_per_kwh": import_rate,
                "export_tariff_inr_per_kwh": export_rate,
                "period_name": (
                    "Premises-Specific Tariff"
                    if self.config.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES
                    else slot["period_name"]
                ),
                "grid_condition": slot["grid_condition"],
                "cumulative_grid_import_kwh": self.cumulative_grid_import_kwh,
                "cumulative_grid_export_kwh": self.cumulative_grid_export_kwh,
                "cumulative_grid_import_cost_inr": self.cumulative_grid_import_cost_inr,
                "cumulative_grid_export_revenue_inr": self.cumulative_grid_export_revenue_inr,
            }

    def apply_optimizer_dispatch(
        self,
        mode: str,
        ev1_cmd: str,
        ev2_cmd: str,
        ev1_power_kw: float,
        ev2_power_kw: float,
    ) -> CommandRecord:
        """
        Apply an optimizer dispatch decision including explicit kW power setpoints
        so simulated currents, powers, and SOC deltas match the MILP schedule.
        """
        with self._state_lock:
            self._ev_power_setpoint_kw["EV1"] = abs(float(ev1_power_kw))
            self._ev_power_setpoint_kw["EV2"] = abs(float(ev2_power_kw))
        cmd_str = ArduinoProtocol.format_decision(mode, ev1_cmd, ev2_cmd)
        return self.send_command(cmd_str, preserve_setpoints=True)

    def send_command(self, cmd: str, preserve_setpoints: bool = False) -> CommandRecord:
        """
        Validate and execute a protocol command in simulation, returning an
        explicit CommandRecord (`ACCEPTED` or `REJECTED`).
        """
        cleaned = cmd.strip()
        parts = cleaned.split(",") if cleaned else []
        verb = parts[0].upper() if parts else ""
        now = time.time()

        with self._state_lock:
            rec = CommandRecord(
                cmd_id=self._next_cmd_id,
                raw_command=cmd,
                command_verb=verb,
                status="TRANSMITTED",
                created_at=now,
                sent_at=now,
                priority=0 if verb == "SAFE" else 10,
            )
            self._next_cmd_id += 1

            if not parts:
                rec.status = "REJECTED"
                rec.reason = "Empty command"
                self.current_state.last_ack_status = "REJECTED"
                self.current_state.last_ack_message = f"NACK,{rec.reason}"
                return rec

            if verb == "PING":
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,PING"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = "ACK,PING"
                return rec

            if verb == "SAFE":
                self.current_state.emergency_active = True
                self.current_state.fault_code = "REMOTE_ESTOP"
                self.current_state.p2p_active = False
                self.current_state.v2g_active = False
                self.current_state.ev1.command = "SAFE"
                self.current_state.ev2.command = "SAFE"
                self._ev_power_setpoint_kw["EV1"] = 0.0
                self._ev_power_setpoint_kw["EV2"] = 0.0
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,SAFE"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = "ACK,SAFE"
                return rec

            if verb == "RESET":
                self.current_state.emergency_active = False
                self.current_state.fault_code = "NONE"
                self.current_state.comm_watchdog_fault = False
                self.current_state.mode = "NORMAL"
                self.current_state.p2p_active = False
                self.current_state.v2g_active = False
                self.current_state.ev1.event = "NORMAL"
                self.current_state.ev2.event = "NORMAL"
                self.current_state.ev1.command = "OFF"
                self.current_state.ev2.command = "OFF"
                self._ev_power_setpoint_kw["EV1"] = 0.0
                self._ev_power_setpoint_kw["EV2"] = 0.0
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,RESET"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = "ACK,RESET"
                return rec

            if self.current_state.emergency_active:
                rec.status = "REJECTED"
                rec.reason = "EMERGENCY_ACTIVE"
                self.current_state.last_ack_status = "REJECTED"
                self.current_state.last_ack_message = f"NACK,{verb},EMERGENCY_ACTIVE"
                return rec

            if verb == "MODE" and len(parts) == 2 and parts[1] in VALID_MODES:
                m = parts[1]
                self.current_state.mode = m
                if m == "P2P":
                    self.current_state.p2p_active = True
                    self.current_state.v2g_active = False
                    self.current_state.ev1.command = "SOURCE"
                    self.current_state.ev2.command = "CHARGE"
                    if not preserve_setpoints:
                        self._ev_power_setpoint_kw["EV1"] = self.config.p2p_max_power_kw
                        self._ev_power_setpoint_kw["EV2"] = self.config.p2p_max_power_kw * self.config.p2p_efficiency
                elif m == "V2G":
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = True
                    self.current_state.ev1.command = "DISCHARGE"
                    self.current_state.ev2.command = "DISCHARGE"
                    if not preserve_setpoints:
                        self._ev_power_setpoint_kw["EV1"] = self.config.evs[0].max_discharge_kw
                        self._ev_power_setpoint_kw["EV2"] = self.config.evs[1].max_discharge_kw
                else:
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = False
                    self.current_state.ev1.command = "OFF"
                    self.current_state.ev2.command = "OFF"
                    if not preserve_setpoints:
                        self._ev_power_setpoint_kw["EV1"] = 0.0
                        self._ev_power_setpoint_kw["EV2"] = 0.0
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = f"ACK,MODE,{m}"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = rec.reason
                return rec

            if verb == "GRID" and len(parts) == 2 and parts[1] in VALID_GRID_CONDITIONS:
                self.current_state.grid_condition = parts[1]
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = f"ACK,GRID,{parts[1]}"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = rec.reason
                return rec

            if verb == "EVENT" and len(parts) == 3 and parts[1] in VALID_EV_IDS and parts[2] in VALID_EVENTS:
                if parts[1] == "EV1":
                    self.current_state.ev1.event = parts[2]
                else:
                    self.current_state.ev2.event = parts[2]
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,EVENT"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = rec.reason
                return rec

            if verb == "CONNECT" and len(parts) == 2 and parts[1] in VALID_EV_IDS:
                if parts[1] == "EV1":
                    self._ev1_connected = True
                else:
                    self._ev2_connected = True
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,CONNECT"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = rec.reason
                return rec

            if verb == "DISCONNECT" and len(parts) == 2 and parts[1] in VALID_EV_IDS:
                if parts[1] == "EV1":
                    self._ev1_connected = False
                    self.current_state.ev1.command = "OFF"
                    self._ev_power_setpoint_kw["EV1"] = 0.0
                else:
                    self._ev2_connected = False
                    self.current_state.ev2.command = "OFF"
                    self._ev_power_setpoint_kw["EV2"] = 0.0
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,DISCONNECT"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = rec.reason
                return rec

            if verb == "DECISION" and len(parts) == 4:
                mode, ev1_cmd, ev2_cmd = parts[1], parts[2], parts[3]
                if mode not in VALID_MODES or ev1_cmd not in VALID_EV_COMMANDS or ev2_cmd not in VALID_EV_COMMANDS:
                    rec.status = "REJECTED"
                    rec.reason = "INVALID_DECISION_ARGS"
                    self.current_state.last_ack_status = "REJECTED"
                    self.current_state.last_ack_message = f"NACK,DECISION,{rec.reason}"
                    return rec

                self.current_state.mode = mode
                self.current_state.ev1.command = ev1_cmd if self._ev1_connected else "OFF"
                self.current_state.ev2.command = ev2_cmd if self._ev2_connected else "OFF"

                if not preserve_setpoints:
                    self._ev_power_setpoint_kw["EV1"] = self._default_kw_for_cmd("EV1", self.current_state.ev1.command)
                    self._ev_power_setpoint_kw["EV2"] = self._default_kw_for_cmd("EV2", self.current_state.ev2.command)

                # Enforce P2P receiving power conservation if one EV sources to the other
                if mode == "P2P":
                    if self.current_state.ev1.command == "SOURCE" and self.current_state.ev2.command == "CHARGE":
                        sup_kw = min(self._ev_power_setpoint_kw["EV1"], self.config.p2p_max_power_kw)
                        self._ev_power_setpoint_kw["EV1"] = sup_kw
                        self._ev_power_setpoint_kw["EV2"] = sup_kw * self.config.p2p_efficiency
                    elif self.current_state.ev2.command == "SOURCE" and self.current_state.ev1.command == "CHARGE":
                        sup_kw = min(self._ev_power_setpoint_kw["EV2"], self.config.p2p_max_power_kw)
                        self._ev_power_setpoint_kw["EV2"] = sup_kw
                        self._ev_power_setpoint_kw["EV1"] = sup_kw * self.config.p2p_efficiency

                self.current_state.p2p_active = mode == "P2P" and (
                    self.current_state.ev1.command == "SOURCE" or self.current_state.ev2.command == "SOURCE"
                )
                self.current_state.v2g_active = mode == "V2G" and (
                    self.current_state.ev1.command == "DISCHARGE" or self.current_state.ev2.command == "DISCHARGE"
                )
                rec.status = "ACCEPTED"
                rec.ack_at = now
                rec.reason = "ACK,DECISION"
                self.current_state.last_ack_status = "ACCEPTED"
                self.current_state.last_ack_message = "ACK,DECISION"
                return rec

            rec.status = "REJECTED"
            rec.reason = f"UNSUPPORTED_OR_MALFORMED_COMMAND:{cleaned}"
            self.current_state.last_ack_status = "REJECTED"
            self.current_state.last_ack_message = f"NACK,UNKNOWN,{verb}"
            return rec

    def _default_kw_for_cmd(self, ev_id: str, cmd: str) -> float:
        ev_cfg = self.config.evs[0] if ev_id == "EV1" else self.config.evs[1]
        if cmd == "CHARGE":
            return ev_cfg.max_charge_kw
        if cmd in ("DISCHARGE", "SOURCE"):
            return ev_cfg.max_discharge_kw
        return 0.0

    def step(self, dt_seconds: Optional[float] = None) -> HardwareState:
        """
        Advance the physical simulation by dt_seconds (scaled by self.time_scale).
        Exposed for deterministic testing as well as background loop execution.
        """
        now = time.time()
        with self._state_lock:
            if dt_seconds is None:
                if self._last_step_time is None:
                    dt_real = self.timestep_s
                else:
                    dt_real = max(0.0, now - self._last_step_time)
            else:
                dt_real = max(0.0, float(dt_seconds))
            self._last_step_time = now
            self.current_state.last_update = now

            dt_hours = (dt_real * self.time_scale) / 3600.0

            def update_ev(ev: EVState, ev_cfg, connected: bool, setpoint_kw: float) -> None:
                ev.voltage = self.nominal_voltage_v
                if self.current_state.emergency_active or not connected or ev.command in ("OFF", "SAFE"):
                    ev.current = 0.0
                    ev.power = 0.0
                    return

                req_kw = abs(setpoint_kw)
                if req_kw <= 0.0:
                    req_kw = self._default_kw_for_cmd(ev_cfg.ev_id, ev.command)

                cap_kwh = ev_cfg.battery_capacity_kwh
                e_curr_kwh = (ev.soc / 100.0) * cap_kwh

                if ev.command == "CHARGE":
                    req_kw = min(req_kw, ev_cfg.max_charge_kw)
                    # Cap charge so SOC does not exceed 100%
                    if ev.soc >= 100.0 or dt_hours <= 0.0:
                        actual_kw = 0.0 if ev.soc >= 100.0 else req_kw
                    else:
                        max_delta_e = max(0.0, cap_kwh - e_curr_kwh)
                        max_kw_room = max_delta_e / (ev_cfg.charge_efficiency * dt_hours)
                        actual_kw = min(req_kw, max_kw_room)
                    bus_w = actual_kw * 1000.0
                    ev.current = bus_w / ev.voltage if ev.voltage > 0 else 0.0
                    ev.power = ev.voltage * ev.current  # P = V * I [W]
                    delta_e_batt_kwh = ev_cfg.charge_efficiency * (ev.power / 1000.0) * dt_hours
                    ev.energy += ev.power * dt_hours  # Terminal energy in Wh
                    ev.soc = min(100.0, ev.soc + (100.0 * delta_e_batt_kwh / cap_kwh))

                elif ev.command in ("DISCHARGE", "SOURCE"):
                    req_kw = min(req_kw, ev_cfg.max_discharge_kw)
                    if ev.soc <= 0.0 or dt_hours <= 0.0:
                        actual_kw = 0.0 if ev.soc <= 0.0 else req_kw
                    else:
                        max_delta_e = max(0.0, e_curr_kwh)
                        max_kw_room = (max_delta_e * ev_cfg.discharge_efficiency) / dt_hours
                        actual_kw = min(req_kw, max_kw_room)
                    bus_w = -actual_kw * 1000.0
                    ev.current = bus_w / ev.voltage if ev.voltage > 0 else 0.0
                    ev.power = ev.voltage * ev.current  # P = V * I [W], negative on discharge
                    delta_e_batt_kwh = (ev.power / 1000.0) * dt_hours / ev_cfg.discharge_efficiency
                    ev.energy += ev.power * dt_hours
                    ev.soc = max(0.0, ev.soc + (100.0 * delta_e_batt_kwh / cap_kwh))
                else:
                    ev.current = 0.0
                    ev.power = 0.0

            update_ev(self.current_state.ev1, self.config.evs[0], self._ev1_connected, self._ev_power_setpoint_kw["EV1"])
            update_ev(self.current_state.ev2, self.config.evs[1], self._ev2_connected, self._ev_power_setpoint_kw["EV2"])

            if dt_hours > 0.0:
                sim_hour = (self.config.start_hour + self.sim_elapsed_hours) % 24.0
                import_rate, export_rate, _ = self._resolve_rates_for_hour(sim_hour)
                if not self.current_state.p2p_active:
                    net_grid_kw = (self.current_state.ev1.power + self.current_state.ev2.power) / 1000.0
                    if net_grid_kw > 0.0:
                        imp_kwh = net_grid_kw * dt_hours
                        self.cumulative_grid_import_kwh += imp_kwh
                        self.cumulative_grid_import_cost_inr += import_rate * imp_kwh
                    elif net_grid_kw < 0.0:
                        exp_kwh = (-net_grid_kw) * dt_hours
                        self.cumulative_grid_export_kwh += exp_kwh
                        self.cumulative_grid_export_revenue_inr += export_rate * exp_kwh
                self.sim_elapsed_hours += dt_hours

            st = self.current_state
            st.raw_packet = (
                f"STATE,{st.ev1.soc:.1f},{st.ev2.soc:.1f},"
                f"{st.ev1.voltage:.2f},{st.ev1.current:.3f},{st.ev1.power:.2f},"
                f"{st.ev2.voltage:.2f},{st.ev2.current:.3f},{st.ev2.power:.2f},"
                f"{st.mode},{st.grid_condition},"
                f"{st.ev1.event},{st.ev2.event},"
                f"{st.ev1.command},{st.ev2.command},"
                f"{int(st.p2p_active)},{int(st.v2g_active)},"
                f"{st.ev1.energy:.3f},{st.ev2.energy:.3f},"
                f"{int(st.emergency_active)},{st.fault_code}"
            )
            return copy.deepcopy(st)

    def _loop(self) -> None:
        while self._running:
            self.step()
            time.sleep(self.timestep_s)

    def get_state_copy(self) -> HardwareState:
        with self._state_lock:
            return copy.deepcopy(self.current_state)
