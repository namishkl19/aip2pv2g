"""
Time-indexed Mixed-Integer Linear Programming (MILP) optimizer for the
2-EV Peer-to-Peer (P2P) and Vehicle-to-Grid (V2G) Energy Management System.

Solver: SciPy HiGHS (`scipy.optimize.milp`).
Note: This is a deterministic mathematical optimization engine (MILP), NOT a
machine-learning model.

Units:
  - Power: kW
  - Energy: kWh
  - Time step (Delta t): hours
  - SOC: % of battery_capacity_kwh
  - Efficiency: dimensionless in (0, 1]
  - Tariffs & Degradation Cost: ₹/kWh
  - Objective Value: ₹ (INR)
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import copy
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix

from config.config import (
    DEFAULT_TARIFF_CATEGORY,
    ENERGY_BALANCE_TOL_KWH,
    POWER_TOL_KW,
    TARIFF_ORDER_NUMBER,
    TARIFF_ORDER_SOURCE,
    TARIFF_VALIDITY_PERIOD,
    SystemConfig,
    build_tariffs_for_config,
    calculate_monthly_fixed_or_demand_charge,
)
from optimizer.scenario_engine import Scenario, ScenarioEngine
from optimizer.validator import (
    ValidationReport,
    _compute_availability_and_departures,
    _compute_aux_and_drive_profiles,
    validate_optimization_result,
)


@dataclass
class OptimizationResult:
    """Structured MILP optimization, baseline comparison, and validation result."""

    # Immediate (t=0) dispatch commands for hardware/simulation interface
    ev1_action: str
    ev2_action: str
    p2p_active: bool
    v2g_active: bool

    # Summary horizon quantities (all energies in kWh, costs in ₹)
    grid_import: float
    p2p_energy: float
    v2g_energy: float
    estimated_cost: float
    status: str
    explanation: str

    # Detailed MILP solver & economic metrics
    solver_status: str = "NOT_RUN"
    objective_value: float = 0.0
    grid_import_kwh: float = 0.0
    grid_export_kwh: float = 0.0
    grid_peak_import_kw: float = 0.0
    p2p_energy_supplied_kwh: float = 0.0
    p2p_energy_received_kwh: float = 0.0
    p2p_loss_kwh: float = 0.0
    p2p_settlement_amount: float = 0.0
    p2p_internal_price_per_kwh: Optional[float] = None
    grid_import_cost: float = 0.0
    grid_export_revenue: float = 0.0
    degradation_cost: float = 0.0

    # Tariff metadata & separate monthly fixed/demand charge (not in MILP objective)
    tariff_category: str = DEFAULT_TARIFF_CATEGORY
    tariff_source: str = TARIFF_ORDER_SOURCE
    tariff_order_number: str = TARIFF_ORDER_NUMBER
    tariff_validity: str = TARIFF_VALIDITY_PERIOD
    monthly_fixed_or_demand_charge_inr: float = 0.0
    monthly_charge_description: str = ""

    # Fair uncontrolled grid-only baseline metrics
    baseline_feasible: bool = False
    baseline_cost: Optional[float] = None
    baseline_grid_import_cost: Optional[float] = None
    baseline_degradation_cost: Optional[float] = None
    cost_reduction_abs: Optional[float] = None
    cost_reduction_pct: Optional[float] = None
    baseline_grid_import_kwh: float = 0.0
    baseline_peak_import_kw: float = 0.0

    # Time-indexed trajectories
    time_step_hours: float = 1.0
    horizon_steps: int = 24
    timestamps_hours: List[float] = field(default_factory=list)
    buy_tariffs: List[float] = field(default_factory=list)
    sell_tariffs: List[float] = field(default_factory=list)
    grid_import_kw: List[float] = field(default_factory=list)
    grid_export_kw: List[float] = field(default_factory=list)
    ev1_schedule: Dict[str, List[float]] = field(default_factory=dict)
    ev2_schedule: Dict[str, List[float]] = field(default_factory=dict)

    # First-interval (t=0) requested powers (kW)
    ev1_requested_power_kw: float = 0.0
    ev2_requested_power_kw: float = 0.0

    # Independent mathematical validation
    validation_passed: bool = False
    validation_report: Optional[ValidationReport] = None
    energy_balance_residual_kwh: float = 0.0

    @property
    def is_feasible_and_valid(self) -> bool:
        """True only when solver succeeded AND independent validation passed."""
        return self.status in ("OPTIMAL", "FEASIBLE_TIME_LIMIT") and self.validation_passed


def _failed_result(status: str, explanation: str, config: Optional[SystemConfig] = None) -> OptimizationResult:
    """Return a clean non-feasible OptimizationResult with zeroed dispatch."""
    dt = config.time_step_hours if config else 1.0
    n = config.horizon_steps if config else 0
    return OptimizationResult(
        ev1_action="OFF",
        ev2_action="OFF",
        p2p_active=False,
        v2g_active=False,
        grid_import=0.0,
        p2p_energy=0.0,
        v2g_energy=0.0,
        estimated_cost=0.0,
        status=status,
        explanation=explanation,
        solver_status=status,
        objective_value=0.0,
        time_step_hours=dt,
        horizon_steps=n,
        validation_passed=False,
    )


def _simulate_uncontrolled_baseline(
    config: SystemConfig,
    buy_tariffs: List[float],
    avails: List[List[int]],
    departures_list: List[List[int]],
    p_drives: List[List[float]],
    p_auxs: List[List[float]],
) -> Dict[str, Any]:
    """
    Simulate an uncontrolled (immediate plug-and-charge, grid-only) baseline
    under the exact same EV capacities, mobility, efficiencies, auxiliary/driving
    loads, tariffs, and aggregate grid import limit (without V2G or P2P).
    """
    n = config.horizon_steps
    dt = config.time_step_hours

    energies = [
        [(ev.initial_soc_pct / 100.0) * ev.battery_capacity_kwh]
        for ev in config.evs
    ]
    g2v_hist = [[0.0] * n, [0.0] * n]
    grid_imp_hist = [0.0] * n
    grid_import_cost = 0.0
    degradation_cost = 0.0
    feasible = True

    for t in range(n):
        desired = [0.0, 0.0]
        for i, ev in enumerate(config.evs):
            if avails[i][t] == 0:
                continue
            # Find next departure checkpoint >= t + 1
            next_deps = [d for d in departures_list[i] if d >= t + 1]
            t_dep = next_deps[0] if next_deps else n
            e_target = (ev.target_soc_pct / 100.0) * ev.battery_capacity_kwh
            e_max = (ev.max_soc_pct / 100.0) * ev.battery_capacity_kwh
            # Energy needed now to arrive at t_dep with at least e_target despite aux/drive
            rem_loss = sum(
                (p_auxs[i][tau] + p_drives[i][tau]) * dt
                for tau in range(t, min(t_dep, n))
            )
            e_goal = min(e_max, max(e_target + rem_loss, (ev.min_soc_pct / 100.0) * ev.battery_capacity_kwh))
            e_now = energies[i][-1]
            # Account for current step's aux load so we hit goal cleanly
            e_deficit = max(0.0, e_goal - e_now)
            p_need = e_deficit / (ev.charge_efficiency * dt)
            # Also don't exceed e_max at t+1
            p_room = max(0.0, (e_max - e_now + (p_auxs[i][t] + p_drives[i][t]) * dt) / (ev.charge_efficiency * dt))
            desired[i] = min(ev.max_charge_kw, p_need, p_room)

        tot_des = desired[0] + desired[1]
        if tot_des > config.grid_import_max_kw and tot_des > 1e-12:
            scale = config.grid_import_max_kw / tot_des
            p_alloc = [desired[0] * scale, desired[1] * scale]
        else:
            p_alloc = desired

        step_imp = p_alloc[0] + p_alloc[1]
        grid_imp_hist[t] = step_imp
        grid_import_cost += buy_tariffs[t] * step_imp * dt

        for i, ev in enumerate(config.evs):
            g2v_hist[i][t] = p_alloc[i]
            e_next = energies[i][-1] + dt * (
                ev.charge_efficiency * p_alloc[i] - p_drives[i][t] - p_auxs[i][t]
            )
            energies[i].append(e_next)
            degradation_cost += ev.degradation_cost_per_kwh * p_alloc[i] * dt

            e_min = (ev.min_soc_pct / 100.0) * ev.battery_capacity_kwh
            e_max = (ev.max_soc_pct / 100.0) * ev.battery_capacity_kwh
            if e_next < -ENERGY_BALANCE_TOL_KWH or e_next > e_max + ENERGY_BALANCE_TOL_KWH:
                feasible = False
            if (energies[i][0] >= e_min - ENERGY_BALANCE_TOL_KWH) and (e_next < e_min - ENERGY_BALANCE_TOL_KWH):
                feasible = False

    for i, ev in enumerate(config.evs):
        e_target = (ev.target_soc_pct / 100.0) * ev.battery_capacity_kwh
        for t_dep in departures_list[i]:
            if energies[i][t_dep] < e_target - ENERGY_BALANCE_TOL_KWH:
                feasible = False

    total_cost = grid_import_cost + degradation_cost
    return {
        "feasible": feasible,
        "cost": float(total_cost),
        "grid_import_cost": float(grid_import_cost),
        "degradation_cost": float(degradation_cost),
        "grid_import_kwh": float(sum(grid_imp_hist) * dt),
        "peak_import_kw": float(max(grid_imp_hist) if grid_imp_hist else 0.0),
    }


class MILPOptimizer:
    """
    Time-indexed Mixed-Integer Linear Programming (MILP) optimizer for
    coordinated 2-EV Grid-to-Vehicle (G2V), Vehicle-to-Grid (V2G), and
    Peer-to-Peer (P2P) energy management.
    """

    def __init__(self, base_config: Optional[SystemConfig] = None):
        self.base_config = copy.deepcopy(base_config) if base_config is not None else SystemConfig()

    def optimize_system(self, config: SystemConfig) -> OptimizationResult:
        """
        Build and solve the time-indexed MILP for the given validated SystemConfig,
        compute the fair grid-only baseline, and run independent validation.
        """
        try:
            config.validate()
        except ValueError as exc:
            return _failed_result("INVALID_INPUT", f"Invalid configuration: {exc}", config)

        n = config.horizon_steps
        dt = config.time_step_hours
        buy_tariffs, sell_tariffs = build_tariffs_for_config(config)

        avails: List[List[int]] = []
        departures_list: List[List[int]] = []
        p_drives: List[List[float]] = []
        p_auxs: List[List[float]] = []

        for ev in config.evs:
            av, deps = _compute_availability_and_departures(ev, n, dt, config.start_hour)
            pd_prof, pa_prof = _compute_aux_and_drive_profiles(ev, av, dt)
            avails.append(av)
            departures_list.append(deps)
            p_drives.append(pd_prof)
            p_auxs.append(pa_prof)

        # Variable layout:
        # Per EV i in {0, 1}:
        #   g2v[i, t]     : N
        #   v2g[i, t]     : N
        #   p2p_sup[i, t] : N
        #   p2p_rec[i, t] : N
        #   z_ch[i, t]    : N  (binary)
        #   z_dis[i, t]   : N  (binary)
        #   E[i, t]       : N + 1
        # Fleet PCC:
        #   p_imp[t]      : N
        #   p_exp[t]      : N
        #   u_imp[t]      : N  (binary)
        #   u_exp[t]      : N  (binary)
        ev_block = 6 * n + (n + 1)
        pcc_offset = 2 * ev_block
        total_vars = pcc_offset + 4 * n

        def idx_ev(i: int) -> Dict[str, int]:
            base = i * ev_block
            return {
                "g2v": base,
                "v2g": base + n,
                "p2p_sup": base + 2 * n,
                "p2p_rec": base + 3 * n,
                "z_ch": base + 4 * n,
                "z_dis": base + 5 * n,
                "E": base + 6 * n,
            }

        ev_idx = [idx_ev(0), idx_ev(1)]
        idx_p_imp = pcc_offset
        idx_p_exp = pcc_offset + n
        idx_u_imp = pcc_offset + 2 * n
        idx_u_exp = pcc_offset + 3 * n

        c = np.zeros(total_vars, dtype=float)
        lb = np.zeros(total_vars, dtype=float)
        ub = np.zeros(total_vars, dtype=float)
        integrality = np.zeros(total_vars, dtype=int)

        # Populate bounds, integrality, and objective coefficients
        for i, ev in enumerate(config.evs):
            ix = ev_idx[i]
            cap = ev.battery_capacity_kwh
            e_init = (ev.initial_soc_pct / 100.0) * cap
            e_min = (ev.min_soc_pct / 100.0) * cap
            e_max = (ev.max_soc_pct / 100.0) * cap
            e_target = (ev.target_soc_pct / 100.0) * cap

            # Check strict bounds if initial SOC falls outside [min, max]
            if config.strict_initial_soc_bounds and (
                e_init < e_min - ENERGY_BALANCE_TOL_KWH or e_init > e_max + ENERGY_BALANCE_TOL_KWH
            ):
                return _failed_result(
                    "INFEASIBLE",
                    f"{ev.ev_id} initial SOC ({ev.initial_soc_pct:.1f}%) violates strict operational bounds "
                    f"[{ev.min_soc_pct:.1f}%, {ev.max_soc_pct:.1f}%].",
                    config,
                )

            recovery_step = 0
            if not config.strict_initial_soc_bounds and e_init < e_min:
                e_sim = e_init
                for t in range(n):
                    if avails[i][t] == 1:
                        e_sim += dt * (ev.charge_efficiency * ev.max_charge_kw - p_auxs[i][t])
                    else:
                        e_sim -= dt * p_drives[i][t]
                    if e_sim >= e_min - ENERGY_BALANCE_TOL_KWH:
                        recovery_step = t + 1
                        break
                else:
                    recovery_step = n + 1

            for t in range(n):
                av = avails[i][t]
                both_av = avails[0][t] * avails[1][t]
                v2g_cap = ev.max_discharge_kw if config.allow_v2g else 0.0
                p2p_cap = config.p2p_max_power_kw if config.allow_p2p else 0.0

                # g2v
                lb[ix["g2v"] + t] = 0.0
                ub[ix["g2v"] + t] = ev.max_charge_kw * av
                c[ix["g2v"] + t] = ev.degradation_cost_per_kwh * dt

                # v2g
                lb[ix["v2g"] + t] = 0.0
                ub[ix["v2g"] + t] = v2g_cap * av
                c[ix["v2g"] + t] = ev.degradation_cost_per_kwh * dt

                # p2p_sup
                lb[ix["p2p_sup"] + t] = 0.0
                ub[ix["p2p_sup"] + t] = p2p_cap * both_av
                c[ix["p2p_sup"] + t] = ev.degradation_cost_per_kwh * dt

                # p2p_rec
                lb[ix["p2p_rec"] + t] = 0.0
                ub[ix["p2p_rec"] + t] = (min(ev.max_charge_kw, config.p2p_efficiency * p2p_cap) if config.allow_p2p else 0.0) * both_av
                c[ix["p2p_rec"] + t] = ev.degradation_cost_per_kwh * dt

                # z_ch, z_dis
                lb[ix["z_ch"] + t] = 0.0
                ub[ix["z_ch"] + t] = float(av)
                integrality[ix["z_ch"] + t] = 1

                lb[ix["z_dis"] + t] = 0.0
                ub[ix["z_dis"] + t] = float(av) if (t >= recovery_step or e_init >= e_min) else 0.0
                integrality[ix["z_dis"] + t] = 1

            # Energy trajectory bounds E[i, 0..N]
            lb[ix["E"] + 0] = e_init
            ub[ix["E"] + 0] = e_init
            for t in range(1, n + 1):
                lb[ix["E"] + t] = e_min if t >= recovery_step else 0.0
                ub[ix["E"] + t] = e_max

            for t_dep in departures_list[i]:
                lb[ix["E"] + t_dep] = max(lb[ix["E"] + t_dep], e_target)
                if lb[ix["E"] + t_dep] > ub[ix["E"] + t_dep] + ENERGY_BALANCE_TOL_KWH:
                    return _failed_result(
                        "INFEASIBLE",
                        f"{ev.ev_id} departure target ({ev.target_soc_pct:.1f}%) exceeds max SOC bound.",
                        config,
                    )

        # PCC bounds and objective
        for t in range(n):
            lb[idx_p_imp + t] = 0.0
            ub[idx_p_imp + t] = config.grid_import_max_kw
            c[idx_p_imp + t] = buy_tariffs[t] * dt

            lb[idx_p_exp + t] = 0.0
            ub[idx_p_exp + t] = config.grid_export_max_kw if config.allow_v2g else 0.0
            c[idx_p_exp + t] = -sell_tariffs[t] * dt

            lb[idx_u_imp + t] = 0.0
            ub[idx_u_imp + t] = 1.0
            integrality[idx_u_imp + t] = 1

            lb[idx_u_exp + t] = 0.0
            ub[idx_u_exp + t] = 1.0 if config.allow_v2g else 0.0
            integrality[idx_u_exp + t] = 1

        # Build sparse linear constraints
        rows: List[int] = []
        cols: List[int] = []
        vals: List[float] = []
        con_lb: List[float] = []
        con_ub: List[float] = []
        r = 0

        def add_row(entries: Dict[int, float], row_lb: float, row_ub: float) -> None:
            nonlocal r
            for col_idx, coeff in entries.items():
                if coeff != 0.0:
                    rows.append(r)
                    cols.append(col_idx)
                    vals.append(float(coeff))
            con_lb.append(float(row_lb))
            con_ub.append(float(row_ub))
            r += 1

        for i, ev in enumerate(config.evs):
            ix = ev_idx[i]
            for t in range(n):
                # 1. Battery Energy Balance:
                # E[t+1] - E[t] - dt*eta_ch*(g2v + p2p_rec) + (dt/eta_dis)*(v2g + p2p_sup) = -dt*(drive + aux)
                rhs = -dt * (p_drives[i][t] + p_auxs[i][t])
                add_row(
                    {
                        ix["E"] + t + 1: 1.0,
                        ix["E"] + t: -1.0,
                        ix["g2v"] + t: -dt * ev.charge_efficiency,
                        ix["p2p_rec"] + t: -dt * ev.charge_efficiency,
                        ix["v2g"] + t: dt / ev.discharge_efficiency,
                        ix["p2p_sup"] + t: dt / ev.discharge_efficiency,
                    },
                    rhs,
                    rhs,
                )

                # 2. Charging limit coupled to binary z_ch: g2v + p2p_rec - P_ch_max * z_ch <= 0
                add_row(
                    {
                        ix["g2v"] + t: 1.0,
                        ix["p2p_rec"] + t: 1.0,
                        ix["z_ch"] + t: -ev.max_charge_kw,
                    },
                    -np.inf,
                    0.0,
                )

                # 3. Discharging limit coupled to binary z_dis: v2g + p2p_sup - P_dis_max * z_dis <= 0
                add_row(
                    {
                        ix["v2g"] + t: 1.0,
                        ix["p2p_sup"] + t: 1.0,
                        ix["z_dis"] + t: -ev.max_discharge_kw,
                    },
                    -np.inf,
                    0.0,
                )

                # 4. Charging / Discharging exclusivity & availability: z_ch + z_dis <= avail
                add_row(
                    {
                        ix["z_ch"] + t: 1.0,
                        ix["z_dis"] + t: 1.0,
                    },
                    -np.inf,
                    float(avails[i][t]),
                )

        for t in range(n):
            # 5. P2P energy conservation with transfer losses:
            # p2p_rec[1, t] - eta_p2p * p2p_sup[0, t] = 0
            # p2p_rec[0, t] - eta_p2p * p2p_sup[1, t] = 0
            add_row(
                {
                    ev_idx[1]["p2p_rec"] + t: 1.0,
                    ev_idx[0]["p2p_sup"] + t: -config.p2p_efficiency,
                },
                0.0,
                0.0,
            )
            add_row(
                {
                    ev_idx[0]["p2p_rec"] + t: 1.0,
                    ev_idx[1]["p2p_sup"] + t: -config.p2p_efficiency,
                },
                0.0,
                0.0,
            )

            # 6. Fleet PCC power balance: p_imp - p_exp - (g2v_1 + g2v_2 - v2g_1 - v2g_2) = 0
            add_row(
                {
                    idx_p_imp + t: 1.0,
                    idx_p_exp + t: -1.0,
                    ev_idx[0]["g2v"] + t: -1.0,
                    ev_idx[1]["g2v"] + t: -1.0,
                    ev_idx[0]["v2g"] + t: 1.0,
                    ev_idx[1]["v2g"] + t: 1.0,
                },
                0.0,
                0.0,
            )

            # 7. PCC import / export binary coupling & exclusivity:
            add_row({idx_p_imp + t: 1.0, idx_u_imp + t: -config.grid_import_max_kw}, -np.inf, 0.0)
            add_row({idx_p_exp + t: 1.0, idx_u_exp + t: -config.grid_export_max_kw}, -np.inf, 0.0)
            add_row({idx_u_imp + t: 1.0, idx_u_exp + t: 1.0}, -np.inf, 1.0)

        A = csc_matrix((vals, (rows, cols)), shape=(r, total_vars))
        constraints = LinearConstraint(A, con_lb, con_ub)
        bounds = Bounds(lb, ub)

        try:
            res = milp(
                c=c,
                integrality=integrality,
                bounds=bounds,
                constraints=constraints,
                options={
                    "time_limit": config.solver_time_limit_s,
                    "mip_rel_gap": config.solver_mip_rel_gap,
                },
            )
        except Exception as exc:
            return _failed_result("SOLVER_ERROR", f"MILP solver raised an exception: {exc}", config)

        # Map HiGHS / scipy.optimize.milp status codes:
        # 0: Optimal
        # 1: Iteration or time limit reached (check res.x is not None for feasible incumbent)
        # 2: Infeasible
        # 3: Unbounded
        # 4: Other / numerical failure
        if res.status == 2:
            return _failed_result(
                "INFEASIBLE",
                "Optimization problem is infeasible under current EV mobility, power limits, and SOC targets.",
                config,
            )
        if res.status == 3:
            return _failed_result("UNBOUNDED", "Optimization problem is unbounded.", config)
        if res.status not in (0, 1) or res.x is None:
            return _failed_result(
                "SOLVER_ERROR",
                f"MILP solver failed (status={res.status}): {res.message}",
                config,
            )

        solver_status = "OPTIMAL" if res.status == 0 else "FEASIBLE_TIME_LIMIT"
        x = np.asarray(res.x, dtype=float)

        # Extract trajectories cleanly
        ev_schedules: List[Dict[str, List[float]]] = []
        deg_cost = 0.0
        for i, ev in enumerate(config.evs):
            ix = ev_idx[i]
            g2v = np.maximum(0.0, x[ix["g2v"]: ix["g2v"] + n])
            v2g = np.maximum(0.0, x[ix["v2g"]: ix["v2g"] + n])
            sup = np.maximum(0.0, x[ix["p2p_sup"]: ix["p2p_sup"] + n])
            rec = np.maximum(0.0, x[ix["p2p_rec"]: ix["p2p_rec"] + n])
            z_ch = np.rint(x[ix["z_ch"]: ix["z_ch"] + n])
            z_dis = np.rint(x[ix["z_dis"]: ix["z_dis"] + n])
            energy = x[ix["E"]: ix["E"] + n + 1]
            soc = 100.0 * energy / ev.battery_capacity_kwh

            deg_cost += float(ev.degradation_cost_per_kwh * np.sum(g2v + rec + v2g + sup) * dt)
            ev_schedules.append({
                "g2v_kw": g2v.tolist(),
                "v2g_kw": v2g.tolist(),
                "p2p_sup_kw": sup.tolist(),
                "p2p_rec_kw": rec.tolist(),
                "ch_total_kw": (g2v + rec).tolist(),
                "dis_total_kw": (v2g + sup).tolist(),
                "z_ch": z_ch.tolist(),
                "z_dis": z_dis.tolist(),
                "energy_kwh": energy.tolist(),
                "soc_pct": soc.tolist(),
                "avail": list(avails[i]),
            })

        p_imp = np.maximum(0.0, x[idx_p_imp: idx_p_imp + n])
        p_exp = np.maximum(0.0, x[idx_p_exp: idx_p_exp + n])
        buy_arr = np.asarray(buy_tariffs, dtype=float)
        sell_arr = np.asarray(sell_tariffs, dtype=float)

        grid_import_cost = float(np.sum(buy_arr * p_imp * dt))
        grid_export_revenue = float(np.sum(sell_arr * p_exp * dt))
        grid_import_kwh = float(np.sum(p_imp) * dt)
        grid_export_kwh = float(np.sum(p_exp) * dt)
        grid_peak_kw = float(np.max(p_imp)) if n > 0 else 0.0

        sup_tot_kwh = float((np.sum(ev_schedules[0]["p2p_sup_kw"]) + np.sum(ev_schedules[1]["p2p_sup_kw"])) * dt)
        rec_tot_kwh = float((np.sum(ev_schedules[0]["p2p_rec_kw"]) + np.sum(ev_schedules[1]["p2p_rec_kw"])) * dt)
        p2p_loss_kwh = max(0.0, sup_tot_kwh - rec_tot_kwh)

        # Internal P2P settlement value (zero-sum at fleet level; kept separate from
        # TNPDCL grid import tariff and never added to the aggregate MILP objective)
        if config.p2p_internal_price_per_kwh is not None:
            p2p_settlement = sup_tot_kwh * float(config.p2p_internal_price_per_kwh)
        else:
            p2p_settlement = 0.0

        # First interval (t=0) dispatch commands
        def interval0_action(sched: Dict[str, List[float]]) -> tuple[str, float]:
            if n == 0:
                return "OFF", 0.0
            if sched["v2g_kw"][0] > POWER_TOL_KW:
                return "DISCHARGE", -float(sched["v2g_kw"][0])
            if sched["p2p_sup_kw"][0] > POWER_TOL_KW:
                return "SOURCE", -float(sched["p2p_sup_kw"][0])
            ch0 = float(sched["ch_total_kw"][0])
            if ch0 > POWER_TOL_KW:
                return "CHARGE", ch0
            return "OFF", 0.0

        ev1_action, ev1_req_kw = interval0_action(ev_schedules[0])
        ev2_action, ev2_req_kw = interval0_action(ev_schedules[1])
        p2p_active_t0 = n > 0 and (
            ev_schedules[0]["p2p_sup_kw"][0] > POWER_TOL_KW
            or ev_schedules[1]["p2p_sup_kw"][0] > POWER_TOL_KW
        )
        v2g_active_t0 = n > 0 and (
            ev_schedules[0]["v2g_kw"][0] > POWER_TOL_KW
            or ev_schedules[1]["v2g_kw"][0] > POWER_TOL_KW
        )

        # Fair baseline simulation
        baseline = _simulate_uncontrolled_baseline(
            config, buy_tariffs, avails, departures_list, p_drives, p_auxs
        )
        obj_val = float(res.fun)
        baseline_cost = baseline["cost"] if baseline["feasible"] else None
        if baseline_cost is not None:
            red_abs = baseline_cost - obj_val
            red_pct = (red_abs / baseline_cost * 100.0) if abs(baseline_cost) > 1e-9 else 0.0
        else:
            red_abs = None
            red_pct = None

        timestamps_h = [round(t * dt, 4) for t in range(n + 1)]

        # Construct explanation summarizing actual schedule
        monthly_info = calculate_monthly_fixed_or_demand_charge(
            config.tariff_category,
            config.grid_import_max_kw,
        )
        monthly_desc = (
            f"{monthly_info['charge_type']} ({monthly_info['slab_label']}): "
            f"₹{monthly_info['rate_inr_per_unit_month']:.2f}/{monthly_info['unit_label']}/month "
            f"× {monthly_info['billing_units']:.2f} {monthly_info['unit_label']} = "
            f"₹{monthly_info['monthly_charge_inr']:.2f}/month"
        )
        exp_parts = [
            f"MILP ({solver_status}) solved {n}x{dt:.2g}h horizon [{config.tariff_category}]: "
            f"net cost=₹{obj_val:.2f} (import=₹{grid_import_cost:.2f}, "
            f"V2G rev [assumed]=₹{grid_export_revenue:.2f}, deg=₹{deg_cost:.2f})."
        ]
        if baseline_cost is not None:
            exp_parts.append(
                f"Baseline uncontrolled cost=₹{baseline_cost:.2f} -> "
                f"savings=₹{red_abs:.2f} ({red_pct:.1f}%)."
            )
        else:
            exp_parts.append("Uncontrolled baseline could not satisfy mobility/grid constraints without smart scheduling.")
        if sup_tot_kwh > POWER_TOL_KW * dt:
            exp_parts.append(f"P2P transferred {sup_tot_kwh:.2f} kWh (received {rec_tot_kwh:.2f} kWh).")
        if grid_export_kwh > POWER_TOL_KW * dt:
            exp_parts.append(f"V2G exported {grid_export_kwh:.2f} kWh.")
        exp_parts.append(f"t=0 dispatch: EV1={ev1_action} ({ev1_req_kw:+.2f} kW), EV2={ev2_action} ({ev2_req_kw:+.2f} kW).")

        result = OptimizationResult(
            ev1_action=ev1_action,
            ev2_action=ev2_action,
            p2p_active=p2p_active_t0,
            v2g_active=v2g_active_t0,
            grid_import=grid_import_kwh,
            p2p_energy=sup_tot_kwh,
            v2g_energy=grid_export_kwh,
            estimated_cost=obj_val,
            status=solver_status,
            explanation=" ".join(exp_parts),
            solver_status=solver_status,
            objective_value=obj_val,
            grid_import_kwh=grid_import_kwh,
            grid_export_kwh=grid_export_kwh,
            grid_peak_import_kw=grid_peak_kw,
            p2p_energy_supplied_kwh=sup_tot_kwh,
            p2p_energy_received_kwh=rec_tot_kwh,
            p2p_loss_kwh=p2p_loss_kwh,
            p2p_settlement_amount=p2p_settlement,
            p2p_internal_price_per_kwh=config.p2p_internal_price_per_kwh,
            grid_import_cost=grid_import_cost,
            grid_export_revenue=grid_export_revenue,
            degradation_cost=deg_cost,
            tariff_category=config.tariff_category,
            tariff_source=TARIFF_ORDER_SOURCE,
            tariff_order_number=TARIFF_ORDER_NUMBER,
            tariff_validity=TARIFF_VALIDITY_PERIOD,
            monthly_fixed_or_demand_charge_inr=monthly_info["monthly_charge_inr"],
            monthly_charge_description=monthly_desc,
            baseline_feasible=baseline["feasible"],
            baseline_cost=baseline_cost,
            baseline_grid_import_cost=baseline["grid_import_cost"] if baseline["feasible"] else None,
            baseline_degradation_cost=baseline["degradation_cost"] if baseline["feasible"] else None,
            cost_reduction_abs=red_abs,
            cost_reduction_pct=red_pct,
            baseline_grid_import_kwh=baseline["grid_import_kwh"],
            baseline_peak_import_kw=baseline["peak_import_kw"],
            time_step_hours=dt,
            horizon_steps=n,
            timestamps_hours=timestamps_h,
            buy_tariffs=buy_tariffs,
            sell_tariffs=sell_tariffs,
            grid_import_kw=p_imp.tolist(),
            grid_export_kw=p_exp.tolist(),
            ev1_schedule=ev_schedules[0],
            ev2_schedule=ev_schedules[1],
            ev1_requested_power_kw=ev1_req_kw,
            ev2_requested_power_kw=ev2_req_kw,
        )

        # Phase 4: Independent Mathematical Validation
        report = validate_optimization_result(config, result)
        result.validation_report = report
        result.validation_passed = report.passed
        result.energy_balance_residual_kwh = report.max_energy_balance_residual_kwh
        if not report.passed:
            result.status = "VALIDATION_FAILED"
            result.ev1_action = "OFF"
            result.ev2_action = "OFF"
            result.p2p_active = False
            result.v2g_active = False
            result.ev1_requested_power_kw = 0.0
            result.ev2_requested_power_kw = 0.0
            result.explanation = f"Independent mathematical validation failed: {report.summary()}"

        return result

    def optimize(
        self,
        state: Dict[str, Any],
        scenario: Optional[Scenario] = None,
        base_config: Optional[SystemConfig] = None,
        allow_soc_override: bool = True,
    ) -> OptimizationResult:
        """
        Build a SystemConfig from live state + base_config + scenario and solve.
        """
        cfg = copy.deepcopy(base_config if base_config is not None else self.base_config)
        cfg.evs[0].initial_soc_pct = float(state.get("ev1_soc", cfg.evs[0].initial_soc_pct))
        cfg.evs[1].initial_soc_pct = float(state.get("ev2_soc", cfg.evs[1].initial_soc_pct))

        if scenario is not None:
            eng = ScenarioEngine()
            eng.current_scenario = scenario
            try:
                cfg = eng.apply_to_config(cfg, allow_soc_override=allow_soc_override)
            except ValueError as exc:
                return _failed_result("INVALID_INPUT", f"Invalid scenario: {exc}", cfg)

        return self.optimize_system(cfg)
