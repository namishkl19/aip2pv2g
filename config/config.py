"""
Central configuration and validation for the P2P/V2G EV Energy Management System.

All physical ratings, operating bounds, tariffs, solver options, validation
tolerances, simulation defaults, hardware safety limits, and logging settings
are defined here to avoid duplicated constants across modules.
"""

from dataclasses import dataclass, field
from datetime import datetime, time as dt_time
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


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
DEFAULT_DEGRADATION_COST_PER_KWH: float = 0.02  # ₹/kWh battery throughput (retained model assumption)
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

# =============================================================================
# TNERC FY 2026-27 EV CHARGING TARIFF CONFIGURATION (₹/kWh)
# =============================================================================
# Source of truth:
#   Tamil Nadu Electricity Regulatory Commission (TNERC)
#   Tariff Order T.O. No. 7 of 2026, dated 07 December 2026, for FY 2026-27
#   - Section 3.1.7 (p. 33): High Tension Tariff V (EV Charging Stations)
#   - Section 3.2.18 (p. 61): Low Tension Tariff VII (EV Charging Stations)
#   - Sections 3.1.7.3 & 3.2.18.3 (pp. 33, 61): Charging within existing premises
TARIFF_ORDER_SOURCE: str = (
    "Tamil Nadu Electricity Regulatory Commission (TNERC) — "
    "Tariff Order T.O. No. 7 of 2026"
)
TARIFF_ORDER_NUMBER: str = "T.O. No. 7 of 2026"
TARIFF_ORDER_DATE: str = "07 December 2026"
TARIFF_VALIDITY_PERIOD: str = "FY 2026–27"
TARIFF_UTILITY_NAME: str = "TNPDCL"
CURRENCY_SYMBOL: str = "₹"
CURRENCY_CODE: str = "INR"

TARIFF_CATEGORY_LT_VII: str = "LT_TARIFF_VII"
TARIFF_CATEGORY_HT_V: str = "HT_TARIFF_V"
TARIFF_CATEGORY_EXISTING_PREMISES: str = "EXISTING_PREMISES"

# This 2-EV demonstration station defaults to an 11 kW PCC (0-50 kW LT service),
# corresponding to a dedicated EV charging station under LT Tariff VII.
DEFAULT_TARIFF_CATEGORY: str = TARIFF_CATEGORY_LT_VII

TARIFF_CATEGORIES: Dict[str, Dict[str, Any]] = {
    TARIFF_CATEGORY_LT_VII: {
        "code": TARIFF_CATEGORY_LT_VII,
        "name": "LT Tariff VII — Dedicated EV Charging Station",
        "section": "Section 3.2.18, page 61",
        "facility_type": "Dedicated EV Charging Station (Low Tension)",
        "uses_ev_tod_schedule": True,
        "charge_basis": "fixed_kw",
        "fixed_charge_slabs_inr_per_kw_month": (
            {"min_kw": 0.0, "max_kw": 50.0, "rate_inr_per_kw_month": 55.0, "label": "0–50 kW"},
            {"min_kw": 50.0, "max_kw": 112.0, "rate_inr_per_kw_month": 165.0, "label": "50–112 kW"},
            {"min_kw": 112.0, "max_kw": None, "rate_inr_per_kw_month": 304.0, "label": "Above 112 kW"},
        ),
    },
    TARIFF_CATEGORY_HT_V: {
        "code": TARIFF_CATEGORY_HT_V,
        "name": "HT Tariff V — Dedicated EV Charging Station",
        "section": "Section 3.1.7, page 33",
        "facility_type": "Dedicated EV Charging Station (High Tension)",
        "uses_ev_tod_schedule": True,
        "charge_basis": "demand_kva",
        "demand_charge_inr_per_kva_month": 304.0,
    },
    TARIFF_CATEGORY_EXISTING_PREMISES: {
        "code": TARIFF_CATEGORY_EXISTING_PREMISES,
        "name": "EV Charging within Existing Premises",
        "section": "Sections 3.1.7.3 & 3.2.18.3, pages 33 & 61",
        "facility_type": "Existing Residential / Commercial / Industrial Premises",
        "uses_ev_tod_schedule": False,
        "charge_basis": "premises_specific",
    },
}

