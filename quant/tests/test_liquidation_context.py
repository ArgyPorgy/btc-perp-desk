"""Tests for the read-only liquidation snapshotter / context module."""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest

from breakout import liquidation_context as lc

NOW = 1_797_603_000_000.0
HOUR = 3_600_000.0


def bucket(mid: float, long: float = 0.0, short: float = 0.0, width: float = 200.0) -> dict:
    return {"lo": mid - width / 2, "mid": mid, "long": long, "short": short,
            "long_n": 1 if long else 0, "short_n": 1 if short else 0}


# BTC-like ladder around mark 44,000
LADDER = [
    bucket(43000, long=2_000_000),
    bucket(43400, long=24_000_000),
    bucket(43600, long=2_500_000),
    bucket(43900, long=500_000),
    bucket(44100, short=300_000),
    bucket(44400, short=9_000_000),
    bucket(45000, short=6_000_000),
    bucket(46000, short=7_000_000),
    bucket(49000, short=50_000_000),  # outside 10%
    bucket(39000, long=50_000_000),   # outside 10%
]
MARK = 44000.0


# ---------------------------------------------------------------- bands ----
def test_bands_cumulative_and_sided():
    b = lc.band_notionals(LADDER, MARK)
    # 1% of 44,000 = 440: longs at 43,900 & 43,600; shorts at 44,100 & 44,400
    assert b["long_below"] == {"1": 3_000_000, "2": 27_000_000, "5": 29_000_000, "10": 29_000_000}
    assert b["short_above"] == {"1": 9_300_000, "2": 9_300_000, "5": 22_300_000, "10": 22_300_000}


def test_bands_ignore_wrong_side_notional():
    # long notional above mark / short notional below mark must not be counted
    lad = [bucket(43600, short=5_000_000), bucket(44400, long=5_000_000)]
    b = lc.band_notionals(lad, MARK)
    assert sum(b["long_below"].values()) == 0
    assert sum(b["short_above"].values()) == 0


def test_asymmetry():
    b = lc.band_notionals(LADDER, MARK)
    assert lc.asymmetry(b, 2.0) == pytest.approx(9_300_000 / 27_000_000, abs=1e-4)
    assert lc.asymmetry(b, 1.0) == pytest.approx(3.1)
    assert lc.asymmetry(b, 5.0) == pytest.approx(22_300_000 / 29_000_000, abs=1e-4)
    empty = lc.band_notionals([bucket(44500, short=1_000)], MARK)
    assert lc.asymmetry(empty, 2.0) is None


# ------------------------------------------------------------- clusters ----
def test_nearest_significant_cluster_skips_small_buckets():
    c = lc.nearest_cluster(LADDER, MARK, "long")
    assert c["price"] == 43400 and c["notional"] == 24_000_000
    assert c["dist_pct"] == pytest.approx(-1.364, abs=1e-3)
    s = lc.nearest_cluster(LADDER, MARK, "short")
    assert s["price"] == 44400 and s["notional"] == 9_000_000
    assert s["dist_pct"] == pytest.approx(0.909, abs=1e-3)


def test_largest_cluster_and_none_within_window():
    assert lc.largest_cluster(LADDER, MARK, "long")["price"] == 43400
    assert lc.largest_cluster(LADDER, MARK, "short")["price"] == 44400
    far = [bucket(49000, short=1e6), bucket(39000, long=1e6)]
    assert lc.nearest_cluster(far, MARK, "long") is None
    assert lc.nearest_cluster(far, MARK, "short") is None
    assert lc.largest_cluster(far, MARK, "short") is None


def test_notional_near():
    assert lc.notional_near(LADDER, 43400, "long") == 24_000_000
    assert lc.notional_near(LADDER, 43400, "short") == 0


# -------------------------------------------------------------- cleared ----
def prev_sym(long_price=43400, long_n=24_000_000, short_price=44400, short_n=9_000_000):
    return {"context": {"nearest_clusters": {
        "long_below": {"price": long_price, "notional": long_n},
        "short_above": {"price": short_price, "notional": short_n}}}}


