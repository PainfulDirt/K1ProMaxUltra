#!/bin/sh
# Check Pellcorp (Simple AF) and Kalico for updates. Nothing is installed:
# the result goes to UPDATES.md in the Fluidd config folder, and a message
# is shown on the printer when it is idle. Update with PRINTER_UPDATE_PELLCORP /
# PRINTER_UPDATE_KALICO.
#   check-updates.sh          check now (cron, macro); skipped quietly while the clock is not set
#   check-updates.sh --bg     check in the background, return at once (macro)
#   check-updates.sh --boot   at boot: wait K1MAX_BOOT_DELAY (600 s), then for NTP (max 30 min)
# Only one update or check runs at a time (lock "ops", shared with update.sh).
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

# repo_status DIR BASE_REF [kalico]: "count|reason". reason is empty, or why
# the count could not be determined (count is then "?")
repo_status() {
    [ -d "$1/.git" ] || { echo "?|no git checkout"; return 0; }
    branch=$(git -C "$1" rev-parse --abbrev-ref HEAD 2> /dev/null)
    if [ "$branch" = "HEAD" ] && [ "${3:-}" = "kalico" ]; then
        echo "?|detached HEAD"
        return 0
    fi
    if ! git -C "$1" rev-parse -q --verify '@{upstream}' > /dev/null 2>&1; then
        echo "?|no upstream branch"
        return 0
    fi
    if ! k1_run_timeout 300 k1_nice git -C "$1" fetch -q > /dev/null 2>&1; then
        echo "?|git fetch failed"
        return 0
    fi
    count=$(git -C "$1" rev-list --count "$2..@{upstream}" 2> /dev/null) ||
        count=$(git -C "$1" rev-list --count "HEAD..@{upstream}" 2> /dev/null) ||
        { echo "?|git rev-list failed"; return 0; }
    echo "$count|"
}

# new_commits DIR BASE_REF: "- date subject" lines, at most 40
new_commits() {
    git -C "$1" --no-pager log --no-color --date=short --format="- %ad %s" \
        "$2..@{upstream}" 2> /dev/null | head -40
}

# up to 10 changed or untracked paths of the Kalico checkout, comma-separated
dirty_paths() {
    git -C "$1" status --porcelain --untracked-files=all 2> /dev/null | head -10 | cut -c4- |
        awk 'NR > 1 { printf ", " } { printf "%s", $0 } END { if (NR) print "" }'
}

write_updates() {
    {
        echo "# Printer updates"
        echo
        echo "Checked $(date '+%Y-%m-%d %H:%M'). Nothing has been installed."
        echo
        echo "## Pellcorp Simple AF: $pc_count new commit(s)"
        echo
        if [ -n "$pc_reason" ]; then
            echo "Cannot check: $pc_reason."
        elif [ "$pc_count" != "0" ]; then
            echo "Install with the **PRINTER_UPDATE_PELLCORP** macro (backs up your changes first)."
            echo
            echo "$pc_log"
        else
            echo "Up to date."
        fi
        echo
        echo "## Kalico ($kl_branch): $kl_count new commit(s)"
        echo
        if [ -n "$kl_reason" ]; then
            echo "Cannot check: $kl_reason."
        elif [ "$kl_count" != "0" ]; then
            echo "Install with the **PRINTER_UPDATE_KALICO** macro."
            if [ "$kl_fw" = "yes" ]; then
                echo
                echo "**Includes new MCU firmware**: after the update the printer must be"
                echo "switched off and on so the boards get flashed."
            fi
            echo
            echo "$kl_log"
        else
            echo "Up to date."
        fi
        if [ -n "$kl_dirty" ]; then
            echo
            echo "Kalico checkout has local changes: $kl_dirty"
        fi
        echo
        echo "## Security"
        echo
        echo "$security"
    } > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"
}

check() {
    pc_base=$(k1_conf_get "$DATA/pellcorp.done" installed_sha "")
    [ -n "$pc_base" ] || pc_base=HEAD
    st=$(repo_status "$PELLCORP" "$pc_base")
    pc_count=${st%%|*}
    pc_reason=${st#*|}
    pc_log=
    [ -n "$pc_reason" ] || pc_log=$(new_commits "$PELLCORP" "$pc_base")

    kl_branch=$(git -C "$KLIPPER" rev-parse --abbrev-ref HEAD 2> /dev/null)
    [ -n "$kl_branch" ] || kl_branch="?"
    st=$(repo_status "$KLIPPER" HEAD kalico)
    kl_count=${st%%|*}
    kl_reason=${st#*|}
    kl_log=
    kl_fw=no
    if [ -z "$kl_reason" ]; then
        kl_log=$(new_commits "$KLIPPER" HEAD)
        git -C "$KLIPPER" diff --name-only HEAD '@{upstream}' -- fw/K1 2> /dev/null |
            grep -q . && kl_fw=yes
    fi
    kl_dirty=$(dirty_paths "$KLIPPER")
    # read-only, never prints a secret (O1 O2 FG4)
    if [ -f "$C/security-check.sh" ]; then
        security=$(sh "$C/security-check.sh" 2> /dev/null | sed 's/$/  /')
    else
        security="Not checked: security-check.sh missing."
    fi

    write_updates
    k1_log "$LOG" "pellcorp $pc_count${pc_reason:+ ($pc_reason)}, kalico $kl_count${kl_reason:+ ($kl_reason)}"

    if [ "$pc_count" != "0" ] || [ "$kl_count" != "0" ]; then
        # only shown when idle (an M117 would overwrite a print's progress)
        if k1_idle; then
            msg="Updates: Pellcorp $pc_count, Kalico $kl_count - see UPDATES.md"
            k1_gcode "$(printf "M117 %s\nRESPOND TYPE=command MSG='%s'" "$msg" "$msg")"
        fi
    fi
}

main() {
    k1_init
    OUT=$CONFIG/UPDATES.md
    LOG=$LOGS/k1max_updates.log
    case "${1:-}" in
        --bg)
            if k1_lock_busy ops; then
                echo "busy: an update or check is running"
                exit 0
            fi
            setsid sh "$0" < /dev/null > /dev/null 2>&1 &
            echo "Update check started"
            exit 0
            ;;
        --boot)
            sleep "${K1MAX_BOOT_DELAY:-600}"
            waited=0
            until k1_clock_ok; do
                if [ "$waited" -ge "${K1MAX_CLOCK_WAIT:-1800}" ]; then
                    k1_log "$LOG" "clock not set, skipped"
                    exit 0
                fi
                sleep 30
                waited=$((waited + 30))
            done
            ;;
        *)
            # the K1 starts at 2020 until NTP has synced: TLS would fail
            k1_clock_ok || exit 0
            ;;
    esac

    # git fetch / rev-list are heavy for the K1 (~200 MB RAM, slow CPU): only
    # when the printer is known to be idle, never while printing or paused (also
    # not when Moonraker doesn't answer); the next night tries again
    st=$(k1_print_state)
    if ! k1_idle "$st"; then
        k1_log "$LOG" "printer $st, skipped"
        exit 0
    fi
    if ! k1_lock ops; then
        k1_log "$LOG" "busy: an update or check is running, skipped"
        exit 0
    fi
    trap 'k1_unlock ops' EXIT
    trap 'exit 1' INT TERM HUP
    check
    exit 0
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
