#!/bin/sh
# Update Pellcorp or Kalico, keeping this printer's customisations:
#   1. refuse while printing, or while another update or check runs
#   2. CONFIG_OVERRIDES: save your changes (and push them to GitHub)
#   3. snapshot: Pellcorp/Kalico heads, the config folder, klippy (with c_helper.so)
#   4. update
#   5. restore the Kalico plugin link, check the setup, then restart Klipper
#      (not when a print started meanwhile) and check it comes back
#   6. installer failed, setup check failed, or Klipper was ready before and
#      is not now (and no MCU power cycle is pending): roll back to the snapshot.
#      Never while a print runs, is paused or may run (state unknown): then
#      Klipper is left running and the report names the --rollback to run
# Usage: update.sh [--bg] [--dry-run] pellcorp|kalico
#        update.sh --snapshot-only         take a snapshot only
#        update.sh --rollback DIR          roll back to the snapshot DIR by hand
# Snapshots: /usr/data/backups/k1max-update-*, the last 2 are kept.
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

usage() {
    echo "usage: update.sh [--bg] [--dry-run] pellcorp|kalico | --snapshot-only | --rollback DIR"
    exit 1
}

# REPORT MSG: to the log (stdout) and to the console
report() {
    echo "$1"
    k1_say "$1"
}

# the installer, its output kept per run: the power-cycle hint comes only
# from this run's output (O6). Sets rc and fw_hint.
run_installer() {
    ilog=$RUN/k1max-installer.$$.log
    mkdir -p "$RUN"
    case "$what" in
        pellcorp)
            ( cd "$PELLCORP" && sh ./installer.sh --update ) > "$ilog" 2>&1
            ;;
        kalico)
            sh "$PELLCORP/installer.sh" --klipper-repo kalico "$kl_branch" > "$ilog" 2>&1
            ;;
    esac
    rc=$?
    cat "$ilog"
    fw_hint=no
    grep -q "power cycle" "$ilog" && fw_hint=yes
    rm -f "$ilog"
}

# poll Klipper after a (re)start; sets ok (yes/no) and s (state line)
wait_ready() {
    ok=no
    s=down
    i=0
    while [ "$i" -lt "${K1MAX_READY_TRIES:-40}" ]; do
        i=$((i + 1))
        sleep "$POLL"
        s=$(k1_klippy_state)
        case "$s" in
            ready*) ok=yes; break ;;
            error*|shutdown*) break ;;
        esac
    done
    echo "klipper: $s"
}

