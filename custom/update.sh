#!/bin/sh
# Update Pellcorp or Kalico, keeping this printer's customisations:
#   1. refuse while printing, or while another update or check runs
#   2. CONFIG_OVERRIDES: save your changes (and push them to GitHub)
#   3. update
#   4. restore the Kalico plugin link, check the setup, then restart Klipper
#      (not when a print started meanwhile) and check it comes back
# Usage: update.sh [--bg] [--dry-run] pellcorp|kalico
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

usage() {
    echo "usage: update.sh [--bg] [--dry-run] pellcorp|kalico"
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

# the update failed before Klipper was restarted: it is not restarted on top
# of a half-done install
failed() {
    report "Update of $what FAILED: $1, Klipper not restarted - see k1max_update.log"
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
    what=
    while [ $# -gt 0 ]; do
        case "$1" in
            --bg) bg=yes ;;
            --dry-run) dry=yes ;;
            pellcorp|kalico) what=$1 ;;
            *) usage ;;
        esac
        shift
    done
    [ -n "$what" ] || usage

    if [ "$bg" = "yes" ]; then
        # detach: Klipper restarts during the update and would kill us
        if k1_lock_busy ops; then
            echo "Update refused: another update or check is running"
            k1_say "Update refused: another update or check is running"
            exit 1
        fi
        if [ "$dry" = "yes" ]; then
            setsid sh "$0" --dry-run "$what" < /dev/null >> "$LOG" 2>&1 &
        else
            setsid sh "$0" "$what" < /dev/null > /dev/null 2>&1 &
        fi
        echo "Update of $what started, log: logs/k1max_update.log"
        exit 0
    fi

    mkdir -p "$LOGS"
    [ "$dry" = "yes" ] || exec >> "$LOG" 2>&1
    echo
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') update $what"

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
    echo "klipper ready before the update: $pre_ready"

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

    # 7. update
    if [ "$what" = "pellcorp" ]; then
        git -C "$PELLCORP" pull --ff-only || { k1_say "Update aborted: git pull failed"; exit 1; }
    fi
    echo "--- installing"
    run_installer

    # 8. the plugin links (a Kalico reinstall deletes them)
    sh "$C/k1max-boot.sh" links

    # 9. installer failed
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
