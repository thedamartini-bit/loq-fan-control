# Lenovo LOQ 15AHP10 (83JG) — Hardware Spec & Linux 7.0 Fan Control Index

> [!NOTE]
> **Updated for Verified Target System:**
> - **Model:** Lenovo LOQ 15AHP10 — Machine Type **`83JG`**, Motherboard `LNVNB161216`, BIOS prefix **`R8CN**WW`** (e.g., `R8CN23WW`, `R8CN25WW`)
> - **OS & Kernel:** Linux Mint 22.3 Cinnamon (64-bit, Ubuntu 24.04 base) on **Linux Kernel `7.0.0-44-generic`**

---

## 1. Hardware Specifications (PSREF & Firmware Verified)

| Subsystem | Specification | Thermal / Linux Interfacing Notes |
| :--- | :--- | :--- |
| **Model / Machine Type** | **Lenovo LOQ 15AHP10** (`83JG`) | DMI Product: `83JG`, SKU: `LENOVO_MT_83JG_BU_idea_FM_LOQ 15AHP10` |
| **BIOS Branch** | `R8CN**WW` (e.g., `R8CN23WW`, `R8CN25WW`) | EC firmware uses WMI3 (`WMAA`/`WMAB`/`WMAE`); IC temp (`WMAE 0x05010000`) is constant `0` (`skip_ic_temp = true`) |
| **Embedded Controller (EC)** | **ITE IT5508** (`EC Chip ID: 0x5508`) on eSPI/LPC | **Raw EC RAM offsets are misaligned/unsafe** — use ACPI/WMI3 exclusively |
| **Processor (CPU)** | **AMD Ryzen 7 250** (8C / 16T, 3.3–5.1 GHz, 8 MB L2 / 16 MB L3, 4 nm Zen 4 *Hawk Point*, Socket FP8) | **Nominal TDP: 28 W** (LOQ `R8CN` PPT ~41 W, Long PPL 43 W, Short PPL 53 W). **TjMax: 100 °C**. Sensors: `k10temp` (`Tctl`) + RAPL `energy_uj` |
| **Integrated GPU (iGPU)** | **AMD Radeon 780M** (12 CUs, RDNA 3) + Ryzen AI NPU (16 TOPS) | Mainline `amdgpu` hwmon |
| **Discrete GPU (dGPU)** | **NVIDIA GeForce RTX 5060 Laptop GPU** (8 GB GDDR7, 2497 MHz boost, **100 W TGP**, 572 AI TOPS, Blackwell) | Requires `nvidia-open` driver. Thermal throttle starts ~86–87 °C (target sustained `< 82 °C`). Check PCI `runtime_status` before polling NVML to avoid waking a suspended dGPU |
| **Cooling Architecture** | **Lenovo LOQ Hyperchamber Cooling** — dual fans (**2 fans**: CPU + GPU), 3D copper heat pipes, die-cast copper block, **LA1 AI chip** | `fan1` = CPU, `fan2` = GPU. Firmware `WQA7` max RPM ladder on `R8CN`: **4500/4600 RPM** or **5500/5700 RPM** |
| **Memory & Storage** | 2× DDR5-5600 SODIMM (up to 32 GB factory); 2× M.2 2280 slots (1× PCIe 4.0×4 + 1× PCIe 4.0×2) | Standard Linux hwmon (`spd5118`, `nvme`) |
| **Display** | 15.6" FHD 144 Hz IPS or WQHD 165 Hz IPS (G-SYNC, 100% sRGB) | — |
| **Battery & Power** | 60 Wh or 80 Wh Li-ion; 170 W or 245 W Slim Tip AC adapter; USB-C PD 65–100 W | Custom fan curve / full-speed control requires AC power + Custom mode (`0xFF`) |

---

## 2. Linux Kernel `7.0.0-44-generic` Fan Control Architecture

Because your system runs **Linux Kernel 7.0.0**, you have **two complementary kernel pathways**:

| Pathway | Kernel Driver(s) | Capabilities on `83JG` (`R8CN`) | Tradeoffs |
| :--- | :--- | :--- | :--- |
| **Mainline Kernel 7.0 (Built-in, Zero DKMS)** | `lenovo-wmi-gamezone`, `lenovo-wmi-other`, `lenovo-wmi-capdata`, `lenovo-wmi-events` | • Live `fan1_input` / `fan2_input` RPM + `fan{1,2}_min`/`max`/`div` via `lenovo_wmi_other` hwmon<br>• Hardware thermal mode switching (`low-power` / `balanced` / `performance` / `custom`) synced with `Fn+Q`<br>• Direct RPM target (`fan{1,2}_target`) in Custom mode | Writing `fanX_target` on IT5508 (`0x5508`) can be a **one-way EC latch** (EC stays in manual target mode until cold 30 s power-button EC reset). Must only be used with an active thermal failsafe daemon! |
| **`legion-laptop` DKMS (`LenovoLegionLinux` `v0.1.8+`, commit `8b7e94f`)** | `legion_laptop` (`model_r8cn`) alongside mainline `lenovo-wmi-gamezone` | • DSDT-validated **10-point WMI3 level fan table** (`WMAB` `0x05`/`0x06`, levels `0–10`) in Custom mode<br>• Firmware RPM ladder readout (`WQA7`)<br>• Custom-mode-gated `fan_fullspeed` toggle<br>• Does **not** trigger the `fanX_target` one-way latch | Requires compiling/installing `LenovoLegionLinux` DKMS module from `main` |

Our app supports **both backends automatically** (auto-detecting what is active at startup, plus a `--simulate` dry-run mode for safe testing).

---

## 3. Acoustic-First Dynamic Quiet Mode Design (Ryzen 7 250 + RTX 5060)

Designed specifically for noise-sensitive use on the **28 W TDP Ryzen 7 250** (100 °C TjMax) + **100 W TGP RTX 5060** (87 °C throttle):

1. **Spike Rejection (EMA Smoothing):** Dual-rate exponential moving average ignores brief 1–2 second CPU boost bursts so fans do not rev up when opening apps or browser tabs.
2. **TDP / Power-Headroom Anticipation:** Monitors live CPU package power (RAPL `energy_uj` vs. 28 W TDP / 43 W long PPT) and wake-safe GPU power (vs. 100 W TGP). When sustained power exceeds ~80% of nominal TDP (e.g., `> 22 W` CPU or `> 45 W` GPU for > 4 s), applies a smooth feed-forward thermal bias so fans ramp **early and gently** at low pitch instead of waiting for thermal saturation and blasting loudly.
3. **Asymmetric Hysteresis + Slew-Rate Limiting:**
   - Normal ramp-up: max `+1` level (or `+200 RPM`) per control step for smooth, imperceptible transitions.
   - Ramp-down: requires **5 °C cooling hysteresis** AND **8 seconds dwell time** before stepping down — eliminates fan hunting/pulsing.
4. **Progressive Thermal Safety Envelope:**
   - Smooth progressive curve from whisper/0 RPM (`< 52 °C`) through low-noise steps (`52–78 °C`), ramping gradually above `78 °C`.
   - **Hard Safety Override:** At `CPU ≥ 92 °C` (8 °C below 100 °C TjMax) or `GPU ≥ 83 °C`, bypasses acoustic rate limits and immediately escalates cooling to keep silicon strictly within safe specifications.