def test_cleared_no_previous_snapshot():
    r = lc.detect_cleared(None, LADDER, MARK, [], None, NOW)
    assert r["cleared"] is False and r["status"] == "no_previous_snapshot"


def test_cleared_long_cluster_swept_by_price_and_realized_liqs():
    prev_ms = NOW - 2 * HOUR
    cur = [bucket(43400, long=3_000_000), bucket(44400, short=9_000_000)]
    realized = [{"ts_ms": NOW - HOUR, "price": 43390, "notional": 800_000, "side": "long"}]
    r = lc.detect_cleared(prev_sym(), cur, 43350.0, realized, prev_ms, NOW)
    assert r["cleared"] is True
    assert r["long_below"]["cleared"] is True
    assert r["long_below"]["price_reached"] is True
    assert r["long_below"]["drop_frac"] == pytest.approx(0.875)
    assert r["short_above"]["cleared"] is False


def test_cleared_requires_price_touch():
    prev_ms = NOW - 2 * HOUR
    # notional collapsed but price never reached the cluster -> not cleared, reported
    cur = [bucket(43400, long=1_000_000), bucket(44400, short=9_000_000)]
    r = lc.detect_cleared(prev_sym(), cur, 43900.0, [], prev_ms, NOW)
    assert r["cleared"] is False
    assert r["long_below"]["notional_collapsed_untouched"] is True


def test_cleared_touch_without_liq_or_drop_is_not_cleared():
    prev_ms = NOW - 2 * HOUR
    cur = [bucket(43400, long=23_000_000)]
    r = lc.detect_cleared(prev_sym(), cur, 43300.0, [], prev_ms, NOW)
    assert r["long_below"]["price_reached"] is True
    assert r["cleared"] is False


def test_cleared_short_cluster_above_and_old_prints_ignored():
    prev_ms = NOW - 2 * HOUR
    cur = [bucket(43400, long=24_000_000), bucket(44400, short=1_000_000)]
    realized = [
        {"ts_ms": NOW - 3 * HOUR, "price": 44410, "notional": 1e6, "side": "short"},  # before prev
        {"ts_ms": NOW - HOUR, "price": 44450, "notional": 5e5, "side": "short"},
    ]
    r = lc.detect_cleared(prev_sym(), cur, 44300.0, realized, prev_ms, NOW)
    assert r["short_above"]["price_reached"] is True  # print beyond 44400
    assert r["short_above"]["realized_liq_notional_near"] == 5e5
    assert r["short_above"]["cleared"] is True
    assert r["cleared"] is True


def test_cleared_previous_without_cluster():
    r = lc.detect_cleared({"context": {"nearest_clusters": {"long_below": None,
                                                            "short_above": None}}},
                          LADDER, MARK, [], NOW - HOUR, NOW)
    assert r["cleared"] is False
    assert r["long_below"]["status"] == "no_previous_cluster"


def test_summarize_realized_window():
    ev = [
        {"ts_ms": NOW - 3 * HOUR, "price": 1, "notional": 10, "side": "long"},
        {"ts_ms": NOW - HOUR, "price": 100, "notional": 10, "side": "long"},
        {"ts_ms": NOW - HOUR / 2, "price": 90, "notional": 5, "side": "long"},
        {"ts_ms": NOW - HOUR / 3, "price": 110, "notional": 7, "side": "short"},
    ]
    s = lc.summarize_realized(ev, NOW - 2 * HOUR, NOW)
    assert s["count"] == 3 and s["long_count"] == 2 and s["short_count"] == 1
    assert s["long_notional"] == 15 and s["short_notional"] == 7
    assert s["long_price_min"] == 90 and s["long_price_max"] == 100


