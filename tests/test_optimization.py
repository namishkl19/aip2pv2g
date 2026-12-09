import unittest
from unittest.mock import patch

from config.config import EVConfig, SystemConfig
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import MILPOptimizer
from optimizer.scenario_engine import ScenarioEngine
from optimizer.scheduler import Scheduler
from optimizer.validator import validate_optimization_result


class TestMILPOptimization(unittest.TestCase):
    def setUp(self):
        self.optimizer = MILPOptimizer()

    def test_normal_operation_and_baseline_comparison(self):
        cfg = SystemConfig(
            evs=[
                EVConfig("EV1", initial_soc_pct=40.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=8),
                EVConfig("EV2", initial_soc_pct=50.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=8),
            ]
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.is_feasible_and_valid)
        self.assertTrue(res.baseline_feasible)
        self.assertIsNotNone(res.baseline_cost)
        self.assertLessEqual(res.objective_value, res.baseline_cost + 1e-6)
        self.assertLess(res.energy_balance_residual_kwh, 1e-6)

    def test_both_evs_charging(self):
        cfg = SystemConfig(
            horizon_steps=6,
            allow_v2g=False,
            allow_p2p=False,
            buy_tariffs=[0.12] * 6,
            sell_tariffs=[0.10] * 6,
            evs=[
                EVConfig("EV1", initial_soc_pct=30.0, target_soc_pct=70.0, arrival_hour=0, departure_hour=6),
                EVConfig("EV2", initial_soc_pct=35.0, target_soc_pct=75.0, arrival_hour=0, departure_hour=6),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertGreater(sum(res.ev1_schedule["g2v_kw"]), 0.0)
        self.assertGreater(sum(res.ev2_schedule["g2v_kw"]), 0.0)

    def test_one_charging_one_discharging_v2g(self):
        # EV1 starts high and sells during PEAK (t=0); EV2 charges during OFFPEAK (t=1..3)
        cfg = SystemConfig(
            horizon_steps=6,
            buy_tariffs=[0.35, 0.12, 0.12, 0.12, 0.20, 0.20],
            sell_tariffs=[0.30, 0.10, 0.10, 0.10, 0.16, 0.16],
            allow_p2p=False,
            evs=[
                EVConfig("EV1", initial_soc_pct=90.0, target_soc_pct=50.0, arrival_hour=0, departure_hour=6),
                EVConfig("EV2", initial_soc_pct=40.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=6),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertGreater(res.grid_export_kwh, 0.0)
        self.assertGreater(sum(res.ev2_schedule["g2v_kw"]), 0.0)

    def test_p2p_transfer_conservation_and_losses(self):
        # High grid import tariff and zero grid import capacity at t=0 forces EV1 -> EV2 P2P
        # Use a tight grid limit and expensive import vs cheap P2P transfer from pre-charged EV1
        cfg = SystemConfig(
            horizon_steps=3,
            grid_import_max_kw=3.0,
            grid_export_max_kw=0.0,
            allow_v2g=False,
            allow_p2p=True,
            p2p_max_power_kw=7.0,
            p2p_efficiency=0.95,
            buy_tariffs=[0.50, 0.50, 0.50],
            sell_tariffs=[0.0, 0.0, 0.0],
            evs=[
                EVConfig("EV1", initial_soc_pct=90.0, target_soc_pct=40.0, arrival_hour=0, departure_hour=3),
                EVConfig("EV2", initial_soc_pct=30.0, target_soc_pct=60.0, arrival_hour=0, departure_hour=3),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertGreater(res.p2p_energy_supplied_kwh, 1.0)
        self.assertAlmostEqual(
            res.p2p_energy_received_kwh,
            cfg.p2p_efficiency * res.p2p_energy_supplied_kwh,
            places=5,
        )

    def test_grid_import_and_export_limits(self):
        cfg = SystemConfig(
            horizon_steps=6,
            grid_import_max_kw=5.0,
            grid_export_max_kw=4.0,
            buy_tariffs=[0.12, 0.12, 0.35, 0.35, 0.12, 0.12],
            sell_tariffs=[0.10, 0.10, 0.30, 0.30, 0.10, 0.10],
            evs=[
                EVConfig("EV1", initial_soc_pct=85.0, target_soc_pct=60.0, arrival_hour=0, departure_hour=6),
                EVConfig("EV2", initial_soc_pct=35.0, target_soc_pct=65.0, arrival_hour=0, departure_hour=6),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertLessEqual(max(res.grid_import_kw), 5.0 + 1e-6)
        self.assertLessEqual(max(res.grid_export_kw), 4.0 + 1e-6)

    def test_min_and_max_soc_bounds(self):
        cfg = SystemConfig(
            horizon_steps=6,
            buy_tariffs=[0.12, 0.12, 0.35, 0.35, 0.35, 0.12],
            sell_tariffs=[0.10, 0.10, 0.30, 0.30, 0.30, 0.10],
            evs=[
                EVConfig("EV1", initial_soc_pct=90.0, target_soc_pct=20.0, min_soc_pct=20.0, max_soc_pct=95.0, arrival_hour=0, departure_hour=6),
                EVConfig("EV2", initial_soc_pct=50.0, target_soc_pct=95.0, min_soc_pct=20.0, max_soc_pct=95.0, arrival_hour=0, departure_hour=6),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertGreaterEqual(min(res.ev1_schedule["soc_pct"]), 20.0 - 1e-4)
        self.assertLessEqual(max(res.ev2_schedule["soc_pct"]), 95.0 + 1e-4)

    def test_departure_soc_and_overnight_availability(self):
        cfg = SystemConfig(
            horizon_steps=24,
            start_hour=18,
            evs=[
                EVConfig("EV1", initial_soc_pct=30.0, target_soc_pct=85.0, arrival_hour=18.0, departure_hour=7.0),
                EVConfig("EV2", initial_soc_pct=40.0, target_soc_pct=80.0, arrival_hour=20.0, departure_hour=6.0),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        # EV1 departs at 07:00 -> 13 hours after 18:00; EV2 departs at 06:00 -> 12 hours after 18:00
        self.assertGreaterEqual(res.ev1_schedule["soc_pct"][13], 85.0 - 1e-2)
        self.assertGreaterEqual(res.ev2_schedule["soc_pct"][12], 80.0 - 1e-2)
        # No power scheduled while away (t=13..23 for EV1)
        for t in range(13, 24):
            self.assertAlmostEqual(res.ev1_schedule["ch_total_kw"][t], 0.0, places=6)
            self.assertAlmostEqual(res.ev1_schedule["dis_total_kw"][t], 0.0, places=6)

    def test_unavailable_interval_and_driving_energy(self):
        cfg = SystemConfig(
            horizon_steps=10,
            evs=[
                EVConfig(
                    "EV1",
                    initial_soc_pct=60.0,
                    target_soc_pct=70.0,
                    driving_energy_kwh=8.0,
                    availability_override=[1, 1, 1, 0, 0, 0, 0, 1, 1, 1],
                ),
                EVConfig("EV2", initial_soc_pct=50.0, target_soc_pct=70.0, arrival_hour=0, departure_hour=10),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        for t in (3, 4, 5, 6):
            self.assertAlmostEqual(res.ev1_schedule["ch_total_kw"][t], 0.0, places=6)
            self.assertAlmostEqual(res.ev1_schedule["dis_total_kw"][t], 0.0, places=6)
        # Battery dropped by driving energy across steps 3..7
        self.assertAlmostEqual(
            res.ev1_schedule["energy_kwh"][7] - res.ev1_schedule["energy_kwh"][3],
            -8.0,
            places=5,
        )

    def test_zero_charging_requirement(self):
        cfg = SystemConfig(
            horizon_steps=6,
            allow_v2g=False,
            allow_p2p=False,
            evs=[
                EVConfig("EV1", initial_soc_pct=85.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=6),
                EVConfig("EV2", initial_soc_pct=90.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=6),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertTrue(res.validation_passed)
        self.assertAlmostEqual(res.grid_import_kwh, 0.0, places=6)
        self.assertAlmostEqual(res.objective_value, 0.0, places=6)

    def test_infeasible_operating_condition(self):
        # Need +24 kWh in 1 hour at max 7 kW -> impossible
        cfg = SystemConfig(
            horizon_steps=4,
            evs=[
                EVConfig("EV1", battery_capacity_kwh=40.0, initial_soc_pct=20.0, target_soc_pct=80.0, max_charge_kw=7.0, arrival_hour=0, departure_hour=1),
                EVConfig("EV2", initial_soc_pct=50.0, target_soc_pct=80.0, arrival_hour=0, departure_hour=4),
            ],
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "INFEASIBLE")
        self.assertFalse(res.is_feasible_and_valid)

    def test_invalid_inputs_rejected(self):
        cfg = SystemConfig(
            evs=[
                EVConfig("EV1", battery_capacity_kwh=-10.0),
                EVConfig("EV2"),
            ]
        )
        res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "INVALID_INPUT")
        self.assertFalse(res.is_feasible_and_valid)

    def test_solver_failure_handled_cleanly(self):
        cfg = SystemConfig(horizon_steps=4)
        with patch("optimizer.milp_optimizer.milp", side_effect=RuntimeError("Simulated solver crash")):
            res = self.optimizer.optimize_system(cfg)
        self.assertEqual(res.status, "SOLVER_ERROR")
        self.assertFalse(res.is_feasible_and_valid)

    def test_independent_validator_catches_corrupted_result(self):
        cfg = SystemConfig(horizon_steps=4)
        res = self.optimizer.optimize_system(cfg)
        self.assertTrue(res.validation_passed)
        # Corrupt battery trajectory and verify independent validator flags it
        res.ev1_schedule["energy_kwh"][2] += 2.5
        report = validate_optimization_result(cfg, res)
        self.assertFalse(report.passed)
        self.assertTrue(any("battery_energy_balance" in e for e in report.errors))

    def test_scenario_soc_mismatch_blocked_in_hardware_mode(self):
        hw_state = HardwareState.default()
        hw_state.ev1.soc = 62.0
        hw_state.ev2.soc = 55.0

        scen_eng = ScenarioEngine()
        scen_eng.set_soc_mismatch("EV1", 25.0)
        sched = Scheduler()

        res_hw = sched.run_optimization(hw_state, scenario=scen_eng.get_current_scenario(), is_hardware_mode=True)
        res_sim = sched.run_optimization(hw_state, scenario=scen_eng.get_current_scenario(), is_hardware_mode=False)

        self.assertTrue(res_hw.is_feasible_and_valid)
        self.assertTrue(res_sim.is_feasible_and_valid)
        self.assertAlmostEqual(res_hw.ev1_schedule["soc_pct"][0], 62.0, places=3)
        self.assertAlmostEqual(res_sim.ev1_schedule["soc_pct"][0], 25.0, places=3)


if __name__ == "__main__":
    unittest.main()
