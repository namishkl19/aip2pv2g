# config/config.py

# Serial Communication
SERIAL_BAUD = 115200

# Hardware I2C Addresses (for reference/logging, though mostly handled by Arduino)
INA219_EV1_ADDR = 0x40
INA219_EV2_ADDR = 0x41

# EV Constraints (Default SOC limits)
SOC_MIN_OPERATIONAL = 20.0  # %
SOC_TARGET = 80.0           # %
SOC_MAX = 95.0              # %

# Default Simulation Parameters
DEFAULT_GRID_CONDITION = "NORMAL" # OFFPEAK, NORMAL, PEAK

# Refresh Rates (seconds)
STREAMLIT_REFRESH_INTERVAL = 1.0
LOGGING_INTERVAL = 5.0

# Tariff Model ($/kWh or arbitrary units)
TARIFF = {
    "OFFPEAK": 0.12,
    "NORMAL": 0.20,
    "PEAK": 0.35,
    "V2G_REVENUE": 0.30
}