# ------------------------------------------------------- mocked payloads ---
def gte_levels_payload(market="BTC-USD-PERP", mark=44000.0, width=200.0):
    return {
        "marketId": market, "snapshotId": "liq_x", "coin": "BTC", "venue": "hyperliquid",
        "markPrice": str(mark), "bucket": str(width),
        "buckets": [
            {"price": str(b["lo"]), "longNotional": str(b["long"]),
             "shortNotional": str(b["short"]), "longCount": b["long_n"],
             "shortCount": b["short_n"]} for b in LADDER
        ],
        "coverage": {"source": "market_holders", "accounts": 1281,
                     "openInterestCoveredPct": "44.9",
                     "holdersAsOf": NOW - 13 * 60_000, "asOf": NOW - 60_000},
    }


def gte_map_payload():
    bands = [{"withinPct": p, "notionalUsd": "0", "positions": 0}
             for p in ("0.5", "1", "2", "5", "10")]
    return {"marketId": "BTC-USD-PERP", "markPrice": "44000", "observedAtUnixMs": str(int(NOW)),
            "clusterRule": {"withinPct": "10", "minNotionalUsd": "1000000"},
            "long": {"bands": bands, "topClusters": [], "nearestCluster": None},
            "short": {"bands": bands, "topClusters": [], "nearestCluster": None},
            "coverage": {"source": "top_tracked_accounts", "accounts": 200}}


class FakeNet:
    """Routes URLs to mocked payloads; can fail selected sources."""

    def __init__(self, fail: set[str] | None = None, fail_exc: Exception | None = None):
        self.fail = fail or set()
        self.fail_exc = fail_exc or TimeoutError("timed out")
        self.calls: list[str] = []

    def __call__(self, method, url, body, timeout):
        self.calls.append(url)
        assert timeout > 0
        def boom(tag):
            if tag in self.fail or "all" in self.fail:
                raise self.fail_exc
        if "gte.xyz" in url:
            boom("gte")
            if url.endswith("/liquidation-levels"):
                return gte_levels_payload()
            if url.endswith("/liquidation-map"):
                return gte_map_payload()
            if "/markets/liquidations" in url:
                return {"liquidations": [
                    {"marketId": None, "timestamp": NOW - HOUR, "price": "43390",
                     "size": "2", "side": "long"}], "nextCursor": None}
        if "hyperliquid" in url:
            boom("hl")
            req = json.loads(body)
            if req.get("dex") == "xyz":
                return [{"universe": [{"name": "xyz:GOLD"}]},
                        [{"markPx": "3640", "openInterest": "1000", "funding": "0.000006"}]]
            return [{"universe": [{"name": "BTC"}, {"name": "ETH"}, {"name": "SOL"},
                                  {"name": "HYPE"}, {"name": "ZEC"}]},
                    [{"markPx": "44010", "openInterest": "47000", "funding": "0.0000125"}] * 5]
        if "binance" in url:
            boom("binance")
            if "openInterestHist" in url:
                return [{"sumOpenInterestValue": "100", "timestamp": NOW - 24 * HOUR},
                        {"sumOpenInterestValue": "110", "timestamp": NOW}]
            if "takerlongshortRatio" in url:
                return [{"buySellRatio": "1.1", "buyVol": "10", "sellVol": "8", "timestamp": NOW}]
            if "LongShort" in url:
                return [{"longShortRatio": "2.5", "timestamp": NOW}]
            if "premiumIndex" in url:
                return {"markPrice": "44020", "lastFundingRate": "0.00007"}
            return {"openInterest": "100000", "time": NOW}
        if "okx" in url:
            boom("okx")
            if "open-interest" in url:
                return {"code": "0", "data": [{"oiCcy": "32000", "oiUsd": "1400000000"}]}
            if "instruments" in url:
                return {"code": "0", "data": [{"ctVal": "0.01"}]}
            if "long-short" in url:
                return {"code": "0", "data": [[str(int(NOW)), "2.4"]]}
            if "liquidation-orders" in url:
                return {"code": "0", "data": [{"instId": None, "details": [
                    {"bkPx": "43380", "sz": "10", "ts": str(int(NOW - HOUR)),
                     "posSide": "long", "side": "sell"}]}]}
            return {"code": "0", "data": [{"markPx": "44025"}]}
        raise AssertionError(url)


def client(net):
    return lc.HttpClient(timeout=5, retries=0, transport=net, backoff=0)


