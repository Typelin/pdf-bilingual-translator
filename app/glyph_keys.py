"""Match a glyph position from a content stream to one read by the text extractor.

Positions are kept as (x, y) keys rounded to 0.1 pt. The stream says 350.95,
the extractor 350.95001: one rounds to 350.9, the other to 351.0. Adding an
offset before rounding (350.95 + 0.1 -> 351.1) can step over the very key that
is wanted, so the neighbouring keys are enumerated instead.
"""
from __future__ import annotations

import math

REACH = 0.25


def _tenths(v: float) -> list[float]:
    base = math.floor(v * 10)
    near = [k / 10 for k in range(base - 2, base + 4) if abs(k / 10 - v) <= REACH + 1e-6]
    return sorted(near, key=lambda k: abs(k - v))


def near(x: float, y: float) -> list[tuple[float, float]]:
    """Every 0.1 pt key within reach of (x, y), nearest first."""
    ys = _tenths(y)
    return sorted(((a, b) for a in _tenths(x) for b in ys),
                  key=lambda k: max(abs(k[0] - x), abs(k[1] - y)))


def among(x: float, y: float, keys) -> bool:
    return any(k in keys for k in near(x, y))
