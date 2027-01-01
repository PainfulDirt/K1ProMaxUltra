#!/bin/sh
# Rebuild the two MIPS libraries on a PC (needs Docker, git and the printer's
# own libc: the K1 has no compiler, and Debian's mipsel libc is another one).
#   sh build.sh LIBDIR [OUTDIR]
# LIBDIR holds libc.so.6, libm.so.6 and libpthread.so.0 copied from the K1:
#   mkdir k1libs; for l in libc.so.6 libm.so.6 libpthread.so.0; do
#       ssh root@<printer> "cat /lib/$l" > k1libs/$l; done
# The sources are fetched at the versions setup.sh checks for. Another Kalico
# or plugin version: KALICO=<commit> PHASE=<tag> sh build.sh ..., then change
# the three constants at the top of setup.sh.
set -e
KALICO=${KALICO:-e907be1bf7d126658f1e2fa5c39ed971551d82e2}
PHASE=${PHASE:-v0.16.0}
HERE=$(cd "$(dirname "$0")" && pwd)
[ -f "$1/libc.so.6" ] && [ -f "$1/libm.so.6" ] && [ -f "$1/libpthread.so.0" ] || {
    sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 2; }
LIBS=$(cd "$1" && pwd)
mkdir -p "${2:-$HERE/out}"
OUT=$(cd "${2:-$HERE/out}" && pwd)
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT

git clone -q --filter=blob:none --no-checkout https://github.com/pellcorp/kalico.git "$W/kalico"
git -C "$W/kalico" checkout -q "$KALICO" -- klippy/chelper
git clone -q --filter=blob:none --no-checkout https://github.com/tetsu97/klipper-phase-correction.git "$W/phase"
git -C "$W/phase" checkout -q "$PHASE" -- phase_correction
mkdir -p "$W/src" "$W/lib" "$W/out"
cp "$W"/kalico/klippy/chelper/*.[ch] "$W/phase/phase_correction/phase_sk.c" "$HERE/k1_libgcc_compat.c" "$W/src/"
cp "$HERE/sync-stepgen.patch" "$HERE/cross.sh" "$W/"
cp "$LIBS/libc.so.6" "$LIBS/libm.so.6" "$LIBS/libpthread.so.0" "$W/lib/"

docker build -q -t k1-mipsel-cross "$HERE" > /dev/null
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$W:/w" k1-mipsel-cross sh /w/cross.sh

# the plugin looks for phase_sk-<fingerprint>.so (its core.py: the sha256 of
# the defines, phase_sk.c and four chelper headers, the first 16 characters)
FP=$( (printf '%s' -DPS_SK_HAS_SC; cd "$W/src"; cat phase_sk.c itersolve.h trapq.h list.h compiler.h) | sha256sum | cut -c1-16)
cp "$W/out/c_helper.so" "$OUT/c_helper.so"
cp "$W/out/phase_sk.so" "$OUT/phase_sk-$FP.so"
echo "chelper tree: $(git -C "$W/kalico" rev-parse "$KALICO:klippy/chelper")"
echo "plugin commit: $(git -C "$W/phase" rev-parse "$PHASE^{commit}")"
(cd "$OUT" && sha256sum c_helper.so "phase_sk-$FP.so")
