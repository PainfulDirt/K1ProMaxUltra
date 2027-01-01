#!/bin/sh
# runs inside the container of build.sh: MIPS32r2 o32, hard float FP64,
# nan2008, glibc 2.29 (the flags of Pellcorp's own c_helper.so)
set -e
cd /w
# Debian ships only the legacy-NaN stubs list; the 2008 one is the same list
mkdir -p compat/gnu obj
cp /usr/mipsel-linux-gnu/include/gnu/stubs-o32_hard.h compat/gnu/stubs-o32_hard_2008.h
CC=mipsel-linux-gnu-gcc
F="-march=mips32r2 -mabi=32 -mhard-float -mfp64 -mnan=2008 -Wall -O2 -fPIC"
LINK="-shared -nostdlib -nostartfiles -Wl,--no-undefined"

patch -d src -p1 < sync-stepgen.patch
OBJS=""
for c in pyhelper serialqueue stepcompress steppersync itersolve trapq \
         pollreactor msgblock trdispatch kin_cartesian kin_corexy kin_corexz \
         kin_delta kin_deltesian kin_polar kin_rotary_delta kin_winch \
         kin_extruder kin_shaper kin_idex k1_libgcc_compat; do
    # shellcheck disable=SC2086
    $CC $F -I src -I compat -c "src/$c.c" -o "obj/$c.o"
    OBJS="$OBJS obj/$c.o"
done
# shellcheck disable=SC2086
$CC $F $LINK -Wl,-soname,c_helper.so -o out/c_helper.so $OBJS \
    lib/libm.so.6 lib/libpthread.so.0 lib/libc.so.6

# shellcheck disable=SC2086
$CC $F -I src -I compat -DPS_SK_HAS_SC -c src/phase_sk.c -o obj/phase_sk.o
# shellcheck disable=SC2086
$CC $F $LINK -Wl,-soname,phase_sk.so -o out/phase_sk.so obj/phase_sk.o \
    lib/libm.so.6 lib/libc.so.6
file out/c_helper.so out/phase_sk.so
