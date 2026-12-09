"""
Streamlit dashboard UI components for connection controls, telemetry cards,
MILP results, validation status, sensor health, and scenario controls.
"""

from typing import Any, Dict, Optional
import pandas as pd
import streamlit as st

from config.config import (
    DEFAULT_BATTERY_CAPACITY_KWH,
    DEFAULT_GRID_EXPORT_MAX_KW,
    DEFAULT_GRID_IMPORT_MAX_KW,
    DEFAULT_MAX_CHARGE_KW,
    DEFAULT_MAX_DISCHARGE_KW,
    DEFAULT_P2P_MAX_POWER_KW,
    SOC_MAX,
    SOC_MIN_OPERATIONAL,
    SOC_TARGET,
    TARIFF,
    TARIFF_CATEGORIES,
    TARIFF_CATEGORY_EXISTING_PREMISES,
    TARIFF_CATEGORY_HT_V,
    TARIFF_CATEGORY_LT_VII,
    TARIFF_EXPORT,
    TARIFF_ORDER_DATE,
    TARIFF_ORDER_NUMBER,
    TARIFF_ORDER_SOURCE,
    TARIFF_VALIDITY_PERIOD,
    V2G_EXPORT_ASSUMPTION_NOTE,
    EVConfig,
    SystemConfig,
    calculate_monthly_fixed_or_demand_charge,
    get_tod_import_tariff,
    get_tod_schedule_table,
    get_tod_slot,
)
from dashboard.charts import render_tod_tariff_chart
from hardware.arduino_protocol import ArduinoProtocol
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import OptimizationResult


