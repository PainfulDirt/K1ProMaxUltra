#!/bin/sh
# shellcheck disable=SC2012,SC2015,SC2115
# Fill dist/ from the MIPS build: the binary, VERSION, SHA256SUMS, and the
# boot animation's frames (boot/part0, from tools/make_boot.py).
#   tools/make_dist.sh     (after tools/dmake.sh src mips)
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
B=$ROOT/src/build/mips/bin/grumpyscreen
D=$ROOT/dist
[ -f "$B" ] || { echo "no MIPS build at $B (tools/dmake.sh src mips)"; exit 1; }
F=$ROOT/boot/part0
n=$(ls "$F"/pic_*.jpg 2>/dev/null | wc -l)
[ "$n" -gt 0 ] || { echo "no boot frames in $F (python3 tools/make_boot.py)"; exit 1; }
cp "$B" "$D/grumpyscreen"
rm -rf "$D/boot" && mkdir -p "$D/boot/part0" && cp "$F"/pic_*.jpg "$D/boot/part0/"
chmod 644 "$D/boot/part0"/*
chmod 755 "$D/grumpyscreen" "$D/install.sh" "$D/rollback.sh" "$D/install-boot.sh" "$D/rollback-boot.sh"
REV=$(git -C "$ROOT/src" rev-parse --short HEAD)
DIRTY=$(git -C "$ROOT/src" status --porcelain --untracked-files=no | grep -q . && echo "-dirty" || true)
{
  echo "K1 Max screen redesign, branch $(git -C "$ROOT/src" rev-parse --abbrev-ref HEAD), commit $REV$DIRTY"
  echo "BUILT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "BASE=pellcorp/grumpyscreen 12bbc11 (the printer's stock build, md5 51f17d73f10107916a94162188b50ab6)"
  echo "BINARY_MD5=$(md5sum < "$D/grumpyscreen" | cut -d' ' -f1)"
  echo "BINARY_SIZE=$(wc -c < "$D/grumpyscreen" | tr -d ' ')"
} > "$D/VERSION"
cd "$D" && sha256sum grumpyscreen install.sh rollback.sh lib.sh VERSION \
  install-boot.sh rollback-boot.sh boot/part0/pic_*.jpg > SHA256SUMS
cat "$D/VERSION"; cat "$D/SHA256SUMS"
