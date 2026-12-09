"""
Arduino serial protocol formatter, validator, and telemetry/ACK parser.
"""

from dataclasses import dataclass
import math
import time
from typing import Optional

from hardware.data_models import HardwareState


VALID_MODES = {"NORMAL", "P2P", "V2G"}
VALID_GRID_CONDITIONS = {"OFFPEAK", "NORMAL", "PEAK"}
VALID_EVENTS = {"NORMAL", "LATE", "EARLY"}
VALID_EV_COMMANDS = {"OFF", "CHARGE", "DISCHARGE", "SOURCE", "SAFE"}
VALID_EV_IDS = {"EV1", "EV2"}


@dataclass
class ParsedMessage:
    """Structured representation of an incoming serial message from Arduino."""
    msg_type: str  # STATE, ACK, NACK, EMERGENCY, FAULT, READY, INA1, INA2, MODE, EVENT, UNKNOWN
    verb: str = ""
    detail: str = ""
    raw: str = ""


def _parse_finite_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite float '{token}'")
    return val


class ArduinoProtocol:
    """Handles validated formatting and parsing of serial messages to/from Arduino."""

    @staticmethod
    def parse_message(message: str, current_state: HardwareState) -> ParsedMessage:
        """
        Parse any incoming serial line from Arduino and update current_state.
        """
        cleaned = message.strip()
        if not cleaned:
            return ParsedMessage(msg_type="UNKNOWN", raw=message)

        parts = cleaned.split(",")
        head = parts[0]

        if head == "STATE":
            ok = ArduinoProtocol.parse_state_message(cleaned, current_state)
            return ParsedMessage(
                msg_type="STATE" if ok else "INVALID_STATE",
                verb="STATE",
                detail="" if ok else "Malformed STATE packet",
                raw=cleaned,
            )

        if head == "ACK" and len(parts) >= 2:
            verb = parts[1]
            detail = ",".join(parts[2:]) if len(parts) > 2 else ""
            current_state.last_ack_status = "ACCEPTED"
            current_state.last_ack_message = cleaned
            return ParsedMessage(msg_type="ACK", verb=verb, detail=detail, raw=cleaned)

        if head == "NACK" and len(parts) >= 2:
            verb = parts[1]
            detail = ",".join(parts[2:]) if len(parts) > 2 else "REJECTED"
            current_state.last_ack_status = "REJECTED"
            current_state.last_ack_message = cleaned
            return ParsedMessage(msg_type="NACK", verb=verb, detail=detail, raw=cleaned)

        if head == "EMERGENCY":
            status = parts[1] if len(parts) > 1 else "ACTIVE"
            if status == "ACTIVE":
                current_state.emergency_active = True
                current_state.p2p_active = False
                current_state.v2g_active = False
                current_state.ev1.command = "SAFE"
                current_state.ev2.command = "SAFE"
                if len(parts) > 2:
                    current_state.fault_code = parts[2]
            elif status.startswith("CLEARED"):
                current_state.emergency_active = False
                current_state.comm_watchdog_fault = False
                current_state.fault_code = "NONE"
            return ParsedMessage(msg_type="EMERGENCY", verb=status, detail=",".join(parts[2:]), raw=cleaned)

        if head == "FAULT" and len(parts) >= 2:
            fault = parts[1]
            current_state.fault_code = fault
            if "WATCHDOG" in fault:
                current_state.comm_watchdog_fault = True
            return ParsedMessage(msg_type="FAULT", verb=fault, raw=cleaned)

        if head == "INA1" and len(parts) >= 2:
            ok = parts[1] == "OK"
            current_state.ina1_ok = ok
            current_state.ev1.sensor_healthy = ok
            return ParsedMessage(msg_type="INA1", verb=parts[1], raw=cleaned)

        if head == "INA2" and len(parts) >= 2:
            ok = parts[1] == "OK"
            current_state.ina2_ok = ok
            current_state.ev2.sensor_healthy = ok
            return ParsedMessage(msg_type="INA2", verb=parts[1], raw=cleaned)

        if head == "READY":
            return ParsedMessage(msg_type="READY", verb=parts[1] if len(parts) > 1 else "", raw=cleaned)

        if head == "MODE" and len(parts) >= 2 and parts[1] in VALID_MODES:
            current_state.mode = parts[1]
            return ParsedMessage(msg_type="MODE", verb=parts[1], raw=cleaned)

        if head == "EVENT" and len(parts) >= 3:
            if parts[1] == "EV1" and parts[2] in VALID_EVENTS:
                current_state.ev1.event = parts[2]
            elif parts[1] == "EV2" and parts[2] in VALID_EVENTS:
                current_state.ev2.event = parts[2]
            return ParsedMessage(msg_type="EVENT", verb=parts[1], detail=parts[2], raw=cleaned)

        return ParsedMessage(msg_type="UNKNOWN", verb=head, raw=cleaned)

    @staticmethod
    def parse_state_message(message: str, current_state: HardwareState) -> bool:
        """
        Parse a STATE message from Arduino and update current_state.
        Supports 17-field legacy format and extended 21-field format:
        STATE,EV1SOC,EV2SOC,EV1V,EV1I,EV1P,EV2V,EV2I,EV2P,MODE,GRID,EV1EVENT,EV2EVENT,EV1CMD,EV2CMD,P2P,V2G[,EV1EWH,EV2EWH,EMERG,FAULT]
        """
        parts = message.strip().split(",")
        if len(parts) < 17 or parts[0] != "STATE":
            return False

        try:
            ev1_soc = _parse_finite_float(parts[1])
            ev2_soc = _parse_finite_float(parts[2])
            if not (0.0 <= ev1_soc <= 100.0) or not (0.0 <= ev2_soc <= 100.0):
                return False

            ev1_v = _parse_finite_float(parts[3])
            ev1_i = _parse_finite_float(parts[4])
            ev1_p = _parse_finite_float(parts[5])
            ev2_v = _parse_finite_float(parts[6])
            ev2_i = _parse_finite_float(parts[7])
            ev2_p = _parse_finite_float(parts[8])

            mode = parts[9]
            grid = parts[10]
            ev1_event = parts[11]
            ev2_event = parts[12]
            ev1_cmd = parts[13]
            ev2_cmd = parts[14]
            p2p = int(parts[15])
            v2g = int(parts[16])

            if mode not in VALID_MODES or grid not in VALID_GRID_CONDITIONS:
                return False
            if ev1_event not in VALID_EVENTS or ev2_event not in VALID_EVENTS:
                return False
            if ev1_cmd not in VALID_EV_COMMANDS or ev2_cmd not in VALID_EV_COMMANDS:
                return False
            if p2p not in (0, 1) or v2g not in (0, 1):
                return False

            ev1_e = _parse_finite_float(parts[17]) if len(parts) > 17 else current_state.ev1.energy
            ev2_e = _parse_finite_float(parts[18]) if len(parts) > 18 else current_state.ev2.energy
            emerg = bool(int(parts[19])) if len(parts) > 19 else (ev1_cmd == "SAFE" or ev2_cmd == "SAFE")
            fault = parts[20] if len(parts) > 20 else "NONE"

            current_state.raw_packet = message.strip()
            current_state.last_update = time.time()
            current_state.telemetry_stale = False

            current_state.ev1.soc = ev1_soc
            current_state.ev1.voltage = ev1_v
            current_state.ev1.current = ev1_i
            current_state.ev1.power = ev1_p
            current_state.ev1.energy = ev1_e

            current_state.ev2.soc = ev2_soc
            current_state.ev2.voltage = ev2_v
            current_state.ev2.current = ev2_i
            current_state.ev2.power = ev2_p
            current_state.ev2.energy = ev2_e

            current_state.mode = mode
            current_state.grid_condition = grid
            current_state.ev1.event = ev1_event
            current_state.ev2.event = ev2_event
            current_state.ev1.command = ev1_cmd
            current_state.ev2.command = ev2_cmd
            current_state.p2p_active = bool(p2p)
            current_state.v2g_active = bool(v2g)
            current_state.emergency_active = emerg
            current_state.fault_code = fault
            current_state.comm_watchdog_fault = ("WATCHDOG" in fault)
            return True

        except (ValueError, IndexError):
            return False

    @staticmethod
    def extract_command_verb(cmd: str) -> str:
        return cmd.strip().split(",")[0].upper() if cmd.strip() else ""

    @staticmethod
    def format_ping() -> str:
        return "PING\n"

    @staticmethod
    def format_reset() -> str:
        return "RESET\n"

    @staticmethod
    def format_safe() -> str:
        return "SAFE\n"

    @staticmethod
    def format_grid(condition: str) -> str:
        if condition not in VALID_GRID_CONDITIONS:
            raise ValueError(f"Invalid grid condition '{condition}'.")
        return f"GRID,{condition}\n"

    @staticmethod
    def format_mode(mode: str) -> str:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode '{mode}'.")
        return f"MODE,{mode}\n"

    @staticmethod
    def format_event(ev: str, event_type: str) -> str:
        if ev not in VALID_EV_IDS:
            raise ValueError(f"Invalid EV '{ev}'.")
        if event_type not in VALID_EVENTS:
            raise ValueError(f"Invalid event '{event_type}'.")
        return f"EVENT,{ev},{event_type}\n"

    @staticmethod
    def format_connect(ev: str) -> str:
        if ev not in VALID_EV_IDS:
            raise ValueError(f"Invalid EV '{ev}'.")
        return f"CONNECT,{ev}\n"

    @staticmethod
    def format_disconnect(ev: str) -> str:
        if ev not in VALID_EV_IDS:
            raise ValueError(f"Invalid EV '{ev}'.")
        return f"DISCONNECT,{ev}\n"

    @staticmethod
    def format_decision(mode: str, ev1_cmd: str, ev2_cmd: str) -> str:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode '{mode}'.")
        if ev1_cmd not in VALID_EV_COMMANDS or ev2_cmd not in VALID_EV_COMMANDS:
            raise ValueError(f"Invalid EV commands ({ev1_cmd}, {ev2_cmd}).")
        return f"DECISION,{mode},{ev1_cmd},{ev2_cmd}\n"