def render_sidebar(available_ports, connect_cb, disconnect_cb, mode_change_cb=None):
    st.sidebar.title("SYSTEM")

    mode = st.sidebar.radio("Operation Mode", ["SIMULATION", "HARDWARE"], key="op_mode_radio")
    if mode_change_cb is not None:
        mode_change_cb(mode)

    if mode == "HARDWARE":
        st.sidebar.subheader("Hardware Connection")
        if available_ports:
            selected_port = st.sidebar.selectbox("Serial Port", available_ports)
        else:
            selected_port = st.sidebar.text_input("Serial Port (manual)", value="")
            st.sidebar.caption("No serial ports detected (or pyserial unavailable).")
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
    control_mode = st.sidebar.radio("Control", ["AUTO / MILP OPTIMIZATION", "LOCAL FALLBACK", "MANUAL DEMO"])

    st.sidebar.markdown("---")
    st.sidebar.subheader("TARIFF & TIME CONFIGURATION")
    cat_options = [
        TARIFF_CATEGORY_LT_VII,
        TARIFF_CATEGORY_HT_V,
        TARIFF_CATEGORY_EXISTING_PREMISES,
    ]
    tariff_category = st.sidebar.selectbox(
        "Tariff Category",
        cat_options,
        format_func=lambda c: TARIFF_CATEGORIES[c]["name"],
        index=0,
    )
    premises_tariff: Optional[float] = None
    if tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES:
        premises_tariff = st.sidebar.number_input(
            "Premises Import Tariff (₹/kWh)",
            min_value=0.0,
            max_value=50.0,
            value=8.50,
            step=0.25,
            help="Per TNERC T.O. No. 7 of 2026 Sec. 3.1.7.3 & 3.2.18.3, existing premises use their own applicable tariff.",
        )

    start_hour = st.sidebar.slider("Simulation Start Hour (0–23)", 0, 23, 0, step=1)
    inspect_hour = st.sidebar.slider(
        "Inspect Tariff at Hour (0.0–23.75)",
        min_value=0.0,
        max_value=23.75,
        value=float(start_hour),
        step=0.25,
    )
    grid_cond = st.sidebar.selectbox(
        "Hardware Grid Signal (Serial Sync)",
        ["OFFPEAK", "NORMAL", "PEAK"],
        index=1,
        help="Used for Arduino GRID command sync; MILP uses the TNERC ToD schedule by timestamp.",
    )

    with st.sidebar.expander("MILP Fleet & Pricing Assumptions"):
        ev1_cap = st.number_input("EV1 Capacity (kWh)", min_value=5.0, max_value=200.0, value=DEFAULT_BATTERY_CAPACITY_KWH, step=5.0)
        ev1_target = st.slider("EV1 Target SOC (%)", SOC_MIN_OPERATIONAL, SOC_MAX, SOC_TARGET, step=1.0)
        ev1_dep = st.slider("EV1 Departure Hour", 1.0, 24.0, 8.0, step=1.0)
        ev2_cap = st.number_input("EV2 Capacity (kWh)", min_value=5.0, max_value=200.0, value=DEFAULT_BATTERY_CAPACITY_KWH, step=5.0)
        ev2_target = st.slider("EV2 Target SOC (%)", SOC_MIN_OPERATIONAL, SOC_MAX, SOC_TARGET, step=1.0)
        ev2_dep = st.slider("EV2 Departure Hour", 1.0, 24.0, 8.0, step=1.0)
        grid_imp_max = st.number_input("Grid Import Limit (kW)", min_value=1.0, max_value=100.0, value=DEFAULT_GRID_IMPORT_MAX_KW, step=1.0)
        grid_exp_max = st.number_input("Grid Export Limit (kW)", min_value=0.0, max_value=100.0, value=DEFAULT_GRID_EXPORT_MAX_KW, step=1.0)
        p2p_max = st.number_input("P2P Power Limit (kW)", min_value=0.0, max_value=50.0, value=DEFAULT_P2P_MAX_POWER_KW, step=1.0)
        use_custom_p2p_price = st.checkbox("Configure Internal P2P Settlement Price (Assumption)", value=False)
        p2p_price: Optional[float] = None
        if use_custom_p2p_price:
            p2p_price = float(
                st.number_input("P2P Settlement Price (₹/kWh, Assumption)", min_value=0.0, max_value=50.0, value=5.0, step=0.25)
            )

        sys_cfg = SystemConfig(
            start_hour=int(start_hour),
            grid_import_max_kw=float(grid_imp_max),
            grid_export_max_kw=float(grid_exp_max),
            p2p_max_power_kw=float(p2p_max),
            tariff_category=tariff_category,
            premises_flat_tariff_inr_per_kwh=float(premises_tariff) if premises_tariff is not None else None,
            p2p_internal_price_per_kwh=p2p_price,
            evs=[
                EVConfig(
                    ev_id="EV1",
                    battery_capacity_kwh=float(ev1_cap),
                    target_soc_pct=float(ev1_target),
                    max_charge_kw=DEFAULT_MAX_CHARGE_KW,
                    max_discharge_kw=DEFAULT_MAX_DISCHARGE_KW,
                    arrival_hour=0.0,
                    departure_hour=float(ev1_dep),
                ),
                EVConfig(
                    ev_id="EV2",
                    battery_capacity_kwh=float(ev2_cap),
                    target_soc_pct=float(ev2_target),
                    max_charge_kw=DEFAULT_MAX_CHARGE_KW,
                    max_discharge_kw=DEFAULT_MAX_DISCHARGE_KW,
                    arrival_hour=0.0,
                    departure_hour=float(ev2_dep),
                ),
            ],
        )

    return mode, control_mode, grid_cond, sys_cfg, float(inspect_hour)


