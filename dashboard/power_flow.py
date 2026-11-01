import streamlit as st
from hardware.data_models import HardwareState

def render_power_flow(state: HardwareState):
    st.subheader("POWER FLOW DIAGRAM")
    
    p2p_active = state.p2p_active
    v2g_active = state.v2g_active
    
    grid_txt = "🏢 GRID"
    ev1_txt = "🚗 EV1"
    ev2_txt = "🚗 EV2"
    
    # Determine direction
    flow_text = ""
    if v2g_active:
        flow_text = f"V2G EXPORT MODE<br>{ev1_txt} / {ev2_txt} ➔ {grid_txt}"
    elif p2p_active:
        source = ev1_txt if state.ev1.command == "SOURCE" else ev2_txt
        dest = ev2_txt if state.ev1.command == "SOURCE" else ev1_txt
        flow_text = f"P2P TRANSFER MODE<br>{source} ➔ {dest}"
    else:
        flow_text = f"GRID CHARGING MODE<br>{grid_txt} ➔ {ev1_txt} & {ev2_txt}"
        
    st.markdown(
        f"<div style='text-align: center; padding: 20px; margin-bottom: 20px; border-radius: 10px; "
        f"background-color: #2e3b4e; color: white; font-size: 24px; font-weight: bold;'>"
        f"{flow_text}</div>", 
        unsafe_allow_html=True
    )
    
    if p2p_active or v2g_active:
        st.caption("Note: Prototype displays OPTIMIZED control decision for P2P/V2G (physical transfer depends on bidirectional hardware).")
