from optimizer.milp_optimizer import MILPOptimizer, OptimizationResult
from hardware.data_models import HardwareState
from optimizer.scenario_engine import Scenario

class Scheduler:
    def __init__(self):
        self.optimizer = MILPOptimizer()
        
    def run_optimization(self, hw_state: HardwareState, scenario: Scenario) -> OptimizationResult:
        state_dict = {
            "ev1_soc": hw_state.ev1.soc,
            "ev2_soc": hw_state.ev2.soc,
            "grid_condition": hw_state.grid_condition,
            "mode": hw_state.mode
        }
        return self.optimizer.optimize(state_dict, scenario)
