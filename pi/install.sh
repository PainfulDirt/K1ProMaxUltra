#!/bin/sh
# Install the K1 Max Raspberry Pi services, one component at a time.
#
#   sudo sh pi/install.sh <component>...
#   DESTDIR=/tmp/stage sh pi/install.sh --stage <component>...
#
# --stage copies the files under $DESTDIR only: no useradd, chown, apt or
# systemctl, and no root needed (used by the tests).
#
# Components:
#   common  the k1pi package (/opt/k1-pi), the system user k1pi,
#           /var/lib/k1-pi and /etc/k1-pi/k1-pi.env (created from
#           pi/k1-pi.env.example only when missing; never printed)
#
# The env file holds secrets: this script never prints or reads it.

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=k1pi
OPT=/opt/k1-pi
ETC=/etc/k1-pi
ENV_FILE=$ETC/k1-pi.env
STATE=/var/lib/k1-pi

STAGE=0
COMPONENTS=""

usage() {
    echo "usage: sh pi/install.sh [--stage] <component>..." >&2
    echo "components: common" >&2
    exit 2
}

die() {
    echo "install.sh: $*" >&2
    exit 1
}

log() {
    echo "install.sh: $*"
}

# run a system command; skipped with --stage
sys() {
    if [ "$STAGE" -eq 1 ]; then
        return 0
    fi
    "$@"
}

known_component() {
    case "$1" in
        common) return 0 ;;
        *) return 1 ;;
    esac
}

# --- arguments ---------------------------------------------------------------
for arg in "$@"; do
    case "$arg" in
        --stage) STAGE=1 ;;
        -h|--help) usage ;;
        -*) echo "install.sh: unknown option $arg" >&2; usage ;;
        *)
            known_component "$arg" || {
                echo "install.sh: unknown component $arg" >&2
                usage
            }
            COMPONENTS="$COMPONENTS $arg"
            ;;
    esac
done
[ -n "$COMPONENTS" ] || usage

if [ "$STAGE" -eq 1 ]; then
    [ -n "${DESTDIR:-}" ] || die "--stage needs DESTDIR"
    case "$DESTDIR" in
        /*) ;;
        *) die "DESTDIR must be an absolute path" ;;
    esac
    D=$DESTDIR
else
    [ -z "${DESTDIR:-}" ] || die "DESTDIR is only used with --stage"
    [ "$(id -u)" -eq 0 ] || die "run as root (sudo), or use --stage"
    D=""
fi

# --- components --------------------------------------------------------------
install_common() {
    command -v python3 >/dev/null 2>&1 || sys die "python3 is missing"

    install -d -m 0755 "$D$OPT" "$D$OPT/k1pi"
    for f in "$HERE"/k1pi/*.py; do
        install -m 0644 "$f" "$D$OPT/k1pi/"
    done
    log "installed $OPT/k1pi"

    if ! sys id -u "$USER_NAME" >/dev/null 2>&1; then
        sys useradd --system --no-create-home --shell /usr/sbin/nologin \
            "$USER_NAME"
        log "created system user $USER_NAME"
    fi

    install -d -m 0750 "$D$STATE"
    sys chown "$USER_NAME:$USER_NAME" "$D$STATE"

    install -d -m 0755 "$D$ETC"
    if [ -e "$D$ENV_FILE" ]; then
        log "kept existing $ENV_FILE"
    else
        install -m 0640 "$HERE/k1-pi.env.example" "$D$ENV_FILE"
        log "created $ENV_FILE from the example: edit it (K1PI_NOTIFY, ...)"
    fi
    sys chown "root:$USER_NAME" "$D$ENV_FILE"
    sys chmod 0640 "$D$ENV_FILE"
}

for c in $COMPONENTS; do
    case "$c" in
        common) install_common ;;
    esac
done
log "done:$COMPONENTS"