def render_top_status(
    state: HardwareState,
    opt_result: Optional[OptimizationResult],
    control_mode: str,
    is_hardware_mode: bool,
) -> None:
    st.markdown("### P2P + V2G EV ENERGY MANAGEMENT SYSTEM (MILP)")

    if not state.connected:
        conn_label = "HARDWARE DISCONNECTED" if is_hardware_mode else "SIMULATION STOPPED"
    elif state.is_simulation:
        conn_label = "SIMULATION RUNNING"
    elif state.telemetry_stale:
        conn_label = "HARDWARE STALE"
    else:
        conn_label = "HARDWARE CONNECTED"

    if opt_result is None:
        opt_label = "READY"
    elif opt_result.is_feasible_and_valid:
        opt_label = f"{opt_result.status} (VALID)"
    else:
        opt_label = opt_result.status

    ack_label = state.last_ack_status if state.connected else "DISCONNECTED"

    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("System Connection", conn_label)
    col2.metric("MILP Optimizer", opt_label)
    col3.metric("Command ACK", ack_label)
    col4.metric("Grid Condition", state.grid_condition)
    col5.metric("Control Mode", control_mode)

    if state.emergency_active:
        st.error(f"EMERGENCY STOP ACTIVE — Fault: {state.fault_code}. All power outputs disabled.")
    elif state.comm_watchdog_fault:
        st.error("COMMUNICATION WATCHDOG FAULT — Hardware entered safe standby.")
    elif state.connected and not state.is_simulation and state.telemetry_stale:
        st.warning("Hardware telemetry is stale (no recent STATE packet received).")
    elif state.connection_error:
        st.warning(f"Connection notice: {state.connection_error}")

    st.markdown("---")


def render_sensor_comm_status(state: HardwareState) -> None:
    """Display sensor health, SOC source honesty, and communication status."""
    with st.expander("Sensor, Communication & Safety Status", expanded=False):
        c1, c2, c3, c4 = st.columns(4)
        c1.write(f"**EV1 SOC Source:** {state.ev1.soc_source}")
        c1.write(f"**EV1 Sensor Healthy:** {state.ev1.sensor_healthy}")
        c2.write(f"**EV2 SOC Source:** {state.ev2.soc_source}")
        c2.write(f"**EV2 Sensor Healthy:** {state.ev2.sensor_healthy}")
        c3.write(f"**Emergency Active:** {state.emergency_active}")
        c3.write(f"**Fault Code:** {state.fault_code}")
        c4.write(f"**Last ACK:** {state.last_ack_status}")
        c4.write(f"**Bidirectional HW:** {state.hardware_bidirectional_capable}")


def render_ev_cards(state: HardwareState) -> None:
    col1, col2 = st.columns(2)
    source_tag = "Simulated" if state.is_simulation else "Measured/Emulated"

    with col1:
        st.subheader(f"EV1 Status ({source_tag})")
        st.write(f"**SOC ({state.ev1.soc_source}):** {state.ev1.soc:.1f} %")
        st.write(f"**Voltage:** {state.ev1.voltage:.2f} V")
        st.write(f"**Current:** {state.ev1.current:.3f} A")
        st.write(f"**Power:** {state.ev1.power:.2f} W ({state.ev1.power / 1000.0:+.3f} kW)")
        st.write(f"**Cumulative Energy:** {state.ev1.energy:.3f} Wh")
        st.write(f"**Command:** {state.ev1.command} | **Event:** {state.ev1.event}")

    with col2:
        st.subheader(f"EV2 Status ({source_tag})")
        st.write(f"**SOC ({state.ev2.soc_source}):** {state.ev2.soc:.1f} %")
        st.write(f"**Voltage:** {state.ev2.voltage:.2f} V")
        st.write(f"**Current:** {state.ev2.current:.3f} A")
        st.write(f"**Power:** {state.ev2.power:.2f} W ({state.ev2.power / 1000.0:+.3f} kW)")
        st.write(f"**Cumulative Energy:** {state.ev2.energy:.3f} Wh")
        st.write(f"**Command:** {state.ev2.command} | **Event:** {state.ev2.event}")


