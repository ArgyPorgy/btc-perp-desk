"""paper_desk Breakout Turbo daily reset / fee constants (no network)."""
from __future__ import annotations

from datetime import datetime, timezone

import paper_desk as pd


def test_fee_is_breakout_not_legacy():
    assert pd.FEE == 0.0004
    assert pd.FULL_PORT is False
    assert pd.SCALP_BOOK_ENABLED is False
    assert pd.DAILY_RESET_MINUTE == 30
    assert pd.DAILY_RESET_HOUR == 0


def test_day_reset_ms_0030():
    # Before 00:30 → previous day
    before = int(datetime(2026, 12, 17, 0, 10, tzinfo=timezone.utc).timestamp() * 1000)
    r = pd.day_reset_ms(before)
    dt = datetime.fromtimestamp(r / 1000, tz=timezone.utc)
    assert (dt.day, dt.hour, dt.minute) == (16, 0, 30)
    # After 00:30 → today
    after = int(datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
    r2 = pd.day_reset_ms(after)
    dt2 = datetime.fromtimestamp(r2 / 1000, tz=timezone.utc)
    assert (dt2.day, dt2.hour, dt2.minute) == (17, 0, 30)


def test_static_floor_ignores_profits():
    s = {"start_equity": 10_000.0, "equity": 10_800.0, "closed": [], "positions": [], "orders": []}
    # With no daily snap, day_start reconstructs from ledger ≈ start
    fl = pd.floor(s, now_ms=int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000))
    assert fl == 9_700.0  # static binds over daily when daily_ref ≈ start
