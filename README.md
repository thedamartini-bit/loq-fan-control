# LOQ Fan Control — Native Linux Mint 22.3 Dynamic Fan Controller

A native **Python + GTK3** fan control application, Cinnamon system tray indicator, and background daemon engineered specifically for the **Lenovo LOQ 15AHP10 (`Type 83JG`, BIOS `R8CN`, AMD Ryzen 7 250 + NVIDIA RTX 5060)** running on **Linux Mint 22.3 Cinnamon (Kernel `7.0.0-44-generic`)**.

## Key Features
- **Acoustic-First Dynamic Quiet Mode** (designed for noise-sensitive users):
  - **Boost Spike Rejection:** Dual-rate EMA smoothing ignores short 1–2 second Ryzen 7 250 boost bursts so fans stay calm during everyday browsing.
  - **TDP / TGP Power-Headroom Anticipation:** Reads live CPU package power (RAPL vs. **28 W nominal TDP / 43 W long PPT**) and wake-safe RTX 5060 power (vs. **100 W TGP**). When sustained load approaches TDP, fans gradually pre-ramp at low pitch *before* silicon saturates and requires loud high-RPM blasts.
  - **Zero-Hunt Asymmetric Hysteresis & Dwell:** Requires both a configurable temperature drop (default `5 °C`) and minimum dwell window (default `8 s`) before stepping down, with smooth `±1` level slew limiting.
  - **Hard Thermal Safety Envelope:** Immediately bypasses acoustic damping if raw CPU reaches `92 °C` (8 °C below `100 °C` TjMax) or RTX 5060 reaches `83 °C` (below `87 °C` throttle).
  - **Zero-RPM vs. Steady Whisper Floor:** Toggle between silent **0 RPM** idle below `56 °C` (hardware-verified on `R8CN26WW` WMI3 Level 1) or a continuous whisper floor (`1100 / 1400 RPM`) to avoid start/stop bearing transitions.
- **Wake-Safe Telemetry:** Checks NVIDIA PCI `runtime_status` before querying NVML so the RTX 5060 is **never** woken up when idle/suspended on battery.
- **Dual Kernel 7.0+ Backends (Zero Raw EC Pokes):**
  - **Mainline Linux 7.0 (`lenovo-wmi-gamezone` + `lenovo-wmi-other`)** — works out of the box with zero DKMS compilation (`Safe Profile Auto-Scaling` default with zero EC latch risk, plus explicit opt-in `Precision Direct-RPM` via `fanX_target`).
  - **`LenovoLegionLinux` (`legion-laptop` DKMS `v0.1.8+` / `model_r8cn`)** — automatically detected when installed to unlock reversible 10-point WMI3 `WMAB` speed-level tables (`0–10`) and Custom-mode-gated `Max Cooling`.
- **Native Mint Cinnamon Integration:** GTK3 UI respecting Mint-Y themes, interactive Cairo 10-point curve editor with live crosshair, Cinnamon tray applet (`AyatanaAppIndicator3`), `Fn+Q` hardware profile sync, and automatic boot + suspend/resume restoration.

## Quick Install on Linux Mint 22.3

```bash
# Option A: Install via the built-in installer script
chmod +x packaging/install.sh
./packaging/install.sh

# Option B: Build and install the native .deb package
chmod +x packaging/build_deb.sh
./packaging/build_deb.sh
sudo apt install ./dist/loq-fan-control_0.1.5_all.deb
systemctl --user enable --now loq-fan-control.service
```

## Usage

```bash
# 1. Inspect detected hardware, WMI GUIDs, and sysfs write permissions
loq-fan-cli probe

# 2. Check live telemetry & Dynamic Quiet engine status
loq-fan-cli status

# 3. Launch the native desktop app
loq-fan-control

# 4. Dry-run with the built-in Ryzen 7 250 + RTX 5060 thermal simulator
loq-fan-control --simulate
```

## Optional: Installing `LenovoLegionLinux` (`model_r8cn`) for Hardware 10-Point WMI3 Tables & True `0 RPM`
Your Linux Kernel `7.0.0-44-generic` works out of the box using mainline `lenovo-wmi-gamezone` + `lenovo-wmi-other`. To unlock native reversible 10-point hardware WMI3 curves (`WMAB`) — including verified **true `0 RPM` silent idle** on `R8CN26WW` (Firmware Level 1) and the `Max Cooling` (`fan_fullspeed`) toggle with zero `fanX_target` EC latch risk — install `johnfanv2/LenovoLegionLinux` from `main` (commit `8b7e94f` or newer, which enables DSDT-validated `model_r8cn` WMI3 curves for `83JG`). If **Secure Boot** is enabled, enroll `/var/lib/shim-signed/mok/MOK.der` via `sudo mokutil --import /var/lib/shim-signed/mok/MOK.der` and confirm on reboot. `loq-fan-control` will automatically detect `legion_laptop` and switch to `CompositeLenovoBackend`.

## Calibrated Live Results (`v0.1.5` on LOQ 15AHP10 `83JG` / `R8CN26WW`)
- **Idle (`44–49 °C`, `4–10 W`):** `0 / 0 RPM` (dead silent up to `56 °C`)
- **Sustained `40 W` CPU PPT (`50 W` short burst):** Smooth ramp to `2100 / 2400 RPM`, stabilizing at `69.6–71.5 °C` (peak `79.2 °C`, >20 °C below `100 °C` TjMax)
- **Cooldown to `0 RPM`:** Smooth `20 s` step-down with `5 °C` hysteresis and zero fan hunting
