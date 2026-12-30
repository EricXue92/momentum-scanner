#!/usr/bin/env python3
"""Finviz screener to TradingView watchlist generator."""

import argparse
import logging
import os
import re
import shutil
import sys
import time
import tomllib
from collections.abc import Callable
from datetime import date, datetime, timedelta
import io
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

os.environ.setdefault("DISABLE_TQDM", "1")

import pandas as pd
import yfinance as yf
from finviz import get_stock
from finviz.helper_functions.error_handling import NoResults
from finviz_screener import FinvizFilterError, Screener  # finviz 2.0.0's Screener can't parse the 2026-10 redesign
import finviz_timeout  # noqa: F401  — patches finviz sync HTTP (timeout + bounded retries)
import openpyxl

from futu_sync import (
    _opend_reachable,
    discover_hk_morning_gap_candidates,
    discover_morning_gap_candidates,
    discover_us_recent_listings,
    get_market_caps_futu,
    intraday_cumulative_volume_futu,
    pre_market_gap_futu,
    sync_to_futu,
)
import tv_sync
from tv_sync import sync_to_tv
from cleanup import cleanup_old_outputs
import gap_bars_cache
from hk_eod import fetch_hkex_equities, filter_hk_shorts, run_hk_eod
from net_ready import wait_for_network
from notify import (
    notify_finviz_broken,
    notify_morning_gap,
    notify_on_battery,
    notify_opend_down,
    notify_scan_stalled,
    notify_tv_sync_failed,
)
from power import asleep_seconds, power_status
from rs_rating import fetch_rs_table, filter_by_rs

logger = logging.getLogger(__name__)


def _log_section(title: str) -> None:
    """Visual separator + section header for log readability."""
    bar = "─" * 80
    logger.info("")
    logger.info(bar)
    logger.info(title)
    logger.info(bar)


def _futu_sync(config: dict, key: str, tickers: list[str], market: str) -> None:
    """Sync to Futu if [futu] is enabled in config — silent no-op otherwise.
    Empty `tickers` is also a no-op: today's screen produced nothing, so we
    leave the existing Futu group alone instead of clearing it.

    `[futu].sync_watchlists = false` turns off only this write. `enabled`
    cannot be used for that: it also gates the Futu data paths (morning-gap
    discovery, market caps), and `[futu.groups]` must stay mapped because the
    Longs file stems are read from it."""
    if not tickers:
        return
    futu_cfg = config.get("futu") or {}
    if not futu_cfg.get("enabled", False):
        return
    if not futu_cfg.get("sync_watchlists", True):
        return
    group_name = (futu_cfg.get("groups") or {}).get(key)
    if not group_name:
        return
    append_only_groups = set(futu_cfg.get("append_only_groups") or [])
    sync_to_futu(
        tickers,
        group_name,
        market,  # type: ignore[arg-type]
        host=futu_cfg.get("host", "127.0.0.1"),
        port=futu_cfg.get("port", 11111),
        append_only=group_name in append_only_groups,
    )


def _tv_etf_layout(
    tickers: list[str], market: str, output_dir: Path
) -> list[str] | None:
    """`tickers` laid out in ETF sections for a TradingView list
    (`etf_sections`): US names under the strongest ETF that holds them, HK
    names as the plain sorted list (no ETF of the list holds an HK code —
    and writing the flat layout clears the US session's headers). None on
    any failure: the caller then does the ordinary unordered sync."""
    try:
        import etf_sections

        if market != "US":
            return etf_sections.build_layout(tickers, [])
        return etf_sections.layout_for(tickers, output_dir, date.today())
    except Exception as e:
        logger.warning(f"  TV sync: ETF sections failed, syncing without them: {e}")
        return None


def _tv_sync(
    config: dict,
    key: str,
    tickers: list[str],
    market: str,
    output_dir: Path | None = None,
) -> bool | None:
    """Sync to TradingView if [tv_sync] is enabled — silent no-op otherwise.
    Same empty-list contract as _futu_sync (don't clobber the existing list).
    Independent from Futu sync: TV failure does not affect Futu and vice
    versa; both are soft side effects.

    Returns True / False for a sync that was attempted (False = the list was
    not updated, reason in `tv_sync.last_failure`), None when there was
    nothing to do (off, unmapped, outside `only_lists`, empty).

    A list named in `[tv_sync].etf_section_lists` is written in ETF sections
    (`_tv_etf_layout`); that needs `output_dir`, which only the morning-gap
    path passes."""
    if not tickers:
        return None
    tv_cfg = config.get("tv_sync") or {}
    if not tv_cfg.get("enabled", False):
        return None
    list_name = (tv_cfg.get("lists") or {}).get(key)
    if not list_name:
        return None
    # only_lists: an allowlist of TV list names. The mapping below it carries
    # names the user also keeps by hand on TradingView (Leaders, IPO), so
    # turning TV sync on for one list must not start writing into those.
    only_lists = set(tv_cfg.get("only_lists") or [])
    if only_lists and list_name not in only_lists:
        return None
    append_only_lists = set(tv_cfg.get("append_only_lists") or [])
    append_only = list_name in append_only_lists
    layout = None
    if (
        output_dir is not None
        and not append_only
        and list_name in set(tv_cfg.get("etf_section_lists") or [])
    ):
        layout = _tv_etf_layout(tickers, market, output_dir)
    if layout is None:
        return sync_to_tv(
            tickers,
            list_name,
            market,  # type: ignore[arg-type]
            append_only=append_only,
        )
    return sync_to_tv(
        tickers,
        list_name,
        market,  # type: ignore[arg-type]
        append_only=append_only,
        layout=layout,
    )


# One retry, a few seconds on: a dropped connection is gone by then, and the
# next scan is at most 10 minutes away for anything that is not.
_TV_SYNC_RETRY_DELAY_SEC = 3.0


def _tv_sync_morning_gap(
    config: dict,
    key: str,
    scan_dir: Path,
    today: str,
    tickers: list[str],
    output_dir: Path,
    market: str = "US",
) -> None:
    """Put the day's morning-gap names of one market (US, or HK with
    `market="HK"` and the HK scan dir) on the TradingView list.

    Sends `_morning_gap_day_tickers` — the whole day, not this scan — because
    the list is a replacing sync. A failed sync is retried once; if that
    fails too the user gets an ntfy (once a day per market): the names were
    just pushed to their phone and the list they would open is behind. Never
    raises — it must not turn a finished scan into a failed run."""
    hk = market == "HK"
    try:
        day = _morning_gap_day_tickers(scan_dir, today, tickers, hk=hk)
        ok = _tv_sync(config, key, day, market, output_dir)
        if ok is False:
            time.sleep(_TV_SYNC_RETRY_DELAY_SEC)
            day = _morning_gap_day_tickers(scan_dir, today, tickers, hk=hk)
            ok = _tv_sync(config, key, day, market, output_dir)
        if ok is False:
            list_name = ((config.get("tv_sync") or {}).get("lists") or {}).get(key)
            notify_tv_sync_failed(
                list_name or key, tv_sync.last_failure, config, output_dir, today,
                market=market,
            )
    except Exception as e:
        logger.warning(f"[Morning Gap] TV sync failed: {e}")


def _alert_if_opend_down(
    mode: str, config: dict, output_dir: Path, today: str
) -> None:
    """Probe OpenD once and ntfy (once per day) when it is unreachable.

    Pure side-effect: never raises and never changes the run — every Futu
    consumer keeps its own soft-fail. Only called for runs that actually
    execute (EOD modes, in-window morning-gap scans), so out-of-window
    launchd fires stay silent."""
    try:
        futu_cfg = config.get("futu") or {}
        host = futu_cfg.get("host", "127.0.0.1")
        port = futu_cfg.get("port", 11111)
        if _opend_reachable(host, port):
            return
        notify_opend_down(mode, host, port, config, output_dir, today)
    except Exception as e:
        logger.warning(f"[Notify] OpenD-down check failed: {e}")


# Power alerts (→ decisions 2026-11-19). Battery alone is healthy — only a low
# charge or a run actually frozen by sleep is worth a push.
_LOW_BATTERY_PERCENT = 20
_STALL_ALERT_SEC = 180.0
_ASLEEP_AT_START = asleep_seconds()


def _slept_since_start() -> float:
    """Seconds this process has been frozen by system sleep (0 if unknown)."""
    now = asleep_seconds()
    if _ASLEEP_AT_START is None or now is None:
        return 0.0
    return max(0.0, now - _ASLEEP_AT_START)


def _alert_if_on_battery(
    mode: str, config: dict, output_dir: Path, today: str
) -> None:
    """ntfy when the run was frozen by sleep or starts on a low battery.

    Pure side-effect, never raises, never changes the run. A battery run
    with the lid open is healthy (full wake, caffeinate holds) and stays
    silent. Battery + closed lid is what breaks the schedule: the wake is a
    seconds-long DarkWake, so a run launched inside one is frozen until the
    lid opens — detected here as time asleep since process start
    (≥ `_STALL_ALERT_SEC`, one push per frozen run, whatever the power
    source is by now). Below `_LOW_BATTERY_PERCENT` on battery → the
    once-per-day low-battery push. Called at the same sites as
    `_alert_if_opend_down`, so out-of-window fires stay silent."""
    try:
        status = power_status()
        slept = _slept_since_start()
        if slept >= _STALL_ALERT_SEC:
            minutes = round(slept / 60)
            logger.warning(
                f"[power] Run was frozen {minutes} min by system sleep "
                "(battery + closed lid?) — continuing late"
            )
            notify_scan_stalled(mode, minutes, status, config)
        if status is None or not status.on_battery:
            return
        if status.percent is None or status.percent >= _LOW_BATTERY_PERCENT:
            logger.info(
                f"[power] Running on battery ({status.percent}%) — fine while "
                "the lid stays open"
            )
            return
        logger.warning(
            f"[power] Running on a low battery ({status.percent}%) — plug in; "
            "an empty battery or a closed lid stops the scans"
        )
        notify_on_battery(mode, status.percent, config, output_dir, today)
    except Exception as e:
        logger.warning(f"[Notify] power check failed: {e}")


_NETWORK_ERROR_MARKERS = ("Too many requests",)


def _is_network_error(exc: BaseException) -> bool:
    """Transient network / upstream failures worth retrying.

    OSError covers socket errors (gaierror = DNS) and every
    `requests.exceptions.RequestException` (it subclasses IOError). finviz's
    own `ConnectionTimeout` is a bare Exception, and `finviz_timeout`
    re-raises the library's rate-limit sentinel as Exception("Too many
    requests.") — both are transient too. Parsing/logic errors (KeyError,
    ValueError, ...) are not retried."""
    import requests
    if isinstance(exc, requests.exceptions.HTTPError):
        # finviz_timeout calls raise_for_status(): a 4xx (bad filter, Elite
        # page cap) is deterministic — retrying only burns the wait. 5xx is
        # an upstream blip and stays retriable.
        # 429 is Finviz's rate limit, transient like a 5xx.
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return status is None or status >= 500 or status == 429
    if isinstance(exc, OSError):
        return True
    from finviz.helper_functions.error_handling import ConnectionTimeout
    if isinstance(exc, ConnectionTimeout):
        return True
    msg = str(exc)
    return any(marker in msg for marker in _NETWORK_ERROR_MARKERS)


def _default_network_wait() -> bool:
    """Wait for finviz to be DNS+TCP reachable again (bounded) before a retry."""
    return wait_for_network(
        ["finviz.com"], max_wait_seconds=180.0, settle_seconds=10.0
    )


def _retry_on_network_error(
    fn,
    *,
    label: str,
    attempts: int = 3,
    wait=_default_network_wait,
):
    """Call `fn()`; on a network error wait for the network and retry.

    2026-10-17: the conditional RS group (SPY -1.11% / QQQ -2.50%) fired but
    its single Finviz call died on NameResolutionError and the day's RS list
    was lost. The RS group is the most valuable list on exactly such a day,
    so a network error now waits (condition-based: finviz reachable again,
    bounded) and retries. `wait` returning False does not abort — the retry
    itself is the real test. Non-network errors propagate immediately; the
    last network error propagates after `attempts`.
    """
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            if not _is_network_error(e) or attempt == attempts:
                raise
            logger.warning(
                f"{label} network error on attempt {attempt}/{attempts}: {e} "
                f"— waiting for network, then retrying"
            )
            try:
                wait()
            except Exception as we:  # noqa: BLE001 — the wait is a courtesy
                logger.warning(f"{label} network wait failed: {we}")


def _morning_gap_seen_path(
    output_dir: Path, today: str, phase: str, market: str = "US"
) -> Path:
    """Per-phase seen file. `phase` is 'pre' or 'post'. Auto-resets daily.
    HK morning-gap (post-open only) uses a separate `hk_morning_gap_seen_*`
    prefix to keep US and HK state independent."""
    prefix = "hk_morning_gap_seen" if market == "HK" else "morning_gap_seen"
    return output_dir / "state" / f"{prefix}_{phase}_{today}.txt"


