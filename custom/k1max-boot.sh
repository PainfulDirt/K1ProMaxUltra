#!/bin/sh
# Recreate the K1 Max customisations that live outside printer_data.
# Runs at boot from /etc/init.d/S54k1max (before Klipper) and after updates.
#   k1max-boot.sh [all]   links, pre-push hook, eth0, ssh, cron, background jobs
#   k1max-boot.sh links   plugin links (and the pre-push hook) only
#   k1max-boot.sh ssh     authorized_keys sync and the keys-only guard only
#   k1max-boot.sh cron    merge custom/crontab into root's crontab only
#   k1max-boot.sh check   change nothing; print OK|FAIL lines, exit 1 on a FAIL
# Logs to printer_data/logs/k1max_boot.log.
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

# The Kalico plugins linked from $C into klippy/plugins. One line: ci/ parses
# it. lidar_serial has no config section (lidar.py imports it) and
# lidar_checks is imported by lidar.py. lidar-bridge.py and lidar-direct.py
# are daemons started by lidar-start.sh and are never linked.
PLUGINS="twist_touch nozzle_growth keep_out lidar lidar_serial nozzle_wipe flush_monitor probe_retry filament_store start_report bed_screw_watch hotend_guard lidar_checks shaper_remote phase_remote chopper_tune"

log() {
    echo "$1"
    k1_log "$LOGS/k1max_boot.log" "$1"
}

listed() {
    for _p in $PLUGINS; do
        [ "$1" = "$_p.py" ] && return 0
    done
    return 1
}

# 0 iff klipper-phase-correction is installed and Kalico has motion_queuing,
# which it needs (O9); otherwise [phase_correction] would stop Klipper
pc_on() {
    [ -d "$DATA/phase-correction/phase_correction" ] &&
        [ -f "$KLIPPER/klippy/extras/motion_queuing.py" ]
}

# the links in $PLUG that point into $C (their names, one per line)
links_into_custom() {
    for _l in "$PLUG"/*; do
        [ -L "$_l" ] || continue
        case "$(readlink "$_l")" in
            "$C"/*) basename "$_l" ;;
        esac
    done
}

do_links() {
    # Kalico loads the plugins from klippy/plugins; a Kalico reinstall deletes
    # the links, and Klipper will not start without them
    if [ -d "$PLUG" ]; then
        for p in $PLUGINS; do
            if [ -f "$C/$p.py" ]; then
                ln -sf "$C/$p.py" "$PLUG/$p.py"
            else
                log "WARN plugin $p.py missing"
            fi
        done
        # retired plugins and daemons (lidar-bridge.py, lidar-direct.py)
        links_into_custom > "$RUN/k1max-boot.links.$$"
        while IFS= read -r n; do
            listed "$n" && continue
            rm -f "$PLUG/$n" && log "removed stale plugin link $n"
        done < "$RUN/k1max-boot.links.$$"
        rm -f "$RUN/k1max-boot.links.$$"

        # klipper-phase-correction: the plugin and the [phase_correction]
        # include in /usr/data/k1max/, only where it can load (O9)
        if pc_on; then
            ln -sfn "$DATA/phase-correction/phase_correction" "$PLUG/phase_correction"
            mkdir -p "$K1DIR"
            ln -sfn "$C/phase_correction.cfg" "$K1DIR/phase_correction.cfg"
            [ -f "$CONFIG/phase_correction/profile.json" ] ||
                log "WARN phase correction has no profile: run PHASE_CORRECTION_CALIBRATE"
        else
            [ -L "$PLUG/phase_correction" ] && rm -f "$PLUG/phase_correction"
            [ -L "$K1DIR/phase_correction.cfg" ] && rm -f "$K1DIR/phase_correction.cfg"
            log "phase correction not installed: [phase_correction] left out"
        fi
    else
        log "WARN no $PLUG: plugins not linked"
    fi

    # retire Pellcorp's time-based Bed_Warp_Stabilisation (Adaptive Glass Soak
    # measures instead): rename it so Fluidd hides it, and keep it off.
    # Pellcorp updates restore start_end.cfg, so this runs at every boot
    SE=$CONFIG/start_end.cfg
    if grep -q "output_pin Bed_Warp_Stabilisation" "$SE" 2> /dev/null; then
        sed -i 's/output_pin Bed_Warp_Stabilisation/output_pin _Bed_Warp_Stabilisation/g' "$SE"
    fi
    [ -f "$SE" ] &&
        sed -i '/^\[output_pin _Bed_Warp_Stabilisation\]/,/^\[/ s/^value: .*/value: 0/' "$SE"

    # the boot script itself, in case the root filesystem was reset
    if ! cmp -s "$C/S54k1max" "$R/etc/init.d/S54k1max"; then
        mkdir -p "$R/etc/init.d"
        cp "$C/S54k1max" "$R/etc/init.d/S54k1max" &&
            chmod 755 "$R/etc/init.d/S54k1max" && log "installed /etc/init.d/S54k1max"
    fi
    return 0
}

