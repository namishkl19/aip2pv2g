import serial
import serial.tools.list_ports
import threading
import time
from typing import List, Optional, Callable
from hardware.data_models import HardwareState
from hardware.arduino_protocol import ArduinoProtocol

class SerialManager:
    def __init__(self, baudrate: int = 115200):
        self.baudrate = baudrate
        self.serial_conn: Optional[serial.Serial] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self.current_state = HardwareState.default()
        self._command_queue = []
        self._queue_lock = threading.Lock()

    @staticmethod
    def get_available_ports() -> List[str]:
        return [port.device for port in serial.tools.list_ports.comports()]

    def connect(self, port: str) -> bool:
        if self.serial_conn and self.serial_conn.is_open:
            self.disconnect()
        try:
            self.serial_conn = serial.Serial(port, self.baudrate, timeout=1)
            # Wait for Arduino to reboot after serial connection (DTR toggle)
            time.sleep(2)
            self.serial_conn.reset_input_buffer()
            self._running = True
            self.current_state.connected = True
            self._thread = threading.Thread(target=self._read_loop, daemon=True)
            self._thread.start()
            return True
        except serial.SerialException as e:
            print(f"Failed to connect: {e}")
            self.current_state.connected = False
            return False

    def disconnect(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
        if self.serial_conn and self.serial_conn.is_open:
            self.serial_conn.close()
        self.current_state.connected = False

    def send_command(self, cmd: str):
        with self._queue_lock:
            self._command_queue.append(cmd)

    def _read_loop(self):
        while self._running and self.serial_conn and self.serial_conn.is_open:
            try:
                # Send queued commands
                cmds_to_send = []
                with self._queue_lock:
                    if self._command_queue:
                        cmds_to_send = list(self._command_queue)
                        self._command_queue.clear()
                
                for cmd in cmds_to_send:
                    self.serial_conn.write(cmd.encode('utf-8'))
                    time.sleep(0.05) # small delay between commands

                # Read incoming lines
                if self.serial_conn.in_waiting > 0:
                    line = self.serial_conn.readline().decode('utf-8', errors='ignore').strip()
                    if line:
                        with self._state_lock:
                            ArduinoProtocol.parse_state_message(line, self.current_state)
                else:
                    time.sleep(0.01)
            except Exception as e:
                print(f"Serial read loop exception: {e}")
                self._running = False
                self.current_state.connected = False
                break

    def get_state_copy(self) -> HardwareState:
        with self._state_lock:
            # We could do a deepcopy, but creating a new instance is fine for now
            # Actually, using dataclasses.replace or copying individual fields is safer
            import copy
            return copy.deepcopy(self.current_state)
