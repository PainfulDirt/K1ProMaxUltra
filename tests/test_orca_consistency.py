"""The committed OrcaSlicer presets and zip are exactly what make_profiles.py
generates. Run from the repo root:

    python3 -I -m unittest discover -s tests -t . -p 'test_orca_*.py'
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

from tests.orca_util import ORCA, committed, load_mp, mp


def build():
    """Everything from the committed inputs, as main() builds it: the base
    snapshot and orcaslicer/learned/filament_store_export.json if present."""
    learned, _ = mp.learned_input()
    return mp.build_files(mp.load_base(), learned)


class TestRegeneration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_import_has_no_side_effects(self):
        cwd, argv = os.getcwd(), sys.argv
        os.chdir(self.tmp)
        sys.argv = ["x"]
        try:
            load_mp()
        finally:
            os.chdir(cwd)
            sys.argv = argv
        self.assertEqual(os.listdir(self.tmp), [])

    def test_generated_equals_committed_json(self):
        files = build()
        want = committed()
        self.assertEqual(sorted(files), sorted(want))
        for rel, data in files.items():
            self.assertEqual(data, want[rel], rel)

    def test_counts(self):
        files = build()
        count = {k: sum(1 for r in files if r.startswith(k + "/"))
                 for k in mp.KINDS}
        self.assertEqual(count, {"machine": 5, "process": 62, "filament": 13})

    def test_zip_contents_equal_committed_json(self):
        with zipfile.ZipFile(os.path.join(ORCA, mp.ZIP_NAME)) as z:
            got = {i.filename: z.read(i) for i in z.infolist()}
        self.assertEqual(got, {os.path.basename(r): d
                               for r, d in committed().items()})

    def test_zip_names_unique_and_flat(self):
        with zipfile.ZipFile(os.path.join(ORCA, mp.ZIP_NAME)) as z:
            names = z.namelist()
        self.assertFalse([n for n in names if "/" in n or "\\" in n])
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(names, sorted(names))

    def test_deterministic(self):
        self.assertEqual(build(), build())
        files = build()
        a, b = os.path.join(self.tmp, "a.zip"), os.path.join(self.tmp, "b.zip")
        mp.write_zip(a, files)
        mp.write_zip(b, files)
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())
        with zipfile.ZipFile(a) as z:
            for i in z.infolist():
                self.assertEqual(i.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(i.compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(i.external_attr, 0o644 << 16)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["a.zip", "b.zip"])

    def test_write_zip_refuses_duplicate_names(self):
        with self.assertRaises(ValueError):
            mp.write_zip(os.path.join(self.tmp, "d.zip"),
                         {"machine/A.json": b"{}", "process/A.json": b"{}"})
        self.assertEqual(os.listdir(self.tmp), [])

    def test_main_writes_tree_and_removes_stale(self):
        os.makedirs(os.path.join(self.tmp, "machine"))
        for f in ("Old.json", "keep.txt"):
            with open(os.path.join(self.tmp, "machine", f), "w") as fh:
                fh.write("{}")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(mp.main([self.tmp]), 0)
        self.assertIn("written to " + self.tmp, out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "machine", "Old.json")))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "machine", "keep.txt")))
        files = build()
        tree = {}
        for kind in mp.KINDS:
            for f in os.listdir(os.path.join(self.tmp, kind)):
                if f.endswith(".json"):
                    with open(os.path.join(self.tmp, kind, f), "rb") as fh:
                        tree[kind + "/" + f] = fh.read()
        self.assertEqual(tree, files)
        with zipfile.ZipFile(os.path.join(self.tmp, mp.ZIP_NAME)) as z:
            self.assertEqual(sorted(z.namelist()),
                             sorted(os.path.basename(r) for r in files))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, mp.ZIP_NAME + ".tmp")))

    def test_base_snapshot_has_no_override_keys(self):
        base = mp.load_base()
        self.assertEqual(sorted(base), ["Creality K1 Max (0.4 nozzle)",
                                        "Creality K1 Max (0.6 nozzle)",
                                        "Creality K1 Max (0.8 nozzle)"])
        for parent, settings in base.items():
            self.assertFalse(set(settings) & set(mp.MACHINE_OVERRIDE_KEYS), parent)

    def test_machines_set_every_override_key(self):
        for rel, d in mp.build_profiles(mp.load_base()).items():
            if rel.startswith("machine/"):
                for k in mp.MACHINE_OVERRIDE_KEYS:
                    self.assertIn(k, d, rel)


if __name__ == "__main__":
    unittest.main()