# the O4 secret scan before config-overrides.sh pushes to GitHub
do_hook() {
    [ -e "$REPO/.git" ] || return 0
    sh "$C/prepush-scan.sh" --install-hook "$REPO" > /dev/null 2>&1 ||
        log "WARN pre-push hook not installed in $REPO"
    return 0
}

# PREFIX -> dotted netmask (24 -> 255.255.255.0)
prefix_mask() {
    _pm_n=$1 _pm_out=
    for _pm_i in 1 2 3 4; do
        if [ "$_pm_n" -ge 8 ]; then
            _pm_o=255
            _pm_n=$((_pm_n - 8))
        else
            _pm_o=$((256 - (1 << (8 - _pm_n))))   # 0 when _pm_n is 0
            _pm_n=0
        fi
        _pm_out=$_pm_out${_pm_out:+.}$_pm_o
    done
    echo "$_pm_out"
}

# the printer side of the Ethernet link to the Pi (k1max-net.env). The
# address is added to whatever eth0 already has; /etc/network/interfaces is
# never edited.
do_eth0() {
    NET=$C/k1max-net.env
    addr=$(k1_conf_get "$NET" ETH0_ADDR "")
    prefix=$(k1_conf_get "$NET" ETH0_PREFIX "")
    if [ -z "$addr" ] || [ -z "$prefix" ]; then
        log "WARN eth0: no ETH0_ADDR/ETH0_PREFIX in $NET"
        return 0
    fi
    if command -v ip > /dev/null 2>&1; then
        if ! ip -4 addr show dev eth0 2> /dev/null | grep -qF "inet $addr/$prefix "; then
            ip addr add "$addr/$prefix" dev eth0 && log "eth0: added $addr/$prefix"
        fi
        ip link set eth0 up
    else
        mask=$(prefix_mask "$prefix")
        if ifconfig 2> /dev/null | grep -Eq "inet (addr:)?$addr "; then
            return 0
        fi
        if ifconfig eth0 2> /dev/null | grep -q "inet "; then
            ifconfig eth0:k1 "$addr" netmask "$mask" up && log "eth0:k1: added $addr"
        else
            ifconfig eth0 "$addr" netmask "$mask" up && log "eth0: added $addr"
        fi
    fi
    return 0
}

DROPBEAR_HEADER="# managed by k1max-boot.sh (keys-only: delete config/k1max_ssh_keys_only and reboot to undo)"

# key types the running dropbear accepts (an extended regex): K1's dropbear
# 2019.78 takes ecdsa-sha2-nistp* and ssh-rsa; ssh-ed25519 only when
# `dropbear -h` names ed25519 among its host key types. sk-* never.
usable_key_types() {
    _ut='ecdsa-sha2-nistp[0-9]+|ssh-rsa'
    if command -v dropbear > /dev/null 2>&1 &&
        dropbear -h 2>&1 | grep -qi ed25519; then
        _ut="$_ut|ssh-ed25519"
    fi
    echo "$_ut"
}

# 0 iff FILE holds a key line (as the merge copies it: type first) of a
# type matching the regex TYPES
has_usable_key() {
    grep -Eq "^($2)[[:space:]]+[A-Za-z0-9+/]" "$1" 2> /dev/null
}

