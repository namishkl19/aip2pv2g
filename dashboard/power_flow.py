"""
Power-flow status visualization reflecting actual operating state, safety locks,
and honest distinction between measured power, simulation, and control intent.
"""

import streamlit as st
from hardware.data_models import HardwareState


def render_power_flow(state: HardwareState) -> None:
    st.subheader("POWER FLOW DIAGRAM")

    grid_txt = "GRID (PCC)"
    ev1_txt = "EV1"
    ev2_txt = "EV2"

    if state.is_simulation:
        source_label = "SIMULATED POWER FLOW"
    elif state.hardware_bidirectional_capable:
        source_label = "MEASURED HARDWARE POWER FLOW"
    else:
        source_label = "HARDWARE RELAY / CONTROL STATE (2-Relay Charge-Only Bench)"

    if state.emergency_active or state.ev1.command == "SAFE" or state.ev2.command == "SAFE":
        bg = "#7a1c1c"
        flow_text = (
            f"EMERGENCY STOP ACTIVE — ALL RELAYS OPEN<br>"
            f"Fault: {state.fault_code}"
        )
    elif state.v2g_active:
        bg = "#1f4e5f"
        exporters = []
        if state.ev1.command == "DISCHARGE":
            exporters.append(f"{ev1_txt} ({state.ev1.power:.1f} W)")
        if state.ev2.command == "DISCHARGE":
            exporters.append(f"{ev2_txt} ({state.ev2.power:.1f} W)")
        exp_str = " & ".join(exporters) if exporters else f"{ev1_txt} / {ev2_txt}"
        flow_text = f"V2G EXPORT INTENT<br>{exp_str} &rarr; {grid_txt}"
    elif state.p2p_active:
        bg = "#2b4c7e"
        if state.ev1.command == "SOURCE":
            flow_text = f"P2P TRANSFER MODE<br>{ev1_txt} ({state.ev1.power:.1f} W) &rarr; {ev2_txt} ({state.ev2.power:.1f} W)"
        elif state.ev2.command == "SOURCE":
            flow_text = f"P2P TRANSFER MODE<br>{ev2_txt} ({state.ev2.power:.1f} W) &rarr; {ev1_txt} ({state.ev1.power:.1f} W)"
        else:
            flow_text = f"P2P MODE STANDBY<br>{ev1_txt} &harr; {ev2_txt}"
    elif state.ev1.command == "CHARGE" or state.ev2.command == "CHARGE":
        bg = "#1e5631"
        active_ch = []
        if state.ev1.command == "CHARGE":
            active_ch.append(f"{ev1_txt} ({state.ev1.power:.1f} W)")
        if state.ev2.command == "CHARGE":
            active_ch.append(f"{ev2_txt} ({state.ev2.power:.1f} W)")
        flow_text = f"GRID CHARGING MODE<br>{grid_txt} &rarr; {' & '.join(active_ch)}"
    else:
        bg = "#374151"
        flow_text = f"STANDBY / IDLE<br>{ev1_txt}: {state.ev1.command} | {ev2_txt}: {state.ev2.command}"

    st.markdown(
        f"<div style='text-align: center; padding: 18px; margin-bottom: 10px; border-radius: 10px; "
        f"background-color: {bg}; color: white; font-size: 20px; font-weight: bold;'>"
        f"<div style='font-size: 12px; opacity: 0.85; margin-bottom: 6px;'>{source_label}</div>"
        f"{flow_text}</div>",
        unsafe_allow_html=True,
    )

    if not state.is_simulation and not state.hardware_bidirectional_capable:
        st.caption(
            "Hardware Notice: The 2-relay Arduino prototype supports physical ON/OFF charge switching only; "
            "bidirectional P2P/V2G commands require bidirectional converter hardware and are rejected by firmware."
        )
