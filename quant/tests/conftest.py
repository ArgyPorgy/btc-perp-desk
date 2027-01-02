"""Ensure `quant/` is on sys.path so `import breakout` and `import fapi` work."""
from __future__ import annotations

import sys
from pathlib import Path

QUANT = Path(__file__).resolve().parents[1]
ROOT = QUANT.parent
for p in (str(QUANT), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)
