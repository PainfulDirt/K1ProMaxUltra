#!/bin/sh
# shellcheck disable=SC2012,SC2015,SC2016,SC2034
# Tests for dist/install-boot.sh and dist/rollback-boot.sh against a fake
# tree, under BusyBox ash like the K1's /bin/sh:
#   docker run --rm -v "$PWD":/w -w /w alpine:3 sh tests/test_boot.sh
# (or plain `sh tests/test_boot.sh`). Nothing here touches a real printer:
# /etc/boot-display and /usr/data/boot-display are folders under a temp dir,
# pidof is a fake. The "old" frames are the printer's original ones
# (printer-ro/boot-display/part0), the package's are boot/part0.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { if eval "$1"; then ok "$2"; else bad "$2"; fi; }
md5() { md5sum < "$1" | cut -d' ' -f1; }

OLD_FRAMES="$ROOT/printer-ro/boot-display/part0"
NEW_FRAMES="$ROOT/boot/part0"
[ -d "$OLD_FRAMES" ] && [ -d "$NEW_FRAMES" ] || { echo "need $OLD_FRAMES and $NEW_FRAMES (python3 tools/make_boot.py)"; exit 2; }

T=$(mktemp -d)
trap 'rm -rf "$T" "$T.install-out"' EXIT
E="$T/etc/boot-display"
D="$T/usr/data/boot-display"

