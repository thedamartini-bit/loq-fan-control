# Local Antigravity Handoff & Onboarding Guide — `loq-fan-control`

> **Purpose:** This document gives a local Antigravity session running directly on Ryan's **Lenovo LOQ 15AHP10** everything needed to pick up development seamlessly without re-discovering hardware facts, firmware quirks, or prior work.

---

## 1. Verified Target Hardware & OS (From Live Probe on This Machine)

| Field | Verified Value |
| :--- | :--- |
| **Model / Machine Type** | **Lenovo LOQ 15AHP10** — DMI Product **`83JG`**, Version `LOQ 15AHP10` |
| **BIOS Version** | **`R8CN26WW`** |
| **Embedded Controller (EC)** | **ITE IT5508 (`0x5508`)** on eSPI/LPC |
| **CPU / iGPU** | **AMD Ryzen 7 250** (8C/16T, 3.3–5.1 GHz, Zen 4 Hawk Point, **28 W nominal TDP**, ~41–43 W long PPT, 53 W short PPT, **100 °C TjMax**) + Radeon 780M + 16 TOPS NPU |
| **dGPU** | **NVIDIA GeForce RTX 5060 Laptop GPU** (8 GB GDDR7, **100 W TGP**, 87 °C throttle, PCI BDF `0000:01:00.0`) |
| **Cooling** | Lenovo LOQ Hyperchamber Cooling — 2 fans (`fan1` CPU, `fan2` GPU), observed `low-power` idle floor `1100 / 1400 RPM`, max `~4600 RPM` |
| **OS & Desktop** | **Linux Mint 22.3 Cinnamon (64-bit)** (Ubuntu 24.04 Noble base) |
| **Kernel** | **`7.0.0-44-generic`** |

### Verified Live WMI / Sysfs Interfaces (Observed Before Export)
- **All 8 Lenovo WMI GUIDs present:**
  - `LENOVO_GAMEZONE_DATA` (`887B54E3-DDDC-4B2C-8B88-68A26A8835D0`)
  - `LENOVO_GAMEZONE_THERMAL_MODE_EVENT` (`D320289E-8FEA-41E0-86F9-911D83151B5F`)
  - `LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT` (`D320289E-8FEA-41E0-86F9-611D83151B5F`)
  - `LENOVO_FAN_METHOD` (`92549549-4BDE-4F06-AC04-CE8BF898DBAA`)
  - `LENOVO_OTHER_METHOD` (`DC2A8805-3A8C-41BA-A6F7-092E0089CD3B`)
  - `LENOVO_CAPABILITY_DATA_00` (`362A3AFE-3D96-4665-8530-96DAD5BB300E`)
  - `LENOVO_CAPABILITY_DATA_01` (`7A8F5407-CB67-4D6E-B547-39B3BE018154`)
  - `LENOVO_FAN_TEST_DATA` (`B642801B-3D21-45DE-90AE-6E86F164FB21`)
- **Platform Profile:** `/sys/class/platform-profile/platform-profile-0/profile` (WRITABLE via `70-loq-fan-control.rules`)
  - Available choices: `low-power`, `balanced`, `performance`, `max-power`, `custom`
- **CPU Sensors:** `k10temp` (`Tctl`) + RAPL `energy_uj` (live CPU power confirmed reading `3.5–6.4 W` at `37.2–37.4 °C` idle!)
- **GPU Sensor:** NVIDIA PCI `0000:01:00.0` confirmed runtime-suspended at idle (wake-safe check prevents waking the dGPU).
- **Mainline Kernel 7.0 `lenovo_wmi_other` Quirk Confirmed on `R8CN26WW`:**
  - At boot with default module options, `lenovo_wmi_other` logged:
    `fan reporting/tuning is unsupported on this device` (no hwmon created).
  - Reloading with `expose_all_fans=1` **immediately created** `/sys/class/hwmon/hwmon10` (`name == lenovo_wmi_other`) and exposed live RPMs (`1100 RPM` CPU / `1400 RPM` GPU), while logging:
    `fan tuning disabled due to missing RPM constraint`.
  - `/etc/modprobe.d/lenovo-wmi-other.conf` (`options lenovo_wmi_other expose_all_fans=1`) is already bundled in `v0.1.2`.

---

## 2. User Requirements & Strict Scope
- **Stack:** Python 3.12 + GTK3 (`python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-3.0`, `gir1.2-ayatanaappindicator3-0.1`) running natively on Linux Mint 22.3 Cinnamon.
- **Scope (Fan Control ONLY):** Strictly dynamic fan modes, live thermal/RPM telemetry, interactive 10-point curve editor, presets, Cinnamon system tray applet, and boot/resume restore daemon. **Do NOT add unrelated hardware tweaks** (no RGB lighting, no battery charge limits, no CPU/GPU overclocking sliders).
- **#1 Priority — Ultra-Quiet, Noise-Sensitive `Dynamic Quiet` Mode:**
  - Ryan is sensitive to fan noise and noticed that in stock `low-power` mode the fans still hold at `~1100–1600 RPM` even when the CPU is cold (`37 °C`, `3.5–6.4 W`).
  - Goal: spin fans down as low as safely possible (ideally `0 RPM` or whisper-quiet at cool idle), ignore brief boost spikes, and **gradually, smoothly speed fans up** as sustained load approaches CPU TDP (`28 W` nominal / `43 W` long PPT) or GPU TGP (`100 W`) while keeping temperatures strictly within safe specs (`CPU < 92 °C`, `GPU < 83 °C`).

---

