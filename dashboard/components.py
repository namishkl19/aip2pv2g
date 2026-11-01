import streamlit as st
from hardware.data_models import HardwareState

def render_sidebar(available_ports, connect_cb, disconnect_cb):
    st.sidebar.title("SYSTEM")
    
    # Connection Mode
    mode = st.sidebar.radio("Operation Mode", ["HARDWARE", "SIMULATION"])
    
    if mode == "HARDWARE":
        st.sidebar.subheader("Hardware Connection")
        selected_port = st.sidebar.selectbox("Serial Port", available_ports)
        col1, col2 = st.sidebar.columns(2)
        if col1.button("CONNECT"):
            connect_cb(selected_port, False)
        if col2.button("DISCONNECT"):
            disconnect_cb()
    else:
        st.sidebar.subheader("Simulation Mode")
        col1, col2 = st.sidebar.columns(2)
        if col1.button("START SIM"):
            connect_cb(None, True)
        if col2.button("STOP SIM"):
            disconnect_cb()
            
    st.sidebar.markdown("---")
    st.sidebar.subheader("CONTROL SOURCE")
    control_mode = st.sidebar.radio("Control", ["AUTO / AI OPTIMIZATION", "LOCAL FALLBACK", "MANUAL DEMO"])
    
    st.sidebar.markdown("---")
    st.sidebar.subheader("GRID CONDITION")
    grid_cond = st.sidebar.selectbox("Grid", ["OFFPEAK", "NORMAL", "PEAK"])
    
    return mode, control_mode, grid_cond

def render_top_status(state: HardwareState, optimizer_status: str, control_mode: str):
    st.markdown("### AI P2P + V2G ENERGY MANAGEMENT SYSTEM")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Hardware", "CONNECTED" if state.connected else "DISCONNECTED")
    col2.metric("Optimizer", optimizer_status)
    col3.metric("Grid Condition", state.grid_condition)
    col4.metric("Control Mode", control_mode)
    
    st.markdown("---")
    
def render_ev_cards(state: HardwareState):
    col1, col2 = st.columns(2)
    
    with col1:
        st.subheader("EV1 Status")
        st.write(f"**SOC:** {state.ev1.soc:.1f} %")
        st.write(f"**Voltage:** {state.ev1.voltage:.2f} V")
        st.write(f"**Current:** {state.ev1.current:.3f} A")
        st.write(f"**Power:** {state.ev1.power:.2f} W")
        st.write(f"**Command:** {state.ev1.command}")
        st.write(f"**Event State:** {state.ev1.event}")
        
    with col2:
        st.subheader("EV2 Status")
        st.write(f"**SOC:** {state.ev2.soc:.1f} %")
        st.write(f"**Voltage:** {state.ev2.voltage:.2f} V")
        st.write(f"**Current:** {state.ev2.current:.3f} A")
        st.write(f"**Power:** {state.ev2.power:.2f} W")
        st.write(f"**Command:** {state.ev2.command}")
        st.write(f"**Event State:** {state.ev2.event}")

def render_manual_controls(send_cmd_cb):
    st.subheader("LIVE HARDWARE DEMONSTRATION (MANUAL)")
    st.warning("MANUAL DEMONSTRATION — NOT OPTIMIZED")
    
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        if st.button("CONNECT EV1"): send_cmd_cb("CONNECT,EV1\n")
        if st.button("DISCONNECT EV1"): send_cmd_cb("DISCONNECT,EV1\n")
    with col2:
        if st.button("CONNECT EV2"): send_cmd_cb("CONNECT,EV2\n")
        if st.button("DISCONNECT EV2"): send_cmd_cb("DISCONNECT,EV2\n")
    with col3:
        if st.button("MODE NORMAL"): send_cmd_cb("MODE,NORMAL\n")
        if st.button("MODE P2P"): send_cmd_cb("MODE,P2P\n")
        if st.button("MODE V2G"): send_cmd_cb("MODE,V2G\n")
    with col4:
        if st.button("RESET"): send_cmd_cb("RESET\n")
        if st.button("SAFE / EMERGENCY"): send_cmd_cb("SAFE\n")

def render_scenario_controls(scenario_engine, send_cmd_cb=None):
    st.subheader("ADAPTIVE SCENARIO ENGINE")
    
    scenario_type = st.selectbox("Select Scenario", ["NORMAL", "LATE ARRIVAL", "EARLY DEPARTURE", "SOC MISMATCH"])
    
    ev_sel = st.selectbox("Target EV", ["EV1", "EV2"])
    
    if scenario_type == "LATE ARRIVAL":
        delay = st.slider("Delay (hours)", 1.0, 12.0, 2.0)
        if st.button("Trigger Late Arrival"):
            scenario_engine.set_late_arrival(ev_sel, delay)
            if send_cmd_cb: send_cmd_cb(f"EVENT,{ev_sel},LATE\n")
            st.success(f"Triggered LATE ARRIVAL for {ev_sel} (+{delay}h)")
            
    elif scenario_type == "EARLY DEPARTURE":
        early = st.slider("Early by (hours)", 1.0, 12.0, 2.0)
        if st.button("Trigger Early Departure"):
            scenario_engine.set_early_departure(ev_sel, early)
            if send_cmd_cb: send_cmd_cb(f"EVENT,{ev_sel},EARLY\n")
            st.success(f"Triggered EARLY DEPARTURE for {ev_sel} (-{early}h)")
            
    elif scenario_type == "SOC MISMATCH":
        new_soc = st.slider("Actual SOC (%)", 0.0, 100.0, 50.0)
        if st.button("Trigger SOC Mismatch"):
            scenario_engine.set_soc_mismatch(ev_sel, new_soc)
            st.success(f"Triggered SOC MISMATCH for {ev_sel} (Now {new_soc}%)")
            
    else:
        if st.button("Set NORMAL"):
            scenario_engine.set_normal()
            if send_cmd_cb:
                send_cmd_cb("EVENT,EV1,NORMAL\n")
                send_cmd_cb("EVENT,EV2,NORMAL\n")
            st.success("Set scenario to NORMAL")

def render_ai_optimizer(opt_result):
    st.subheader("AI / OPTIMIZATION ENGINE")
    
    if opt_result:
        status_color = "green" if opt_result.status == "OPTIMAL" else "red"
        st.markdown(f"**Status:** :{status_color}[{opt_result.status}]")
        
        st.write("### OPTIMAL SCHEDULE")
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("EV1 Action", opt_result.ev1_action)
        col2.metric("EV2 Action", opt_result.ev2_action)
        col3.metric("P2P Active", "YES" if opt_result.p2p_active else "NO")
        col4.metric("V2G Active", "YES" if opt_result.v2g_active else "NO")
        
        st.info(f"**WHY DID THE EMS MAKE THIS DECISION?**\n\n{opt_result.explanation}")
    else:
        st.markdown("**Status:** READY")
        st.info("Waiting to run optimization...")