def render_manual_controls(send_cmd_cb) -> None:
    st.subheader("LIVE DEMONSTRATION CONTROLS (MANUAL)")
    st.warning("MANUAL DEMONSTRATION — NOT OPTIMIZED")

    col1, col2, col3, col4 = st.columns(4)
    with col1:
        if st.button("CONNECT EV1"):
            send_cmd_cb(ArduinoProtocol.format_connect("EV1"))
        if st.button("DISCONNECT EV1"):
            send_cmd_cb(ArduinoProtocol.format_disconnect("EV1"))
    with col2:
        if st.button("CONNECT EV2"):
            send_cmd_cb(ArduinoProtocol.format_connect("EV2"))
        if st.button("DISCONNECT EV2"):
            send_cmd_cb(ArduinoProtocol.format_disconnect("EV2"))
    with col3:
        if st.button("MODE NORMAL"):
            send_cmd_cb(ArduinoProtocol.format_mode("NORMAL"))
        if st.button("MODE P2P"):
            send_cmd_cb(ArduinoProtocol.format_mode("P2P"))
        if st.button("MODE V2G"):
            send_cmd_cb(ArduinoProtocol.format_mode("V2G"))
    with col4:
        if st.button("RESET"):
            send_cmd_cb(ArduinoProtocol.format_reset())
        if st.button("SAFE / EMERGENCY"):
            send_cmd_cb(ArduinoProtocol.format_safe())


def render_scenario_controls(scenario_engine, send_cmd_cb=None, is_hardware_mode: bool = False) -> None:
    st.subheader("ADAPTIVE SCENARIO ENGINE")

    options = ["NORMAL", "LATE ARRIVAL", "EARLY DEPARTURE", "SOC MISMATCH"]
    scenario_type = st.selectbox("Select Scenario", options)
    ev_sel = st.selectbox("Target EV", ["EV1", "EV2"])

    if scenario_type == "LATE ARRIVAL":
        delay = st.slider("Delay (hours)", 0.5, 12.0, 2.0, step=0.5)
        if st.button("Apply Late Arrival"):
            scenario_engine.set_late_arrival(ev_sel, delay)
            if send_cmd_cb:
                send_cmd_cb(ArduinoProtocol.format_event(ev_sel, "LATE"))
            st.success(f"Scenario set: LATE ARRIVAL for {ev_sel} (+{delay}h)")

    elif scenario_type == "EARLY DEPARTURE":
        early = st.slider("Early by (hours)", 0.5, 12.0, 2.0, step=0.5)
        if st.button("Apply Early Departure"):
            scenario_engine.set_early_departure(ev_sel, early)
            if send_cmd_cb:
                send_cmd_cb(ArduinoProtocol.format_event(ev_sel, "EARLY"))
            st.success(f"Scenario set: EARLY DEPARTURE for {ev_sel} (-{early}h)")

    elif scenario_type == "SOC MISMATCH":
        if is_hardware_mode:
            st.warning("SOC MISMATCH is a simulation-only scenario and is blocked in Hardware Mode so real sensor telemetry is never overridden.")
        else:
            new_soc = st.slider("Simulated Actual SOC (%)", 0.0, 100.0, 50.0, step=1.0)
            if st.button("Apply SOC Mismatch (Sim Only)"):
                scenario_engine.set_soc_mismatch(ev_sel, new_soc)
                st.success(f"Scenario set: SOC MISMATCH for {ev_sel} ({new_soc:.1f}%).")

    else:
        if st.button("Set NORMAL"):
            scenario_engine.set_normal()
            if send_cmd_cb:
                send_cmd_cb(ArduinoProtocol.format_event("EV1", "NORMAL"))
                send_cmd_cb(ArduinoProtocol.format_event("EV2", "NORMAL"))
            st.success("Scenario set to NORMAL")


