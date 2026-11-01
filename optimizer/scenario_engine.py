from dataclasses import dataclass
from typing import Optional

@dataclass
class Scenario:
    name: str = "NORMAL"
    target_ev: Optional[str] = None
    delay_hours: float = 0.0
    early_departure_hours: float = 0.0
    soc_mismatch_val: Optional[float] = None

class ScenarioEngine:
    def __init__(self):
        self.current_scenario = Scenario()

    def set_normal(self):
        self.current_scenario = Scenario(name="NORMAL")

    def set_late_arrival(self, ev: str, delay: float):
        self.current_scenario = Scenario(name="LATE_ARRIVAL", target_ev=ev, delay_hours=delay)

    def set_early_departure(self, ev: str, early_hours: float):
        self.current_scenario = Scenario(name="EARLY_DEPARTURE", target_ev=ev, early_departure_hours=early_hours)

    def set_soc_mismatch(self, ev: str, new_soc: float):
        self.current_scenario = Scenario(name="SOC_MISMATCH", target_ev=ev, soc_mismatch_val=new_soc)

    def get_current_scenario(self) -> Scenario:
        return self.current_scenario
