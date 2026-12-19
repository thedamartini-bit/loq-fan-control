#!/bin/sh
# /lib/systemd/system-sleep/loq-fan-control
# Restores saved LOQ 15AHP10 fan mode & curve immediately after suspend/hibernate resume.

case "$1" in
    post)
        /usr/bin/pkill -USR1 -f "loq_fan_control.daemon" 2>/dev/null || true
        ;;
esac
exit 0
