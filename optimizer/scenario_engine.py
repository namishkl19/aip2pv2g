"""
Adaptive scenario definition and pre-optimization parameter mutation engine.

Scenarios modify system/EV configuration parameters *before* the MILP solver
runs, ensuring that reported schedules and costs reflect genuine re-optimization
rather than post-hoc UI edits.
"""

import copy
from dataclasses import dataclass
from typing import Optional

from config.config import SystemConfig


VALID_SCENARIOS = {"NORMAL", "LATE_ARRIVAL", "EARLY_DEPARTURE", "SOC_MISMATCH"}
VALID_EVS = {"EV1", "EV2"}


@dataclass
class Scenario:
    """Represents an operational deviation scenario applied prior to optimization."""
    name: str = "NORMAL"
    target_ev: Optional[str] = None
    delay_hours: float = 0.0
    early_departure_hours: float = 0.0
    soc_mismatch_val: Optional[float] = None

    def validate(self) -> None:
        """Validate scenario parameters."""
        if self.name not in VALID_SCENARIOS:
            raise ValueError(f"Unsupported scenario '{self.name}'. Must be one of {sorted(VALID_SCENARIOS)}.")
        if self.name != "NORMAL":
            if self.target_ev not in VALID_EVS:
                raise ValueError(f"target_ev must be one of {sorted(VALID_EVS)} for scenario '{self.name}'.")
        if self.delay_hours < 0:
            raise ValueError("delay_hours must be >= 0.")
        if self.early_departure_hours < 0:
            raise ValueError("early_departure_hours must be >= 0.")
        if self.name == "SOC_MISMATCH":
            if self.soc_mismatch_val is None or not (0.0 <= self.soc_mismatch_val <= 100.0):
                raise ValueError("soc_mismatch_val must be within [0, 100] % for SOC_MISMATCH.")


class ScenarioEngine:
    """Manages active mobility/SOC scenarios and applies them safely to SystemConfig."""

    def __init__(self):
        self.current_scenario = Scenario()

    def set_normal(self) -> None:
        self.current_scenario = Scenario(name="NORMAL")

    def set_late_arrival(self, ev: str, delay: float) -> None:
        if ev not in VALID_EVS:
            raise ValueError(f"Invalid EV '{ev}'. Expected 'EV1' or 'EV2'.")
        if delay < 0:
            raise ValueError("delay must be >= 0 hours.")
        self.current_scenario = Scenario(name="LATE_ARRIVAL", target_ev=ev, delay_hours=float(delay))

    def set_early_departure(self, ev: str, early_hours: float) -> None:
        if ev not in VALID_EVS:
            raise ValueError(f"Invalid EV '{ev}'. Expected 'EV1' or 'EV2'.")
        if early_hours < 0:
            raise ValueError("early_hours must be >= 0 hours.")
        self.current_scenario = Scenario(
            name="EARLY_DEPARTURE",
            target_ev=ev,
            early_departure_hours=float(early_hours),
        )

    def set_soc_mismatch(self, ev: str, new_soc: float) -> None:
        if ev not in VALID_EVS:
            raise ValueError(f"Invalid EV '{ev}'. Expected 'EV1' or 'EV2'.")
        if not (0.0 <= new_soc <= 100.0):
            raise ValueError("new_soc must be in [0, 100] %.")
        self.current_scenario = Scenario(
            name="SOC_MISMATCH",
            target_ev=ev,
            soc_mismatch_val=float(new_soc),
        )

    def get_current_scenario(self) -> Scenario:
        return self.current_scenario

    def apply_to_config(
        self,
        base_config: SystemConfig,
        allow_soc_override: bool = True,
    ) -> SystemConfig:
        """
        Return a deep copy of base_config with the active scenario applied.

        Args:
            base_config: Baseline system configuration.
            allow_soc_override: Must be False in HARDWARE mode so synthetic
                SOC_MISMATCH values never override physical battery/sensor telemetry.
        """
        cfg = copy.deepcopy(base_config)
        scen = self.current_scenario
        scen.validate()

        if scen.name == "NORMAL":
            return cfg

        ev_cfg = next((e for e in cfg.evs if e.ev_id == scen.target_ev), None)
        if ev_cfg is None:
            raise ValueError(f"Target EV '{scen.target_ev}' not found in configuration.")

        if scen.name == "LATE_ARRIVAL":
            eff_dep = (
                ev_cfg.departure_hour
                if ev_cfg.departure_hour >= ev_cfg.arrival_hour
                else ev_cfg.departure_hour + 24.0
            )
            new_arr = ev_cfg.arrival_hour + scen.delay_hours
            if new_arr >= eff_dep:
                # EV arrives at or after scheduled departure -> unavailable across horizon
                ev_cfg.availability_override = [0] * cfg.horizon_steps
            else:
                ev_cfg.arrival_hour = new_arr
                ev_cfg.departure_hour = eff_dep

        elif scen.name == "EARLY_DEPARTURE":
            eff_dep = (
                ev_cfg.departure_hour
                if ev_cfg.departure_hour >= ev_cfg.arrival_hour
                else ev_cfg.departure_hour + 24.0
            )
            new_dep = eff_dep - scen.early_departure_hours
            if new_dep <= ev_cfg.arrival_hour:
                ev_cfg.availability_override = [0] * cfg.horizon_steps
            else:
                ev_cfg.departure_hour = new_dep

        elif scen.name == "SOC_MISMATCH":
            if allow_soc_override and scen.soc_mismatch_val is not None:
                ev_cfg.initial_soc_pct = float(scen.soc_mismatch_val)

        return cfg