# tar_list DIR TARBALL LIST: pack the paths in LIST (relative to DIR). The
# names are passed as arguments: BusyBox tar may lack -T.
tar_list() {
    _td=$1 _tf=$2 _tl=$3
    set --
    while IFS= read -r _f; do
        set -- "$@" "$_f"
    done < "$_tl"
    [ $# -gt 0 ] || return 0
    tar -czf "$_tf" -C "$_td" "$@"
}

# config_tar TARBALL: pack the config folder: files under 5 MB (and links),
# no images, no G-code
config_tar() {
    ( cd "$CONFIG" && find . -path ./images -prune -o \
        \( -type f -size -5242880c ! -name '*.gcode' -o -type l \) -print ) > "$1.list" &&
        tar_list "$CONFIG" "$1" "$1.list"
    _ct_rc=$?
    rm -f "$1.list"
    return "$_ct_rc"
}

# snapshot_take WHAT: prints the snapshot DIR; 1 when refused or failed
snapshot_take() {
    # snapshots are kept by name: one stamped 2020 would be pruned at once
    if ! k1_clock_ok; then
        report "Update refused: the clock is not set (NTP has not synced yet)" >&2
        return 1
    fi
    min=${K1MAX_MIN_FREE_MB_UPDATE:-300}
    free=$(k1_free_mb "$DATA")
    if ! [ "${free:-0}" -ge "$min" ] 2> /dev/null; then
        report "Update refused: less than $min MB free on /usr/data" >&2
        return 1
    fi
    mkdir -p "$BACKUPS" || return 1
    stamp=$(date +%Y%m%d-%H%M%S)
    dir=$BACKUPS/k1max-update-$stamp
    n=1
    while [ -e "$dir" ]; do
        n=$((n + 1))
        dir=$BACKUPS/k1max-update-$stamp-$n
    done
    if ! (
        umask 077
        mkdir "$dir" && chmod 700 "$dir" || exit 1
        {
            echo "what=$1"
            echo "pellcorp_head=$(git -C "$PELLCORP" rev-parse HEAD 2> /dev/null)"
            echo "klipper_head=$(git -C "$KLIPPER" rev-parse HEAD 2> /dev/null)"
            echo "klipper_branch=$(git -C "$KLIPPER" rev-parse --abbrev-ref HEAD 2> /dev/null)"
            echo "pre_ready=$pre_ready"
        } > "$dir/info" || exit 1
        if [ -f "$DATA/pellcorp.done" ]; then
            cp "$DATA/pellcorp.done" "$dir/" || exit 1
        fi
        if [ -d "$CONFIG" ]; then
            config_tar "$dir/config.tar.gz" || exit 1
        fi
        # klippy without *.pyc, so c_helper.so (built by the installer) is in it
        if [ -d "$KLIPPER/klippy" ]; then
            ( cd "$KLIPPER" && find klippy -name __pycache__ -prune -o \
                \( ! -type d ! -name '*.pyc' \) -print ) > "$dir/.list" &&
                tar_list "$KLIPPER" "$dir/klippy.tar.gz" "$dir/.list" || exit 1
        fi
        rm -f "$dir/.list"
    ); then
        rm -rf "$dir"
        report "Update refused: the snapshot failed, see k1max_update.log" >&2
        return 1
    fi
    k1_keep_last 2 0 "$BACKUPS/k1max-update-" >&2
    if [ ! -f "$dir/info" ]; then
        report "Update refused: the snapshot failed (it was pruned at once: newer-named snapshots exist, check the clock)" >&2
        return 1
    fi
    echo "$dir"
}

# rollback_needed RC READY PRE_READY FW_HINT: yes or no
rollback_needed() {
    if [ "$1" != "0" ]; then
        echo yes
    elif [ "$2" = "yes" ]; then
        echo no        # Klipper is ready
    elif [ "$4" = "yes" ]; then
        echo no        # not ready only because the MCUs wait for a power cycle
    elif [ "$3" = "no" ]; then
        echo no        # it was not ready before the update either
    else
        echo yes
    fi
}

# 0 when Klipper may be stopped: no print is running or paused. An unknown
# print state counts as a print, unless Klipper itself is in error, shutdown
# or startup (it cannot print then). Sets rb_st to the print state.
stop_safe() {
    rb_st=$(k1_print_state)
    case "$rb_st" in
        standby|complete|cancelled|error) return 0 ;;
        printing|paused) return 1 ;;
    esac
    case "$(k1_klippy_state)" in
        error*|shutdown*|startup*) return 0 ;;
    esac
    return 1
}

# rollback DIR: back to the snapshot DIR without re-running the installer.
# Sets ok and s (wait_ready) and rb_sha (short sha of what was updated).
# Returns 1 and changes nothing (rb_why says why) when a print may be running
# (stop_safe) or the snapshot names no head to go back to.
rollback() {
    d=$1
    rb_what=$(k1_conf_get "$d/info" what "")
    pc_head=$(k1_conf_get "$d/info" pellcorp_head "")
    kl_head=$(k1_conf_get "$d/info" klipper_head "")
    kl_br=$(k1_conf_get "$d/info" klipper_branch "")
    if [ -z "$pc_head" ] && [ -z "$kl_head" ]; then
        rb_why="snapshot $d has no Pellcorp or Kalico head"
    elif ! stop_safe; then
        rb_why="printer $rb_st"
    else
        rb_why=
    fi
    # by hand, the snapshot may be days old: keep the current config folder
    # (calibrations, filament data) in it before overwriting
    rb_saved=
    if [ -z "$rb_why" ] && [ "$mode" = "rollback" ] && [ -f "$d/config.tar.gz" ]; then
        rb_saved=config-before-rollback-$(date +%Y%m%d-%H%M%S).tar.gz
        if ! ( umask 077; config_tar "$d/$rb_saved" ); then
            rm -f "$d/$rb_saved"
            rb_why="the current config folder could not be saved to $d"
        fi
    fi
    if [ -n "$rb_why" ]; then
        echo "--- not rolling back to $d: $rb_why, Klipper left running"
        return 1
    fi
    echo "--- rolling back to $d"
    "$S55" stop
    if [ -n "$pc_head" ]; then
        git -C "$PELLCORP" reset -q --hard "$pc_head" || echo "rollback: Pellcorp reset failed"
    fi
    if [ -f "$d/pellcorp.done" ]; then
        cp "$d/pellcorp.done" "$DATA/pellcorp.done" || echo "rollback: pellcorp.done not restored"
    fi
    # Kalico only when it moved: a reset would drop local changes outside klippy/
    if [ -n "$kl_head" ]; then
        cur=$(git -C "$KLIPPER" rev-parse HEAD 2> /dev/null)
        cur_br=$(git -C "$KLIPPER" rev-parse --abbrev-ref HEAD 2> /dev/null)
        if [ "$cur" != "$kl_head" ] || [ "$cur_br" != "$kl_br" ]; then
            if [ -n "$kl_br" ] && [ "$kl_br" != "HEAD" ]; then
                { git -C "$KLIPPER" checkout -q -f "$kl_br" &&
                    git -C "$KLIPPER" reset -q --hard "$kl_head"; } || echo "rollback: Kalico reset failed"
            else
                git -C "$KLIPPER" checkout -q -f --detach "$kl_head" || echo "rollback: Kalico checkout failed"
            fi
        fi
    fi
    if [ -f "$d/config.tar.gz" ]; then
        tar -xzf "$d/config.tar.gz" -C "$CONFIG" || echo "rollback: config folder not fully restored"
    fi
    if [ -f "$d/klippy.tar.gz" ]; then
        tar -xzf "$d/klippy.tar.gz" -C "$KLIPPER" || echo "rollback: klippy not fully restored"
    fi
    sh "$C/k1max-boot.sh" links
    "$S55" start
    wait_ready
    echo "rolled_back=$(date '+%Y-%m-%d %H:%M:%S') klipper=$s" >> "$d/info"
    if [ "$rb_what" = "kalico" ]; then
        rb_sha=$(echo "$kl_head" | cut -c1-7)
    else
        rb_sha=$(echo "$pc_head" | cut -c1-7)
    fi
}

