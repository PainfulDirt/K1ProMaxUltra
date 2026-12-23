#!/bin/sh
# Daily disk cleanup of the K1 Max (FG18, O12), from cron.
#   cleanup.sh             clean up now
#   cleanup.sh --daily     cron, every hour: clean up once a day, the first time
#                          the printer has nothing to do (one try at 03:30
#                          always met a night print)
#   cleanup.sh --dry-run   only print what would be deleted
# Only while the printer is idle, under the "ops" lock (shared with update.sh
# and check-updates.sh). Order:
#   1. logs: rotated *.log.* older than K1MAX_KEEP_LOG_DAYS (3) days; our own
#      k1max_*.log over 1 MB cut to their last 2000 lines. The current *.log
#      files and *.jsonl are never touched.
#   2. backups: the newest 2 update snapshots, 20 printer.cfg and 20
#      variables.cfg backups, 5 printer-<date>.cfg, 3 deploy-backup-* are kept.
#      The oldest deploy-backup-* (the state before the project) is never
#      deleted, nor one marked with deploy-backup-<x>/.keep or
#      deploy-backup-<x>.keep.
#   3. G-code, only while less than K1MAX_MIN_FREE_MB (1024) MB are free:
#      files older than K1MAX_GCODE_DAYS (30) days, oldest first, with their
#      thumbnails; free space is checked again after each file.
# A summary goes to printer_data/logs/k1max_cleanup.log.
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

FREED_KB=0

# size of PATH in KB (0 when it is gone)
size_kb() {
    du -sk "$1" 2> /dev/null | awk '{ print $1 + 0; exit }'
}

# remove PATH (file or dir), counting its size; dry-run only prints
remove() {
    kb=$(size_kb "$1")
    FREED_KB=$((FREED_KB + ${kb:-0}))
    if [ "$DRY" = 1 ]; then
        echo "would delete $1"
    else
        rm -rf -- "$1" && echo "deleted $1"
    fi
}

mtime() {
    stat -c %Y "$1" 2> /dev/null || date -r "$1" +%s 2> /dev/null || echo 0
}

clean_logs() {
    days=${K1MAX_KEEP_LOG_DAYS:-3}
    find "$LOGS" -maxdepth 1 -type f -name '*.log.*' ! -name '*.jsonl' \
        -mtime +"$days" 2> /dev/null | sort > "$TMPF"
    while IFS= read -r f; do
        remove "$f"
    done < "$TMPF"
    for f in "$LOGS"/k1max_*.log; do
        [ -f "$f" ] || continue
        bytes=$(wc -c < "$f" 2> /dev/null)
        [ "${bytes:-0}" -gt 1048576 ] || continue
        if [ "$DRY" = 1 ]; then
            echo "would cut $f to its last 2000 lines"
            # estimate: what the last 2000 lines do not hold
            keep=$(tail -n 2000 "$f" | wc -c)
            FREED_KB=$((FREED_KB + (bytes - keep) / 1024))
        elif tail -n 2000 "$f" > "$f.cut" 2> /dev/null; then
            keep=$(wc -c < "$f.cut")
            # same inode, so a writer that has it open keeps writing to it
            cat "$f.cut" > "$f" && FREED_KB=$((FREED_KB + (bytes - keep) / 1024)) &&
                echo "cut $f to its last 2000 lines"
            rm -f "$f.cut"
        else
            rm -f "$f.cut"
        fi
    done
}

# keep_last N PREFIX: k1_keep_last picks the entries, remove() deletes them
keep_last() {
    k1_keep_last "$1" 1 "$2" | sed -n 's/^would delete //p' > "$TMPF"
    while IFS= read -r f; do
        remove "$f"
    done < "$TMPF"
}

# keep_deploy N PREFIX: like keep_last, but the oldest entry and the entries
# with a keep marker (<entry>/.keep or <entry>.keep) always stay; the markers
# themselves are not counted and never deleted
keep_deploy() {
    : > "$TMPF"
    for f in "$2"*; do
        [ -e "$f" ] || [ -L "$f" ] || continue
        case $f in *.keep) continue ;; esac
        printf '%s\n' "$f" >> "$TMPF"
    done
    total=$(wc -l < "$TMPF" | tr -d ' ')
    del=$((total - $1))
    i=0
    while IFS= read -r f; do
        i=$((i + 1))
        [ "$i" -le "$del" ] || break
        [ "$i" -gt 1 ] || continue
        [ -e "$f/.keep" ] || [ -e "$f.keep" ] && continue
        remove "$f"
    done < "$TMPF"
}

