#!/bin/sh
# shellcheck disable=SC2012
# K1 Max boot animation: go back to the previous boot animation (run as root).
#
#   sh rollback-boot.sh                 the frames from before the first
#                                       install-boot.sh (the newest backup
#                                       whose README.txt says ORIGIN=previous)
#   sh rollback-boot.sh <backup dir>    a given /usr/data/boot-display.bak-*
#
# Copies the backup's frames to /usr/data/boot-display/part0.new, checks
# them against the backup and swaps the folders by renaming, like
# install-boot.sh (part0 is never half-written; on failure it stays as it
# was). /etc is not touched; the backup folder is kept. Shows at the next boot.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=screen/dist/lib.sh
. "$HERE/lib.sh"

if [ -n "${1:-}" ]; then
  BACKUP=${1%/}
else
  BACKUP=""
  for d in $(ls -d "$BOOT_DIR".bak-* 2>/dev/null | sort -r); do
    if grep -q '^ORIGIN=previous$' "$d/README.txt" 2>/dev/null && [ -d "$d/part0" ]; then
      BACKUP=$d
      break
    fi
  done
  [ -n "$BACKUP" ] || die "no backup of the previous boot animation found (looked for $BOOT_DIR.bak-*/README.txt with ORIGIN=previous); give one: sh $0 <backup dir>. Nothing changed."
fi
[ -d "$BACKUP/part0" ] || die "$BACKUP/part0 is not a folder: nothing changed"
why=$(frames_ok "$BACKUP/part0") || die "the backup's frames: $why. Nothing changed."
frames_ok "$BACKUP/part0" >/dev/null
say "backup: $BACKUP ($FRAMES_N frames)"

boot_recover
why=$(boot_layout_ok) || die "boot display not as expected: $why. Nothing changed."
boot_playing && die "the boot animation is playing right now (the screen has not started): try again once the screen runs. Nothing changed."

why=$(boot_swap_in "$BACKUP/part0") || die "$why. The frames are as before."
frames_ok "$BOOT_DIR/part0" "$BACKUP/part0" >/dev/null || die "after the swap $BOOT_DIR/part0 does not match $BACKUP/part0: check it"
if grep -q '^ORIGIN=k1max$' "$BACKUP/README.txt" 2>/dev/null; then
  {
    echo "K1 Max boot animation: $FRAMES_N frames, restored from $BACKUP"
    sed -n 's/^  //p' "$BACKUP/README.txt"
  } > "$BOOT_INFO"
  say "rolled back to an earlier K1 Max animation ($FRAMES_N frames); shows at the next boot"
else
  rm -f "$BOOT_INFO"
  say "rolled back: $FRAMES_N frames from $BACKUP in $BOOT_DIR/part0; shows at the next boot"
fi
exit 0
