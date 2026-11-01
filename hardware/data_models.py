from dataclasses import dataclass
from typing import Optional, Dict, Any

@dataclass
class EVState:
    soc: float = 0.0
    voltage: float = 0.0
    current: float = 0.0
    power: float = 0.0
    energy: float = 0.0  # Cumulative energy in Wh
    event: str = "NORMAL"
    command: str = "OFF"
    
@dataclass
class HardwareState:
    ev1: EVState
    ev2: EVState
    mode: str = "NORMAL"
    grid_condition: str = "NORMAL"
    p2p_active: bool = False
    v2g_active: bool = False
    connected: bool = False
    last_update: float = 0.0 # timestamp
    raw_packet: str = ""

    @classmethod
    def default(cls):
        return cls(
            ev1=EVState(),
            ev2=EVState()
        )
