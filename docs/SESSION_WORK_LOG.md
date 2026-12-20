# Session Work Log — Cloud Development Phase (2026-12-18 to 2026-12-19)

Complete chronological record of all research, implementation, hardware probing, bug fixes, and packaging completed before exporting the project to Ryan's local Lenovo LOQ 15AHP10.

---

## Phase 1 — Hardware Research & Disambiguation
1. Initially researched `15AHP10` (found both **Legion 5 15AHP10 `83M0 / RGCN`** and **LOQ 15AHP10 `83JG / R8CN`**) and asked Ryan to confirm exact model, Linux Mint version, kernel, stack preference, and scope.
2. Ryan confirmed:
   - **Lenovo LOQ 15AHP10** (`Type 83JG`, AMD Ryzen 7 250, NVIDIA GeForce RTX 5060)
   - **Linux Mint 22.3 Cinnamon (64-bit)** running **Linux Kernel `7.0.0-44-generic`**
   - **Python + GTK3** stack preferred
   - **Fan profiles & dynamic fan control ONLY** (no RGB/battery/power-limit tweaks), with top priority on an ultra-quiet, noise-sensitive **Dynamic Quiet** mode that gradually ramps fans as sustained load approaches TDP while keeping silicon safely within spec.
3. Indexed verified PSREF, CPU-Z (`R8CN23WW`/`R8CN25WW`), Linux Kernel `7.0` (`lenovo-wmi-gamezone`, `lenovo-wmi-other`), and `LenovoLegionLinux` (`model_r8cn`, commit `8b7e94f`) specifications:
   - Ryzen 7 250: 8C/16T Zen 4 Hawk Point, 3.3–5.1 GHz, **28 W TDP**, 41–43 W long PPT, 53 W short PPT, **100 °C TjMax**.
   - RTX 5060 Laptop (LOQ 15AHP10): 8 GB GDDR7, **100 W TGP**, 87 °C thermal throttle.
   - EC: **ITE IT5508 (`0x5508`)** — raw EC RAM offsets are misaligned/unsafe; all fan control must use ACPI/WMI3 (`WMAA` / `WMAB` / `WMAE`).

---

## Phase 2 — Initial Application Build (`v0.1.0`)
Created `/home/antigravity/loq-fan-control` with:
- `constants.py`, `models.py`, `config.py` (4 curated LOQ 15AHP10 10-point presets including `Whisper Quiet (LOQ 15AHP10)` and `Steady Hum (No Start/Stop)`).
- `sensors.py`: `k10temp` CPU temp, RAPL `energy_uj` CPU package watts, wake-safe NVIDIA PCI `runtime_status` check before NVML, AC status, and `probe_system()`.
- `backends/`: `MainlineWmiBackend`, `LegionLaptopBackend`, `CompositeLenovoBackend`, `SimulatedBackend`.
- `acoustic_engine.py`: Dual-rate EMA spike rejection (`0.25` normal / `0.65` hot), sustained TDP/TGP feed-forward bias, asymmetric hysteresis (`5 °C`) + dwell timer (`8 s`), smooth `±1` level slew limiter, and hard thermal safety guard (`92 °C` CPU / `83 °C` GPU).
- `controller.py`, `daemon.py`, `cli.py`.
- `ui/`: GTK3 `LoqFanAppWindow`, interactive Cairo `FanCurveCanvas`, `SystemTrayController` (`AyatanaAppIndicator3`), Mint-Y friendly `style.css`.
- `packaging/`: `70-loq-fan-control.rules`, `loq-fan-control.service`, `loq-fan-control-resume.sh`, `loq-fan-control.desktop`, `install.sh`, `build_deb.sh`.
- `tests/`: 14 automated pytest unit & integration tests (including headless Xvfb GTK3 screenshot test).

### Bugs Caught & Fixed During Visual QA (`v0.1.0`)
1. Added `gi.require_version("Gdk", "3.0")` to `app_window.py` and `curve_canvas.py` to eliminate `PyGIWarning`.
2. Visual screenshot inspection caught a spurious GTK `RadioMenuItem` toggle during `tray.py` menu construction that switched initial mode from `Dynamic Quiet` to `Quiet (HW)` — fixed by guarding `_build_menu()` with `self._updating = True`.
3. Polished HeaderBar pill vertical alignment (`set_valign(Gtk.Align.CENTER)`) and checked `.mode-btn:checked` emerald high-contrast CSS (`background-image: none`).

---

