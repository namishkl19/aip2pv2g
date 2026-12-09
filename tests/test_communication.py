import threading
import time
import unittest
from collections import deque

from hardware.arduino_protocol import ArduinoProtocol
from hardware.data_models import HardwareState
from hardware.serial_manager import SerialManager


class MockSerialPort:
    """Thread-safe in-memory mock serial port simulating Arduino responses."""

    def __init__(self, port, baudrate, timeout=0.2, auto_ack=True, ack_delay_s=0.01, reject_verbs=None):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.is_open = True
        self.auto_ack = auto_ack
        self.ack_delay_s = ack_delay_s
        self.reject_verbs = set(reject_verbs or [])
        self.written = []
        self._rx_lines = deque()
        self._lock = threading.Lock()

    def reset_input_buffer(self):
        with self._lock:
            self._rx_lines.clear()

    def push_rx(self, line: str):
        with self._lock:
            self._rx_lines.append((line if line.endswith("\n") else f"{line}\n").encode("utf-8"))

    @property
    def in_waiting(self):
        with self._lock:
            return len(self._rx_lines)

    def readline(self):
        with self._lock:
            if self._rx_lines:
                return self._rx_lines.popleft()
        return b""

    def write(self, data: bytes):
        text = data.decode("utf-8").strip()
        self.written.append(text)
        if not self.auto_ack:
            return len(data)
        verb = text.split(",")[0]
        if verb in self.reject_verbs:
            resp = f"NACK,{verb},UNSUPPORTED_HARDWARE"
        else:
            resp = f"ACK,{verb}"
        threading.Timer(self.ack_delay_s, lambda: self.push_rx(resp)).start()
        return len(data)

    def close(self):
        self.is_open = False


