#!/bin/sh
# shellcheck disable=SC2015
# K1 Max boot animation: install on the K1 (run as root from this folder).
#
#   sh install-boot.sh            check, back up, install
#   sh install-boot.sh --check    only the checks (nothing changed)
#
# Replaces the frames the boot display plays (Pellcorp's "SIMPLE AF") with
# the 45 frames in boot/part0/: same names (pic_000.jpg ..), same size and
# format (480x800 baseline JPEG), about the same total size.
# In order, stopping at the first problem with nothing changed:
#  1. checks the frames and these scripts against SHA256SUMS;
#  2. checks the boot display is set up as expected: /etc/boot-display/part0
#     a symlink to /usr/data/boot-display/part0, boot-display.conf for
#     480x800 with one part (/etc is only read, never written);
#  3. checks the boot animation is not playing right now, and the space;
#  4. copies /usr/data/boot-display/part0 to
#     /usr/data/boot-display.bak-<date>/part0, with a README.txt saying what
#     it is;
#  5. copies the new frames to part0.new, checks them, and swaps the folders
#     by renaming (part0 is never half-written; on any failure the old
#     frames stay). Writes /usr/data/boot-display/k1max-boot.info.
# Nothing restarts: the new animation shows at the next boot.
# Undo: sh rollback-boot.sh (restores the frames from before the first
# install-boot.sh).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=screen/dist/lib.sh
. "$HERE/lib.sh"
NOW=${NOW:-$(date +%Y%m%d-%H%M%S)}
BACKUP="$BOOT_DIR.bak-$NOW"
NEW="$HERE/boot/part0"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

# 1. the package: every frame and script listed in SHA256SUMS and matching,
#    and no frame that is not listed
cd "$HERE" || die "cannot enter $HERE"
[ -f SHA256SUMS ] || die "no SHA256SUMS here: nothing changed"
listed=0
while read -r sum name; do
  case "$name" in
    boot/part0/*) listed=$((listed + 1)) ;;
    install-boot.sh|rollback-boot.sh|lib.sh) ;;
    *) continue ;;
  esac
  [ -f "$name" ] && [ "$(sha256sum < "$name" | cut -d' ' -f1)" = "$sum" ] ||
    die "$name does not match SHA256SUMS (incomplete copy?): nothing changed"
done < SHA256SUMS
why=$(frames_ok "$NEW") || die "the package's frames: $why. Nothing changed."
frames_ok "$NEW" >/dev/null
[ "$listed" -gt 0 ] && [ "$listed" = "$FRAMES_N" ] ||
  die "SHA256SUMS lists $listed frames, boot/part0 has $FRAMES_N: nothing changed"
say "package OK: $FRAMES_N frames ($(head -n 1 VERSION 2>/dev/null))"

# 2. the boot display as Pellcorp set it up (a real run first finishes an
#    earlier run that was cut off between its two renames)
[ "$CHECK_ONLY" = 1 ] || boot_recover
why=$(boot_layout_ok) || die "boot display not as expected: $why. Nothing changed."
say "boot display: $BOOT_ETC/part0 -> $BOOT_DIR/part0, 480x800, one part"

# 3. not playing right now; room for the backup and the new frames (KB)
boot_playing && die "the boot animation is playing right now (the screen has not started): try again once the screen runs. Nothing changed."
need=$(( $(du -sk "$BOOT_DIR/part0" | awk '{print $1}') + $(du -sk "$NEW" | awk '{print $1}') + 512 ))
free=$(df -kP "$BOOT_DIR" | awk 'NR==2 {print $4}')
[ -n "$free" ] && [ "$free" -gt "$need" ] || die "not enough space in $BOOT_DIR (${free:-?} KB free, $need KB needed)"

if [ "$CHECK_ONLY" = 1 ]; then
  say "checks passed (--check: nothing changed)"
  exit 0
fi

# 4. backup, and a note on what it holds: the frames before any
#    install-boot.sh ("previous"), or an earlier K1 Max animation ("k1max")
[ -e "$BACKUP" ] && die "$BACKUP already exists: nothing changed"
origin=previous
[ -f "$BOOT_INFO" ] && origin=k1max
why=""
if ! mkdir -p "$BACKUP" || ! cp -a "$BOOT_DIR/part0" "$BACKUP/part0" ||
   ! why=$(frames_ok "$BACKUP/part0" "$BOOT_DIR/part0"); then
  die "backup to $BACKUP failed${why:+ ($why)}: nothing changed (check $BACKUP)"
fi
{
  echo "Backup of $BOOT_DIR/part0 ($FRAMES_N frames) made by install-boot.sh on $NOW,"
  if [ "$origin" = k1max ]; then
    echo "holding an earlier K1 Max boot animation:"
    sed 's/^/  /' "$BOOT_INFO"
  else
    echo "holding the boot animation from before the K1 Max one (Pellcorp's)."
  fi
  echo "ORIGIN=$origin"
  echo "Restore: sh $HERE/rollback-boot.sh $BACKUP"
} > "$BACKUP/README.txt"
say "backup: $BACKUP ($origin animation)"

# 5. the new frames, by renaming a checked copy
why=$(boot_swap_in "$NEW") || die "$why. The frames are as before (backup kept: $BACKUP)"
frames_ok "$BOOT_DIR/part0" "$NEW" >/dev/null || die "after the swap $BOOT_DIR/part0 does not match the package: check it (backup: $BACKUP)"
{
  echo "K1 Max boot animation: $FRAMES_N frames, installed $NOW"
  head -n 1 "$HERE/VERSION" 2>/dev/null
  echo "BACKUP=$BACKUP"
} > "$BOOT_INFO"
say "installed: $FRAMES_N frames in $BOOT_DIR/part0; shows at the next boot"
say "undo with: sh $HERE/rollback-boot.sh"
exit 0