def render_tariff_overview(
    sys_cfg: SystemConfig,
    selected_hour: float,
    sim_tariff_info: Optional[Dict[str, Any]] = None,
) -> None:
    """Display official TNERC FY 2026-27 tariff metadata, schedule table, step chart, and current rate."""
    st.subheader("ELECTRICITY TARIFF CONFIGURATION (TNPDCL / TNERC)")
    cat_meta = TARIFF_CATEGORIES[sys_cfg.tariff_category]
    monthly_info = calculate_monthly_fixed_or_demand_charge(
        sys_cfg.tariff_category,
        sys_cfg.grid_import_max_kw,
    )

    if sys_cfg.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES:
        sel_rate = float(sys_cfg.premises_flat_tariff_inr_per_kwh or 0.0)
        sel_period = "Premises-Specific Tariff"
        sel_cond = "NORMAL"
    else:
        slot = get_tod_slot(selected_hour)
        sel_rate = float(slot["rate_inr_per_kwh"])
        sel_period = slot["period_name"]
        sel_cond = slot["grid_condition"]

    assumed_export_rate = float(TARIFF_EXPORT.get(sel_cond, TARIFF["V2G_REVENUE"]))

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Tariff Order", TARIFF_ORDER_NUMBER)
    m2.metric("Validity Period", TARIFF_VALIDITY_PERIOD)
    m3.metric(
        f"Import Tariff @ {int(selected_hour):02d}:{int(round((selected_hour % 1) * 60)):02d}",
        f"₹{sel_rate:.2f}/kWh",
        delta=sel_period,
        delta_color="off",
    )
    m4.metric(
        "V2G Export Rate (Assumption)",
        f"₹{assumed_export_rate:.2f}/kWh",
        delta="Not TNPDCL official tariff",
        delta_color="off",
    )

    st.caption(
        f"**Source:** {TARIFF_ORDER_SOURCE} (dated {TARIFF_ORDER_DATE}) | "
        f"**Category:** {cat_meta['name']} ({cat_meta['section']}) | "
        f"**Facility Type:** {cat_meta['facility_type']} | "
        f"**Separate Monthly {monthly_info['charge_type']} (Excluded from Hourly MILP):** "
        f"₹{monthly_info['monthly_charge_inr']:.2f}/month "
        f"(₹{monthly_info['rate_inr_per_unit_month']:.2f}/{monthly_info['unit_label']}/month, {monthly_info['slab_label']})"
    )

    if sim_tariff_info is not None:
        st.caption(
            f"**Live Simulation Clock:** {sim_tariff_info['sim_hour']:.2f} h | "
            f"Active Import Rate: **₹{sim_tariff_info['import_tariff_inr_per_kwh']:.2f}/kWh** ({sim_tariff_info['period_name']}) | "
            f"Cumulative Grid Import Cost: **₹{sim_tariff_info['cumulative_grid_import_cost_inr']:.2f}** | "
            f"Cumulative V2G Export Revenue (Assumption): **₹{sim_tariff_info['cumulative_grid_export_revenue_inr']:.2f}**"
        )

    c_tbl, c_fig = st.columns([1, 1.4])
    with c_tbl:
        if sys_cfg.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES:
            st.info(
                f"Existing Premises mode active (Sections 3.1.7.3 & 3.2.18.3): using custom premises "
                f"import rate **₹{sel_rate:.2f}/kWh** instead of dedicated EV station ToD rates."
            )
        else:
            st.markdown("**Official Dedicated EV Station ToD Energy Charges (₹/kWh)**")
            tod_df = pd.DataFrame(get_tod_schedule_table()).rename(
                columns={
                    "time_interval": "Time Interval",
                    "rate_inr_per_kwh": "Energy Charge (₹/kWh)",
                    "period_name": "Period",
                    "grid_condition": "Tier",
                }
            )
            st.dataframe(tod_df, use_container_width=True, hide_index=True)
        st.caption(f"*{V2G_EXPORT_ASSUMPTION_NOTE}*")

    with c_fig:
        render_tod_tariff_chart(
            selected_hour=selected_hour,
            tariff_category=sys_cfg.tariff_category,
            premises_flat_tariff=sys_cfg.premises_flat_tariff_inr_per_kwh,
        )


