"""ETF sections for a TradingView watchlist (``🔥GappersToday``).

A TradingView list stores a section as one ``###NAME`` entry in its symbols
array; everything up to the next ``###`` entry belongs to it. This module
turns a flat ticker list into that layout, one section per ETF of
``[etf_rs.tickers]``:

- **us-eod** (``etf_rs.run_etf_rs``) calls :func:`write_state` — the ranked
  ETFs, strongest 3M first, each with its US-listed constituents (the
  ``etf_holdings_<date>.json`` caches: stockanalysis, top 25 by weight) —
  into ``output/state/etf_sections.json``. Undated, overwritten; a run
  that finds no constituents leaves the previous file alone.
- **morning-gap** (``main._tv_sync``) calls :func:`layout_for` — reads that
  one file, no network — and hands the result to ``tv_sync.sync_to_tv``.

A stock held by several ETFs goes under the strongest of them (user
decision, 2026-12-30); one held by none goes under ``OTHER`` at the end.
When nothing matches at all (an HK session, no state file) the layout is
the plain sorted list, without headers.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta
from pathlib import Path

logger = logging.getLogger("momentum_scanner")

_LABEL = "ETF sections"
STATE_NAME = "etf_sections.json"
SECTION_PREFIX = "###"
OTHER = "OTHER"
#: How far back a constituent cache may lie when the state is written, and
#: how old the state may be when it is read. Holdings move slowly; a week
#: covers a holiday stretch without sorting gappers by a month-old ranking.
MAX_AGE_DAYS = 7


def state_path(output_dir: Path) -> Path:
    return output_dir / "state" / STATE_NAME


def _canon(symbol: str) -> str:
    """One spelling for the lookup: ``NASDAQ:okta`` → ``OKTA``, ``BRK-B`` →
    ``BRK.B`` (the scanners write the dash, stockanalysis the dot)."""
    return symbol.rsplit(":", 1)[-1].strip().upper().replace("-", ".")


def section_label(etf: str, name: str) -> str:
    """``BUG 网络安全``. No comma: TradingView's ``.txt`` export separates
    entries with commas, a comma inside a header would split it."""
    return " ".join(f"{etf} {name}".replace(",", " ").split())


def _us_members(cons) -> list[str]:
    import etf_holdings_rs

    pool = cons.symbols if cons.us is None else cons.us
    return [s for s in pool if etf_holdings_rs.is_us_symbol(s)]


def members_from_cache(
    output_dir: Path, today: date, etfs: list[str], max_age_days: int = MAX_AGE_DAYS
) -> dict[str, list[str]]:
    """``{etf: US symbols}`` from the constituent caches, today's first and
    then back ``max_age_days`` days — per ETF, the latest cache that has it."""
    import etf_holdings_rs

    want = set(etfs)
    out: dict[str, list[str]] = {}
    for back in range(max_age_days + 1):
        if len(out) == len(want):
            break
        cache = etf_holdings_rs.load_cache(output_dir, today - timedelta(days=back))
        for etf, cons in cache.items():
            if etf in want and etf not in out:
                members = _us_members(cons)
                if members:
                    out[etf] = members
    return out


def write_state(
    output_dir: Path,
    today: date,
    ranked_etfs: list[str],
    names: dict[str, str],
    max_age_days: int = MAX_AGE_DAYS,
) -> Path | None:
    """Write the sections file: ``ranked_etfs`` in the order given (strongest
    first), each with its US constituents; an ETF without any is left out.
    Returns the path, or None when no ETF had constituents — the previous
    file then stays (an empty one would un-section the list for nothing)."""
    members = members_from_cache(output_dir, today, ranked_etfs, max_age_days)
    sections = [
        {"etf": etf, "name": names.get(etf, ""), "symbols": members[etf]}
        for etf in ranked_etfs if etf in members
    ]
    if not sections:
        logger.warning(f"[{_LABEL}] no constituents in the caches; state left as is")
        return None
    path = state_path(output_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps({"as_of": today.isoformat(), "sections": sections},
                   ensure_ascii=False, indent=0),
        encoding="utf-8",
    )
    os.replace(tmp, path)   # a watchdog kill never leaves a truncated file
    logger.info(
        f"[{_LABEL}] {len(sections)}/{len(ranked_etfs)} ETFs, "
        f"{len({s for sec in sections for s in sec['symbols']})} stocks -> {path}"
    )
    return path


def load_state(
    output_dir: Path, now: date, max_age_days: int = MAX_AGE_DAYS
) -> list[dict] | None:
    """The sections list (strongest ETF first), or None when the file is
    missing, unreadable, malformed or older than ``max_age_days``."""
    path = state_path(output_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        as_of = date.fromisoformat(raw["as_of"])
        sections = [
            {"etf": str(s["etf"]), "name": str(s.get("name") or ""),
             "symbols": [str(x) for x in s["symbols"]]}
            for s in raw["sections"]
        ]
    except FileNotFoundError:
        return None
    except Exception as e:  # corrupt JSON, wrong shape
        logger.warning(f"[{_LABEL}] ignoring unreadable {path.name}: {e}")
        return None
    if (now - as_of).days > max_age_days:
        logger.warning(
            f"[{_LABEL}] {path.name} is from {as_of} (> {max_age_days} days); not used"
        )
        return None
    return sections


def build_layout(tickers: list[str], sections: list[dict], other: str = OTHER) -> list[str]:
    """``tickers`` as a TradingView symbols array with ``###`` headers.

    Each ticker goes under the first section (= strongest ETF) that holds
    it; sections keep their order, tickers are alphabetical inside, the
    unmatched ones follow under ``other``. No match at all → the sorted
    tickers, no headers. Tickers are written back exactly as given."""
    owner: dict[str, int] = {}
    for i, sec in enumerate(sections):
        for sym in sec["symbols"]:
            owner.setdefault(_canon(sym), i)
    groups: dict[int, list[str]] = {}
    rest: list[str] = []
    for t in sorted({t.strip() for t in tickers if t.strip()}):
        i = owner.get(_canon(t))
        if i is None:
            rest.append(t)
        else:
            groups.setdefault(i, []).append(t)
    if not groups:
        return rest
    out: list[str] = []
    for i in sorted(groups):
        out.append(SECTION_PREFIX + section_label(sections[i]["etf"], sections[i]["name"]))
        out.extend(groups[i])
    if rest:
        out.append(SECTION_PREFIX + other)
        out.extend(rest)
    return out


def layout_for(tickers: list[str], output_dir: Path, now: date) -> list[str]:
    """Entry point for the sync: the layout from the saved state; without a
    usable state the plain sorted list (which also clears old headers)."""
    return build_layout(tickers, load_state(output_dir, now) or [])
