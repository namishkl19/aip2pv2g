"""
Structured CSV data logger with fixed column schema, configurable interval,
and safe recovery for legacy malformed EMS log files.
"""

from collections import deque
import csv
import os
import time
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd

from config.config import LOG_FILE_PATH, LOGGING_INTERVAL, MAX_LOG_HISTORY
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import OptimizationResult


LOG_COLUMNS: List[str] = [
    "timestamp",
    "operating_mode",
    "hardware_mode",
    "ev1_soc",
    "ev1_voltage",
    "ev1_current",
    "ev1_power_w",
    "ev1_energy_wh",
    "ev1_command",
    "ev1_event",
    "ev2_soc",
    "ev2_voltage",
    "ev2_current",
    "ev2_power_w",
    "ev2_energy_wh",
    "ev2_command",
    "ev2_event",
    "grid_condition",
    "p2p_active",
    "v2g_active",
    "optimizer_status",
    "ev1_requested_power_kw",
    "ev2_requested_power_kw",
    "commanded_mode",
    "hardware_ack_status",
    "grid_import_kwh",
    "grid_export_kwh",
    "p2p_energy_kwh",
    "tariff_category",
    "import_tariff_inr_per_kwh",
    "grid_import_cost_inr",
    "grid_export_revenue_inr",
    "p2p_settlement_inr",
    "operating_cost",
    "validation_passed",
    "emergency_active",
    "fault_code",
]

LEGACY_13_COLUMNS: List[str] = [
    "timestamp",
    "ev1_soc",
    "ev1_power",
    "ev1_current",
    "ev1_energy",
    "ev2_soc",
    "ev2_power",
    "ev2_current",
    "ev2_energy",
    "mode",
    "p2p",
    "v2g",
    "grid",
]


