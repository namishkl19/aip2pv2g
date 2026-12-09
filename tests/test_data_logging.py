import os
import tempfile
import unittest
import pandas as pd

from data_logging.data_logger import LOG_COLUMNS, DataLogger, recover_legacy_csv
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import MILPOptimizer
from config.config import SystemConfig


class TestDataLogging(unittest.TestCase):
    def test_header_consistency_missing_optional_values_and_pandas_read(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test_log.csv")
            logger = DataLogger(log_file=path, logging_interval_s=0.0)

            st = HardwareState.default()
            st.ev1.soc = 52.0
            st.ev2.soc = 61.0
            st.mode = "NORMAL"

            # First row without opt_result (optional columns must still exist as empty/null)
            logger.log_state(st, opt_result=None, timestamp=1000.0, force=True)

            # Second & third rows with optimization results
            opt = MILPOptimizer().optimize_system(SystemConfig(horizon_steps=4))
            logger.log_state(st, opt_result=opt, timestamp=1006.0, force=True)
            logger.log_state(st, opt_result=opt, timestamp=1012.0, force=True)

            df = pd.read_csv(path)
            self.assertEqual(list(df.columns), LOG_COLUMNS)
            self.assertEqual(len(df), 3)
            self.assertTrue(pd.isna(df.loc[0, "operating_cost"]))
            self.assertAlmostEqual(df.loc[1, "operating_cost"], opt.estimated_cost, places=5)

    def test_logging_interval_throttling(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "throttled.csv")
            logger = DataLogger(log_file=path, logging_interval_s=5.0)
            st = HardwareState.default()

            r1 = logger.log_state(st, timestamp=100.0)
            r2 = logger.log_state(st, timestamp=102.0)  # skipped (< 5.0s)
            r3 = logger.log_state(st, timestamp=105.5)  # written (>= 5.0s)

            self.assertIsNotNone(r1)
            self.assertIsNone(r2)
            self.assertIsNotNone(r3)
            df = pd.read_csv(path)
            self.assertEqual(len(df), 2)

    def test_supplied_ems_log_recovery_and_preservation(self):
        repo_log = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ems_log.csv"))
        self.assertTrue(os.path.exists(repo_log), "Supplied ems_log.csv should exist in repo root.")

        # Direct pd.read_csv fails on legacy mixed 13/14 column file
        with self.assertRaises(pd.errors.ParserError):
            pd.read_csv(repo_log)

        df, diag = recover_legacy_csv(repo_log)
        self.assertEqual(diag["unrecoverable_rows"], 0)
        self.assertEqual(diag["recovered_rows"], diag["total_rows"])
        self.assertEqual(len(df), 5453)
        self.assertEqual(diag["rows_13_col"], 1716)
        self.assertEqual(diag["rows_14_col"], 3737)

        # DataLogger initialized against legacy path must NOT overwrite/corrupt ems_log.csv
        logger = DataLogger(log_file=repo_log)
        self.assertNotEqual(os.path.abspath(logger.log_file), repo_log)


if __name__ == "__main__":
    unittest.main()
