"""Ensure `quant/` is on sys.path so `import breakout` and `import fapi` work."""
from __future__ import annotations

import sys
from pathlib import Path

QUANT = Path(__file__).resolve().parents[1]
if str(QUANT) not in sys.path:
    sys.path.insert(0, str(QUANT))