clean_backups() {
    keep_last 2 "$BACKUPS/k1max-update-"
    keep_last 20 "$BACKUPS/printer-cfg/printer-"
    keep_last 20 "$BACKUPS/printer-cfg/variables-"
    keep_last 5 "$CONFIG/printer-2"      # printer-<date>.cfg, never printer.cfg
    keep_deploy 3 "$DATA/deploy-backup-"
}

# 0 while less than the minimum is free (the dry run counts what it would
# have freed so far)
space_low() {
    free=$(k1_free_mb "$DATA")
    [ -n "$free" ] || return 1
    [ "$DRY" = 1 ] && free=$((free + FREED_KB / 1024))
    [ "$free" -lt "${K1MAX_MIN_FREE_MB:-1024}" ]
}

clean_gcodes() {
    space_low || return 0
    days=${K1MAX_GCODE_DAYS:-30}
    find "$GCODES" -name .thumbs -prune -o -type f -name '*.gcode' \
        -mtime +"$days" -print 2> /dev/null |
        while IFS= read -r f; do
            echo "$(mtime "$f") $f"
        done | sort -n > "$TMPF"
    while IFS= read -r line; do
        f=${line#* }
        remove "$f"
        d=$(dirname "$f")
        b=$(basename "$f" .gcode)
        # only <name>-<W>x<H>.png: not the thumbnails of <name>-v2.gcode
        for t in "$d/.thumbs/$b"-[0-9]*x[0-9]*.png; do
            [ -f "$t" ] || continue
            wh=${t#"$d/.thumbs/$b-"}
            wh=${wh%.png}
            case $wh in
                *[!0-9x]*|*x*x*) continue ;;
            esac
            remove "$t"
        done
        space_low || break
    done < "$TMPF"
}

# 0 when the last cleanup is less than 20 hours ago, or the clock is behind it
# (not set yet after a boot)
done_today() {
    last=$(cat "$STAMP" 2> /dev/null)
    case $last in ''|*[!0-9]*) return 1 ;; esac
    [ $(($(date +%s) - last)) -lt 72000 ]
}

# log why nothing was cleaned; the hourly tries only once a day
skipped() {
    if [ "$DAILY" = 1 ] &&
        tail -n 1 "$LOG" 2> /dev/null | grep -q "^$(date +%Y-%m-%d) .*skipped$"; then
        return 0
    fi
    k1_log "$LOG" "$1, skipped"
}

main() {
    k1_init
    DRY=0
    DAILY=0
    case "${1:-}" in
        --dry-run) DRY=1 ;;
        --daily) DAILY=1 ;;
        '') ;;
        *) echo "usage: cleanup.sh [--dry-run|--daily]" >&2; exit 2 ;;
    esac
    LOG=$LOGS/k1max_cleanup.log
    STAMP=$K1DIR/cleanup.last
    [ "$DAILY" = 1 ] && done_today && exit 0
    st=$(k1_print_state)
    if ! k1_idle "$st"; then
        echo "printer $st: not idle, nothing cleaned"
        skipped "printer $st: not idle"
        exit 0
    fi
    # by day a calibration may run: print_stats says standby then
    if [ "$DAILY" = 1 ] && k1_gcode_running; then
        echo "G-code is running, nothing cleaned"
        skipped "G-code is running"
        exit 0
    fi
    if ! k1_lock ops; then
        echo "busy: an update or check is running, nothing cleaned"
        skipped "busy"
        exit 0
    fi
    umask 077
    TMPF=$RUN/k1max-cleanup.$$
    trap 'rm -f "$TMPF"; k1_unlock ops' EXIT
    trap 'exit 1' INT TERM HUP

    clean_logs
    clean_backups
    clean_gcodes

    mb=$((FREED_KB / 1024))
    if [ "$DRY" = 1 ]; then
        msg="would free $mb MB, free now $(k1_free_mb "$DATA") MB"
    else
        msg="freed $mb MB, free now $(k1_free_mb "$DATA") MB"
        k1_log "$LOG" "$msg"
        mkdir -p "$K1DIR" && date +%s > "$STAMP"
    fi
    echo "$msg"
    exit 0
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
