"""Tests for the Acoustic-First Dynamic Quiet Engine (Ryzen 7 250 + RTX 5060)."""

from __future__ import annotations

from loq_fan_control.acoustic_engine import AcousticFanEngine
from loq_fan_control.config import BUILTIN_PRESETS
from loq_fan_control.models import AcousticSettings, Telemetry


def _make_telemetry(
    ts: float,
    cpu_temp: float = 46.0,
    gpu_temp: float | None = None,
    gpu_awake: bool = False,
    cpu_power_w: float | None = 10.0,
    gpu_power_w: float | None = None,
    ac_online: bool = True,
) -> Telemetry:
    return Telemetry(
        timestamp=ts,
        cpu_temp_c=cpu_temp,
        gpu_temp_c=gpu_temp,
        gpu_awake=gpu_awake,
        cpu_power_w=cpu_power_w,
        gpu_power_w=gpu_power_w,
        fan1_rpm=0,
        fan2_rpm=0,
        fan1_max_rpm=4600,
        fan2_max_rpm=4600,
        ac_online=ac_online,
        hardware_profile="low-power",
    )


def test_short_ryzen_boost_spike_is_rejected() -> None:
    """A 1.5s boost spike from 46°C to 72°C should not rev fans loudly."""
    curve = BUILTIN_PRESETS[0].normalized_points()
    engine = AcousticFanEngine(AcousticSettings())

    # Warm idle baseline
    d0 = engine.step(_make_telemetry(0.0, cpu_temp=46.0, cpu_power_w=8.0), curve)
    assert d0.target_level == 0

    # Brief 1.5s browser-tab spike to 72 °C at 26 W
    d_spike = engine.step(_make_telemetry(1.5, cpu_temp=72.0, cpu_power_w=26.0), curve)
    # EMA smooths 46 -> 52.5°C, and min_dwell_up_sec=2.0s holds quiet
    assert d_spike.target_level <= 1
    assert d_spike.tdp_bias_c == 0.0  # Sustained TDP timer < 4.0s

    # Immediately drops back to 47 °C
    d_after = engine.step(_make_telemetry(3.0, cpu_temp=47.0, cpu_power_w=9.0), curve)
    assert d_after.target_level <= 1


def test_sustained_tdp_approach_gradually_pre_ramps_fans() -> None:
    """Sustained CPU load approaching/exceeding 28W TDP should smoothly build TDP lead-in bias."""
    curve = BUILTIN_PRESETS[0].normalized_points()
    engine = AcousticFanEngine(AcousticSettings())

    levels: list[int] = []
    biases: list[float] = []
    t = 0.0
    # Hold moderate 70°C temp while drawing 38W (well into 28W TDP / 43W PPT envelope)
    for _ in range(12):
        decision = engine.step(_make_telemetry(t, cpu_temp=70.0, cpu_power_w=38.0), curve)
        levels.append(decision.target_level)
        biases.append(decision.tdp_bias_c)
        t += 2.0

    # Bias should start at 0 before sustained_sec (4s) and smoothly increase afterward
    assert biases[0] == 0.0
    assert biases[-1] > 4.0
    # Fan level should ramp smoothly (max +1 step per tick) rather than jumping abruptly
    assert levels[-1] > levels[0]
    for prev, nxt in zip(levels, levels[1:]):
        assert nxt - prev <= 1


def test_asymmetric_hysteresis_and_dwell_prevent_hunting() -> None:
    """Fans must not oscillate down until cooled past hysteresis AND held for min_dwell_down_sec."""
    curve = BUILTIN_PRESETS[0].normalized_points()
    settings = AcousticSettings(hysteresis_c=5.0, min_dwell_down_sec=8.0, tdp_anticipation_enabled=False)
    engine = AcousticFanEngine(settings)

    # Stabilize at 75 °C -> Level 3
    t = 0.0
    for _ in range(8):
        d = engine.step(_make_telemetry(t, cpu_temp=75.0), curve)
        t += 2.5
    assert d.target_level >= 3
    peak_level = d.target_level

    # Drop slightly to 72°C (within 5°C hysteresis) — must hold steady
    d_hold = engine.step(_make_telemetry(t, cpu_temp=72.0), curve)
    assert d_hold.target_level == peak_level

    # Cool down sharply to 55°C, wait 3s (< 8s dwell) — still holds
    t += 3.0
    d_dwell = engine.step(_make_telemetry(t, cpu_temp=55.0), curve)
    assert d_dwell.target_level == peak_level

    # After >= 8s dwell and EMA cooled past hysteresis, steps down gradually by -1
    for _ in range(6):
        t += 2.0
        d_cool = engine.step(_make_telemetry(t, cpu_temp=50.0), curve)
    assert d_cool.target_level < peak_level


def test_emergency_thermal_guard_overrides_cpu_and_gpu() -> None:
    """Raw CPU >= 92°C or RTX 5060 >= 83°C must immediately jump to Level 10."""
    curve = BUILTIN_PRESETS[0].normalized_points()

    # CPU emergency test
    eng_cpu = AcousticFanEngine(AcousticSettings())
    eng_cpu.step(_make_telemetry(0.0, cpu_temp=45.0), curve)
    d_cpu = eng_cpu.step(_make_telemetry(1.0, cpu_temp=93.0, cpu_power_w=45.0), curve)
    assert d_cpu.emergency_override is True
    assert d_cpu.target_level == 10
    assert d_cpu.recommended_hw_profile == "performance"

    # GPU emergency test (RTX 5060 at 84°C even while CPU is 68°C)
    eng_gpu = AcousticFanEngine(AcousticSettings())
    eng_gpu.step(_make_telemetry(0.0, cpu_temp=55.0, gpu_temp=55.0, gpu_awake=True), curve)
    d_gpu = eng_gpu.step(
        _make_telemetry(1.0, cpu_temp=68.0, gpu_temp=84.0, gpu_awake=True, gpu_power_w=95.0),
        curve,
    )
    assert d_gpu.emergency_override is True
    assert d_gpu.target_level == 10


def test_steady_whisper_floor_disables_zero_rpm() -> None:
    """When allow_zero_rpm_idle=False, minimum fan level must stay >= 1."""
    curve = BUILTIN_PRESETS[0].normalized_points()
    engine = AcousticFanEngine(AcousticSettings(allow_zero_rpm_idle=False))
    d = engine.step(_make_telemetry(0.0, cpu_temp=38.0, cpu_power_w=6.0), curve)
    assert d.target_level == 1
    assert d.target_rpm_fan1 > 0


def test_cool_awake_rtx5060_allows_zero_rpm_while_warm_gpu_scales_up() -> None:
    """An awake RTX 5060 idling at 48°C (4W) should still allow 0 RPM, while 74°C gets full +8°C margin."""
    curve = BUILTIN_PRESETS[0].normalized_points()
    engine = AcousticFanEngine(AcousticSettings())

    d_idle = engine.step(
        _make_telemetry(0.0, cpu_temp=46.0, gpu_temp=48.0, gpu_awake=True, cpu_power_w=8.0, gpu_power_w=4.0),
        curve,
    )
    assert d_idle.effective_temp_c == 48.0
    assert d_idle.target_level == 0

    eng_warm = AcousticFanEngine(AcousticSettings())
    d_warm = eng_warm.step(
        _make_telemetry(0.0, cpu_temp=60.0, gpu_temp=74.0, gpu_awake=True, cpu_power_w=15.0, gpu_power_w=60.0),
        curve,
    )
    assert d_warm.effective_temp_c == 82.0
    assert d_warm.target_level >= 4
