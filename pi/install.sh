#!/bin/sh
# Install the K1 Max Raspberry Pi services, one component at a time.
#
#   sudo sh pi/install.sh <component>...
#   sudo sh pi/install.sh tailscale [--route]
#   DESTDIR=/tmp/stage sh pi/install.sh --stage <component>...
#
# --stage copies the files under $DESTDIR only: no useradd, chown, apt or
# systemctl, and no root needed (used by the tests).
#
# Components:
#   common  the k1pi package (/opt/k1-pi), the system user k1pi,
#           /var/lib/k1-pi and /etc/k1-pi/k1-pi.env (created from
#           pi/k1-pi.env.example only when missing; never printed)
#   plug    /usr/local/bin/k1-plug (smart plug CLI; needs common). It reads
#           /etc/k1-pi/k1-pi.env, so run it with sudo or as a member of the
#           group k1pi
#   watch   the k1-watch service (watchdog, part ready, auto-off; needs
#           common) and /usr/local/bin/k1-silence (sudo k1-silence 2h|30m|0)
#   timelapse  the k1-timelapse service (frame per layer, mp4 on the Pi,
#           served on port 8092; needs common) and ffmpeg from apt
#   tailscale  Tailscale from its apt repository, tailscaled enabled. It
#           never logs in: it prints the command to run. --route also
#           enables IP forwarding, to reach the printer (192.168.50.2)
#           through the Pi
#   spoolman   limits for an existing Spoolman install (/opt/spoolman);
#           without one, prints the manual install steps
#   detector   the k1-detector service, installed DISABLED (needs common and
#           a 64-bit OS): a venv with onnxruntime and the model. The model
#           URL comes from the command's environment, never from the env
#           file: sudo K1PI_DETECT_MODEL_URL=<url> sh pi/install.sh detector
#   trend   publishes the LiDAR trend page (/var/lib/k1-lidar/trend.html)
#           to Fluidd after each change (k1-trend-publish.path; needs common).
#           User k1pi joins the LiDAR service's group k1lidar, which owns
#           the page (mode 0640); install the LiDAR helper first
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
ROUTE=0
COMPONENTS=""

usage() {
    echo "usage: sh pi/install.sh [--stage] [--route] <component>..." >&2
    echo "components: common plug watch timelapse tailscale spoolman detector trend" >&2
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
        common|plug|watch|timelapse|tailscale|spoolman|detector|trend) return 0 ;;
        *) return 1 ;;
    esac
}

# --- arguments ---------------------------------------------------------------
for arg in "$@"; do
    case "$arg" in
        --stage) STAGE=1 ;;
        --route) ROUTE=1 ;;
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
if [ "$ROUTE" -eq 1 ]; then
    case " $COMPONENTS " in
        *" tailscale "*) ;;
        *) die "--route belongs to the component tailscale" ;;
    esac
fi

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

# install_wrapper <name> <exec line>: /usr/local/bin/<name> runs a k1pi module
install_wrapper() {
    install -d -m 0755 "$D/usr/local/bin"
    {
        echo '#!/bin/sh'
        echo "# $1: installed by pi/install.sh (K1 Max Pi services)"
        echo "cd $OPT || exit 1"
        echo "$2"
    } > "$D/usr/local/bin/$1"
    chmod 0755 "$D/usr/local/bin/$1"
    log "installed /usr/local/bin/$1"
}

need_common() {
    [ -f "$D$OPT/k1pi/__init__.py" ] ||
        die "component $1 needs common: sh pi/install.sh common $1"
}

install_plug() {
    need_common plug
    # shellcheck disable=SC2016 # "$@" belongs to the wrapper
    install_wrapper k1-plug 'exec python3 -m k1pi.plug "$@"'
}

