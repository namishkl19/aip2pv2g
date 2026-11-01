import time
from hardware.data_models import HardwareState, EVState

class ArduinoProtocol:
    """
    Handles formatting and parsing of serial messages to/from the Arduino.
    """

    @staticmethod
    def parse_state_message(message: str, current_state: HardwareState) -> bool:
        """
        Parses a STATE message from Arduino and updates current_state.
        Format:
        STATE,EV1SOC,EV2SOC,EV1V,EV1I,EV1P,EV2V,EV2I,EV2P,MODE,GRID,EV1EVENT,EV2EVENT,EV1CMD,EV2CMD,P2P,V2G
        Returns True if successful, False otherwise.
        """
        parts = message.strip().split(',')
        if len(parts) < 17 or parts[0] != "STATE":
            return False
            
        try:
            current_state.raw_packet = message
            current_state.last_update = time.time()
            
            # EV1 metrics
            current_state.ev1.soc = float(parts[1])
            current_state.ev1.voltage = float(parts[3])
            current_state.ev1.current = float(parts[4])
            current_state.ev1.power = float(parts[5])
            
            # EV2 metrics
            current_state.ev2.soc = float(parts[2])
            current_state.ev2.voltage = float(parts[6])
            current_state.ev2.current = float(parts[7])
            current_state.ev2.power = float(parts[8])
            
            # System Status
            current_state.mode = parts[9]
            current_state.grid_condition = parts[10]
            current_state.ev1.event = parts[11]
            current_state.ev2.event = parts[12]
            current_state.ev1.command = parts[13]
            current_state.ev2.command = parts[14]
            current_state.p2p_active = bool(int(parts[15]))
            current_state.v2g_active = bool(int(parts[16]))
            
            return True
            
        except (ValueError, IndexError):
            return False

    @staticmethod
    def format_reset() -> str:
        return "RESET\n"

    @staticmethod
    def format_safe() -> str:
        return "SAFE\n"

    @staticmethod
    def format_grid(condition: str) -> str:
        return f"GRID,{condition}\n"

    @staticmethod
    def format_mode(mode: str) -> str:
        return f"MODE,{mode}\n"

    @staticmethod
    def format_event(ev: str, event_type: str) -> str:
        return f"EVENT,{ev},{event_type}\n"

    @staticmethod
    def format_connect(ev: str) -> str:
        return f"CONNECT,{ev}\n"

    @staticmethod
    def format_disconnect(ev: str) -> str:
        return f"DISCONNECT,{ev}\n"

    @staticmethod
    def format_decision(mode: str, ev1_cmd: str, ev2_cmd: str) -> str:
        return f"DECISION,{mode},{ev1_cmd},{ev2_cmd}\n"
