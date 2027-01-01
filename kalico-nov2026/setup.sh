#!/bin/sh
# Extras for Pellcorp's Kalico nov2026 on a Creality K1 / K1C / K1 Max (Simple
# AF): the step-generation fix and klipper-phase-correction. See README.md.
#
#   sh setup.sh check    what is installed and what fits; changes nothing
#   sh setup.sh steps    c_helper.so with the fix for "Internal error in
#                        stepcompress" (KalicoCrew/kalico#1111)
#   sh setup.sh phase    klipper-phase-correction v0.16.0 with its C helper
#                        ready built (the K1 has no gcc)
#   sh setup.sh undo     both back to what Kalico ships
#
# Klipper is never restarted and no config file is changed: the script says
# what to do next. The two libraries only fit the sources they were built
# from, so both are checked first and nothing is touched when they differ.

# what the files in k1/ were built from (k1/build/build.sh prints these)
CHELPER_TREE=654da895f7fce2cf70102fa678b0d2bede9488f4    # klippy/chelper, nov2026 e907be1b
PHASE_TAG=v0.16.0
PHASE_COMMIT=2895e2744b6f63d91596247da0a44c8e49abb209
PHASE_URL=https://github.com/tetsu97/klipper-phase-correction.git

# the tests run this against a fake root and fake repositories
R=${K1_ROOT:-}
CHELPER_TREE=${K1_CHELPER_TREE:-$CHELPER_TREE}
PHASE_COMMIT=${K1_PHASE_COMMIT:-$PHASE_COMMIT}
PHASE_URL=${K1_PHASE_URL:-$PHASE_URL}
PY=${K1_PYTHON:-/usr/share/klippy-env/bin/python3}
MOONRAKER=${K1_MOONRAKER:-http://127.0.0.1:7125}

HERE=$(cd "$(dirname "$0")" && pwd)
DATA=$R/usr/data
KLIPPER=$DATA/klipper
CONFIG=$DATA/printer_data/config
CHELPER=$KLIPPER/klippy/chelper
LIVE=$CHELPER/c_helper.so
FIX=$HERE/k1/c_helper.so
PHASE=$DATA/phase-correction
LINK=$KLIPPER/klippy/plugins/phase_correction

say() { echo "$*"; }
die() { echo "STOP: $*" >&2; exit 1; }

sum() { sha256sum "$1" 2> /dev/null | cut -d' ' -f1; }

# the printer does nothing right now (also when Klipper is down)
idle() {
    st=$("$PY" -c 'import json, sys, urllib.request
try:
    r = json.load(urllib.request.urlopen(sys.argv[1] + "/printer/objects/query?print_stats=state", timeout=10))
    print(r["result"]["status"]["print_stats"]["state"])
except Exception:
    print("unknown")' "$MOONRAKER" 2> /dev/null)
    case $st in
        printing|paused) die "a print is running ($st), try again when it is done" ;;
    esac
}

kalico_ok() {
    [ -d "$KLIPPER/.git" ] || { WHY="no $KLIPPER/.git: is this Simple AF?"; return 1; }
    [ -f "$KLIPPER/klippy/extras/motion_queuing.py" ] || {
        WHY="this Kalico has no motion_queuing (branch $(git -C "$KLIPPER" rev-parse --abbrev-ref HEAD 2> /dev/null)): phase correction needs Pellcorp's nov2026"; return 1; }
    tree=$(git -C "$KLIPPER" rev-parse HEAD:klippy/chelper 2> /dev/null)
    [ "$tree" = "$CHELPER_TREE" ] || {
        WHY="the C sources of this Kalico differ from the ones these files were built from ($tree, not $CHELPER_TREE): rebuild them with k1/build/build.sh"; return 1; }
}

files_ok() {
    (cd "$HERE/k1" && sha256sum -c SHA256SUMS > /dev/null 2>&1) ||
        { WHY="k1/ is damaged (SHA256SUMS): download it again"; return 1; }
}

# does the printer's own Python load the library?
loads() {
    "$PY" -c 'import sys, cffi; cffi.FFI().dlopen(sys.argv[1])' "$1" > /dev/null 2>&1
}

# the name phase_correction/core.py looks for with this Kalico
helper_name() {
    fp=$( (printf '%s' -DPS_SK_HAS_SC; cat "$1/phase_sk.c" "$CHELPER/itersolve.h" \
        "$CHELPER/trapq.h" "$CHELPER/list.h" "$CHELPER/compiler.h") | sha256sum | cut -c1-16)
    echo "phase_sk-$fp.so"
}

# an active [phase_correction] in the config: Klipper needs the plugin
# (k1max/: where this repo's own boot script links it)
in_config() {
    grep -l '^\[phase_correction\]' "$CONFIG"/*.cfg "$CONFIG"/*/*.cfg "$DATA"/k1max/*.cfg 2> /dev/null | head -n 1
}

do_check() {
    rc=0
    if kalico_ok; then
        say "ok    Kalico $(git -C "$KLIPPER" rev-parse --short=8 HEAD) fits these files"
    else
        say "NO    $WHY"; rc=1
    fi
    files_ok || { say "NO    $WHY"; rc=1; }
    if [ -f "$LIVE" ] && [ "$(sum "$LIVE")" = "$(sum "$FIX")" ]; then
        say "ok    step-generation fix installed"
    else
        say "-     step-generation fix not installed (sh setup.sh steps)"
    fi
    if [ -L "$LINK" ] && [ -f "$LINK/phase_sk.c" ]; then
        lib=$(helper_name "$LINK")
        if [ -f "$LINK/$lib" ]; then
            say "ok    phase correction installed, its C helper fits"
        else
            say "NO    phase correction is linked, but $lib is missing: Klipper would try gcc and stop"; rc=1
        fi
    else
        say "-     phase correction not installed (sh setup.sh phase)"
    fi
    cfg=$(in_config)
    if [ -n "$cfg" ]; then
        say "ok    [phase_correction] is in $(basename "$cfg")"
    else
        say "-     no [phase_correction] in the config"
    fi
    grep -q '^\[\(adxl345\|lis2dw\|lis3dh\|mpu9250\|icm20948\|beacon\|cartographer\|scanner\)' "$CONFIG"/*.cfg 2> /dev/null ||
        say "-     no accelerometer found in the config: phase correction can't be calibrated without one"
    return $rc
}

do_steps() {
    kalico_ok || die "$WHY"
    files_ok || die "$WHY"
    idle
    if [ "$(sum "$LIVE")" = "$(sum "$FIX")" ]; then
        say "The step-generation fix is installed already."
        return 0
    fi
    # only Pellcorp's own file is replaced; git keeps it (undo)
    git -C "$KLIPPER" diff --quiet HEAD -- klippy/chelper ||
        die "klippy/chelper was changed on this printer already: look at 'git -C $KLIPPER diff --stat' first"
    cp "$FIX" "$LIVE.new" || { rm -f "$LIVE.new"; die "could not copy to $CHELPER"; }
    chmod 755 "$LIVE.new"
    loads "$LIVE.new" || { rm -f "$LIVE.new"; die "the printer's Python can't load the library: nothing changed"; }
    mv "$LIVE.new" "$LIVE" || die "could not replace $LIVE"
    sync
    say "Step-generation fix installed. It works after a Klipper restart:"
    say "    /etc/init.d/S55klipper_service restart"
    say "A Kalico update puts the original back: run this again after one."
}

do_phase() {
    kalico_ok || die "$WHY"
    files_ok || die "$WHY"
    idle
    "$PY" -c 'import numpy, cffi' 2> /dev/null || die "no numpy/cffi in $PY: phase correction can't measure"
    if [ -e "$LINK" ] || [ -L "$LINK" ]; then
        [ "$(readlink "$LINK" 2> /dev/null)" = "$PHASE/phase_correction" ] ||
            die "$LINK exists and is not from this script: remove it first"
    fi
    if [ ! -d "$PHASE" ]; then
        say "Downloading klipper-phase-correction $PHASE_TAG ..."
        rm -rf "$PHASE.new"
        git clone -q --depth 1 --branch "$PHASE_TAG" "$PHASE_URL" "$PHASE.new" 2> /dev/null ||
            { rm -rf "$PHASE.new"; die "could not download $PHASE_URL"; }
        got=$(git -C "$PHASE.new" rev-parse HEAD)
        [ "$got" = "$PHASE_COMMIT" ] ||
            { rm -rf "$PHASE.new"; die "$PHASE_TAG is commit $got, not $PHASE_COMMIT: nothing installed"; }
        mv "$PHASE.new" "$PHASE" || die "could not create $PHASE"
    fi
    [ -f "$PHASE/phase_correction/phase_sk.c" ] || die "$PHASE is not the plugin: move it away first"
    lib=$(helper_name "$PHASE/phase_correction")
    [ -f "$HERE/k1/$lib" ] ||
        die "the plugin in $PHASE needs $lib, which is not in k1/: it is not $PHASE_TAG"
    cp "$HERE/k1/$lib" "$PHASE/phase_correction/$lib" || die "could not copy $lib"
    chmod 755 "$PHASE/phase_correction/$lib"
    loads "$PHASE/phase_correction/$lib" || die "the printer's Python can't load $lib: not linked"
    ln -sfn "$PHASE/phase_correction" "$LINK" || die "could not link $LINK"
    sync
    say "Phase correction installed."
    if [ -z "$(in_config)" ]; then
        say "Now add this to printer.cfg, above the SAVE_CONFIG block:"
        say ""
        say "[phase_correction]"
        say "steppers: stepper_x, stepper_y"
        say "compression_error: 0.00001"
        say ""
    fi
    say "Then restart Klipper: /etc/init.d/S55klipper_service restart"
    say "and with an empty plate: G28, PHASE_CORRECTION_CALIBRATE, PHASE_CORRECTION_VERIFY"
}

do_undo() {
    idle
    cfg=$(in_config)
    [ -z "$cfg" ] || die "remove [phase_correction] from $cfg first: without the plugin Klipper would not start"
    if [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$PHASE/phase_correction" ]; then
        rm -f "$LINK"
        say "Phase correction unlinked ($PHASE is still there, delete it if you like)."
    fi
    if [ -f "$LIVE" ] && [ "$(sum "$LIVE")" = "$(sum "$FIX")" ]; then
        git -C "$KLIPPER" checkout -q HEAD -- klippy/chelper/c_helper.so || die "could not restore c_helper.so"
        say "Pellcorp's c_helper.so is back."
    fi
    sync
    say "Restart Klipper: /etc/init.d/S55klipper_service restart"
}

case "${1:-check}" in
    check) do_check ;;
    steps) do_steps ;;
    phase) do_phase ;;
    undo) do_undo ;;
    *) sed -n '2,14s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
