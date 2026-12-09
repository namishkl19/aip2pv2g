"""
Plotly visualizations for live telemetry, MILP optimization trajectories,
baseline cost comparison, scenario comparisons, and hardware vs optimizer checks.
"""

from typing import Dict, List, Optional
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config.config import (
    DEFAULT_TARIFF_CATEGORY,
    TARIFF_CATEGORY_EXISTING_PREMISES,
    TARIFF_ORDER_NUMBER,
    TARIFF_VALIDITY_PERIOD,
    get_tod_import_tariff,
)
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import OptimizationResult


def render_live_charts(history_df: pd.DataFrame) -> None:
    """Render live telemetry charts (SOC, Power, Current, Energy) from DataLogger."""
    st.subheader("LIVE TELEMETRY CHARTS")

    if history_df.empty or len(history_df) < 2:
        st.info("Waiting for at least 2 logged samples to generate live telemetry charts...")
        return

    df = history_df.copy()
    df["time_rel_s"] = df["timestamp"] - df["timestamp"].iloc[0]

    col1, col2 = st.columns(2)

    with col1:
        fig_soc = go.Figure()
        fig_soc.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev1_soc"], name="EV1 SOC (%)", line=dict(color="#1f77b4")))
        fig_soc.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev2_soc"], name="EV2 SOC (%)", line=dict(color="#2ca02c")))
        fig_soc.update_layout(
            title="Live SOC vs Time (%)",
            xaxis_title="Elapsed Time (s)",
            yaxis_title="SOC (%)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=290,
        )
        st.plotly_chart(fig_soc, use_container_width=True)

        fig_power = go.Figure()
        fig_power.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev1_power_w"], name="EV1 Power (W)", line=dict(color="#1f77b4")))
        fig_power.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev2_power_w"], name="EV2 Power (W)", line=dict(color="#2ca02c")))
        fig_power.update_layout(
            title="Live Terminal Power vs Time (W)",
            xaxis_title="Elapsed Time (s)",
            yaxis_title="Power (W)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=290,
        )
        st.plotly_chart(fig_power, use_container_width=True)

    with col2:
        fig_current = go.Figure()
        fig_current.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev1_current"], name="EV1 Current (A)", line=dict(color="#1f77b4")))
        fig_current.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev2_current"], name="EV2 Current (A)", line=dict(color="#2ca02c")))
        fig_current.update_layout(
            title="Live Current vs Time (A)",
            xaxis_title="Elapsed Time (s)",
            yaxis_title="Current (A)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=290,
        )
        st.plotly_chart(fig_current, use_container_width=True)

        fig_energy = go.Figure()
        fig_energy.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev1_energy_wh"], name="EV1 Cumulative Energy (Wh)", line=dict(color="#1f77b4")))
        fig_energy.add_trace(go.Scatter(x=df["time_rel_s"], y=df["ev2_energy_wh"], name="EV2 Cumulative Energy (Wh)", line=dict(color="#2ca02c")))
        fig_energy.update_layout(
            title="Cumulative Measured/Simulated Energy vs Time (Wh)",
            xaxis_title="Elapsed Time (s)",
            yaxis_title="Energy (Wh)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=290,
        )
        st.plotly_chart(fig_energy, use_container_width=True)


