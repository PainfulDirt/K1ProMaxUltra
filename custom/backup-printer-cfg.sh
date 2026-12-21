#!/bin/sh
# Back up printer.cfg and variables.cfg before SAVE_CONFIG (FG17). Run by
# _CALIB_SAVE through [gcode_shell_command backup_printer_cfg].
#   backup-printer-cfg.sh           local copy, then a copy to the Pi
#   backup-printer-cfg.sh --no-pi   local copy only
# Always exits 0 and finishes well within 60 s (ping 2 s + 2 x
# K1MAX_PI_TIMEOUT (10) s), so a failure never blocks the save. Prints
# exactly one line:
#   backup_printer_cfg: local ok (<path>)|failed, pi ok|failed (<reason>)|skipped (<reason>)
# Local copies: /usr/data/backups/printer-cfg/{printer,variables}-<ts>.cfg
# (cleanup.sh keeps the last 20 of each).
# Pi copy: over dbclient with the key PI_KEY. /usr/data/k1max/backup.conf
# (KEY=value, read with sed, never sourced) may set PI_HOST (default
# HELPER_ADDR of k1max-net.env), PI_USER (k1backup), PI_DIR (k1max-cfg) and
# PI_KEY (/usr/data/.ssh/k1max_pi_ecdsa). No key file: the Pi copy is skipped.
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

# send FILE REMOTE_NAME: one dbclient call; exec, so the timeout's signal
# reaches dbclient itself
send() {
    exec "${K1MAX_DBCLIENT:-dbclient}" -y -i "$PI_KEY" "$PI_USER@$PI_HOST" \
        "mkdir -p $PI_DIR && cat > $PI_DIR/$2" < "$1" > /dev/null 2>&1
}

# 0 iff $1 is non-empty and holds only characters safe in a remote command
safe() {
    case "$1" in
        ''|*[!A-Za-z0-9._/@:-]*|-*) return 1 ;;
    esac
    return 0
}

pi_copy() {
    CONF=$K1DIR/backup.conf
    PI_HOST=$(k1_conf_get "$CONF" PI_HOST "$(k1_conf_get "$C/k1max-net.env" HELPER_ADDR 192.168.50.1)")
    PI_USER=$(k1_conf_get "$CONF" PI_USER k1backup)
    PI_DIR=$(k1_conf_get "$CONF" PI_DIR k1max-cfg)
    PI_KEY=$(k1_conf_get "$CONF" PI_KEY "$DATA/.ssh/k1max_pi_ecdsa")
    T=${K1MAX_PI_TIMEOUT:-10}
    case "$T" in
        ''|*[!0-9]*) T=10 ;;
    esac
    if [ ! -f "$PI_KEY" ]; then
        echo "skipped (not configured)"
        return
    fi
    safe "$PI_HOST" || { echo "failed (bad PI_HOST in backup.conf)"; return; }
    safe "$PI_USER" || { echo "failed (bad PI_USER in backup.conf)"; return; }
    safe "$PI_DIR" || { echo "failed (bad PI_DIR in backup.conf)"; return; }
    if ! k1_run_timeout 3 ping -c 1 -W 2 "$PI_HOST" > /dev/null 2>&1; then
        echo "failed (unreachable)"
        return
    fi
    sent=0
    for f in printer variables; do
        [ -f "$CONFIG/$f.cfg" ] || continue
        k1_run_timeout "$T" send "$CONFIG/$f.cfg" "$f-$ts.cfg" > /dev/null 2>&1
        rc=$?
        if [ "$rc" -eq 143 ]; then
            echo "failed (timeout)"
            return
        elif [ "$rc" -ne 0 ]; then
            echo "failed (dbclient exit $rc)"
            return
        fi
        sent=$((sent + 1))
    done
    if [ "$sent" -eq 0 ]; then
        echo "failed (no printer.cfg or variables.cfg)"
    else
        echo ok
    fi
}

main() {
    k1_init
    umask 077
    ts=$(date +%Y%m%d-%H%M%S)
    DIR=$BACKUPS/printer-cfg
    local_res="ok ($DIR/printer-$ts.cfg)"
    if ! mkdir -p "$DIR" 2> /dev/null ||
        ! cp "$CONFIG/printer.cfg" "$DIR/printer-$ts.cfg" 2> /dev/null ||
        ! cp "$CONFIG/variables.cfg" "$DIR/variables-$ts.cfg" 2> /dev/null; then
        local_res=failed
    fi
    if [ "${1:-}" = "--no-pi" ]; then
        pi_res="skipped (--no-pi)"
    else
        pi_res=$(pi_copy 2> /dev/null)
        [ -n "$pi_res" ] || pi_res="failed (internal error)"
    fi
    echo "backup_printer_cfg: local $local_res, pi $pi_res"
}

# sourced by the tests: functions only
[ -n "${K1MAX_SOURCE_ONLY:-}" ] && return 0
main "$@"
exit 0