# install_unit <name>: pi/systemd/<name>.service, enabled and (re)started
install_unit() {
    install -d -m 0755 "$D/etc/systemd/system"
    install -m 0644 "$HERE/systemd/$1.service" "$D/etc/systemd/system/"
    log "installed /etc/systemd/system/$1.service"
    sys systemctl daemon-reload
    sys systemctl enable --now "$1"
    # a reinstall brings new code: restart when it was already running
    sys systemctl restart "$1"
}

install_watch() {
    need_common watch
    # shellcheck disable=SC2016 # "$1" belongs to the wrapper
    install_wrapper k1-silence 'exec python3 -m k1pi.watch --silence "$1"'
    install_unit k1-watch
}

install_timelapse() {
    need_common timelapse
    sys apt-get install -y ffmpeg
    install_unit k1-timelapse
}

TS_KEYRING=/usr/share/keyrings/tailscale-archive-keyring.gpg
TS_REPO=https://pkgs.tailscale.com/stable/debian

install_tailscale() {
    if [ "$STAGE" -eq 0 ]; then
        command -v curl >/dev/null 2>&1 || apt-get install -y curl
        install -d -m 0755 /usr/share/keyrings
        curl -fsSL "$TS_REPO/bookworm.noarmor.gpg" -o "$TS_KEYRING.tmp"
        mv "$TS_KEYRING.tmp" "$TS_KEYRING"
        chmod 0644 "$TS_KEYRING"
        echo "deb [signed-by=$TS_KEYRING] https://pkgs.tailscale.com/stable/debian bookworm main" \
            > /etc/apt/sources.list.d/tailscale.list
        apt-get update
        apt-get install -y tailscale
        systemctl enable --now tailscaled
        log "installed tailscale"
    fi
    if [ "$ROUTE" -eq 1 ]; then
        install -d -m 0755 "$D/etc/sysctl.d"
        echo "net.ipv4.ip_forward = 1" > "$D/etc/sysctl.d/99-k1-tailscale.conf"
        chmod 0644 "$D/etc/sysctl.d/99-k1-tailscale.conf"
        log "installed /etc/sysctl.d/99-k1-tailscale.conf (IP forwarding)"
        sys sysctl --system >/dev/null
    fi
    # logging in is the user's step: this script never takes an auth key
    log "next, log in to your tailnet (opens a login URL):"
    if [ "$ROUTE" -eq 1 ]; then
        echo "  sudo tailscale up --accept-dns=false --advertise-routes=192.168.50.2/32"
        log "then approve the route 192.168.50.2/32 in the Tailscale admin console"
    else
        echo "  sudo tailscale up --accept-dns=false"
    fi
}

SPOOLMAN_DIR=/opt/spoolman

install_spoolman() {
    if [ ! -d "$D$SPOOLMAN_DIR" ]; then
        log "Spoolman is not installed ($SPOOLMAN_DIR is missing). Steps:"
        echo "  1. download the latest spoolman.zip from the Spoolman GitHub releases"
        echo "     (https://github.com/Donkie/Spoolman/releases)"
        echo "  2. unzip it into $SPOOLMAN_DIR"
        echo "  3. run its installer: cd $SPOOLMAN_DIR && bash scripts/install.sh"
        echo "  4. set SPOOLMAN_HOST=0.0.0.0 and SPOOLMAN_PORT=7912 in $SPOOLMAN_DIR/.env"
        echo "  5. rerun: sudo sh pi/install.sh spoolman"
        return 0
    fi
    if [ "$STAGE" -eq 1 ]; then
        unit=Spoolman.service  # the name Spoolman's installer uses
    else
        unit=$(systemctl list-unit-files --no-legend 'spoolman*' 'Spoolman*' |
            awk 'NR == 1 { print $1 }')
        [ -n "$unit" ] ||
            die "no spoolman unit found: run $SPOOLMAN_DIR/scripts/install.sh first"
    fi
    install -d -m 0755 "$D/etc/systemd/system/$unit.d"
    install -m 0644 "$HERE/systemd/spoolman-limits.conf" \
        "$D/etc/systemd/system/$unit.d/k1-limits.conf"
    log "installed /etc/systemd/system/$unit.d/k1-limits.conf"
    sys systemctl daemon-reload
    sys systemctl restart "$unit"
}