def recover_legacy_csv(file_path: str) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    Safely inspect and recover a legacy EMS CSV file (such as the supplied
    ems_log.csv where 13-column rows and 14-column rows with appended opt_cost
    were mixed under a 13-column header) without discarding existing records.

    Returns:
        (recovered_dataframe, diagnostics_dict)
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Log file not found: {file_path}")

    with open(file_path, "r", newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        raw_rows = [row for row in reader if row]

    if not raw_rows:
        return pd.DataFrame(columns=LOG_COLUMNS), {"total_rows": 0, "recovered_rows": 0, "unrecoverable_rows": 0}

    header = raw_rows[0]
    data_rows = raw_rows[1:]

    # If the file already uses the current uniform schema, parse directly with pandas
    if header == LOG_COLUMNS:
        df = pd.read_csv(file_path)
        return df, {
            "format": "current_schema",
            "total_rows": len(df),
            "recovered_rows": len(df),
            "unrecoverable_rows": 0,
        }

    # Legacy 13-column header with mixed 13-col and 14-col (trailing opt_cost) rows
    recovered: List[Dict[str, Any]] = []
    unrecoverable = 0
    row_13 = 0
    row_14 = 0

    for row in data_rows:
        if header == LEGACY_13_COLUMNS and len(row) in (13, 14):
            if len(row) == 13:
                row_13 += 1
                opt_cost = None
            else:
                row_14 += 1
                try:
                    opt_cost = float(row[13])
                except ValueError:
                    unrecoverable += 1
                    continue

            try:
                recovered.append({
                    "timestamp": float(row[0]),
                    "ev1_soc": float(row[1]),
                    "ev1_power": float(row[2]),
                    "ev1_current": float(row[3]),
                    "ev1_energy": float(row[4]),
                    "ev2_soc": float(row[5]),
                    "ev2_power": float(row[6]),
                    "ev2_current": float(row[7]),
                    "ev2_energy": float(row[8]),
                    "mode": row[9],
                    "p2p": row[10] == "True",
                    "v2g": row[11] == "True",
                    "grid": row[12],
                    "opt_cost": opt_cost,
                })
            except ValueError:
                unrecoverable += 1
        else:
            unrecoverable += 1

    df = pd.DataFrame(recovered)
    return df, {
        "format": "legacy_mixed_13_14",
        "total_rows": len(data_rows),
        "rows_13_col": row_13,
        "rows_14_col": row_14,
        "recovered_rows": len(recovered),
        "unrecoverable_rows": unrecoverable,
    }


class DataLogger:
    """
    Fixed-schema CSV logger for telemetry, optimization outputs, and safety states.
    """

    def __init__(
        self,
        log_file: str = LOG_FILE_PATH,
        max_history: int = MAX_LOG_HISTORY,
        logging_interval_s: float = LOGGING_INTERVAL,
    ):
        self.history: deque = deque(maxlen=max_history)
        self.logging_interval_s = float(logging_interval_s)
        self._last_log_ts: float = 0.0
        self.log_file = self._resolve_schema_safe_path(log_file)
        self.headers_written = self._check_existing_header(self.log_file)

    @staticmethod
    def _check_existing_header(path: str) -> bool:
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return False
        with open(path, "r", newline="", encoding="utf-8") as fh:
            first_line = fh.readline().strip().split(",")
        return first_line == LOG_COLUMNS

    @staticmethod
    def _resolve_schema_safe_path(requested_path: str) -> str:
        """
        Never overwrite or append mismatched columns to an existing file that
        uses an older/different header (preserving historical experimental records).
        """
        if os.path.exists(requested_path) and os.path.getsize(requested_path) > 0:
            with open(requested_path, "r", newline="", encoding="utf-8") as fh:
                existing_header = fh.readline().strip().split(",")
            if existing_header != LOG_COLUMNS:
                base, ext = os.path.splitext(requested_path)
                return f"{base}_v2{ext or '.csv'}"
        return requested_path

    def log_state(
        self,
        state: HardwareState,
        opt_result: Optional[OptimizationResult] = None,
        commanded_mode: str = "",
        force: bool = False,
        timestamp: Optional[float] = None,
        current_import_tariff_inr_per_kwh: Optional[float] = None,
        tariff_category: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Log a fixed-schema record to memory and CSV if logging_interval_s has
        elapsed (or force=True).
        """
        t = time.time() if timestamp is None else float(timestamp)
        if not force and self._last_log_ts > 0.0 and (t - self._last_log_ts) < self.logging_interval_s:
            return None

        self._last_log_ts = t

        record: Dict[str, Any] = {
            "timestamp": t,
            "operating_mode": state.mode,
            "hardware_mode": not state.is_simulation,
            "ev1_soc": state.ev1.soc,
            "ev1_voltage": state.ev1.voltage,
            "ev1_current": state.ev1.current,
            "ev1_power_w": state.ev1.power,
            "ev1_energy_wh": state.ev1.energy,
            "ev1_command": state.ev1.command,
            "ev1_event": state.ev1.event,
            "ev2_soc": state.ev2.soc,
            "ev2_voltage": state.ev2.voltage,
            "ev2_current": state.ev2.current,
            "ev2_power_w": state.ev2.power,
            "ev2_energy_wh": state.ev2.energy,
            "ev2_command": state.ev2.command,
            "ev2_event": state.ev2.event,
            "grid_condition": state.grid_condition,
            "p2p_active": state.p2p_active,
            "v2g_active": state.v2g_active,
            "optimizer_status": opt_result.status if opt_result else None,
            "ev1_requested_power_kw": opt_result.ev1_requested_power_kw if opt_result else None,
            "ev2_requested_power_kw": opt_result.ev2_requested_power_kw if opt_result else None,
            "commanded_mode": commanded_mode or state.mode,
            "hardware_ack_status": state.last_ack_status,
            "grid_import_kwh": opt_result.grid_import_kwh if opt_result else None,
            "grid_export_kwh": opt_result.grid_export_kwh if opt_result else None,
            "p2p_energy_kwh": opt_result.p2p_energy_supplied_kwh if opt_result else None,
            "tariff_category": (
                tariff_category
                if tariff_category is not None
                else (opt_result.tariff_category if opt_result else None)
            ),
            "import_tariff_inr_per_kwh": (
                current_import_tariff_inr_per_kwh
                if current_import_tariff_inr_per_kwh is not None
                else (opt_result.buy_tariffs[0] if opt_result and opt_result.buy_tariffs else None)
            ),
            "grid_import_cost_inr": opt_result.grid_import_cost if opt_result else None,
            "grid_export_revenue_inr": opt_result.grid_export_revenue if opt_result else None,
            "p2p_settlement_inr": opt_result.p2p_settlement_amount if opt_result else None,
            "operating_cost": opt_result.estimated_cost if opt_result else None,
            "validation_passed": opt_result.validation_passed if opt_result else None,
            "emergency_active": state.emergency_active,
            "fault_code": state.fault_code,
        }

        self.history.append(record)

        file_exists = os.path.exists(self.log_file) and os.path.getsize(self.log_file) > 0
        with open(self.log_file, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=LOG_COLUMNS)
            if not self.headers_written and not file_exists:
                writer.writeheader()
                self.headers_written = True
            writer.writerow({col: ("" if record[col] is None else record[col]) for col in LOG_COLUMNS})

        return record

    def get_history_df(self) -> pd.DataFrame:
        if not self.history:
            return pd.DataFrame(columns=LOG_COLUMNS)
        return pd.DataFrame(list(self.history), columns=LOG_COLUMNS)
