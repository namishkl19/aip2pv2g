"""
Central configuration and validation for the P2P/V2G EV Energy Management System.

All physical ratings, operating bounds, tariffs, solver options, validation
tolerances, simulation defaults, hardware safety limits, and logging settings
are defined here to avoid duplicated constants across modules.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional


# =============================================================================
# SERIAL COMMUNICATION & HARDWARE SAFETY SETTINGS
# =============================================================================
SERIAL_BAUD: int = 115200
SERIAL_COMMAND_TIMEOUT_S: float = 3.0
SERIAL_TELEMETRY_STALE_S: float = 6.0
SERIAL_WATCHDOG_TIMEOUT_S: float = 10.0
SERIAL_RECONNECT_DELAY_S: float = 2.0

# Hardware I2C Addresses (Arduino Uno bench prototype)
INA219_EV1_ADDR: int = 0x40
INA219_EV2_ADDR: int = 0x41
LCD_I2C_ADDR: int = 0x27

# Low-voltage DC bench prototype safety bounds (enforced independently on Arduino & host)
HW_VOLTAGE_MIN_V: float = 0.0
HW_VOLTAGE_MAX_V: float = 26.0
HW_CURRENT_MAX_A: float = 3.2
HW_SENSOR_STALE_S: float = 5.0
# Physical 2-relay bench prototype can only switch charge enable/disable per channel.
# Bidirectional V2G and P2P power flow require dedicated bidirectional converter hardware.
HW_BIDIRECTIONAL_CAPABLE: bool = False


# =============================================================================
# EV & SYSTEM OPTIMIZATION DEFAULTS
# =============================================================================
SOC_MIN_OPERATIONAL: float = 20.0  # %
SOC_TARGET: float = 80.0           # %
SOC_MAX: float = 95.0              # %

DEFAULT_GRID_CONDITION: str = "NORMAL"  # OFFPEAK, NORMAL, PEAK

# Time horizon defaults
DEFAULT_TIME_STEP_HOURS: float = 1.0
DEFAULT_HORIZON_STEPS: int = 24
DEFAULT_START_HOUR: int = 0

# Fleet-level grid & P2P limits (aggregate PCC limits, NOT distribution network OPF)
DEFAULT_GRID_IMPORT_MAX_KW: float = 11.0
DEFAULT_GRID_EXPORT_MAX_KW: float = 10.0
DEFAULT_P2P_MAX_POWER_KW: float = 7.0
DEFAULT_P2P_EFFICIENCY: float = 0.95

# Default EV parameters
DEFAULT_BATTERY_CAPACITY_KWH: float = 40.0
DEFAULT_MAX_CHARGE_KW: float = 7.0
DEFAULT_MAX_DISCHARGE_KW: float = 7.0
DEFAULT_CHARGE_EFFICIENCY: float = 0.92
DEFAULT_DISCHARGE_EFFICIENCY: float = 0.92
DEFAULT_DEGRADATION_COST_PER_KWH: float = 0.02  # $/kWh battery throughput
DEFAULT_AUX_POWER_KW: float = 0.0
DEFAULT_DRIVING_ENERGY_KWH: float = 0.0

# Refresh & Logging
STREAMLIT_REFRESH_INTERVAL: float = 1.0
LOGGING_INTERVAL: float = 5.0
LOG_FILE_PATH: str = "ems_log.csv"
MAX_LOG_HISTORY: int = 1000

# Simulation physics defaults (consistent with optimizer kW ratings)
SIM_NOMINAL_VOLTAGE_V: float = 400.0
SIM_TIMESTEP_S: float = 1.0
SIM_TIME_SCALE: float = 1.0  # 1.0 = real-time; configurable for accelerated simulation

# Tariff Model ($/kWh)
TARIFF: Dict[str, float] = {
    "OFFPEAK": 0.12,
    "NORMAL": 0.20,
    "PEAK": 0.35,
    "V2G_REVENUE": 0.30,
}

# Time-of-Use export tariff by grid condition ($/kWh)
# Offpeak/Normal export prices remain below import/round-trip cost to prevent
# unphysical arbitrage within low-price periods; Peak matches V2G_REVENUE.
TARIFF_EXPORT: Dict[str, float] = {
    "OFFPEAK": 0.10,
    "NORMAL": 0.16,
    "PEAK": TARIFF["V2G_REVENUE"],
}

# Default 24-hour grid condition profile (hour 0..23)
# 00-05: OFFPEAK, 06-16: NORMAL, 17-21: PEAK, 22-23: OFFPEAK
DEFAULT_HOURLY_GRID_PROFILE: List[str] = [
    "OFFPEAK", "OFFPEAK", "OFFPEAK", "OFFPEAK", "OFFPEAK", "OFFPEAK",
    "NORMAL",  "NORMAL",  "NORMAL",  "NORMAL",  "NORMAL",  "NORMAL",
    "NORMAL",  "NORMAL",  "NORMAL",  "NORMAL",  "NORMAL",
    "PEAK",    "PEAK",    "PEAK",    "PEAK",    "PEAK",
    "OFFPEAK", "OFFPEAK",
]

# Solver & Mathematical Validation Tolerances
SOLVER_TIME_LIMIT_S: float = 15.0
SOLVER_MIP_REL_GAP: float = 1e-4
ENERGY_BALANCE_TOL_KWH: float = 1e-4
POWER_TOL_KW: float = 1e-4
SOC_TOL_PCT: float = 1e-2
OBJECTIVE_TOL: float = 1e-4


@dataclass
class EVConfig:
    """Configuration parameters for an individual electric vehicle."""
    ev_id: str
    battery_capacity_kwh: float = DEFAULT_BATTERY_CAPACITY_KWH
    initial_soc_pct: float = 50.0
    target_soc_pct: float = SOC_TARGET
    min_soc_pct: float = SOC_MIN_OPERATIONAL
    max_soc_pct: float = SOC_MAX
    max_charge_kw: float = DEFAULT_MAX_CHARGE_KW
    max_discharge_kw: float = DEFAULT_MAX_DISCHARGE_KW
    charge_efficiency: float = DEFAULT_CHARGE_EFFICIENCY
    discharge_efficiency: float = DEFAULT_DISCHARGE_EFFICIENCY
    arrival_hour: float = 0.0
    departure_hour: float = 8.0
    aux_power_kw: float = DEFAULT_AUX_POWER_KW
    driving_energy_kwh: float = DEFAULT_DRIVING_ENERGY_KWH
    degradation_cost_per_kwh: float = DEFAULT_DEGRADATION_COST_PER_KWH
    availability_override: Optional[List[int]] = None

    def validate(self) -> None:
        """Validate EV parameters and raise ValueError on invalid inputs."""
        if not self.ev_id:
            raise ValueError("ev_id must be a non-empty string.")
        if self.battery_capacity_kwh <= 0:
            raise ValueError(f"{self.ev_id}: battery_capacity_kwh must be > 0.")
        if not (0.0 <= self.min_soc_pct <= self.max_soc_pct <= 100.0):
            raise ValueError(
                f"{self.ev_id}: SOC bounds invalid (min={self.min_soc_pct}, max={self.max_soc_pct})."
            )
        if not (0.0 <= self.initial_soc_pct <= 100.0):
            raise ValueError(f"{self.ev_id}: initial_soc_pct ({self.initial_soc_pct}) must be in [0, 100].")
        if not (self.min_soc_pct <= self.target_soc_pct <= self.max_soc_pct):
            raise ValueError(
                f"{self.ev_id}: target_soc_pct ({self.target_soc_pct}) must lie within "
                f"[{self.min_soc_pct}, {self.max_soc_pct}]."
            )
        if self.max_charge_kw < 0 or self.max_discharge_kw < 0:
            raise ValueError(f"{self.ev_id}: max charge/discharge power must be >= 0.")
        if not (0.0 < self.charge_efficiency <= 1.0):
            raise ValueError(f"{self.ev_id}: charge_efficiency must be in (0, 1].")
        if not (0.0 < self.discharge_efficiency <= 1.0):
            raise ValueError(f"{self.ev_id}: discharge_efficiency must be in (0, 1].")
        if self.aux_power_kw < 0:
            raise ValueError(f"{self.ev_id}: aux_power_kw must be >= 0.")
        if self.driving_energy_kwh < 0:
            raise ValueError(f"{self.ev_id}: driving_energy_kwh must be >= 0.")
        if self.degradation_cost_per_kwh < 0:
            raise ValueError(f"{self.ev_id}: degradation_cost_per_kwh must be >= 0.")
        if self.arrival_hour < 0 or self.departure_hour < 0:
            raise ValueError(f"{self.ev_id}: arrival_hour and departure_hour must be >= 0.")


@dataclass
class SystemConfig:
    """System-wide optimization, grid, P2P, and validation configuration."""
    time_step_hours: float = DEFAULT_TIME_STEP_HOURS
    horizon_steps: int = DEFAULT_HORIZON_STEPS
    start_hour: int = DEFAULT_START_HOUR
    grid_import_max_kw: float = DEFAULT_GRID_IMPORT_MAX_KW
    grid_export_max_kw: float = DEFAULT_GRID_EXPORT_MAX_KW
    p2p_max_power_kw: float = DEFAULT_P2P_MAX_POWER_KW
    p2p_efficiency: float = DEFAULT_P2P_EFFICIENCY
    allow_v2g: bool = True
    allow_p2p: bool = True
    strict_initial_soc_bounds: bool = False
    buy_tariffs: Optional[List[float]] = None
    sell_tariffs: Optional[List[float]] = None
    p2p_internal_price_per_kwh: Optional[float] = None
    solver_time_limit_s: float = SOLVER_TIME_LIMIT_S
    solver_mip_rel_gap: float = SOLVER_MIP_REL_GAP
    evs: List[EVConfig] = field(default_factory=lambda: [
        EVConfig(ev_id="EV1", arrival_hour=0.0, departure_hour=8.0),
        EVConfig(ev_id="EV2", arrival_hour=0.0, departure_hour=8.0),
    ])

    def validate(self) -> None:
        """Validate system parameters and all EV configurations."""
        if self.time_step_hours <= 0:
            raise ValueError("time_step_hours must be > 0.")
        if self.horizon_steps < 1:
            raise ValueError("horizon_steps must be >= 1.")
        if not (0 <= self.start_hour < 24):
            raise ValueError("start_hour must be in [0, 23].")
        if self.grid_import_max_kw < 0 or self.grid_export_max_kw < 0:
            raise ValueError("grid_import_max_kw and grid_export_max_kw must be >= 0.")
        if self.p2p_max_power_kw < 0:
            raise ValueError("p2p_max_power_kw must be >= 0.")
        if not (0.0 < self.p2p_efficiency <= 1.0):
            raise ValueError("p2p_efficiency must be in (0, 1].")
        if self.solver_time_limit_s <= 0:
            raise ValueError("solver_time_limit_s must be > 0.")
        if len(self.evs) != 2:
            raise ValueError("This 2-EV demonstration configuration requires exactly 2 EVs.")
        if self.buy_tariffs is not None:
            if len(self.buy_tariffs) != self.horizon_steps:
                raise ValueError("buy_tariffs length must equal horizon_steps.")
            if any(p < 0 for p in self.buy_tariffs):
                raise ValueError("buy_tariffs must be non-negative.")
        if self.sell_tariffs is not None:
            if len(self.sell_tariffs) != self.horizon_steps:
                raise ValueError("sell_tariffs length must equal horizon_steps.")
            if any(p < 0 for p in self.sell_tariffs):
                raise ValueError("sell_tariffs must be non-negative.")
        for ev in self.evs:
            ev.validate()


def build_default_tariffs(
    horizon_steps: int = DEFAULT_HORIZON_STEPS,
    time_step_hours: float = DEFAULT_TIME_STEP_HOURS,
    start_hour: int = DEFAULT_START_HOUR,
    current_grid_condition: Optional[str] = None,
) -> tuple[List[float], List[float]]:
    """
    Build time-indexed buy and sell tariff arrays ($/kWh) from the configured
    hourly grid profile, optionally pinning step t=0 to current_grid_condition.
    """
    buy: List[float] = []
    sell: List[float] = []
    for t in range(horizon_steps):
        hour_idx = int((start_hour + t * time_step_hours) % 24)
        cond = DEFAULT_HOURLY_GRID_PROFILE[hour_idx]
        if t == 0 and current_grid_condition in TARIFF:
            cond = current_grid_condition
        buy.append(TARIFF[cond])
        sell.append(TARIFF_EXPORT.get(cond, TARIFF["V2G_REVENUE"]))
    return buy, sell
