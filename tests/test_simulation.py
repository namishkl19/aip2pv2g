import os
import tempfile
import unittest
import pandas as pd

from config.config import EVConfig, SystemConfig
from data_logging.data_logger import DataLogger
from optimizer.scheduler import Scheduler
from simulation.simulation_engine import SimulationEngine


class TestSimulationEngine(unittest.TestCase):
    def test_charging_energy_and_soc_physics(self):
        cfg = SystemConfig(
            evs=[
                EVConfig("EV1", battery_capacity_kwh=40.0, initial_soc_pct=50.0, charge_efficiency=0.90, max_charge_kw=10.0),
                EVConfig("EV2", battery_capacity_kwh=40.0, initial_soc_pct=50.0),
            ]
        )
        sim = SimulationEngine(config=cfg, nominal_voltage_v=400.0, time_scale=1.0)
        rec = sim.apply_optimizer_dispatch("NORMAL", "CHARGE", "OFF", 8.0, 0.0)
        self.assertEqual(rec.status, "ACCEPTED")

        # Step 1800 seconds (0.5 hours) at 8.0 kW
        st = sim.step(dt_seconds=1800.0)
        # P = V * I = 8000 W -> I = 20 A
        self.assertAlmostEqual(st.ev1.current, 20.0, places=5)
        self.assertAlmostEqual(st.ev1.power, 8000.0, places=3)
        # Terminal energy = 8000 W * 0.5 h = 4000 Wh
        self.assertAlmostEqual(st.ev1.energy, 4000.0, places=2)
        # Battery stored energy delta = 0.90 * 8.0 * 0.5 = 3.6 kWh -> +9.0% SOC
        self.assertAlmostEqual(st.ev1.soc, 59.0, places=4)
        self.assertAlmostEqual(st.ev2.power, 0.0, places=5)

    def test_discharging_energy_and_soc_physics(self):
        cfg = SystemConfig(
            evs=[
                EVConfig("EV1", battery_capacity_kwh=40.0, initial_soc_pct=80.0, discharge_efficiency=0.80, max_discharge_kw=8.0),
                EVConfig("EV2", battery_capacity_kwh=40.0, initial_soc_pct=50.0),
            ]
        )
        sim = SimulationEngine(config=cfg, nominal_voltage_v=400.0, time_scale=1.0)
        sim.apply_optimizer_dispatch("V2G", "DISCHARGE", "OFF", -4.0, 0.0)
        st = sim.step(dt_seconds=3600.0)
        # P = -4000 W, I = -10 A
        self.assertAlmostEqual(st.ev1.current, -10.0, places=5)
        self.assertAlmostEqual(st.ev1.power, -4000.0, places=3)
        # Battery energy delta = -4.0 / 0.80 = -5.0 kWh -> -12.5% SOC -> 67.5%
        self.assertAlmostEqual(st.ev1.soc, 67.5, places=4)

    def test_p2p_efficiency_and_mode_transitions_and_rejections(self):
        cfg = SystemConfig(p2p_max_power_kw=6.0, p2p_efficiency=0.95)
        sim = SimulationEngine(config=cfg, nominal_voltage_v=400.0, time_scale=1.0)

        rec_p2p = sim.apply_optimizer_dispatch("P2P", "SOURCE", "CHARGE", -6.0, 5.7)
        self.assertEqual(rec_p2p.status, "ACCEPTED")
        st = sim.step(dt_seconds=60.0)
        self.assertTrue(st.p2p_active)
        self.assertAlmostEqual(st.ev1.power, -6000.0, places=2)
        self.assertAlmostEqual(st.ev2.power, 5700.0, places=2)

        # Unsupported/malformed commands must return explicit REJECTED
        bad = sim.send_command("FOOBAR,123\n")
        self.assertEqual(bad.status, "REJECTED")

    def test_emergency_state_blocks_commands_until_reset(self):
        sim = SimulationEngine()
        safe_rec = sim.send_command("SAFE\n")
        self.assertEqual(safe_rec.status, "ACCEPTED")
        st = sim.step(dt_seconds=10.0)
        self.assertTrue(st.emergency_active)
        self.assertEqual(st.ev1.command, "SAFE")
        self.assertEqual(st.ev1.power, 0.0)

        blocked = sim.send_command("MODE,NORMAL\n")
        self.assertEqual(blocked.status, "REJECTED")
        self.assertEqual(blocked.reason, "EMERGENCY_ACTIVE")

        rst = sim.send_command("RESET\n")
        self.assertEqual(rst.status, "ACCEPTED")
        self.assertFalse(sim.get_state_copy().emergency_active)

    def test_end_to_end_simulation_integration(self):
        sim = SimulationEngine(nominal_voltage_v=400.0, time_scale=60.0)
        sim.start()
        try:
            st0 = sim.get_state_copy()
            sched = Scheduler()
            opt = sched.run_optimization(st0, is_hardware_mode=False)
            self.assertTrue(opt.is_feasible_and_valid)

            mode_str = "P2P" if opt.p2p_active else ("V2G" if opt.v2g_active else "NORMAL")
            rec = sim.apply_optimizer_dispatch(
                mode_str,
                opt.ev1_action,
                opt.ev2_action,
                opt.ev1_requested_power_kw,
                opt.ev2_requested_power_kw,
            )
            self.assertEqual(rec.status, "ACCEPTED")
            st1 = sim.step(dt_seconds=1.0)

            with tempfile.TemporaryDirectory() as tmpdir:
                log_path = os.path.join(tmpdir, "sim_integration.csv")
                logger = DataLogger(log_file=log_path, logging_interval_s=0.0)
                logger.log_state(st1, opt, commanded_mode=mode_str, force=True)
                df = pd.read_csv(log_path)
                self.assertEqual(len(df), 1)
                self.assertEqual(df.loc[0, "optimizer_status"], opt.status)
        finally:
            sim.stop()
            self.assertFalse(sim.is_running())


if __name__ == "__main__":
    unittest.main()
