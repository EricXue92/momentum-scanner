"""US IPO candidate filter — a depth-conditional ladder.

Candidates are US names listed within the last year (Futu listing dates, a
Finviz IPO-date screen) plus the long-side names yfinance could not
evaluate; `main._us_ipo_kept` collects them. A name is emitted the first
day it passes, as early as its first trading day: the floors (cap, price,
average volume, dollar volume, ADR%) are judged on the bars it has so far,
and the trend / strength gates switch on as history accumulates.

Unlike HK's `filter_hk_ipo_candidates` there is no 20-bar minimum and no
direction gate below 21 bars (→ decisions 2026-12-24).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _build_ipo_metrics(
    klines: dict[str, pd.DataFrame],
    finviz_caps: dict[str, float],
) -> pd.DataFrame:
    """Compute IPO-ladder metrics frame from k-lines.

    Columns: market_cap, last_price, avg_vol_20d, avg_dollar_vol_20d,
    adr_pct, sma50, sma200, above_sma50, above_sma200, perf_4w, n_rows.

    The 20-day metrics (avg_vol_20d, avg_dollar_vol_20d, adr_pct) use the
    last ``min(n, 20)`` bars, so a first-day listing (one bar) has them.
    sma50 / sma200 / perf_4w are NaN until their window exists.
    """
    rows: list[dict] = []
    for t, df in klines.items():
        if df is None or df.empty:
            continue
        closes = df["close"].astype(float).values
        highs = df["high"].astype(float).values if "high" in df.columns else closes
        lows = df["low"].astype(float).values if "low" in df.columns else closes
        volumes = (
            df["volume"].astype(float).values if "volume" in df.columns
            else np.full(len(df), float("nan"))
        )
        n = len(closes)
        last = float(closes[-1])

        # Slices of the last 20 are the whole series below 20 bars.
        avg_vol_20 = float(volumes[-20:].mean())
        avg_dv_20 = last * avg_vol_20
        adr = float(((highs[-20:] - lows[-20:]) / closes[-20:]).mean()) * 100
        sma50 = float(closes[-50:].mean()) if n >= 50 else float("nan")
        sma200 = float(closes[-200:].mean()) if n >= 200 else float("nan")
        above_sma50 = bool(n >= 50 and last > sma50)
        above_sma200 = bool(n >= 200 and last > sma200)
        # 20 sessions back, same window as hk_eod.build_metrics_frame's _perf(20)
        past = float(closes[-21]) if n > 20 else float("nan")
        perf_4w = (last - past) / past * 100.0 if past > 0 else float("nan")

        rows.append({
            "ticker": t,
            "market_cap": finviz_caps.get(t, float("nan")),
            "last_price": last,
            "avg_vol_20d": avg_vol_20,
            "avg_dollar_vol_20d": avg_dv_20,
            "adr_pct": adr,
            "sma50": sma50,
            "sma200": sma200,
            "above_sma50": above_sma50,
            "above_sma200": above_sma200,
            "perf_4w": perf_4w,
            "n_rows": n,
        })

    if not rows:
        return pd.DataFrame()
    result = pd.DataFrame(rows).set_index("ticker")
    # Use object dtype to preserve Python bool identity (is False / is True tests).
    for col in ("above_sma50", "above_sma200"):
        if col in result.columns:
            result[col] = result[col].map(bool).astype(object)
    return result


def filter_us_ipo_candidates(
    klines: dict[str, pd.DataFrame],
    finviz_caps: dict[str, float],
    rs_table_3m_full: pd.DataFrame | None,
    spy_kline: pd.DataFrame | None,
    settings: dict,
    candidates: list[str] | None = None,
    stale_before: date | None = None,
) -> tuple[list[str], dict[str, int]]:
    """Filter US IPO candidates through the depth-conditional ladder.

    Drop buckets (first hit wins, mirrors HK filter_hk_ipo_candidates):
      - in ``candidates`` but absent from ``klines``   → drops['no_data']
        (the yfinance fetch failed; the name is re-evaluated next run)
      - empty frame                                    → drops['min_history']
      - last bar before ``stale_before``               → drops['stale']
        (the name stopped trading — see `stale_cutoff`; None = not checked)
      - cap < min_market_cap                           → drops['cap']
      - price < min_price                              → drops['price']
      - on the last min(n, 20) bars — a NaN metric drops too:
          avg_vol_20d < min_avg_volume                 → drops['avg_vol']
          avg_dollar_vol_20d < min_dollar_volume       → drops['dvol']
          adr_pct < min_adr_percent                    → drops['adr']
      - if n >= 50: not above SMA50                    → drops['sma50']
      - if n >= 200: not above SMA200                  → drops['sma200']
      - if 21 <= n < 64 and ipo_min_perf_4w is set:    (direction gate)
          not perf_4w > ipo_min_perf_4w                → drops['perf_4w']
          (n <= 20 has no 4-week return and is not gated on it)
      - if n >= 64 and rs_table_3m_full and threshold>0:
          compute IPO 3M score vs SPY; rank against
          rs_table_3m_full['raw_score'] distribution;
          pct < min_rs_percentile_3m                   → drops['rs_3m']
    """
    min_cap = float(settings.get("min_market_cap", 300_000_000))
    min_price = float(settings.get("min_price", 10.0))
    min_avg_vol = float(settings.get("min_avg_volume", 500_000))
    min_dvol = float(settings.get("min_dollar_volume", 100_000_000))
    min_adr = float(settings.get("min_adr_percent", 4.0))
    rs_threshold = int(settings.get("min_rs_percentile_3m", 0))
    min_perf_4w = settings.get("ipo_min_perf_4w")  # unset = direction gate off

    drops: dict[str, int] = {
        "no_data": len([t for t in (candidates or []) if t not in klines]),
        "min_history": 0,
        "stale": 0,
        "cap": 0, "price": 0,
        "avg_vol": 0, "dvol": 0, "adr": 0,
        "sma50": 0, "sma200": 0,
        "perf_4w": 0,
        "rs_3m": 0,
    }

    # Hoist the SPY score + sorted distribution above the loop — both are
    # invariant across tickers, and re-running _score_from_kline / sort_values
    # per-IPO is wasted work.
    rs_gate_ready = (
        rs_threshold > 0
        and rs_table_3m_full is not None
        and not rs_table_3m_full.empty
        and spy_kline is not None
    )
    if rs_gate_ready:
        from us_rs_3m import _score_from_kline
        _spy_score, _ = _score_from_kline(spy_kline)
        _spy_score = _spy_score if _spy_score is not None else 0.0
        _rs_distribution = (
            rs_table_3m_full["raw_score"].astype(float).sort_values().values
        )

    metrics = _build_ipo_metrics(klines, finviz_caps)
    if metrics.empty:
        # All k-lines were empty/None or len<2 — count as min_history drops
        drops["min_history"] = len(klines)
        return [], drops

    kept: list[str] = []
    stale: list[str] = []
    for t, df in klines.items():
        if df is None or df.empty:
            drops["min_history"] += 1
            continue
        if t not in metrics.index:
            drops["min_history"] += 1
            continue
        # Before the floors: with no minimum history, the last bars of a
        # name that stopped trading read exactly like a first-day listing.
        if (
            stale_before is not None
            and pd.Timestamp(df["time_key"].iloc[-1]).date() < stale_before
        ):
            drops["stale"] += 1
            stale.append(t)
            continue
        row = metrics.loc[t]
        cap = row["market_cap"]
        if not (pd.notna(cap) and cap >= min_cap):
            drops["cap"] += 1
            continue
        price = row["last_price"]
        if not (pd.notna(price) and price >= min_price):
            drops["price"] += 1
            continue
        # Judged on the bars so far. `not >=` so a NaN metric (a bar Yahoo
        # has not finished: no volume / close yet) drops instead of passing.
        if not row["avg_vol_20d"] >= min_avg_vol:
            drops["avg_vol"] += 1
            continue
        if not row["avg_dollar_vol_20d"] >= min_dvol:
            drops["dvol"] += 1
            continue
        if not row["adr_pct"] >= min_adr:
            drops["adr"] += 1
            continue
        if pd.notna(row["sma50"]) and not bool(row["above_sma50"]):
            drops["sma50"] += 1
            continue
        if pd.notna(row["sma200"]) and not bool(row["above_sma200"]):
            drops["sma200"] += 1
            continue
        # Direction gate — below 64 rows there is no 3M RS (and mostly no
        # SMA50 either), so nothing else in the ladder looks at strength.
        # It needs 21 rows for a 4-week return; younger listings are judged
        # on the floors alone (first-day entry, → decisions 2026-12-24).
        if (
            21 <= len(df) < 64
            and min_perf_4w is not None
            and not row["perf_4w"] > min_perf_4w
        ):
            drops["perf_4w"] += 1
            continue
        # 3M RS gate — only fires for n >= 64 with a usable table.
        if rs_gate_ready and len(df) >= 64:
            ipo_score, _ = _score_from_kline(df)
            if ipo_score is None:
                # len(df) >= 64 but _score_from_kline returned None (zero_last
                # or zero_past data-hygiene reject on the IPO k-line). Drop
                # into the same rs_3m bucket as a low-percentile score.
                drops["rs_3m"] += 1
                continue
            relative_score = ipo_score - _spy_score
            # searchsorted("right") gives the count of distribution <= score.
            rank = np.searchsorted(_rs_distribution, relative_score, side="right")
            pct = int(round(rank / max(len(_rs_distribution), 1) * 99))
            if pct < rs_threshold:
                drops["rs_3m"] += 1
                continue
        kept.append(t)

    if stale:
        logger.info(
            f"[IPO] {len(stale)} candidate(s) with no bar since before "
            f"{stale_before} (stopped trading, not a listing): {sorted(stale)}"
        )
    return kept, drops


def stale_cutoff(session: date | None) -> date | None:
    """The oldest last-bar date a live candidate can have: the trading
    session before ``session`` (the latest completed one). None in, None
    out — no check.

    A name that stopped trading (acquired, delisted) can stay on a Finviz
    screen while Yahoo keeps a bar or two of it; the ladder has no minimum
    history, so those bars would pass as a first-day listing (IRDM,
    → decisions 2026-12-25). One session of slack, not zero: Yahoo can lack
    the latest session's bar for hours after the close, and us-eod runs
    inside that window every day — a strict cutoff would hold such a
    listing back on every run, not just one.
    """
    if session is None:
        return None
    from us_rs_12m import is_trading_day

    d = session - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


_BAR_COLUMNS = ["time_key", "open", "high", "low", "close", "volume"]


def trim_open_session(klines: dict[str, pd.DataFrame], today_et) -> None:
    """Drop, in place, the row dated ``today_et`` from every frame — the
    session still trading when us-eod is run by hand during market hours.
    The ladder judges completed bars only, like every other EOD filter."""
    for t, df in klines.items():
        if df is None or df.empty:
            continue
        keep = pd.to_datetime(df["time_key"]).dt.date != today_et
        if not keep.all():
            klines[t] = df[keep].reset_index(drop=True)


def apply_first_day_bars(
    klines: dict[str, pd.DataFrame],
    listings: dict | None,
    session,
) -> list[str]:
    """Give a first-day listing its one bar from the Futu snapshot when
    Yahoo has none yet (it finalizes a session's bar over the hours after
    the close). Returns the tickers filled, sorted.

    Only for a name that listed on ``session`` (the latest completed US
    session), has no k-lines at all, and whose snapshot traded. An older
    name Yahoo simply does not carry is left without data: one snapshot
    bar would pass it off as a first-day listing. ``listings`` values are
    ``futu_sync.IpoListing`` (read: ``listing_date``, ``session_bar``).
    """
    if not listings or session is None:
        return []
    filled: list[str] = []
    for t, listing in listings.items():
        have = klines.get(t)
        if have is not None and not have.empty:
            continue
        bar = listing.session_bar
        if bar is None or listing.listing_date != session:
            continue
        klines[t] = pd.DataFrame(
            [{"time_key": pd.Timestamp(session), **bar}], columns=_BAR_COLUMNS
        )
        filled.append(t)
    return sorted(filled)