## Phase 3 — Live Hardware Probe on Ryan's LOQ 15AHP10 & `v0.1.1`
Ryan installed `v0.1.0` on his Linux Mint 22.3 laptop and ran `loq-fan-cli probe` + `status` + `lsmod` + `dmesg`:
- Confirmed `DMI Product: 83JG (LOQ 15AHP10)`, `BIOS Version: R8CN26WW`, `Kernel: 7.0.0-44-generic`.
- Confirmed all 8 Lenovo WMI GUIDs present, `platform-profile` writable (`low-power, balanced, performance, max-power, custom`), CPU temp `37.2 °C` / `6.4 W`, RTX 5060 `Suspended` (wake-safe).
- Diagnosed why `Mainline HWMON` was missing: `dmesg` showed:
  `lenovo_wmi_other DC2A8805-...: fan reporting/tuning is unsupported on this device`.
- Instructed Ryan to test `modprobe lenovo_wmi_other expose_all_fans=1` — **succeeded immediately**, exposing `/sys/class/hwmon/hwmon10` (`lenovo_wmi_other`) reading live **`CPU Fan 1100 RPM | GPU Fan 1400 RPM`** at `37.4 °C / 3.5 W`, while logging `fan tuning disabled due to missing RPM constraint`.
- Released **`v0.1.1`**:
  - Added `/etc/modprobe.d/lenovo-wmi-other.conf` (`options lenovo_wmi_other expose_all_fans=1`) and automatic reload in `postinst` and `install.sh`.
  - Calibrated `DEFAULT_RPM_LADDER` and `MainlineWmiBackend` floor to `1100 RPM` based on observed `R8CN26WW` telemetry.
  - Fixed static-mode `applied_strategy` display in `controller.py` (no longer shows `(idle)`).

---

## Phase 4 — `legion_laptop` PWM Scale Fix & Export (`v0.1.2`)
Ryan tested `Dynamic Quiet` and noted fans held around `~1600 RPM` (expected while running in read-only `lenovo_wmi_other` / `Safe Profile Auto-Scaling` mode without a fan-write kernel interface).
- Audited `LegionLaptopBackend` against upstream `LenovoLegionLinux` (`#497` / `#564`) and fixed a critical unit mismatch before local deployment:
  - `legion_laptop`'s `pwm1_auto_point1..10_pwm` expects standard Linux hwmon **`0..255` PWM** (`round(level * 255 / 10)`), NOT raw `0..10`, and enforces per-point minimums (`points 9>=3, 10>=5`; graceful fallback to level `1` if firmware returns `EOPNOTSUPP` on level `0`).
  - Also updated `_read_rpm_ladder()` to check `/sys/bus/platform/devices/legion/` in addition to `legion_hwmon`.
- Updated `tests/test_backends.py` to verify exact `0..255` PWM sysfs values and round-trip decoding.
- All **14/14 pytest tests passed** (0 warnings).
- Built **`dist/loq-fan-control_0.1.2_all.deb`** and exported the complete repository, handoff notes, hardware index, UI preview, and `.deb` into a clean zip archive for local Antigravity development.

---

## Phase 5 — Local Deployment, Secure Boot MOK & True `0 RPM` Unlock (`v0.1.3` – `v0.1.4`)
Imported the project onto Ryan's local **Lenovo LOQ 15AHP10 (`83JG` / `R8CN26WW`, Linux Mint 22.3, Kernel `7.0.0-44-generic`)**:
1. Upgraded system package `v0.1.1` → `v0.1.2` and verified `loq-fan-control.service`.
2. Built and installed `johnfanv2/LenovoLegionLinux` (`main`, DSDT-validated `model_r8cn` WMI3) via DKMS (`legion-laptop.ko.zst`), signed with `/var/lib/shim-signed/mok/MOK.priv`.
3. Enrolled `/var/lib/shim-signed/mok/MOK.der` via `mokutil --import` and rebooted once with **Secure Boot enabled** — `legion_laptop` auto-loaded cleanly alongside mainline `lenovo_wmi_gamezone` + `lenovo_wmi_other` (`Composite: Mainline Kernel 7.0 WMI + legion-laptop (model_r8cn)`).
4. **Live Hardware Discovery on `R8CN26WW`:**
   - Read live firmware `WQA7` RPM ladders directly from `/sys/bus/platform/devices/legion/`:
     - `fan1_level_rpm_table`: `0 1100 1700 2100 2400 3000 3600 4100 4100 4500`
     - `fan2_level_rpm_table`: `0 1400 2000 2400 2700 3300 3900 4400 4400 4600`
   - Confirmed **firmware Level 1 (`pwm 26`) = true `0 RPM / 0 RPM`**, Level 2 (`pwm 51`) = `1100 / 1200–1400 RPM`, Level 3 (`pwm 76`) = `1300–1700 / 1500–2000 RPM`, completely reversible with zero EC latch risk.
