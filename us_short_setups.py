"""US short candidates from Oliver Kell's price cycle (EOD, for chart review).

* **Wedge Drop** — after an extension above EMA20 and a lower high, the close
  breaks below both EMA10 and EMA20. Listed on the day of the break.
* **EMA Crossback (downside)** — after a Wedge Drop, a weak rally back to the
  declining EMA10/EMA20. Listed while it sits there, before any rejection.

Both are sorted by how far price had extended above EMA20: in the backtest
that was the only feature that separated outcomes (→ decisions 2026-12-16).
A watchlist, not an entry signal.

Split like the RS tables: `compute_short_setups` runs in the US RS cloud job
(`scripts/compute_us_rs_3m_cloud.py`) on the klines it already downloads.
Thresholds: `[us_short_setups]` in config.toml, read cloud-side from the repo,
so a change must be pushed to take effect.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, fields
from datetime import date

import numpy as np
import pandas as pd

logger = logging.getLogger("momentum_scanner")

WEDGE = "wedge_drop"
CROSSBACK = "ema_crossback"

COLUMNS = [
    "ticker", "setup", "extension_pct", "close", "adr_pct", "dollar_volume",
    "tight_atr", "sma50_down", "gap_down",
]

_SECTION = "us_short_setups"
_OHLCV = ["open", "high", "low", "close", "volume"]
_MIN_BARS = 90
_GAP_LOOKBACK = 40


@dataclass(frozen=True)
class SetupParams:
    """`[us_short_setups]`, same key names (`enabled` aside)."""

    min_price: float = 20.0  # strict
    min_adr_percent: float = 4.0
    min_avg_volume: float = 500_000
    min_dollar_volume: float = 50_000_000  # 20d mean of close x volume
    min_market_cap: float = 300_000_000  # applied locally
    extension_min_pct: float = 10.0
    extension_lookback: int = 20
    crossback_wedge_lookback: int = 30
    crossback_max_ema_gap_atr: float = 1.0
    crossback_min_pos_atr: float = -0.5
    crossback_max_pos_atr: float = 0.2
    crossback_drop_lookback: int = 40
    crossback_min_drop_pct: float = 15.0
    crossback_min_days_since_low: int = 3
    crossback_max_retrace_pct: float = 50.0
    crossback_max_rel_volume: float = 1.0  # strict
    gap_down_pct: float = 8.0  # annotation only


def is_enabled(config: dict) -> bool:
    return bool((config.get(_SECTION) or {}).get("enabled", False))


def params_from_config(config: dict) -> SetupParams:
    section = config.get(_SECTION) or {}
    return SetupParams(**{f.name: section[f.name] for f in fields(SetupParams) if f.name in section})


# --- compute (cloud) ---------------------------------------------------------


def _bars(kline: pd.DataFrame | None, session: date) -> pd.DataFrame | None:
    """Date-indexed clean OHLCV ending on `session`, or None when unusable.
    A halted ticker's last bar is older: its signal is not today's."""
    if kline is None or kline.empty or not set(_OHLCV) <= set(kline.columns):
        return None
    idx = pd.DatetimeIndex(pd.to_datetime(kline["time_key"]))
    bars = kline[_OHLCV].astype(float).set_axis(idx.tz_localize(None).normalize()).dropna()
    bars = bars[bars["volume"] > 0]
    if len(bars) < _MIN_BARS or bars.index[-1].date() != session:
        return None
    return bars


def _is_crossback(
    bars: pd.DataFrame, e10: pd.Series, e20: pd.Series, atr: float, p: SetupParams
) -> bool:
    """The last bar sits at the declining EMAs on a weak rally off the low.
    The caller has already checked for a prior Wedge Drop."""
    if not (e10.iloc[-1] < e20.iloc[-1] < e20.iloc[-6]):
        return False
    if (e20.iloc[-1] - e10.iloc[-1]) / atr > p.crossback_max_ema_gap_atr:
        return False
    close = bars["close"].iloc[-1]
    if not p.crossback_min_pos_atr <= (close - e20.iloc[-1]) / atr <= p.crossback_max_pos_atr:
        return False

    highs = bars["high"].to_numpy()[-p.crossback_drop_lookback:]
    lows = bars["low"].to_numpy()[-p.crossback_drop_lookback:]
    hi = int(np.argmax(highs))
    lo = hi + int(np.argmin(lows[hi:]))
    top, bottom = highs[hi], lows[lo]
    days = len(lows) - 1 - lo
    if top <= bottom or days < max(p.crossback_min_days_since_low, 1):
        return False
    if 100 * (1 - bottom / top) < p.crossback_min_drop_pct:
        return False
    if 100 * (close - bottom) / (top - bottom) > p.crossback_max_retrace_pct:
        return False
    rel_volume = bars["volume"] / bars["volume"].rolling(50).mean()
    return bool(rel_volume.iloc[-days:].mean() < p.crossback_max_rel_volume)


def _ticker_rows(ticker: str, bars: pd.DataFrame, p: SetupParams) -> list[dict]:
    o, h, l, c, v = (bars[k] for k in _OHLCV)
    adr = (h / l - 1).rolling(20).mean() * 100
    dollar_volume = (c * v).rolling(20).mean()
    gate = (
        (c > p.min_price)
        & (adr >= p.min_adr_percent)
        & (v.rolling(20).mean() >= p.min_avg_volume)
        & (dollar_volume >= p.min_dollar_volume)
    )
    if not gate.iloc[-1]:
        return []

    e10 = c.ewm(span=10, adjust=False).mean()
    e20 = c.ewm(span=20, adjust=False).mean()
    prev = c.shift()
    atr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1).rolling(14).mean()
    below = (c < e10) & (c < e20)
    extension = ((c / e20 - 1) * 100).rolling(p.extension_lookback).max()
    lower_high = h.shift(1).rolling(5).max() < h.shift(6).rolling(20).max()
    wedge = (
        gate & below & ~below.shift(fill_value=True)
        & (extension >= p.extension_min_pct) & lower_high
    )

    found: list[tuple[str, float]] = []
    if wedge.iloc[-1]:
        found.append((WEDGE, extension.iloc[-1]))
    prior = wedge.iloc[-(p.crossback_wedge_lookback + 1):-1]
    if prior.any() and _is_crossback(bars, e10, e20, float(atr.iloc[-1]), p):
        found.append((CROSSBACK, extension.loc[prior[prior].index[-1]]))
    if not found:
        return []

    sma50 = c.rolling(50).mean()
    before = c.shift(1).rolling(5)
    notes = {
        "close": round(float(c.iloc[-1]), 2),
        "adr_pct": round(float(adr.iloc[-1]), 2),
        "dollar_volume": round(float(dollar_volume.iloc[-1])),
        "tight_atr": round(float((before.max() - before.min()).iloc[-1] / atr.iloc[-2]), 2),
        "sma50_down": bool(sma50.iloc[-1] < sma50.iloc[-11]),
        "gap_down": bool(((o / prev - 1) * 100).iloc[-_GAP_LOOKBACK:].min() <= -p.gap_down_pct),
    }
    return [
        {"ticker": ticker, "setup": setup, "extension_pct": round(float(ext), 2), **notes}
        for setup, ext in found
    ]


def compute_short_setups(
    klines: dict[str, pd.DataFrame], session: date, params: SetupParams
) -> pd.DataFrame:
    """One row per (ticker, setup) that fires on `session`, most extended
    first. `klines` are `us_rs_3m.fetch_us_klines_yf(include_ohlcv=True)`
    frames; an unusable one costs only its own ticker. Market cap is not
    checked here (no cloud source)."""
    rows: list[dict] = []
    errors: list[str] = []
    for ticker, kline in klines.items():
        try:
            bars = _bars(kline, session)
            if bars is not None:
                rows.extend(_ticker_rows(ticker, bars, params))
        except Exception as e:
            errors.append(f"{ticker}: {type(e).__name__}: {e}")
    if errors:
        logger.warning(f"[Short setups] {len(errors)} ticker(s) failed, e.g. {errors[0]}")
    table = pd.DataFrame(rows, columns=COLUMNS)
    return table.sort_values(
        ["extension_pct", "ticker"], ascending=[False, True], ignore_index=True
    )


# --- published CSV -----------------------------------------------------------

_HEADER = "# session="


def render_csv(table: pd.DataFrame, session: date) -> str:
    """First line `# session=YYYY-MM-DD`, then the CSV. The session is not a
    column so that a zero-hit file still says which day it is for."""
    return f"{_HEADER}{session.isoformat()}\n" + table.to_csv(index=False, columns=COLUMNS)


def parse_csv(text: str) -> tuple[date, pd.DataFrame]:
    """Inverse of `render_csv`; ValueError on anything else."""
    first, _, body = text.partition("\n")
    if not first.startswith(_HEADER):
        raise ValueError(f"no session header: {first[:60]!r}")
    session = date.fromisoformat(first.removeprefix(_HEADER).strip())
    # Ticker "NA" is a real symbol, not a missing value.
    table = pd.read_csv(io.StringIO(body), dtype={"ticker": str}, keep_default_na=False,
                        na_values={c: [""] for c in COLUMNS[2:]})
    missing = set(COLUMNS) - set(table.columns)
    if missing:
        raise ValueError(f"missing columns: {sorted(missing)}")
    return session, table[COLUMNS]
