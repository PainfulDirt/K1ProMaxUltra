# shellcheck shell=sh disable=SC2012,SC2034
# Shared by install.sh and rollback.sh (BusyBox ash on the K1). Every path and
# tool can be overridden from the environment, which is how the local tests
# run them against a fake tree; on the printer the defaults apply.

GS_DIR=${GS_DIR:-/usr/data/grumpyscreen}
GS_BIN_NAME=grumpyscreen
INIT=${INIT:-/etc/init.d/S99grumpyscreen}
GS_LOG=${GS_LOG:-/usr/data/printer_data/logs/grumpyscreen.log}
MOONRAKER=${MOONRAKER:-http://127.0.0.1:7125}
CURL=${CURL:-curl}
PIDOF=${PIDOF:-pidof}
STAY=${STAY:-20}          # seconds the new process must stay up (no respawn)
START_WAIT=${START_WAIT:-30}  # seconds to wait for it to appear at all

say() { echo "k1-screen: $*"; }
die() { echo "k1-screen: ERROR: $*" >&2; exit 1; }

# The printer must be idle: no print (printing or paused) and nothing running
# (idle_timeout "Printing" = a macro or calibration is busy). If Moonraker
# does not answer, or Klipper is not ready, refuse too: better to wait than
# guess. Prints the reason and returns 1 when not idle.
printer_idle() {
  q=$($CURL -s -m 5 "$MOONRAKER/printer/objects/query?print_stats=state&idle_timeout=state" 2>/dev/null)
  if [ -z "$q" ]; then
    echo "Moonraker at $MOONRAKER does not answer"
    return 1
  fi
  ps=$(echo "$q" | sed -n 's/.*"print_stats": *{[^}]*"state": *"\([a-z]*\)".*/\1/p')
  it=$(echo "$q" | sed -n 's/.*"idle_timeout": *{[^}]*"state": *"\([A-Za-z]*\)".*/\1/p')
  if [ -z "$ps" ] || [ -z "$it" ]; then
    echo "Klipper is not ready (Moonraker: $(echo "$q" | head -c 160))"
    return 1
  fi
  case "$ps" in
    printing|paused) echo "a print is $ps"; return 1 ;;
  esac
  if [ "$it" = "Printing" ]; then
    echo "Klipper is busy (a macro or calibration is running)"
    return 1
  fi
  return 0
}

screen_pid() { $PIDOF "$GS_BIN_NAME" 2>/dev/null | awk '{print $1}'; }

# Restart the screen service and check the new process comes up and then
# stays the same process for $STAY seconds (supervise-daemon would respawn a
# crashing binary under a new PID). Returns 1 when it does not.
restart_and_verify() {
  old=$(screen_pid)
  $INIT restart >/dev/null 2>&1
  t=0
  pid=""
  while [ $t -lt "$START_WAIT" ]; do
    pid=$(screen_pid)
    if [ -n "$pid" ] && [ "$pid" != "$old" ]; then break; fi
    pid=""
    sleep 1
    t=$((t + 1))
  done
  if [ -z "$pid" ]; then
    say "the screen did not start within ${START_WAIT}s"
    return 1
  fi
  say "screen started (pid $pid), watching it for ${STAY}s"
  sleep "$STAY"
  now=$(screen_pid)
  if [ "$now" != "$pid" ]; then
    say "the screen did not stay up (pid $pid, now '${now:-none}'): it crashed or was respawned"
    return 1
  fi
  return 0
}

# The binary's version line from this start in the log (if the log is there)
last_version_line() {
  [ -f "$GS_LOG" ] && grep "GrumpyScreen Version" "$GS_LOG" | tail -n 1
}

# --- boot animation (install-boot.sh, rollback-boot.sh) ----------------------
# /usr/bin/boot_display (started by S12boot_display) plays every regular file
# of /etc/boot-display/part0/ in name order as a 480x800 JPEG, looping until
# the screen starts. Pellcorp makes that folder a symlink to
# $BOOT_DIR/part0, so only $BOOT_DIR is ever written; /etc is only read.
# Nothing but frames may sit in part0 (any regular file there is decoded):
# the install's own note is $BOOT_DIR/k1max-boot.info, next to it.
BOOT_DIR=${BOOT_DIR:-/usr/data/boot-display}
BOOT_ETC=${BOOT_ETC:-/etc/boot-display}
BOOT_INFO="$BOOT_DIR/k1max-boot.info"
CP=${CP:-cp}

