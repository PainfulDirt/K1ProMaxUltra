#!/bin/sh
# shellcheck disable=SC2016,SC2034,SC2086,SC2115,SC2119,SC2120
# Tests for dist/install.sh and dist/rollback.sh against a fake tree, under
# BusyBox ash like the K1's /bin/sh:
#   docker run --rm -v "$PWD":/w -w /w alpine:3 sh tests/test_dist.sh
# (or plain `sh tests/test_dist.sh`). Nothing here touches a real printer:
# Moonraker, pidof and the init script are small fakes, the "screen" is a
# sleep process, and the binaries are text files.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { if eval "$1"; then ok "$2"; else bad "$2"; fi; }
md5() { md5sum < "$1" | cut -d' ' -f1; }

T=$(mktemp -d)
trap 'kill $(cat "$T/pid" 2>/dev/null) 2>/dev/null; rm -rf "$T" "$T.install-out"' EXIT

setup() {
  kill "$(cat "$T/pid" 2>/dev/null)" 2>/dev/null  # the previous fake screen
  rm -rf "$T"/* 2>/dev/null
  mkdir -p "$T/usr/data/grumpyscreen" "$T/config" "$T/bin" "$T/pkg"
  G="$T/usr/data/grumpyscreen"
  printf 'STOCK\n' > "$G/grumpyscreen"; chmod 755 "$G/grumpyscreen"
  printf '[ui]\ndisplay_rotate: 3\n' > "$G/grumpyscreen.cfg"
  printf 'GIT_SHA=12bbc11\nTIMESTAMP=1790287662\n' > "$G/release.info"
  printf '[theme]\nprimary_colour: blue\n' > "$T/config/grumpyscreen.ini"
  CFG_MD5=$(md5 "$G/grumpyscreen.cfg"); REL_MD5=$(md5 "$G/release.info"); INI_MD5=$(md5 "$T/config/grumpyscreen.ini")
  # fake Moonraker: answers with $T/state.json (missing file = no answer)
  cat > "$T/bin/curl" <<EOF
#!/bin/sh
[ -f "$T/state.json" ] && cat "$T/state.json"
exit 0
EOF
  # fake pidof: the recorded "screen" pid while that process lives
  cat > "$T/bin/pidof" <<EOF
#!/bin/sh
p=\$(cat "$T/pid" 2>/dev/null) || exit 1
kill -0 "\$p" 2>/dev/null && echo "\$p"
EOF
  # fake init script: restart = stop the old "screen", start a new one that
  # logs the binary's first line as its version; a binary saying CRASH dies
  # after a second (as a crashing screen would, before any respawn)
  cat > "$T/bin/init" <<EOF
#!/bin/sh
[ "\$1" = restart ] || exit 1
kill \$(cat "$T/pid" 2>/dev/null) 2>/dev/null
v=\$(head -n 1 "$G/grumpyscreen")
echo "2026-12-22 [INFO ] GrumpyScreen Version: \$v" >> "$T/log"
case "\$v" in
  *CRASH*) sleep 1 & ;;
  *) sleep 1000 & ;;
esac
echo \$! > "$T/pid"
EOF
  chmod 755 "$T/bin/"*
  # the package: the real scripts, a fake binary, fresh checksums
  cp "$ROOT/dist/install.sh" "$ROOT/dist/rollback.sh" "$ROOT/dist/lib.sh" "$ROOT/dist/VERSION" "$T/pkg/"
  printf '%s\n' "${1:-NEW}" > "$T/pkg/grumpyscreen"
  (cd "$T/pkg" && sha256sum grumpyscreen install.sh rollback.sh lib.sh VERSION > SHA256SUMS)
  # a running stock screen
  "$T/bin/init" restart
}

state() {  # print_stats state, idle_timeout state
  printf '{"result": {"eventtime": 1.0, "status": {"print_stats": {"state": "%s"}, "idle_timeout": {"state": "%s"}}}}' "$1" "$2" > "$T/state.json"
}

export GS_DIR="$T/usr/data/grumpyscreen" INIT="$T/bin/init" GS_LOG="$T/log" CURL="$T/bin/curl" \
  PIDOF="$T/bin/pidof" STAY=2 START_WAIT=4 MOONRAKER=http://fake
run_install() { sh "$T/pkg/install.sh" "$@" > "$T/out" 2>&1; echo $? > "$T/rc"; }
run_rollback() { sh "$T/pkg/rollback.sh" "$@" > "$T/out" 2>&1; echo $? > "$T/rc"; }
rc() { cat "$T/rc"; }
nobackup() { ! ls -d "$GS_DIR".bak-* >/dev/null 2>&1; }
untouched() {
  [ "$(md5 "$GS_DIR/grumpyscreen.cfg")" = "$CFG_MD5" ] && [ "$(md5 "$GS_DIR/release.info")" = "$REL_MD5" ] &&
    [ "$(md5 "$T/config/grumpyscreen.ini")" = "$INI_MD5" ]
}
bin_is() { [ "$(head -n 1 "$GS_DIR/grumpyscreen")" = "$1" ]; }

echo "install refuses when the printer is not idle"
for s in "printing Printing" "paused Ready" "standby Printing"; do
  setup; state $s; run_install
  check '[ "$(rc)" != 0 ] && bin_is STOCK && nobackup && untouched' "state '$s' refused, nothing changed"
  check 'grep -q "not idle" "$T/out"' "state '$s' says why"
done
setup; rm -f "$T/state.json"; run_install
check '[ "$(rc)" != 0 ] && bin_is STOCK && nobackup && grep -q "does not answer" "$T/out"' "Moonraker down: refused"
setup; printf '{"error": {"code": 503, "message": "Klippy Host not connected"}}' > "$T/state.json"; run_install
check '[ "$(rc)" != 0 ] && bin_is STOCK && nobackup && grep -q "not ready" "$T/out"' "Klipper not ready: refused"

echo "install refuses a damaged package"
setup; state standby Idle; printf 'NEW but truncated' > "$T/pkg/grumpyscreen"; run_install
check '[ "$(rc)" != 0 ] && bin_is STOCK && nobackup && grep -q SHA256SUMS "$T/out"' "checksum mismatch: refused, nothing changed"

echo "install --check"
setup; state complete Idle; run_install --check
check '[ "$(rc)" = 0 ] && bin_is STOCK && nobackup && grep -q "nothing changed" "$T/out"' "--check passes and changes nothing"

echo "install, idle printer"
setup; state standby Idle; OLDPID=$(cat "$T/pid"); NOW=20261222-120000 run_install
B="$GS_DIR.bak-20261222-120000"
check '[ "$(rc)" = 0 ]' "exit 0"
check 'bin_is NEW' "new binary installed"
check '[ -x "$GS_DIR/grumpyscreen" ] && [ ! -e "$GS_DIR/grumpyscreen.new" ]' "executable, no leftovers"
check '[ -d "$B" ] && [ "$(head -n 1 "$B/grumpyscreen")" = STOCK ] && [ -f "$B/grumpyscreen.cfg" ] && [ -f "$B/release.info" ]' "full backup of the old folder"
check 'untouched' "grumpyscreen.cfg, release.info, grumpyscreen.ini untouched"
check 'grep -q "^BACKUP=$B" "$GS_DIR/k1max-redesign.info"' "k1max-redesign.info names the backup"
check '[ "$(cat "$T/pid")" != "$OLDPID" ] && kill -0 "$(cat "$T/pid")"' "screen restarted and running"
check 'grep -q "installed: .*GrumpyScreen Version: NEW" "$T/out"' "reports the running version"
cp "$T/out" "$T.install-out"

echo "install again with the same timestamp"
state standby Idle; NOW=20261222-120000 run_install
check '[ "$(rc)" != 0 ] && grep -q "already exists" "$T/out" && bin_is NEW' "refuses to overwrite a backup"

echo "rollback"
state printing Printing; run_rollback
check '[ "$(rc)" != 0 ] && bin_is NEW' "refused while printing, nothing changed"
state standby Idle; STOCK_MD5=$(md5 "$B/grumpyscreen") run_rollback
check '[ "$(rc)" = 0 ] && bin_is STOCK' "previous binary back"
check '[ ! -e "$GS_DIR/k1max-redesign.info" ] && [ -d "$B" ] && untouched' "info removed, backup kept, configs untouched"
check 'grep -q "stock GrumpyScreen" "$T/out" && grep -q "rolled back: .*Version: STOCK" "$T/out"' "says it is the stock screen, running"
setup; state standby Idle; run_rollback
check '[ "$(rc)" != 0 ] && grep -q "no backup found" "$T/out" && bin_is STOCK' "no backup: refused"

echo "install of a screen that crashes: automatic rollback"
setup "NEW CRASH"; state standby Idle; NOW=20261222-130000 run_install
check '[ "$(rc)" != 0 ]' "exit non-zero"
check 'bin_is STOCK && [ ! -e "$GS_DIR/k1max-redesign.info" ]' "old binary back, no info file"
check 'kill -0 "$(cat "$T/pid")" && tail -n 1 "$T/log" | grep -q STOCK' "old screen running again"
check '[ -d "$GS_DIR.bak-20261222-130000" ] && grep -q "previous one is back" "$T/out"' "backup kept, message says so"

echo
echo "install output (idle case):"
sed "s/^/    /" "$T.install-out"
echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
