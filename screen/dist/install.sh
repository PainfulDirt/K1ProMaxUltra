#!/bin/sh
# shellcheck disable=SC2002,SC2015
# K1 Max screen redesign: install on the K1 (run as root from this folder).
#
#   sh install.sh            check, back up, install, restart, verify
#   sh install.sh --check    only the checks (files, idle printer, space)
#
# What it does, in order (stops at the first problem, nothing changed yet):
#  1. checks this folder against SHA256SUMS;
#  2. checks the printer is idle (Moonraker: no print, nothing running);
#  3. checks there is room for a backup;
#  4. copies /usr/data/grumpyscreen to /usr/data/grumpyscreen.bak-<date>
#     (the whole folder: binary, grumpyscreen.cfg, release.info);
#  5. replaces ONLY the binary (atomic rename) and writes k1max-redesign.info.
#     No config file is touched: grumpyscreen.cfg, release.info and
#     printer_data/config/grumpyscreen.ini stay as they are;
#  6. restarts S99grumpyscreen and checks the new screen stays up for 20 s.
#     If it does not, the old binary goes back automatically (and is
#     restarted), and the script exits with an error.
# Undo later: sh rollback.sh (restores the binary from the newest backup).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=screen/dist/lib.sh
. "$HERE/lib.sh"
NOW=${NOW:-$(date +%Y%m%d-%H%M%S)}
BACKUP="$GS_DIR.bak-$NOW"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

# 1. the package itself
cd "$HERE" || die "cannot enter $HERE"
sha256sum -c SHA256SUMS >/dev/null 2>&1 || {
  sha256sum -c SHA256SUMS 2>&1 | grep -v ': OK$' >&2
  die "this folder does not match SHA256SUMS (incomplete copy?): nothing changed"
}
say "package OK ($(cat VERSION 2>/dev/null | head -n 1))"
[ -x "$GS_DIR/$GS_BIN_NAME" ] || die "no screen binary at $GS_DIR/$GS_BIN_NAME: nothing changed"

# 2. the printer
why=$(printer_idle) || die "printer not idle: $why. Nothing changed."
say "printer is idle"

# 3. room for the backup and the new binary (sizes in KB)
need=$(( $(du -sk "$GS_DIR" | awk '{print $1}') + $(du -k "$HERE/$GS_BIN_NAME" | awk '{print $1}') + 1024 ))
free=$(df -kP "$(dirname "$GS_DIR")" | awk 'NR==2 {print $4}')
[ -n "$free" ] && [ "$free" -gt "$need" ] || die "not enough space in $(dirname "$GS_DIR") (${free:-?} KB free, $need KB needed)"

if [ "$CHECK_ONLY" = 1 ]; then
  say "checks passed (--check: nothing changed)"
  exit 0
fi

# 4. backup
[ -e "$BACKUP" ] && die "$BACKUP already exists: nothing changed"
cp -a "$GS_DIR" "$BACKUP" || die "backup to $BACKUP failed: nothing changed"
a=$(md5sum < "$GS_DIR/$GS_BIN_NAME"); b=$(md5sum < "$BACKUP/$GS_BIN_NAME")
[ "$a" = "$b" ] || die "backup copy differs from the original: nothing changed (check $BACKUP)"
say "backup: $BACKUP"

# 5. install the binary only (rename over the old one: never a half-written file)
cp "$HERE/$GS_BIN_NAME" "$GS_DIR/$GS_BIN_NAME.new" && chmod 755 "$GS_DIR/$GS_BIN_NAME.new" \
  && mv -f "$GS_DIR/$GS_BIN_NAME.new" "$GS_DIR/$GS_BIN_NAME" || {
  rm -f "$GS_DIR/$GS_BIN_NAME.new"
  die "copying the new binary failed; the old one is still in place"
}
{
  cat "$HERE/VERSION"
  echo "INSTALLED=$NOW"
  echo "BACKUP=$BACKUP"
} > "$GS_DIR/k1max-redesign.info"
say "new binary in place"

# 6. restart and verify; on failure put the old binary back
if restart_and_verify; then
  say "installed: $(last_version_line)"
  say "undo with: sh $HERE/rollback.sh"
  exit 0
fi
say "rolling back to the previous binary"
cp "$BACKUP/$GS_BIN_NAME" "$GS_DIR/$GS_BIN_NAME.new" && mv -f "$GS_DIR/$GS_BIN_NAME.new" "$GS_DIR/$GS_BIN_NAME"
rm -f "$GS_DIR/k1max-redesign.info"
if restart_and_verify; then
  die "the new screen did not stay up; the previous one is back and running (backup kept: $BACKUP)"
fi
die "the new screen did not stay up AND the previous one did not either: check $GS_LOG"