# Restart dropbear in its own session with SIGHUP ignored: run from an SSH
# session (README checklist), S50dropbear may end that session too, and the
# restart must still finish. If nothing listens on port 22 a moment later
# (start-stop-daemon may still have seen the old pid), start it once more.
restart_dropbear() {
    # shellcheck disable=SC2016  # $1 and $2 expand in the inner shell
    setsid sh -c 'trap "" HUP INT
        sh "$1" restart
        sleep "$2"
        netstat -ltn 2> /dev/null | grep -Eq ":22[[:space:]].*LISTEN" ||
            sh "$1" start' _ "$INIT" "$POLL" < /dev/null > /dev/null 2>&1 &
    wait $!
}

# O1/O2: root's authorized_keys gets every key of $K1DIR/authorized_keys (a
# union: no key is ever removed). Keys-only (dropbear -s) applies only with
# the marker, at least one key in $K1DIR/authorized_keys of a type this
# dropbear accepts (usable_key_types), and an S50dropbear that reads DROPBEAR_ARGS;
# deleting the marker undoes it at the next boot.
do_ssh() {
    if [ -z "$R" ] && [ ! -d /usr/data/printer_data ]; then
        log "WARN ssh: not a K1 (no /usr/data/printer_data), nothing changed"
        return 0
    fi
    home=$(awk -F: '$1 == "root" { print $6; exit }' "$R/etc/passwd" 2> /dev/null)
    [ -n "$home" ] || home=/root
    SSHD=$R$home/.ssh
    AK=$SSHD/authorized_keys
    SRC=$K1DIR/authorized_keys

    if [ -f "$SRC" ] || [ -f "$AK" ]; then
        mkdir -p "$SSHD" && chmod 700 "$SSHD"
        # awk 1: a last line without newline must not run into the next key
        old_n=0
        [ -f "$AK" ] && old_n=$(awk '!seen[$0]++' "$AK" | wc -l)
        if ! { [ -f "$AK" ] && awk 1 "$AK"
               grep -E '^(ssh-|ecdsa-|sk-)' "$SRC" 2> /dev/null; } |
                awk '!seen[$0]++' > "$AK.k1new" ||
                [ "$(wc -l < "$AK.k1new")" -lt "$old_n" ]; then
            rm -f "$AK.k1new"
            log "WARN ssh: could not write $AK.k1new, authorized_keys unchanged"
        elif [ -f "$AK" ] && cmp -s "$AK.k1new" "$AK"; then
            rm -f "$AK.k1new"
        else
            chmod 600 "$AK.k1new" && mv "$AK.k1new" "$AK" &&
                log "ssh: authorized_keys updated ($(grep -Ec '^(ssh-|ecdsa-|sk-)' "$AK") key line(s))"
        fi
        chmod 600 "$AK" 2> /dev/null
    fi

    DEF=$R/etc/default/dropbear
    INIT=$R/etc/init.d/S50dropbear
    want=no
    if [ -f "$CONFIG/k1max_ssh_keys_only" ]; then
        types=$(usable_key_types)
        if ! has_usable_key "$SRC" "$types"; then
            log "refusing keys-only: no key in $SRC of a type this dropbear accepts ($(echo "$types" | sed 's/-nistp\[0-9\]+/-*/; s/|/, /g')); password login stays on"
        elif ! grep -q DROPBEAR_ARGS "$INIT" 2> /dev/null; then
            log "refusing keys-only: S50dropbear does not read DROPBEAR_ARGS; password login stays on"
        else
            want=yes
        fi
    fi
    ours=yes
    if [ -f "$DEF" ] && [ "$(head -n 1 "$DEF")" != "$DROPBEAR_HEADER" ]; then
        ours=no
    fi
    changed=no
    if [ "$want" = yes ]; then
        if [ "$ours" = no ]; then
            log "refusing keys-only: $DEF is not managed by k1max-boot.sh, left alone"
        else
            mkdir -p "$(dirname "$DEF")"
            printf '%s\nDROPBEAR_ARGS="-s"\n' "$DROPBEAR_HEADER" > "$DEF.k1new"
            if cmp -s "$DEF.k1new" "$DEF"; then
                rm -f "$DEF.k1new"
            else
                mv "$DEF.k1new" "$DEF" && changed=yes &&
                    log "ssh: keys-only enabled (password login off)"
            fi
        fi
    elif [ -f "$DEF" ]; then
        if [ "$ours" = yes ]; then
            rm -f "$DEF" && changed=yes && log "ssh: keys-only disabled (password login on)"
        else
            log "ssh: $DEF is not managed by k1max-boot.sh, left alone"
        fi
    fi
    [ "$changed" = yes ] && restart_dropbear
    return 0
}

