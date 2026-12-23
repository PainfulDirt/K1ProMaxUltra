#!/bin/sh
# Shared functions of the K1 Max ops scripts (BusyBox sh). Source it with
#   # shellcheck source=custom/k1max-lib.sh
#   . "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"
# and call k1_init. Every absolute path is built from $R (K1MAX_ROOT, empty on
# the printer), so the tests can run the scripts against a fake root.
# Nothing here prints a secret, and nothing sources a config file.
# shellcheck shell=sh disable=SC2034

k1_init() {
    R=${K1MAX_ROOT:-}
    C=${K1MAX_CUSTOM:-$R/usr/data/pellcorp-overrides/custom}
    REPO=$(dirname "$C")
    DATA=$R/usr/data
    CONFIG=$DATA/printer_data/config
    LOGS=$DATA/printer_data/logs
    GCODES=$DATA/printer_data/gcodes
    BACKUPS=$DATA/backups
    K1DIR=$DATA/k1max          # printer-local state, never in git
    PELLCORP=$DATA/pellcorp
    KLIPPER=$DATA/klipper
    MOONRAKER=${K1MAX_MOONRAKER:-http://127.0.0.1:7125}
    RUN=${K1MAX_RUN:-$R/tmp}
    POLL=${K1MAX_POLL:-3}
}

# --- Moonraker (python3 with json and urllib only) ---------------------------

# print_stats state, or "unknown" when Moonraker/Klipper does not answer
k1_print_state() {
    python3 -c 'import json, sys, urllib.request
try:
    r = json.load(urllib.request.urlopen(sys.argv[1] + "/printer/objects/query?print_stats=state", timeout=10))
    print(r["result"]["status"]["print_stats"]["state"])
except Exception:
    print("unknown")' "$MOONRAKER" 2> /dev/null || echo unknown
}

# "<state> | <message>" (one line, at most 300 characters), or "down"
k1_klippy_state() {
    python3 -c 'import json, sys, urllib.request
try:
    r = json.load(urllib.request.urlopen(sys.argv[1] + "/printer/info", timeout=5))["result"]
    s = "%s | %s" % (r["state"], r.get("state_message", ""))
    print(" ".join(s.splitlines())[:300])
except Exception:
    print("down")' "$MOONRAKER" 2> /dev/null || echo down
}

# 0 iff the print state ($1, or asked from Moonraker) allows maintenance
k1_idle() {
    case "${1:-$(k1_print_state)}" in
        standby|complete|cancelled|error) return 0 ;;
    esac
    return 1
}

# 0 while G-code runs outside a print too (homing, a calibration), or when
# Moonraker does not say
k1_gcode_running() {
    _kr_st=$(python3 -c 'import json, sys, urllib.request
r = json.load(urllib.request.urlopen(sys.argv[1] + "/printer/objects/query?idle_timeout=state", timeout=10))
print(r["result"]["status"]["idle_timeout"]["state"])' "$MOONRAKER" 2> /dev/null)
    case $_kr_st in
        Idle|Ready) return 1 ;;
    esac
    return 0
}

# send G-code through Moonraker; never fails
k1_gcode() {
    python3 -c 'import json, sys, urllib.request
try:
    req = urllib.request.Request(sys.argv[1] + "/printer/gcode/script",
        data=json.dumps({"script": sys.argv[2]}).encode(),
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10)
except Exception:
    pass' "$MOONRAKER" "$1" > /dev/null 2>&1
    return 0
}

# show MSG in the console; never fails. Quotes are removed, and ; # * (which
# end the arguments in Klipper) become spaces
k1_say() {
    k1_gcode "RESPOND TYPE=command MSG='$(printf '%s' "$1" | tr -d "'\"" | tr ';#*' '   ')'"
}

# --- locks: mkdir $RUN/k1max-NAME.lock with a pid file inside -----------------

# 0 when the lock NAME is held by a live process
k1_lock_busy() {
    _kl_dir=$RUN/k1max-$1.lock
    [ -d "$_kl_dir" ] || return 1
    _kl_pid=$(cat "$_kl_dir/pid" 2> /dev/null)
    if [ -z "$_kl_pid" ]; then
        # the holder may be between mkdir and writing its pid
        sleep 1
        _kl_pid=$(cat "$_kl_dir/pid" 2> /dev/null)
    fi
    [ -n "$_kl_pid" ] && kill -0 "$_kl_pid" 2> /dev/null
}

# 0 = got the lock, 1 = busy. A lock whose pid is gone is stale and taken over.
k1_lock() {
    _kl_dir=$RUN/k1max-$1.lock
    mkdir -p "$RUN" 2> /dev/null
    if ! mkdir "$_kl_dir" 2> /dev/null; then
        k1_lock_busy "$1" && return 1
        rm -rf "$_kl_dir"
        mkdir "$_kl_dir" 2> /dev/null || return 1
    fi
    echo "$$" > "$_kl_dir/pid"
    return 0
}

