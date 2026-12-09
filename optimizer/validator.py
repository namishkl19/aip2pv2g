"""
Independent mathematical validator for MILP optimization outputs.

This module verifies every physical, operational, and economic constraint
directly from the returned numeric trajectories without relying on solver
internals or repeating solver formulation helpers.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional
import numpy as np

from config.config import (
    ENERGY_BALANCE_TOL_KWH,
    OBJECTIVE_TOL,
    POWER_TOL_KW,
    SOC_TOL_PCT,
    SystemConfig,
)


@dataclass
class ValidationCheck:
    """Single named validation check result."""
    name: str
    passed: bool
    max_violation: float = 0.0
    message: str = ""


@dataclass
class ValidationReport:
    """Complete independent validation report for an OptimizationResult."""
    passed: bool
    checks: List[ValidationCheck] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    max_energy_balance_residual_kwh: float = 0.0
    reconstructed_objective: float = 0.0

    def summary(self) -> str:
        if self.passed:
            return (
                f"Validation PASSED ({len(self.checks)} checks, "
                f"max energy residual={self.max_energy_balance_residual_kwh:.2e} kWh)."
            )
        return "Validation FAILED: " + "; ".join(self.errors)


def _compute_availability_and_departures(
    ev_cfg,
    horizon_steps: int,
    time_step_hours: float,
    start_hour: int,
) -> tuple[List[int], List[int]]:
    """
    Independently compute availability flags a[t] in {0, 1} and departure
    checkpoints t_dep in {1..N} for EV configuration.
    """
    if ev_cfg.availability_override is not None:
        avail = [int(x) for x in ev_cfg.availability_override]
    else:
        avail = []
        arr = ev_cfg.arrival_hour
        dep = ev_cfg.departure_hour
        is_overnight_clock = dep < arr
        for t in range(horizon_steps):
            t0 = t * time_step_hours
            t1 = (t + 1) * time_step_hours
            if is_overnight_clock:
                # Overnight clock schedule e.g. 18:00 -> 07:00
                h0 = (start_hour + t0) % 24.0
                h1_rel = h0 + time_step_hours
                # Interval lies inside [arr, 24) or [0, dep]
                in_evening = (h0 >= arr - 1e-9) and (h1_rel <= 24.0 + 1e-9)
                in_morning = (h0 >= -1e-9) and (h1_rel <= dep + 1e-9)
                avail.append(1 if (in_evening or in_morning) else 0)
            else:
                # Monotonic interval [arr, dep] measured in horizon hours if start_hour==0
                # or clock hours when dep <= 24 and start_hour > 0
                if start_hour == 0 or dep > 24.0:
                    eff_t0 = start_hour + t0
                    eff_t1 = start_hour + t1
                    avail.append(1 if (eff_t0 >= arr - 1e-9 and eff_t1 <= dep + 1e-9) else 0)
                else:
                    h0 = (start_hour + t0) % 24.0
                    h1_rel = h0 + time_step_hours
                    avail.append(1 if (h0 >= arr - 1e-9 and h1_rel <= dep + 1e-9) else 0)

    # Departure checkpoints: every transition 1 -> 0, or end of horizon if parked until end
    # or never parked (so departure requirement still applies unless target <= init).
    departures: List[int] = []
    for t in range(1, horizon_steps):
        if avail[t - 1] == 1 and avail[t] == 0:
            departures.append(t)
    if avail and avail[-1] == 1:
        departures.append(horizon_steps)
    if not departures:
        # Never parked in horizon -> check target at horizon end so impossible targets fail
        departures.append(horizon_steps)
    return avail, departures


def _compute_aux_and_drive_profiles(
    ev_cfg,
    avail: List[int],
    time_step_hours: float,
) -> tuple[List[float], List[float]]:
    """
    Independently compute P_drive(t) and P_aux(t) in kW for each interval t.
    Driving energy is distributed uniformly across unavailable intervals (avail[t] == 0).
    """
    n = len(avail)
    away_steps = sum(1 for a in avail if a == 0)
    p_drive = [0.0] * n
    if ev_cfg.driving_energy_kwh > 0.0 and away_steps > 0:
        drive_kw = ev_cfg.driving_energy_kwh / (away_steps * time_step_hours)
        for t in range(n):
            if avail[t] == 0:
                p_drive[t] = drive_kw
    p_aux = [ev_cfg.aux_power_kw if avail[t] == 1 else 0.0 for t in range(n)]
    return p_drive, p_aux


def validate_optimization_result(
    config: SystemConfig,
    result,
    energy_tol_kwh: float = ENERGY_BALANCE_TOL_KWH,
    power_tol_kw: float = POWER_TOL_KW,
    soc_tol_pct: float = SOC_TOL_PCT,
    objective_tol: float = OBJECTIVE_TOL,
) -> ValidationReport:
    """
    Independently verify all constraints and objective reconstruction for an
    OptimizationResult.
    """
    checks: List[ValidationCheck] = []
    errors: List[str] = []

    def add_check(name: str, passed: bool, violation: float = 0.0, msg: str = "") -> None:
        checks.append(ValidationCheck(name=name, passed=passed, max_violation=float(violation), message=msg))
        if not passed:
            errors.append(f"{name}: {msg}")

    if result.solver_status not in ("OPTIMAL", "FEASIBLE_TIME_LIMIT"):
        add_check(
            "solver_status",
            False,
            msg=f"Solver status '{result.solver_status}' is not a valid feasible solution.",
        )
        return ValidationReport(passed=False, checks=checks, errors=errors)

    n = config.horizon_steps
    dt = config.time_step_hours

    ev_schedules = [result.ev1_schedule, result.ev2_schedule]
    required_keys_n = ("g2v_kw", "v2g_kw", "p2p_sup_kw", "p2p_rec_kw", "z_ch", "z_dis")
    required_keys_np1 = ("energy_kwh", "soc_pct")

    # 0. Structural and finiteness checks
    struct_ok = (
        len(result.grid_import_kw) == n
        and len(result.grid_export_kw) == n
        and np.all(np.isfinite(result.grid_import_kw))
        and np.all(np.isfinite(result.grid_export_kw))
        and np.isfinite(result.objective_value)
    )
    for sched in ev_schedules:
        if not sched:
            struct_ok = False
            break
        for k in required_keys_n:
            if k not in sched or len(sched[k]) != n or not np.all(np.isfinite(sched[k])):
                struct_ok = False
        for k in required_keys_np1:
            if k not in sched or len(sched[k]) != n + 1 or not np.all(np.isfinite(sched[k])):
                struct_ok = False

    add_check("trajectory_structure", struct_ok, msg="" if struct_ok else "Missing or non-finite schedule arrays.")
    if not struct_ok:
        return ValidationReport(passed=False, checks=checks, errors=errors)

    max_eb_res = 0.0
    max_soc_viol = 0.0
    max_ch_viol = 0.0
    max_dis_viol = 0.0
    max_excl_viol = 0.0
    max_avail_viol = 0.0
    max_dep_viol = 0.0

    reconstructed_deg_cost = 0.0

    ev_avails: List[List[int]] = []
    for idx, ev_cfg in enumerate(config.evs):
        sched = ev_schedules[idx]
        avail, departures = _compute_availability_and_departures(
            ev_cfg, n, dt, config.start_hour
        )
        ev_avails.append(avail)
        p_drive, p_aux = _compute_aux_and_drive_profiles(ev_cfg, avail, dt)

        cap = ev_cfg.battery_capacity_kwh
        e_init = (ev_cfg.initial_soc_pct / 100.0) * cap
        e_min = (ev_cfg.min_soc_pct / 100.0) * cap
        e_max = (ev_cfg.max_soc_pct / 100.0) * cap
        e_target = (ev_cfg.target_soc_pct / 100.0) * cap

        g2v = np.asarray(sched["g2v_kw"], dtype=float)
        v2g = np.asarray(sched["v2g_kw"], dtype=float)
        p2p_sup = np.asarray(sched["p2p_sup_kw"], dtype=float)
        p2p_rec = np.asarray(sched["p2p_rec_kw"], dtype=float)
        z_ch = np.asarray(sched["z_ch"], dtype=float)
        z_dis = np.asarray(sched["z_dis"], dtype=float)
        energy = np.asarray(sched["energy_kwh"], dtype=float)
        soc = np.asarray(sched["soc_pct"], dtype=float)

        # Initial energy
        init_err = abs(energy[0] - e_init)
        max_eb_res = max(max_eb_res, init_err)

        # Recovery threshold if initial SOC < min SOC and recovery is enabled
        recovery_step = 0
        if not config.strict_initial_soc_bounds and e_init < e_min:
            e_sim = e_init
            for t in range(n):
                if avail[t] == 1:
                    e_sim += dt * (ev_cfg.charge_efficiency * ev_cfg.max_charge_kw - p_aux[t])
                else:
                    e_sim -= dt * p_drive[t]
                if e_sim >= e_min - energy_tol_kwh:
                    recovery_step = t + 1
                    break
            else:
                recovery_step = n + 1

        # 1. Battery energy balance & 2. SOC limits
        for t in range(n):
            ch_total = g2v[t] + p2p_rec[t]
            dis_total = v2g[t] + p2p_sup[t]
            e_next_calc = energy[t] + dt * (
                ev_cfg.charge_efficiency * ch_total
                - dis_total / ev_cfg.discharge_efficiency
                - p_drive[t]
                - p_aux[t]
            )
            max_eb_res = max(max_eb_res, abs(energy[t + 1] - e_next_calc))
            reconstructed_deg_cost += ev_cfg.degradation_cost_per_kwh * (ch_total + dis_total) * dt

            # 3. Charging & 4. Discharging power limits
            if ch_total < -power_tol_kw:
                max_ch_viol = max(max_ch_viol, -ch_total)
            if g2v[t] < -power_tol_kw or p2p_rec[t] < -power_tol_kw:
                max_ch_viol = max(max_ch_viol, max(-g2v[t], -p2p_rec[t]))
            if ch_total > ev_cfg.max_charge_kw * z_ch[t] + power_tol_kw:
                max_ch_viol = max(max_ch_viol, ch_total - ev_cfg.max_charge_kw * z_ch[t])

            if dis_total < -power_tol_kw:
                max_dis_viol = max(max_dis_viol, -dis_total)
            if v2g[t] < -power_tol_kw or p2p_sup[t] < -power_tol_kw:
                max_dis_viol = max(max_dis_viol, max(-v2g[t], -p2p_sup[t]))
            if dis_total > ev_cfg.max_discharge_kw * z_dis[t] + power_tol_kw:
                max_dis_viol = max(max_dis_viol, dis_total - ev_cfg.max_discharge_kw * z_dis[t])

            # 5. Exclusivity & binary integrality
            bin_err = max(min(abs(z_ch[t]), abs(z_ch[t] - 1.0)), min(abs(z_dis[t]), abs(z_dis[t] - 1.0)))
            max_excl_viol = max(max_excl_viol, bin_err)
            if z_ch[t] + z_dis[t] > 1.0 + 1e-4:
                max_excl_viol = max(max_excl_viol, z_ch[t] + z_dis[t] - 1.0)
            if ch_total > power_tol_kw and dis_total > power_tol_kw:
                max_excl_viol = max(max_excl_viol, min(ch_total, dis_total))

            # 6. Availability
            if avail[t] == 0:
                max_avail_viol = max(
                    max_avail_viol,
                    abs(ch_total),
                    abs(dis_total),
                    abs(z_ch[t]),
                    abs(z_dis[t]),
                )

        # Energy & SOC bounds at t=0..N
        for t in range(n + 1):
            soc_calc = 100.0 * energy[t] / cap
            if abs(soc[t] - soc_calc) > soc_tol_pct:
                max_soc_viol = max(max_soc_viol, abs(soc[t] - soc_calc))
            if energy[t] > e_max + energy_tol_kwh:
                max_soc_viol = max(max_soc_viol, energy[t] - e_max)
            if t >= recovery_step and energy[t] < e_min - energy_tol_kwh:
                max_soc_viol = max(max_soc_viol, e_min - energy[t])
            if energy[t] < -energy_tol_kwh:
                max_soc_viol = max(max_soc_viol, -energy[t])

        # 10. Departure SOC requirements
        for t_dep in departures:
            if energy[t_dep] < e_target - energy_tol_kwh:
                max_dep_viol = max(max_dep_viol, e_target - energy[t_dep])

    add_check(
        "battery_energy_balance",
        max_eb_res <= energy_tol_kwh,
        max_eb_res,
        f"Max energy balance residual {max_eb_res:.6f} kWh exceeds {energy_tol_kwh} kWh.",
    )
    add_check(
        "soc_limits",
        max_soc_viol <= max(energy_tol_kwh, soc_tol_pct),
        max_soc_viol,
        f"SOC/energy bound violation of {max_soc_viol:.6f}.",
    )
    add_check(
        "charging_power_limits",
        max_ch_viol <= power_tol_kw,
        max_ch_viol,
        f"Charging power limit violation {max_ch_viol:.6f} kW.",
    )
    add_check(
        "discharging_power_limits",
        max_dis_viol <= power_tol_kw,
        max_dis_viol,
        f"Discharging power limit violation {max_dis_viol:.6f} kW.",
    )
    add_check(
        "charge_discharge_exclusivity",
        max_excl_viol <= power_tol_kw,
        max_excl_viol,
        f"Simultaneous charge/discharge or integrality violation {max_excl_viol:.6f}.",
    )
    add_check(
        "ev_availability",
        max_avail_viol <= power_tol_kw,
        max_avail_viol,
        f"Scheduled power during unavailable interval ({max_avail_viol:.6f} kW).",
    )
    add_check(
        "departure_soc_requirements",
        max_dep_viol <= energy_tol_kwh,
        max_dep_viol,
        f"Departure energy shortfall of {max_dep_viol:.6f} kWh.",
    )

    # 7. Grid import/export limits & PCC balance
    p_imp = np.asarray(result.grid_import_kw, dtype=float)
    p_exp = np.asarray(result.grid_export_kw, dtype=float)
    g2v_1 = np.asarray(result.ev1_schedule["g2v_kw"], dtype=float)
    g2v_2 = np.asarray(result.ev2_schedule["g2v_kw"], dtype=float)
    v2g_1 = np.asarray(result.ev1_schedule["v2g_kw"], dtype=float)
    v2g_2 = np.asarray(result.ev2_schedule["v2g_kw"], dtype=float)

    max_grid_viol = 0.0
    for t in range(n):
        if p_imp[t] < -power_tol_kw:
            max_grid_viol = max(max_grid_viol, -p_imp[t])
        if p_exp[t] < -power_tol_kw:
            max_grid_viol = max(max_grid_viol, -p_exp[t])
        if p_imp[t] > config.grid_import_max_kw + power_tol_kw:
            max_grid_viol = max(max_grid_viol, p_imp[t] - config.grid_import_max_kw)
        if p_exp[t] > config.grid_export_max_kw + power_tol_kw:
            max_grid_viol = max(max_grid_viol, p_exp[t] - config.grid_export_max_kw)
        if not config.allow_v2g and (p_exp[t] > power_tol_kw or v2g_1[t] > power_tol_kw or v2g_2[t] > power_tol_kw):
            max_grid_viol = max(max_grid_viol, p_exp[t], v2g_1[t], v2g_2[t])
        if p_imp[t] > power_tol_kw and p_exp[t] > power_tol_kw:
            max_grid_viol = max(max_grid_viol, min(p_imp[t], p_exp[t]))
        net_pcc = (p_imp[t] - p_exp[t]) - ((g2v_1[t] + g2v_2[t]) - (v2g_1[t] + v2g_2[t]))
        max_grid_viol = max(max_grid_viol, abs(net_pcc))

    add_check(
        "grid_import_export_limits",
        max_grid_viol <= power_tol_kw,
        max_grid_viol,
        f"Grid limit / PCC balance violation {max_grid_viol:.6f} kW.",
    )

    # 8 & 9. P2P transfer balance & losses
    sup1 = np.asarray(result.ev1_schedule["p2p_sup_kw"], dtype=float)
    rec1 = np.asarray(result.ev1_schedule["p2p_rec_kw"], dtype=float)
    sup2 = np.asarray(result.ev2_schedule["p2p_sup_kw"], dtype=float)
    rec2 = np.asarray(result.ev2_schedule["p2p_rec_kw"], dtype=float)

    max_p2p_bal_viol = 0.0
    max_p2p_loss_viol = 0.0
    for t in range(n):
        both_avail = ev_avails[0][t] * ev_avails[1][t]
        p2p_cap = config.p2p_max_power_kw * both_avail if config.allow_p2p else 0.0
        if sup1[t] > p2p_cap + power_tol_kw or sup2[t] > p2p_cap + power_tol_kw:
            max_p2p_bal_viol = max(max_p2p_bal_viol, sup1[t] - p2p_cap, sup2[t] - p2p_cap)
        if sup1[t] > power_tol_kw and sup2[t] > power_tol_kw:
            max_p2p_bal_viol = max(max_p2p_bal_viol, min(sup1[t], sup2[t]))
        loss_err1 = abs(rec2[t] - config.p2p_efficiency * sup1[t])
        loss_err2 = abs(rec1[t] - config.p2p_efficiency * sup2[t])
        max_p2p_loss_viol = max(max_p2p_loss_viol, loss_err1, loss_err2)

    add_check(
        "p2p_transfer_balance",
        max_p2p_bal_viol <= power_tol_kw,
        max_p2p_bal_viol,
        f"P2P limit/availability violation {max_p2p_bal_viol:.6f} kW.",
    )
    add_check(
        "p2p_transfer_losses",
        max_p2p_loss_viol <= power_tol_kw,
        max_p2p_loss_viol,
        f"P2P efficiency conservation error {max_p2p_loss_viol:.6f} kW.",
    )

    # 11. Objective-function reconstruction
    buy = np.asarray(result.buy_tariffs, dtype=float)
    sell = np.asarray(result.sell_tariffs, dtype=float)
    reconstructed_obj = float(
        np.sum((buy * p_imp - sell * p_exp) * dt) + reconstructed_deg_cost
    )
    obj_err = abs(reconstructed_obj - result.objective_value)
    add_check(
        "objective_reconstruction",
        obj_err <= objective_tol,
        obj_err,
        f"Objective mismatch {obj_err:.6f} (solver={result.objective_value:.6f}, calc={reconstructed_obj:.6f}).",
    )

    return ValidationReport(
        passed=len(errors) == 0,
        checks=checks,
        errors=errors,
        max_energy_balance_residual_kwh=max_eb_res,
        reconstructed_objective=reconstructed_obj,
    )
