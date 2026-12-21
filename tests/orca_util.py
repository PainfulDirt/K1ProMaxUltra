"""Shared helpers of the OrcaSlicer preset tests (tests/test_orca_*.py).

The generator is loaded by path, without writing bytecode next to it."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORCA = os.path.join(ROOT, "orcaslicer")
MP_SRC = os.path.join(ORCA, "make_profiles.py")
README = os.path.join(ORCA, "README.md")
KINDS = ("machine", "process", "filament")


def load_mp():
    """A fresh import of orcaslicer/make_profiles.py as module make_profiles.
    sys.argv holds only the script name meanwhile, so a generator that still
    acted at import time would fail instead of writing somewhere."""
    spec = importlib.util.spec_from_file_location("make_profiles", MP_SRC)
    mod = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode, sys.argv
    sys.dont_write_bytecode, sys.argv = True, [MP_SRC]
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode, sys.argv = old
    return mod


mp = load_mp()


def committed():
    """{"machine/<name>.json": bytes} of the committed preset JSON."""
    out = {}
    for kind in KINDS:
        d = os.path.join(ORCA, kind)
        for f in sorted(os.listdir(d)):
            if f.endswith(".json"):
                with open(os.path.join(d, f), "rb") as fh:
                    out[kind + "/" + f] = fh.read()
    return out


def of_kind(profiles, kind):
    """[(relpath, dict)] of one kind, sorted by path."""
    return sorted((r, d) for r, d in profiles.items()
                  if r.startswith(kind + "/"))


def machines(profiles):
    return of_kind(profiles, "machine")


def filaments(profiles):
    return of_kind(profiles, "filament")


def preset(profiles, name):
    """The dict of the preset called name, whatever its kind."""
    for kind in KINDS:
        rel = "%s/%s.json" % (kind, name)
        if rel in profiles:
            return profiles[rel]
    raise KeyError(name)
