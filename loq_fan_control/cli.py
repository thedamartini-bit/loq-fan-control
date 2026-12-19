"""Command-line interface (`loq-fan-cli`) for diagnostics, scripting, and mode control."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .backends import detect_backend
from .config import get_all_presets, load_config, save_config
from .controller import FanController
from .models import FanMode
from .sensors import probe_system, probe_to_dict


def cmd_probe(args: argparse.Namespace) -> int:
    probe = probe_system()
    if args.json:
        print(json.dumps(probe_to_dict(probe), indent=2))
        return 0

    print("=== Lenovo LOQ 15AHP10 Hardware & Kernel 7.0 Probe ===")
    print(f"OS:               {probe.os_pretty_name}")
    print(f"Kernel:           {probe.kernel_release}")
    print(f"DMI Product:      {probe.product_name} ({probe.product_version})")
    print(f"BIOS Version:     {probe.bios_version}")
    print(f"Platform Profile: {probe.platform_profile_path or 'Not detected'}")
    print(f"Profile Choices:  {', '.join(probe.platform_profile_choices) or 'None'}")
    print(f"Mainline HWMON:   {probe.lenovo_wmi_other_hwmon or 'Not detected'}")
    print(f"Legion HWMON:     {probe.legion_hwmon or 'Not detected'}")
    print(f"k10temp HWMON:    {probe.k10temp_hwmon or 'Not detected'}")
    print(f"NVIDIA PCI BDF:   {probe.nvidia_pci_bdf or 'Not detected'}")
    print("\nWMI GUIDs:")
    for name, present in probe.wmi_guids_present.items():
        mark = "OK" if present else "--"
        print(f"  [{mark}] {name}")
    if probe.writable_paths:
        print("\nSysfs Write Permissions:")
        for path, ok in probe.writable_paths.items():
            mark = "WRITABLE" if ok else "READ-ONLY (install udev rule)"
            print(f"  [{mark}] {path}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    backend = detect_backend(simulate=args.simulate)
    cfg = load_config(args.config)
    ctrl = FanController(backend=backend, config=cfg)
    st = ctrl.tick()
    t = st.telemetry
    d = st.decision
    if args.json:
        print(
            json.dumps(
                {
                    "backend": st.backend_name,
                    "mode": st.active_mode.value,
                    "strategy": st.applied_strategy,
                    "cpu_temp_c": t.cpu_temp_c,
                    "gpu_temp_c": t.gpu_temp_c,
                    "gpu_awake": t.gpu_awake,
                    "cpu_power_w": t.cpu_power_w,
                    "gpu_power_w": t.gpu_power_w,
                    "fan1_rpm": t.fan1_rpm,
                    "fan2_rpm": t.fan2_rpm,
                    "ac_online": t.ac_online,
                    "hardware_profile": t.hardware_profile,
                    "target_level": d.target_level if d else None,
                    "acoustic_state": d.acoustic_state if d else None,
                    "tdp_bias_c": d.tdp_bias_c if d else 0.0,
                },
                indent=2,
            )
        )
        return 0

    print(f"Backend:          {st.backend_name}")
    print(f"Mode:             {st.active_mode.label} ({st.applied_strategy})")
    print(f"Hardware Profile: {t.hardware_profile} | Power: {'AC' if t.ac_online else 'Battery'}")
    cpu_p = f"{t.cpu_power_w:.1f} W" if t.cpu_power_w is not None else "N/A"
    print(f"CPU (Ryzen 7):    {t.cpu_temp_c:.1f} °C | Power: {cpu_p} ({t.cpu_sensor_source})")
    if t.gpu_awake and t.gpu_temp_c is not None:
        gpu_p = f"{t.gpu_power_w:.1f} W" if t.gpu_power_w is not None else "N/A"
        print(f"GPU (RTX 5060):   {t.gpu_temp_c:.1f} °C | Power: {gpu_p} ({t.gpu_sensor_source})")
    else:
        print("GPU (RTX 5060):   Suspended (wake-safe, not polled)")
    print(f"Fans:             CPU Fan {t.fan1_rpm} RPM | GPU Fan {t.fan2_rpm} RPM (max {t.fan1_max_rpm}/{t.fan2_max_rpm})")
    if d is not None:
        print(
            f"Acoustic Engine:  {d.acoustic_state} -> Level {d.target_level}/10 "
            f"(eff {d.effective_temp_c:.1f} °C, TDP lead +{d.tdp_bias_c:.1f} °C)"
        )
    return 0


def cmd_mode(args: argparse.Namespace) -> int:
    backend = detect_backend(simulate=args.simulate)
    cfg = load_config(args.config)
    ctrl = FanController(backend=backend, config=cfg)
    mode = FanMode(args.mode)
    ctrl.set_mode(mode, persist=True)
    save_config(ctrl.config, args.config)
    print(f"Switched mode to: {mode.label}")
    if ctrl._last_error:
        print(f"Warning: {ctrl._last_error}", file=sys.stderr)
        return 1
    return 0


def cmd_presets(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    for preset in get_all_presets(cfg):
        marker = "*" if preset.name == cfg.active_preset else " "
        print(f" {marker} {preset.name}")
        if preset.description:
            print(f"     {preset.description}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="loq-fan-cli", description="Lenovo LOQ 15AHP10 Fan Control CLI")
    parser.add_argument("--simulate", action="store_true", help="Use built-in hardware simulator")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="Inspect DMI, BIOS, WMI GUIDs, and sysfs fan interfaces")
    p_probe.add_argument("--json", action="store_true")
    p_probe.set_defaults(func=cmd_probe)

    p_status = sub.add_parser("status", help="Show live temperatures, fan RPM, and Dynamic Quiet state")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_mode = sub.add_parser("mode", help="Set operating mode")
    p_mode.add_argument("mode", choices=[m.value for m in FanMode])
    p_mode.set_defaults(func=cmd_mode)

    p_presets = sub.add_parser("presets", help="List available fan curve presets")
    p_presets.set_defaults(func=cmd_presets)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
