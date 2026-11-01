import threading
import time
import random
from hardware.data_models import HardwareState
from hardware.arduino_protocol import ArduinoProtocol

class SimulationEngine:
    def __init__(self):
        self._running = False
        self._thread = None
        self._state_lock = threading.Lock()
        self.current_state = HardwareState.default()
        self.current_state.connected = True # Sim is always "connected"
        
        # Init sim values
        self.current_state.ev1.soc = 50.0
        self.current_state.ev2.soc = 50.0
        self.current_state.ev1.voltage = 12.0
        self.current_state.ev2.voltage = 12.0
        self.current_state.mode = "NORMAL"
        self.current_state.grid_condition = "NORMAL"

    def start(self):
        if not self._running:
            self._running = True
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)

    def send_command(self, cmd: str):
        # Process simulated command
        parts = cmd.strip().split(',')
        with self._state_lock:
            if parts[0] == "MODE" and len(parts) > 1:
                self.current_state.mode = parts[1]
                if parts[1] == "P2P":
                    self.current_state.p2p_active = True
                    self.current_state.v2g_active = False
                elif parts[1] == "V2G":
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = True
                else:
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = False
            elif parts[0] == "GRID" and len(parts) > 1:
                self.current_state.grid_condition = parts[1]
            elif parts[0] == "EVENT" and len(parts) > 2:
                if parts[1] == "EV1":
                    self.current_state.ev1.event = parts[2]
                elif parts[1] == "EV2":
                    self.current_state.ev2.event = parts[2]
            elif parts[0] == "DECISION" and len(parts) > 3:
                # DECISION,mode,ev1_cmd,ev2_cmd
                mode = parts[1]
                self.current_state.ev1.command = parts[2]
                self.current_state.ev2.command = parts[3]
                self.current_state.mode = mode
                if mode == "P2P":
                    self.current_state.p2p_active = True
                    self.current_state.v2g_active = False
                elif mode == "V2G":
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = True
                else:
                    self.current_state.p2p_active = False
                    self.current_state.v2g_active = False

    def get_state_copy(self) -> HardwareState:
        import copy
        with self._state_lock:
            return copy.deepcopy(self.current_state)

    def _loop(self):
        while self._running:
            with self._state_lock:
                self.current_state.last_update = time.time()
                
                # Simulate power based on commands
                def sim_ev(ev, cmd):
                    if cmd == "CHARGE":
                        ev.current = 1.0 + random.uniform(-0.1, 0.1)
                        ev.soc += 0.05
                    elif cmd == "DISCHARGE" or cmd == "SOURCE":
                        ev.current = -1.0 + random.uniform(-0.1, 0.1)
                        ev.soc -= 0.05
                    else:
                        ev.current = 0.0 + random.uniform(-0.01, 0.01)
                    ev.power = ev.voltage * ev.current
                    # Keep SOC in bounds
                    ev.soc = max(0.0, min(100.0, ev.soc))

                sim_ev(self.current_state.ev1, self.current_state.ev1.command)
                sim_ev(self.current_state.ev2, self.current_state.ev2.command)

                # Generate a mock packet string
                # STATE,EV1SOC,EV2SOC,EV1V,EV1I,EV1P,EV2V,EV2I,EV2P,MODE,GRID,EV1EVENT,EV2EVENT,EV1CMD,EV2CMD,P2P,V2G
                self.current_state.raw_packet = (
                    f"STATE,{self.current_state.ev1.soc:.1f},{self.current_state.ev2.soc:.1f},"
                    f"{self.current_state.ev1.voltage:.2f},{self.current_state.ev1.current:.3f},{self.current_state.ev1.power:.2f},"
                    f"{self.current_state.ev2.voltage:.2f},{self.current_state.ev2.current:.3f},{self.current_state.ev2.power:.2f},"
                    f"{self.current_state.mode},{self.current_state.grid_condition},"
                    f"{self.current_state.ev1.event},{self.current_state.ev2.event},"
                    f"{self.current_state.ev1.command},{self.current_state.ev2.command},"
                    f"{int(self.current_state.p2p_active)},{int(self.current_state.v2g_active)}"
                )

            time.sleep(1.0)

