#!/usr/bin/env python3
"""Summary of the layout lint files a walk wrote (GS_LINT_DIR):
lint_summary.py LINT_DIR [LINT_DIR...]

Per kind: how many findings, and every finding except SCROLL_CUT (the last
row of a scrolling list half in view, normal for a list) with its frame.
Kinds (sim_driver.cpp lint()):
  MISSING_GLYPH  a character the label's font (and fallbacks) does not have
  CLIPPED        LONG_CLIP label whose text is wider/taller than the label
  CLIPPED_V      wrapped text taller than a fixed-height label
  WORD_BROKEN    a word wider than the line: LVGL splits it between letters
  TRUNCATED      LONG_DOT label shown with "..." (meant, but listed)
  CUT_BY_PARENT  text cut by a parent that does not scroll, or the screen
  COVERED        text partly under an opaque box drawn after it
  OVERLAP        two labels' glyph boxes intersect
  TABLE_WIDE     a table's columns are wider than the table
  SCROLL_CUT     text sliced by the edge of a list that scrolls"""
import collections
import os
import sys

counts = collections.Counter()
rows = []
labels = frames = 0
for d in sys.argv[1:]:
    for f in sorted(os.listdir(d)):
        if not f.endswith(".txt"):
            continue
        frames += 1
        for line in open(os.path.join(d, f)):
            line = line.rstrip("\n")
            if line.startswith("CHECKED"):
                labels += int(line.split()[1])
                continue
            if line.startswith(("OCC ", "LABEL ")):
                continue
            kind = line.split(" |", 1)[0]
            counts[kind] += 1
            if kind != "SCROLL_CUT":
                rows.append("%-34s %s" % (f[:-4], line))
print("%d frames, %d label instances measured" % (frames, labels))
for k, n in sorted(counts.items()):
    print("  %-14s %d" % (k, n))
for r in rows:
    print(r)