def _read_seen_set(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        with path.open("r", encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip()}
    except OSError as e:
        logger.warning(f"[Morning Gap] could not read {path}: {e}")
        return set()


def _atomic_write_lines(path: Path, lines) -> None:
    """Write one item per line through a temp file in the same directory +
    `os.replace`. A SIGTERM mid-write (the run_eod.sh watchdog) then leaves
    the previous file intact instead of a truncated master, which the next
    run would read as "hundreds of names never seen"."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            for t in lines:
                f.write(f"{t}\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _network_gate_hosts(mode: str) -> list[str]:
    """Hosts the pre-run network gate probes — only the ones `mode` uses.
    hk-eod has no Finviz call and morning-gap is Futu (local) + yfinance, so
    a Finviz or GitHub blip must not cost them the run / the scan window."""
    yahoo = "query1.finance.yahoo.com"
    if mode in ("morning-gap", "hk-morning-gap"):
        return [yahoo]
    if mode == "hk-eod":
        return ["raw.githubusercontent.com", yahoo]
    return ["finviz.com", "raw.githubusercontent.com", yahoo]


def _write_seen_set(path: Path, seen: set[str]) -> None:
    try:
        _atomic_write_lines(path, sorted(seen))
    except OSError as e:
        logger.warning(f"[Morning Gap] could not write {path}: {e}")


def _morning_gap_classify(
    today: str,
    tickers: list[str],
    output_dir: Path,
    is_pre: bool,
    market: str = "US",
    persist: bool = True,
) -> tuple[list[str], list[str]]:
    """Categorize tickers vs phase-specific seen sets and update seen file.

    Pre-market scans use `morning_gap_seen_pre_<today>.txt`; post-open scans
    use `morning_gap_seen_post_<today>.txt`. Both auto-reset daily.

    Returns (fresh, promoted):
      - Pre-market: fresh = tickers not yet pushed in any earlier pre-market
        scan today; promoted = [].
      - Post-open: fresh = tickers brand-new today (not in pre OR post seen);
        promoted = tickers that were in pre seen but appear in post for the
        first time today (volume gate just confirmed a pre-market gapper).
        For HK there is no pre phase (Futu does not expose HK pre-auction
        fields), so promoted is always empty.

    Side effect: appends `tickers` to the matching phase's seen file —
    unless `persist=False`. The scan path classifies first and calls
    `_morning_gap_mark_seen` only after the ntfy push went out: a ticker
    recorded as seen before a failed push was never pushed again that day.
    """
    pre_path = _morning_gap_seen_path(output_dir, today, "pre", market)
    post_path = _morning_gap_seen_path(output_dir, today, "post", market)
    pre_seen = _read_seen_set(pre_path)
    current = set(tickers)

    if is_pre:
        fresh = sorted(current - pre_seen)
        if persist:
            _write_seen_set(pre_path, pre_seen | current)
        return fresh, []

    post_seen = _read_seen_set(post_path)
    new_post = current - post_seen
    promoted = sorted(new_post & pre_seen)
    fresh = sorted(new_post - pre_seen)
    if persist:
        _write_seen_set(post_path, post_seen | current)
    return fresh, promoted


def _morning_gap_mark_seen(
    today: str,
    tickers: list[str],
    output_dir: Path,
    is_pre: bool,
    market: str = "US",
) -> None:
    """Record `tickers` in the phase's seen file (the write half of
    `_morning_gap_classify`)."""
    path = _morning_gap_seen_path(
        output_dir, today, "pre" if is_pre else "post", market
    )
    _write_seen_set(path, _read_seen_set(path) | set(tickers))


def _fetch_snapshot_rows(
    tickers: list[str], *, futu_cfg: dict
) -> dict[str, dict[str, float | str | None]]:
    """One small `get_market_snapshot` call against just `tickers`. Returns
    `{ticker: {name, gap_pct, last_price, market_cap}}`. Soft-fail to {}
    on any error — the subprocess will still run with null fields."""
    rows: dict[str, dict[str, float | str | None]] = {}
    if not tickers:
        return rows
    try:
        from futu import OpenQuoteContext, RET_OK
    except ImportError:
        return rows
    host = futu_cfg.get("host", "127.0.0.1")
    port = futu_cfg.get("port", 11111)
    if not _opend_reachable(host, port):
        return rows
    ctx = None
    try:
        ctx = OpenQuoteContext(host=host, port=port)
        codes = [f"US.{t}" for t in tickers]
        ret, snap = ctx.get_market_snapshot(codes)
        if ret != RET_OK or snap is None:
            return rows
        for _, r in snap.iterrows():
            code = r.get("code", "")
            if not code.startswith("US."):
                continue
            t = code[3:]
            try:
                last = float(r.get("last_price", 0) or 0)
                prev = float(r.get("prev_close_price", 0) or 0)
                pre_p = r.get("pre_price")
                pre_chg = r.get("pre_change_rate")

                # Prefer pre_price during pre-market window; fall back to last trade.
                try:
                    display_price = float(pre_p) if pre_p not in (None, "N/A") else (last or None)
                except (TypeError, ValueError):
                    display_price = last or None

                # Prefer pre_change_rate; fall back to derived from last_price.
                try:
                    gap = float(pre_chg) if pre_chg not in (None, "N/A") else None
                except (TypeError, ValueError):
                    gap = None
                if gap is None and prev:
                    gap = (last - prev) / prev * 100

                rows[t] = {
                    "name": r.get("stock_name") or None,
                    "gap_pct": gap,
                    "last_price": display_price,  # display, not strictly "last"
                    "market_cap": float(r.get("total_market_val", 0) or 0) or None,
                }
            except (TypeError, ValueError):
                continue
    except Exception as e:
        logger.warning(f"[Morning Gap] snapshot fetch for catalyst report failed: {e}")
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
    return rows


_CAFFEINATE_BIN = "/usr/bin/caffeinate"


def _spawn_catalyst_report(
    *,
    fresh: list[str],
    snapshot_rows: dict[str, dict[str, float | str | None]],
    today_iso: str,
    offset: int,
    config: dict,
) -> None:
    """Spawn the catalyst report subprocess (detached). Soft-fails — any
    exception logged + swallowed. Caller is responsible for `fresh`-only
    invariant (we don't re-filter here)."""
    cfg = config.get("morning_gap_catalyst") or {}
    if not cfg.get("enabled", True):
        return
    if not fresh:
        return
    try:
        import json
        import subprocess
        import tempfile

        entries = []
        for t in fresh:
            row = snapshot_rows.get(t, {})
            entries.append({
                "ticker": t,
                "company_name": row.get("name"),
                "gap_pct": row.get("gap_pct"),
                "last_price": row.get("last_price"),
                "market_cap": row.get("market_cap"),
                "first_seen_offset_minutes": offset,
            })
        fd, tmpname = tempfile.mkstemp(
            prefix="morning_snap_", suffix=".json", text=True
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, ensure_ascii=False)
        logger.info(
            f"[Morning Gap] spawning catalyst report subprocess for "
            f"{len(fresh)} fresh tickers (snapshot at {tmpname})"
        )
        uv_path = shutil.which("uv") or "/Users/xue/.local/bin/uv"
        # start_new_session detaches the report from the scan's caffeinate
        # assertion, so it carries its own (on battery the Mac idle-sleeps
        # minutes after the scan exits — see run_eod.sh).
        caffeinate = (
            [_CAFFEINATE_BIN, "-i", "-s"] if os.path.exists(_CAFFEINATE_BIN) else []
        )
        subprocess.Popen(
            caffeinate + [
                uv_path, "run", "python", "-m", "report.morning",
                "--snapshot", tmpname,
                "--date", today_iso,
                "--offset", str(offset),
            ],
            cwd=str(Path(__file__).resolve().parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as e:
        logger.warning(f"[Morning Gap] catalyst report spawn failed: {e}")


def _eod_seen_path(output_dir: Path, market: str) -> Path:
    """Path to the per-market cross-day master 'seen' file.
    Append-only across runs; reset by deleting the file manually."""
    return output_dir / "state" / f"eod_seen_{market}.txt"


def _load_seen(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        with path.open("r", encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip()}
    except OSError as e:
        logger.warning(f"[EOD seen] could not read {path}: {e}")
        return set()


def _persist_seen(path: Path, seen: set[str]) -> None:
    try:
        _atomic_write_lines(path, sorted(seen))
    except OSError as e:
        logger.warning(f"[EOD seen] could not write {path}: {e}")


def _sort_seen_by_rs_3m(path: Path, table, key=None) -> None:
    """Rewrite the master at `path` ordered by 3M RS strength, strongest first
    (`raw_score`, falling back to `rs_percentile`). Tickers missing from the
    table (or with a NaN score) go last, alphabetically. Order only — the
    ticker set is unchanged and `_load_seen` reads a set, so dedup is
    unaffected. Soft: no table / no file / any error leaves the file as is.

    `key` maps a master entry to the table's index when they differ (HK:
    `HKEX:522` → `HK.00522`); an entry it cannot map counts as missing."""
    if table is None or table.empty or not path.exists():
        return
    try:
        col = "raw_score" if "raw_score" in table.columns else "rs_percentile"
        seen = _load_seen(path)
        scores: dict[str, float] = {}
        for t in seen:
            try:
                k = key(t) if key else t
            except (ValueError, TypeError):
                continue
            if k in table.index:
                v = float(table.loc[k, col])
                if v == v:  # not NaN
                    scores[t] = v
        ranked = sorted(scores, key=lambda t: (-scores[t], t))
        ordered = ranked + sorted(seen - scores.keys())
        _atomic_write_lines(path, ordered)
        logger.info(
            f"[EOD seen] {path.name} sorted by 3M RS: {len(ranked)} ranked, "
            f"{len(ordered) - len(ranked)} without a score (last)"
        )
    except Exception as e:
        logger.warning(f"[EOD seen] could not sort {path} by 3M RS: {e}")


def _dedup_seen(
    label: str,
    sorted_tickers: list[str],
    seen: set[str],
    seen_path: Path,
) -> list[str]:
    """Filter out tickers already in `seen`, persist the union, return the
    new (unseen) subset. Mutates `seen` in place. Logs how many were dropped.
    Sorted-input → sorted-output."""
    if not sorted_tickers:
        logger.info(f"{label} 0 candidates after upstream filters — output will be empty")
        return []
    new = [t for t in sorted_tickers if t not in seen]
    skipped = len(sorted_tickers) - len(new)
    if skipped and not new:
        logger.warning(
            f"{label} cross-day dedup: ALL {skipped} candidate(s) already in master "
            f"— output will be empty (reset by deleting {seen_path.name})"
        )
    elif skipped:
        logger.info(
            f"{label} cross-day dedup: {skipped} already in master, kept {len(new)} new"
        )
    if new:
        seen.update(new)
        _persist_seen(seen_path, seen)
    return new


def _longs_rs_threshold(screener_cfg: dict, default: float) -> float:
    """12M RS percentile gate for one `[[longs]]` group: the group's own
    `min_rs_percentile` when set (0 = no gate), else the global
    `min_rs_percentile_longs`. TheSetup sets 0 — a heavy-volume 5% gap is
    the whole signal; demanding a 12M leader on top would hide the names
    that are only now becoming one."""
    v = screener_cfg.get("min_rs_percentile")
    return default if v is None else float(v)


def _longs_group_screen(
    screener_cfg: dict,
    capture_caps: dict[str, float] | None,
    delay: float = 0.0,
) -> list[str]:
    """Tickers of one `[[longs]]` group's Finviz screen(s).

    With `filters_any`, each code in it gets its own screen (`filters` + that
    code) and the results are unioned in order. Finviz silently ignores an
    `a|b` OR inside one filter, so this is the only way to say "either":
    EarningsGap needs `earningsdate_today` (reported before today's open) or
    `earningsdate_yesterdayafter` (reported after yesterday's close — the
    gap is today's too; → decisions 2026-11-26).

    A failed alternative costs only its own tickers; the group fails (the
    error propagates to the Longs loop) only when every alternative did.
    """
    filters = screener_cfg["filters"]
    signal = screener_cfg.get("signal")
    alternatives = screener_cfg.get("filters_any") or []
    if not alternatives:
        return run_screener(filters, signal, capture_caps=capture_caps)

    tickers: list[str] = []
    seen: set[str] = set()
    succeeded = 0
    last_error: Exception | None = None
    for j, code in enumerate(alternatives):
        if j and delay:
            time.sleep(delay)
        try:
            found = run_screener([*filters, code], signal, capture_caps=capture_caps)
        except Exception as e:
            logger.warning(f"  {code}: screen failed: {e}")
            last_error = e
            continue
        succeeded += 1
        logger.info(f"  {code}: {len(found)} tickers")
        for t in found:
            if t not in seen:
                seen.add(t)
                tickers.append(t)
    if not succeeded and last_error is not None:
        raise last_error
    return tickers


def _repeat_hits(label: str, sorted_tickers: list[str], seen: set[str]) -> list[str]:
    """The subset of `sorted_tickers` already in the cross-day master `seen`.

    These are the tickers `_dedup_seen` is about to drop. Call it BEFORE
    `_dedup_seen` (which mutates `seen`). Read-only: never touches the master
    or its file — a repeat hit is already recorded there. Sorted-input →
    sorted-output."""
    hits = [t for t in sorted_tickers if t in seen]
    if hits:
        logger.info(f"{label} {len(hits)} repeat: {', '.join(hits)}")
    return hits


def _collect_repeats(
    longs_per_strategy: list[tuple[str, str, set[str]]],
    repeat_keys: set[str],
    seen: set[str],
) -> set[str]:
    """Master names that fired any `repeat_keys` group today.

    Takes each group's tickers from BEFORE the within-Longs priority dedup:
    a name the earlier, non-repeat `new_high_52w` group keeps still fired
    its event group, and that re-fire is the signal. Must run before the
    first `_dedup_seen` of the run, which adds today's new names to `seen`
    — a new name firing two event groups would then look like a repeat.
    Read-only w.r.t. `seen`."""
    repeats: set[str] = set()
    for key, _name, tickers in longs_per_strategy:
        if key in repeat_keys:
            repeats.update(_repeat_hits(f"[Repeat/{key}]", sorted(tickers), seen))
    return repeats


def _flatten_single_ticker_frame(data, tickers):
    """Normalise a `yf.download(..., group_by="ticker")` result for the
    single-ticker case. yfinance 1.x returns a (ticker, field) MultiIndex even
    for one ticker, but every `single` branch below indexes `data["Close"]`
    flat — so a one-hit screener day dropped its only candidate with
    "failed to process ..., dropping" (TheSetup → ACVA 2026-09-11).
    Returns `data[ticker]` (flat field columns) when exactly one ticker was
    requested and the frame is keyed by it; otherwise returns `data` as-is."""
    if isinstance(tickers, str):
        tickers = [tickers]
    if data is None or len(tickers) != 1:
        return data
    cols = getattr(data, "columns", None)
    if not isinstance(cols, pd.MultiIndex):
        return data
    t = tickers[0]
    if t in cols.get_level_values(0):
        return data[t]
    return data


def _is_flat_frame(data) -> bool:
    """True when `data` carries flat field columns (one-ticker download,
    already flattened by `_flatten_single_ticker_frame`); False for a
    (ticker, field) MultiIndex batch. Filters must index by the frame's own
    shape, never by how many tickers survived an earlier stage: the frame was
    downloaded once for the whole discovery list, so a lone survivor of a
    later gate is still looked up inside a batch frame (PENG/DUOL/IONQ/2162.HK
    2026-10 were dropped with "check failed ('Close')")."""
    cols = getattr(data, "columns", None)
    return not isinstance(cols, pd.MultiIndex)


# Waits between the attempts of _yf_download_with_retry. A fully empty batch
# is almost always Yahoo's throttle, whose window is >= 30s — the old fixed 3s
# retried inside the same window (2026-10-17: 7 of 7 retries empty).
_YF_RETRY_DELAYS = (5.0, 20.0)


def _yf_download_with_retry(tickers, max_retries=3, **kwargs):
    """Download yfinance data with retries on failure (backoff: _YF_RETRY_DELAYS)."""
    for attempt in range(max_retries):
        data = _flatten_single_ticker_frame(yf.download(tickers, **kwargs), tickers)
        if data is not None and not data.empty:
            return data
        if attempt < max_retries - 1:
            delay = _YF_RETRY_DELAYS[min(attempt, len(_YF_RETRY_DELAYS) - 1)]
            logger.warning(
                f"  yfinance download returned empty, retrying in {delay:.0f}s "
                f"({attempt + 2}/{max_retries})..."
            )
            time.sleep(delay)
    return data


def _get_market_cap(ticker: str, max_retries: int = 3) -> float | None:
    """Get market cap with retries."""
    for attempt in range(max_retries):
        try:
            cap = yf.Ticker(ticker).fast_info.market_cap
            if cap:
                return cap
        except Exception:
            pass
        if attempt < max_retries - 1:
            time.sleep(1)
    return None


def _get_closes_volumes(data, ticker: str, single: bool):
    """Extract closes and volumes series for a ticker from downloaded data."""
    if single:
        return data["Close"].dropna(), data["Volume"].dropna()
    return data[ticker]["Close"].dropna(), data[ticker]["Volume"].dropna()


def _get_ohlc(data, ticker: str, single: bool):
    """Extract high/low/close series for a ticker from downloaded data."""
    if single:
        return data["High"].dropna(), data["Low"].dropna(), data["Close"].dropna()
    return (
        data[ticker]["High"].dropna(),
        data[ticker]["Low"].dropna(),
        data[ticker]["Close"].dropna(),
    )


def _trim_today(series, market_open: bool, today_date):
    """Remove today's incomplete data if market is open."""
    if market_open and len(series) > 0 and series.index[-1].date() == today_date:
        return series.iloc[:-1]
    return series


def _retry_sparse_in_batch(data, tickers: list[str], period: str, min_rows: int) -> bool:
    """Patch tickers that came back sparse from a batch yf.download by re-downloading
    each one individually and writing the result back into the batch DataFrame.
    yfinance batch responses occasionally drop legitimate tickers (all-NaN columns)
    due to transient Yahoo errors; the single-ticker retry usually recovers them.
    No-op for single-ticker batches (column shape is different).

    Returns True when the batch looks rate-limited (sparse > 50% of tickers,
    individual retry skipped). The caller can use this signal to back off
    longer between batches; existing callers that ignore the return value
    keep working unchanged.
    """
    if len(tickers) <= 1:
        return False

    sparse = []
    for t in tickers:
        try:
            vol = data[t]["Volume"].dropna()
        except (KeyError, TypeError):
            sparse.append(t)
            continue
        if len(vol) < min_rows:
            sparse.append(t)

    if not sparse:
        return False

    # Heuristic: when more than half of the batch comes back sparse, this
    # is almost certainly a Yahoo rate-limit signal (not the usual ~20%
    # NaN noise from individual ticker hiccups). Individual retries will
    # all fail too while throttled AND they hammer Yahoo with hundreds of
    # back-to-back single-ticker calls, making the throttle worse. Skip
    # the retry and tell the caller to back off; the caller's inter-batch
    # sleep alone is not enough — Yahoo's throttle window is typically
    # ≥ 30s. (2026-05-21: batch 4 of US RS 3M had 499/500 sparse and the
    # retry loop flushed 499 silent failures in ~1s; batches 3-10 then
    # cascaded with 5s spacing because the 30s cooldown only fired on
    # *fully* empty responses, not on "structurally there but 99% NaN".)
    if len(sparse) > len(tickers) * 0.5:
        logger.warning(
            f"  yfinance: {len(sparse)}/{len(tickers)} sparse — likely rate-limited, "
            f"skipping individual retry"
        )
        return True

    logger.info(f"  yfinance: retrying {len(sparse)} sparse ticker(s) individually: {','.join(sparse)}")
    for t in sparse:
        try:
            single_df = yf.download(t, period=period, progress=False, threads=False)
            if single_df is None or single_df.empty:
                continue
            try:
                flat = single_df.xs(t, axis=1, level=1)
            except KeyError:
                flat = single_df
            for field in ("Open", "High", "Low", "Close", "Volume"):
                if field in flat.columns:
                    data[(t, field)] = flat[field].reindex(data.index)
        except Exception as e:
            logger.warning(f"  yfinance: single retry failed for {t}: {e}")
    return False



# Yahoo's throttle window is >= 30s (see _retry_sparse_in_batch); a 2mo
# EOD batch that comes back mostly sparse gets one cooldown + re-download.
_THROTTLE_COOLDOWN_SEC = 30.0


def _download_daily_batch(
    tickers: list[str], period: str, min_rows: int, threads: bool = False
) -> tuple["pd.DataFrame | None", bool]:
    """One EOD-filter batch download with the throttle defences the RS
    fetchers already have. Returns ``(data, degraded)``:

    - empty / None after `_yf_download_with_retry` → ``(data, True)``;
    - > 50% sparse (rate-limit signal from `_retry_sparse_in_batch`) → sleep
      `_THROTTLE_COOLDOWN_SEC`, download once more; ``degraded`` is True only
      when the second batch is still throttled.

    A degraded batch is a Yahoo problem, not evidence about any ticker:
    callers must not record its drops as IPO candidates (2026-10-17 10:29 —
    43 Leaders names incl. ABBV/CRM/DDOG went into `ipo_drops` from one
    throttled batch). ``threads=True`` is for the 500-ticker HK Shorts batches."""
    kwargs = dict(period=period, progress=False, group_by="ticker", threads=threads)
    data = _yf_download_with_retry(tickers, **kwargs)
    if data is None or data.empty:
        logger.warning(
            f"  yfinance: batch of {len(tickers)} came back empty after retries "
            "— dropping the group for today (not recorded as IPO drops)"
        )
        return data, True
    throttled = _retry_sparse_in_batch(data, tickers, period=period, min_rows=min_rows)
    if not throttled:
        return data, False
    logger.warning(
        f"  yfinance: throttle cooldown {_THROTTLE_COOLDOWN_SEC:.0f}s, then one re-download"
    )
    time.sleep(_THROTTLE_COOLDOWN_SEC)
    again = _yf_download_with_retry(tickers, **kwargs)
    if again is None or again.empty:
        return data, True
    throttled = _retry_sparse_in_batch(again, tickers, period=period, min_rows=min_rows)
    if throttled:
        logger.warning(
            "  yfinance: batch still throttled after cooldown — missing names "
            "are dropped for today, NOT recorded as IPO drops"
        )
    return again, throttled


def _longs_group_batch(
    tickers: list[str], screener_cfg: dict, adr_days: int, dv_days: int = 20
):
    """One 2mo batch for a Longs group, wide enough for every filter the group
    runs (dollar volume, ADR%, relative volume) — the loop used to download it
    once per filter. Returns the ``_download_daily_batch`` tuple."""
    min_rows = max(adr_days, dv_days)
    if screener_cfg.get("min_relative_volume"):
        min_rows = max(min_rows, int(screener_cfg.get("relative_volume_days", 20)) + 1)
    return _download_daily_batch(tickers, period="2mo", min_rows=min_rows)


def _run_us_master_lists(
    seen_path: Path, config: dict, us_output_dir: Path, today: str
) -> None:
    """EMA20 first-break list + SMA50 prune over the US master, sharing ONE
    6mo batch of closes (both used to fetch the same tickers back to back).
    Each step is soft: a failure logs and the other still runs. Must run
    before the master is loaded (the prune rewrites it)."""
    from ema20_break import write_ema20_break_list
    from sma50_prune import _fetch_daily_closes, prune_us_master

    closes = None
    ema_cfg = config.get("ema20_break", {})
    sma_cfg = config.get("sma50_prune", {})
    if ema_cfg.get("enabled", False) and sma_cfg.get("enabled", False) and seen_path.exists():
        try:
            tickers = [ln.strip() for ln in seen_path.read_text().splitlines() if ln.strip()]
            if tickers:
                closes = _fetch_daily_closes(tickers)
        except Exception as e:
            logger.warning(f"[master-lists] shared fetch failed, each step fetches itself: {e}")
            closes = None
    try:
        write_ema20_break_list(
            seen_path, ema_cfg, us_output_dir / f"{today}_EMA20Break.txt", closes=closes,
        )
    except Exception as e:
        logger.warning(f"[ema20-break] failed, skipped: {e}")
    try:
        prune_us_master(
            seen_path, sma_cfg,
            pruned_path=us_output_dir / f"{today}_SMA50Pruned.txt", closes=closes,
        )
    except Exception as e:
        logger.warning(f"[sma50-prune] failed, master untouched: {e}")


def load_config(config_path: Path) -> dict:
    with open(config_path, "rb") as f:
        return tomllib.load(f)


# A finviz symbol: 1-6 uppercase alnum, optional .X / -X class suffix (BRK-B,
# AAC-U). Used to detect the finviz>=2.0.0 row-parse regression below.
_FINVIZ_TICKER_RE = re.compile(r"[A-Z][A-Z0-9]{0,5}([.\-][A-Z0-9]+)?$")


def _finviz_row_shift(rows: list[dict]) -> bool:
    """Detect the finviz>=2.0.0 row-parse regression.

    Finviz's current screener HTML carries one extra leading cell per data row,
    so the library zips every value one column to the right of its header: the
    real ticker lands in the column *after* 'Ticker' (which keeps only the
    symbol's first letter), the real Market Cap lands one past 'Market Cap', and
    so on. We detect it from the first row — a single-char 'Ticker' cell whose
    next cell is itself a full ticker — and correct positionally. A correctly
    parsed row (real multi-char ticker in 'Ticker', or a genuine 1-char ticker
    followed by a company *name*) fails the test, so a future library fix
    self-heals with no code change here.
    """
    if not rows or "Ticker" not in rows[0]:
        return False
    keys = list(rows[0].keys())
    vals = list(rows[0].values())
    i = keys.index("Ticker")
    return (
        len(vals) > i + 1
        and len(str(vals[i])) == 1
        and bool(_FINVIZ_TICKER_RE.fullmatch(str(vals[i + 1])))
    )


class _ScreenTally:
    """Screens / rows / errors / unknown filter codes of every `run_screener`
    call since `reset()`."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.screens = 0
        self.rows = 0
        self.errors = 0
        self.unknown_filters: set[str] = set()


_finviz_tally = _ScreenTally()

# us-eod runs ~13 Finviz screens; a broken scraper empties all of them while
# reading as a quiet market (2026-10-20 redesign, 2026-07-23 row shift).
_FINVIZ_EMPTY_MIN_SCREENS = 5


def _alert_if_finviz_broken(
    mode: str, config: dict, output_dir: Path, today: str
) -> None:
    """ERROR + ntfy (once per day) when, since the last
    `_finviz_tally.reset()`, every Finviz screen came back empty or a
    config filter code was rejected as unknown. Never raises, never
    changes the run."""
    try:
        t = _finviz_tally
        problems = []
        if t.screens >= _FINVIZ_EMPTY_MIN_SCREENS and t.rows == 0:
            problems.append(
                f"all {t.screens} Finviz screens returned 0 rows ({t.errors} "
                "raised) — scraper likely broken (page redesign?), not a quiet "
                "market; rerun us-eod once fixed"
            )
        if t.unknown_filters:
            problems.append(
                "Finviz no longer knows filter code(s) "
                f"{', '.join(sorted(t.unknown_filters))} — those groups were "
                "skipped; update config.toml"
            )
        if not problems:
            return
        detail = " | ".join(problems)
        logger.error(f"[Finviz] {detail}")
        notify_finviz_broken(mode, detail, config, output_dir, today)
    except Exception as e:
        logger.warning(f"[Notify] Finviz-broken check failed: {e}")


def run_screener(
    filters: list[str],
    signal: str | None = None,
    capture_caps: dict[str, float] | None = None,
) -> list[str]:
    """`_run_screener`, counted in `_finviz_tally`."""
    _finviz_tally.screens += 1
    try:
        tickers = _run_screener(filters, signal, capture_caps)
    except FinvizFilterError as e:
        _finviz_tally.errors += 1
        _finviz_tally.unknown_filters.update(e.codes)
        raise
    except Exception:
        _finviz_tally.errors += 1
        raise
    _finviz_tally.rows += len(tickers)
    return tickers


def _run_screener(
    filters: list[str],
    signal: str | None = None,
    capture_caps: dict[str, float] | None = None,
) -> list[str]:
    """Run a Finviz screener and return list of tickers. Empty result is
    a valid outcome (returns []) — Finviz raises NoResults in that case.

    If ``capture_caps`` is provided, the parsed "Market Cap" (USD) of each
    row is stored in ``capture_caps[ticker]`` (``table="Ownership"`` is
    still passed; `finviz_screener.Screener` ignores it — its rows always
    carry the cap). Used to feed the US IPO ladder after the long-side
    pipeline.
    """
    kwargs: dict = {"filters": filters}
    if signal:
        kwargs["signal"] = signal
    if capture_caps is not None:
        kwargs["table"] = "Ownership"
    # Every Finviz screen retries on a transient network error (DNS blip,
    # reset, 5xx). 2026-10-17 only the conditional RS group was wrapped; a
    # Longs / Leaders / Shorts screen hit by the same blip was lost for the day.
    label = f"[screener {'/'.join(filters)[:40]}]"
    try:
        stock_list = _retry_on_network_error(lambda: Screener(**kwargs), label=label)
    except NoResults:
        return []
    tickers = _screener_tickers(stock_list.data, capture_caps)

    # Finviz 403s every page past r=1000 without Elite and the library
    # swallows it, so a larger screen silently came back as its first 1000
    # rows (2026-10-15: 1864 → 1000). Re-query in descending ticker order for
    # the tail; together the two halves cover up to 2000 rows.
    total = int(getattr(stock_list, "_total_rows", 0) or 0)
    if total > len(tickers):
        logger.warning(
            f"  Finviz returned {len(tickers)}/{total} rows (page cap); "
            "fetching the tail in descending ticker order"
        )
        try:
            tail_list = _retry_on_network_error(
                lambda: Screener(**kwargs, order="-ticker"), label=label
            )
            tail = tail_list.data
            # Live data can drift a row between the two queries; judge
            # completeness against the smaller of the two totals.
            total = min(total, int(getattr(tail_list, "_total_rows", total) or total))
        except NoResults:
            tail = []
        seen = set(tickers)
        for t in _screener_tickers(tail, capture_caps):
            if t not in seen:
                seen.add(t)
                tickers.append(t)
        if len(tickers) < total:
            logger.warning(
                f"  Finviz screener still truncated: {len(tickers)}/{total} "
                "rows — results are incomplete"
            )
    return tickers


def _screener_tickers(
    rows: list[dict], capture_caps: dict[str, float] | None
) -> list[str]:
    """Tickers from one finviz Screener page set, undoing the row shift and
    recording market caps into ``capture_caps`` when given."""
    shifted = _finviz_row_shift(rows)
    keys = list(rows[0].keys()) if rows else []

    def cell(stock: dict, col: str) -> str:
        """Value for logical column `col`, undoing the finviz row shift."""
        if not shifted:
            return stock[col]
        vals = list(stock.values())
        j = keys.index(col) + 1
        return vals[j] if j < len(vals) else stock[col]

    tickers: list[str] = []
    for stock in rows:
        t = cell(stock, "Ticker")
        tickers.append(t)
        if capture_caps is not None:
            try:
                capture_caps[t] = parse_number(cell(stock, "Market Cap"))
            except (KeyError, ValueError):
                pass
    return tickers


def parse_number(value: str) -> float:
    """Parse a finviz number string like '6.96M', '1.23B', '500K', or '5,366,687'."""
    value = value.strip().replace(",", "")
    suffixes = {"K": 1e3, "M": 1e6, "B": 1e9}
    if value and value[-1] in suffixes:
        return float(value[:-1]) * suffixes[value[-1]]
    return float(value)


def filter_shorts(
    filters: list[str],
    signal: str | None,
    perf_large_cap: float,
    perf_mid_cap: float,
    perf_small_cap: float,
    min_dollar_volume: float,
    min_consecutive_up_days: int,
    min_adr_percent: float = 0,
    adr_days: int = 20,
    futu_cfg: dict | None = None,
    rs_table: dict[str, int] | None = None,
    min_rs_percentile: int = 0,
    rs_table_3m: "pd.DataFrame | None" = None,
    min_rs_percentile_3m: int = 0,
) -> tuple[int, list[str]]:
    """Run shorts pipeline: finviz Ownership → single yfinance download →
    performance / dollar-volume / consecutive-up-days filters.
    Returns (total_found, filtered_tickers)."""
    # Go through run_screener so the finviz>=2.0.0 row-shift correction
    # (_finviz_row_shift) applies here too — reading stock["Ticker"] /
    # stock["Market Cap"] raw silently emptied Shorts from 2026-07 to 2026-09.
    market_caps: dict[str, float] = {}
    screened = run_screener(filters, signal, capture_caps=market_caps)
    total = len(screened)
    # Rows whose Market Cap failed to parse have no cap for the tiered
    # performance threshold below — drop them, as before.
    tickers = [t for t in screened if t in market_caps]

    if not tickers:
        return total, []

    if min_rs_percentile > 0:
        kept = filter_by_rs(tickers, rs_table, min_rs_percentile, "  [Shorts]")
        kept_set = set(kept)
        market_caps = {t: c for t, c in market_caps.items() if t in kept_set}
        tickers = kept
        if not tickers:
            return total, []

    if min_rs_percentile_3m > 0 and rs_table_3m is not None and tickers:
        import us_rs_3m
        kept = us_rs_3m.filter_by_rs(tickers, rs_table_3m, min_rs_percentile_3m)
        kept_set = set(kept)
        market_caps = {t: c for t, c in market_caps.items() if t in kept_set}
        dropped = len(tickers) - len(kept)
        logger.info(
            f"  [Shorts] {len(kept)} after RS_3M >= {min_rs_percentile_3m} "
            f"(dropped {dropped})"
        )
        tickers = kept
        if not tickers:
            return total, []

    # Prefer Futu snapshot's total_market_val (real-time, USD) over Finviz's
    # coarse "6.96M" / "1.23B" string. Fall back to the Finviz cap per-ticker
    # for any names Futu doesn't return.
    if futu_cfg and futu_cfg.get("enabled"):
        futu_caps = get_market_caps_futu(
            tickers, market="US",
            host=futu_cfg.get("host", "127.0.0.1"),
            port=futu_cfg.get("port", 11111),
        )
        if futu_caps is not None:
            covered = sum(1 for t in tickers if t in futu_caps)
            for t in tickers:
                if t in futu_caps:
                    market_caps[t] = futu_caps[t]
            logger.info(
                f"  market caps: {covered}/{len(tickers)} from Futu "
                f"(rest from Finviz)"
            )

    # Single yfinance download — shared by all three filters
    data = _yf_download_with_retry(
        tickers, period="2mo", progress=False, group_by="ticker", threads=False
    )

    now_et = datetime.now(ZoneInfo("America/New_York"))
    market_open = 9 <= now_et.hour < 16 and now_et.weekday() < 5
    today_et = now_et.date()
    if market_open:
        logger.info("  US market still open, excluding today's incomplete data")

    single = _is_flat_frame(data)

    # 1. Performance filter (cap-conditional): gain over the last 10 / 15 /
    # 20 trading days (2 / 3 / 4 weeks), i.e. latest close vs the close that
    # many sessions earlier.
    perf_sessions = [10, 15, 20]
    passed: set[str] = set()
    for trading_days in perf_sessions:
        week_hits = 0
        for ticker in tickers:
            if ticker in passed:
                continue
            try:
                if single:
                    closes = data["Close"].dropna()
                else:
                    closes = data[ticker]["Close"].dropna()
                closes = _trim_today(closes, market_open, today_et)

                if len(closes) < trading_days + 1:
                    continue

                base = closes.iloc[-(trading_days + 1)]
                perf = (closes.iloc[-1] - base) / base * 100
                cap = market_caps[ticker]

                if cap >= 10e9:
                    threshold = perf_large_cap
                elif cap >= 2e9:
                    threshold = perf_mid_cap
                else:
                    threshold = perf_small_cap

                if perf >= threshold:
                    passed.add(ticker)
                    week_hits += 1
            except (KeyError, ValueError, ZeroDivisionError):
                continue
        logger.info(f"  {trading_days}-session window: {week_hits} new hits")

    perf_passed = list(passed)
    logger.info(f"  {len(perf_passed)} after performance filter (10/15/20 sessions combined)")

    # 2. Dollar volume filter (uses same data)
    if min_dollar_volume > 0 and perf_passed:
        dv_passed = _filter_dollar_volume_from_data(
            perf_passed, data, min_dollar_volume, market_open, today_et, single
        )
        logger.info(f"  {len(dv_passed)} after dollar volume filter (20-day avg)")
    else:
        dv_passed = perf_passed

    # 3. ADR% filter (uses same data)
    if min_adr_percent > 0 and dv_passed:
        dv_passed = _filter_adr_percent(
            dv_passed, data, min_adr_percent, adr_days, today_et,
            market_open=market_open, single=single,
        )
        logger.info(f"  {len(dv_passed)} after ADR% filter (>= {min_adr_percent}%, {adr_days}d)")

    # 4. Consecutive up days filter (uses same data)
    if min_consecutive_up_days > 0 and dv_passed:
        final = _filter_consecutive_up_days_from_data(
            dv_passed, data, min_consecutive_up_days, market_open, today_et, single
        )
        logger.info(f"  {len(final)} after consecutive up days filter (>= {min_consecutive_up_days})")
    else:
        final = dv_passed

    return total, final


def _gap_cache_dir(gap_cfg: dict, output_dir: Path) -> Path | None:
    """State dir for the morning-gap daily-bar cache, or None when
    ``cache_daily_bars = false`` (key unset = on)."""
    return Path(output_dir) / "state" if gap_cfg.get("cache_daily_bars", True) else None


def _gap_daily_bars(tickers: list[str], cache_dir: Path | None, market: str, today):
    """1y of daily bars for a morning-gap scan — needed for SMA200 (≥ 200
    sessions); dollar volume, ADR% and the 20-day average volume read the
    trailing 20-30 bars. With ``cache_dir`` each ticker is downloaded once a
    day (``gap_bars_cache``); without it, every scan downloads, as before."""
    def download(names):
        return _yf_download_with_retry(
            names, period="1y", interval="1d", progress=False,
            group_by="ticker", threads=False,
        )
    path = gap_bars_cache.cache_path(cache_dir, market, today) if cache_dir else None
    return gap_bars_cache.daily_bars(tickers, path, today, download)


def run_morning_gap(
    config: dict, futu_cfg: dict | None = None, cache_dir: Path | None = None,
) -> tuple[int, list[str]]:
    """Run the morning-gap scan. Negative offset = pre-market (skips
    intraday cumulative-volume filter); positive offset = post-open.
    ``cache_dir`` = state dir of the per-day daily-bar cache (None = off).
    Returns (offset, tickers), or (None, []) if outside scan window."""
    scan_offsets = config.get("scan_offsets", _US_GAP_DEFAULT_OFFSETS)
    tolerance = config.get("offset_tolerance_minutes", 2)
    offset = _get_et_scan_offset(scan_offsets, tolerance)
    if offset is None:
        logger.info("[Morning Gap] Not in scan window, exiting")
        return None, []

    sign = "+" if offset >= 0 else ""
    logger.info(f"[Morning Gap] Running for offset {sign}{offset}min")

    # Phase 1: Futu snapshot-based discovery. Replaces Finviz screener +
    # ta_topgainers signal — that signal does not actually surface today's
    # pre-market gappers (it ranks by recent regular-session perf), so big
    # earnings gappers like TWLO 2026-05-01 +19.5% pre-market never entered
    # the candidate set. We now scan NASDAQ/NYSE/AMEX directly via Futu's
    # bulk snapshot and filter by pre_change_rate / change_rate at the source.
    futu_host = (futu_cfg or {}).get("host", "127.0.0.1")
    futu_port = (futu_cfg or {}).get("port", 11111)
    # 盘前门槛独立于盘后 (min_gap_percent_pre)，不设则沿用 min_gap_percent。
    pre_market = offset < 0
    min_gap_pct = config.get("min_gap_percent", 3.0)
    if pre_market:
        min_gap_pct = config.get("min_gap_percent_pre", min_gap_pct)
    discovery = discover_morning_gap_candidates(
        min_gap_pct=min_gap_pct,
        min_market_cap=config.get("min_market_cap", 300_000_000),
        min_price=config.get("min_price", 10.0),
        pre_market=pre_market,
        exchanges=config.get(
            "exchanges", ["US_NASDAQ", "US_NYSE", "US_AMEX"]
        ),
        host=futu_host,
        port=futu_port,
    )
    if discovery is None:
        logger.warning(
            "[Morning Gap] Futu discovery failed (OpenD unreachable or API error), "
            "skipping run"
        )
        return offset, []
    quotes = discovery
    tickers = list(quotes)
    logger.info(f"  Found {len(tickers)} tickers from Futu snapshot discovery")
    if not tickers:
        return offset, []

    # Phase 2: 1y daily data — used by dollar-volume / ADR% / SMA / avg-vol
    # filters. The 1y window is required for SMA200 (needs >=200 trading days);
    # the shorter-window filters (dollar volume, ADR%, avg volume) only need
    # the trailing 20-30 bars and ignore the rest.
    # These bars are completed sessions only, fixed before the open, so each
    # ticker is downloaded once a day (gap_bars_cache; cache_dir None = off).
    now_et = datetime.now(ZoneInfo("America/New_York"))
    market_open = True  # always trim today's partial bar (pre- or post-open)
    today_et = now_et.date()
    daily_data = _gap_daily_bars(tickers, cache_dir, "US", today_et)
    if daily_data is None or daily_data.empty:
        logger.warning("  Daily yfinance download failed, exiting")
        return offset, []

    single = _is_flat_frame(daily_data)  # frame shape, not survivor count

    # Phase 3: Dollar volume filter. A gap above
    # `dollar_volume_bypass_gap_percent` relaxes the floor to
    # `dollar_volume_bypass_min` — the figure is built from the bars before
    # the gap, so a thin name's breakout day can never lift it (MBX
    # 2026-12-09). Keys unset = no bypass.
    min_dv = config.get("min_dollar_volume", 0)
    if min_dv > 0:
        dv_bypass_pct = config.get("dollar_volume_bypass_gap_percent", 0)
        dv_bypass_min = config.get("dollar_volume_bypass_min", 0)
        tickers = _filter_dollar_volume_from_data(
            tickers, daily_data, min_dv, market_open, today_et, single,
            gaps={t: q.gap for t, q in quotes.items()},
            bypass_gap_pct=dv_bypass_pct, bypass_min=dv_bypass_min,
        )
        logger.info(
            f"  {len(tickers)} after dollar volume filter (>= ${min_dv:,.0f}"
            + (
                f", floor ${dv_bypass_min:,.0f} at gap>={dv_bypass_pct}%"
                if dv_bypass_pct else ""
            )
            + ")"
        )
    if not tickers:
        return offset, []

    # Phase 3b: ADR% filter (replaces dropped Finviz beta filter). A gap above
    # `adr_bypass_gap_percent` relaxes the floor to `adr_bypass_min_percent`
    # — otherwise a low-ADR large cap's earnings gap can never alert.
    min_adr = config.get("min_adr_percent", 0)
    if min_adr > 0:
        adr_days = config.get("adr_days", 20)
        adr_bypass_pct = config.get("adr_bypass_gap_percent", 0)
        adr_bypass_min = config.get("adr_bypass_min_percent", 0)
        tickers = _filter_adr_percent(
            tickers, daily_data, min_adr, adr_days, today_et,
            gaps={t: q.gap for t, q in quotes.items()},
            bypass_gap_pct=adr_bypass_pct, bypass_min_pct=adr_bypass_min,
        single=single,
        )
        logger.info(
            f"  {len(tickers)} after ADR% filter (>= {min_adr}%, {adr_days}d, "
            f"floor {adr_bypass_min}% at gap>={adr_bypass_pct}%)"
        )
    if not tickers:
        return offset, []

    # Phase 3c: SMA50/SMA200 trend gate (replaces Finviz ta_sma50_pa / ta_sma200_pa).
    # Compared against the pre-market / live price rather than yesterday's close —
    # a reversal's first day is by definition the day it has not yet reclaimed its
    # averages, and that gap bar is exactly what `_trim_today` removes. A gap above
    # `sma_bypass_gap_percent` waives SMA50 only; SMA200 is never waived.
    use_live = config.get("sma_use_live_price", True)
    bypass_pct = config.get("sma_bypass_gap_percent", 0)
    tickers = _filter_sma_trend(
        tickers, daily_data, today_et,
        live_prices={t: q.price for t, q in quotes.items()} if use_live else None,
        gaps={t: q.gap for t, q in quotes.items()},
        bypass_gap_pct=bypass_pct,
    )
    logger.info(
        f"  {len(tickers)} after SMA50/SMA200 trend filter "
        f"(basis={'live' if use_live else 'prev close'}, "
        f"SMA50 bypass at gap>={bypass_pct}%)"
    )
    if not tickers:
        return offset, []

    # Phase 3d: 20-day average volume gate (replaces Finviz sh_avgvol_o500).
    min_avg_vol = config.get("min_avg_volume", 500_000)
    avg_days = config.get("avg_volume_days", 20)
    tickers = _filter_avg_volume(
        tickers, daily_data, min_avg_vol, avg_days, today_et, single=single,
    )
    logger.info(
        f"  {len(tickers)} after 20d avg volume filter (>= {min_avg_vol:,.0f})"
    )
    if not tickers:
        return offset, []

    # Pre-market path: discovery already enforced pre_change_rate >= min_gap_pct
    # from the same Futu snapshot, so no re-validation is needed. Skip the
    # cumulative volume gate (no accumulated session volume yet pre-open).
    # Phase 3e (pre-market only): pre-market volume must be a meaningful
    # fraction of the 20d average — a 5% gap printed on a few hundred shares
    # (NVT / WIX 2026-09-11: pre_price above the whole day's range, opened
    # +1.7% / -0.1%) is noise, not a gap. `min_pre_volume_ratio = 0` disables.
    # `pre_volume_bypass_gap_percent` relaxes the ratio to
    # `pre_volume_bypass_ratio` for big gappers (RNG 2026-10-23: +12% on
    # earnings, 2.2% of avg traded pre-market, dropped three times).
    if offset < 0:
        pre_vol_ratio = config.get("min_pre_volume_ratio", 0.05)
        pre_vol_bypass_pct = config.get("pre_volume_bypass_gap_percent", 0)
        pre_vol_bypass_ratio = config.get("pre_volume_bypass_ratio", 0)
        tickers = _filter_pre_market_volume(
            tickers, daily_data, quotes, pre_vol_ratio, avg_days, today_et,
            single=single,
            bypass_gap_pct=pre_vol_bypass_pct,
            bypass_ratio=pre_vol_bypass_ratio,
        )
        logger.info(
            f"  {len(tickers)} after pre-market volume filter "
            f"(pre_volume >= {pre_vol_ratio:.0%} x {avg_days}d avg, "
            f"{pre_vol_bypass_ratio:.0%} at gap>={pre_vol_bypass_pct}%)"
        )
        return offset, tickers

    # Phase 4: Compute 20-day avg daily volume per ticker
    avg_days = config.get("avg_volume_days", 20)
    avg_daily_volumes: dict[str, float] = {}
    for ticker in tickers:
        try:
            if single:
                volumes = daily_data["Volume"].dropna()
            else:
                volumes = daily_data[ticker]["Volume"].dropna()
            volumes = _trim_today(volumes, market_open, today_et)
            if len(volumes) < avg_days:
                continue
            avg_daily_volumes[ticker] = float(volumes.iloc[-avg_days:].mean())
        except (KeyError, TypeError):
            continue

    tickers = [t for t in tickers if t in avg_daily_volumes]
    logger.info(f"  {len(tickers)} have sufficient 20-day daily volume data")
    if not tickers:
        return offset, []

    # Phase 5: Cumulative volume filter — prefer Futu snapshot's RTH `volume`
    # field (one call, real-time, no per-ticker yfinance flakiness — the
    # yfinance 1m path was dropping 4/4 candidates with "failed to process"
    # errors in past runs). Fall back to yfinance 1m bars when OpenD is
    # unreachable or the snapshot call errors.
    # The bar is `cumulative_volume_pace` × an even share of an average day
    # for the minutes since the open (2.0 → 2.6% at +5, 15.4% at +30), not a
    # full average day at every offset (→ decisions 2026-12-18).
    cum_ratio = _cumulative_volume_ratio(
        config.get("cumulative_volume_pace"), offset, _US_SESSION_MINUTES)
    final = None
    if futu_cfg and futu_cfg.get("enabled"):
        final = intraday_cumulative_volume_futu(
            tickers, avg_daily_volumes,
            host=futu_cfg.get("host", "127.0.0.1"),
            port=futu_cfg.get("port", 11111),
            min_ratio=cum_ratio,
        )
    if final is not None:
        logger.info(
            f"  {len(final)} after intraday cumulative volume filter "
            f"(Futu, offset={offset}m, >= {cum_ratio:.1%} x {avg_days}d avg)"
        )
    else:
        intraday_data = _yf_download_with_retry(
            tickers, period="1d", interval="1m", progress=False,
            group_by="ticker", threads=False,
        )
        if intraday_data is None or intraday_data.empty:
            logger.warning("  Intraday yfinance download failed, exiting")
            return offset, []
        final = _filter_intraday_cumulative_volume(
            tickers, intraday_data, avg_daily_volumes, offset, min_ratio=cum_ratio
        )
        logger.info(
            f"  {len(final)} after intraday cumulative volume filter "
            f"(yfinance, offset={offset}m, >= {cum_ratio:.1%} x {avg_days}d avg)"
        )

    return offset, final


def _match_scan_offset(
    minutes_since_open: float, scan_offsets: list[int], tolerance_minutes: int
) -> int | None:
    """The scan slot a run at ``minutes_since_open`` belongs to, or None.

    A run belongs to the **latest slot at or before the clock** when that slot
    is at most ``tolerance_minutes`` old: launchd never fires early, and the
    run path reads the clock ~25s after the fire (process start + the 20s
    network settle), so with the +1 / +2 slots "nearest" would hand a +1 scan
    launched a few seconds late to +2 (2026-12-18). A run that starts a
    little early (a manual run) still matches the nearest slot within the
    tolerance. On a grid wider than twice the tolerance the two rules agree."""
    if not scan_offsets:
        return None
    started = [o for o in scan_offsets if o <= minutes_since_open]
    if started and minutes_since_open - max(started) <= tolerance_minutes:
        return max(started)
    best = min(scan_offsets, key=lambda o: abs(o - minutes_since_open))
    if abs(best - minutes_since_open) <= tolerance_minutes:
        return best
    return None


def _get_hkt_scan_offset(
    scan_offsets: list[int], tolerance_minutes: int
) -> int | None:
    """HK equivalent of `_get_et_scan_offset`. Offset is minutes relative to
    9:30 HKT (market open). HK has a 12:00–13:00 lunch break, but morning-gap
    only schedules positive offsets up to +30 (+60 before 2026-12-23), so the
    lunch break is not a concern. Returns None if outside any window or weekend."""
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    if now_hk.weekday() >= 5:
        return None
    market_open_hk = now_hk.replace(hour=9, minute=30, second=0, microsecond=0)
    minutes_since_open = (now_hk - market_open_hk).total_seconds() / 60
    return _match_scan_offset(minutes_since_open, scan_offsets, tolerance_minutes)


def run_hk_morning_gap(
    config: dict, futu_cfg: dict | None = None, cache_dir: Path | None = None,
) -> tuple[int | None, list[str]]:
    """Run the HK morning-gap scan (post-open only).

    HK does not expose pre-auction fields via Futu snapshot, so there is no
    pre-market phase here. Scan offsets are positive minutes after 9:30 HKT
    market open (+1/+2/+5/+10/+15/+20/+30 since 2026-12-23; `scan_offsets`).

    Returns (offset, tickers_in_yfinance_format), or (None, []) if outside
    any scan window. Tickers are e.g. `["0700.HK", "1810.HK"]` — the caller
    converts to TradingView `HKEX:N` before writing.
    """
    scan_offsets = config.get("scan_offsets", _HK_GAP_DEFAULT_OFFSETS)
    tolerance = config.get("offset_tolerance_minutes", 2)
    offset = _get_hkt_scan_offset(scan_offsets, tolerance)
    if offset is None:
        logger.info("[HK Morning Gap] Not in scan window, exiting")
        return None, []

    logger.info(f"[HK Morning Gap] Running for offset +{offset}min")

    # Phase 1: Futu HK snapshot-based discovery — cap / price / gap.
    # Discovery returns yfinance-format tickers (e.g. "0700.HK").
    futu_host = (futu_cfg or {}).get("host", "127.0.0.1")
    futu_port = (futu_cfg or {}).get("port", 11111)
    discovery = discover_hk_morning_gap_candidates(
        min_gap_pct=config.get("min_gap_percent", 3.0),
        min_market_cap=config.get("min_market_cap", 300_000_000),
        min_price=config.get("min_price", 50.0),
        exchanges=config.get("exchanges", ["HK_MAINBOARD"]),
        host=futu_host,
        port=futu_port,
    )
    if discovery is None:
        logger.warning(
            "[HK Morning Gap] Futu discovery failed (OpenD unreachable or "
            "API error), skipping run"
        )
        return offset, []
    quotes = discovery
    tickers = list(quotes)
    logger.info(f"  Found {len(tickers)} tickers from Futu HK snapshot discovery")
    if not tickers:
        return offset, []

    # Phase 2: yfinance daily for 1y (needed for SMA200) — also feeds the
    # dollar-volume / ADR% / avg-vol filters which look at the trailing
    # ~20-30 bars.
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    market_open = True  # always trim today's partial bar
    today_hk = now_hk.date()
    daily_data = _gap_daily_bars(tickers, cache_dir, "HK", today_hk)
    if daily_data is None or daily_data.empty:
        logger.warning("  Daily yfinance download failed, exiting")
        return offset, []

    single = _is_flat_frame(daily_data)  # frame shape, not survivor count

    # Phase 3: Dollar volume filter (HK$100M default — matches long-side baseline)
    min_dv = config.get("min_dollar_volume", 0)
    if min_dv > 0:
        tickers = _filter_dollar_volume_from_data(
            tickers, daily_data, min_dv, market_open, today_hk, single
        )
        logger.info(f"  {len(tickers)} after dollar volume filter (>= HK${min_dv:,.0f})")
    if not tickers:
        return offset, []

    # Phase 3b: ADR% filter — same big-gap floor relaxation as US.
    min_adr = config.get("min_adr_percent", 0)
    if min_adr > 0:
        adr_days = config.get("adr_days", 20)
        adr_bypass_pct = config.get("adr_bypass_gap_percent", 0)
        adr_bypass_min = config.get("adr_bypass_min_percent", 0)
        tickers = _filter_adr_percent(
            tickers, daily_data, min_adr, adr_days, today_hk,
            gaps={t: q.gap for t, q in quotes.items()},
            bypass_gap_pct=adr_bypass_pct, bypass_min_pct=adr_bypass_min,
        single=single,
        )
        logger.info(
            f"  {len(tickers)} after ADR% filter (>= {min_adr}%, {adr_days}d, "
            f"floor {adr_bypass_min}% at gap>={adr_bypass_pct}%)"
        )
    if not tickers:
        return offset, []

    # Phase 3c: SMA50/SMA200 trend gate — same live-price basis and SMA50 gap
    # bypass as US. HK is post-open only, so the basis is always `last_price`.
    use_live = config.get("sma_use_live_price", True)
    bypass_pct = config.get("sma_bypass_gap_percent", 0)
    tickers = _filter_sma_trend(
        tickers, daily_data, today_hk,
        live_prices={t: q.price for t, q in quotes.items()} if use_live else None,
        gaps={t: q.gap for t, q in quotes.items()},
        bypass_gap_pct=bypass_pct,
    )
    logger.info(
        f"  {len(tickers)} after SMA50/SMA200 trend filter "
        f"(basis={'live' if use_live else 'prev close'}, "
        f"SMA50 bypass at gap>={bypass_pct}%)"
    )
    if not tickers:
        return offset, []

    # Phase 3d: 20-day average volume gate (1M shares/day default)
    min_avg_vol = config.get("min_avg_volume", 1_000_000)
    avg_days = config.get("avg_volume_days", 20)
    tickers = _filter_avg_volume(
        tickers, daily_data, min_avg_vol, avg_days, today_hk, single=single,
    )
    logger.info(
        f"  {len(tickers)} after 20d avg volume filter (>= {min_avg_vol:,.0f} shares)"
    )
    if not tickers:
        return offset, []

    # Phase 4: Compute 20-day avg daily volume per ticker for the cumulative gate
    avg_daily_volumes: dict[str, float] = {}
    for ticker in tickers:
        try:
            if single:
                volumes = daily_data["Volume"].dropna()
            else:
                volumes = daily_data[ticker]["Volume"].dropna()
            volumes = _trim_today(volumes, market_open, today_hk)
            if len(volumes) < avg_days:
                continue
            avg_daily_volumes[ticker] = float(volumes.iloc[-avg_days:].mean())
        except (KeyError, TypeError):
            continue

    tickers = [t for t in tickers if t in avg_daily_volumes]
    logger.info(f"  {len(tickers)} have sufficient 20-day daily volume data")
    if not tickers:
        return offset, []

    # Phase 5: Cumulative-volume gate via Futu HK snapshot. No yfinance 1m
    # fallback — HK 1m yfinance data is unreliable, and discovery already
    # requires OpenD anyway, so a single source of truth keeps it simple.
    cum_ratio = _cumulative_volume_ratio(
        config.get("cumulative_volume_pace"), offset, _HK_SESSION_MINUTES)
    final = intraday_cumulative_volume_futu(
        tickers, avg_daily_volumes,
        host=futu_host, port=futu_port, market="HK",
        min_ratio=cum_ratio,
    )
    if final is None:
        logger.warning(
            "  Futu cumulative-volume gate failed — emitting pre-gate list"
        )
        return offset, tickers
    logger.info(
        f"  {len(final)} after intraday cumulative volume filter "
        f"(Futu HK, offset={offset}m, >= {cum_ratio:.1%} x {avg_days}d avg)"
    )
    return offset, final


def filter_consecutive_up_days(tickers: list[str], min_days: int) -> list[str]:
    """Filter tickers to those with >= min_days consecutive up days.
    Uses yfinance to fetch recent daily close prices."""
    if not tickers:
        return []

    data = _flatten_single_ticker_frame(
        yf.download(tickers, period="1mo", progress=False, group_by="ticker"), tickers
    )
    result = []

    # If US market is still open, today's data is incomplete — exclude it
    now_et = datetime.now(ZoneInfo("America/New_York"))
    market_open = 9 <= now_et.hour < 16 and now_et.weekday() < 5
    if market_open:
        logger.info("  US market still open, excluding today's incomplete data")

    for ticker in tickers:
        try:
            if _is_flat_frame(data):
                closes = data["Close"].dropna()
            else:
                closes = data[ticker]["Close"].dropna()

            if market_open and len(closes) > 0 and closes.index[-1].date() == now_et.date():
                closes = closes.iloc[:-1]

            if len(closes) < 2:
                logger.warning(f"  yfinance: no data for {ticker}, keeping it")
                result.append(ticker)
                continue

            consecutive = 0
            for i in range(len(closes) - 1, 0, -1):
                if closes.iloc[i] > closes.iloc[i - 1]:
                    consecutive += 1
                else:
                    break

            if consecutive >= min_days:
                result.append(ticker)
        except (KeyError, TypeError):
            logger.warning(f"  yfinance: failed to process {ticker}, keeping it")
            result.append(ticker)

    return result


def _filter_consecutive_up_days_from_data(
    tickers: list[str],
    data,
    min_days: int,
    market_open: bool,
    today_date,
    single: bool,
) -> list[str]:
    """Filter tickers to those with >= min_days consecutive up days,
    using a pre-downloaded yfinance DataFrame.
    Strict: tickers with no data are dropped."""
    if not tickers:
        return []

    result = []
    for ticker in tickers:
        try:
            if single:
                closes = data["Close"].dropna()
            else:
                closes = data[ticker]["Close"].dropna()
            closes = _trim_today(closes, market_open, today_date)

            if len(closes) < 2:
                logger.warning(f"  yfinance: no data for {ticker}, dropping")
                continue

            consecutive = 0
            for i in range(len(closes) - 1, 0, -1):
                if closes.iloc[i] > closes.iloc[i - 1]:
                    consecutive += 1
                else:
                    break

            if consecutive >= min_days:
                result.append(ticker)
        except (KeyError, TypeError):
            logger.warning(f"  yfinance: failed to process {ticker}, dropping")

    return result


def filter_dollar_volume_and_adr_yf(
    tickers: list[str],
    min_dollar_volume: float,
    min_adr_percent: float,
    adr_days: int = 20,
    dv_days: int = 20,
    ipo_drops: set[str] | None = None,
    adr_bypass_gap_pct: float | None = None,
    adr_bypass_min_pct: float | None = None,
    batch: "tuple[pd.DataFrame | None, bool] | None" = None,
) -> list[str]:
    """Apply dollar-volume and ADR% filters via a single yfinance download.
    ``batch`` = a prefetched ``_download_daily_batch`` result (shared with
    `filter_relative_volume` by the Longs loop) — skips the download.
    Either filter is skipped when its threshold is 0. Strict: tickers with
    insufficient data are dropped. If `ipo_drops` is provided, tickers
    dropped due to missing/insufficient yfinance history are recorded there
    (likely IPOs).

    `adr_bypass_gap_pct` / `adr_bypass_min_pct` (per-group `[[longs]]` knobs,
    both unset = off): a ticker whose latest completed bar gapped
    >= `adr_bypass_gap_pct` is judged against the relaxed floor — CRM
    2026-08-27 gapped +11.9% on earnings with ADR% 3.74 and was dropped."""
    if not tickers:
        return []

    data, degraded = batch if batch is not None else _download_daily_batch(
        tickers, period="2mo", min_rows=max(adr_days, dv_days)
    )
    if data is None or data.empty:
        return []
    if degraded:
        ipo_drops = None  # unreliable batch: its drops say nothing about IPO status
    now_et = datetime.now(ZoneInfo("America/New_York"))
    market_open = 9 <= now_et.hour < 16 and now_et.weekday() < 5
    today_et = now_et.date()
    single = _is_flat_frame(data)

    if min_dollar_volume > 0:
        tickers = _filter_dollar_volume_from_data(
            tickers, data, min_dollar_volume, market_open, today_et, single,
            days=dv_days, ipo_drops=ipo_drops,
        )
    if not tickers:
        return []

    if min_adr_percent > 0:
        gaps = (
            _daily_gaps(tickers, data, market_open, today_et, single)
            if adr_bypass_gap_pct
            else None
        )
        tickers = _filter_adr_percent(
            tickers, data, min_adr_percent, adr_days, today_et,
            market_open=market_open, single=single, ipo_drops=ipo_drops,
            gaps=gaps,
            bypass_gap_pct=adr_bypass_gap_pct, bypass_min_pct=adr_bypass_min_pct,
        )

    return tickers


def _daily_gaps(
    tickers: list[str],
    data,
    market_open: bool,
    today_date,
    single: bool,
) -> dict[str, float]:
    """Opening gap % of each ticker's latest completed daily bar: that bar's
    Open vs the prior bar's Close. Same trimming basis as ADR%. Tickers
    without two usable bars are omitted (→ strict ADR% floor)."""
    gaps: dict[str, float] = {}
    for ticker in tickers:
        try:
            frame = data if single else data[ticker]
            bars = frame[["Open", "Close"]].dropna()
            bars = _trim_today(bars, market_open, today_date)
            if len(bars) < 2:
                continue
            prev_close = float(bars["Close"].iloc[-2])
            gaps[ticker] = (float(bars["Open"].iloc[-1]) - prev_close) / prev_close * 100
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    return gaps


def _filter_dollar_volume_from_data(
    tickers: list[str],
    data,
    min_dollar_volume: float,
    market_open: bool,
    today_date,
    single: bool | None = None,
    days: int = 20,
    ipo_drops: set[str] | None = None,
    gaps: dict[str, float] | None = None,
    bypass_gap_pct: float | None = None,
    bypass_min: float | None = None,
) -> list[str]:
    """Filter tickers by dollar volume using a pre-downloaded yfinance DataFrame.
    Dollar volume = latest close price * N-day average volume.
    Strict: tickers with insufficient data are dropped. When `ipo_drops` is
    given, tickers dropped for missing/insufficient yfinance history are
    recorded there.

    Big-gap bypass (US morning-gap only; same shape as the ADR% knob): a
    ticker whose live gap (from `gaps`) is >= `bypass_gap_pct` (> 0) is
    judged against the relaxed `bypass_min` floor instead of
    `min_dollar_volume`; `bypass_min` 0 waives the gate for it. Intraday the
    figure is prior close x the average of the bars BEFORE the gap, so a
    thinly traded name's breakout day can never move it (MBX 2026-12-09:
    $27.9M at every scan, +64% on 7.76M shares by the close). Every other
    call site passes none of the three and is unaffected."""
    if not tickers:
        return []
    if single is None:
        single = _is_flat_frame(data)

    result = []
    for ticker in tickers:
        try:
            closes, volumes = _get_closes_volumes(data, ticker, single)
            closes = _trim_today(closes, market_open, today_date)
            volumes = _trim_today(volumes, market_open, today_date)

            if len(volumes) < days or len(closes) < 1:
                logger.warning(f"  yfinance: insufficient data for {ticker}, dropping")
                if ipo_drops is not None:
                    ipo_drops.add(ticker)
                continue

            price = closes.iloc[-1]
            avg_vol = volumes.iloc[-days:].mean()
            dollar_vol = price * avg_vol

            gap = gaps.get(ticker) if gaps else None
            bypassed = (
                bypass_gap_pct is not None
                and bypass_gap_pct > 0
                and bypass_min is not None
                and gap is not None
                and gap >= bypass_gap_pct
            )
            floor = bypass_min if bypassed else min_dollar_volume
            if dollar_vol >= floor:
                if bypassed and dollar_vol < min_dollar_volume:
                    logger.info(
                        f"  {ticker}: dollar volume ${dollar_vol:,.0f} < "
                        f"${min_dollar_volume:,.0f} but gap {gap:.1f}% >= "
                        f"{bypass_gap_pct}%, floor relaxed to "
                        f"${bypass_min:,.0f}, keeping"
                    )
                result.append(ticker)
        except (KeyError, TypeError):
            logger.warning(f"  yfinance: failed to process {ticker}, dropping")
            if ipo_drops is not None:
                ipo_drops.add(ticker)

    return result


# Retained one release as a fallback after morning-gap discovery moved to
# the Futu snapshot path. Safe to remove once Futu-discovery has proven
# stable in production (re-evaluate after 2026-06-01).
def _filter_pre_market_gap(
    tickers: list[str],
    daily_data,
    min_gap_pct: float,
    today_date,
) -> list[str]:
    """Revalidate pre-market gap via yfinance. Pulls 1m bars with prepost=True,
    compares the latest pre-market close to yesterday's daily close, and keeps
    only tickers whose actual pre-market gap >= min_gap_pct. Strict: tickers
    with no pre-market trades or no prev-close data are dropped. If the
    yfinance fetch fails entirely, the filter is skipped (returns input)."""
    if not tickers:
        return []

    pm_data = _yf_download_with_retry(
        tickers, period="1d", interval="1m", prepost=True,
        progress=False, group_by="ticker", threads=False,
    )
    if pm_data is None or pm_data.empty:
        logger.warning("  pre-market yfinance download failed, skipping gap revalidation")
        return tickers

    # Both daily_data and pm_data come from yf.download(..., group_by="ticker"),
    # which always yields MultiIndex columns (ticker, field) regardless of count.
    result = []
    for ticker in tickers:
        try:
            closes_daily = daily_data[ticker]["Close"].dropna()
            closes_daily = _trim_today(closes_daily, True, today_date)
            if len(closes_daily) < 1:
                logger.warning(f"  {ticker}: no prev-close data, dropping")
                continue
            prev_close = float(closes_daily.iloc[-1])

            pm_closes = pm_data[ticker]["Close"].dropna()
            if len(pm_closes) < 1:
                logger.info(f"  {ticker}: no pre-market trades yet, dropping")
                continue
            pm_price = float(pm_closes.iloc[-1])

            gap_pct = (pm_price - prev_close) / prev_close * 100
            if gap_pct >= min_gap_pct:
                result.append(ticker)
            else:
                logger.info(
                    f"  {ticker}: pre-market gap {gap_pct:+.2f}% < +{min_gap_pct}%, dropping"
                )
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as e:
            logger.warning(f"  {ticker}: pre-market gap check failed ({e}), dropping")

    return result


def _filter_adr_percent(
    tickers: list[str],
    daily_data,
    min_pct: float,
    days: int,
    today_date,
    market_open: bool = True,
    single: bool | None = None,
    ipo_drops: set[str] | None = None,
    gaps: dict[str, float] | None = None,
    bypass_gap_pct: float | None = None,
    bypass_min_pct: float | None = None,
) -> list[str]:
    """Keep tickers whose ADR% over the last `days` completed daily bars
    is >= min_pct. ADR% = mean((High - Low) / Close) * 100. When
    `market_open` is True, today's partial bar is excluded via _trim_today;
    pass False for EOD runs where today's bar is already complete. Strict:
    tickers with insufficient data are dropped. When `ipo_drops` is given,
    tickers dropped for missing/insufficient yfinance history are recorded
    there (real ADR% < min_pct rejections are NOT recorded — that's a
    legitimate filter, not a data gap).

    Big-gap bypass: a ticker whose gap (from `gaps` — live for morning-gap,
    latest daily bar for EOD Longs groups that opt in) is
    >= `bypass_gap_pct` is judged against the relaxed `bypass_min_pct` floor
    instead of `min_pct` — ADR% is a static 20d property that a
    low-volatility large cap's earnings gap can never move, so the gap itself
    stands in as the volatility evidence. Other EOD call sites pass none of
    the three and are unaffected."""
    if not tickers:
        return []
    if single is None:
        single = _is_flat_frame(daily_data)

    result = []
    for ticker in tickers:
        try:
            if single:
                highs = daily_data["High"].dropna()
                lows = daily_data["Low"].dropna()
                closes = daily_data["Close"].dropna()
            else:
                highs = daily_data[ticker]["High"].dropna()
                lows = daily_data[ticker]["Low"].dropna()
                closes = daily_data[ticker]["Close"].dropna()
            highs = _trim_today(highs, market_open, today_date)
            lows = _trim_today(lows, market_open, today_date)
            closes = _trim_today(closes, market_open, today_date)

            n = min(len(highs), len(lows), len(closes), days)
            if n < days:
                logger.warning(f"  {ticker}: insufficient daily bars for ADR% ({n}<{days}), dropping")
                if ipo_drops is not None:
                    ipo_drops.add(ticker)
                continue

            highs = highs.iloc[-days:]
            lows = lows.iloc[-days:]
            closes = closes.iloc[-days:]
            ranges = (highs.values - lows.values) / closes.values
            adr_pct = float(ranges.mean()) * 100

            gap = gaps.get(ticker) if gaps else None
            bypassed = (
                bypass_gap_pct is not None
                and bypass_gap_pct > 0
                and bypass_min_pct is not None
                and gap is not None
                and gap >= bypass_gap_pct
            )
            floor = bypass_min_pct if bypassed else min_pct
            if adr_pct >= floor:
                if bypassed and adr_pct < min_pct:
                    logger.info(
                        f"  {ticker}: ADR% {adr_pct:.2f}% < {min_pct}% but gap "
                        f"{gap:.1f}% >= {bypass_gap_pct}%, floor relaxed to "
                        f"{bypass_min_pct}%, keeping"
                    )
                result.append(ticker)
            else:
                logger.info(f"  {ticker}: ADR% {adr_pct:.2f}% < {floor}%, dropping")
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as e:
            logger.warning(f"  {ticker}: ADR% check failed ({e}), dropping")
            if ipo_drops is not None:
                ipo_drops.add(ticker)

    return result


def _filter_sma_trend(
    tickers: list[str],
    daily_data,
    today_date,
    sma_short: int = 50,
    sma_long: int = 200,
    market_open: bool = True,
    single: bool | None = None,
    live_prices: dict[str, float] | None = None,
    gaps: dict[str, float] | None = None,
    bypass_gap_pct: float | None = None,
) -> list[str]:
    """Keep tickers trading above both SMA50 and SMA200. Replaces Finviz
    `ta_sma50_pa`/`ta_sma200_pa` for the Futu-discovery path. A ticker with
    fewer than `sma_long` completed bars (a recent IPO) is gated on SMA50
    alone, with no gap bypass; under `sma_short` bars it is dropped.

    The moving averages are always computed from completed bars — a half-formed
    daily bar must never enter a 50/200-day mean. Only the *comparison basis*
    is configurable: pass `live_prices` to compare the pre-market / intraday
    price instead of the last completed close, which is what the trader is
    actually looking at during a morning-gap scan. A ticker absent from
    `live_prices`, or carrying a non-positive value there, falls back to the
    close.

    `bypass_gap_pct` exempts a big gapper from the SMA50 requirement only —
    the SMA200 floor is never waived. This targets the long-term-uptrend /
    mid-term-pullback / event-gap shape without admitting bottom-bounces in
    genuine downtrends. Tickers missing from `gaps` take the strict path.

    With all three new parameters omitted, behavior is identical to the
    pre-2026-08-13 gate.
    """
    if not tickers:
        return []
    if single is None:
        single = _is_flat_frame(daily_data)

    result = []
    for ticker in tickers:
        try:
            if single:
                closes = daily_data["Close"].dropna()
            else:
                closes = daily_data[ticker]["Close"].dropna()
            closes = _trim_today(closes, market_open, today_date)
            if len(closes) < sma_short:
                logger.warning(
                    f"  {ticker}: insufficient daily bars for SMA{sma_short} "
                    f"({len(closes)}<{sma_short}), dropping"
                )
                continue
            # Too young for SMA200 (SPCX 2026-10-21, 90 bars): SMA50 becomes
            # the only floor, so the gap bypass must not waive it.
            has_long = len(closes) >= sma_long
            last_close = float(closes.iloc[-1])
            sma_s = float(closes.iloc[-sma_short:].mean())
            sma_l = float(closes.iloc[-sma_long:].mean()) if has_long else None

            ref, basis = last_close, "close"
            live = (live_prices or {}).get(ticker)
            if live is not None:
                try:
                    live = float(live)
                except (TypeError, ValueError):
                    live = None
                if live is not None and live > 0:
                    ref, basis = live, "live"

            gap = (gaps or {}).get(ticker)
            bypass = (
                has_long
                and bypass_gap_pct is not None
                and bypass_gap_pct > 0
                and gap is not None
                and gap >= bypass_gap_pct
            )

            if not has_long:
                logger.info(
                    f"  {ticker}: only {len(closes)} daily bars (<{sma_long}), "
                    f"no SMA{sma_long} — gating on SMA{sma_short} alone"
                )
            elif ref < sma_l:
                logger.info(
                    f"  {ticker}: {basis} {ref:.2f} below SMA{sma_long}={sma_l:.2f}"
                    f"{' (gap bypass does not waive SMA200)' if bypass else ''}"
                    ", dropping"
                )
                continue
            if ref < sma_s and not bypass:
                logger.info(
                    f"  {ticker}: {basis} {ref:.2f} below SMA{sma_short}={sma_s:.2f}"
                    ", dropping"
                )
                continue
            if ref < sma_s and bypass:
                logger.info(
                    f"  {ticker}: {basis} {ref:.2f} below SMA{sma_short}={sma_s:.2f} "
                    f"but gap {gap:.1f}% >= {bypass_gap_pct}%, SMA{sma_short} waived"
                )
            result.append(ticker)
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"  {ticker}: SMA trend check failed ({e}), dropping")

    return result


def _filter_avg_volume(
    tickers: list[str],
    daily_data,
    min_avg_vol: float,
    days: int,
    today_date,
    market_open: bool = True,
    single: bool | None = None,
) -> list[str]:
    """Keep tickers whose N-day average daily volume is >= min_avg_vol.
    Replaces Finviz `sh_avgvol_o500` for the Futu-discovery path. Strict:
    tickers with fewer than `days` completed bars are dropped."""
    if not tickers:
        return []
    if single is None:
        single = _is_flat_frame(daily_data)

    result = []
    for ticker in tickers:
        try:
            if single:
                volumes = daily_data["Volume"].dropna()
            else:
                volumes = daily_data[ticker]["Volume"].dropna()
            volumes = _trim_today(volumes, market_open, today_date)
            if len(volumes) < days:
                logger.warning(
                    f"  {ticker}: insufficient daily bars for avg vol "
                    f"({len(volumes)}<{days}), dropping"
                )
                continue
            avg = float(volumes.iloc[-days:].mean())
            if avg >= min_avg_vol:
                result.append(ticker)
            else:
                logger.info(
                    f"  {ticker}: 20d avg vol {avg:,.0f} < {min_avg_vol:,.0f}, "
                    f"dropping"
                )
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(f"  {ticker}: avg vol check failed ({e}), dropping")

    return result


def _filter_pre_market_volume(
    tickers: list[str],
    daily_data,
    quotes: dict,
    min_ratio: float,
    days: int,
    today_date,
    single: bool | None = None,
    bypass_gap_pct: float = 0,
    bypass_ratio: float = 0,
) -> list[str]:
    """Keep tickers whose Futu pre-market volume is >= min_ratio x N-day
    average daily volume. Pre-market only (negative offsets).

    A pre_change_rate >= 5% printed on a few hundred shares is a thin-tape
    artifact, not a gap. ``quotes`` is the discovery result
    (``{ticker: GapQuote}``); a quote without ``pre_volume`` is KEPT (nothing
    to judge). ``min_ratio <= 0`` disables the gate. Missing / short daily
    history drops, matching ``_filter_avg_volume`` strictness.

    Big-gap bypass (same shape as the ADR% knob): a quote whose ``gap`` is
    >= ``bypass_gap_pct`` (> 0) is judged against ``bypass_ratio`` instead
    of ``min_ratio``; ``bypass_ratio <= 0`` waives the gate for it entirely.
    RNG 2026-10-23 gapped +12% on earnings with 2.2% of its 20d average
    traded pre-market and was dropped at all three pre-market scans by the
    5% ratio, while a true thin tape (ELAN, 204 shares) sits far below 2%.
    """
    if not tickers:
        return []
    if not min_ratio or min_ratio <= 0:
        return list(tickers)
    if single is None:
        single = _is_flat_frame(daily_data)

    result = []
    for ticker in tickers:
        quote = quotes.get(ticker)
        pre_vol = getattr(quote, "pre_volume", None)
        if pre_vol is None:
            result.append(ticker)
            continue
        ratio = min_ratio
        gap = getattr(quote, "gap", None)
        if bypass_gap_pct and bypass_gap_pct > 0 and gap is not None \
                and float(gap) >= bypass_gap_pct:
            if not bypass_ratio or bypass_ratio <= 0:
                logger.info(
                    f"  {ticker}: gap {float(gap):.1f}% >= {bypass_gap_pct}%, "
                    f"pre-market volume gate waived"
                )
                result.append(ticker)
                continue
            ratio = bypass_ratio
        try:
            if single:
                volumes = daily_data["Volume"].dropna()
            else:
                volumes = daily_data[ticker]["Volume"].dropna()
            volumes = _trim_today(volumes, True, today_date)
            if len(volumes) < days:
                logger.warning(
                    f"  {ticker}: insufficient daily bars for pre-market vol "
                    f"ratio ({len(volumes)}<{days}), dropping"
                )
                continue
            avg = float(volumes.iloc[-days:].mean())
            need = ratio * avg
            if float(pre_vol) >= need:
                result.append(ticker)
            else:
                logger.info(
                    f"  {ticker}: pre-market vol {float(pre_vol):,.0f} < "
                    f"{ratio:.0%} x {days}d avg {avg:,.0f} "
                    f"(need {need:,.0f}), dropping"
                )
        except (KeyError, TypeError, ValueError) as e:
            logger.warning(
                f"  {ticker}: pre-market vol check failed ({e}), dropping"
            )

    return result


_US_SESSION_MINUTES = 390   # 09:30-16:00 ET
_HK_SESSION_MINUTES = 330   # 09:30-12:00 + 13:00-16:00 HKT


def _cumulative_volume_ratio(pace, offset_minutes: int, session_minutes: int) -> float:
    """Share of the 20-day average daily volume a post-open scan asks for:
    ``pace × offset_minutes / session_minutes`` — ``pace`` times what an even
    spread of an average day would have traded by now — capped at 1.0.
    ``pace`` unset (None) → 1.0, the full-day rule every scan used until
    2026-12-18; 0 → 0.0, gate off (→ decisions 2026-12-18)."""
    if pace is None:
        return 1.0
    return max(0.0, min(1.0, float(pace) * offset_minutes / session_minutes))


def _filter_intraday_cumulative_volume(
    tickers: list[str],
    intraday_data,
    avg_daily_volumes: dict[str, float],
    offset_minutes: int,
    min_ratio: float = 1.0,
) -> list[str]:
    """For each ticker, sum the 1-minute volume bars from 9:30 ET up to
    9:30 + offset_minutes ET (exclusive of the +offset bar) and keep
    tickers whose cumulative volume >= ``min_ratio`` × their 20-day average
    daily volume (see ``_cumulative_volume_ratio``).
    Strict: tickers with missing data are dropped."""
    if not tickers:
        return []

    et = ZoneInfo("America/New_York")
    today_et = datetime.now(et).date()
    open_ts = datetime.combine(today_et, datetime.min.time(), tzinfo=et).replace(hour=9, minute=30)
    end_ts = open_ts + timedelta(minutes=offset_minutes)

    single = _is_flat_frame(intraday_data)
    result = []
    for ticker in tickers:
        try:
            if single:
                volumes = intraday_data["Volume"].dropna()
            else:
                volumes = intraday_data[ticker]["Volume"].dropna()

            if len(volumes) == 0:
                logger.warning(f"  yfinance 1m: no data for {ticker}, dropping")
                continue

            # yfinance 1m index is tz-aware in ET (or UTC depending on version).
            # Normalize to ET for comparison.
            idx = volumes.index
            if idx.tz is None:
                idx = idx.tz_localize("America/New_York")
            else:
                idx = idx.tz_convert("America/New_York")
            # Comparing a DatetimeIndex already yields an ndarray: `.values`
            # on it raised AttributeError and every ticker was dropped as
            # "failed to process" (fixed 2026-12-18).
            mask = (idx >= open_ts) & (idx < end_ts)
            cumulative = volumes[mask].sum()

            avg_daily = avg_daily_volumes.get(ticker)
            if avg_daily is None or avg_daily <= 0:
                continue

            if cumulative >= min_ratio * avg_daily:
                result.append(ticker)
        except (KeyError, TypeError, AttributeError):
            logger.warning(f"  yfinance 1m: failed to process {ticker}, dropping")

    return result


def filter_relative_volume(
    tickers: list[str],
    min_rvol: float,
    days: int = 20,
    ipo_drops: set[str] | None = None,
    batch: "tuple[pd.DataFrame | None, bool] | None" = None,
) -> list[str]:
    """Filter tickers by relative volume: latest day's volume / N-day average volume >= min_rvol.
    ``batch`` = a prefetched ``_download_daily_batch`` result — skips the download.
    Uses yfinance to fetch daily volume data.
    Strict: tickers with missing/insufficient data are dropped. When
    `ipo_drops` is given, tickers dropped for missing/insufficient yfinance
    history are recorded there."""
    if not tickers:
        return []

    data, degraded = batch if batch is not None else _download_daily_batch(
        tickers, period="2mo", min_rows=days + 1
    )
    if data is None or data.empty:
        return []
    if degraded:
        ipo_drops = None  # unreliable batch: its drops say nothing about IPO status
    result = []

    now_et = datetime.now(ZoneInfo("America/New_York"))
    market_open = 9 <= now_et.hour < 16 and now_et.weekday() < 5

    for ticker in tickers:
        try:
            if _is_flat_frame(data):
                volumes = data["Volume"].dropna()
            else:
                volumes = data[ticker]["Volume"].dropna()

            if market_open and len(volumes) > 0 and volumes.index[-1].date() == now_et.date():
                volumes = volumes.iloc[:-1]

            if len(volumes) < days + 1:
                logger.warning(f"  yfinance: insufficient volume data for {ticker}, dropping")
                if ipo_drops is not None:
                    ipo_drops.add(ticker)
                continue

            current_vol = volumes.iloc[-1]
            avg_vol = volumes.iloc[-(days + 1):-1].mean()

            if avg_vol > 0:
                rvol = current_vol / avg_vol
                if rvol >= min_rvol:
                    result.append(ticker)
        except (KeyError, TypeError):
            logger.warning(f"  yfinance: failed to process {ticker}, dropping")
            if ipo_drops is not None:
                ipo_drops.add(ticker)

    return result


def _finviz_day_change(quote: dict) -> float:
    """Day % change from a finviz get_stock() dict. Finviz renamed the ETF
    field `Change` → `Change %` (2026-10); the old key KeyError'd and the
    conditional RS group silently skipped. Price vs Prev Close is the last
    resort if the label moves again."""
    for key in ("Change %", "Change"):
        if key in quote:
            return float(quote[key].strip("%"))
    price = float(quote["Price"].replace(",", ""))
    prev = float(quote["Prev Close"].replace(",", ""))
    return (price - prev) / prev * 100


def check_market_down(threshold: float = -1.0) -> bool:
    """Check if both SPY and QQQ are down at least |threshold|%."""
    spy_change = _finviz_day_change(
        _retry_on_network_error(lambda: get_stock("SPY"), label="[RS] SPY")
    )
    qqq_change = _finviz_day_change(
        _retry_on_network_error(lambda: get_stock("QQQ"), label="[RS] QQQ")
    )
    logger.info(f"  SPY: {spy_change:+.2f}%  QQQ: {qqq_change:+.2f}%")
    return spy_change <= threshold and qqq_change <= threshold


def _get_et_scan_offset(
    scan_offsets: list[int], tolerance_minutes: int
) -> int | None:
    """Determine which scan offset (in minutes relative to 9:30 ET, negative
    = pre-market) the current ET time matches, within tolerance. Returns
    None if outside any window or weekend."""
    now_et = datetime.now(ZoneInfo("America/New_York"))
    if now_et.weekday() >= 5:
        return None
    market_open_et = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    minutes_since_open = (now_et - market_open_et).total_seconds() / 60
    return _match_scan_offset(minutes_since_open, scan_offsets, tolerance_minutes)


_US_GAP_DEFAULT_OFFSETS = [-20, -10, 10, 15, 20, 25, 30]
_HK_GAP_DEFAULT_OFFSETS = [10, 20, 30, 40, 50, 60]


def _morning_gap_in_window(mode: str, config: dict) -> bool:
    """Cheap scan-window check for the morning-gap modes, run BEFORE the
    network gate: most launchd fires land outside the window (both DST
    variants, weekends) and used to spend the 20s settle — or, offline, the
    full 300s wait plus a false "scan skipped" alert — before finding out.
    The run path re-checks after the wait (that answer is the one that
    counts). A missing config section returns True so the run path reports
    it as before."""
    if mode == "hk-morning-gap":
        cfg = config.get("hk_morning_gap")
        get_offset, defaults = _get_hkt_scan_offset, _HK_GAP_DEFAULT_OFFSETS
    else:
        cfg = config.get("morning_gap")
        get_offset, defaults = _get_et_scan_offset, _US_GAP_DEFAULT_OFFSETS
    if not cfg:
        return True
    offset = get_offset(
        cfg.get("scan_offsets", defaults), cfg.get("offset_tolerance_minutes", 2)
    )
    return offset is not None


def _morning_gap_market_open(
    mode: str, config: dict, day: date | None = None
) -> bool | None:
    """Whether the mode's market trades today, per its trading calendar.

    US: the local NYSE calendar (`us_rs_12m.is_trading_day`, ET date). HK:
    Futu's trading calendar (`futu_sync.market_open_on_futu`, HKT date) —
    there is no local HKEX calendar. ``None`` = unknown (the calendar
    raised, OpenD down, Futu has no calendar for the date): the caller scans,
    as it did before this check existed. `skip_closed_days = false` in the
    mode's section, or a missing section, answers True without a lookup.
    A half day is open — the opening bell is what the scans care about."""
    hk = mode == "hk-morning-gap"
    cfg = config.get("hk_morning_gap" if hk else "morning_gap")
    if not cfg or not cfg.get("skip_closed_days", True):
        return True
    try:
        if hk:
            import futu_sync

            futu_cfg = config.get("futu") or {}
            return futu_sync.market_open_on_futu(
                "HK",
                day or datetime.now(ZoneInfo("Asia/Hong_Kong")).date(),
                futu_cfg.get("host", "127.0.0.1"),
                futu_cfg.get("port", 11111),
            )
        import us_rs_12m  # lazy: pandas holiday calendar

        return us_rs_12m.is_trading_day(
            day or datetime.now(ZoneInfo("America/New_York")).date()
        )
    except Exception as e:
        logger.warning(f"[{mode}] trading-calendar check failed: {e}")
        return None


def _morning_gap_closed_today(mode: str, config: dict) -> bool:
    """True (and one INFO line) only when the calendar positively says the
    market is closed today; an unknown answer scans. A clean exit like the
    out-of-window one — never an error path, never an alert."""
    if _morning_gap_market_open(mode, config) is not False:
        return False
    prefix = "[HK Morning Gap]" if mode == "hk-morning-gap" else "[Morning Gap]"
    logger.info(f"{prefix} Market closed today, exiting")
    return True


def _gap_scan_stem(offset_min: int, *, hk: bool = False) -> str:
    """Per-scan morning-gap file stem: each offset gets its own dated file
    (`MorningGapPre20`, `MorningGap5`, `HKMorningGap10`) so every scan's
    snapshot is preserved — a 0-ticker scan simply leaves no file for that
    offset instead of overwriting the day's single file."""
    if hk:
        return f"HKMorningGap{offset_min}"
    if offset_min < 0:
        return f"MorningGapPre{-offset_min}"
    return f"MorningGap{offset_min}"


def _morning_gap_day_tickers(
    scan_dir: Path, today: str, current: list[str], *, hk: bool = False
) -> list[str]:
    """Every morning-gap name of `today` in ONE market: the union of the
    day's per-scan files (US `<today>_MorningGap*.txt`, pre-market and
    post-open; `hk=True` → `<today>_HKMorningGap*.txt`) plus the scan that
    just ran. This is what the TradingView list gets, so a non-append list
    holds that session's gappers and the previous session's drop out on the
    first scan that finds something — the HK morning replaces last night's
    US names, the US evening replaces the morning's HK names (2026-12-23).
    The two stems never match each other's files. Reads either file format
    (comma or newline); an unreadable file is skipped."""
    names = set(current)
    stem = "HKMorningGap" if hk else "MorningGap"
    for path in scan_dir.glob(f"{today}_{stem}*.txt"):
        try:
            text = path.read_text()
        except OSError:
            continue
        names.update(t for t in re.split(r"[,\s]+", text) if t)
    return sorted(names)


def _us_ipo_kept(
    config: dict,
    settings: dict,
    ipo_drops: set[str],
    finviz_caps: dict[str, float],
    rs_table,
    rs_table_3m,
    *,
    today_et: date,
    market_open: bool,
    session: date | None,
    finviz_check: Callable[[], None] | None = None,
) -> list[str]:
    """Today's US IPO-list names: the candidates that pass the ladder
    (`us_ipo.filter_us_ipo_candidates`), before the cross-day dedup.

    Candidates are the union of three legs (→ decisions 2026-12-24):
      1. ``ipo_drops`` — long-side names yfinance could not evaluate. A name
         in the 12M RS table has history, so its drop was a transient gap
         and it is removed; this guard is for this leg alone.
      2. Futu listing dates within ``[us_ipo].max_listing_age_days`` — the
         leg that carries a listing from its first day.
      3. A Finviz IPO-date screen (``[us_ipo].filters``) — keeps the list
         from going blank when OpenD is down.
    Legs 2 and 3 need ``[us_ipo].enabled``; each fails soft on its own.
    ``finviz_check`` (us-eod passes `_alert_if_finviz_broken`) is called
    after leg 3's screen, which resets `_finviz_tally` first.

    Market cap: Futu's (exact) over Finviz's. K-lines: one year from Yahoo;
    during market hours today's partial bar is trimmed, otherwise a
    first-day listing Yahoo has no bar for yet gets one from the Futu
    snapshot (``session`` = the latest completed US session, None = skip).
    A candidate whose last bar is more than one session behind ``session``
    stopped trading and is dropped (`us_ipo.stale_cutoff`; None = no check).

    Soft: any failure logs a WARNING and returns [] — the IPO list must
    never cost the run its other outputs.
    """
    try:
        import us_ipo
        import us_rs_3m

        drops = set(ipo_drops)
        if rs_table and drops:
            non_ipo = {t for t in drops if t.upper() in rs_table}
            if non_ipo:
                logger.info(
                    f"[IPO] Dropping {len(non_ipo)} tickers with RS history "
                    f"(transient yfinance gaps, not IPOs): {sorted(non_ipo)}"
                )
                drops -= non_ipo

        ipo_cfg = config.get("us_ipo") or {}
        futu_cfg = config.get("futu") or {}
        host = futu_cfg.get("host", "127.0.0.1")
        port = futu_cfg.get("port", 11111)
        listings: dict = {}
        screened: list[str] = []
        if ipo_cfg.get("enabled", False):
            if futu_cfg.get("enabled", False):
                try:
                    found = discover_us_recent_listings(
                        int(ipo_cfg.get("max_listing_age_days", 365)),
                        float(settings.get("min_market_cap", 300_000_000)),
                        float(settings.get("min_price", 10.0)),
                        ipo_cfg.get("exchanges") or ["US_NASDAQ", "US_NYSE", "US_AMEX"],
                        today_et,
                        host=host,
                        port=port,
                    )
                except Exception as e:
                    logger.warning(f"[IPO] Futu listing discovery failed: {e}")
                    found = None
                if found is None:
                    logger.warning(
                        "[IPO] No Futu listing dates this run — a first-day "
                        "listing may only show up tomorrow"
                    )
                else:
                    listings = found
            filters = ipo_cfg.get("filters") or []
            if filters:
                # us-eod's broken-Finviz check has already run by now, so
                # this screen gets a tally window of its own: without it a
                # code Finviz stops recognising is a WARNING only, found on
                # the day OpenD is down and this leg is the one left.
                _finviz_tally.reset()
                try:
                    screened = run_screener(filters, capture_caps=finviz_caps)
                except Exception as e:
                    logger.warning(f"[IPO] Finviz IPO-date screen failed: {e}")
                if finviz_check is not None:
                    finviz_check()

        candidates = sorted(drops | set(listings) | set(screened))
        logger.info(
            f"[IPO] {len(candidates)} candidates (yfinance drops {len(drops)}, "
            f"Futu listings {len(listings)}, Finviz IPO-date {len(screened)})"
        )
        if not candidates:
            return []

        caps = dict(finviz_caps)
        futu_caps = {
            t: l.market_cap for t, l in listings.items() if l.market_cap is not None
        }
        need = [t for t in candidates if t not in futu_caps]
        if need and futu_cfg.get("enabled", False):
            futu_caps.update(get_market_caps_futu(need, "US", host=host, port=port) or {})
        caps.update(futu_caps)

        logger.info(f"[IPO] Fetching k-lines for {len(candidates)} candidates...")
        klines = us_rs_3m.fetch_us_klines_yf(
            candidates, period="1y", batch_size=500, include_ohlcv=True,
        )
        if market_open:
            us_ipo.trim_open_session(klines, today_et)
        else:
            filled = us_ipo.apply_first_day_bars(klines, listings, session)
            if filled:
                logger.info(
                    f"[IPO] First-day bar from the Futu snapshot (no Yahoo bar yet): {filled}"
                )

        spy_kline = None
        if rs_table_3m is not None and settings.get("min_rs_percentile_3m", 0) > 0:
            # Reuse SPY data (single ticker, yfinance caches it briefly).
            spy_kline = us_rs_3m._fetch_spy_kline(period="6mo")
        try:
            stale_before = us_ipo.stale_cutoff(session)
        except Exception as e:
            logger.warning(f"[IPO] NYSE calendar unavailable ({e}); stale-series check skipped")
            stale_before = None
        kept, drop_counts = us_ipo.filter_us_ipo_candidates(
            klines=klines,
            finviz_caps=caps,
            rs_table_3m_full=rs_table_3m,
            spy_kline=spy_kline,
            settings=settings,
            candidates=candidates,
            stale_before=stale_before,
        )
        logger.info(f"[IPO] {len(kept)}/{len(candidates)} kept; drops={drop_counts}")
        if drop_counts.get("no_data"):
            logger.warning(
                f"[IPO] {drop_counts['no_data']} candidate(s) got no k-lines "
                "(yfinance fetch failed) — not evaluated today, re-checked next run"
            )
        return kept
    except Exception as e:
        logger.warning(f"[IPO] step failed, no IPO list this run: {e}")
        return []


def _write_webull(tickers: list[str], dated_path: Path, output_dir: Path) -> None:
    """Mirror tickers as newline-separated .txt under output/Webull/{market}/.
    Webull's "Upload as File" only recognizes one ticker per line — comma-
    separated lists silently truncate after the first 1-2 entries."""
    if not tickers:  # mirror write_watchlist: no 0-byte artifacts
        return
    market = dated_path.parent.name  # "US" or "HK"
    webull_dir = output_dir / "Webull" / market
    webull_dir.mkdir(parents=True, exist_ok=True)
    (webull_dir / dated_path.name).write_text("\n".join(tickers) + "\n")


def write_watchlist(tickers: list[str], output_path: Path, fmt: str = "comma") -> None:
    """Write tickers to file. Empty list writes nothing — no 0-byte artifact —
    and deliberately does NOT delete an existing file: a manual EOD rerun
    dedups today's names to 0 against the master, and deleting would destroy
    the earlier run's legitimate output. The log is the record of a 0-result
    scan."""
    if not tickers:
        return
    if fmt == "comma":
        content = ",".join(tickers)
    else:
        content = "\n".join(tickers)
    output_path.write_text(content + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=["eod", "us-eod", "hk-eod", "morning-gap", "hk-morning-gap", "report", "rs-line-audit", "etf-rs"],
        default="eod",
        help="eod: full end-of-day run (US + HK). "
             "us-eod: US only (Longs/Leaders/Shorts/RS/IPO) — for the morning HKT slot when HK market is mid-session. "
             "hk-eod: HK only (Shorts + Longs/Leaders/RS) — for the evening HKT slot after HK market closes. "
             "morning-gap: US intraday gap-up scanner. "
             "hk-morning-gap: HK intraday gap-up scanner (post-open only — Futu does not expose HK pre-auction fields). "
             "report: generate CANSLIM Markdown+HTML report from today's dated .txt files (requires --market). "
             "etf-rs: standalone rerun of the daily ETF 3M RS ranking (also runs as a soft step inside us-eod).",
    )
    parser.add_argument(
        "--market", choices=["us", "hk", "both"],
        help="Required when --mode=report. Selects which market's .txt files to analyze.",
    )
    parser.add_argument(
        "--date",
        help="Optional YYYY-MM-DD override for --mode=report (default: today HKT).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Only meaningful with --mode=rs-line-audit: write the audit report "
             "and sidecars, but do NOT prune state/eod_seen_*.txt (skips the "
             "confirmation prompt too).",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="Only meaningful with --mode=rs-line-audit: skip the interactive "
             "y/N confirmation and prune state/eod_seen_*.txt immediately.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    now_hkt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    mode_label = {
        "eod": "End-of-Day (full)",
        "us-eod": "End-of-Day (US only)",
        "hk-eod": "End-of-Day (HK only)",
        "morning-gap": "Morning-Gap",
        "hk-morning-gap": "Morning-Gap (HK)",
        "etf-rs": "ETF 3M RS ranking",
    }.get(args.mode, args.mode)
    banner = f"  RUN {now_hkt.strftime('%Y-%m-%d %A %H:%M %Z')}  |  mode={mode_label}  "
    bar = "═" * (len(banner) + 2)
    logger.info(bar)
    logger.info(banner)
    logger.info(bar)

    project_root = Path(__file__).parent
    config_path = project_root / "config.toml"
    if not config_path.exists():
        logger.error(f"Config not found: {config_path}")
        return 1

    config = load_config(config_path)
    settings = config.get("settings", {})
    output_dir = project_root / settings.get("output_dir", "output")
    output_dir.mkdir(exist_ok=True)
    delay = settings.get("delay_between_requests", 3.0)
    fmt = settings.get("output_format", "comma")

    # Global dollar volume threshold ([settings].min_dollar_volume, $100M) — shared by Longs and RS
    min_dollar_volume = settings.get("min_dollar_volume", 0)
    # Global ADR% threshold — applied to Longs / Leaders / RS / Shorts / HK Shorts /
    # Morning Gap. Replaces the dropped Finviz beta filter for capturing
    # catalyst-driven volatility regardless of multi-year market correlation.
    min_adr_percent = settings.get("min_adr_percent", 0)
    adr_days = settings.get("adr_days", 20)
    # IBD RS Rating gate, applied right after run_screener (before yfinance
    # dollar-volume) to cut downstream work by ~10x. Leaders use
    # min_rs_percentile (default 80 = top 20%); Longs (every split) use
    # min_rs_percentile_longs (default 90 = top 10%); the conditional RS
    # group and US Shorts use min_rs_percentile_rs / min_rs_percentile_shorts,
    # each falling back to min_rs_percentile_longs when unset.
    # min_rs_percentile_3m adds a 3M layer on Leaders / RS group / Shorts
    # (double gate). Any knob = 0 disables that tier.
    # 12M source: data/us_rs_12m/<date>.csv, published by this repo's cloud job.
    min_rs_percentile = settings.get("min_rs_percentile", 0)
    min_rs_percentile_longs = settings.get("min_rs_percentile_longs", 0)
    min_rs_percentile_rs = settings.get("min_rs_percentile_rs", min_rs_percentile_longs)
    min_rs_percentile_shorts = settings.get(
        "min_rs_percentile_shorts", min_rs_percentile_longs
    )
    min_rs_percentile_3m = settings.get("min_rs_percentile_3m", 0)

    today = date.today().strftime("%Y_%m_%d")
    today_date = date.today()

    us_output_dir = output_dir / "TV" / "US"
    us_output_dir.mkdir(parents=True, exist_ok=True)
    hk_output_dir = output_dir / "TV" / "HK"
    hk_output_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "report":
        if args.market not in ("us", "hk"):
            logger.error("--mode=report requires --market {us,hk} (not 'both')")
            return 1
        from report.__main__ import run as run_report
        return run_report(args.market, args.date)

    if args.mode == "etf-rs":
        from etf_rs import run_etf_rs
        return 0 if run_etf_rs(config.get("etf_rs", {}), output_dir, today_date) else 1

    if args.mode == "rs-line-audit":
        from rs_line_audit import run_audit
        return run_audit(
            config, output_dir, args.market or "both",
            dry_run=args.dry_run, assume_yes=args.yes,
        )

    # Cold-wake guard: launchd fires the moment the machine wakes, but Wi-Fi /
    # DNS resolver may need 10-30s to come up. Without this gate every fetcher
    # NXDOMAINs and the pipeline writes 0-byte .txt files. EOD modes return 1
    # on timeout (loud failure → launchd retries next slot); morning-gap modes
    # exit 0 silently to honor the "no hard error path" rule in CLAUDE.md.
    eod_modes = {"eod", "us-eod", "hk-eod"}
    morning_modes = {"morning-gap", "hk-morning-gap"}
    if args.mode in morning_modes and not _morning_gap_in_window(args.mode, config):
        prefix = "[HK Morning Gap]" if args.mode == "hk-morning-gap" else "[Morning Gap]"
        logger.info(f"{prefix} Not in scan window, exiting")
        return 0
    # Holiday guard, in-window fires only (→ decisions 2026-12-25): on a
    # closed day the Futu snapshot still carries the previous session, and
    # yesterday's gappers went out as new. Before the network gate so a
    # holiday fire costs no settle; asked again after it because the HK
    # answer comes from OpenD, which may not be back yet on a cold wake.
    if args.mode in morning_modes and _morning_gap_closed_today(args.mode, config):
        return 0
    if args.mode in eod_modes or args.mode in morning_modes:
        # finviz is the heaviest US dep; raw.githubusercontent.com hosts both
        # US/HK RS cloud CSVs; query1.finance.yahoo.com is the yfinance endpoint
        # — probing it too keeps the pipeline from starting while Yahoo is still
        # unreachable on a cold-wake link (observed: the machine took ~12 min
        # after a pmset wake to reach finviz, and yfinance stayed flaky a while
        # longer, so batch downloads came back empty). settle_seconds rides out
        # the first-minute flakiness after the handshake succeeds.
        hosts = _network_gate_hosts(args.mode)
        if not wait_for_network(hosts, settle_seconds=20.0):
            if args.mode in morning_modes:
                logger.warning(
                    f"[net-ready] Skipping {args.mode} run — network never came up"
                )
                # Best-effort alert so the lost scan window is visible
                # (2026-08-27: Clash DNS flap silently killed all three
                # pre-market scans). Swallows failure — clean-exit stands.
                from notify import notify_scan_skipped
                notify_scan_skipped(
                    args.mode, "network never came up within 300s", config
                )
                return 0
            return 1
        if args.mode in morning_modes and _morning_gap_closed_today(args.mode, config):
            return 0

    if args.mode == "hk-eod":
        # HK-only EOD path: skip the entire US pipeline (Finviz screeners, IBD
        # RS fetch, IPO collection) and run only run_hk_eod. Intended for the
        # evening HKT launchd slot, after HK market has closed and k-line data
        # is finalized.
        _alert_if_opend_down(args.mode, config, output_dir, today)
        _alert_if_on_battery(args.mode, config, output_dir, today)
        try:
            run_hk_eod(
                config=config,
                output_dir=output_dir,
                today_iso=str(today),
                write_watchlist=write_watchlist,
                write_webull=_write_webull,
                futu_sync=_futu_sync,
                tv_sync=_tv_sync,
                load_seen=_load_seen,
                persist_seen=_persist_seen,
                eod_seen_path=_eod_seen_path,
                dedup_seen=_dedup_seen,
                sort_seen=_sort_seen_by_rs_3m,
            )
        except Exception as e:
            logger.warning(f"[HK EOD] Pipeline failed: {e}")
        try:
            cleanup_old_outputs(output_dir, today_date)
        except Exception as e:
            logger.warning(f"[cleanup] Failed: {e}")
        logger.info("Done.")
        return 0

    if args.mode in ("eod", "us-eod"):
        _alert_if_opend_down(args.mode, config, output_dir, today)
        _alert_if_on_battery(args.mode, config, output_dir, today)
        _finviz_tally.reset()
        # --- Cross-day master 'seen' files (per market) ---
        # Each EOD group's daily output is filtered against this master so a
        # ticker only ever appears once across all days/groups. Master grows
        # monotonically; reset by deleting state/eod_seen_{US,HK}.txt manually.
        # MorningGap is intentionally excluded (has its own per-day seen flow).
        us_seen_path = _eod_seen_path(output_dir, "US")
        hk_seen_path = _eod_seen_path(output_dir, "HK")

        # --- EMA20 first-break list + SMA50 prune (US master, one shared fetch) ---
        # Before the master is loaded: the prune rewrites it. Both soft-fail.
        _run_us_master_lists(us_seen_path, config, us_output_dir, today)

        us_seen = _load_seen(us_seen_path)
        hk_seen = _load_seen(hk_seen_path)
        logger.info(
            f"[EOD seen] US: {len(us_seen)} | HK: {len(hk_seen)} loaded "
            f"(reset by deleting {us_seen_path.parent}/eod_seen_*.txt)"
        )

        # --- IBD RS Rating table (US only; applied to Longs + Leaders) ---
        # Fetched once per run, cached to state/rs_rating_<date>.csv. None on
        # any failure; downstream filter calls degrade to no-ops with warnings.
        rs_table = (
            fetch_rs_table(output_dir, today)
            if max(
                min_rs_percentile,
                min_rs_percentile_longs,
                min_rs_percentile_rs,
                min_rs_percentile_shorts,
            ) > 0
            else None
        )

        # --- IBD-style 3M RS table (local, vs SPY) ---
        # Built once per run. Triggered only when the 3M knob is non-zero.
        # Universe = the cloud job's nasdaqtrader list (~5900). Cached to
        # state/rs_rating_3m_<date>.csv with raw_score column for IPO
        # ladder out-of-universe percentile lookup.
        import us_rs_3m  # local import: us_rs_3m imports main._yf_download_with_retry
        rs_table_3m = (
            us_rs_3m.build_3m_table(
                output_dir,
                datetime.strptime(today, "%Y_%m_%d").date(),
                rs_table_12m=rs_table,
            )
            if min_rs_percentile_3m > 0
            else None
        )

        # --- IPO collector ---
        # Tickers that pass Finviz's long-side screener but get dropped by
        # yfinance for missing/insufficient daily history accumulate here.
        # Written to its own dated file + Futu group after the long-side
        # pipeline finishes. Separate cross-day master so a ticker that ages
        # in still lands in its proper long-side group on first qualifying day.
        ipo_drops: set[str] = set()
        ipo_finviz_caps: dict[str, float] = {}
        ipo_seen_path = _eod_seen_path(output_dir, "IPO")
        ipo_seen = _load_seen(ipo_seen_path)

        # --- Longs (collect per-strategy, then within-Longs priority dedup) ---
        # Config list order = priority order (earlier wins). After collection,
        # tickers are assigned exclusively to the highest-priority strategy.
        longs_cfgs = config.get("longs", [])
        longs_per_strategy: list[tuple[str, str, set[str]]] = []  # (key, name, tickers)
        for i, screener_cfg in enumerate(longs_cfgs):
            name = screener_cfg["name"]
            key = screener_cfg["key"]
            _log_section(f"[Longs/{key}] Running: {name}")
            try:
                tickers = _longs_group_screen(screener_cfg, ipo_finviz_caps, delay)
                logger.info(f"  Found {len(tickers)} tickers")
                group_rs_min = _longs_rs_threshold(screener_cfg, min_rs_percentile_longs)
                if group_rs_min > 0 and tickers:
                    tickers = filter_by_rs(
                        tickers, rs_table, group_rs_min, f"  [Longs/{key}]"
                    )
                elif min_rs_percentile_longs > 0:
                    logger.info(f"  [Longs/{key}] 12M RS gate disabled for this group")
                # One 2mo batch per group, shared by the dollar-volume/ADR%
                # and relative-volume filters (was one download each).
                batch = _longs_group_batch(tickers, screener_cfg, adr_days) if tickers else None
                if (min_dollar_volume > 0 or min_adr_percent > 0) and tickers:
                    adr_bypass_pct = screener_cfg.get("adr_bypass_gap_percent", 0)
                    adr_bypass_min = screener_cfg.get("adr_bypass_min_percent", 0)
                    tickers = filter_dollar_volume_and_adr_yf(
                        tickers, min_dollar_volume, min_adr_percent, adr_days,
                        ipo_drops=ipo_drops,
                        adr_bypass_gap_pct=adr_bypass_pct,
                        adr_bypass_min_pct=adr_bypass_min,
                        batch=batch,
                    )
                    bypass_note = (
                        f", floor {adr_bypass_min}% at gap>={adr_bypass_pct}%"
                        if adr_bypass_pct else ""
                    )
                    logger.info(
                        f"  {len(tickers)} after dollar volume "
                        f"(>= ${min_dollar_volume:,.0f}) + ADR% "
                        f"(>= {min_adr_percent}%{bypass_note}) filter"
                    )
                min_rvol = screener_cfg.get("min_relative_volume")
                if min_rvol and tickers:
                    rvol_days = screener_cfg.get("relative_volume_days", 20)
                    tickers = filter_relative_volume(
                        tickers, min_rvol, rvol_days, ipo_drops=ipo_drops, batch=batch,
                    )
                    logger.info(f"  {len(tickers)} after relative volume filter (>= {min_rvol}x {rvol_days}-day avg)")
                longs_per_strategy.append((key, name, set(tickers)))
            except Exception as e:
                logger.warning(f"  Failed: {e}")
                longs_per_strategy.append((key, name, set()))
            if i < len(longs_cfgs) - 1:
                time.sleep(delay)

        # Internal priority dedup: earlier strategy wins.
        seen: set[str] = set()
        longs_dedup: list[tuple[str, str, set[str]]] = []
        for key, name, tickers in longs_per_strategy:
            before = len(tickers)
            exclusive = tickers - seen
            seen.update(exclusive)
            removed = before - len(exclusive)
            if removed:
                logger.info(f"[Longs/{key}] Dedup: removed {removed} (kept by higher-priority strategy)")
            longs_dedup.append((key, name, exclusive))
        longs_tickers: set[str] = seen  # union, used for Leaders/RS dedup

        # --- Write Longs + Repeat now, before the Leaders / Shorts / RS screens ---
        # Nothing later feeds back into them (Leaders only *subtracts*
        # longs_tickers), and us_seen is not read again until the Leaders
        # write. Deferring these to the end meant a Finviz outage in a later
        # section that ran into the run_eod.sh watchdog lost the Longs files
        # that were already computed.
        # Filename matches Futu group name (PascalCase).
        futu_groups_cfg = (config.get("futu") or {}).get("groups") or {}
        repeat_cfg = config.get("eod_repeat") or {}
        repeat_keys = set(repeat_cfg.get("keys") or []) if repeat_cfg.get("enabled") else set()
        # Collect repeats BEFORE the loop below — _dedup_seen mutates us_seen —
        # and from the pre-priority sets: new_high_52w sits ahead of
        # high_volume / gap_up / top_gainers and is not a repeat key, so the
        # exclusive sets would hide an old name that re-fired while at a
        # 52-week high (→ decisions 2026-12-19).
        repeat_tickers = _collect_repeats(longs_per_strategy, repeat_keys, us_seen)
        written_longs: dict[str, list[str]] = {}
        for key, name, tickers in longs_dedup:
            futu_key = f"longs_{key}"
            file_stem = futu_groups_cfg.get(futu_key) or key  # fallback to key if unmapped
            sorted_t = sorted(tickers)
            sorted_t = _dedup_seen(f"[Longs/{key}]", sorted_t, us_seen, us_seen_path)
            dated = us_output_dir / f"{today}_{file_stem}.txt"
            write_watchlist(sorted_t, dated, fmt)
            logger.info(f"[Longs/{key}] {len(sorted_t)} tickers -> {dated}")
            _write_webull(sorted_t, dated, output_dir)
            _futu_sync(config, futu_key, sorted_t, "US")
            _tv_sync(config, futu_key, sorted_t, "US")
            written_longs[key] = sorted_t

        # --- Write Repeat (old names that re-fired an event group today) ---
        # These are already in the cross-day master, so they were dropped from
        # their own group's .txt above. Read-only w.r.t. us_seen — writing them
        # here neither consults nor mutates the master again.
        if repeat_keys:
            sorted_repeat = sorted(repeat_tickers)
            repeat_stem = repeat_cfg.get("file_stem") or "Repeat"
            dated = us_output_dir / f"{today}_{repeat_stem}.txt"
            write_watchlist(sorted_repeat, dated, fmt)
            logger.info(f"[Repeat] Total unique: {len(sorted_repeat)} -> {dated}")
            _write_webull(sorted_repeat, dated, output_dir)
            _futu_sync(config, "eod_repeat", sorted_repeat, "US")
            _tv_sync(config, "eod_repeat", sorted_repeat, "US")

        time.sleep(delay)

        # --- Leaders (collect only) ---
        leaders_tickers: set[str] = set()
        for i, screener_cfg in enumerate(config.get("leaders", [])):
            name = screener_cfg["name"]
            _log_section(f"[Leaders] Running: {name}")
            try:
                tickers = run_screener(
                    screener_cfg["filters"],
                    screener_cfg.get("signal"),
                    capture_caps=ipo_finviz_caps,
                )
                logger.info(f"  Found {len(tickers)} tickers")
                if min_rs_percentile > 0 and tickers:
                    tickers = filter_by_rs(
                        tickers, rs_table, min_rs_percentile, f"  [Leaders/{name}]"
                    )
                if min_rs_percentile_3m > 0 and rs_table_3m is not None and tickers:
                    before = len(tickers)
                    tickers = us_rs_3m.filter_by_rs(
                        tickers, rs_table_3m, min_rs_percentile_3m
                    )
                    logger.info(
                        f"  [Leaders/{name}] {len(tickers)} after RS_3M >= "
                        f"{min_rs_percentile_3m} (dropped {before - len(tickers)})"
                    )
                if (min_dollar_volume > 0 or min_adr_percent > 0) and tickers:
                    tickers = filter_dollar_volume_and_adr_yf(
                        tickers, min_dollar_volume, min_adr_percent, adr_days,
                        ipo_drops=ipo_drops,
                    )
                    logger.info(
                        f"  {len(tickers)} after dollar volume "
                        f"(>= ${min_dollar_volume:,.0f}) + ADR% (>= {min_adr_percent}%) filter"
                    )
                leaders_tickers.update(tickers)
            except Exception as e:
                logger.warning(f"  Failed: {e}")
            if i < len(config.get("leaders", [])) - 1:
                time.sleep(delay)

        if config.get("leaders"):
            time.sleep(delay)

        # --- Shorts (independent — write directly) ---
        shorts_cfg = config.get("shorts")
        if shorts_cfg:
            _log_section(f"[Shorts] Running: {shorts_cfg['name']}")
            try:
                total, shorts_tickers = filter_shorts(
                    shorts_cfg["filters"],
                    shorts_cfg.get("signal"),
                    perf_large_cap=shorts_cfg.get("perf_large_cap", 50),
                    perf_mid_cap=shorts_cfg.get("perf_mid_cap", 200),
                    perf_small_cap=shorts_cfg.get("perf_small_cap", 300),
                    min_dollar_volume=shorts_cfg.get("min_dollar_volume", 20_000_000),
                    min_consecutive_up_days=shorts_cfg.get("min_consecutive_up_days", 3),
                    min_adr_percent=shorts_cfg.get("min_adr_percent", min_adr_percent),
                    adr_days=shorts_cfg.get("adr_days", adr_days),
                    futu_cfg=config.get("futu") or {},
                    rs_table=rs_table,
                    min_rs_percentile=min_rs_percentile_shorts,
                    rs_table_3m=rs_table_3m,
                    min_rs_percentile_3m=min_rs_percentile_3m,
                )
                logger.info(f"  Found {total} tickers from finviz Ownership screener")

                sorted_shorts = sorted(set(shorts_tickers))
                dated = us_output_dir / f"{today}_Shorts.txt"
                write_watchlist(sorted_shorts, dated, fmt)
                logger.info(f"[Shorts] Final: {len(sorted_shorts)} tickers -> {dated}")
                _write_webull(sorted_shorts, dated, output_dir)
                _futu_sync(config, "shorts", sorted_shorts, "US")
                _tv_sync(config, "shorts", sorted_shorts, "US")
            except Exception as e:
                logger.warning(f"[Shorts] Failed: {e}")

        time.sleep(delay)

        # --- RS (conditional, collect only) ---
        rs_tickers: set[str] = set()
        rs_ran = False
        rs_cfg = config.get("rs")
        if rs_cfg:
            _log_section("[RS] Checking market condition...")
            try:
                # Network retry lives inside check_market_down / run_screener
                # (every Finviz call site), so no outer wrapper here.
                found = None
                if check_market_down():
                    logger.info("[RS] Condition met, running screener...")
                    time.sleep(delay)
                    found = run_screener(
                        rs_cfg["filters"],
                        rs_cfg.get("signal"),
                        capture_caps=ipo_finviz_caps,
                    )
                if found is not None:
                    logger.info(f"  Found {len(found)} tickers")
                    if min_rs_percentile_rs > 0 and found:
                        found = filter_by_rs(
                            found, rs_table, min_rs_percentile_rs, "  [RS]"
                        )
                    if min_rs_percentile_3m > 0 and rs_table_3m is not None and found:
                        before = len(found)
                        found = us_rs_3m.filter_by_rs(
                            found, rs_table_3m, min_rs_percentile_3m
                        )
                        logger.info(
                            f"  [RS] {len(found)} after RS_3M >= "
                            f"{min_rs_percentile_3m} (dropped {before - len(found)})"
                        )
                    if (min_dollar_volume > 0 or min_adr_percent > 0) and found:
                        found = filter_dollar_volume_and_adr_yf(
                            found, min_dollar_volume, min_adr_percent, adr_days,
                            ipo_drops=ipo_drops,
                        )
                        logger.info(
                            f"  {len(found)} after dollar volume "
                            f"(>= ${min_dollar_volume:,.0f}) + ADR% (>= {min_adr_percent}%) filter"
                        )
                    rs_tickers.update(found)
                    rs_ran = True
                else:
                    logger.info("[RS] Condition not met (SPY/QQQ not both down >=1.0%), skipping")
            except Exception as e:
                logger.warning(f"[RS] Failed: {e}")

        # Every Finviz screen of the run (Longs, Leaders, Shorts, RS) is done.
        _alert_if_finviz_broken(args.mode, config, output_dir, today)

        # --- Cross-group dedup: priority Longs > Leaders ---
        # A ticker firing in both Longs and Leaders is kept only in Longs.
        # RS is intentionally NOT subtracted here — it's the conditional
        # weak-market scan, and re-surfacing a Longs/Leaders ticker that
        # still holds up on a market-down day is the entire signal.
        before_le = len(leaders_tickers)
        leaders_tickers -= longs_tickers
        removed_le = before_le - len(leaders_tickers)
        if removed_le:
            logger.info(
                f"[Dedup] Priority Longs > Leaders: "
                f"removed {removed_le} from Leaders"
            )

        # --- Write Leaders ---
        if config.get("leaders"):
            sorted_leaders = sorted(leaders_tickers)
            sorted_leaders = _dedup_seen("[Leaders]", sorted_leaders, us_seen, us_seen_path)
            dated = us_output_dir / f"{today}_Leaders.txt"
            write_watchlist(sorted_leaders, dated, fmt)
            logger.info(f"[Leaders] Total unique: {len(sorted_leaders)} -> {dated}")
            _write_webull(sorted_leaders, dated, output_dir)
            _futu_sync(config, "leaders", sorted_leaders, "US")
            _tv_sync(config, "leaders", sorted_leaders, "US")

        # --- Re-sort the US master by 3M RS (strongest first) ---
        # After the last _dedup_seen: _persist_seen writes alphabetically, and
        # scores move daily, so this runs every us-eod even with no new names.
        _sort_seen_by_rs_3m(us_seen_path, rs_table_3m)

        # --- Write RS (only if it actually ran) ---
        # RS bypasses cross-day master dedup (eod_seen_US.txt) — see the
        # within-day comment above. _dedup_seen is intentionally NOT called
        # here so an RS hit neither consults nor mutates us_seen.
        if rs_ran:
            sorted_rs = sorted(rs_tickers)
            dated = us_output_dir / f"{today}_RS.txt"
            write_watchlist(sorted_rs, dated, fmt)
            logger.info(f"[RS] Found {len(sorted_rs)} tickers -> {dated}")
            _write_webull(sorted_rs, dated, output_dir)
            _futu_sync(config, "rs", sorted_rs, "US")
            _tv_sync(config, "rs", sorted_rs, "US")

        # --- RS-line trend annotation (log only, no output change) ---
        # rs_table_3m is the cloud-published 3M CSV frame, which carries the
        # rs_below_ma/rs_days_below_ma/rs_frac_below_ma columns (added cloud-side);
        # we READ them here, never compute locally. Silent until the cloud seeds
        # a CSV carrying those columns (summarize_rs_line returns None meanwhile).
        import rs_line
        for _key, _tickers in written_longs.items():
            _s = rs_line.summarize_rs_line(_tickers, rs_table_3m)
            if _s:
                logger.info(f"[Longs/{_key}] {_s}")
        if config.get("leaders"):
            _s = rs_line.summarize_rs_line(sorted_leaders, rs_table_3m)
            if _s:
                logger.info(f"[Leaders] {_s}")
        if rs_ran:
            _s = rs_line.summarize_rs_line(sorted_rs, rs_table_3m)
            if _s:
                logger.info(f"[RS] {_s}")

        # --- Write IPO list ---
        # US names listed within the last year, emitted the first day they
        # pass the ladder — as early as the listing day (→ decisions
        # 2026-12-24). Candidates and gates: `_us_ipo_kept`.
        _now_et = datetime.now(ZoneInfo("America/New_York"))
        try:
            import us_rs_12m
            _ipo_session = us_rs_12m.expected_session(_now_et)
        except Exception as e:
            logger.warning(f"[IPO] NYSE calendar unavailable ({e}); no first-day snapshot bar")
            _ipo_session = None
        ipo_kept = _us_ipo_kept(
            config, settings, ipo_drops, ipo_finviz_caps, rs_table, rs_table_3m,
            today_et=_now_et.date(),
            market_open=9 <= _now_et.hour < 16 and _now_et.weekday() < 5,
            session=_ipo_session,
            finviz_check=lambda: _alert_if_finviz_broken(
                args.mode, config, output_dir, today
            ),
        )

        sorted_ipo = sorted(ipo_kept)
        sorted_ipo = _dedup_seen("[IPO]", sorted_ipo, ipo_seen, ipo_seen_path)
        dated = us_output_dir / f"{today}_IPO.txt"
        write_watchlist(sorted_ipo, dated, fmt)
        logger.info(f"[IPO] {len(sorted_ipo)} tickers -> {dated}")
        _write_webull(sorted_ipo, dated, output_dir)
        _futu_sync(config, "ipo", sorted_ipo, "US")
        _tv_sync(config, "ipo", sorted_ipo, "US")

        # --- HK EOD pipeline (Shorts + Longs/Leaders/RS) ---
        # In us-eod mode the HK pipeline is skipped — that's the dedicated
        # 8 PM HKT hk-eod slot's job, where HK k-line data is finalized
        # (HK market closed at 16:00 HKT). Running HK here at 10 AM HKT
        # would feed the cross-day master with incomplete intraday bars.
        if args.mode == "eod":
            try:
                run_hk_eod(
                    config=config,
                    output_dir=output_dir,
                    today_iso=str(today),
                    write_watchlist=write_watchlist,
                    write_webull=_write_webull,
                    futu_sync=_futu_sync,
                    tv_sync=_tv_sync,
                    load_seen=_load_seen,
                    persist_seen=_persist_seen,
                    eod_seen_path=_eod_seen_path,
                    dedup_seen=_dedup_seen,
                    sort_seen=_sort_seen_by_rs_3m,
                )
            except Exception as e:
                logger.warning(f"[HK EOD] Pipeline failed: {e}")

        # --- Wedge Drop / EMA Crossback short candidates (US, soft side-step) ---
        # Computed cloud-side next to the RS tables; no dedup, like Shorts.
        _log_section("[Short setups] Wedge Drop / EMA Crossback")
        try:
            from us_short_setups import run_us_short_setups
            run_us_short_setups(
                config, output_dir, today_date, fmt,
                write_watchlist=write_watchlist, write_webull=_write_webull,
                futu_sync=_futu_sync, tv_sync=_tv_sync,
            )
        except Exception as e:
            logger.warning(f"[Short setups] failed, no lists written: {e}")

        # --- ETF 3M RS ranking (US, snapshot, soft side-step) ---
        # Fixed [etf_rs].tickers list scored with the 3M algorithm vs SPY →
        # RS tables page + leaders watchlist (the dated ranking .txt only with
        # [etf_rs].write_txt = true). Ranking only: no dedup,
        # no mirror/sync. Failure must not colour the EOD exit code.
        try:
            from etf_rs import run_etf_rs
            run_etf_rs(config.get("etf_rs", {}), output_dir, today_date)
        except Exception as e:
            logger.warning(f"[ETF RS] failed, no ranking written: {e}")

        try:
            cleanup_old_outputs(output_dir, today_date)
        except Exception as e:
            logger.warning(f"[cleanup] Failed: {e}")
        logger.info("Done.")
        return 0

    if args.mode == "morning-gap":
        morning_cfg = config.get("morning_gap")
        if not morning_cfg:
            logger.error("[Morning Gap] No [morning_gap] config section found")
            return 1
        morning_cfg.setdefault("min_adr_percent", min_adr_percent)
        morning_cfg.setdefault("adr_days", adr_days)

        _log_section(f"[Morning Gap] Running: {morning_cfg['name']}")
        try:
            offset, tickers = run_morning_gap(
                morning_cfg, futu_cfg=config.get("futu") or {},
                cache_dir=_gap_cache_dir(morning_cfg, output_dir),
            )
        except Exception as e:
            logger.warning(f"[Morning Gap] Failed: {e}")
            return 1

        if offset is None:
            return 0  # Outside scan window — not an error
        _alert_if_opend_down(args.mode, config, output_dir, today)
        _alert_if_on_battery(args.mode, config, output_dir, today)

        # Pre-market and post-open scans write to separate files / Futu groups
        # so each gets its own drop-guard baseline (filter strictness differs).
        is_pre = offset < 0
        stem = _gap_scan_stem(offset)
        futu_key = "morning_gap_pre" if is_pre else "morning_gap"
        sign = "" if is_pre else "+"

        sorted_tickers = sorted(set(tickers))
        dated = us_output_dir / f"{today}_{stem}.txt"
        write_watchlist(sorted_tickers, dated, fmt)
        logger.info(
            f"[Morning Gap] {sign}{offset}min: {len(sorted_tickers)} tickers -> {dated}"
        )
        _write_webull(sorted_tickers, dated, output_dir)
        _futu_sync(config, futu_key, sorted_tickers, "US")
        fresh, promoted = _morning_gap_classify(
            today, sorted_tickers, output_dir, is_pre, persist=False
        )
        # Seen is written only after the push went out (False = a POST
        # failed): the next scan then still sees these names as fresh and
        # pushes them. The catalyst report waits with it, so a ticker is
        # never analysed twice.
        notified = True
        if fresh or promoted:
            notified = notify_morning_gap(
                fresh, offset, len(sorted_tickers), config, promoted=promoted,
                all_tickers=sorted_tickers,
            ) is not False
        if notified:
            _morning_gap_mark_seen(today, sorted_tickers, output_dir, is_pre)
        else:
            logger.warning(
                "[Morning Gap] ntfy push failed — seen set not updated, "
                "the next scan pushes these names again"
            )

        # TradingView (GappersToday) right after the push, never before it:
        # the ntfy is the time-critical one and must not wait on TV's API
        # (4 requests, 15s timeout each when it hangs). Runs on every scan,
        # fresh names or not, so a sync that failed is repaired by the next.
        _tv_sync_morning_gap(
            config, futu_key, us_output_dir, today, sorted_tickers, output_dir
        )

        if is_pre and fresh and notified:
            snapshot_rows = _fetch_snapshot_rows(
                fresh, futu_cfg=config.get("futu") or {}
            )
            today_iso = today_date.isoformat()
            _spawn_catalyst_report(
                fresh=fresh,
                snapshot_rows=snapshot_rows,
                today_iso=today_iso,
                offset=offset,
                config=config,
            )

        try:
            cleanup_old_outputs(output_dir, today_date)
        except Exception as e:
            logger.warning(f"[cleanup] Failed: {e}")
        logger.info("Done.")
        return 0

    if args.mode == "hk-morning-gap":
        morning_cfg = config.get("hk_morning_gap")
        if not morning_cfg:
            logger.error("[HK Morning Gap] No [hk_morning_gap] config section found")
            return 1
        # Inherit ADR settings from [hk_settings] if not overridden — the HK
        # long-side baseline (4.0 since 2026-12-07, same as the US).
        hk_settings = config.get("hk_settings") or {}
        morning_cfg.setdefault("min_adr_percent", hk_settings.get("min_adr_percent", 4.0))
        morning_cfg.setdefault("adr_days", hk_settings.get("adr_days", 20))

        _log_section(f"[HK Morning Gap] Running: {morning_cfg['name']}")
        try:
            offset, yf_tickers = run_hk_morning_gap(
                morning_cfg, futu_cfg=config.get("futu") or {},
                cache_dir=_gap_cache_dir(morning_cfg, output_dir),
            )
        except Exception as e:
            logger.warning(f"[HK Morning Gap] Failed: {e}")
            return 1

        if offset is None:
            return 0  # Outside scan window — not an error
        _alert_if_opend_down(args.mode, config, output_dir, today)
        _alert_if_on_battery(args.mode, config, output_dir, today)

        # Convert yfinance format "0700.HK" → TradingView "HKEX:700"
        # (leading zeros stripped — TradingView rejects HKEX:0148 imports).
        def _yf_to_tv(yf: str) -> str:
            stripped = yf.replace(".HK", "").lstrip("0")
            return f"HKEX:{stripped or '0'}"

        tv_tickers = sorted({_yf_to_tv(t) for t in yf_tickers})
        dated = hk_output_dir / f"{today}_{_gap_scan_stem(offset, hk=True)}.txt"
        write_watchlist(tv_tickers, dated, fmt)
        logger.info(
            f"[HK Morning Gap] +{offset}min: {len(tv_tickers)} tickers -> {dated}"
        )
        _write_webull(tv_tickers, dated, output_dir)
        _futu_sync(config, "hk_morning_gap", tv_tickers, "HK")
        fresh, _ = _morning_gap_classify(
            today, tv_tickers, output_dir, is_pre=False, market="HK",
            persist=False,
        )
        notified = True
        if fresh:
            notified = notify_morning_gap(
                fresh, offset, len(tv_tickers), config,
                promoted=[], market="HK", all_tickers=tv_tickers,
            ) is not False
        if notified:
            _morning_gap_mark_seen(
                today, tv_tickers, output_dir, is_pre=False, market="HK"
            )
        else:
            logger.warning(
                "[HK Morning Gap] ntfy push failed — seen set not updated, "
                "the next scan pushes these names again"
            )

        # TradingView (GappersToday), same as the US path: after the push,
        # the day's HK names, on every in-window scan (2026-12-23).
        _tv_sync_morning_gap(
            config, "hk_morning_gap", hk_output_dir, today, tv_tickers,
            output_dir, market="HK",
        )

        try:
            cleanup_old_outputs(output_dir, today_date)
        except Exception as e:
            logger.warning(f"[cleanup] Failed: {e}")
        logger.info("Done.")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
