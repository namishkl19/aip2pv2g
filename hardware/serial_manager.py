"""
Thread-safe serial communication manager with priority queueing, command
acknowledgement tracking, timeout handling, stale-data detection, and
clean disconnect/reconnect semantics.
"""

from collections import deque
import copy
import threading
import time
from typing import Callable, Deque, List, Optional

try:
    import serial
    import serial.tools.list_ports
    PYSERIAL_AVAILABLE = True
except ImportError:  # pragma: no cover - environment dependent
    serial = None
    PYSERIAL_AVAILABLE = False

from config.config import (
    SERIAL_BAUD,
    SERIAL_COMMAND_TIMEOUT_S,
    SERIAL_RECONNECT_DELAY_S,
    SERIAL_TELEMETRY_STALE_S,
)
from hardware.arduino_protocol import ArduinoProtocol
from hardware.data_models import CommandRecord, HardwareState


class SerialManager:
    """Manages serial connection, telemetry parsing, and ACK-tracked commands."""

    def __init__(
        self,
        baudrate: int = SERIAL_BAUD,
        command_timeout_s: float = SERIAL_COMMAND_TIMEOUT_S,
        telemetry_stale_s: float = SERIAL_TELEMETRY_STALE_S,
        serial_factory: Optional[Callable] = None,
    ):
        self.baudrate = baudrate
        self.command_timeout_s = command_timeout_s
        self.telemetry_stale_s = telemetry_stale_s
        self._serial_factory = serial_factory

        self.serial_conn = None
        self._port: Optional[str] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None

        self._state_lock = threading.Lock()
        self._queue_lock = threading.Lock()

        self.current_state = HardwareState.default()
        self._command_queue: Deque[CommandRecord] = deque()
        self._inflight_command: Optional[CommandRecord] = None
        self._command_history: Deque[CommandRecord] = deque(maxlen=100)
        self._next_cmd_id = 1
        self._last_heartbeat_tx = 0.0

    @staticmethod
    def get_available_ports() -> List[str]:
        if not PYSERIAL_AVAILABLE:
            return []
        return [port.device for port in serial.tools.list_ports.comports()]

    def is_connected(self) -> bool:
        with self._state_lock:
            return bool(self.current_state.connected and self._running)

    def is_telemetry_stale(self, now: Optional[float] = None) -> bool:
        now_ts = time.time() if now is None else now
        with self._state_lock:
            if not self.current_state.connected:
                return True
            if self.current_state.last_update <= 0.0:
                return False
            stale = (now_ts - self.current_state.last_update) > self.telemetry_stale_s
            self.current_state.telemetry_stale = stale
            return stale

    def connect(self, port: str, wait_for_boot: bool = True) -> bool:
        """Open serial port, clear stale buffers/queues, and start reader thread."""
        if not port:
            with self._state_lock:
                self.current_state.connection_error = "No serial port specified."
            return False

        if self.serial_conn is not None and getattr(self.serial_conn, "is_open", False):
            self.disconnect()

        if self._serial_factory is None and not PYSERIAL_AVAILABLE:
            with self._state_lock:
                self.current_state.connected = False
                self.current_state.connection_error = "pyserial is not installed in this Python environment."
            return False

        try:
            factory = self._serial_factory if self._serial_factory is not None else serial.Serial
            self.serial_conn = factory(port, self.baudrate, timeout=0.2)
            self._port = port
            if wait_for_boot and self._serial_factory is None:
                time.sleep(SERIAL_RECONNECT_DELAY_S)
            if hasattr(self.serial_conn, "reset_input_buffer"):
                self.serial_conn.reset_input_buffer()

            self._clear_pending_commands(reason="Reset on new connection")
            with self._state_lock:
                self.current_state.connected = True
                self.current_state.is_simulation = False
                self.current_state.connection_error = ""
                self.current_state.last_ack_status = "NONE"
                self.current_state.last_ack_message = ""
                self.current_state.telemetry_stale = False
                self.current_state.last_update = time.time()

            self._last_heartbeat_tx = time.time()
            self._running = True
            self._thread = threading.Thread(target=self._read_loop, daemon=True)
            self._thread.start()
            return True
        except Exception as exc:
            with self._state_lock:
                self.current_state.connected = False
                self.current_state.connection_error = str(exc)
            return False

    def reconnect(self, wait_for_boot: bool = True) -> bool:
        """Reconnect to the last configured port without resending stale commands."""
        if not self._port:
            return False
        self.disconnect()
        return self.connect(self._port, wait_for_boot=wait_for_boot)

    def disconnect(self) -> None:
        """Stop reader thread, close serial port, and cancel all pending commands."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

        if self.serial_conn and getattr(self.serial_conn, "is_open", False):
            try:
                self.serial_conn.close()
            except Exception:
                pass
        self.serial_conn = None

        self._clear_pending_commands(reason="Disconnected before acknowledgement")
        with self._state_lock:
            self.current_state.connected = False

    def _clear_pending_commands(self, reason: str) -> None:
        with self._queue_lock:
            while self._command_queue:
                rec = self._command_queue.popleft()
                rec.status = "CANCELLED"
                rec.reason = reason
                self._command_history.append(rec)
            if self._inflight_command is not None:
                self._inflight_command.status = "CANCELLED"
                self._inflight_command.reason = reason
                self._command_history.append(self._inflight_command)
                self._inflight_command = None

    def send_command(self, cmd: str) -> CommandRecord:
        """
        Queue a validated command for transmission.
        Emergency-stop (`SAFE`) receives priority at the head of the queue.
        """
        normalized = cmd if cmd.endswith("\n") else f"{cmd}\n"
        verb = ArduinoProtocol.extract_command_verb(normalized)

        with self._queue_lock:
            rec = CommandRecord(
                cmd_id=self._next_cmd_id,
                raw_command=normalized,
                command_verb=verb,
                status="QUEUED",
                created_at=time.time(),
                priority=0 if verb == "SAFE" else 10,
            )
            self._next_cmd_id += 1

            if not self.is_connected():
                rec.status = "CANCELLED"
                rec.reason = "Serial port disconnected"
                self._command_history.append(rec)
                return copy.copy(rec)

            if verb == "SAFE":
                self._command_queue.appendleft(rec)
            else:
                self._command_queue.append(rec)
            return rec

    def send_command_and_wait(
        self,
        cmd: str,
        timeout_s: Optional[float] = None,
    ) -> CommandRecord:
        """Queue a command and wait for ACCEPTED, REJECTED, TIMED_OUT, or CANCELLED."""
        rec = self.send_command(cmd)
        if rec.status == "CANCELLED":
            return rec
        deadline = time.time() + (timeout_s if timeout_s is not None else self.command_timeout_s + 0.5)
        while time.time() < deadline:
            if rec.status in ("ACCEPTED", "REJECTED", "TIMED_OUT", "CANCELLED"):
                return copy.copy(rec)
            time.sleep(0.02)
        with self._queue_lock:
            if rec.status in ("QUEUED", "TRANSMITTED"):
                rec.status = "TIMED_OUT"
                rec.reason = "Timed out waiting for hardware ACK"
                if self._inflight_command is rec:
                    self._inflight_command = None
                self._command_history.append(rec)
        return copy.copy(rec)

    def get_last_command_record(self) -> Optional[CommandRecord]:
        with self._queue_lock:
            if self._inflight_command is not None:
                return copy.copy(self._inflight_command)
            if self._command_history:
                return copy.copy(self._command_history[-1])
            return None

    def _handle_incoming_line(self, line: str) -> None:
        with self._state_lock:
            parsed = ArduinoProtocol.parse_message(line, self.current_state)

        if parsed.msg_type in ("ACK", "NACK"):
            with self._queue_lock:
                inflight = self._inflight_command
                if inflight is not None and (
                    parsed.verb == inflight.command_verb
                    or (parsed.msg_type == "NACK" and parsed.verb in ("CMD", "UNKNOWN"))
                ):
                    inflight.ack_at = time.time()
                    if parsed.msg_type == "ACK":
                        inflight.status = "ACCEPTED"
                        inflight.reason = parsed.detail or "Hardware acknowledged"
                    else:
                        inflight.status = "REJECTED"
                        inflight.reason = parsed.detail or "Hardware rejected command"
                    self._command_history.append(inflight)
                    self._inflight_command = None

    def _read_loop(self) -> None:
        while self._running and self.serial_conn and getattr(self.serial_conn, "is_open", False):
            try:
                now = time.time()

                # 1. Check in-flight command timeout
                with self._queue_lock:
                    if self._inflight_command is not None and self._inflight_command.sent_at is not None:
                        if (now - self._inflight_command.sent_at) > self.command_timeout_s:
                            timed_out = self._inflight_command
                            timed_out.status = "TIMED_OUT"
                            timed_out.reason = f"No ACK within {self.command_timeout_s:.1f}s"
                            self._command_history.append(timed_out)
                            self._inflight_command = None
                            with self._state_lock:
                                self.current_state.last_ack_status = "TIMED_OUT"
                                self.current_state.last_ack_message = timed_out.reason

                # 2. Transmit next command: SAFE preempts even if another command is in flight
                cmd_to_send: Optional[CommandRecord] = None
                with self._queue_lock:
                    if self._command_queue:
                        if self._command_queue[0].priority == 0:
                            cmd_to_send = self._command_queue.popleft()
                            if self._inflight_command is not None:
                                prev = self._inflight_command
                                prev.status = "CANCELLED"
                                prev.reason = "Preempted by emergency SAFE command"
                                self._command_history.append(prev)
                            self._inflight_command = cmd_to_send
                        elif self._inflight_command is None:
                            cmd_to_send = self._command_queue.popleft()
                            self._inflight_command = cmd_to_send

                if cmd_to_send is not None:
                    self.serial_conn.write(cmd_to_send.raw_command.encode("utf-8"))
                    cmd_to_send.sent_at = time.time()
                    cmd_to_send.status = "TRANSMITTED"
                    self._last_heartbeat_tx = cmd_to_send.sent_at
                    with self._state_lock:
                        self.current_state.last_ack_status = "TRANSMITTED"
                        self.current_state.last_ack_message = f"Sent {cmd_to_send.raw_command.strip()}"

                # 3. Periodic keepalive PING when idle so Arduino watchdog stays alive
                elif (now - self._last_heartbeat_tx) >= 3.0:
                    with self._queue_lock:
                        if self._inflight_command is None:
                            ping_rec = CommandRecord(
                                cmd_id=self._next_cmd_id,
                                raw_command=ArduinoProtocol.format_ping(),
                                command_verb="PING",
                                status="TRANSMITTED",
                                created_at=now,
                                sent_at=now,
                                priority=20,
                            )
                            self._next_cmd_id += 1
                            self._inflight_command = ping_rec
                            self.serial_conn.write(ping_rec.raw_command.encode("utf-8"))
                            self._last_heartbeat_tx = now

                # 4. Read incoming serial lines
                in_waiting = getattr(self.serial_conn, "in_waiting", 0)
                if in_waiting > 0:
                    raw_line = self.serial_conn.readline()
                    line = raw_line.decode("utf-8", errors="ignore").strip() if isinstance(raw_line, (bytes, bytearray)) else str(raw_line).strip()
                    if line:
                        self._handle_incoming_line(line)
                else:
                    # Update stale flag periodically
                    self.is_telemetry_stale(now)
                    time.sleep(0.02)

            except Exception as exc:
                self._running = False
                self._clear_pending_commands(reason=f"Connection lost: {exc}")
                with self._state_lock:
                    self.current_state.connected = False
                    self.current_state.connection_error = str(exc)
                break

    def get_state_copy(self) -> HardwareState:
        with self._state_lock:
            return copy.deepcopy(self.current_state)
