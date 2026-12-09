"""
Main Streamlit application for the P2P + V2G EV Energy Management System.
"""

import time
import streamlit as st

from config.config import (
    LOGGING_INTERVAL,
    STREAMLIT_REFRESH_INTERVAL,
    TARIFF_CATEGORY_EXISTING_PREMISES,
    get_tod_import_tariff,
)
from dashboard.charts import render_live_charts, render_optimization_charts
from dashboard.components import (
    render_ai_optimizer,
    render_ev_cards,
    render_manual_controls,
    render_scenario_controls,
    render_sensor_comm_status,
    render_sidebar,
    render_tariff_overview,
    render_top_status,
)
from dashboard.power_flow import render_power_flow
from data_logging.data_logger import DataLogger
from hardware.arduino_protocol import ArduinoProtocol
from hardware.data_models import HardwareState
from hardware.serial_manager import SerialManager
from optimizer.scenario_engine import ScenarioEngine
from optimizer.scheduler import Scheduler
from simulation.simulation_engine import SimulationEngine


st.set_page_config(page_title="P2P/V2G EV EMS (MILP)", layout="wide")

# Session State Initialization
if "serial_manager" not in st.session_state:
    st.session_state.serial_manager = SerialManager()
if "sim_engine" not in st.session_state:
    st.session_state.sim_engine = SimulationEngine()
if "scenario_engine" not in st.session_state:
    st.session_state.scenario_engine = ScenarioEngine()
if "scheduler" not in st.session_state:
    st.session_state.scheduler = Scheduler()
if "opt_result" not in st.session_state:
    st.session_state.opt_result = None
if "scenario_history" not in st.session_state:
    st.session_state.scenario_history = []
if "data_logger" not in st.session_state:
    st.session_state.data_logger = DataLogger(logging_interval_s=LOGGING_INTERVAL)
if "hardware_mode" not in st.session_state:
    st.session_state.hardware_mode = False
if "connected" not in st.session_state:
    st.session_state.connected = False
if "prev_control_mode" not in st.session_state:
    st.session_state.prev_control_mode = "LOCAL FALLBACK"
if "prev_op_mode" not in st.session_state:
    st.session_state.prev_op_mode = "SIMULATION"
if "prev_grid_cond" not in st.session_state:
    st.session_state.prev_grid_cond = None
if "last_dispatch_feedback" not in st.session_state:
    st.session_state.last_dispatch_feedback = None


def disconnect_from_system() -> None:
    if st.session_state.serial_manager.is_connected():
        st.session_state.serial_manager.disconnect()
    if st.session_state.sim_engine.is_running():
        st.session_state.sim_engine.stop()
    st.session_state.connected = False
    st.session_state.prev_grid_cond = None


def handle_mode_switch(new_mode: str) -> None:
    if st.session_state.prev_op_mode != new_mode:
        # Mutual exclusion: switching between HARDWARE and SIMULATION safely stops previous connection
        disconnect_from_system()
        st.session_state.hardware_mode = (new_mode == "HARDWARE")
        st.session_state.prev_op_mode = new_mode
        st.session_state.last_dispatch_feedback = None


def connect_to_system(port, is_sim: bool) -> None:
    disconnect_from_system()
    if is_sim:
        st.session_state.sim_engine.start()
        st.session_state.hardware_mode = False
        st.session_state.connected = True
    else:
        if port:
            success = st.session_state.serial_manager.connect(port)
            if success:
                st.session_state.hardware_mode = True
                st.session_state.connected = True
            else:
                err = st.session_state.serial_manager.get_state_copy().connection_error
                st.error(f"Failed to connect to serial port '{port}': {err}")
        else:
            st.error("Please enter or select a valid serial port.")


def send_cmd(cmd: str, wait_ack: bool = True):
    if not st.session_state.connected:
        st.warning("System is not connected. Connect Hardware or Start Simulation first.")
        return None
    if st.session_state.hardware_mode:
        if wait_ack:
            return st.session_state.serial_manager.send_command_and_wait(cmd)
        return st.session_state.serial_manager.send_command(cmd)
    return st.session_state.sim_engine.send_command(cmd)


available_ports = SerialManager.get_available_ports()
mode, control_mode, grid_cond, sys_cfg, selected_hour = render_sidebar(
    available_ports,
    connect_to_system,
    disconnect_from_system,
    mode_change_cb=handle_mode_switch,
)
st.session_state.sim_engine.update_tariff_config(sys_cfg)

# Handle control mode change releasing remote MILP lock
if st.session_state.connected and st.session_state.prev_control_mode != control_mode:
    if st.session_state.prev_control_mode == "AUTO / MILP OPTIMIZATION":
        send_cmd(ArduinoProtocol.format_reset())
    st.session_state.prev_control_mode = control_mode

# Retrieve current system state
if st.session_state.connected:
    if st.session_state.hardware_mode:
        st.session_state.serial_manager.is_telemetry_stale()
        current_state = st.session_state.serial_manager.get_state_copy()
        if not current_state.connected:
            st.session_state.connected = False
    else:
        current_state = st.session_state.sim_engine.get_state_copy()
else:
    current_state = HardwareState.default()
    current_state.is_simulation = (mode == "SIMULATION")

# Sync grid condition only when user changes selection
if st.session_state.connected and st.session_state.prev_grid_cond != grid_cond:
    send_cmd(ArduinoProtocol.format_grid(grid_cond))
    st.session_state.prev_grid_cond = grid_cond

top_status_placeholder = st.container()
ev_and_flow_placeholder = st.container()
st.markdown("---")

col_opt, col_scen = st.columns([1, 1])

