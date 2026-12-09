"""
Scheduler coordinating live HardwareState, ScenarioEngine, and MILPOptimizer.
"""

from typing import Optional

from config.config import SystemConfig
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import MILPOptimizer, OptimizationResult
from optimizer.scenario_engine import Scenario


class Scheduler:
    """Bridges live telemetry/simulation state and the time-indexed MILP optimizer."""

    def __init__(self, base_config: Optional[SystemConfig] = None):
        self.optimizer = MILPOptimizer(base_config=base_config)

    def run_optimization(
        self,
        hw_state: HardwareState,
        scenario: Optional[Scenario] = None,
        system_config: Optional[SystemConfig] = None,
        is_hardware_mode: bool = False,
    ) -> OptimizationResult:
        """
        Execute MILP optimization from current state and scenario.

        In hardware mode (`is_hardware_mode=True`), synthetic SOC_MISMATCH scenario
        overrides are blocked so measured hardware telemetry cannot be spoofed.
        """
        state_dict = {
            "ev1_soc": hw_state.ev1.soc,
            "ev2_soc": hw_state.ev2.soc,
            "grid_condition": hw_state.grid_condition,
            "mode": hw_state.mode,
        }
        return self.optimizer.optimize(
            state_dict,
            scenario=scenario,
            base_config=system_config,
            allow_soc_override=not is_hardware_mode,
        )
