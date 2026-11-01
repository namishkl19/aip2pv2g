import streamlit as st
import time
from hardware.serial_manager import SerialManager
from simulation.simulation_engine import SimulationEngine
from dashboard.components import (
    render_sidebar, render_top_status, render_ev_cards,
    render_manual_controls, render_scenario_controls, render_ai_optimizer
)
from dashboard.charts import render_live_charts
from dashboard.power_flow import render_power_flow
from hardware.data_models import HardwareState
from hardware.arduino_protocol import ArduinoProtocol
from optimizer.scenario_engine import ScenarioEngine
from optimizer.scheduler import Scheduler

st.set_page_config(page_title="P2P/V2G EMS", layout="wide")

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
if "data_logger" not in st.session_state:
    from data_logging.data_logger import DataLogger
    st.session_state.data_logger = DataLogger()
if "hardware_mode" not in st.session_state:
    st.session_state.hardware_mode = False # True if Hardware, False if Sim
if "connected" not in st.session_state:
    st.session_state.connected = False
if "prev_control_mode" not in st.session_state:
    st.session_state.prev_control_mode = "LOCAL FALLBACK"

def connect_to_system(port, is_sim):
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
                st.error("Failed to connect to Serial Port")

def disconnect_from_system():
    if st.session_state.hardware_mode:
        st.session_state.serial_manager.disconnect()
    else:
        st.session_state.sim_engine.stop()
    st.session_state.connected = False

def send_cmd(cmd):
    if not st.session_state.connected:
        return
    if st.session_state.hardware_mode:
        st.session_state.serial_manager.send_command(cmd)
    else:
        st.session_state.sim_engine.send_command(cmd)

# Retrieve Data
available_ports = SerialManager.get_available_ports()

# UI RENDER
mode, control_mode, grid_cond = render_sidebar(available_ports, connect_to_system, disconnect_from_system)

# Handle mode change releasing AI lock
if st.session_state.connected and st.session_state.prev_control_mode != control_mode:
    if st.session_state.prev_control_mode == "AUTO / AI OPTIMIZATION":
        send_cmd(ArduinoProtocol.format_reset())
    st.session_state.prev_control_mode = control_mode

# Get current state
if st.session_state.connected:
    if st.session_state.hardware_mode:
        current_state = st.session_state.serial_manager.get_state_copy()
    else:
        current_state = st.session_state.sim_engine.get_state_copy()
else:
    current_state = HardwareState.default()

# Update grid condition if changed
if st.session_state.connected and current_state.grid_condition != grid_cond:
    send_cmd(ArduinoProtocol.format_grid(grid_cond))

render_top_status(current_state, st.session_state.opt_result.status if st.session_state.opt_result else "READY", control_mode)
render_ev_cards(current_state)
st.markdown("---")
render_power_flow(current_state)
st.markdown("---")
col_opt, col_scen = st.columns([1, 1])

with col_opt:
    if control_mode == "AUTO / AI OPTIMIZATION":
        if st.button("RUN AI OPTIMIZER", type="primary"):
            # Sync hardware events to scenario engine
            scen_eng = st.session_state.scenario_engine
            if st.session_state.hardware_mode and current_state.connected:
                # If hardware event is LATE or EARLY, override scenario UI
                if current_state.ev1.event == "LATE": scen_eng.set_late_arrival("EV1", 2.0)
                elif current_state.ev1.event == "EARLY": scen_eng.set_early_departure("EV1", 2.0)
                elif current_state.ev2.event == "LATE": scen_eng.set_late_arrival("EV2", 2.0)
                elif current_state.ev2.event == "EARLY": scen_eng.set_early_departure("EV2", 2.0)

            st.session_state.opt_result = st.session_state.scheduler.run_optimization(
                current_state, 
                scen_eng.get_current_scenario()
            )
            # Send decision to arduino
            res = st.session_state.opt_result
            mode_str = "NORMAL"
            if res.p2p_active: mode_str = "P2P"
            elif res.v2g_active: mode_str = "V2G"
            send_cmd(ArduinoProtocol.format_decision(mode_str, res.ev1_action, res.ev2_action))
            st.success("Optimization complete. Commands sent to hardware.")
            
    render_ai_optimizer(st.session_state.opt_result)

with col_scen:
    render_scenario_controls(st.session_state.scenario_engine, send_cmd)

st.markdown("---")
if control_mode == "MANUAL DEMO":
    render_manual_controls(send_cmd)

with st.expander("Raw Packet (Debug)"):
    st.text(current_state.raw_packet if current_state.raw_packet else "No data")

# Auto refresh to poll background threads
if st.session_state.connected:
    # Log state periodically
    st.session_state.data_logger.log_state(current_state, st.session_state.opt_result)
    
    st.markdown("---")
    render_live_charts(st.session_state.data_logger.get_history_df())
    
    time.sleep(1)
    st.rerun()