DETECT_VENV=$OPT/venv-detector
DETECT_DIR=$STATE/detector

install_detector() {
    need_common detector
    if [ "$STAGE" -eq 0 ]; then
        arch=$(dpkg --print-architecture)
        [ "$arch" = arm64 ] ||
            die "detector needs a 64-bit OS (arm64), not $arch: onnxruntime has no armhf wheels"
        apt-get install -y python3-venv python3-numpy python3-pil
        python3 -m venv --system-site-packages "$DETECT_VENV"
        "$DETECT_VENV/bin/pip" install onnxruntime
        log "installed $DETECT_VENV with onnxruntime"
    fi
    install -d -m 0750 "$D$DETECT_DIR"
    sys chown "$USER_NAME:$USER_NAME" "$D$DETECT_DIR"
    model=$D$DETECT_DIR/model.onnx
    if [ -n "${K1PI_DETECT_MODEL_URL:-}" ] && [ "$STAGE" -eq 0 ]; then
        curl -fL --retry 2 -o "$model.tmp" "$K1PI_DETECT_MODEL_URL"
        mv "$model.tmp" "$model"
        chown "$USER_NAME:$USER_NAME" "$model"
        chmod 0640 "$model"
        log "downloaded the model to $DETECT_DIR/model.onnx"
    elif [ ! -f "$model" ]; then
        log "no model yet: rerun with K1PI_DETECT_MODEL_URL=<model URL from the obico-server release assets>"
    fi
    if [ -f "$model" ]; then
        log "put this sha256 into K1PI_DETECT_MODEL_SHA256 in $ENV_FILE:"
        sha256sum "$model"
    fi
    install -d -m 0755 "$D/etc/systemd/system"
    install -m 0644 "$HERE/systemd/k1-detector.service" "$D/etc/systemd/system/"
    log "installed /etc/systemd/system/k1-detector.service (disabled)"
    sys systemctl daemon-reload
    # a reinstall brings new code to a detector the user already runs
    sys systemctl try-restart k1-detector
    log "after the gate: sudo systemctl enable --now k1-detector"
}

TREND_FILE=/var/lib/k1-lidar/trend.html
LIDAR_GROUP=k1lidar

install_trend() {
    need_common trend
    # the LiDAR service (helper/, W3) writes the page mode 0640, group k1lidar
    if [ "$STAGE" -eq 0 ] && ! getent group "$LIDAR_GROUP" >/dev/null 2>&1; then
        log "group $LIDAR_GROUP is missing: install the LiDAR helper, then rerun: sudo sh pi/install.sh trend"
    else
        sys usermod -aG "$LIDAR_GROUP" "$USER_NAME"
        log "user $USER_NAME joins group $LIDAR_GROUP (reads $TREND_FILE)"
    fi
    install -d -m 0755 "$D/etc/systemd/system"
    for f in k1-trend-publish.path k1-trend-publish.service; do
        install -m 0644 "$HERE/systemd/$f" "$D/etc/systemd/system/"
        log "installed /etc/systemd/system/$f"
    done
    sys systemctl daemon-reload
    sys systemctl enable --now k1-trend-publish.path
    if [ -f "$TREND_FILE" ]; then
        # publish the current page once; a failure is only reported
        sys systemctl start k1-trend-publish.service ||
            log "first upload failed: journalctl -u k1-trend-publish"
    fi
}

for c in $COMPONENTS; do
    case "$c" in
        common) install_common ;;
        plug) install_plug ;;
        watch) install_watch ;;
        timelapse) install_timelapse ;;
        tailscale) install_tailscale ;;
        spoolman) install_spoolman ;;
        detector) install_detector ;;
        trend) install_trend ;;
    esac
done
log "done:$COMPONENTS"
