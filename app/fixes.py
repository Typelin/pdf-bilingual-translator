"""Switches for the optional layout and translation fixes.

Every fix is on by default. PDF_FIXES_OFF holds a comma-separated list of fix
names to turn off, for A/B comparison runs. The variable is inherited by the
engine subprocess, so engine-side patches honour it too.

Names:
  unshare      per-page font copies of the engine input (font_unshare.py)
  textorder    glyphs put in reading order in the engine input (text_order.py)
  overbars     overbar strokes kept with their variables (overbars.py)
  scriptjoin   sub/superscripts kept with their base (script_join.py)
  accents      spacing accent glyphs kept with their base (accents.py)
  linemerge    overlapping layout boxes on one line merged (layout_fix.py)
  numsplit     one box per numbered item (layout_fix.py)
  coverglyphs  layout boxes grown to hold protruding glyphs (layout_fix.py)
  columns      text boxes split at a column gutter (layout_fix.py)
  code         fixed-pitch code lines kept as printed (layout_fix.py)
  footnotes    consecutive numbered footnotes split at source baselines (layout_fix.py)
  refs         hanging-indent reference lists split per entry (layout_fix.py)
  refkeep      bibliography entries kept as printed (layout_fix.py)
  marginkeep   repeating margin headers/footers kept as printed (layout_fix.py)
  tablevalues  numbers, codes and leaders of tables kept in place (layout_fix.py)
  placeholder  resend items whose formula placeholders changed (batching.py)
  tighten      drop model-inserted spaces between Chinese words (batching.py)
  textcolor    restore source text colours in the output (text_color.py)
  reflow       close holes left by split lines in the output (reflow.py)
  textlayer    keep translated text above per-line white bands (text_layer.py)
"""

from __future__ import annotations

import os

ENV = "PDF_FIXES_OFF"


def on(name: str) -> bool:
    off = {part.strip() for part in os.environ.get(ENV, "").split(",")}
    return name not in off