def test_fetchers_normalize_payloads():
    c = client(FakeNet())
    lv = lc.fetch_gte_levels(c, lc.SYMBOLS["BTC"])
    assert lv["mark"] == 44000 and lv["bucket"] == 200
    assert lv["buckets"][1]["mid"] == pytest.approx(lv["buckets"][1]["lo"] + 100)
    assert lv["coverage"]["oi_covered_pct"] == 44.9
    rz = lc.fetch_gte_realized(c, lc.SYMBOLS["BTC"])
    assert rz[0]["notional"] == pytest.approx(86780) and rz[0]["side"] == "long"
    hl = lc.fetch_hl_ctxs(c, "")
    assert hl["BTC"]["open_interest_usd"] == pytest.approx(47000 * 44010)
    bn = lc.fetch_binance(c, lc.SYMBOLS["BTC"])
    assert bn["open_interest_usd"] == pytest.approx(100000 * 44020)
    assert bn["global_ls_account_ratio"] == 2.5 and bn["oi_change_hist_pct"] == 10.0
    ok = lc.fetch_okx(c, lc.SYMBOLS["GOLD"])
    assert ok["open_interest_usd"] == 1.4e9
    assert ok["liquidations"][0]["notional"] == pytest.approx(10 * 0.01 * 43380)


def test_snapshot_happy_path_writes_one_jsonl_line(tmp_path: Path):
    out = tmp_path / "liq.jsonl"
    rec = lc.take_snapshot(lc.DEFAULT_SYMBOLS, out, client(FakeNet()), now_ms=NOW)
    lines = out.read_text().splitlines()
    assert len(lines) == 1
    loaded = json.loads(lines[0])
    assert loaded["ts_utc"].endswith("+00:00") and loaded["ts_ist"].endswith("+05:30")
    assert loaded["source_errors"] == {} and loaded["sources_ok"] == 32
    assert set(rec["symbols"]) == set(lc.DEFAULT_SYMBOLS)
    ctx = rec["symbols"]["BTC"]["context"]
    assert ctx["mark"] == 44000 and ctx["gte_snapshot_age_min"] == 13.0
    assert set(ctx["bands"]["long_below"]) == {"1", "2", "5", "10"}
    assert ctx["nearest_clusters"]["long_below"]["price"] == 43400
    assert ctx["cleared"]["status"] == "no_previous_snapshot"
    assert rec["symbols"]["GOLD"]["hyperliquid"]["mark"] == 3640
    assert "confluence" not in json.dumps(rec).lower()
    assert "READ" not in lc.format_summary(rec)  # summary renders
    assert "BTC" in lc.format_summary(rec)


def test_second_snapshot_compares_against_previous(tmp_path: Path):
    out = tmp_path / "liq.jsonl"
    lc.take_snapshot(["BTC"], out, client(FakeNet()), now_ms=NOW - 2 * HOUR)
    rec = lc.take_snapshot(["BTC"], out, client(FakeNet()), now_ms=NOW)
    assert len(out.read_text().splitlines()) == 2
    cl = rec["symbols"]["BTC"]["context"]["cleared"]
    assert cl["status"] == "ok"
    # mocked realized long print at 43,390 is at/through the previous 43,400 cluster
    assert cl["long_below"]["price_reached"] is True and cl["cleared"] is True
    assert cl["short_above"]["cleared"] is False
    assert rec["prev_ts_utc"] is not None


def test_previous_snapshot_skips_corrupt_lines(tmp_path: Path):
    out = tmp_path / "liq.jsonl"
    out.write_text('{"symbols": {"BTC": {}}}\nnot json\n\n')
    assert lc.load_previous_snapshot(out) == {"symbols": {"BTC": {}}}
    assert lc.load_previous_snapshot(tmp_path / "missing.jsonl") is None


@pytest.mark.parametrize("exc", [TimeoutError("timed out"),
                                 urllib.error.HTTPError("u", 401, "auth", {}, None),
                                 urllib.error.HTTPError("u", 429, "rate", {}, None),
                                 ValueError("bad json")])
