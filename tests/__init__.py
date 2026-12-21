# Tests run from the repo root: python3 -I -m unittest discover -s tests -t .
# "import klippy_stub" and "from tests import klippy_stub" give the same module
# (one set of error classes).
import sys

from . import klippy_stub

sys.modules.setdefault("klippy_stub", klippy_stub)