def render_optimization_charts(
    opt_result: Optional[OptimizationResult],
    state: HardwareState,
    scenario_history: Optional[List[Dict]] = None,
) -> None:
    """Render MILP horizon schedules, baseline cost, P2P, and hardware vs optimizer."""
    if opt_result is None:
        return

    st.subheader("MILP OPTIMIZATION TRAJECTORIES & ECONOMIC ANALYSIS")
    if not opt_result.is_feasible_and_valid:
        st.warning("Detailed schedule charts are unavailable because optimization did not produce a validated feasible solution.")
        return

    t_steps = opt_result.timestamps_hours[:-1]
    t_nodes = opt_result.timestamps_hours

    col1, col2 = st.columns(2)

    with col1:
        # 1. Planned SOC vs Time (%)
        fig_soc = go.Figure()
        fig_soc.add_trace(go.Scatter(x=t_nodes, y=opt_result.ev1_schedule["soc_pct"], name="EV1 Planned SOC (%)", mode="lines+markers"))
        fig_soc.add_trace(go.Scatter(x=t_nodes, y=opt_result.ev2_schedule["soc_pct"], name="EV2 Planned SOC (%)", mode="lines+markers"))
        fig_soc.update_layout(
            title="Planned SOC Trajectory vs Time (%)",
            xaxis_title="Horizon Time (h)",
            yaxis_title="SOC (%)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_soc, use_container_width=True)

        # 3. Grid Import / Export vs Time (kW)
        fig_grid = go.Figure()
        fig_grid.add_trace(go.Bar(x=t_steps, y=opt_result.grid_import_kw, name="Grid Import (kW)", marker_color="#1f77b4"))
        fig_grid.add_trace(go.Bar(x=t_steps, y=[-p for p in opt_result.grid_export_kw], name="Grid Export V2G (-kW)", marker_color="#ff7f0e"))
        fig_grid.update_layout(
            title="Fleet Grid Import / Export Schedule (kW)",
            xaxis_title="Interval Start (h)",
            yaxis_title="Power (kW)",
            barmode="relative",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_grid, use_container_width=True)

        # 5. Battery Energy Trajectory (kWh)
        fig_e = go.Figure()
        fig_e.add_trace(go.Scatter(x=t_nodes, y=opt_result.ev1_schedule["energy_kwh"], name="EV1 Energy (kWh)", mode="lines+markers"))
        fig_e.add_trace(go.Scatter(x=t_nodes, y=opt_result.ev2_schedule["energy_kwh"], name="EV2 Energy (kWh)", mode="lines+markers"))
        fig_e.update_layout(
            title="Battery Energy Trajectory (kWh)",
            xaxis_title="Horizon Time (h)",
            yaxis_title="Stored Energy (kWh)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_e, use_container_width=True)

    with col2:
        # 2. Per-EV Charging & Discharging Power vs Time (kW)
        ev1_net = [c - d for c, d in zip(opt_result.ev1_schedule["ch_total_kw"], opt_result.ev1_schedule["dis_total_kw"])]
        ev2_net = [c - d for c, d in zip(opt_result.ev2_schedule["ch_total_kw"], opt_result.ev2_schedule["dis_total_kw"])]
        fig_evp = go.Figure()
        fig_evp.add_trace(go.Bar(x=t_steps, y=ev1_net, name="EV1 Net Power (+Ch / -Dis kW)", marker_color="#1f77b4"))
        fig_evp.add_trace(go.Bar(x=t_steps, y=ev2_net, name="EV2 Net Power (+Ch / -Dis kW)", marker_color="#2ca02c"))
        fig_evp.update_layout(
            title="EV Charging (+) & Discharging (-) Schedule (kW)",
            xaxis_title="Interval Start (h)",
            yaxis_title="Power (kW)",
            barmode="group",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_evp, use_container_width=True)

        # 4. P2P Transfer vs Time (kW)
        fig_p2p = go.Figure()
        fig_p2p.add_trace(go.Bar(x=t_steps, y=opt_result.ev1_schedule["p2p_sup_kw"], name="EV1 -> EV2 Supplied (kW)", marker_color="#9467bd"))
        fig_p2p.add_trace(go.Bar(x=t_steps, y=opt_result.ev2_schedule["p2p_sup_kw"], name="EV2 -> EV1 Supplied (kW)", marker_color="#8c564b"))
        fig_p2p.add_trace(go.Scatter(
            x=t_steps,
            y=[r1 + r2 for r1, r2 in zip(opt_result.ev1_schedule["p2p_rec_kw"], opt_result.ev2_schedule["p2p_rec_kw"])],
            name="P2P Received After Losses (kW)",
            mode="lines+markers",
            line=dict(color="#17becf"),
        ))
        fig_p2p.update_layout(
            title="P2P Energy Transfer Schedule (kW)",
            xaxis_title="Interval Start (h)",
            yaxis_title="Power (kW)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_p2p, use_container_width=True)

        # 7. Baseline vs Optimized Cost
        fig_cost = go.Figure()
        labels = ["Optimized (MILP)"]
        values = [opt_result.objective_value]
        colors = ["#2ca02c"]
        if opt_result.baseline_cost is not None:
            labels.insert(0, "Uncontrolled Baseline")
            values.insert(0, opt_result.baseline_cost)
            colors.insert(0, "#d62728")
        fig_cost.add_trace(go.Bar(x=labels, y=values, marker_color=colors, text=[f"₹{v:.2f}" for v in values], textposition="auto"))
        fig_cost.update_layout(
            title="Baseline vs Optimized Operating Cost (₹)",
            yaxis_title="Total Cost (₹)",
            margin=dict(l=20, r=20, t=40, b=20),
            height=300,
        )
        st.plotly_chart(fig_cost, use_container_width=True)

    # 9. Hardware / Simulation Measurement vs Optimizer Command (t=0)
    ev1_actual_kw = state.ev1.power / 1000.0
    ev2_actual_kw = state.ev2.power / 1000.0
    actual_label = "Simulated Power (kW)" if state.is_simulation else "Measured Hardware Power (kW)"

    fig_cmp = go.Figure()
    fig_cmp.add_trace(go.Bar(
        name="Optimizer t=0 Setpoint (kW)",
        x=["EV1", "EV2"],
        y=[opt_result.ev1_requested_power_kw, opt_result.ev2_requested_power_kw],
        marker_color="#1f77b4",
    ))
    fig_cmp.add_trace(go.Bar(
        name=actual_label,
        x=["EV1", "EV2"],
        y=[ev1_actual_kw, ev2_actual_kw],
        marker_color="#ff7f0e",
    ))
    fig_cmp.update_layout(
        title=f"Optimizer Setpoint vs {actual_label} (t=0)",
        yaxis_title="Power (kW)",
        barmode="group",
        margin=dict(l=20, r=20, t=40, b=20),
        height=260,
    )
    st.plotly_chart(fig_cmp, use_container_width=True)

    # 6. Optimized Schedule Table
    with st.expander("Full Time-Indexed MILP Schedule Table"):
        sched_df = pd.DataFrame({
            "t_start_h": t_steps,
            "buy_₹/kWh": opt_result.buy_tariffs,
            "sell_assumption_₹/kWh": opt_result.sell_tariffs,
            "grid_imp_kW": [round(x, 3) for x in opt_result.grid_import_kw],
            "grid_exp_kW": [round(x, 3) for x in opt_result.grid_export_kw],
            "ev1_g2v_kW": [round(x, 3) for x in opt_result.ev1_schedule["g2v_kw"]],
            "ev1_v2g_kW": [round(x, 3) for x in opt_result.ev1_schedule["v2g_kw"]],
            "ev1_p2p_sup_kW": [round(x, 3) for x in opt_result.ev1_schedule["p2p_sup_kw"]],
            "ev1_soc_%": [round(x, 2) for x in opt_result.ev1_schedule["soc_pct"][:-1]],
            "ev2_g2v_kW": [round(x, 3) for x in opt_result.ev2_schedule["g2v_kw"]],
            "ev2_v2g_kW": [round(x, 3) for x in opt_result.ev2_schedule["v2g_kw"]],
            "ev2_p2p_sup_kW": [round(x, 3) for x in opt_result.ev2_schedule["p2p_sup_kw"]],
            "ev2_soc_%": [round(x, 2) for x in opt_result.ev2_schedule["soc_pct"][:-1]],
        })
        st.dataframe(sched_df, use_container_width=True)

    # 8. Scenario Comparison (when multiple runs recorded)
    if scenario_history and len(scenario_history) >= 1:
        st.subheader("SCENARIO COMPARISON")
        scen_df = pd.DataFrame(scenario_history)
        st.dataframe(scen_df, use_container_width=True)
        if len(scen_df) >= 2:
            fig_sc = go.Figure()
            fig_sc.add_trace(go.Bar(
                x=scen_df["label"],
                y=scen_df["optimized_cost"],
                name="Optimized Cost (₹)",
                marker_color="#2ca02c",
            ))
            fig_sc.add_trace(go.Bar(
                x=scen_df["label"],
                y=scen_df["baseline_cost"],
                name="Baseline Cost (₹)",
                marker_color="#d62728",
            ))
            fig_sc.update_layout(
                title="Scenario Cost Comparison (₹)",
                yaxis_title="Cost (₹)",
                barmode="group",
                margin=dict(l=20, r=20, t=40, b=20),
                height=280,
            )
            st.plotly_chart(fig_sc, use_container_width=True)


def render_tod_tariff_chart(
    selected_hour: float = 0.0,
    tariff_category: str = DEFAULT_TARIFF_CATEGORY,
    premises_flat_tariff: Optional[float] = None,
) -> None:
    """
    Render a 24-hour step-wise Time-of-Day (ToD) import tariff chart (₹/kWh).
    """
    hours = list(range(25))
    if tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES and premises_flat_tariff is not None:
        rates = [float(premises_flat_tariff)] * 25
        trace_name = "Premises Tariff (Custom ₹/kWh)"
        title_str = f"24-Hour Import Tariff Profile — Existing Premises (₹/kWh, {TARIFF_VALIDITY_PERIOD})"
    else:
        rates = [get_tod_import_tariff(h % 24) for h in range(24)]
        rates.append(rates[-1])
        trace_name = f"TNPDCL EV ToD Import Tariff ({TARIFF_ORDER_NUMBER})"
        title_str = f"24-Hour TNPDCL EV Charging ToD Import Tariff (₹/kWh, {TARIFF_VALIDITY_PERIOD})"

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=hours,
        y=rates,
        mode="lines",
        line=dict(shape="hv", color="#1f77b4", width=3),
        fill="tozeroy",
        fillcolor="rgba(31, 119, 180, 0.12)",
        name=trace_name,
    ))
    sel_h = float(selected_hour) % 24.0
    sel_rate = (
        float(premises_flat_tariff)
        if tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES and premises_flat_tariff is not None
        else get_tod_import_tariff(sel_h)
    )
    fig.add_trace(go.Scatter(
        x=[sel_h],
        y=[sel_rate],
        mode="markers+text",
        marker=dict(size=10, color="#d62728"),
        text=[f"Selected {sel_h:04.1f}h: ₹{sel_rate:.2f}/kWh"],
        textposition="top right",
        name="Selected Interval Tariff",
    ))
    fig.update_layout(
        title=title_str,
        xaxis=dict(title="Hour of Day (00:00–24:00)", tickmode="linear", tick0=0, dtick=3, range=[0, 24]),
        yaxis=dict(title="Import Energy Charge (₹/kWh)", rangemode="tozero"),
        margin=dict(l=20, r=20, t=45, b=20),
        height=300,
    )
    st.plotly_chart(fig, use_container_width=True)
