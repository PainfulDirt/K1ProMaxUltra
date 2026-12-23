#!/bin/bash
# shellcheck disable=SC2086
# Run make inside pellcorp/grumpydev (Pellcorp's own toolchain image:
# bootlin mips32el musl 2024.02-1, gcc 12.3) for a GrumpyScreen tree.
#   tools/dmake.sh <srcdir> mips|sdl [make args...]
set -e
SRC=$(cd "$1" && pwd -P); TARGET=$2; shift 2
cd "$SRC"
REV=$(git rev-parse HEAD); BR=$(git rev-parse --abbrev-ref HEAD)
case $TARGET in
  mips) ARGS="BUILD_DIR=build/mips CROSS_COMPILE=mipsel-buildroot-linux-musl-" ;;
  sdl)  ARGS="BUILD_DIR=build/sdl GUPPY_SDL=true" ;;
  *) echo "target mips|sdl"; exit 1 ;;
esac
# the two objects that carry the commit id (GUPPYSCREEN_VERSION): make does
# not rebuild them when only the commit changed
rm -f "build/$TARGET/obj/src/guppyscreen.o" "build/$TARGET/obj/src/sysinfo_panel.o"
NAME=grumpydev-$(basename "$SRC")-$TARGET-$$
exec docker run --name=$NAME --rm --entrypoint /bin/bash -v "$SRC:$SRC" pellcorp/grumpydev \
  -c "cd $SRC && $ARGS GUPPYSCREEN_VERSION=$REV GUPPYSCREEN_BRANCH=$BR make -j8 $*"
