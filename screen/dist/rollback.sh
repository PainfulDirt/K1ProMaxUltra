#!/bin/sh
# shellcheck disable=SC2012,SC2015
# K1 Max screen redesign: go back to the previous screen (run as root).
#
#   sh rollback.sh                 newest /usr/data/grumpyscreen.bak-* backup
#   sh rollback.sh <backup dir>    a given backup
#
# Puts the backup's binary back (only the binary: install.sh never changed
# any other file), removes k1max-redesign.info, restarts S99grumpyscreen and
# checks the screen stays up. Refuses while the printer prints or is busy.
# The backup folder is kept.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=screen/dist/lib.sh
. "$HERE/lib.sh"

if [ -n "${1:-}" ]; then
  BACKUP=$1
else
  BACKUP=$(ls -d "$GS_DIR".bak-* 2>/dev/null | sort | tail -n 1)
fi
[ -n "$BACKUP" ] && [ -f "$BACKUP/$GS_BIN_NAME" ] || die "no backup found (looked for $GS_DIR.bak-*): nothing changed"
say "backup: $BACKUP"

why=$(printer_idle) || die "printer not idle: $why. Nothing changed."
say "printer is idle"

cp "$BACKUP/$GS_BIN_NAME" "$GS_DIR/$GS_BIN_NAME.new" && chmod 755 "$GS_DIR/$GS_BIN_NAME.new" \
  && mv -f "$GS_DIR/$GS_BIN_NAME.new" "$GS_DIR/$GS_BIN_NAME" || {
  rm -f "$GS_DIR/$GS_BIN_NAME.new"
  die "copying the backup's binary failed; nothing changed"
}
rm -f "$GS_DIR/k1max-redesign.info"
say "previous binary in place"
if [ "$(md5sum < "$GS_DIR/$GS_BIN_NAME" | cut -d' ' -f1)" = "${STOCK_MD5:-51f17d73f10107916a94162188b50ab6}" ]; then
  say "this is the stock GrumpyScreen 12bbc11 (the binary the printer had before the redesign)"
fi
if restart_and_verify; then
  say "rolled back: $(last_version_line)"
  exit 0
fi
die "the screen did not stay up after the rollback: check $GS_LOG"
