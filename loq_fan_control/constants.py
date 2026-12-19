"""Hardware specifications, thermal envelopes, and WMI constants for Lenovo LOQ 15AHP10 (83JG)."""

from __future__ import annotations

# Verified DMI / firmware identifiers for Lenovo LOQ 15AHP10 (Type 83JG)
SUPPORTED_MODELS = {
    "83JG": {
        "name": "Lenovo LOQ 15AHP10",
        "bios_prefix": "R8CN",
        "ec_chip": "ITE IT5508 (0x5508)",
        "cpu_model": "AMD Ryzen 7 250",
        "gpu_model": "NVIDIA GeForce RTX 5060 Laptop GPU",
    },
    "83M0": {
        "name": "Lenovo Legion 5 15AHP10",
        "bios_prefix": "RGCN",
        "ec_chip": "ITE IT5508 (0x5508)",
        "cpu_model": "AMD Ryzen 7 260",
        "gpu_model": "NVIDIA GeForce RTX 5060 Laptop GPU",
    },
}

# AMD Ryzen 7 250 (Zen 4 Hawk Point, FP8) verified thermal & power envelopes
CPU_NOMINAL_TDP_W = 28.0
CPU_LONG_PPT_W = 43.0
CPU_SHORT_PPT_W = 53.0
CPU_TJMAX_C = 100.0
CPU_SAFE_CONTINUOUS_MAX_C = 88.0
CPU_EMERGENCY_OVERRIDE_C = 92.0  # 8 °C safety margin below 100 °C TjMax

# NVIDIA GeForce RTX 5060 Laptop GPU (Blackwell, LOQ 15AHP10 100 W TGP)
GPU_MAX_TGP_W = 100.0
GPU_THROTTLE_TEMP_C = 87.0
GPU_SAFE_CONTINUOUS_MAX_C = 80.0
GPU_EMERGENCY_OVERRIDE_C = 83.0  # 4 °C safety margin below 87 °C throttle

# WMI3 firmware level table specification (WMAB / LENOVO_FAN_METHOD)
FAN_CURVE_POINT_COUNT = 10
FAN_LEVEL_MIN = 0
FAN_LEVEL_MAX = 10

# Calibrated R8CN26WW (83JG) RPM ladder from verified WQA7 table (overridden dynamically when hwmon bounds exist)
DEFAULT_RPM_LADDER = [0, 1100, 1700, 2100, 2400, 3000, 3600, 4100, 4100, 4500, 4500]

# WMI GUIDs documented for Lenovo Gaming Series / LOQ Gen 10
WMI_GUIDS = {
    "LENOVO_GAMEZONE_DATA": "887B54E3-DDDC-4B2C-8B88-68A26A8835D0",
    "LENOVO_GAMEZONE_THERMAL_MODE_EVENT": "D320289E-8FEA-41E0-86F9-911D83151B5F",
    "LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT": "D320289E-8FEA-41E0-86F9-611D83151B5F",
    "LENOVO_FAN_METHOD": "92549549-4BDE-4F06-AC04-CE8BF898DBAA",
    "LENOVO_OTHER_METHOD": "DC2A8805-3A8C-41BA-A6F7-092E0089CD3B",
    "LENOVO_CAPABILITY_DATA_00": "362A3AFE-3D96-4665-8530-96DAD5BB300E",
    "LENOVO_CAPABILITY_DATA_01": "7A8F5407-CB67-4D6E-B547-39B3BE018154",
    "LENOVO_FAN_TEST_DATA": "B642801B-3D21-45DE-90AE-6E86F164FB21",
}

# Platform profile <-> firmware powermode mapping
PLATFORM_PROFILE_TO_POWERMODE = {
    "low-power": 1,
    "balanced": 2,
    "performance": 3,
    "max-power": 224,
    "custom": 255,
}
POWERMODE_TO_PLATFORM_PROFILE = {v: k for k, v in PLATFORM_PROFILE_TO_POWERMODE.items()}

# LED colors matching Lenovo hardware power-button indicator
MODE_LED_COLORS = {
    "quiet": "#3584e4",        # Blue
    "balanced": "#e6e8ec",     # White
    "performance": "#e01b24",  # Red
    "custom": "#9141ac",       # Purple
    "dynamic_quiet": "#2ec27e",  # Mint-emerald accent (runs atop Quiet / Custom)
}