with col_opt:
    if control_mode == "AUTO / MILP OPTIMIZATION":
        if st.button("RUN MILP OPTIMIZER", type="primary"):
            scen_eng = st.session_state.scenario_engine
            is_hw = (mode == "HARDWARE")

            if is_hw and current_state.connected:
                if current_state.ev1.event == "LATE":
                    scen_eng.set_late_arrival("EV1", 2.0)
                elif current_state.ev1.event == "EARLY":
                    scen_eng.set_early_departure("EV1", 2.0)
                elif current_state.ev2.event == "LATE":
                    scen_eng.set_late_arrival("EV2", 2.0)
                elif current_state.ev2.event == "EARLY":
                    scen_eng.set_early_departure("EV2", 2.0)

            res = st.session_state.scheduler.run_optimization(
                current_state,
                scenario=scen_eng.get_current_scenario(),
                system_config=sys_cfg,
                is_hardware_mode=is_hw,
            )
            st.session_state.opt_result = res

            if res.is_feasible_and_valid:
                scen_name = scen_eng.get_current_scenario().name
                st.session_state.scenario_history.append({
                    "label": f"#{len(st.session_state.scenario_history) + 1} ({scen_name})",
                    "status": res.status,
                    "tariff_category": res.tariff_category,
                    "optimized_cost": round(res.objective_value, 4),
                    "baseline_cost": round(res.baseline_cost, 4) if res.baseline_cost is not None else None,
                    "savings_%": round(res.cost_reduction_pct, 2) if res.cost_reduction_pct is not None else None,
                    "import_cost_₹": round(res.grid_import_cost, 2),
                    "v2g_rev_assumed_₹": round(res.grid_export_revenue, 2),
                    "p2p_settlement_₹": round(res.p2p_settlement_amount, 2),
                    "grid_import_kWh": round(res.grid_import_kwh, 2),
                    "v2g_kWh": round(res.grid_export_kwh, 2),
                    "p2p_kWh": round(res.p2p_energy_supplied_kwh, 2),
                })

                if st.session_state.connected:
                    mode_str = "P2P" if res.p2p_active else ("V2G" if res.v2g_active else "NORMAL")
                    if is_hw:
                        ack_rec = send_cmd(
                            ArduinoProtocol.format_decision(mode_str, res.ev1_action, res.ev2_action),
                            wait_ack=True,
                        )
                    else:
                        ack_rec = st.session_state.sim_engine.apply_optimizer_dispatch(
                            mode_str,
                            res.ev1_action,
                            res.ev2_action,
                            res.ev1_requested_power_kw,
                            res.ev2_requested_power_kw,
                        )
                    st.session_state.last_dispatch_feedback = ack_rec
                else:
                    st.session_state.last_dispatch_feedback = None
            else:
                st.session_state.last_dispatch_feedback = None

    fb = st.session_state.last_dispatch_feedback
    if fb is not None:
        if fb.status == "ACCEPTED":
            st.success(f"Command acknowledged ({fb.reason}): {fb.raw_command.strip()}")
        elif fb.status == "REJECTED":
            st.error(f"Target REJECTED command ({fb.reason}): {fb.raw_command.strip()}")
        elif fb.status == "TIMED_OUT":
            st.warning(f"Command TIMED OUT waiting for ACK: {fb.raw_command.strip()}")
        elif fb.status == "CANCELLED":
            st.warning(f"Command CANCELLED ({fb.reason}): {fb.raw_command.strip()}")

    render_ai_optimizer(st.session_state.opt_result)

with col_scen:
    render_scenario_controls(
        st.session_state.scenario_engine,
        send_cmd_cb=send_cmd if st.session_state.connected else None,
        is_hardware_mode=(mode == "HARDWARE"),
    )

# Refresh current_state if simulation dispatch mutated it during this run
if st.session_state.connected and not st.session_state.hardware_mode:
    current_state = st.session_state.sim_engine.get_state_copy()

with top_status_placeholder:
    render_top_status(current_state, st.session_state.opt_result, control_mode, is_hardware_mode=(mode == "HARDWARE"))
    render_sensor_comm_status(current_state)

with ev_and_flow_placeholder:
    render_ev_cards(current_state)
    st.markdown("---")
    render_power_flow(current_state)
    st.markdown("---")
    sim_tariff_info = (
        st.session_state.sim_engine.get_current_tariff_info()
        if (st.session_state.connected and not st.session_state.hardware_mode)
        else None
    )
    render_tariff_overview(sys_cfg, selected_hour, sim_tariff_info=sim_tariff_info)

st.markdown("---")
if control_mode == "MANUAL DEMO":
    render_manual_controls(send_cmd)

with st.expander("Raw Packet (Debug)"):
    st.text(current_state.raw_packet if current_state.raw_packet else "No data")

if st.session_state.opt_result is not None:
    st.markdown("---")
    render_optimization_charts(st.session_state.opt_result, current_state, st.session_state.scenario_history)

if st.session_state.connected:
    active_import_tariff = (
        float(sys_cfg.premises_flat_tariff_inr_per_kwh or 0.0)
        if sys_cfg.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES
        else get_tod_import_tariff(selected_hour)
    )
    if not st.session_state.hardware_mode:
        active_import_tariff = st.session_state.sim_engine.get_current_tariff_info()["import_tariff_inr_per_kwh"]
    st.session_state.data_logger.log_state(
        current_state,
        st.session_state.opt_result,
        commanded_mode=control_mode,
        current_import_tariff_inr_per_kwh=active_import_tariff,
        tariff_category=sys_cfg.tariff_category,
    )
    st.markdown("---")
    render_live_charts(st.session_state.data_logger.get_history_df())
    time.sleep(STREAMLIT_REFRESH_INTERVAL)
    st.rerun()
