"""Pytest path setup for quant/breakout_turbo imports."""

import sys
from pathlib import Path

QUANT = Path(__file__).resolve().parents[1]
ROOT = QUANT.parent
for p in (str(QUANT), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)
