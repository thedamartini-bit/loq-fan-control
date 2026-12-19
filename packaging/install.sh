#!/usr/bin/env bash
set -euo pipefail

# Native Linux Mint 22.3 Cinnamon installer for LOQ Fan Control (Lenovo LOQ 15AHP10)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

echo "==> Installing system dependencies (GTK3, Cairo, Ayatana AppIndicator3)..."
sudo apt-get update -qq
sudo apt-get install -y \
    python3 \
    python3-gi \
    python3-gi-cairo \
    gir1.2-gtk-3.0 \
    gir1.2-ayatanaappindicator3-0.1

echo "==> Installing loq-fan-control Python package into /usr/local..."
sudo /usr/bin/python3 -m pip install --break-system-packages --no-deps "$PROJECT_DIR" 2>/dev/null \
    || (cd "$PROJECT_DIR" && sudo /usr/bin/python3 -c "
import shutil, pathlib, sysconfig
purelib = pathlib.Path('/usr/local/lib/python3.12/dist-packages')
purelib.mkdir(parents=True, exist_ok=True)
dst = purelib / 'loq_fan_control'
if dst.exists():
    shutil.rmtree(dst)
shutil.copytree('loq_fan_control', dst)
")

echo "==> Installing CLI/GUI/Daemon launcher wrappers in /usr/bin..."
sudo tee /usr/bin/loq-fan-control >/dev/null <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.ui.app_window import main
sys.exit(main())
EOF
sudo tee /usr/bin/loq-fan-daemon >/dev/null <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.daemon import main
sys.exit(main())
EOF
sudo tee /usr/bin/loq-fan-cli >/dev/null <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.cli import main
sys.exit(main())
EOF
sudo chmod 0755 /usr/bin/loq-fan-control /usr/bin/loq-fan-daemon /usr/bin/loq-fan-cli

echo "==> Installing modprobe config for Kernel 7.0 live fan RPM telemetry..."
sudo install -Dm644 "$SCRIPT_DIR/lenovo-wmi-other.conf" /etc/modprobe.d/lenovo-wmi-other.conf
if ! grep -qx "lenovo_wmi_other" /sys/class/hwmon/hwmon*/name 2>/dev/null; then
    if lsmod | grep -q "^lenovo_wmi_other "; then
        sudo modprobe -r lenovo_wmi_gamezone lenovo_wmi_other 2>/dev/null || true
        sudo modprobe lenovo_wmi_other expose_all_fans=1 2>/dev/null || true
        sudo modprobe lenovo_wmi_gamezone 2>/dev/null || true
    fi
fi

echo "==> Installing udev rules for non-root fan & profile control..."
sudo install -Dm644 "$SCRIPT_DIR/70-loq-fan-control.rules" /etc/udev/rules.d/70-loq-fan-control.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=platform-profile --subsystem-match=hwmon --subsystem-match=platform --subsystem-match=powercap || true
# Apply immediately to legacy ACPI path if present
if [ -e /sys/firmware/acpi/platform_profile ]; then
    sudo chgrp sudo /sys/firmware/acpi/platform_profile || true
    sudo chmod 0664 /sys/firmware/acpi/platform_profile || true
fi

echo "==> Installing suspend/resume hook..."
sudo install -Dm755 "$SCRIPT_DIR/loq-fan-control-resume.sh" /lib/systemd/system-sleep/loq-fan-control

echo "==> Installing desktop entry and user systemd service..."
sudo install -Dm644 "$SCRIPT_DIR/loq-fan-control.desktop" /usr/share/applications/loq-fan-control.desktop
mkdir -p "$HOME/.config/systemd/user"
install -Dm644 "$SCRIPT_DIR/loq-fan-control.service" "$HOME/.config/systemd/user/loq-fan-control.service"
systemctl --user daemon-reload || true
systemctl --user enable --now loq-fan-control.service || true

echo ""
echo "Installation complete!"
echo "  - Run hardware probe:  loq-fan-cli probe"
echo "  - Launch GUI:          loq-fan-control"
echo "  - Launch simulator:    loq-fan-control --simulate"
