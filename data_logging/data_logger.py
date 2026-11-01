import pandas as pd
import time
import os
from collections import deque
from hardware.data_models import HardwareState
from optimizer.milp_optimizer import OptimizationResult

class DataLogger:
    def __init__(self, max_history=1000):
        self.history = deque(maxlen=max_history)
        self.log_file = "ems_log.csv"
        self.headers_written = False
        
    def log_state(self, state: HardwareState, opt_result: OptimizationResult = None):
        t = time.time()
        record = {
            "timestamp": t,
            "ev1_soc": state.ev1.soc,
            "ev1_power": state.ev1.power,
            "ev1_current": state.ev1.current,
            "ev1_energy": state.ev1.energy,
            "ev2_soc": state.ev2.soc,
            "ev2_power": state.ev2.power,
            "ev2_current": state.ev2.current,
            "ev2_energy": state.ev2.energy,
            "mode": state.mode,
            "p2p": state.p2p_active,
            "v2g": state.v2g_active,
            "grid": state.grid_condition
        }
        if opt_result:
            record["opt_cost"] = opt_result.estimated_cost
            
        self.history.append(record)
        
        # Write to CSV
        df = pd.DataFrame([record])
        if not self.headers_written and not os.path.exists(self.log_file):
            df.to_csv(self.log_file, index=False)
            self.headers_written = True
        else:
            df.to_csv(self.log_file, mode='a', header=not os.path.exists(self.log_file), index=False)
            
    def get_history_df(self) -> pd.DataFrame:
        return pd.DataFrame(list(self.history))
