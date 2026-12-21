#!/bin/sh
# Repo checks, run from anywhere: sh ci/check.sh
#   1. python3 -I -m py_compile on custom/*.py, helper/*.py, pi/**/*.py and
#      orcaslicer/make_profiles.py
#   2. sh -n, and shellcheck -s sh when installed, on every *.sh and on
#      custom/S54k1max. Findings listed in ci/shellcheck-baseline.txt are
#      known and ignored (compared without line numbers, counted per file)
#   3. ci/py37_check.py on custom/*.py (the printer runs Python 3.7)
#   4. ci/cfg_lint.py on the repo's .cfg files
#   5. busybox sh -n, when busybox is installed, on the same shell scripts
#   6. custom/prepush-scan.sh --tree: secret scan of every file at HEAD
#   7. the unittest suite: python3 -I -m unittest discover -s tests -t .
# Exit status 1 if any check failed.

cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)
BASELINE="$ROOT/ci/shellcheck-baseline.txt"
FAILED=0
TMP=$(mktemp -d) || exit 2
trap 'rm -rf "$TMP"' EXIT
trap 'exit 130' INT TERM

# no __pycache__ in the repo (py_compile writes one even with -B)
PY="python3 -I -B -X pycache_prefix=$TMP/pycache"

fail() {
    echo "FAIL $*"
    FAILED=1
}

# --- 1. Python syntax ------------------------------------------------------
{
    for f in custom/*.py helper/*.py orcaslicer/make_profiles.py; do
        [ -f "$f" ] && echo "$f"
    done
    [ -d pi ] && find pi -name '*.py' -type f | sort
} > "$TMP/py"
n=0
while IFS= read -r f; do
    n=$((n + 1))
    $PY -m py_compile "$f" || fail "py_compile $f"
done < "$TMP/py"
echo "py_compile: $n files"

# --- 2. shell scripts ------------------------------------------------------
{
    find . \( -path ./.git -o -path ./.worktrees -o -path ./.superpowers \) -prune -o -name '*.sh' -type f -print | sort
    [ -f custom/S54k1max ] && echo ./custom/S54k1max
} | sed 's|^\./||' > "$TMP/sh"
n=0
while IFS= read -r f; do
    n=$((n + 1))
    sh -n "$f" || fail "sh -n $f"
done < "$TMP/sh"
echo "sh -n: $n files"

if command -v shellcheck >/dev/null 2>&1; then
    : > "$TMP/sc"
    while IFS= read -r f; do
        # file:line:col: severity: message [SCxxxx] -> file: severity: ...
        # -x: follow "# shellcheck source=custom/k1max-lib.sh" (paths from the repo root)
        shellcheck -x -s sh -f gcc "$f" 2>&1 |
            sed 's/^\([^:]*\):[0-9][0-9]*:[0-9][0-9]*: /\1: /' >> "$TMP/sc"
    done < "$TMP/sh"
    if [ -f "$BASELINE" ]; then
        cp "$BASELINE" "$TMP/baseline"
    else
        : > "$TMP/baseline"
    fi
    # a finding is new when it occurs more often than in the baseline
    awk 'FILENAME == ARGV[1] { if ($0 != "" && $0 !~ /^#/) known[$0]++; next }
         { if (known[$0] > 0) known[$0]--; else print }' \
        "$TMP/baseline" "$TMP/sc" > "$TMP/sc_new"
    total=$(wc -l < "$TMP/sc" | tr -d ' ')
    if [ -s "$TMP/sc_new" ]; then
        cat "$TMP/sc_new"
        fail "shellcheck: $(wc -l < "$TMP/sc_new" | tr -d ' ') new finding(s) not in ci/shellcheck-baseline.txt"
    fi
    echo "shellcheck: $total finding(s), all in the baseline unless listed above"
else
    echo "SKIP shellcheck: not installed"
fi

# --- 3. Python 3.7 grammar and stdlib (printer side) ------------------------
set --
for f in custom/*.py; do
    [ -f "$f" ] && set -- "$@" "$f"
done
if [ "$#" -gt 0 ]; then
    $PY ci/py37_check.py "$@" || fail "py37_check"
fi
echo "py37_check: $# files"

# --- 4. config lint ----------------------------------------------------------
$PY ci/cfg_lint.py . || fail "cfg_lint"

# --- 5. busybox sh (the printer's shell) -------------------------------------
if command -v busybox >/dev/null 2>&1; then
    n=0
    while IFS= read -r f; do
        n=$((n + 1))
        busybox sh -n "$f" || fail "busybox sh -n $f"
    done < "$TMP/sh"
    echo "busybox sh -n: $n files"
else
    echo "SKIP busybox sh -n: busybox not installed"
fi

# --- 6. secret scan of HEAD --------------------------------------------------
if git rev-parse --verify -q HEAD >/dev/null 2>&1; then
    sh custom/prepush-scan.sh --tree || fail "prepush-scan --tree"
    echo "prepush-scan --tree: done"
else
    echo "SKIP prepush-scan --tree: not a git checkout with a commit"
fi

# --- 7. unit tests ---------------------------------------------------------
$PY -m unittest discover -s tests -t . || fail "unittest"

if [ "$FAILED" -ne 0 ]; then
    echo "check.sh: FAILED"
    exit 1
fi
echo "check.sh: OK"