class TestCommunicationProtocolAndSerial(unittest.TestCase):
    def test_valid_telemetry_parsing_legacy_and_extended(self):
        st = HardwareState.default()
        legacy = "STATE,65.5,72.0,12.10,1.250,15.13,12.05,-0.500,-6.03,NORMAL,PEAK,NORMAL,LATE,CHARGE,OFF,0,0"
        self.assertTrue(ArduinoProtocol.parse_state_message(legacy, st))
        self.assertAlmostEqual(st.ev1.soc, 65.5)
        self.assertAlmostEqual(st.ev2.power, -6.03)
        self.assertEqual(st.ev2.event, "LATE")

        ext = "STATE,65.5,72.0,12.10,1.250,15.13,12.05,0.000,0.00,NORMAL,NORMAL,NORMAL,NORMAL,CHARGE,OFF,0,0,1.234,0.500,0,NONE"
        parsed = ArduinoProtocol.parse_message(ext, st)
        self.assertEqual(parsed.msg_type, "STATE")
        self.assertAlmostEqual(st.ev1.energy, 1.234, places=3)
        self.assertFalse(st.emergency_active)
        self.assertEqual(st.fault_code, "NONE")

    def test_invalid_telemetry_rejected(self):
        st = HardwareState.default()
        # Out-of-range SOC
        self.assertFalse(
            ArduinoProtocol.parse_state_message(
                "STATE,120.0,50.0,12.0,0.0,0.0,12.0,0.0,0.0,NORMAL,NORMAL,NORMAL,NORMAL,OFF,OFF,0,0",
                st,
            )
        )
        # NaN value
        self.assertFalse(
            ArduinoProtocol.parse_state_message(
                "STATE,nan,50.0,12.0,0.0,0.0,12.0,0.0,0.0,NORMAL,NORMAL,NORMAL,NORMAL,OFF,OFF,0,0",
                st,
            )
        )
        # Invalid enum
        self.assertFalse(
            ArduinoProtocol.parse_state_message(
                "STATE,50.0,50.0,12.0,0.0,0.0,12.0,0.0,0.0,BADMODE,NORMAL,NORMAL,NORMAL,OFF,OFF,0,0",
                st,
            )
        )
        # Too few fields
        self.assertFalse(ArduinoProtocol.parse_state_message("STATE,50.0,50.0", st))

    def test_command_formatting_validation(self):
        self.assertEqual(ArduinoProtocol.format_decision("NORMAL", "CHARGE", "OFF"), "DECISION,NORMAL,CHARGE,OFF\n")
        with self.assertRaises(ValueError):
            ArduinoProtocol.format_decision("INVALID", "CHARGE", "OFF")
        with self.assertRaises(ValueError):
            ArduinoProtocol.format_grid("SUPERPEAK")
        with self.assertRaises(ValueError):
            ArduinoProtocol.format_event("EV3", "LATE")

    def test_ack_and_nack_tracking(self):
        mock_ports = []

        def factory(port, baud, timeout=0.2):
            p = MockSerialPort(port, baud, timeout, auto_ack=True, reject_verbs={"DECISION"})
            mock_ports.append(p)
            return p

        mgr = SerialManager(command_timeout_s=1.0, serial_factory=factory)
        self.assertTrue(mgr.connect("/dev/ttyMOCK0", wait_for_boot=False))
        try:
            rec_ok = mgr.send_command_and_wait(ArduinoProtocol.format_grid("PEAK"), timeout_s=1.0)
            self.assertEqual(rec_ok.status, "ACCEPTED")

            rec_rej = mgr.send_command_and_wait(
                ArduinoProtocol.format_decision("V2G", "DISCHARGE", "OFF"),
                timeout_s=1.0,
            )
            self.assertEqual(rec_rej.status, "REJECTED")
            self.assertIn("UNSUPPORTED_HARDWARE", rec_rej.reason)
        finally:
            mgr.disconnect()

    def test_command_timeout(self):
        def factory(port, baud, timeout=0.2):
            return MockSerialPort(port, baud, timeout, auto_ack=False)

        mgr = SerialManager(command_timeout_s=0.15, serial_factory=factory)
        self.assertTrue(mgr.connect("/dev/ttyMOCK1", wait_for_boot=False))
        try:
            rec = mgr.send_command_and_wait(ArduinoProtocol.format_grid("NORMAL"), timeout_s=0.35)
            self.assertEqual(rec.status, "TIMED_OUT")
        finally:
            mgr.disconnect()

    def test_disconnect_cancels_pending_and_reconnect_does_not_resend(self):
        ports = []

        def factory(port, baud, timeout=0.2):
            p = MockSerialPort(port, baud, timeout, auto_ack=False)
            ports.append(p)
            return p

        mgr = SerialManager(command_timeout_s=5.0, serial_factory=factory)
        mgr.connect("/dev/ttyMOCK2", wait_for_boot=False)
        pending = mgr.send_command(ArduinoProtocol.format_grid("OFFPEAK"))
        mgr.disconnect()
        self.assertEqual(pending.status, "CANCELLED")
        self.assertFalse(mgr.is_connected())

        # Reconnect should start with an empty queue (no stale GRID resend)
        self.assertTrue(mgr.reconnect(wait_for_boot=False))
        time.sleep(0.05)
        mgr.disconnect()
        self.assertNotIn("GRID,OFFPEAK", ports[-1].written)

    def test_emergency_stop_priority_and_telemetry_stale(self):
        ports = []

        def factory(port, baud, timeout=0.2):
            p = MockSerialPort(port, baud, timeout, auto_ack=False)
            ports.append(p)
            return p

        mgr = SerialManager(command_timeout_s=5.0, telemetry_stale_s=0.1, serial_factory=factory)
        mgr.connect("/dev/ttyMOCK3", wait_for_boot=False)
        try:
            # Queue normal commands, then SAFE -> SAFE jumps to front of queue
            mgr.send_command(ArduinoProtocol.format_grid("PEAK"))
            rec_safe = mgr.send_command(ArduinoProtocol.format_safe())
            time.sleep(0.15)
            self.assertIn("SAFE", ports[0].written)
            self.assertEqual(ports[0].written[0], "SAFE")
            self.assertTrue(mgr.is_telemetry_stale())
            # Simulate EMERGENCY incoming packet
            ports[0].push_rx("EMERGENCY,ACTIVE,PHYSICAL_ESTOP")
            time.sleep(0.06)
            st = mgr.get_state_copy()
            self.assertTrue(st.emergency_active)
            self.assertEqual(st.fault_code, "PHYSICAL_ESTOP")
        finally:
            mgr.disconnect()


if __name__ == "__main__":
    unittest.main()