# Authoritative Time-of-Day (ToD) energy charge schedule (₹/kWh) for dedicated
# EV charging stations (HT Tariff V & LT Tariff VII, FY 2026-27).
# Intervals are half-open [start_hour, end_hour). The 22:00-06:00 interval
# crosses midnight (start_hour > end_hour).
TNPDCL_EV_TOD_SCHEDULE: Tuple[Dict[str, Any], ...] = (
    {
        "start_hour": 6.0,
        "end_hour": 9.0,
        "time_range": "06:00–09:00",
        "rate_inr_per_kwh": 9.75,
        "grid_condition": "PEAK",
        "period_name": "Morning Peak",
    },
    {
        "start_hour": 9.0,
        "end_hour": 16.0,
        "time_range": "09:00–16:00",
        "rate_inr_per_kwh": 6.50,
        "grid_condition": "OFFPEAK",
        "period_name": "Solar Off-Peak",
    },
    {
        "start_hour": 16.0,
        "end_hour": 18.0,
        "time_range": "16:00–18:00",
        "rate_inr_per_kwh": 8.10,
        "grid_condition": "NORMAL",
        "period_name": "Afternoon Normal",
    },
    {
        "start_hour": 18.0,
        "end_hour": 22.0,
        "time_range": "18:00–22:00",
        "rate_inr_per_kwh": 9.75,
        "grid_condition": "PEAK",
        "period_name": "Evening Peak",
    },
    {
        "start_hour": 22.0,
        "end_hour": 6.0,
        "time_range": "22:00–06:00",
        "rate_inr_per_kwh": 8.10,
        "grid_condition": "NORMAL",
        "period_name": "Night Normal (Cross-Midnight)",
    },
)


def _parse_timestamp_to_hour(timestamp: Union[float, int, str, datetime, dt_time]) -> float:
    """Convert a numeric hour, 'HH:MM[:SS]' string, or datetime/time into hour of day."""
    if isinstance(timestamp, datetime):
        return (
            timestamp.hour
            + timestamp.minute / 60.0
            + timestamp.second / 3600.0
            + timestamp.microsecond / 3_600_000_000.0
        )
    if isinstance(timestamp, dt_time):
        return (
            timestamp.hour
            + timestamp.minute / 60.0
            + timestamp.second / 3600.0
            + timestamp.microsecond / 3_600_000_000.0
        )
    if isinstance(timestamp, str):
        parts = timestamp.strip().split(":")
        if len(parts) not in (2, 3):
            raise ValueError(f"Invalid time string '{timestamp}'. Expected 'HH:MM' or 'HH:MM:SS'.")
        hh = int(parts[0])
        mm = int(parts[1])
        ss = float(parts[2]) if len(parts) == 3 else 0.0
        if not (0 <= mm < 60) or not (0.0 <= ss < 60.0):
            raise ValueError(f"Invalid minute/second in timestamp '{timestamp}'.")
        if hh == 24 and mm == 0 and ss == 0.0:
            return 24.0
        if not (0 <= hh < 24):
            raise ValueError(f"Hour out of [0, 23] range in timestamp '{timestamp}'.")
        return hh + mm / 60.0 + ss / 3600.0
    if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
        val = float(timestamp)
        if not math.isfinite(val):
            raise ValueError(f"Timestamp must be finite, got {timestamp}.")
        return val
    raise TypeError(f"Unsupported timestamp type: {type(timestamp).__name__}")