def render_ai_optimizer(opt_result: Optional[OptimizationResult]) -> None:
    st.subheader("MILP OPTIMIZATION ENGINE")

    if opt_result is None:
        st.markdown("**Status:** READY")
        st.info("Click 'RUN MILP OPTIMIZER' to solve the time-indexed schedule.")
        return

    if opt_result.is_feasible_and_valid:
        st.markdown(f"**Status:** :green[{opt_result.status} — INDEPENDENT VALIDATION PASSED]")
    elif opt_result.status == "INFEASIBLE":
        st.markdown(f"**Status:** :red[{opt_result.status}]")
        st.error(opt_result.explanation)
        return
    else:
        st.markdown(f"**Status:** :red[{opt_result.status}]")
        st.error(opt_result.explanation)
        if opt_result.validation_report and not opt_result.validation_report.passed:
            for err in opt_result.validation_report.errors:
                st.error(f"Constraint violation: {err}")
        return

    st.write("### t=0 DISPATCH & HORIZON ECONOMICS")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("EV1 t=0 Command", f"{opt_result.ev1_action} ({opt_result.ev1_requested_power_kw:+.2f} kW)")
    c2.metric("EV2 t=0 Command", f"{opt_result.ev2_action} ({opt_result.ev2_requested_power_kw:+.2f} kW)")
    c3.metric("P2P Active (t=0)", "YES" if opt_result.p2p_active else "NO")
    c4.metric("V2G Active (t=0)", "YES" if opt_result.v2g_active else "NO")

    e1, e2, e3, e4 = st.columns(4)
    e1.metric("Total Economic Cost (MILP)", f"₹{opt_result.objective_value:.2f}")
    e2.metric("Baseline Uncontrolled Cost", f"₹{opt_result.baseline_cost:.2f}" if opt_result.baseline_cost is not None else "N/A")
    e3.metric(
        "Cost Savings vs Baseline",
        f"₹{opt_result.cost_reduction_abs:.2f} ({opt_result.cost_reduction_pct:.1f}%)"
        if opt_result.cost_reduction_abs is not None else "N/A",
    )
    e4.metric("Energy Residual", f"{opt_result.energy_balance_residual_kwh:.2e} kWh")

    b1, b2, b3, b4 = st.columns(4)
    b1.metric("Grid Import Energy Cost", f"₹{opt_result.grid_import_cost:.2f}")
    b2.metric("V2G Export Revenue (Assumption)", f"₹{opt_result.grid_export_revenue:.2f}")
    p2p_sub = (
        f"@ ₹{opt_result.p2p_internal_price_per_kwh:.2f}/kWh"
        if opt_result.p2p_internal_price_per_kwh is not None
        else "Unpriced (separate from TNPDCL)"
    )
    b3.metric("P2P Settlement (Zero-Sum)", f"₹{opt_result.p2p_settlement_amount:.2f}", delta=p2p_sub, delta_color="off")
    b4.metric("Degradation Cost (Assumption)", f"₹{opt_result.degradation_cost:.2f}")

    h1, h2, h3, h4 = st.columns(4)
    h1.metric("Grid Import", f"{opt_result.grid_import_kwh:.2f} kWh (Peak {opt_result.grid_peak_import_kw:.2f} kW)")
    h2.metric("Grid Export (V2G)", f"{opt_result.grid_export_kwh:.2f} kWh")
    h3.metric("P2P Transferred", f"{opt_result.p2p_energy_supplied_kwh:.2f} kWh (Rx {opt_result.p2p_energy_received_kwh:.2f} kWh)")
    h4.metric("Monthly Fixed/Demand (Separate)", f"₹{opt_result.monthly_fixed_or_demand_charge_inr:.2f}/mo")

    st.caption(
        f"**Tariff Applied:** {opt_result.tariff_source} ({opt_result.tariff_validity}) | "
        f"{opt_result.monthly_charge_description} *(excluded from hourly MILP objective)*."
    )
    st.info(f"**MILP EXPLANATION & VALIDATION:**\n\n{opt_result.explanation}\n\n{opt_result.validation_report.summary()}")
