"""Background daemon for boot/resume restoration and continuous Dynamic Quiet fan control."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path

from .backends import detect_backend
from .config import DEFAULT_CONFIG_FILE, load_config
from .controller import FanController

LOG = logging.getLogger("loq_fan_daemon")


class FanDaemon:
    """Runs the dynamic fan control loop, detects sleep/resume gaps, and reloads config on SIGUSR1."""

    def __init__(self, simulate: bool = False, config_path: Path | None = None) -> None:
        self._config_path = config_path or DEFAULT_CONFIG_FILE
        self._backend = detect_backend(simulate=simulate)
        self._config = load_config(self._config_path)
        self._controller = FanController(backend=self._backend, config=self._config)
        self._running = True
        self._reload_requested = False
        self._last_config_mtime: float = self._get_config_mtime()

    def _get_config_mtime(self) -> float:
        try:
            return self._config_path.stat().st_mtime
        except OSError:
            return 0.0

    def _handle_stop(self, _signum: int, _frame: object) -> None:
        LOG.info("Shutdown signal received; stopping daemon.")
        self._running = False

    def _handle_reload(self, _signum: int, _frame: object) -> None:
        LOG.info("SIGUSR1 received; reloading config and re-applying fan profile.")
        self._reload_requested = True

    def _reload_if_changed(self, force: bool = False) -> None:
        mtime = self._get_config_mtime()
        if force or self._reload_requested or (mtime > 0 and mtime != self._last_config_mtime):
            self._reload_requested = False
            self._last_config_mtime = mtime
            self._config = load_config(self._config_path)
            self._controller.config = self._config
            self._controller.engine.reset()
            self._controller.apply_immediate()
            LOG.info("Applied mode=%s preset=%s", self._config.mode.value, self._config.active_preset)

    def run(self, once: bool = False) -> int:
        signal.signal(signal.SIGTERM, self._handle_stop)
        signal.signal(signal.SIGINT, self._handle_stop)
        signal.signal(signal.SIGUSR1, self._handle_reload)

        LOG.info("Starting loq-fan-daemon using backend: %s", self._backend.capabilities.backend_name)
        if self._config.restore_on_boot or once:
            self._controller.apply_immediate()

        if once:
            status = self._controller.tick()
            LOG.info(
                "One-shot applied: mode=%s cpu=%.1f°C fan1=%dRPM fan2=%dRPM",
                status.active_mode.value,
                status.telemetry.cpu_temp_c,
                status.telemetry.fan1_rpm,
                status.telemetry.fan2_rpm,
            )
            return 0

        last_wall = time.time()
        while self._running:
            now_wall = time.time()
            # Detect suspend/resume reliably even without D-Bus dependencies
            if self._config.restore_on_resume and (now_wall - last_wall) > max(15.0, self._config.poll_interval_sec * 6):
                LOG.info("System resume detected (wall clock jump %.1fs); restoring fan settings.", now_wall - last_wall)
                self._controller.engine.reset()
                self._controller.apply_immediate()
            last_wall = now_wall

            self._reload_if_changed(force=False)
            status = self._controller.tick()
            if status.last_error:
                LOG.warning("Tick error: %s", status.last_error)

            time.sleep(self._config.poll_interval_sec)

        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LOQ 15AHP10 Dynamic Fan Control Daemon")
    parser.add_argument("--simulate", action="store_true", help="Run against the built-in LOQ 15AHP10 physics simulator")
    parser.add_argument("--once", action="store_true", help="Apply saved fan profile once and exit")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    daemon = FanDaemon(simulate=args.simulate, config_path=args.config)
    return daemon.run(once=args.once)


if __name__ == "__main__":
    sys.exit(main())