5. **Shipped `v0.1.3` & `v0.1.4` Fixes:**
   - Updated `LegionLaptopBackend` so 1-indexed zero-RPM firmware ladders (`vals[0] == 0`) map app Level `0` → fw Level `1` (`pwm 26`, `0 RPM`) and app Level `1` → fw Level `2` (`pwm 51`, `1100/1400 RPM`), never sending rejected fw Level `0`.
   - Fixed `packaging/70-loq-fan-control.rules` line 18 to match `ACTION=="add|bind|change"` on `platform/legion` so `powermode` and `fan_fullspeed` are `[WRITABLE]` automatically at boot.
   - Added `umask 022` to `packaging/build_deb.sh` for clean `dpkg-deb` permissions.
   - Replaced flat `+8 °C` GPU thermal offset with a progressive ramp (`0 °C` at cool idle → `+8 °C` when warm) and enforced true zero-RPM below `zero_rpm_cutoff_c` while respecting non-zero presets.

---

## Phase 6 — 4-Phase Live Thermal/Acoustic Calibration (`v0.1.5`)
Ran a controlled 4-phase live calibration harness on Ryan's LOQ 15AHP10 (idle + 2 s `48.5 W` boost burst → sustained `40 W` PPT → `50 W` short burst / `40 W` multi-core PPT → post-load cooldown):
- **Key Findings on Hyperchamber Cooling:**
  - At full `40 W` sustained CPU PPT (143% of `28 W` nominal TDP), uncalibrated `v0.1.4` overshot to **`4100 / 4300 RPM`** (`fwL=9`), dropping CPU all the way to `63.4 °C` unnecessarily, and took `~50 s` to step back down to `0 RPM`.
  - Meanwhile, **`2100 / 2400 RPM`** (`fwL=4`) held full `40 W` sustained PPT at a cool **`69.6–71.5 °C`** (nearly `30 °C` below `100 °C` TjMax!) — almost **2,000 RPM quieter**.
- **Implemented Calibrated `v0.1.5`:**
  - Updated `Whisper Quiet (LOQ 15AHP10)` 10-point curve (`44→0, 56→0, 60→1, 68→2, 76→3, 81→4, 85→5, 88→6, 91→8, 93→10`).
  - Calibrated `AcousticSettings` defaults (`zero_rpm_cutoff_c=56.0`, `ema_alpha_normal=0.18`, `min_dwell_up_sec=3.5`, `min_dwell_down_sec=5.0`, `cpu_tdp_start_ratio=0.82`, `cpu_tdp_sustained_sec=5.0`, `cpu_max_tdp_bias_c=6.0`).
  - Fixed `AcousticFanEngine.threshold_temp_for_level()` midpoint calculation so the `5.0 °C` hysteresis deadband is exact at every level.
- **Post-Calibration Hardware Verification (`v0.1.5`, 15/15 unit tests passing):**
  - Idle (`44–48 °C`): **`0 / 0 RPM`**
  - Short `45 W` boost burst: held **`0 / 0 RPM`** across the burst, peaked at whisper `1100 RPM`
  - Sustained `40 W` PPT (`50 W` short burst): smooth ramp to **`2100 / 2400 RPM`**, stabilizing at **`69.6–71.5 °C`** (peak `79.2 °C`)
  - Cooldown back to silent **`0 / 0 RPM`**: **`20 s`** with zero hunting/oscillation.

---

## Phase 7 — Tray Icon & Single-Click Menu UX Polish (`v0.1.6` – `v0.1.7`)
1. **Custom Lenovo LOQ "O"-Hub Fan Icons (`v0.1.6`):**
   - Created custom vector icons in `loq_fan_control/ui/icons/`:
     - `loq-fan-control-tray.svg` (7 swept cooling-fan blades surrounding a recessed `#161b22` hub with the Lenovo LOQ split-ring "O" in `#2ec27e` Mint-emerald, tuned for crisp `24×24` legibility on dark and light Cinnamon panels).
     - `loq-fan-control.svg` (matching rounded-tile app/window icon for the GTK3 window, Alt-Tab switcher, and Mint application menu).
   - Replaced missing `sensors-fan-symbolic` in `tray.py` and `packaging/loq-fan-control.desktop`; updated `packaging/build_deb.sh` to install scalable SVGs + pre-rendered `24×24`/`48×48` PNGs into `/usr/share/icons/hicolor/` and refresh `gtk-update-icon-cache`.
2. **Live CPU & GPU Telemetry in Single-Click Tray Menu (`v0.1.7`):**
   - Updated `SystemTrayController` (`tray.py`) and `app_window.py` so single-clicking the Cinnamon tray icon displays live paired status lines right above the profile switcher (`CPU <temp>°C · CPU Fan <rpm> RPM` and `GPU <temp|Sleeping> · GPU Fan <rpm> RPM`) while keeping wake-safe RTX 5060 behavior and all existing functionality unchanged.
   - Built, verified (`15/15` unit tests + live Cinnamon tray verification), and installed `dist/loq-fan-control_0.1.7_all.deb`.