# release the lock NAME if this process holds it
k1_unlock() {
    _kl_dir=$RUN/k1max-$1.lock
    [ "$(cat "$_kl_dir/pid" 2> /dev/null)" = "$$" ] && rm -rf "$_kl_dir"
    return 0
}

# --- files and processes ------------------------------------------------------

# free MB on the filesystem of DIR (K1MAX_FREE_MB overrides it for tests)
k1_free_mb() {
    if [ -n "${K1MAX_FREE_MB:-}" ]; then
        echo "$K1MAX_FREE_MB"
        return 0
    fi
    df -kP "$1" 2> /dev/null | awk 'NR == 2 { print int($4 / 1024) }'
}

# k1_keep_last N DRY GLOB_PREFIX: keep the newest N entries "GLOB_PREFIX*"
# (newest = last by name), delete the rest. DRY=1 only prints.
k1_keep_last() {
    _kk_n=$1 _kk_dry=$2 _kk_pfx=$3 _kk_total=0 _kk_i=0
    for _kk_f in "$_kk_pfx"*; do
        [ -e "$_kk_f" ] || [ -L "$_kk_f" ] || continue
        _kk_total=$((_kk_total + 1))
    done
    _kk_del=$((_kk_total - _kk_n))
    for _kk_f in "$_kk_pfx"*; do
        [ "$_kk_i" -lt "$_kk_del" ] || break
        [ -e "$_kk_f" ] || [ -L "$_kk_f" ] || continue
        _kk_i=$((_kk_i + 1))
        case "$_kk_dry" in
            1|yes|true) echo "would delete $_kk_f" ;;
            *) rm -rf -- "$_kk_f" && echo "deleted $_kk_f" ;;
        esac
    done
    return 0
}

# k1_run_timeout SECS CMD...: CMD's status; 143 when the watchdog killed it
# (the K1 has no `timeout`). SIGKILL follows 5 s after SIGTERM. CMD may be
# "k1_nice CMD...". The watchdog signals the background job's pid: a shell
# function as CMD runs in a subshell there, so it must exec its last command
# (see backup-printer-cfg.sh send), or that command outlives the timeout.
k1_run_timeout() {
    _kt_secs=$1
    shift
    # k1_nice is a function: run nice itself, so the watchdog hits the command
    if [ "$1" = k1_nice ]; then
        shift
        if command -v nice > /dev/null 2>&1; then
            set -- nice -n 19 "$@"
        fi
    fi
    "$@" &
    _kt_pid=$!
    (
        _i=0
        while [ "$_i" -lt "$_kt_secs" ]; do
            sleep 1
            kill -0 "$_kt_pid" 2> /dev/null || exit 0
            _i=$((_i + 1))
        done
        kill -TERM "$_kt_pid" 2> /dev/null || exit 0
        sleep 5
        kill -KILL "$_kt_pid" 2> /dev/null
    ) > /dev/null 2>&1 &
    _kt_wd=$!
    wait "$_kt_pid"
    _kt_rc=$?
    kill "$_kt_wd" 2> /dev/null
    wait "$_kt_wd" 2> /dev/null
    [ "$_kt_rc" -eq 137 ] && _kt_rc=143
    return "$_kt_rc"
}

# run CMD at the lowest priority when `nice` exists
k1_nice() {
    if command -v nice > /dev/null 2>&1; then
        nice -n 19 "$@"
    else
        "$@"
    fi
}

# 0 iff the clock is plausible: not older than this library file (O14: the K1
# starts at 2020 until NTP has synced, and TLS then fails)
k1_clock_ok() {
    _kc_now=${K1MAX_NOW:-$(date +%s)}
    _kc_ref=$(date -r "$C/k1max-lib.sh" +%s 2> /dev/null) || _kc_ref=1735689600
    [ -n "$_kc_ref" ] || _kc_ref=1735689600
    [ "$_kc_now" -ge "$_kc_ref" ] 2> /dev/null
}

# k1_log FILE MSG: append a timestamped line
k1_log() {
    mkdir -p "$(dirname "$1")" 2> /dev/null
    echo "$(date '+%Y-%m-%d %H:%M:%S') $2" >> "$1"
}

# k1_conf_get FILE KEY DEFAULT: the last KEY=value of a KEY=value file, without
# surrounding quotes. The file is read with sed, never sourced.
k1_conf_get() {
    case "$2" in
        ''|*[!A-Za-z0-9_]*) echo "$3"; return 0 ;;
    esac
    _kg_v=$(sed -n "s/^[ 	]*$2=//p" "$1" 2> /dev/null | tail -n 1)
    case "$_kg_v" in
        \"*\") _kg_v=${_kg_v#\"}; _kg_v=${_kg_v%\"} ;;
        \'*\') _kg_v=${_kg_v#\'}; _kg_v=${_kg_v%\'} ;;
    esac
    if [ -n "$_kg_v" ]; then
        echo "$_kg_v"
    else
        echo "$3"
    fi
}
