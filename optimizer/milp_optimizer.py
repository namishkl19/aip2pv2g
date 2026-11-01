from pulp import LpProblem, LpMinimize, LpVariable, lpSum, LpStatus, value, PULP_CBC_CMD
from dataclasses import dataclass
from typing import Dict, Any
from optimizer.scenario_engine import Scenario

@dataclass
class OptimizationResult:
    ev1_action: str
    ev2_action: str
    p2p_active: bool
    v2g_active: bool
    grid_import: float
    p2p_energy: float
    v2g_energy: float
    estimated_cost: float
    status: str
    explanation: str

class MILPOptimizer:
    def __init__(self):
        self.battery_capacity_kwh = 40.0
        self.max_power_kw = 7.0
        self.target_soc = 80.0
        self.prices = {
            "OFFPEAK": 0.12,
            "NORMAL": 0.20,
            "PEAK": 0.35,
            "V2G_REV": 0.30
        }

    def optimize(self, state: Dict[str, Any], scenario: Scenario) -> OptimizationResult:
        ev1_soc = state.get("ev1_soc", 0.0)
        ev2_soc = state.get("ev2_soc", 0.0)
        grid_cond = state.get("grid_condition", "NORMAL")
        
        current_price = self.prices.get(grid_cond, 0.20)
        v2g_price = self.prices["V2G_REV"]
        
        ev1_hours_avail = 8.0
        ev2_hours_avail = 8.0
        
        if scenario.name == "LATE_ARRIVAL":
            if scenario.target_ev == "EV1": ev1_hours_avail -= scenario.delay_hours
            if scenario.target_ev == "EV2": ev2_hours_avail -= scenario.delay_hours
        elif scenario.name == "EARLY_DEPARTURE":
            if scenario.target_ev == "EV1": ev1_hours_avail -= scenario.early_departure_hours
            if scenario.target_ev == "EV2": ev2_hours_avail -= scenario.early_departure_hours
        elif scenario.name == "SOC_MISMATCH":
            if scenario.target_ev == "EV1": ev1_soc = scenario.soc_mismatch_val
            if scenario.target_ev == "EV2": ev2_soc = scenario.soc_mismatch_val
            
        ev1_hours_avail = max(1.0, ev1_hours_avail)
        ev2_hours_avail = max(1.0, ev2_hours_avail)
        
        prob = LpProblem("EV_Energy_Management", LpMinimize)
        
        P_grid_ev1 = LpVariable("P_grid_ev1", 0, self.max_power_kw)
        P_grid_ev2 = LpVariable("P_grid_ev2", 0, self.max_power_kw)
        P_ev1_grid = LpVariable("P_ev1_grid", 0, self.max_power_kw)
        P_ev2_grid = LpVariable("P_ev2_grid", 0, self.max_power_kw)
        P_ev1_ev2 = LpVariable("P_ev1_ev2", 0, self.max_power_kw)
        P_ev2_ev1 = LpVariable("P_ev2_ev1", 0, self.max_power_kw)
        
        prob += (
            current_price * (P_grid_ev1 + P_grid_ev2) 
            - v2g_price * (P_ev1_grid + P_ev2_grid)
            + 0.01 * (P_ev1_ev2 + P_ev2_ev1)
        )
        
        ev1_current_energy = (ev1_soc / 100.0) * self.battery_capacity_kwh
        ev2_current_energy = (ev2_soc / 100.0) * self.battery_capacity_kwh
        target_energy = (self.target_soc / 100.0) * self.battery_capacity_kwh
        
        ev1_max_discharge = max(0, ev1_current_energy - (0.2 * self.battery_capacity_kwh))
        ev2_max_discharge = max(0, ev2_current_energy - (0.2 * self.battery_capacity_kwh))
        
        ev1_req_power = max(0, (target_energy - ev1_current_energy) / ev1_hours_avail)
        ev2_req_power = max(0, (target_energy - ev2_current_energy) / ev2_hours_avail)
        
        prob += P_ev1_grid + P_ev1_ev2 <= ev1_max_discharge
        prob += P_ev2_grid + P_ev2_ev1 <= ev2_max_discharge
        
        prob += P_ev1_ev2 <= ev2_req_power
        prob += P_ev2_ev1 <= ev1_req_power
        
        # ALIGN WITH ARDUINO LOCAL EMS HARDCODED THRESHOLDS TO PREVENT RELAY CHATTER
        
        # Grid Export Logic
        if grid_cond != "PEAK":
            prob += P_ev1_grid == 0
            prob += P_ev2_grid == 0
        else:
            # In PEAK, Arduino V2G logic requires SOC >= 80
            if ev1_soc < 80.0: prob += P_ev1_grid == 0
            if ev2_soc < 80.0: prob += P_ev2_grid == 0
            
            # In PEAK Normal charge, Arduino restricts charging if SOC > 40
            if ev1_soc > 40.0 and ev1_req_power < self.max_power_kw:
                prob += P_grid_ev1 == 0
            if ev2_soc > 40.0 and ev2_req_power < self.max_power_kw:
                prob += P_grid_ev2 == 0

        # P2P Logic Alignment (Arduino requires Source >= 80, Dest <= 60, Diff >= 15)
        can_ev1_p2p = (ev1_soc >= 80.0 and ev2_soc <= 60.0 and (ev1_soc - ev2_soc) >= 15.0)
        can_ev2_p2p = (ev2_soc >= 80.0 and ev1_soc <= 60.0 and (ev2_soc - ev1_soc) >= 15.0)
        
        if not can_ev1_p2p: prob += P_ev1_ev2 == 0
        if not can_ev2_p2p: prob += P_ev2_ev1 == 0

        # Force charge if time is short
        if ev1_req_power > 0.5:
            prob += P_grid_ev1 + P_ev2_ev1 >= min(self.max_power_kw, ev1_req_power)
        if ev2_req_power > 0.5:
            prob += P_grid_ev2 + P_ev1_ev2 >= min(self.max_power_kw, ev2_req_power)
            
        prob.solve(PULP_CBC_CMD(msg=0))
        
        status = LpStatus[prob.status]
        if status != "Optimal":
            return OptimizationResult("OFF", "OFF", False, False, 0.0, 0.0, 0.0, 0.0, status.upper(), "Optimizer could not find a feasible solution.")
            
        g_e1 = value(P_grid_ev1) or 0.0
        g_e2 = value(P_grid_ev2) or 0.0
        e1_g = value(P_ev1_grid) or 0.0
        e2_g = value(P_ev2_grid) or 0.0
        e1_e2 = value(P_ev1_ev2) or 0.0
        e2_e1 = value(P_ev2_ev1) or 0.0
        
        total_cost = value(prob.objective)
        
        ev1_action = "OFF"
        ev2_action = "OFF"
        p2p_active = False
        v2g_active = False
        exp = []
        
        # V2G takes precedence in peak
        if e1_g > 0.5 or e2_g > 0.5:
            v2g_active = True
            if e1_g > 0.5: ev1_action = "DISCHARGE"
            if e2_g > 0.5: ev2_action = "DISCHARGE"
            exp.append(f"V2G Mode selected due to PEAK grid condition. Discharging to grid to maximize revenue.")
            
        # Then P2P
        elif e1_e2 > 0.5 or e2_e1 > 0.5:
            p2p_active = True
            if e1_e2 > 0.5:
                ev1_action = "SOURCE"
                ev2_action = "CHARGE"
                exp.append("P2P Mode: EV1 sourcing energy to EV2 to balance SOC cost-effectively (satisfies hardware rule diff >= 15%).")
            elif e2_e1 > 0.5:
                ev2_action = "SOURCE"
                ev1_action = "CHARGE"
                exp.append("P2P Mode: EV2 sourcing energy to EV1 to balance SOC cost-effectively (satisfies hardware rule diff >= 15%).")
                
        # Then Normal Charging
        else:
            if g_e1 > 0.5:
                ev1_action = "CHARGE"
                exp.append(f"EV1 charging from Grid ({g_e1:.1f}kW) to meet target SOC.")
            elif ev1_soc >= 95.0:
                ev1_action = "OFF"
                
            if g_e2 > 0.5:
                ev2_action = "CHARGE"
                exp.append(f"EV2 charging from Grid ({g_e2:.1f}kW) to meet target SOC.")
            elif ev2_soc >= 95.0:
                ev2_action = "OFF"
                
        if ev1_action == "OFF" and ev2_action == "OFF":
            if grid_cond == "PEAK" and ev1_soc > 40 and ev2_soc > 40:
                exp.append("Charging paused due to PEAK grid condition to save costs.")
            else:
                exp.append("No action required. SOC targets are satisfied.")

        if scenario.name != "NORMAL":
            exp.insert(0, f"Scenario '{scenario.name}' affected time constraints:")

        return OptimizationResult(
            ev1_action=ev1_action,
            ev2_action=ev2_action,
            p2p_active=p2p_active,
            v2g_active=v2g_active,
            grid_import=g_e1 + g_e2,
            p2p_energy=e1_e2 + e2_e1,
            v2g_energy=e1_g + e2_g,
            estimated_cost=total_cost,
            status="OPTIMAL",
            explanation=" ".join(exp)
        )
