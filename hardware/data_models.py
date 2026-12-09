"""
Data models for hardware telemetry, simulated EV states, and command tracking.
"""

from dataclasses import dataclass, field
from typing import Optional

from config.config import HW_BIDIRECTIONAL_CAPABLE


@dataclass
class EVState:
    """Instantaneous telemetry and control state for one EV channel."""
    soc: float = 0.0
    voltage: float = 0.0
    current: float = 0.0
    power: float = 0.0      # Instantaneous power in Watts (P = V * I)
    energy: float = 0.0     # Cumulative energy in Wh
    event: str = "NORMAL"
    command: str = "OFF"
    sensor_healthy: bool = True
    soc_source: str = "POTENTIOMETER_EMULATED"


@dataclass
class CommandRecord:
    """Lifecycle tracking record for a single command sent to hardware/simulation."""
    cmd_id: int
    raw_command: str
    command_verb: str
    status: str = "QUEUED"  # QUEUED, TRANSMITTED, ACCEPTED, REJECTED, TIMED_OUT, CANCELLED
    created_at: float = 0.0
    sent_at: Optional[float] = None
    ack_at: Optional[float] = None
    reason: str = ""
    priority: int = 10      # 0 = Emergency Stop (highest priority)


@dataclass
class HardwareState:
    """Aggregate hardware or simulation system state."""
    ev1: EVState
    ev2: EVState
    mode: str = "NORMAL"
    grid_condition: str = "NORMAL"
    p2p_active: bool = False
    v2g_active: bool = False
    connected: bool = False
    is_simulation: bool = False
    last_update: float = 0.0
    raw_packet: str = ""

    # Safety, sensor health, and acknowledgement status
    emergency_active: bool = False
    fault_code: str = "NONE"
    comm_watchdog_fault: bool = False
    telemetry_stale: bool = False
    ina1_ok: Optional[bool] = None
    ina2_ok: Optional[bool] = None
    hardware_bidirectional_capable: bool = HW_BIDIRECTIONAL_CAPABLE
    last_ack_status: str = "NONE"       # NONE, ACCEPTED, REJECTED, TIMED_OUT, TRANSMITTED
    last_ack_message: str = ""
    connection_error: str = ""

    @classmethod
    def default(cls) -> "HardwareState":
        return cls(
            ev1=EVState(),
            ev2=EVState(),
        )