# the update failed: roll back to the snapshot (not while a print may run:
# then only report the pending rollback), report, exit 1
failed() {
    if ! rollback "$snap"; then
        report "Update of $what FAILED ($1): $rb_why, Klipper left running and NOT rolled back. After the print run: update.sh --rollback $snap"
        k1_unlock ops
        exit 1
    fi
    if [ "$ok" = "yes" ]; then
        report "Update of $what FAILED ($1): rolled back to $rb_sha, Klipper ready. System services changed by the installer were not rolled back"
    else
        report "Update of $what FAILED ($1): rollback did not bring Klipper back: $s - see k1max_update.log"
    fi
    k1_unlock ops
    exit 1
}

main() {
    k1_init
    LOG=$LOGS/k1max_update.log
    S55=$R/etc/init.d/S55klipper_service
    CHECK_UPDATES=${K1MAX_CHECK_UPDATES:-$C/check-updates.sh}
    bg=no
    dry=no
    mode=update
    what=
    rbdir=
    while [ $# -gt 0 ]; do
        case "$1" in
            --bg) bg=yes ;;
            --dry-run) dry=yes ;;
            --snapshot-only) mode=snapshot; what=manual ;;
            --rollback) mode=rollback; rbdir=${2:-}; [ -n "$rbdir" ] || usage; shift ;;
            pellcorp|kalico) what=$1 ;;
            *) usage ;;
        esac
        shift
    done
    [ -n "$what" ] || [ "$mode" = "rollback" ] || usage

    if [ "$bg" = "yes" ]; then
        # detach: Klipper restarts during the update and would kill us
        if k1_lock_busy ops; then
            echo "Update refused: another update or check is running"
            k1_say "Update refused: another update or check is running"
            exit 1
        fi
        case "$mode" in
            update) set -- "$what" ;;
            snapshot) set -- --snapshot-only ;;
            rollback) set -- --rollback "$rbdir" ;;
        esac
        if [ "$dry" = "yes" ]; then
            mkdir -p "$LOGS"
            setsid sh "$0" --dry-run "$@" < /dev/null >> "$LOG" 2>&1 &
        else
            setsid sh "$0" "$@" < /dev/null > /dev/null 2>&1 &
        fi
        echo "Update of ${what:-rollback} started, log: logs/k1max_update.log"
        exit 0
    fi

    mkdir -p "$LOGS"
    [ "$dry" = "yes" ] || exec >> "$LOG" 2>&1
    echo
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') $mode ${what:-$rbdir}"

    # 1. one update or check at a time
    if ! k1_lock ops; then
        report "Update refused: another update or check is running"
        exit 1
    fi
    trap 'k1_unlock ops' EXIT
    trap 'exit 1' INT TERM HUP

    # 2. only from a known idle state: refuse while printing/paused, and when
    # the state can't be read (Moonraker/Klipper not answering) rather than guess
    st=$(k1_print_state)
    case "$st" in
        standby|complete|cancelled|error) ;;
        printing|paused) echo "printer is busy, not updating"; k1_say "Update refused: printer is printing"; exit 1 ;;
        *) echo "printer state '$st', not updating"; k1_say "Update refused: printer state unknown ($st)"; exit 1 ;;
    esac

    # 3. was Klipper fine before? (a rollback only makes sense if it was)
    case "$(k1_klippy_state)" in
        ready*) pre_ready=yes ;;
        *) pre_ready=no ;;
    esac
    echo "klipper ready before: $pre_ready"

    case "$mode" in
        snapshot)
            snap=$(snapshot_take manual) || exit 1
            report "Snapshot saved: $snap"
            exit 0
            ;;
        rollback)
            if [ ! -f "$rbdir/info" ]; then
                report "Rollback refused: no snapshot in $rbdir"
                exit 1
            fi
            [ "$dry" = "yes" ] && { echo "dry-run: would roll back to $rbdir"; exit 0; }
            if ! rollback "$rbdir"; then
                report "Rollback refused: $rb_why, Klipper left running"
                exit 1
            fi
            saved=
            [ -n "$rb_saved" ] && saved=". Config before the rollback: $rb_saved"
            if [ "$ok" = "yes" ]; then
                report "Rolled back to $rb_sha ($rbdir), Klipper ready. System services changed by the installer were not rolled back$saved"
                exit 0
            fi
            report "Rolled back to $rb_sha ($rbdir), but the rollback did not bring Klipper back: $s - see k1max_update.log$saved"
            exit 1
            ;;
    esac

    # 4. Kalico: the installer needs the branch, "HEAD" is not one (O5)
    kl_branch=
    if [ "$what" = "kalico" ]; then
        kl_branch=$(git -C "$KLIPPER" rev-parse --abbrev-ref HEAD 2> /dev/null)
        case "$kl_branch" in
            HEAD) report "Update refused: Kalico is on a detached HEAD, check out a branch first"; exit 1 ;;
            '') report "Update refused: no Kalico checkout in $KLIPPER"; exit 1 ;;
        esac
    fi

    if [ "$dry" = "yes" ]; then
        echo "dry-run: would run $PELLCORP/tools/config-overrides.sh"
        echo "dry-run: would run snapshot into $BACKUPS/k1max-update-<date>"
        if [ "$what" = "pellcorp" ]; then
            echo "dry-run: would run git -C $PELLCORP pull --ff-only"
            echo "dry-run: would run cd $PELLCORP && sh ./installer.sh --update"
        else
            echo "dry-run: would run sh $PELLCORP/installer.sh --klipper-repo kalico $kl_branch"
        fi
        echo "dry-run: would run $C/k1max-boot.sh links"
        echo "dry-run: would run $C/k1max-boot.sh check"
        echo "dry-run: would run $S55 restart"
        echo "dry-run: would run $CHECK_UPDATES"
        exit 0
    fi

    # 5. save the user's changes first
    echo "--- saving overrides"
    "$PELLCORP/tools/config-overrides.sh" || { echo "config overrides failed, not updating"; k1_say "Update aborted: saving your changes failed, see k1max_update.log"; exit 1; }

    # 6. snapshot for the rollback (FG16)
    echo "--- snapshot"
    snap=$(snapshot_take "$what") || exit 1
    echo "snapshot: $snap"

    # 7. update
    if [ "$what" = "pellcorp" ]; then
        git -C "$PELLCORP" pull --ff-only || { k1_say "Update aborted: git pull failed"; exit 1; }
    fi
    echo "--- installing"
    run_installer

    # 8. the plugin links (a Kalico reinstall deletes them)
    sh "$C/k1max-boot.sh" links

    # 9. installer failed: roll back
    [ "$rc" = "0" ] || failed "installer exit code $rc"

    # 10. would Klipper start at all?
    sh "$C/k1max-boot.sh" check || failed "pre-restart check failed"

    # 11. a print may have started during the install (O3)
    st=$(k1_print_state)
    case "$st" in
        printing|paused)
            report "Update of $what installed, but a print started: Klipper NOT restarted, restart it after the print"
            exit 0
            ;;
    esac

    # 12. restart
    echo "--- restarting Klipper"
    "$S55" restart
    wait_ready

    # 13. Klipper was ready before and is not now
    if [ "$(rollback_needed 0 "$ok" "$pre_ready" "$fw_hint")" = "yes" ]; then
        failed "Klipper not ready after the update: $s"
    fi

    # 14. release the lock: check-updates takes it itself
    k1_unlock ops

    # 15. refresh UPDATES.md, final message
    "$CHECK_UPDATES"
    hint=
    [ "$fw_hint" = "yes" ] && hint=" - MCU firmware pending: switch the printer off and on"
    if [ "$ok" = "yes" ]; then
        report "Update of $what finished, Klipper is ready$hint"
    else
        report "Update of $what finished but Klipper is NOT ready: $s - see k1max_update.log$hint"
    fi
    exit 0
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
