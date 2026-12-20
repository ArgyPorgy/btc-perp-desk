"""Read-only liquidation context for the Breakout Turbo paper desk (Phase 1).

Snapshots public liquidation / positioning data and derives a per-symbol
liquidation context. This module is strictly informational:

* It never places, stages or cancels orders and never authenticates anywhere.
* It only writes data/liq_snapshots.jsonl (append-only).
* It does NOT read or modify the confluence_trend trade gate, the paper
  ledger (paper_account.json / paper_trades.jsonl) or any risk logic.

Sources (all public, no keys):

* GTE https://ts-prod-aws.gte.xyz/v1
    - /markets/{id}/liquidation-levels  primary: largest Hyperliquid holders
      per market, bucketed by liquidation price.
    - /markets/{id}/liquidation-map     top-200 all-time-PnL cohort.
    - /markets/liquidations?marketId=   recent realized Hyperliquid liquidations.
* Hyperliquid POST /info metaAndAssetCtxs (main dex + xyz HIP-3 dex).
* Binance USD-M futures: open interest, OI history, global + top-trader L/S,
  taker buy/sell ratio, mark/funding.
* OKX: swap open interest, contract value, long/short account ratio, recent
  liquidation orders, mark price.

Every request has a timeout and every source is isolated: a failing source is
recorded as an error for that source/symbol and the snapshot continues.

CLI (from quant/ in this repo)::

    python3 -m breakout.liquidation_context --snapshot
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

SCHEMA_VERSION = 1
GTE_BASE = "https://ts-prod-aws.gte.xyz/v1"
HL_INFO = "https://api.hyperliquid.xyz/info"
BINANCE_FAPI = "https://fapi.binance.com"
OKX_BASE = "https://www.okx.com"
USER_AGENT = "breakout-desk-liq-context/1.0 (read-only)"

DESK_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = DESK_ROOT / "data" / "liq_snapshots.jsonl"

IST = timezone(timedelta(hours=5, minutes=30), "IST")
BANDS_PCT: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)
ASYMMETRY_BANDS: tuple[float, ...] = (2.0, 5.0)
CLUSTER_SEARCH_PCT = 10.0
# A bucket is a "significant" cluster if its side notional is at least this
# share of the largest same-side bucket within +/-CLUSTER_SEARCH_PCT ...
CLUSTER_REL_TO_MAX = 0.25
# ... and at least this share of all same-side notional within that window.
CLUSTER_REL_TO_TOTAL = 0.05
# Cleared detection: previous cluster notional must fall by at least this fraction.
CLEARED_DROP_FRAC = 0.5
# Realized liquidations count as "at" a cluster if within this % of its price.
CLEARED_PRICE_TOL_PCT = 0.5
REALIZED_LOOKBACK_H = 2.0


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    gte_market_id: str
    hl_coin: str
    hl_dex: str  # "" = main dex, "xyz" = HIP-3 xyz dex
    binance_symbol: str | None
    okx_inst: str | None


SYMBOLS: dict[str, SymbolSpec] = {
    "BTC": SymbolSpec("BTC", "BTC-USD-PERP", "BTC", "", "BTCUSDT", "BTC-USDT-SWAP"),
    "ETH": SymbolSpec("ETH", "ETH-USD-PERP", "ETH", "", "ETHUSDT", "ETH-USDT-SWAP"),
    "SOL": SymbolSpec("SOL", "SOL-USD-PERP", "SOL", "", "SOLUSDT", "SOL-USDT-SWAP"),
    "HYPE": SymbolSpec("HYPE", "HYPE-USD-PERP", "HYPE", "", "HYPEUSDT", "HYPE-USDT-SWAP"),
    "GOLD": SymbolSpec("GOLD", "GOLD-USD-PERP", "xyz:GOLD", "xyz", "XAUUSDT", "XAU-USDT-SWAP"),
    "ZEC": SymbolSpec("ZEC", "ZEC-USD-PERP", "ZEC", "", "ZECUSDT", "ZEC-USDT-SWAP"),
}
DEFAULT_SYMBOLS: tuple[str, ...] = ("BTC", "ETH", "SOL", "HYPE", "GOLD", "ZEC")


# --------------------------------------------------------------------------- #
# HTTP (stdlib only) with timeout + bounded retry
# --------------------------------------------------------------------------- #
class FetchError(RuntimeError):
    pass


Transport = Callable[[str, str, "bytes | None", float], Any]


def _urllib_transport(method: str, url: str, body: bytes | None, timeout: float) -> Any:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


class HttpClient:
    """Tiny JSON HTTP client. transport is injectable for tests."""

    def __init__(self, timeout: float = 12.0, retries: int = 1,
                 transport: Transport | None = None, backoff: float = 1.0) -> None:
        self.timeout = timeout
        self.retries = max(0, retries)
        self.transport = transport or _urllib_transport
        self.backoff = backoff

    def request(self, method: str, url: str, body: dict | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return self.transport(method, url, data, self.timeout)
            except urllib.error.HTTPError as exc:
                last = FetchError(f"HTTP {exc.code}")
                if exc.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as exc:  # timeouts, DNS, bad JSON, ...
                last = FetchError(f"{exc.__class__.__name__}: {exc}")
            if attempt < self.retries and self.backoff > 0:
                time.sleep(self.backoff * (attempt + 1))
        raise last if last is not None else FetchError("unknown error")

    def get(self, url: str, params: dict | None = None) -> Any:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return self.request("GET", url)

    def post(self, url: str, body: dict) -> Any:
        return self.request("POST", url, body)


def _f(x: Any) -> float | None:
    try:
        if x is None or x == "":
            return None
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _ms_to_iso(ms: float | None, tz: timezone = timezone.utc) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Source fetchers: each returns a normalized dict or raises FetchError
# --------------------------------------------------------------------------- #
def fetch_gte_levels(http: HttpClient, spec: SymbolSpec) -> dict:
    d = http.get(f"{GTE_BASE}/markets/{spec.gte_market_id}/liquidation-levels")
    if not isinstance(d, dict) or "buckets" not in d:
        raise FetchError("unexpected liquidation-levels payload")
    bucket = _f(d.get("bucket")) or 0.0
    buckets = []
    for b in d.get("buckets") or []:
        p = _f(b.get("price"))
        if p is None:
            continue
        buckets.append({
            "lo": p,
            "mid": p + bucket / 2.0,  # bucket "price" is the lower edge
            "long": _f(b.get("longNotional")) or 0.0,
            "short": _f(b.get("shortNotional")) or 0.0,
            "long_n": int(b.get("longCount") or 0),
            "short_n": int(b.get("shortCount") or 0),
        })
    cov = d.get("coverage") or {}
    return {
        "market_id": d.get("marketId"),
        "coin": d.get("coin"),
        "snapshot_id": d.get("snapshotId"),
        "mark": _f(d.get("markPrice")),
        "bucket": bucket,
        "buckets": buckets,
        "coverage": {
            "source": cov.get("source"),
            "accounts": cov.get("accounts"),
            "holders_in_market": cov.get("holdersInMarket"),
            "positions": cov.get("positions"),
            "positions_with_liquidation": cov.get("positionsWithLiquidation"),
            "oi_covered_pct": _f(cov.get("openInterestCoveredPct")),
            "holders_as_of_ms": cov.get("holdersAsOf"),
            "as_of_ms": cov.get("asOf"),
        },
    }


def fetch_gte_map(http: HttpClient, spec: SymbolSpec) -> dict:
    d = http.get(f"{GTE_BASE}/markets/{spec.gte_market_id}/liquidation-map")
    if not isinstance(d, dict) or "long" not in d or "short" not in d:
        raise FetchError("unexpected liquidation-map payload")

    def side(s: dict) -> dict:
        return {
            "bands": {str(b.get("withinPct")): _f(b.get("notionalUsd")) or 0.0
                      for b in s.get("bands") or []},
            "nearest_cluster": s.get("nearestCluster"),
            "top_clusters": (s.get("topClusters") or [])[:5],
        }

    cov = d.get("coverage") or {}
    return {
        "mark": _f(d.get("markPrice")),
        "observed_ms": _f(d.get("observedAtUnixMs")),
        "cluster_rule": d.get("clusterRule"),
        "long": side(d.get("long") or {}),
        "short": side(d.get("short") or {}),
        "coverage": {k: cov.get(k) for k in
                     ("source", "cohortId", "accounts", "positionsWithLiquidation",
                      "openInterestShare")},
    }


def fetch_gte_realized(http: HttpClient, spec: SymbolSpec, limit: int = 1000,
                       max_pages: int = 4) -> list[dict]:
    """Recent realized HL liquidations for the market (GTE keeps roughly the last hour).

    Follows nextCursor (passed back as ``cursor``) for up to max_pages pages.
    """
    rows: list[dict] = []
    cursor = None
    for _ in range(max_pages):
        params: dict[str, Any] = {"marketId": spec.gte_market_id, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        d = http.get(f"{GTE_BASE}/markets/liquidations", params)
        if not isinstance(d, dict) or "liquidations" not in d:
            raise FetchError("unexpected liquidations payload")
        page = d.get("liquidations") or []
        rows.extend(page)
        cursor = d.get("nextCursor")
        if not page or not cursor:
            break
    out = []
    seen = set()
    for x in rows:
        if x.get("id") is not None:
            if x["id"] in seen:
                continue
            seen.add(x["id"])
        if x.get("marketId") not in (None, spec.gte_market_id):
            continue
        px, sz, ts = _f(x.get("price")), _f(x.get("size")), _f(x.get("timestamp"))
        if px is None or sz is None or ts is None:
            continue
        out.append({"ts_ms": ts, "price": px, "size": sz, "notional": abs(px * sz),
                    "side": str(x.get("side", "")).lower()})
    return out


def fetch_hl_ctxs(http: HttpClient, dex: str) -> dict[str, dict]:
    body: dict[str, Any] = {"type": "metaAndAssetCtxs"}
    if dex:
        body["dex"] = dex
    d = http.post(HL_INFO, body)
    if not (isinstance(d, list) and len(d) == 2):
        raise FetchError("unexpected metaAndAssetCtxs payload")
    universe = d[0].get("universe") or []
    out: dict[str, dict] = {}
    for u, c in zip(universe, d[1]):
        mark = _f(c.get("markPx"))
        oi = _f(c.get("openInterest"))
        out[u["name"]] = {
            "mark": mark,
            "oracle": _f(c.get("oraclePx")),
            "open_interest": oi,
            "open_interest_usd": oi * mark if oi is not None and mark is not None else None,
            "funding_1h": _f(c.get("funding")),
            "premium": _f(c.get("premium")),
            "day_ntl_vlm": _f(c.get("dayNtlVlm")),
        }
    return out


def fetch_binance(http: HttpClient, spec: SymbolSpec) -> dict:
    s = spec.binance_symbol
    if not s:
        raise FetchError("no Binance symbol")
    out: dict[str, Any] = {"symbol": s, "errors": {}}

    def sub(name: str, path: str, params: dict) -> Any:
        try:
            return http.get(f"{BINANCE_FAPI}{path}", params)
        except Exception as exc:
            out["errors"][name] = str(exc)
            return None

    oi = sub("open_interest", "/fapi/v1/openInterest", {"symbol": s})
    if isinstance(oi, dict):
        out["open_interest"] = _f(oi.get("openInterest"))
        out["open_interest_ms"] = oi.get("time")
    px = sub("premium_index", "/fapi/v1/premiumIndex", {"symbol": s})
    if isinstance(px, dict):
        out["mark"] = _f(px.get("markPrice"))
        out["funding_8h"] = _f(px.get("lastFundingRate"))
    if out.get("open_interest") is not None and out.get("mark") is not None:
        out["open_interest_usd"] = out["open_interest"] * out["mark"]
    hist = sub("oi_hist", "/futures/data/openInterestHist",
               {"symbol": s, "period": "1h", "limit": 25})
    if isinstance(hist, list) and hist:
        out["oi_hist_last_usd"] = _f(hist[-1].get("sumOpenInterestValue"))
        if len(hist) >= 2:
            first = _f(hist[0].get("sumOpenInterestValue"))
            last = out["oi_hist_last_usd"]
            if first and last:
                out["oi_change_hist_pct"] = round((last / first - 1) * 100, 3)
                out["oi_change_hist_hours"] = round(
                    (hist[-1]["timestamp"] - hist[0]["timestamp"]) / 3.6e6)
    for key, path in (("global_ls_account_ratio", "/futures/data/globalLongShortAccountRatio"),
                      ("top_ls_account_ratio", "/futures/data/topLongShortAccountRatio"),
                      ("top_ls_position_ratio", "/futures/data/topLongShortPositionRatio")):
        rr = sub(key, path, {"symbol": s, "period": "1h", "limit": 1})
        if isinstance(rr, list) and rr:
            out[key] = _f(rr[-1].get("longShortRatio"))
    tk = sub("taker_ratio", "/futures/data/takerlongshortRatio",
             {"symbol": s, "period": "1h", "limit": 4})
    if isinstance(tk, list) and tk:
        out["taker_buy_sell_ratio_1h"] = _f(tk[-1].get("buySellRatio"))
        buy = sum(_f(x.get("buyVol")) or 0 for x in tk)
        sell = sum(_f(x.get("sellVol")) or 0 for x in tk)
        out["taker_buy_sell_ratio_4h"] = round(buy / sell, 4) if sell > 0 else None
    if out.get("open_interest") is None and out.get("mark") is None and not any(
            k in out for k in ("global_ls_account_ratio", "taker_buy_sell_ratio_1h")):
        raise FetchError("; ".join(f"{k}: {v}" for k, v in out["errors"].items()) or "no data")
    return out


def fetch_okx(http: HttpClient, spec: SymbolSpec) -> dict:
    inst = spec.okx_inst
    if not inst:
        raise FetchError("no OKX instrument")
    uly = inst.rsplit("-SWAP", 1)[0]
    ccy = uly.split("-")[0]
    out: dict[str, Any] = {"inst_id": inst, "errors": {}}

    def sub(name: str, path: str, params: dict) -> Any:
        try:
            rr = http.get(f"{OKX_BASE}{path}", params)
            if isinstance(rr, dict) and str(rr.get("code", "0")) != "0":
                raise FetchError(f"OKX code {rr.get('code')}: {rr.get('msg')}")
            return rr.get("data") if isinstance(rr, dict) else None
        except Exception as exc:
            out["errors"][name] = str(exc)
            return None

    oi = sub("open_interest", "/api/v5/public/open-interest",
             {"instType": "SWAP", "instId": inst})
    if isinstance(oi, list) and oi:
        out["open_interest_ccy"] = _f(oi[0].get("oiCcy"))
        out["open_interest_usd"] = _f(oi[0].get("oiUsd"))
    mk = sub("mark_price", "/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst})
    if isinstance(mk, list) and mk:
        out["mark"] = _f(mk[0].get("markPx"))
    ins = sub("instrument", "/api/v5/public/instruments", {"instType": "SWAP", "instId": inst})
    ct_val = None
    if isinstance(ins, list) and ins:
        ct_val = _f(ins[0].get("ctVal"))
        out["ct_val"] = ct_val
    ls = sub("ls_ratio", "/api/v5/rubik/stat/contracts/long-short-account-ratio",
             {"ccy": ccy, "period": "1H"})
    if isinstance(ls, list) and ls:
        out["ls_account_ratio_1h"] = _f(ls[0][1])
        out["ls_ratio_ms"] = _f(ls[0][0])
    lq = sub("liquidations", "/api/v5/public/liquidation-orders",
             {"instType": "SWAP", "uly": uly, "state": "filled"})
    if isinstance(lq, list):
        events = []
        for blk in lq:
            if blk.get("instId") not in (None, inst):
                continue
            for x in blk.get("details") or []:
                px, sz, ts = _f(x.get("bkPx")), _f(x.get("sz")), _f(x.get("ts"))
                if px is None or sz is None or ts is None:
                    continue
                pos = str(x.get("posSide", "")).lower()
                if pos not in ("long", "short"):
                    pos = "long" if str(x.get("side")).lower() == "sell" else "short"
                notional = sz * ct_val * px if ct_val else None
                events.append({"ts_ms": ts, "price": px, "contracts": sz,
                               "notional": notional, "side": pos})
        out["liquidations"] = events
    if out.get("open_interest_usd") is None and out.get("mark") is None and "liquidations" not in out:
        raise FetchError("; ".join(f"{k}: {v}" for k, v in out["errors"].items()) or "no data")
    return out


# --------------------------------------------------------------------------- #
# Liquidation math (pure functions)
# --------------------------------------------------------------------------- #
def band_notionals(buckets: Sequence[dict], mark: float,
                   bands: Iterable[float] = BANDS_PCT) -> dict[str, dict[str, float]]:
    """Cumulative long-liq below / short-liq above mark within each band (%)."""
    res: dict[str, dict[str, float]] = {"long_below": {}, "short_above": {}}
    for b in bands:
        lo = sh = 0.0
        for k in buckets:
            d = (k["mid"] - mark) / mark * 100.0
            if -b <= d < 0:
                lo += k["long"]
            elif 0 < d <= b:
                sh += k["short"]
        key = f"{b:g}"
        res["long_below"][key] = round(lo, 2)
        res["short_above"][key] = round(sh, 2)
    return res


def asymmetry(bands: dict[str, dict[str, float]], band: float) -> float | None:
    """short_liq_above / long_liq_below within +/-band. None if no long liqs below."""
    key = f"{band:g}"
    below = bands["long_below"].get(key, 0.0)
    above = bands["short_above"].get(key, 0.0)
    if below <= 0:
        return None
    return round(above / below, 4)


def significant_threshold(notionals: Sequence[float]) -> float:
    if not notionals:
        return math.inf
    return max(CLUSTER_REL_TO_MAX * max(notionals), CLUSTER_REL_TO_TOTAL * sum(notionals))


def nearest_cluster(buckets: Sequence[dict], mark: float, side: str,
                    search_pct: float = CLUSTER_SEARCH_PCT) -> dict | None:
    """Nearest significant cluster: side='long' below mark, 'short' above mark."""
    cands = []
    for k in buckets:
        d = (k["mid"] - mark) / mark * 100.0
        n = k["long"] if side == "long" else k["short"]
        if n <= 0:
            continue
        if side == "long" and -search_pct <= d < 0:
            cands.append((k["mid"], n, d))
        elif side == "short" and 0 < d <= search_pct:
            cands.append((k["mid"], n, d))
    if not cands:
        return None
    thr = significant_threshold([c[1] for c in cands])
    sig = [c for c in cands if c[1] >= thr]
    price, n, d = min(sig, key=lambda c: abs(c[2]))
    return {"price": round(price, 6), "dist_pct": round(d, 3), "notional": round(n, 2),
            "threshold": round(thr, 2)}


def largest_cluster(buckets: Sequence[dict], mark: float, side: str,
                    search_pct: float = CLUSTER_SEARCH_PCT) -> dict | None:
    best = None
    for k in buckets:
        d = (k["mid"] - mark) / mark * 100.0
        n = k["long"] if side == "long" else k["short"]
        if n <= 0:
            continue
        if (side == "long" and -search_pct <= d < 0) or (side == "short" and 0 < d <= search_pct):
            if best is None or n > best[1]:
                best = (k["mid"], n, d)
    if best is None:
        return None
    return {"price": round(best[0], 6), "dist_pct": round(best[2], 3), "notional": round(best[1], 2)}


def notional_near(buckets: Sequence[dict], price: float, side: str, tol_pct: float = 0.05) -> float:
    """Same-side notional in buckets whose midpoint is within tol_pct of price."""
    tot = 0.0
    for k in buckets:
        if abs(k["mid"] - price) / price * 100.0 <= tol_pct + 1e-9:
            tot += k["long"] if side == "long" else k["short"]
    return tot


def summarize_realized(events: Sequence[dict], since_ms: float, until_ms: float) -> dict:
    sel = [e for e in events if since_ms <= e["ts_ms"] <= until_ms]
    out: dict[str, Any] = {"count": len(sel), "long_count": 0, "short_count": 0,
                           "long_notional": 0.0, "short_notional": 0.0,
                           "long_price_min": None, "long_price_max": None,
                           "short_price_min": None, "short_price_max": None}
    for side in ("long", "short"):
        ss = [e for e in sel if e["side"] == side]
        out[f"{side}_count"] = len(ss)
        out[f"{side}_notional"] = round(sum((e.get("notional") or 0.0) for e in ss), 2)
        if ss:
            out[f"{side}_price_min"] = min(e["price"] for e in ss)
            out[f"{side}_price_max"] = max(e["price"] for e in ss)
    return out


def detect_cleared(prev_sym: dict | None, cur_buckets: Sequence[dict] | None,
                   cur_mark: float | None, realized: Sequence[dict],
                   prev_ms: float | None, now_ms: float) -> dict:
    """Did a nearby cluster from the previous snapshot get swept since then?

    For the previous snapshot's nearest significant long cluster below (resp.
    short above): cleared if price traded to/through the cluster since then
    (mark now at/beyond it, or realized liquidation prints at/beyond it) AND
    either realized liquidations of that side printed near the cluster or its
    notional dropped by >= CLEARED_DROP_FRAC.
    """
    res: dict[str, Any] = {"cleared": False, "long_below": None, "short_above": None,
                           "status": "ok"}
    if prev_sym is None or prev_ms is None:
        res["status"] = "no_previous_snapshot"
        return res
    prev_ctx = prev_sym.get("context") or {}
    for side, key in (("long", "long_below"), ("short", "short_above")):
        pc = (prev_ctx.get("nearest_clusters") or {}).get(key)
        if not pc or not pc.get("price"):
            res[key] = {"status": "no_previous_cluster"}
            continue
        p = float(pc["price"])
        prev_n = float(pc.get("notional") or 0.0)
        info: dict[str, Any] = {"prev_cluster_price": p, "prev_notional": prev_n}
        reached = False
        if cur_mark is not None:
            reached = cur_mark <= p if side == "long" else cur_mark >= p
        prints = [e for e in realized if prev_ms < e["ts_ms"] <= now_ms]
        beyond = any((e["price"] <= p) if side == "long" else (e["price"] >= p) for e in prints)
        tol = p * CLEARED_PRICE_TOL_PCT / 100.0
        liq_near = sum((e.get("notional") or 0.0) for e in prints
                       if e["side"] == side and abs(e["price"] - p) <= tol)
        info["price_reached"] = bool(reached or beyond)
        info["realized_liq_notional_near"] = round(liq_near, 2)
        drop = 0.0
        if cur_buckets is not None:
            cur_n = notional_near(cur_buckets, p, side)
            info["cur_notional_at_price"] = round(cur_n, 2)
            drop = (prev_n - cur_n) / prev_n if prev_n > 0 else 0.0
            info["drop_frac"] = round(drop, 4)
        else:
            info["drop_frac"] = None
        info["cleared"] = bool(info["price_reached"] and (liq_near > 0 or drop >= CLEARED_DROP_FRAC))
        # Large notional collapse without a price touch: reported, not flagged cleared.
        info["notional_collapsed_untouched"] = bool(
            not info["price_reached"] and drop >= CLEARED_DROP_FRAC and prev_n > 0)
        res[key] = info
        res["cleared"] = res["cleared"] or info["cleared"]
    return res


# --------------------------------------------------------------------------- #
# Snapshot assembly
# --------------------------------------------------------------------------- #
def load_previous_snapshot(path: Path) -> dict | None:
    if not path.exists():
        return None
    prev = None
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("symbols"):
                    prev = rec
    except OSError:
        return None
    return prev


def _safe(fn: Callable, *args: Any) -> tuple[Any, str | None]:
    try:
        return fn(*args), None
    except Exception as exc:
        return None, f"{exc.__class__.__name__}: {exc}"


def build_context(sym: str, lv: dict | None, mp: dict | None, hl: dict | None,
                  realized_gte: list[dict] | None, okx: dict | None,
                  prev_sym: dict | None, prev_ms: float | None, now_ms: float) -> dict:
    ctx: dict[str, Any] = {"symbol": sym}
    mark = None
    mark_src = None
    if lv and lv.get("mark"):
        mark, mark_src = lv["mark"], "gte_levels"
    elif hl and hl.get("mark"):
        mark, mark_src = hl["mark"], "hyperliquid"
    ctx["mark"] = mark
    ctx["mark_source"] = mark_src
    if lv:
        cov = lv["coverage"]
        ref = cov.get("holders_as_of_ms") or cov.get("as_of_ms")
        ctx["gte_snapshot_age_min"] = round((now_ms - ref) / 60000.0, 1) if ref else None
        a = cov.get("as_of_ms")
        ctx["gte_as_of_age_min"] = round((now_ms - a) / 60000.0, 1) if a else None
        ctx["gte_oi_covered_pct"] = cov.get("oi_covered_pct")
    if lv and mark:
        buckets = lv["buckets"]
        bands = band_notionals(buckets, mark)
        ctx["bands"] = bands
        ctx["asymmetry"] = {f"{b:g}": asymmetry(bands, b) for b in ASYMMETRY_BANDS}
        ctx["nearest_clusters"] = {
            "long_below": nearest_cluster(buckets, mark, "long"),
            "short_above": nearest_cluster(buckets, mark, "short"),
        }
        ctx["largest_clusters"] = {
            "long_below": largest_cluster(buckets, mark, "long"),
            "short_above": largest_cluster(buckets, mark, "short"),
        }
    if mp:
        ctx["top200_cohort_map"] = {
            "long_bands": mp["long"]["bands"], "short_bands": mp["short"]["bands"],
            "long_nearest": mp["long"]["nearest_cluster"],
            "short_nearest": mp["short"]["nearest_cluster"],
        }
    since = prev_ms if prev_ms is not None else now_ms - REALIZED_LOOKBACK_H * 3.6e6
    realized_all: list[dict] = []
    if realized_gte is not None:
        ctx["realized_hl_liquidations"] = summarize_realized(realized_gte, since, now_ms)
        ctx["realized_hl_liquidations"]["since_ms"] = since
        if realized_gte:
            oldest = min(e["ts_ms"] for e in realized_gte)
            ctx["realized_hl_liquidations"]["feed_oldest_ms"] = oldest
            ctx["realized_hl_liquidations"]["covers_full_window"] = oldest <= since
        realized_all += realized_gte
    if okx and "liquidations" in okx:
        ctx["realized_okx_liquidations"] = summarize_realized(okx["liquidations"], since, now_ms)
        realized_all += okx["liquidations"]
    ctx["cleared"] = detect_cleared(prev_sym, lv["buckets"] if lv else None, mark,
                                    realized_all, prev_ms if prev_sym else None, now_ms)
    return ctx


def take_snapshot(symbols: Sequence[str] = DEFAULT_SYMBOLS, out_path: Path = DEFAULT_OUT,
                  http: HttpClient | None = None, write: bool = True,
                  now_ms: float | None = None, workers: int = 8) -> dict:
    http = http or HttpClient()
    now_ms = now_ms if now_ms is not None else time.time() * 1000.0
    specs = [SYMBOLS[s] for s in symbols]
    prev = load_previous_snapshot(out_path)
    prev_ms = prev.get("ts_ms") if prev else None

    errors: dict[str, str] = {}
    jobs: dict[str, tuple[Callable, tuple]] = {}
    for dex in sorted({s.hl_dex for s in specs}):
        jobs[f"hyperliquid:{dex or 'main'}"] = (fetch_hl_ctxs, (http, dex))
    for s in specs:
        jobs[f"gte_levels:{s.symbol}"] = (fetch_gte_levels, (http, s))
        jobs[f"gte_map:{s.symbol}"] = (fetch_gte_map, (http, s))
        jobs[f"gte_realized:{s.symbol}"] = (fetch_gte_realized, (http, s))
        if s.binance_symbol:
            jobs[f"binance:{s.symbol}"] = (fetch_binance, (http, s))
        if s.okx_inst:
            jobs[f"okx:{s.symbol}"] = (fetch_okx, (http, s))

    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {k: ex.submit(_safe, fn, *args) for k, (fn, args) in jobs.items()}
        for k, f in futs.items():
            val, err = f.result()
            if err:
                errors[k] = err
            else:
                results[k] = val

    rec: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ts_ms": int(now_ms),
        "ts_utc": _ms_to_iso(now_ms, timezone.utc),
        "ts_ist": _ms_to_iso(now_ms, IST),
        "prev_ts_utc": prev.get("ts_utc") if prev else None,
        "read_only": True,
        "symbols": {},
        "source_errors": errors,
    }
    for s in specs:
        lv = results.get(f"gte_levels:{s.symbol}")
        mp = results.get(f"gte_map:{s.symbol}")
        rz = results.get(f"gte_realized:{s.symbol}")
        hl_all = results.get(f"hyperliquid:{s.hl_dex or 'main'}")
        hl = hl_all.get(s.hl_coin) if hl_all else None
        if hl_all is not None and hl is None:
            errors[f"hyperliquid:{s.symbol}"] = f"{s.hl_coin} not in metaAndAssetCtxs"
        bn = results.get(f"binance:{s.symbol}")
        ok = results.get(f"okx:{s.symbol}")
        prev_sym = (prev.get("symbols") or {}).get(s.symbol) if prev else None
        try:
            ctx = build_context(s.symbol, lv, mp, hl, rz, ok, prev_sym, prev_ms, now_ms)
        except Exception as exc:  # never let math crash the cycle
            ctx = {"symbol": s.symbol, "error": f"{exc.__class__.__name__}: {exc}"}
        lv_store = None
        if lv:
            m = lv.get("mark")
            keep = [b for b in lv["buckets"]
                    if abs(b["mid"] - m) / m <= 0.15] if m else lv["buckets"]
            lv_store = {**{k: v for k, v in lv.items() if k != "buckets"},
                        "buckets": [{k: (round(v, 6) if isinstance(v, float) else v)
                                     for k, v in b.items()} for b in keep],
                        "buckets_note": "kept +/-15% around mark; bucket mid = lo + bucket/2"}
        ok_store = None
        if ok:
            ok_store = {k: v for k, v in ok.items() if k != "liquidations"}
            if "liquidations" in ok:
                ok_store["liquidations_recent"] = sorted(
                    ok["liquidations"], key=lambda e: -e["ts_ms"])[:100]
        rec["symbols"][s.symbol] = {
            "context": ctx,
            "gte_levels": lv_store,
            "gte_map_top200": mp,
            "gte_realized_liquidations": (sorted(rz, key=lambda e: -e["ts_ms"])[:200]
                                          if rz is not None else None),
            "hyperliquid": hl,
            "binance": bn,
            "okx": ok_store,
        }
    rec["sources_ok"] = len(results)
    rec["sources_failed"] = len(errors)
    if write:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":"), default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return rec


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def _usd(x: float | None) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    if a >= 1e9:
        return f"${x / 1e9:.2f}B"
    if a >= 1e6:
        return f"${x / 1e6:.2f}M"
    if a >= 1e3:
        return f"${x / 1e3:.1f}K"
    return f"${x:.0f}"


def _cl(c: dict | None) -> str:
    if not c:
        return "none within 10%"
    return f"{c['price']:g} ({c['dist_pct']:+.2f}%, {_usd(c['notional'])})"


def format_summary(rec: dict) -> str:
    lines = [f"Liquidation snapshot {rec['ts_ist']} ({rec['ts_utc']}) | sources ok "
             f"{rec['sources_ok']} failed {rec['sources_failed']} | prev {rec.get('prev_ts_utc')}"]
    for sym, d in rec["symbols"].items():
        c = d["context"]
        if "error" in c:
            lines.append(f"{sym}: context error {c['error']}")
            continue
        lines.append(f"{sym}: mark {c.get('mark')} ({c.get('mark_source')}), GTE holders age "
                     f"{c.get('gte_snapshot_age_min')} min, OI covered {c.get('gte_oi_covered_pct')}%")
        b = c.get("bands")
        if b:
            lines.append("   long-liq below  " + "  ".join(
                f"{k}%: {_usd(v)}" for k, v in b["long_below"].items()))
            lines.append("   short-liq above " + "  ".join(
                f"{k}%: {_usd(v)}" for k, v in b["short_above"].items()))
            nc = c["nearest_clusters"]
            lines.append(f"   nearest long cluster below: {_cl(nc['long_below'])} | "
                         f"nearest short cluster above: {_cl(nc['short_above'])}")
            a = c["asymmetry"]
            lines.append("   asymmetry short_above/long_below: " + ", ".join(
                f"{k}%: {v if v is not None else 'n/a'}" for k, v in a.items()))
        cl = c.get("cleared") or {}
        lines.append(f"   cleared: {cl.get('cleared')} ({cl.get('status')})")
        hl = d.get("hyperliquid") or {}
        bn = d.get("binance") or {}
        ok = d.get("okx") or {}
        lines.append(f"   HL OI {_usd(hl.get('open_interest_usd'))} funding/1h {hl.get('funding_1h')} | "
                     f"Binance OI {_usd(bn.get('open_interest_usd'))} gLS {bn.get('global_ls_account_ratio')} "
                     f"topLS(pos) {bn.get('top_ls_position_ratio')} taker1h {bn.get('taker_buy_sell_ratio_1h')} | "
                     f"OKX OI {_usd(ok.get('open_interest_usd'))} LS {ok.get('ls_account_ratio_1h')}")
        rh = c.get("realized_hl_liquidations")
        ro = c.get("realized_okx_liquidations")
        if rh or ro:
            parts = []
            if rh:
                parts.append(f"HL {rh['count']} (L {_usd(rh['long_notional'])} / S {_usd(rh['short_notional'])})")
            if ro:
                parts.append(f"OKX {ro['count']} (L {_usd(ro['long_notional'])} / S {_usd(ro['short_notional'])})")
            lines.append("   realized liqs since prev/2h: " + "; ".join(parts))
    if rec["source_errors"]:
        lines.append("source errors:")
        for k, v in rec["source_errors"].items():
            lines.append(f"   {k}: {v}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only liquidation snapshot + context")
    ap.add_argument("--snapshot", action="store_true", help="fetch and append one snapshot")
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--no-write", action="store_true", help="do not append to the jsonl")
    ap.add_argument("--json", action="store_true", help="print the full JSON record")
    ap.add_argument("--timeout", type=float, default=12.0)
    args = ap.parse_args(argv)
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    unknown = [s for s in syms if s not in SYMBOLS]
    if unknown:
        print(f"unknown symbols: {unknown}; known: {sorted(SYMBOLS)}", file=sys.stderr)
        return 2
    try:
        rec = take_snapshot(syms, Path(args.out), HttpClient(timeout=args.timeout),
                            write=not args.no_write)
    except Exception as exc:  # last-resort guard: never crash the caller
        print(f"liquidation snapshot failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 0
    print(json.dumps(rec, default=str) if args.json else format_summary(rec))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
