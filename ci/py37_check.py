"""Python 3.7 check of the printer-side plugins (FG9).

    python3 -I ci/py37_check.py PATH...

Each file is parsed with the Python 3.7 grammar (ast feature_version), and a
regex flags calls of stdlib functions that are newer than 3.7. Comments and
string literals are blanked first, so a mention in a comment is no finding.
Prints "file:line: reason" per finding. Exit 0 clean, 1 findings, 2 usage.
"""
import ast
import io
import re
import sys
import tokenize

# newer than 3.7: str.removeprefix/removesuffix (3.9), math.dist/prod/isqrt
# (3.8), functools.cache (3.9), shlex.join (3.8), statistics.fmean (3.8)
NEWER = re.compile(r"\.\s*(removeprefix|removesuffix)\s*\(|"
                   r"\b(math\s*\.\s*(dist|prod|isqrt)|functools\s*\.\s*cache|"
                   r"shlex\s*\.\s*join|statistics\s*\.\s*fmean)\s*\(")


# token types blanked; 3.12+ splits f-strings, their literal text is FSTRING_MIDDLE
BLANK = {tokenize.COMMENT, tokenize.STRING,
         getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}


def blank_comments_strings(src):
    """The source with every comment and string literal replaced by spaces
    (line numbers unchanged). None when the source does not tokenize."""
    lines = io.StringIO(src).readlines()   # split at "\n" only, as tokenize
    out = [list(line) for line in lines]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type not in BLANK:
                continue
            (r0, c0), (r1, c1) = tok.start, tok.end
            for r in range(r0, r1 + 1):
                row = out[r - 1]
                a = c0 if r == r0 else 0
                b = c1 if r == r1 else len(row)
                for i in range(a, b):
                    if row[i] != "\n":
                        row[i] = " "
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    return "".join("".join(row) for row in out)


def check_file(path):
    """List of (line, reason) for one file."""
    found = []
    try:
        with open(path, "rb") as f:
            raw = f.read()
        src = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return [(0, "cannot read: %s" % e)]
    try:
        ast.parse(src, filename=path, feature_version=(3, 7))
    except SyntaxError as e:
        found.append((e.lineno or 0,
                      "not Python 3.7 grammar: %s" % e.msg))
    text = blank_comments_strings(src)
    if text is None:
        text = src
    for n, line in enumerate(text.split("\n"), 1):
        for m in NEWER.finditer(line):
            name = re.sub(r"\s+", "", m.group(0)).lstrip(".").rstrip("(")
            found.append((n, "%s() is newer than Python 3.7" % name))
    return sorted(found)


def main(argv):
    if not argv:
        sys.stderr.write("usage: py37_check.py PATH...\n")
        return 2
    rc = 0
    for path in argv:
        for line, reason in check_file(path):
            print("%s:%d: %s" % (path, line, reason))
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
