#!/bin/sh
# Secret scan of what a push would publish (O4). Runs on the PC as a git
# pre-push hook, and on the printer before the overrides are pushed.
#   prepush-scan.sh [REMOTE URL]       pre-push hook: reads "<lref> <lsha> <rref> <rsha>" lines
#   prepush-scan.sh --range R          scan the added lines of the commits in R (e.g. origin/main..HEAD)
#   prepush-scan.sh --tree             scan every tracked file at HEAD
#   prepush-scan.sh --install-hook [REPO]
# Exit 0 clean, 1 findings, 2 git or usage error; the hook fails closed (2
# blocks the push too). A finding prints only "<rule> <path>:<line>", never
# the matched text: this output can end up in logs that Fluidd shows.
# A false positive is accepted with "prepush-scan:allow" on the same line.

usage() {
    echo "usage: prepush-scan.sh [--range R | --tree | --install-hook [REPO]]" >&2
    exit 2
}

TAB=$(printf '\t')
FOUND=0

# rule|flags|ERE, matched against "<path>:<line>:<added text>"; every rule but
# wifi-psk is anchored to the text part, so a path never matches. Flag "a":
# case-insensitive, and a hit counts only when literal_assign keeps it
rules() {
    cat << EOF
private-key||-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY-----
github-token||(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}
gitlab-token||glpat-[A-Za-z0-9_-]{20}
slack-token||xox[abprs]-[A-Za-z0-9-]{10,}
aws-key||AKIA[0-9A-Z]{16}
google-api-key||AIza[0-9A-Za-z_-]{35}
telegram-bot-token||[0-9]{8,10}:[A-Za-z0-9_-]{35}
ntfy-token||tk_[a-z0-9]{29}
jwt||eyJ[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}
assignment|a|(password|passwd|secret|token|api_?key)[ $TAB]*[:=][ $TAB]*['"]?[^ $TAB'"{}]{8,}
wifi-psk|^|^[^:]*:[0-9]+:[ $TAB]*psk=
EOF
}

# basenames that must never be pushed (public keys are fine)
forbidden_name() {
    case "$1" in
        id_rsa*.pub|id_ecdsa*.pub|id_ed25519*.pub) return 1 ;;
        moonraker.secrets|*.secrets|*.pem|*.key|*.p12) return 0 ;;
        id_rsa*|id_ecdsa*|id_ed25519*|wpa_supplicant*) return 0 ;;
        # dropbearkey output (binary, no PEM header): k1max_github_ecdsa ...
        *_ecdsa|*_rsa|*_ed25519|*_dss) return 0 ;;
        .env|.env.*|*.token) return 0 ;;
    esac
    return 1
}

# stdin: unified diff with -U0 -> "<path>:<line>:<text>" for every added line
added_lines() {
    awk '
        /^@@@commit / { hdr = 0; next }
        /^diff --git / { hdr = 1; path = ""; next }
        hdr && /^\+\+\+ / {
            path = substr($0, 5)
            if (path == "/dev/null") path = ""
            else if (substr(path, 1, 2) == "b/") path = substr(path, 3)
            next
        }
        /^@@ / {
            hdr = 0
            # @@ -a,b +c,d @@
            n = $3
            sub(/^\+/, "", n)
            sub(/,.*/, "", n)
            line = n + 0
            next
        }
        hdr { next }
        path != "" && /^\+/ { print path ":" line ":" substr($0, 2); line++ }
    '
}

# stdin: "<path>:<line>:<text>" lines that matched the assignment rule ->
# only those where a key is given a literal: a quoted string, or an unquoted
# value in a non-Python file. Not literals: calls (x_token=env_str(...)),
# attribute access (token = cfg.token), bare identifiers in .py files,
# shell expansions ("$TOKEN_VAR") and placeholders ("tk_placeholder").
literal_assign() {
    awk '
        function literal(v, py,    q, id, c, val) {
            q = substr(v, 1, 1)
            if (q == "\"" || q == "\047") {
                v = substr(v, 2)
            } else {
                q = ""
                if (match(v, /^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*/)) {
                    id = substr(v, 1, RLENGTH)
                    c = substr(v, RLENGTH + 1, 1)
                    if (c == "(") return 0                       # call
                    if (c == "" || c ~ /[] \t,);#]/) {
                        if (index(id, ".")) return 0             # attribute
                        if (py) return 0                         # identifier
                    }
                }
            }
            if (substr(v, 1, 1) == "$") return 0                 # expansion
            match(v, /^[^ \t\047"{}]*/)
            val = substr(v, 1, RLENGTH)
            if (length(val) < 8) return 0
            if (val ~ /placeholder|example|changeme|dummy|redacted/) return 0
            return 1
        }
        {
            if (!match($0, /^[^:]*:[0-9]+:/)) next
            path = substr($0, 1, RLENGTH)
            t = tolower(substr($0, RLENGTH + 1))
            py = (path ~ /\.py:[0-9]+:$/)
            while (match(t, /(password|passwd|secret|token|api_?key)[ \t]*[:=][ \t]*/)) {
                t = substr(t, RSTART + RLENGTH)
                if (literal(t, py)) { print; next }
            }
        }
    '
}

# check the added lines in $TMPD/added and the names in $TMPD/names
check() {
    rules > "$TMPD/rules"
    while IFS='|' read -r rule flags pat; do
        [ -n "$rule" ] || continue
        filter="cat"
        case "$flags" in
            ^) flags= ;;
            a) flags=-i filter=literal_assign pat="^[^:]*:[0-9]+:.*($pat)" ;;
            *) pat="^[^:]*:[0-9]+:.*($pat)" ;;
        esac
        # shellcheck disable=SC2086
        grep -E $flags -e "$pat" "$TMPD/added" 2> /dev/null | $filter |
            grep -v 'prepush-scan:allow' | cut -d: -f1,2 | sort -u > "$TMPD/hits"
        while IFS= read -r hit; do
            echo "prepush-scan: $rule $hit"
            FOUND=1
        done < "$TMPD/hits"
    done < "$TMPD/rules"
    sort -u "$TMPD/names" > "$TMPD/names.u"
    while IFS= read -r p; do
        if forbidden_name "$(basename "$p")"; then
            echo "prepush-scan: forbidden-file $p"
            FOUND=1
        fi
    done < "$TMPD/names.u"
}