def test_gte_down_still_returns_other_sources(tmp_path: Path, exc):
    out = tmp_path / "liq.jsonl"
    rec = lc.take_snapshot(lc.DEFAULT_SYMBOLS, out, client(FakeNet({"gte"}, exc)), now_ms=NOW)
    errs = rec["source_errors"]
    assert all(any(k.startswith(p) for k in errs) for p in ("gte_levels", "gte_map", "gte_realized"))
    for sym, d in rec["symbols"].items():
        assert d["gte_levels"] is None
        assert d["hyperliquid"] is not None
        assert d["binance"]["open_interest"] == 100000
        assert d["okx"]["open_interest_usd"] == 1.4e9
        assert "bands" not in d["context"]
        # mark falls back to Hyperliquid
        assert d["context"]["mark_source"] == "hyperliquid"
    assert len(out.read_text().splitlines()) == 1


def test_all_sources_down_does_not_raise(tmp_path: Path):
    out = tmp_path / "liq.jsonl"
    rec = lc.take_snapshot(lc.DEFAULT_SYMBOLS, out, client(FakeNet({"all"})), now_ms=NOW)
    assert rec["sources_ok"] == 0 and rec["sources_failed"] == 32
    assert all(d["context"]["mark"] is None for d in rec["symbols"].values())
    assert len(out.read_text().splitlines()) == 1


def test_http_client_retries_then_raises():
    calls = {"n": 0}

    def flaky(method, url, body, timeout):
        calls["n"] += 1
        raise urllib.error.HTTPError(url, 503, "x", {}, None)

    c = lc.HttpClient(retries=1, transport=flaky, backoff=0)
    with pytest.raises(lc.FetchError, match="503"):
        c.get("https://example.invalid")
    assert calls["n"] == 2

    def notfound(method, url, body, timeout):
        calls["n"] += 1
        raise urllib.error.HTTPError(url, 404, "x", {}, None)

    calls["n"] = 0
    with pytest.raises(lc.FetchError, match="404"):
        lc.HttpClient(retries=2, transport=notfound, backoff=0).get("https://example.invalid")
    assert calls["n"] == 1  # 4xx other than 429 is not retried


def test_binance_partial_failure_keeps_other_fields():
    net = FakeNet()

    def partial(method, url, body, timeout):
        if "globalLongShortAccountRatio" in url:
            raise TimeoutError("slow")
        return net(method, url, body, timeout)

    bn = lc.fetch_binance(client(partial), lc.SYMBOLS["ETH"])
    assert bn["open_interest"] == 100000
    assert "global_ls_account_ratio" in bn["errors"]


def test_unexpected_payload_shape_is_source_error(tmp_path: Path):
    def weird(method, url, body, timeout):
        if "gte.xyz" in url:
            return {"unexpected": True}
        return FakeNet()(method, url, body, timeout)

    rec = lc.take_snapshot(["SOL"], tmp_path / "x.jsonl", client(weird), now_ms=NOW)
    assert "gte_levels:SOL" in rec["source_errors"]
    assert rec["symbols"]["SOL"]["hyperliquid"] is not None


def test_cli_unknown_symbol(capsys):
    assert lc.main(["--snapshot", "--symbols", "DOGE", "--no-write"]) == 2


def test_cli_snapshot_with_mocked_network(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "_urllib_transport", FakeNet({"gte"}))
    out = tmp_path / "cli.jsonl"
    rc = lc.main(["--snapshot", "--symbols", "btc,gold", "--out", str(out)])
    assert rc == 0
    txt = capsys.readouterr().out
    assert "BTC" in txt and "GOLD" in txt and "source errors" in txt
    assert len(out.read_text().splitlines()) == 1


def test_module_does_not_reference_trade_gate_or_ledger():
    src = Path(lc.__file__).read_text()
    assert "paper_account" not in src.replace("paper_account.json / paper_trades.jsonl", "")
    assert "import setups" not in src and "confluence_trend" in src  # only in the docstring note
    assert src.count("confluence_trend") == 1
