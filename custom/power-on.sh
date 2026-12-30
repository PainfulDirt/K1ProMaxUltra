#!/bin/sh
# Runs in the background from k1max-boot.sh when the printer is switched on:
# waits until Klipper is ready, then _POWER_ON_PREHEAT (tuning.cfg) warms the
# bed up when the switch Power_On_Preheat is on. Does nothing when the system
# has been up for longer (k1max-boot.sh run by hand or by an update).
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"
k1_init
up=$(cut -d. -f1 "$R/proc/uptime" 2> /dev/null)
[ -n "$up" ] && [ "$up" -lt 300 ] || exit 0
i=0
while [ "$i" -lt 120 ]; do
    case "$(k1_klippy_state)" in
        ready*)
            # the saved switches are back 1 s after ready (_SWITCHES_RESTORE)
            sleep "$POLL"
            k1_gcode "_POWER_ON_PREHEAT"
            exit 0
            ;;
    esac
    i=$((i + 1))
    sleep "$POLL"
done
exit 0
