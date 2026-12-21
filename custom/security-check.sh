#!/bin/sh
# Read-only security summary of the printer (O1, O2, FG4). Changes nothing.
#   security-check.sh     print OK|WARN|INFO lines; exit 1 on any WARN
# check-updates.sh appends this output to UPDATES.md (## Security).
# Never reads a secret: of moonraker.conf only [authorization]'s
# trusted_clients and force_logins are parsed; /etc/shadow and
# moonraker.secrets are never opened.
# shellcheck source=custom/k1max-lib.sh
. "$(dirname "$(readlink -f "$0")")/k1max-lib.sh"

WARNED=0
ok() { echo "OK $1"; }
info() { echo "INFO $1"; }
warn() { echo "WARN $1"; WARNED=1; }

# "T <entry>" per trusted_clients entry and "F <value>" for force_logins,
# from the [authorization] section only; nothing else is printed
moonraker_auth() {
    awk '
        /^\[/ { sec = $0; sub(/\].*/, "]", sec); gsub(/[ \t]/, "", sec); tc = 0; next }
        sec != "[authorization]" { next }
        /^[ \t]*([#;].*)?$/ { next }
        /^[ \t]/ {
            if (tc) {
                v = $0; sub(/[#;].*/, "", v); gsub(/[ \t]/, "", v)
                if (v != "") print "T " v
            }
            next
        }
        {
            tc = 0
            key = $0; sub(/[:=].*/, "", key); gsub(/[ \t]/, "", key)
            val = $0; sub(/^[^:=]*[:=]/, "", val); sub(/[#;].*/, "", val)
            gsub(/[ \t]/, "", val)
            if (key == "trusted_clients") {
                tc = 1
                if (val != "") print "T " val
            } else if (key == "force_logins") {
                print "F " (val == "" ? "-" : val)
            }
        }
    ' "$1" 2> /dev/null
}

# one trusted_clients entry -> OK, INFO or WARN line
trust_level() {
    case "$1" in
        *\**) warn "Moonraker trusts $1"; return ;;
        */*) ;;
        *) ok "Moonraker trusts $1"; return ;;
    esac
    p=${1##*/}
    case "$p" in
        ''|*[!0-9]*) warn "Moonraker trusts $1"; return ;;
    esac
    case "$1" in
        *:*) wide=64 ;;   # IPv6
        *) wide=24 ;;
    esac
    if [ "$p" -lt "$wide" ]; then
        warn "Moonraker trusts $1"
    elif [ "$p" -eq "$wide" ]; then
        info "whole subnet trusted: $1"
    else
        ok "Moonraker trusts $1"
    fi
}

main() {
    k1_init

    # --- SSH -------------------------------------------------------------
    keys_only=no
    # BusyBox pgrep cannot print the arguments, ps w can
    # shellcheck disable=SC2009
    db=$(ps w 2> /dev/null | grep '[d]ropbear')
    if [ -z "$db" ]; then
        info "dropbear not running"
    elif printf '%s\n' "$db" | grep -Eq '[[:space:]]-[A-Za-z]*s[A-Za-z]*([[:space:]]|$)'; then
        keys_only=yes
        ok "SSH password login is disabled (dropbear -s)"
    else
        warn "SSH password login is enabled"
    fi
    if [ -f "$CONFIG/k1max_ssh_keys_only" ] && [ "$keys_only" = no ]; then
        warn "keys-only requested (config/k1max_ssh_keys_only) but not active: see logs/k1max_boot.log"
    fi
    home=$(awk -F: '$1 == "root" { print $6; exit }' "$R/etc/passwd" 2> /dev/null)
    [ -n "$home" ] || home=/root
    n=$(grep -Ec '^(ssh-|ecdsa-|sk-)|[[:space:]](ssh-|ecdsa-|sk-)[^[:space:]]+[[:space:]]+AAAA' \
        "$R$home/.ssh/authorized_keys" 2> /dev/null)
    info "${n:-0} authorized key(s)"

    # --- Moonraker [authorization] ------------------------------------------
    pi=$(k1_conf_get "$C/k1max-net.env" HELPER_ADDR 192.168.50.1)
    MC=$CONFIG/moonraker.conf
    if [ ! -f "$MC" ]; then
        info "no moonraker.conf"
    else
        pi_ok=no
        auth=$(moonraker_auth "$MC")
        # word splitting of $auth is wanted; entries contain no spaces
        set -f
        kind=
        for w in $auth; do
            if [ -z "$kind" ]; then
                kind=$w
                continue
            fi
            case "$kind" in
                T)
                    trust_level "$w"
                    [ "$w" = "$pi" ] || [ "$w" = "$pi/32" ] && pi_ok=yes
                    ;;
                F)
                    case "$w" in
                        true|false|yes|no|on|off|True|False) info "Moonraker force_logins: $w" ;;
                        *) info "Moonraker force_logins: (not a boolean)" ;;
                    esac
                    ;;
            esac
            kind=
        done
        set +f
        [ "$pi_ok" = yes ] ||
            info "Pi $pi not trusted: W6 services need their API key"
    fi

    # --- listening sockets -----------------------------------------------------
    netstat -ltn 2> /dev/null | awk '$4 ~ /^(0\.0\.0\.0|::):[0-9]+$/ { print $4 }' | sort -u |
        while IFS= read -r s; do
            info "listening on $s"
        done

    info "root password not checked (never read)"
    exit "$WARNED"
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