# The layout this package was made for: $BOOT_ETC/part0 a symlink to
# $BOOT_DIR/part0 (a folder), a conf for 480x800 with one part. Prints the
# reason and returns 1 otherwise.
boot_layout_ok() {
  l=$(readlink "$BOOT_ETC/part0" 2>/dev/null)
  if [ ! -L "$BOOT_ETC/part0" ] || [ "$l" != "$BOOT_DIR/part0" ]; then
    echo "$BOOT_ETC/part0 is not a symlink to $BOOT_DIR/part0 (it is: ${l:-not a symlink or missing})"
    return 1
  fi
  c="$BOOT_ETC/boot-display.conf"
  [ -f "$c" ] || { echo "there is no $c"; return 1; }
  if ! grep -q '^width: *480 *$' "$c" || ! grep -q '^height: *800 *$' "$c" ||
     ! grep -q '^parts: *1 *$' "$c" || ! grep -q '{ *part0 *}' "$c"; then
    echo "$c is not for 480x800 with the one part part0 ($(tr '\n' ' ' < "$c"))"
    return 1
  fi
  if [ ! -d "$BOOT_DIR/part0" ]; then
    if [ -d "$BOOT_DIR/part0.old" ]; then
      echo "$BOOT_DIR/part0 is missing but part0.old is there (an earlier run was cut off): a run without --check puts it back"
    else
      echo "$BOOT_DIR/part0 is not a folder"
    fi
    return 1
  fi
  return 0
}

# Checks the frames folder $1: only regular, non-empty files (boot_display
# skips symlinks and cannot decode an empty file), at least one. With $2:
# the very same names and contents as in $2. Sets FRAMES_N; prints the
# reason and returns 1 otherwise.
frames_ok() {
  FRAMES_N=0
  for f in "$1"/* "$1"/.[!.]*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    b=${f##*/}
    if [ -L "$f" ] || [ ! -f "$f" ]; then echo "$b is not a regular file"; return 1; fi
    [ -s "$f" ] || { echo "$b is empty"; return 1; }
    if [ -n "${2:-}" ]; then
      if [ ! -f "$2/$b" ] || [ "$(md5sum < "$f")" != "$(md5sum < "$2/$b")" ]; then
        echo "$b differs from $2/$b"
        return 1
      fi
    fi
    FRAMES_N=$((FRAMES_N + 1))
  done
  [ "$FRAMES_N" -gt 0 ] || { echo "no frames in $1"; return 1; }
  if [ -n "${2:-}" ]; then
    m=$(ls -A "$2" | wc -l | tr -d ' ')
    [ "$FRAMES_N" = "$m" ] || { echo "$FRAMES_N files in $1 but $m in $2"; return 1; }
  fi
  return 0
}

# boot_display is running now (between S12 and the screen's start, or if the
# screen never started): refuse to change its frames under it.
boot_playing() { [ -n "$($PIDOF boot_display 2>/dev/null)" ]; }

# A power loss between the two renames of boot_swap_in leaves part0 missing
# and part0.old complete: put it back.
boot_recover() {
  if [ ! -e "$BOOT_DIR/part0" ] && [ -d "$BOOT_DIR/part0.old" ]; then
    mv "$BOOT_DIR/part0.old" "$BOOT_DIR/part0" && say "put back $BOOT_DIR/part0 from an interrupted earlier run"
  fi
}

# Puts the frames of folder $1 in place of $BOOT_DIR/part0: copies them to
# part0.new, checks the copy is exactly $1, then renames part0 -> part0.old
# and part0.new -> part0 (part0.old goes back if the second rename fails)
# and removes part0.old. part0 is never half-written. Prints the reason and
# returns 1 on failure, with part0 as it was.
boot_swap_in() {
  P="$BOOT_DIR/part0"
  rm -rf "$P.new" "$P.old"
  if ! mkdir "$P.new" || ! $CP "$1"/* "$P.new"/ || ! chmod 644 "$P.new"/*; then
    rm -rf "$P.new"
    echo "copying the frames to $P.new failed"
    return 1
  fi
  if ! why=$(frames_ok "$P.new" "$1"); then
    rm -rf "$P.new"
    echo "the copy in $P.new is not complete ($why)"
    return 1
  fi
  if ! mv "$P" "$P.old"; then
    rm -rf "$P.new"
    echo "could not move $P aside"
    return 1
  fi
  if ! mv "$P.new" "$P"; then
    mv "$P.old" "$P"
    rm -rf "$P.new"
    echo "could not move the new frames in place; the old ones are back"
    return 1
  fi
  rm -rf "$P.old"
  return 0
}