# merge $C/crontab into root's crontab: every line of ours (any older version)
# is dropped, foreign lines are kept; idempotent
do_cron() {
    mkdir -p "$R/etc/crontabs"
    CT=$R/etc/crontabs/root
    touch "$CT"
    { grep -v '/usr/data/pellcorp-overrides/custom/' "$CT"
      grep -v '^#' "$C/crontab" | grep .; } > "$CT.new"
    if cmp -s "$CT.new" "$CT"; then
        rm -f "$CT.new"
    else
        mv "$CT.new" "$CT"
        echo root >> "$R/etc/crontabs/cron.update"   # busybox crond: reload root's table
        log "crontab updated"
    fi
    pidof crond > /dev/null 2>&1 || crond -c "$R/etc/crontabs"
    return 0
}

do_bg() {
    # check-updates.sh --boot waits 10 minutes and for NTP itself
    sh "$C/check-updates.sh" --boot > /dev/null 2>&1 &
    # bed preheat after switching on, once Klipper is ready
    sh "$C/power-on.sh" > /dev/null 2>&1 &
    # LiDAR: keep it powered and start the open driver for lidar.py
    sh "$C/lidar-start.sh" > /dev/null 2>&1 &
    return 0
}

# --- check: read only ---------------------------------------------------------

do_check() {
    FAILS=0
    ok() { echo "OK $1"; }
    bad() { echo "FAIL $1"; FAILS=1; }
    if [ ! -d "$PLUG" ]; then
        bad "no $PLUG"
    else
        missing=
        n=0
        for p in $PLUGINS; do
            if [ ! -f "$C/$p.py" ]; then
                echo "WARN plugin $p.py missing"
                continue
            fi
            if [ -L "$PLUG/$p.py" ] && [ "$(readlink "$PLUG/$p.py")" = "$C/$p.py" ]; then
                n=$((n + 1))
            else
                missing="$missing $p.py"
            fi
        done
        if [ -n "$missing" ]; then
            bad "plugin links missing:$missing"
        else
            ok "plugin links ($n)"
        fi
        stale=
        for n in $(links_into_custom); do
            listed "$n" || stale="$stale $n"
        done
        if [ -n "$stale" ]; then
            bad "stale plugin links:$stale"
        else
            ok "no stale plugin links"
        fi
        if pc_on; then
            if [ -L "$PLUG/phase_correction" ] && [ -L "$K1DIR/phase_correction.cfg" ]; then
                ok "phase correction linked"
            else
                bad "phase correction installed but not linked"
            fi
        elif [ -L "$PLUG/phase_correction" ] || [ -L "$K1DIR/phase_correction.cfg" ]; then
            bad "phase correction linked but not installed (or no motion_queuing)"
        else
            ok "phase correction not installed, not linked"
        fi
    fi
    if cmp -s "$C/S54k1max" "$R/etc/init.d/S54k1max"; then
        ok "/etc/init.d/S54k1max"
    else
        bad "/etc/init.d/S54k1max differs from $C/S54k1max"
    fi
    return "$FAILS"
}

main() {
    k1_init
    PLUG=$KLIPPER/klippy/plugins
    mkdir -p "$RUN" 2> /dev/null
    case "${1:-all}" in
        all)
            log "boot: all"
            do_links
            do_hook
            do_eth0     # before lidar-start.sh (do_bg)
            do_ssh
            do_cron
            do_bg
            ;;
        links)
            do_links
            do_hook
            ;;
        ssh) do_ssh ;;
        cron) do_cron ;;
        check)
            do_check
            exit $?
            ;;
        *)
            echo "usage: k1max-boot.sh [all|links|check|ssh|cron]" >&2
            exit 2
            ;;
    esac
    exit 0
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