# scan_range ARGS...: the commits given as git log arguments (word-split on purpose)
scan_range() {
    git -c core.quotePath=false log -p -U0 --no-color --no-ext-diff \
        --format='@@@commit %h' "$@" > "$TMPD/diff" || return 2
    git -c core.quotePath=false log --format= --name-only --no-renames \
        --diff-filter=ACMRT "$@" > "$TMPD/names" || return 2
    added_lines < "$TMPD/diff" > "$TMPD/added"
    check
    betterleaks_scan "$*"
}

scan_tree() {
    empty=$(git hash-object -t tree /dev/null) || return 2
    git -c core.quotePath=false diff -U0 --no-color --no-ext-diff \
        "$empty" HEAD > "$TMPD/diff" || return 2
    git -c core.quotePath=false diff --name-only "$empty" HEAD \
        > "$TMPD/names" || return 2
    added_lines < "$TMPD/diff" > "$TMPD/added"
    check
}

# betterleaks (PC only), with redacted output
betterleaks_scan() {
    [ -z "${K1MAX_NO_BETTERLEAKS:-}" ] || return 0
    command -v betterleaks > /dev/null 2>&1 || return 0
    if ! betterleaks git --no-banner --redact --log-opts="$1" "$REPO" < /dev/null >&2; then
        echo "prepush-scan: betterleaks reported findings (output above is redacted)"
        FOUND=1
    fi
}

install_hook() {
    repo=${1:-.}
    hooks=$(git -C "$repo" rev-parse --git-path hooks) || exit 2
    case "$hooks" in
        /*) ;;
        *) hooks=$(cd "$repo" && pwd)/$hooks ;;   # relative to REPO (git -C)
    esac
    self=$(readlink -f "$0")
    mkdir -p "$hooks" || exit 2
    if [ -f "$hooks/pre-push" ] && ! grep -q 'prepush-scan.sh' "$hooks/pre-push"; then
        echo "prepush-scan: $hooks/pre-push exists and is not ours, not replaced" >&2
        exit 2
    fi
    # the checkout's own copy first, so the hook survives a removed worktree
    cat > "$hooks/pre-push" << EOF
#!/bin/sh
# installed by custom/prepush-scan.sh --install-hook; fails closed
s="\$(git rev-parse --show-toplevel 2> /dev/null)/custom/prepush-scan.sh"
[ -f "\$s" ] || s="$self"
exec sh "\$s" "\$@"
EOF
    chmod 755 "$hooks/pre-push" || exit 2
    echo "installed $hooks/pre-push"
    exit 0
}

main() {
    case "${1:-}" in
        --install-hook) install_hook "${2:-}" ;;
        --range) [ -n "${2:-}" ] || usage ;;
        --tree) ;;
        -*) usage ;;
    esac
    REPO=$(git rev-parse --show-toplevel 2> /dev/null) || {
        echo "prepush-scan: not in a git repository" >&2
        exit 2
    }
    umask 077
    TMPD=$(mktemp -d) || exit 2
    trap 'rm -rf "$TMPD"' EXIT
    trap 'exit 2' INT TERM HUP
    case "${1:-}" in
        --range)
            set -f
            # shellcheck disable=SC2086
            scan_range $2 || { echo "prepush-scan: git failed" >&2; exit 2; }
            ;;
        --tree)
            scan_tree || { echo "prepush-scan: git failed" >&2; exit 2; }
            ;;
        *)
            # hook: "$1" "$2" are the remote name and URL
            set -f
            while read -r lref lsha rref rsha; do
                [ -n "$lsha" ] || continue
                case "$lsha" in
                    *[!0]*) ;;
                    *) continue ;;   # delete
                esac
                case "$rsha" in
                    *[!0]*) range="$rsha..$lsha" ;;
                    *) range="$lsha --not --remotes" ;;   # new branch
                esac
                # shellcheck disable=SC2086
                scan_range $range || { echo "prepush-scan: git failed for $lref -> $rref" >&2; exit 2; }
            done
            ;;
    esac
    if [ "$FOUND" -ne 0 ]; then
        echo "prepush-scan: push blocked. Remove the secret from the commits (rewrite them), or mark a false positive with prepush-scan:allow" >&2
        exit 1
    fi
    exit 0
}

[ -n "${K1MAX_SOURCE_ONLY:-}" ] || main "$@"