## 3. Critical Hardware Safety Rules (ITE IT5508 / `0x5508`)
1. **NEVER read/write raw EC RAM (`ec_sys` / `nbfc` / legacy EC3 offsets):** Raw EC offsets are misaligned on EC `0x5508` and can freeze the EC or corrupt unrelated registers. Always use ACPI/WMI3 (`WMAA` / `WMAB` / `WMAE`).
2. **NEVER write raw RPM integers into `WMAB` (`Fan_Set_Table`):** `WMAB` takes discrete level indices `0..10` (exposed by `legion_laptop` on `pwm1_auto_point1..10_pwm` scaled to `0..255` via `round(level * 255 / 10)`). Out-of-range values can trigger EC thermal-protection hard shutdowns.
3. **Custom Mode (`0xFF` / `custom`) + AC Power Gating:** Firmware ignores custom fan tables outside `custom` mode or on battery; `fan_fullspeed` must only be enabled inside `custom` mode on AC.
4. **`lenovo_wmi_other` `fanX_target` One-Way EC Latch Caution:** On Gen 10 EC `0x5508` boards, writing a manual RPM to mainline `fanX_target` (when `relax_fan_constraint=1` is set) can latch the EC out of automatic curve mode until a **cold EC reset** (shut down, unplug AC, hold power button 30 seconds). Always keep a thermal-guard watchdog active if using `fanX_target`, and test carefully before persisting `relax_fan_constraint=1`.
5. **Never Wake Suspended dGPU:** Always check `/sys/bus/pci/devices/0000:01:00.0/power/runtime_status` before invoking `nvidia-smi` / NVML.

---

## 4. Current Status & Completed Hardware Calibration (`v0.1.5`)

All initial deployment, kernel driver, and calibration steps are now **completed and hardware-verified** on Ryan's LOQ 15AHP10 (`83JG` / `R8CN26WW`):

- **Driver Stack Active Under Secure Boot:** `LenovoLegionLinux` (`legion_laptop` DKMS, `model_r8cn`) is signed with `/var/lib/shim-signed/mok/MOK.priv`, MOK-enrolled, and running cleanly alongside mainline Kernel `7.0.0-44-generic` (`lenovo_wmi_gamezone` + `lenovo_wmi_other`) as `Composite: Mainline Kernel 7.0 WMI + legion-laptop (model_r8cn)`.
- **Verified `R8CN26WW` `WQA7` RPM Ladders:**
  - `fan1_level_rpm_table`: `0 1100 1700 2100 2400 3000 3600 4100 4100 4500` (Firmware Level 1 = `0 RPM`!)
  - `fan2_level_rpm_table`: `0 1400 2000 2400 2700 3300 3900 4400 4400 4600`
- **Calibrated `v0.1.5` Performance (Verified Live):**
  - **Idle (`< 56 °C`):** `0 / 0 RPM` (true silent idle, zero raw EC pokes, zero EC latch risk)
  - **Sustained `40 W` CPU PPT (`50 W` short burst):** Smooth ramp to `2100 / 2400 RPM` (`fwL=4`), holding `69.6–71.5 °C` (peak `79.2 °C`)
  - **Post-Load Cooldown:** Smooth hunt-free step-down back to `0 / 0 RPM` in `20 s`
- **Optional Future Calibration:** Test combined CPU + `100 W` RTX 5060 gaming workload to validate the `85–91 °C` upper curve points (`3000–4500 RPM`).

---

## 5. Project Structure & Commands

```text
loq-fan-control/
├── loq_fan_control/
│   ├── constants.py              # LOQ 15AHP10 specs, WMI GUIDs, thermal envelopes, RPM ladder
│   ├── models.py                 # FanMode, CurvePoint, AcousticSettings, Telemetry, AppConfig
│   ├── config.py                 # JSON persistence (~/.config/loq-fan-control/config.json) + presets
│   ├── sensors.py                # k10temp, RAPL CPU watts, wake-safe NVIDIA PCI/NVML, probe_system()
│   ├── acoustic_engine.py        # Dual-rate EMA, TDP anticipation, asymmetric hysteresis, thermal guard
│   ├── controller.py             # FanController coordinating modes, Fn+Q sync, and backends
│   ├── daemon.py                 # Background service + sleep/resume restore + SIGUSR1 live reload
│   ├── cli.py                    # loq-fan-cli (probe, status, mode, presets)
│   ├── backends/
│   │   ├── mainline_wmi.py       # Kernel 7.0 lenovo-wmi-gamezone + lenovo-wmi-other
│   │   ├── legion_laptop.py      # LenovoLegionLinux model_r8cn WMI3 (0..255 PWM <-> 0..10 levels)
│   │   ├── simulator.py          # Physics simulator (--simulate)
│   │   └── __init__.py           # Auto-detect & CompositeLenovoBackend
│   └── ui/
│       ├── app_window.py         # Native GTK3 window
│       ├── curve_canvas.py       # Interactive Cairo 10-point curve editor
│       ├── tray.py               # Cinnamon AyatanaAppIndicator3 tray applet
│       └── style.css             # Mint-Y friendly GTK3 CSS
├── packaging/                    # udev rules, modprobe.d, systemd user service, sleep hook, install.sh, build_deb.sh
├── tests/                        # 14 automated tests (pytest + Xvfb GTK3 smoke test)
├── docs/                         # This handoff guide, session log, hardware index, JSON profile, UI preview
└── dist/loq-fan-control_0.1.2_all.deb
```

### Dev / Test Commands
```bash
# Run full test suite (including headless GTK3 UI smoke test)
PYTHONPATH=. xvfb-run -a /usr/bin/python3 -m pytest -v

# Rebuild native Linux Mint .deb after making changes
./packaging/build_deb.sh
sudo apt install ./dist/loq-fan-control_*.deb

# Run simulator UI locally without touching hardware
PYTHONPATH=. /usr/bin/python3 -m loq_fan_control.ui.app_window --simulate
```
