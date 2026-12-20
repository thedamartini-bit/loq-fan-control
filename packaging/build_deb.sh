#!/usr/bin/env bash
set -euo pipefail
umask 022

# Builds a clean native .deb package for Linux Mint 22.3 (Ubuntu 24.04 Noble)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PKG_NAME="loq-fan-control"
VERSION="0.1.7"
BUILD_ROOT="$PROJECT_DIR/dist/deb_stage/${PKG_NAME}_${VERSION}_all"
OUT_DEB="$PROJECT_DIR/dist/${PKG_NAME}_${VERSION}_all.deb"

rm -rf "$BUILD_ROOT"
mkdir -p \
    "$BUILD_ROOT/DEBIAN" \
    "$BUILD_ROOT/usr/lib/python3/dist-packages" \
    "$BUILD_ROOT/usr/bin" \
    "$BUILD_ROOT/etc/modprobe.d" \
    "$BUILD_ROOT/etc/udev/rules.d" \
    "$BUILD_ROOT/lib/systemd/system-sleep" \
    "$BUILD_ROOT/usr/lib/systemd/user" \
    "$BUILD_ROOT/usr/share/applications" \
    "$BUILD_ROOT/usr/share/icons/hicolor/scalable/apps" \
    "$BUILD_ROOT/usr/share/icons/hicolor/scalable/status" \
    "$BUILD_ROOT/usr/share/icons/hicolor/24x24/status" \
    "$BUILD_ROOT/usr/share/icons/hicolor/48x48/apps"

cp -r "$PROJECT_DIR/loq_fan_control" "$BUILD_ROOT/usr/lib/python3/dist-packages/"
find "$BUILD_ROOT/usr/lib/python3/dist-packages/loq_fan_control" -name "__pycache__" -exec rm -rf {} +

cat > "$BUILD_ROOT/usr/bin/loq-fan-control" <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.ui.app_window import main
sys.exit(main())
EOF
cat > "$BUILD_ROOT/usr/bin/loq-fan-daemon" <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.daemon import main
sys.exit(main())
EOF
cat > "$BUILD_ROOT/usr/bin/loq-fan-cli" <<'EOF'
#!/usr/bin/python3
import sys
from loq_fan_control.cli import main
sys.exit(main())
EOF
chmod 0755 "$BUILD_ROOT/usr/bin/loq-fan-"*

install -m 644 "$SCRIPT_DIR/lenovo-wmi-other.conf" "$BUILD_ROOT/etc/modprobe.d/lenovo-wmi-other.conf"
install -m 644 "$SCRIPT_DIR/70-loq-fan-control.rules" "$BUILD_ROOT/etc/udev/rules.d/70-loq-fan-control.rules"
install -m 755 "$SCRIPT_DIR/loq-fan-control-resume.sh" "$BUILD_ROOT/lib/systemd/system-sleep/loq-fan-control"
install -m 644 "$SCRIPT_DIR/loq-fan-control.service" "$BUILD_ROOT/usr/lib/systemd/user/loq-fan-control.service"
install -m 644 "$SCRIPT_DIR/loq-fan-control.desktop" "$BUILD_ROOT/usr/share/applications/loq-fan-control.desktop"
install -m 644 "$PROJECT_DIR/loq_fan_control/ui/icons/loq-fan-control.svg" "$BUILD_ROOT/usr/share/icons/hicolor/scalable/apps/loq-fan-control.svg"
install -m 644 "$PROJECT_DIR/loq_fan_control/ui/icons/loq-fan-control-tray.svg" "$BUILD_ROOT/usr/share/icons/hicolor/scalable/status/loq-fan-control-tray.svg"
python3 - "$PROJECT_DIR/loq_fan_control/ui/icons" "$BUILD_ROOT/usr/share/icons/hicolor" <<'PYEOF'
import sys
from pathlib import Path
import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
GdkPixbuf.Pixbuf.new_from_file_at_scale(str(src / "loq-fan-control-tray.svg"), 24, 24, True).savev(
    str(dst / "24x24/status/loq-fan-control-tray.png"), "png", [], []
)
GdkPixbuf.Pixbuf.new_from_file_at_scale(str(src / "loq-fan-control.svg"), 48, 48, True).savev(
    str(dst / "48x48/apps/loq-fan-control.png"), "png", [], []
)
PYEOF

cat > "$BUILD_ROOT/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, gir1.2-ayatanaappindicator3-0.1
Maintainer: LOQ Fan Control Contributors <noreply@example.invalid>
Description: Native Linux Mint dynamic fan controller for Lenovo LOQ 15AHP10
 Acoustic-first GTK3 desktop application, Cinnamon tray indicator, and
 background daemon tailored for the Lenovo LOQ 15AHP10 (83JG / R8CN /
 Ryzen 7 250 / RTX 5060) on Linux Kernel 7.0+.
EOF

cat > "$BUILD_ROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if ! grep -qx "lenovo_wmi_other" /sys/class/hwmon/hwmon*/name 2>/dev/null; then
    if lsmod 2>/dev/null | grep -q "^lenovo_wmi_other "; then
        modprobe -r lenovo_wmi_gamezone lenovo_wmi_other 2>/dev/null || true
        modprobe lenovo_wmi_other expose_all_fans=1 2>/dev/null || true
        modprobe lenovo_wmi_gamezone 2>/dev/null || true
    fi
fi
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
    udevadm trigger --subsystem-match=platform-profile --subsystem-match=hwmon --subsystem-match=platform --subsystem-match=powercap || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 0755 "$BUILD_ROOT/DEBIAN/postinst"

mkdir -p "$(dirname "$OUT_DEB")"
dpkg-deb --build --root-owner-group "$BUILD_ROOT" "$OUT_DEB"
echo "Built package: $OUT_DEB"