setup() {
  rm -rf "${T:?}"/* 2>/dev/null
  mkdir -p "$E" "$D/part0" "$T/bin" "$T/pkg/boot/part0"
  cp "$OLD_FRAMES"/* "$D/part0/"
  printf 'width: 480\nheight: 800\nfps: 13\nparts: 1\n{ part0 }\n\n' > "$E/boot-display.conf"
  ln -s "$D/part0" "$E/part0"
  CONF_MD5=$(md5 "$E/boot-display.conf")
  # fake pidof: boot_display "runs" while $T/playing exists
  cat > "$T/bin/pidof" <<EOF
#!/bin/sh
[ "\$1" = boot_display ] && [ -f "$T/playing" ] && echo 4242
exit 0
EOF
  # fake cp for an interrupted copy: copies the first file, then fails
  cat > "$T/bin/cp_cut" <<'EOF'
#!/bin/sh
eval "dest=\${$#}"
cp "$1" "$dest" && exit 1
EOF
  chmod 755 "$T/bin/"*
  # the package as tools/make_dist.sh lays it out
  cp "$ROOT/dist/install-boot.sh" "$ROOT/dist/rollback-boot.sh" "$ROOT/dist/lib.sh" "$T/pkg/"
  cp "$ROOT/dist/install.sh" "$ROOT/dist/rollback.sh" "$T/pkg/"
  printf 'K1 Max screen redesign, test package\n' > "$T/pkg/VERSION"
  printf 'NEW\n' > "$T/pkg/grumpyscreen"
  cp "$NEW_FRAMES"/* "$T/pkg/boot/part0/"
  sums
}
sums() {
  (cd "$T/pkg" && sha256sum grumpyscreen install.sh rollback.sh lib.sh VERSION install-boot.sh rollback-boot.sh boot/part0/*.jpg > SHA256SUMS)
}

export BOOT_DIR="$D" BOOT_ETC="$E" PIDOF="$T/bin/pidof"
run_install() { sh "$T/pkg/install-boot.sh" "$@" > "$T/out" 2>&1; echo $? > "$T/rc"; }
run_rollback() { sh "$T/pkg/rollback-boot.sh" "$@" > "$T/out" 2>&1; echo $? > "$T/rc"; }
rc() { cat "$T/rc"; }
same() {  # folder $1 holds exactly the files of folder $2
  [ "$(ls -A "$1" | wc -l)" = "$(ls -A "$2" | wc -l)" ] || return 1
  for f in "$2"/*; do [ -f "$1/${f##*/}" ] && [ "$(md5 "$1/${f##*/}")" = "$(md5 "$f")" ] || return 1; done
}
is_old() { same "$D/part0" "$OLD_FRAMES"; }
is_new() { same "$D/part0" "$NEW_FRAMES"; }
nobackup() { ! ls -d "$D".bak-* >/dev/null 2>&1; }
etc_untouched() {
  [ "$(md5 "$E/boot-display.conf")" = "$CONF_MD5" ] && [ -L "$E/part0" ] && [ "$(readlink "$E/part0")" = "$D/part0" ] &&
    [ "$(ls -A "$E" | wc -l)" = 2 ]
}
noleft() { [ ! -e "$D/part0.new" ] && [ ! -e "$D/part0.old" ]; }
regular() { for f in "$D/part0"/*; do [ -f "$f" ] && [ ! -L "$f" ] || return 1; done; }

echo "install --check"
setup; run_install --check
check '[ "$(rc)" = 0 ] && grep -q "nothing changed" "$T/out"' "passes"
check 'is_old && nobackup && [ ! -e "$D/k1max-boot.info" ] && etc_untouched && noleft' "changes nothing"
check 'grep -q "package OK: 45 frames" "$T/out"' "counts the package's 45 frames"

echo "install refuses a damaged package"
setup; printf 'x' >> "$T/pkg/boot/part0/pic_017.jpg"; run_install
check '[ "$(rc)" != 0 ] && grep -q "pic_017.jpg does not match SHA256SUMS" "$T/out" && is_old && nobackup' "a changed frame: refused, nothing changed"
setup; rm "$T/pkg/boot/part0/pic_030.jpg"; run_install
check '[ "$(rc)" != 0 ] && grep -q "pic_030.jpg does not match" "$T/out" && is_old && nobackup' "a missing frame: refused"
setup; cp "$NEW_FRAMES/pic_000.jpg" "$T/pkg/boot/part0/pic_045.jpg"; run_install
check '[ "$(rc)" != 0 ] && grep -q "lists 45 frames, boot/part0 has 46" "$T/out" && is_old && nobackup' "an unlisted extra frame: refused"
setup; printf '# changed\n' >> "$T/pkg/rollback-boot.sh"; run_install
check '[ "$(rc)" != 0 ] && grep -q "rollback-boot.sh does not match" "$T/out" && is_old' "a changed script: refused"
setup; rm "$T/pkg/boot/part0/pic_003.jpg"; ln -s pic_002.jpg "$T/pkg/boot/part0/pic_003.jpg"; sums; run_install
check '[ "$(rc)" != 0 ] && grep -q "pic_003.jpg is not a regular file" "$T/out" && is_old && nobackup' "a symlinked frame (boot_display would skip it): refused"

echo "install refuses an unexpected boot display setup (and never writes /etc)"
setup; rm "$E/part0"; mkdir "$E/part0"; run_install
check '[ "$(rc)" != 0 ] && grep -q "is not a symlink" "$T/out" && is_old && nobackup && [ -d "$E/part0" ] && [ ! -L "$E/part0" ]' "part0 in /etc is a folder: refused"
setup; rm "$E/part0"; run_install
check '[ "$(rc)" != 0 ] && grep -q "is not a symlink" "$T/out" && is_old && nobackup && [ ! -e "$E/part0" ]' "no part0 in /etc: refused"
setup; rm "$E/part0"; ln -s /somewhere/else "$E/part0"; run_install
check '[ "$(rc)" != 0 ] && grep -q "it is: /somewhere/else" "$T/out" && is_old && nobackup' "symlink to another folder: refused"
setup; sed -i 's/^height: 800/height: 480/' "$E/boot-display.conf"; run_install
check '[ "$(rc)" != 0 ] && grep -q "not for 480x800" "$T/out" && is_old && nobackup' "conf for another size: refused"
setup; printf 'width: 480\nheight: 800\nfps: 13\nparts: 2\n{ part0 }\n{ part1 }\n' > "$E/boot-display.conf"; run_install
check '[ "$(rc)" != 0 ] && grep -q "one part" "$T/out" && is_old && nobackup' "conf with two parts: refused"
setup; rm "$E/boot-display.conf"; run_install
check '[ "$(rc)" != 0 ] && grep -q "no .*boot-display.conf" "$T/out" && is_old && nobackup' "no conf: refused"

echo "install refuses while the boot animation plays"
setup; touch "$T/playing"; run_install
check '[ "$(rc)" != 0 ] && grep -q "playing right now" "$T/out" && is_old && nobackup' "refused, nothing changed"

echo "an interrupted copy leaves the frames as they were"
setup; CP="$T/bin/cp_cut" NOW=20261223-090000 run_install
check '[ "$(rc)" != 0 ] && grep -q "copying the frames .* failed" "$T/out"' "exit non-zero, says why"
check 'is_old && noleft && etc_untouched && [ ! -e "$D/k1max-boot.info" ]' "old frames intact, no leftovers, no info"
check 'same "$D.bak-20261223-090000/part0" "$OLD_FRAMES" && grep -q "backup kept" "$T/out"' "the backup made before is kept and complete"

echo "install"
setup; NOW=20261223-100000 run_install
B1="$D.bak-20261223-100000"
check '[ "$(rc)" = 0 ]' "exit 0"
check 'is_new && regular' "the 45 new frames in part0, regular files"
check 'noleft && etc_untouched' "no part0.new/.old left, /etc untouched"
check 'same "$B1/part0" "$OLD_FRAMES" && grep -q "^ORIGIN=previous$" "$B1/README.txt"' "backup of the old frames, marked previous"
check 'grep -q "^BACKUP=$B1$" "$D/k1max-boot.info" && grep -q "45 frames" "$D/k1max-boot.info"' "k1max-boot.info names the backup"
check 'grep -q "undo with: sh .*rollback-boot.sh" "$T/out" && grep -q "next boot" "$T/out"' "says how to undo and when it shows"
cp "$T/out" "$T.install-out"

echo "install again: a second backup, marked as the K1 Max animation"
NOW=20261223-110000 run_install
B2="$D.bak-20261223-110000"
check '[ "$(rc)" = 0 ] && is_new && noleft' "exit 0, new frames still in place"
check 'same "$B2/part0" "$NEW_FRAMES" && grep -q "^ORIGIN=k1max$" "$B2/README.txt" && same "$B1/part0" "$OLD_FRAMES"' "second backup = K1 Max frames, first one unchanged"
NOW=20261223-110000 run_install
check '[ "$(rc)" != 0 ] && grep -q "already exists" "$T/out" && is_new' "the same timestamp again: refused"

echo "rollback"
touch "$T/playing"; run_rollback
check '[ "$(rc)" != 0 ] && grep -q "playing right now" "$T/out" && is_new' "refused while the boot animation plays"
rm -f "$T/playing"; run_rollback
check '[ "$(rc)" = 0 ] && is_old && regular && noleft' "the original frames are back (skips the newer K1 Max backup)"
check 'grep -q "$B1" "$T/out" && [ ! -e "$D/k1max-boot.info" ] && [ -d "$B1" ] && [ -d "$B2" ] && etc_untouched' "used the first backup, info removed, backups kept, /etc untouched"
run_rollback "$B2/"
check '[ "$(rc)" = 0 ] && is_new && noleft && grep -q "earlier K1 Max animation" "$T/out" && [ -f "$D/k1max-boot.info" ]' "explicit backup dir: that one is restored"
run_rollback "$T/nowhere"
check '[ "$(rc)" != 0 ] && is_new' "a missing backup dir: refused, nothing changed"
setup; run_rollback
check '[ "$(rc)" != 0 ] && grep -q "no backup of the previous boot animation" "$T/out" && is_old' "no backup at all: refused"

echo "a run cut off between the two renames is finished first"
setup; NOW=20261223-120000 run_install; mv "$D/part0" "$D/part0.old"
run_install --check
check '[ "$(rc)" != 0 ] && grep -q "part0.old is there" "$T/out" && [ ! -e "$D/part0" ]' "--check explains and changes nothing"
NOW=20261223-120100 run_install
check '[ "$(rc)" = 0 ] && grep -q "put back" "$T/out" && is_new && noleft' "a real run puts part0 back, then installs"

echo
echo "install output:"
sed "s/^/    /" "$T.install-out"
echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