def get_tod_slot(
    timestamp: Union[float, int, str, datetime, dt_time],
    tod_schedule: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Return the authoritative TNPDCL EV ToD tariff slot dictionary for a timestamp.

    Handles exact interval boundaries, fractional hours, and midnight crossover
    (22:00-06:00). Adding a 1e-9 hour (~3.6 microsecond) epsilon avoids IEEE-754
    drift at exact boundary multiples while preserving sub-millisecond pre-boundary
    timestamps such as 05:59:59.
    """
    schedule = TNPDCL_EV_TOD_SCHEDULE if tod_schedule is None else tod_schedule
    hour_val = _parse_timestamp_to_hour(timestamp)
    h_eff = (hour_val % 24.0 + 1e-9) % 24.0

    for slot in schedule:
        start = float(slot["start_hour"])
        end = float(slot["end_hour"])
        if start < end:
            if start <= h_eff < end:
                return slot
        else:
            # Cross-midnight interval (e.g. 22:00 to 06:00)
            if h_eff >= start or h_eff < end:
                return slot
    raise ValueError(f"No ToD tariff slot matched timestamp {timestamp!r} (hour={hour_val}).")


def get_tod_import_tariff(
    timestamp: Union[float, int, str, datetime, dt_time],
    tod_schedule: Optional[Sequence[Dict[str, Any]]] = None,
) -> float:
    """Return the applicable TNPDCL import energy tariff (₹/kWh) for timestamp."""
    return float(get_tod_slot(timestamp, tod_schedule=tod_schedule)["rate_inr_per_kwh"])


def get_tod_schedule_table(
    tod_schedule: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Build the chronological 00:00-24:00 ToD schedule table directly from the
    authoritative ToD lookup so display tables never duplicate tariff data.
    """
    windows = (
        ("00:00–06:00", 0.0),
        ("06:00–09:00", 6.0),
        ("09:00–16:00", 9.0),
        ("16:00–18:00", 16.0),
        ("18:00–22:00", 18.0),
        ("22:00–24:00", 22.0),
    )
    rows: List[Dict[str, Any]] = []
    for window_label, rep_hour in windows:
        slot = get_tod_slot(rep_hour, tod_schedule=tod_schedule)
        rows.append({
            "time_interval": window_label,
            "rate_inr_per_kwh": float(slot["rate_inr_per_kwh"]),
            "grid_condition": slot["grid_condition"],
            "period_name": slot["period_name"],
        })
    return rows


# IMPORTANT: TNERC T.O. No. 7 of 2026 establishes EV charging import energy charges
# ONLY. It does NOT establish a V2G export compensation rate or P2P settlement price.
# TARIFF_EXPORT and V2G_REVENUE below are retained from the existing project as
# separately configurable MODEL ASSUMPTIONS (NOT official TNPDCL tariffs).
V2G_EXPORT_ASSUMPTION_NOTE: str = (
    "Model assumption (retained configurable placeholder): TNERC T.O. No. 7 of 2026 "
    "does not establish a V2G export compensation rate or P2P settlement price."
)

# Tier-indexed summary derived from TNPDCL_EV_TOD_SCHEDULE plus retained V2G assumption
TARIFF: Dict[str, float] = {
    "OFFPEAK": get_tod_import_tariff(9.0),
    "NORMAL": get_tod_import_tariff(0.0),
    "PEAK": get_tod_import_tariff(6.0),
    "V2G_REVENUE": 0.30,  # Model assumption (₹/kWh), NOT an official TNPDCL rate
}

# Separately configurable export compensation assumption (₹/kWh) by period.
# Kept strictly below import tariffs and separate from TNPDCL import rates.
TARIFF_EXPORT: Dict[str, float] = {
    "OFFPEAK": 0.10,
    "NORMAL": 0.16,
    "PEAK": TARIFF["V2G_REVENUE"],
}

# Default 24-hour grid condition profile (hour 0..23) derived from TNPDCL_EV_TOD_SCHEDULE
DEFAULT_HOURLY_GRID_PROFILE: List[str] = [
    get_tod_slot(h)["grid_condition"] for h in range(24)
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
    tariff_category: str = DEFAULT_TARIFF_CATEGORY
    premises_flat_tariff_inr_per_kwh: Optional[float] = None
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
        if self.tariff_category not in TARIFF_CATEGORIES:
            raise ValueError(
                f"Unsupported tariff_category '{self.tariff_category}'. "
                f"Must be one of {sorted(TARIFF_CATEGORIES)}."
            )
        if self.premises_flat_tariff_inr_per_kwh is not None and self.premises_flat_tariff_inr_per_kwh < 0:
            raise ValueError("premises_flat_tariff_inr_per_kwh must be >= 0.")
        if self.p2p_internal_price_per_kwh is not None and self.p2p_internal_price_per_kwh < 0:
            raise ValueError("p2p_internal_price_per_kwh must be >= 0.")
        if (
            self.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES
            and self.buy_tariffs is None
            and self.premises_flat_tariff_inr_per_kwh is None
        ):
            raise ValueError(
                "EXISTING_PREMISES tariff category requires explicit buy_tariffs or "
                "premises_flat_tariff_inr_per_kwh (TNERC T.O. No. 7 of 2026 Sections 3.1.7.3 & 3.2.18.3; "
                "dedicated EV charging station ToD rates are not applied automatically)."
            )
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
    tod_schedule: Optional[Sequence[Dict[str, Any]]] = None,
) -> tuple[List[float], List[float]]:
    """
    Build time-indexed buy (official TNPDCL ToD ₹/kWh) and sell (model-assumed
    export compensation ₹/kWh) arrays for the simulation horizon.

    Note: Export tariffs remain strictly separate from import tariffs and use
    TARIFF_EXPORT (model assumption), never the TNPDCL import rate.
    """
    buy: List[float] = []
    sell: List[float] = []
    for t in range(horizon_steps):
        sim_hour = start_hour + t * time_step_hours
        slot = get_tod_slot(sim_hour, tod_schedule=tod_schedule)
        cond = slot["grid_condition"]
        if t == 0 and current_grid_condition in TARIFF_EXPORT:
            cond = current_grid_condition
            buy_rate = TARIFF.get(cond, float(slot["rate_inr_per_kwh"]))
        else:
            buy_rate = float(slot["rate_inr_per_kwh"])
        buy.append(buy_rate)
        sell.append(float(TARIFF_EXPORT.get(cond, TARIFF["V2G_REVENUE"])))
    return buy, sell


def build_tariffs_for_config(
    config: SystemConfig,
    tod_schedule: Optional[Sequence[Dict[str, Any]]] = None,
) -> tuple[List[float], List[float]]:
    """
    Resolve effective buy and sell tariff arrays (₹/kWh) for a validated SystemConfig.
    """
    def_buy, def_sell = build_default_tariffs(
        horizon_steps=config.horizon_steps,
        time_step_hours=config.time_step_hours,
        start_hour=config.start_hour,
        tod_schedule=tod_schedule,
    )
    if config.buy_tariffs is not None:
        buy = list(config.buy_tariffs)
    elif config.tariff_category == TARIFF_CATEGORY_EXISTING_PREMISES:
        if config.premises_flat_tariff_inr_per_kwh is None:
            raise ValueError(
                "EXISTING_PREMISES requires explicit buy_tariffs or premises_flat_tariff_inr_per_kwh."
            )
        buy = [float(config.premises_flat_tariff_inr_per_kwh)] * config.horizon_steps
    else:
        buy = def_buy

    sell = list(config.sell_tariffs) if config.sell_tariffs is not None else def_sell
    return buy, sell


def calculate_monthly_fixed_or_demand_charge(
    tariff_category: str,
    contracted_or_peak_kw: float,
    power_factor: float = 1.0,
) -> Dict[str, Any]:
    """
    Compute the monthly fixed (LT Tariff VII) or demand (HT Tariff V) charge
    separately from hourly MILP energy charges.

    These monthly demand/fixed charges are NOT included in the hourly MILP
    energy objective (Σ π_buy,t * P_import,t * Δt).
    """
    if contracted_or_peak_kw < 0:
        raise ValueError("contracted_or_peak_kw must be >= 0.")
    if not (0.0 < power_factor <= 1.0):
        raise ValueError("power_factor must be in (0, 1].")
    if tariff_category not in TARIFF_CATEGORIES:
        raise ValueError(f"Unsupported tariff_category '{tariff_category}'.")

    cat = TARIFF_CATEGORIES[tariff_category]
    if tariff_category == TARIFF_CATEGORY_LT_VII:
        for slab in cat["fixed_charge_slabs_inr_per_kw_month"]:
            max_kw = slab["max_kw"]
            if max_kw is None or contracted_or_peak_kw <= max_kw:
                rate = float(slab["rate_inr_per_kw_month"])
                return {
                    "tariff_category": tariff_category,
                    "charge_type": "Fixed Charge (LT)",
                    "slab_label": slab["label"],
                    "billing_units": float(contracted_or_peak_kw),
                    "unit_label": "kW",
                    "rate_inr_per_unit_month": rate,
                    "monthly_charge_inr": float(contracted_or_peak_kw * rate),
                    "section": cat["section"],
                }
    if tariff_category == TARIFF_CATEGORY_HT_V:
        demand_kva = contracted_or_peak_kw / power_factor
        rate = float(cat["demand_charge_inr_per_kva_month"])
        return {
            "tariff_category": tariff_category,
            "charge_type": "Demand Charge (HT)",
            "slab_label": "All HT EV Stations",
            "billing_units": float(demand_kva),
            "unit_label": "kVA",
            "rate_inr_per_unit_month": rate,
            "monthly_charge_inr": float(demand_kva * rate),
            "section": cat["section"],
        }
    return {
        "tariff_category": tariff_category,
        "charge_type": "Premises-Specific Fixed/Demand Charge",
        "slab_label": "Determined by applicable premises tariff",
        "billing_units": float(contracted_or_peak_kw),
        "unit_label": "kW",
        "rate_inr_per_unit_month": 0.0,
        "monthly_charge_inr": 0.0,
        "section": cat["section"],
    }
