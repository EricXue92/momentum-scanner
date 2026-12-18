"""Per-day cache of the daily bars the morning-gap scans read.

Every morning-gap gate that looks at daily bars — dollar volume, ADR%,
SMA50 / SMA200, the 20-day average volume (also the denominator of the
post-open cumulative-volume gate) — is computed from COMPLETED sessions
only (``main._trim_today``), so its inputs are fixed before the open and
are the same at −20 min and at +30. Each scan nevertheless downloaded a
year of bars from Yahoo again for whatever Futu had just discovered: ~9s,
throttle-prone, and the one step that can push a +1 scan past the +2 slot
(→ decisions 2026-12-18).

``daily_bars`` keeps a ticker's completed bars in
``output/state/gap_daily_bars_<MKT>_<YYYY_MM_DD>.pkl`` for the rest of the
day; a later scan downloads only the names it has not seen. Real-time price
and volume still come from Futu on every scan — nothing live is cached.

What is stored, and what is not:

* Rows dated **before** ``today`` only. Today's partial bar is dropped on the
  way in, so a frame cached pre-market and one cached post-open are the same.
* A ticker is cached only when its last completed bar has a Close and a
  Volume (Yahoo sometimes publishes the latest row with a NaN Close,
  → decisions 2026-09-22) and is not older than the newest last bar among
  the names seen today (a halted / lagging series). Such a ticker is still
  used by the scan that downloaded it, and asked for again by the next one —
  exactly the old behaviour.
* A ticker Yahoo returned nothing for is never cached.

The returned frame always has (ticker, field) MultiIndex columns with every
requested ticker present — all-NaN columns for a name without bars, the
shape of a failed ticker in a yfinance batch, which each filter already
drops with its own log line. ``None`` only when there are no bars at all.

Soft: an unreadable cache is ignored and overwritten, a failed write only
warns. The file is a pickle of the ``{ticker: frame}`` dict — the format that
reads fastest (user's rule, → decisions 2026-12-18): ~2ms for 200 names
against ~76ms for the long-form CSV it replaced, and a cached bar is
bit-identical to the downloaded one. Loading a pickle runs what is in it, so
this is for a file only this module writes, under the gitignored
``output/state``; never point ``_read`` at a file from anywhere else.
"""

from __future__ import annotations

import logging
import os
import pickle
from datetime import date
from pathlib import Path
from typing import Callable

import pandas as pd

logger = logging.getLogger("momentum_scanner")

_LABEL = "daily bars"
_FIELDS = ("Open", "High", "Low", "Close", "Volume")


def cache_path(state_dir: Path, market: str, today: date) -> Path:
    """``<state_dir>/gap_daily_bars_<MKT>_<YYYY_MM_DD>.pkl`` — ``today`` is the
    market's own calendar day (2-day cleanup rule)."""
    return Path(state_dir) / f"gap_daily_bars_{market}_{today:%Y_%m_%d}.pkl"


def _read(path: Path) -> dict[str, pd.DataFrame]:
    if not path.is_file():
        return {}
    try:
        with open(path, "rb") as fh:
            frames = pickle.load(fh)
        if not isinstance(frames, dict) or not all(
            isinstance(t, str) and isinstance(f, pd.DataFrame) and list(f.columns) == list(_FIELDS)
            for t, f in frames.items()
        ):
            raise ValueError("not a ticker -> OHLCV frame dict")
        return frames
    except Exception as e:
        logger.warning(f"  [{_LABEL}] {path.name} unreadable ({e}), ignoring the cache")
    return {}


def _write(path: Path, frames: dict[str, pd.DataFrame]) -> None:
    """Temp file + ``os.replace``: a kill mid-write leaves the previous file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with open(tmp, "wb") as fh:
            pickle.dump(frames, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _split(data, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Per-ticker flat frames out of a download result: a flat frame is the
    ONE requested ticker (``_flatten_single_ticker_frame``), a MultiIndex one
    is keyed by ticker."""
    if data is None or getattr(data, "empty", True):
        return {}
    if not isinstance(data.columns, pd.MultiIndex):
        return {tickers[0]: data} if len(tickers) == 1 else {}
    have = set(data.columns.get_level_values(0))
    return {t: data[t] for t in tickers if t in have}


def _completed(frame: pd.DataFrame, today: date) -> pd.DataFrame:
    """The five OHLCV fields as float64 on a plain date index, rows with any
    value, dated before ``today`` (the completed sessions) — one canonical
    form, so a frame is the same whether it was just downloaded or read back."""
    frame = frame.reindex(columns=list(_FIELDS)).astype("float64").dropna(how="all")
    idx = pd.DatetimeIndex(frame.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    frame = frame.set_axis(idx.normalize()).rename_axis(None)
    return frame[frame.index < pd.Timestamp(today)]


def _settled(frame: pd.DataFrame) -> bool:
    """The last completed bar carries a Close and a Volume."""
    if frame.empty or "Close" not in frame.columns or "Volume" not in frame.columns:
        return False
    last = frame.iloc[-1]
    return bool(pd.notna(last["Close"]) and pd.notna(last["Volume"]))


def daily_bars(
    tickers: list[str],
    path: Path | None,
    today: date,
    download: Callable[[list[str]], pd.DataFrame | None],
) -> pd.DataFrame | None:
    """Daily bars for ``tickers``, downloading only what today's cache at
    ``path`` lacks. ``path`` None → ``download(tickers)`` returned untouched
    (no cache, the old behaviour). See the module docstring for the rules."""
    if path is None:
        return download(tickers)

    cached = _read(path)
    missing = [t for t in tickers if t not in cached]
    fresh: dict[str, pd.DataFrame] = {}
    if missing:
        for t, frame in _split(download(missing), missing).items():
            frame = _completed(frame, today)
            if not frame.empty:
                fresh[t] = frame

    # Newest last-completed-bar among everything seen today: a series behind
    # it is halted or lagging and must not be frozen for the day.
    lasts = [f.index[-1] for f in (*cached.values(), *fresh.values()) if not f.empty]
    newest = max(lasts) if lasts else None
    keep = {t: f for t, f in fresh.items() if _settled(f) and f.index[-1] == newest}
    if keep:
        try:
            _write(path, {**cached, **keep})
        except Exception as e:
            logger.warning(f"  [{_LABEL}] could not write {path.name}: {e}")

    hits = len(tickers) - len(missing)
    not_kept = sorted(set(fresh) - set(keep))
    no_bars = [t for t in missing if t not in fresh]
    logger.info(
        f"  [{_LABEL}] {hits} from today's cache, {len(fresh)} downloaded"
        + (f", not cached (last bar unsettled / behind): {not_kept}" if not_kept else "")
        + (f", no bars: {no_bars}" if no_bars else "")
    )

    frames = {t: cached.get(t, fresh.get(t)) for t in tickers}
    have = {t: f for t, f in frames.items() if f is not None}
    if not have:
        return None
    index = sorted(set().union(*(f.index for f in have.values())))
    out = {
        t: (have[t].reindex(index) if t in have
            else pd.DataFrame(float("nan"), index=index, columns=list(_FIELDS)))
        for t in tickers
    }
    return pd.concat(out, axis=1)
