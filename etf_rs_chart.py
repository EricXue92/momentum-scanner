"""RS tables page for the daily ETF RS ranking (``etf_rs``): 3M + 6M + 12M windows.

The dated ``TV/US/<date>_ETF_rs_3m.txt`` snapshots age out after 5 days and carry
no scores, so they cannot show how the ranking evolved. This module instead
**recomputes** the relative score for every past trading day from the same
klines ``run_etf_rs`` already fetched (no extra network call, no state file)
and renders one self-contained HTML page:

``output/Reports/ETF/etf_rs_trend.html`` — two tables side by side, no chart
(the line chart, its span / Y-axis / rank-difference controls and the pinning
were removed on 2026-12-01, user decision → decisions; the file and module
names are historical):

* **持续走强** (persistence): the number of the last 63 trading days on which
  an ETF ranked inside the top 10 on both the 3M and the 6M window, with
  today's two ranks, the 3M rank's 10-session change and a state — a name
  that led for months and dipped last week still leads this table, where
  today's ranking has already dropped it. Clicking a row highlights that
  ETF in the other table and jumps to it, whatever window is shown there.
* **当日排名**: today's ranking on the window picked on the page (3M / 6M /
  12M) — rank, day-over-day move, RS percentile, excess return, the rank on
  all three windows, each ETF's 前十大持仓 and its ``3M强:`` line.

The percentile is **within the ETF set** (like the daily ranking), so RS >= 90
is by construction the top ~10% of the list — about 5 of 52 names.

Deliberately **undated and overwritten** every run: the page carries its whole
history, so dated copies would be pure duplicates (and no cleanup rule is
needed — ``_RETENTION_RULES`` never matches it).

History is recomputed with *today's* ticker list and split/dividend-adjusted
closes, so a past day can sit a place or two off that day's ``.txt``; the last
day matches today's ranking exactly (same klines, same algorithm). The history
is still embedded in full: the persistence count and the day-over-day / 10-day
moves are computed in the page from it.

Three windows: the **3M** ladder of the ``.txt``, a **6M** ladder
(``WEIGHTS_6M_BARS`` — the 3M weights on two-month steps, 127 bars minimum;
page-only, added 2026-12-01 → decisions) and a **12M** ladder
(``WEIGHTS_12M_BARS`` — the IBD quarters of ``us_rs_12m``, 253 bars minimum).
The 12M window replaced the 1M weekly ladder on 2026-11-24 (→ decisions).

**Three languages** (2026-12-02, user decision → decisions): a switch at the
top right, English by default, 简体 / 繁體 one click away, remembered in
``localStorage``. The page is written in Simplified Chinese — every UI string
in the script is its own message key, with the English and Traditional forms
in ``MSG``. Data text (ETF names, holdings) travels in the payload's ``tr``
block: English from ``[etf_rs.names_en]`` and the ``[etf_rs.terms_en]``
glossary applied to the one Chinese holdings table (so a holdings refresh
never leaves a stale English copy), Traditional from OpenCC ``s2hk``. Anything
without a translation shows in Simplified.

**Few words on the page** (2026-12-03 redesign → decisions): a two-sentence
intro, card heads of a title plus one sentence, and everything else that
explains — definitions, the three formulas, the five states, the build date —
in a ``<details>`` that starts closed. System fonts only, so the file stays
self-contained.

Soft-fail by design: ``run_etf_rs`` wraps the call, a failure only warns.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

import us_rs_12m
import us_rs_3m

logger = logging.getLogger("momentum_scanner")

_LABEL = "ETF RS"
_SUBDIR = Path("Reports") / "ETF"
_FILENAME = "etf_rs_trend.html"
_DATA_SLOT = "__ETF_RS_DATA__"

#: 12M ladder in bars: 0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252 — the quarter
#: weights of the stock-universe 12M table (``us_rs_12m.WEIGHTS_12M``), scored
#: here like the 3M ladder (weighted return minus the benchmark's, 253 bars
#: minimum — an ETF listed for less than a year has no 12M value, where the
#: cloud table would measure it from its first bar). Within one day the order
#: is the same as the cloud's (1 + s) / (1 + s_SPY) ratio.
WEIGHTS_12M_BARS: list[tuple[int, float]] = [
    (q * us_rs_12m.BARS_PER_QUARTER, w) for q, w in us_rs_12m.WEIGHTS_12M]

#: 6M ladder: 0.4·R42 + 0.3·R84 + 0.3·R126 — the 3M weights (0.4 / 0.3 / 0.3)
#: on two-month steps instead of one-month ones, 127 bars minimum. Exists on
#: this page only (user decision 2026-12-01): no cloud table, no gate, no
#: ``.txt`` uses it. Its weights are its own constant — a later change to
#: ``us_rs_3m.WEIGHTS_3M`` does not move it.
WEIGHTS_6M: list[tuple[int, float]] = [(2, 0.4), (4, 0.3), (6, 0.3)]
WEIGHTS_6M_BARS: list[tuple[int, float]] = us_rs_3m._months_to_bars(WEIGHTS_6M)


def _ticker_scores(df: pd.DataFrame | None,
                   weights_bars: list[tuple[int, float]] | None = None) -> pd.Series:
    """Absolute score for every bar of one kline, indexed by naive date.

    Same arithmetic as ``us_rs_3m._score_from_kline_bars`` applied to the
    kline truncated at each bar: offsets count the ticker's **own** rows, NaN
    before the (max lag + 1)th bar (64 for the default 3M ladder, 127 for
    ``WEIGHTS_6M_BARS``, 253 for ``WEIGHTS_12M_BARS``) and wherever a close
    involved is non-positive."""
    if weights_bars is None:
        weights_bars = us_rs_3m._months_to_bars(us_rs_3m.WEIGHTS_3M)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    idx = pd.DatetimeIndex(pd.to_datetime(df["time_key"]))
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    closes = pd.Series(df["close"].astype(float).to_numpy(), index=idx.normalize())
    closes = closes[~closes.index.duplicated(keep="last")].sort_index()
    last = closes.to_numpy()
    score = np.zeros(len(last))
    valid = last > 0
    with np.errstate(divide="ignore", invalid="ignore"):
        for lag, weight in weights_bars:
            past = np.full(len(last), np.nan)
            if lag < len(last):
                past[lag:] = last[:-lag]
            valid &= past > 0
            score += weight * (last / past - 1.0)
    score[~valid] = np.nan
    return pd.Series(score, index=closes.index)


def score_history(
    klines: dict[str, pd.DataFrame],
    tickers: list[str],
    benchmark: str,
    max_days: int | None = None,
    weights_bars: list[tuple[int, float]] | None = None,
) -> pd.DataFrame:
    """Benchmark-relative score per trading day (index) and ticker (columns,
    in ``tickers`` order) — each row is what ``etf_rs.rank_etfs`` would have
    scored on klines truncated to that day. ``weights_bars`` None = the 3M
    ladder; ``WEIGHTS_6M_BARS`` / ``WEIGHTS_12M_BARS`` = the 6M two-month
    ladder / the 12M quarter ladder.

    The calendar is the benchmark's scorable days. A ticker with no bar on a
    day carries its latest earlier bar (the daily run scores whatever its last
    row is); days before its first scorable bar (the 64th on 3M) are NaN. Tickers that are never scorable
    are left out. A missing/unscorable benchmark falls back to absolute scores
    on the union calendar, like the daily ranking."""
    cols = {t: _ticker_scores(klines[t], weights_bars) for t in tickers if t in klines}
    cols = {t: s for t, s in cols.items() if s.notna().any()}
    if not cols:
        return pd.DataFrame()
    bench = _ticker_scores(klines.get(benchmark), weights_bars).dropna()
    if bench.empty:
        calendar = pd.DatetimeIndex(sorted(set().union(*(s.index for s in cols.values()))))
    else:
        calendar = bench.index
    frame = pd.DataFrame({t: s.reindex(calendar, method="ffill") for t, s in cols.items()})
    if not bench.empty:
        frame = frame.sub(bench, axis=0)
    frame = frame.dropna(how="all")
    return frame.tail(max_days) if max_days else frame


def percentile_history(history: pd.DataFrame) -> pd.DataFrame:
    """0-99 RS percentile per day among the tickers scored that day — the
    formula of ``us_rs_3m.compute_us_rs_3m_table`` (average-rank pct x 99,
    rounded), so each row equals that day's ``rs_percentile`` column.
    **Within the ETF set**, like the daily ranking; unscored days are <NA>."""
    pct = history.rank(axis=1, method="average", pct=True) * 99
    return pct.round().astype("Int64")


def _aligned_window(hist: pd.DataFrame | None,
                    like: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(scores, percentiles) of another window's history on ``like``'s
    calendar and columns. The percentile is taken over that window's own
    scored set before aligning; no history → all-NaN frames."""
    if hist is None or hist.empty:
        empty = pd.DataFrame(index=like.index, columns=like.columns, dtype=float)
        return empty, empty
    return (hist.reindex(index=like.index, columns=like.columns),
            percentile_history(hist).reindex(index=like.index, columns=like.columns))


_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_hant = None   # OpenCC("s2hk") once loaded; False once loading failed


def to_hant(text: str) -> str:
    """Simplified → Traditional Chinese (OpenCC ``s2hk``: phrase-aware, Hong
    Kong forms — 斗山 stays 斗山, 台湾 → 台灣). Soft: without the library, or
    on a conversion error, the text comes back unchanged."""
    global _hant
    if not text or not _CJK_RE.search(text):
        return text
    if _hant is None:
        try:
            from opencc import OpenCC
            _hant = OpenCC("s2hk")
        except Exception as e:
            logger.warning(f"[{_LABEL}] OpenCC unavailable, 繁體 view stays Simplified: {e}")
            _hant = False
    if _hant is False:
        return text
    try:
        return _hant.convert(text)
    except Exception as e:
        logger.warning(f"[{_LABEL}] Traditional conversion failed for {text!r}: {e}")
        return text


def to_english(text: str, terms: dict[str, str]) -> str:
    """A holdings string in English: every ``terms`` key (the
    ``[etf_rs.terms_en]`` glossary, longest first, so 三星SDI wins over a
    shorter key) replaced by its value, ``、`` → ``, `` and a space before a
    ``(`` glued to a code — ``005930(三星电子)`` → ``005930 (Samsung
    Electronics)``. Text the glossary does not cover stays as written."""
    for zh in sorted(terms, key=len, reverse=True):
        text = text.replace(zh, terms[zh])
    text = text.replace("、", ", ")
    return re.sub(r"(?<=[^\s(])\(", " (", text)


def translations(
    tickers: list[str],
    names: dict[str, str],
    holdings: dict[str, str],
    names_en: dict[str, str] | None = None,
    terms_en: dict[str, str] | None = None,
) -> dict[str, dict[str, dict[str, str]]]:
    """The payload's ``tr`` block: ``{"en" | "hant": {ticker: {"name": …,
    "holdings": …}}}`` — only the fields that differ from the Simplified
    text, so the page falls back to that for whatever is absent. Logs the
    ETFs whose English view still shows Chinese (no ``names_en`` entry, or a
    holdings fragment the glossary lacks)."""
    names_en, terms_en = names_en or {}, terms_en or {}
    en: dict[str, dict[str, str]] = {}
    hant: dict[str, dict[str, str]] = {}
    untranslated: list[str] = []
    for t in tickers:
        zh = {"name": names.get(t, ""), "holdings": holdings.get(t, "")}
        e = {"name": names_en.get(t, ""), "holdings": to_english(zh["holdings"], terms_en)}
        h = {f: to_hant(v) for f, v in zh.items()}
        if (_CJK_RE.search(zh["name"]) and not e["name"]) or _CJK_RE.search(e["holdings"]):
            untranslated.append(t)
        for out, tr in ((en, e), (hant, h)):
            diff = {f: v for f, v in tr.items() if v and v != zh[f]}
            if diff:
                out[t] = diff
    if untranslated:
        logger.info(f"[{_LABEL}] English view shows Chinese for (add to [etf_rs.names_en] / "
                    f"[etf_rs.terms_en]): {untranslated}")
    return {"en": en, "hant": hant}


def render_html(
    history: pd.DataFrame,
    names: dict[str, str],
    holdings: dict[str, str],
    benchmark: str,
    today: date,
    top_n: int = 20,
    history_12m: pd.DataFrame | None = None,
    extras: dict[str, str] | None = None,
    history_6m: pd.DataFrame | None = None,
    names_en: dict[str, str] | None = None,
    terms_en: dict[str, str] | None = None,
    weighting: dict[str, str] | None = None,
) -> str:
    """The self-contained page. Series keep ``history``'s column order (the
    caller passes today's ranking order, strongest first); per day it embeds
    the 0-99 RS percentile (``p``) and the raw relative score in percent
    (``s``) of the 3M ladder, plus the same for the 6M ladder (``p6`` /
    ``s6``, from ``history_6m``) and the 12M ladder (``p12`` / ``s12``, from
    ``history_12m``), both aligned to ``history``'s calendar and columns,
    unscored days as null. ``extras`` is the per-ETF
    ``3M强: A > B …`` line of the ``.txt`` (``etf_holdings_rs``), embedded
    verbatim as ``strong`` ("" when absent) and shown under the holdings
    in the 当日排名 table. ``names_en`` / ``terms_en`` feed the English side
    of the ``tr`` block (``translations``); the series themselves stay in
    Simplified Chinese. ``weighting`` (ticker → 等权 / 市值加权 / 规则加权 /
    主动管理 / 单一资产, ``[etf_rs.weighting]``) is embedded as ``w`` ("" when
    absent) and drawn as a small tag after the ticker in both tables; the
    word is a message key of the page, so it follows the language switch."""
    pct = percentile_history(history)
    h6, p6 = _aligned_window(history_6m, history)
    h12, p12 = _aligned_window(history_12m, history)
    payload = {
        "generated": today.isoformat(),
        "benchmark": benchmark,
        "top_n": top_n,
        "dates": [d.strftime("%Y-%m-%d") for d in history.index],
        "tr": translations(list(history.columns), names, holdings, names_en, terms_en),
        "series": [
            {
                "t": t,
                "name": names.get(t, ""),
                "holdings": holdings.get(t, ""),
                "strong": (extras or {}).get(t, ""),
                "w": (weighting or {}).get(t, ""),
                "s": [None if pd.isna(v) else round(float(v) * 100, 2) for v in history[t]],
                "p": [None if pd.isna(v) else int(v) for v in pct[t]],
                "s6": [None if pd.isna(v) else round(float(v) * 100, 2) for v in h6[t]],
                "p6": [None if pd.isna(v) else int(v) for v in p6[t]],
                "s12": [None if pd.isna(v) else round(float(v) * 100, 2) for v in h12[t]],
                "p12": [None if pd.isna(v) else int(v) for v in p12[t]],
            }
            for t in history.columns
        ],
    }
    # "<" never appears raw, so config text cannot close the <script> block.
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return _TEMPLATE.replace(_DATA_SLOT, data)


def write_trend_chart(
    klines: dict[str, pd.DataFrame],
    tickers: list[str],
    benchmark: str,
    names: dict[str, str],
    holdings: dict[str, str],
    output_dir: Path,
    today: date,
    top_n: int = 20,
    extras: dict[str, str] | None = None,
    names_en: dict[str, str] | None = None,
    terms_en: dict[str, str] | None = None,
    weighting: dict[str, str] | None = None,
) -> Path | None:
    """Write ``Reports/ETF/etf_rs_trend.html`` (overwritten every run) for
    ``tickers`` in the given order — 3M history plus the 6M and 12M ladders'
    on the same calendar. The page starts on the first day the 12M ladder is
    scorable (the benchmark's 253rd bar), so both windows cover the same
    span; with too little history for any 12M score it falls back to the
    whole 3M calendar and the 12M values are null. A ticker with 64-252
    bars keeps its 3M line with null 12M values; likewise the 6M values are
    null before a ticker's (and the benchmark's) 127th bar — the 6M window
    never moves the page's start. No 3M history → no file, None."""
    history = score_history(klines, tickers, benchmark)
    if history.empty:
        logger.warning(f"[{_LABEL}] no score history; trend chart not written")
        return None
    history_12m = score_history(klines, tickers, benchmark, weights_bars=WEIGHTS_12M_BARS)
    if not history_12m.empty:
        trimmed = history.loc[history_12m.index[0]:].dropna(axis=1, how="all")
        if not trimmed.empty:
            history = trimmed
    history_12m = history_12m.reindex(index=history.index, columns=history.columns)
    history_6m = score_history(klines, tickers, benchmark, weights_bars=WEIGHTS_6M_BARS)
    target = output_dir / _SUBDIR
    target.mkdir(parents=True, exist_ok=True)
    out = target / _FILENAME
    out.write_text(render_html(history, names, holdings, benchmark, today, top_n, history_12m,
                               extras=extras, history_6m=history_6m,
                               names_en=names_en, terms_en=terms_en, weighting=weighting),
                   encoding="utf-8")
    logger.info(
        f"[{_LABEL}] trend chart: {len(history.columns)} ETFs x {len(history)} days "
        f"({history.index[0]:%Y-%m-%d} → {history.index[-1]:%Y-%m-%d}) -> {out}"
    )
    return out


_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ETF Relative Strength: Persistent Leaders / Daily Ranking</title>
<style>
:root {
  color-scheme: light;
  --page: #f1f4f1; --surface: #ffffff; --band: #e9eeea;
  --ink: #16221c; --ink2: #47554d; --muted: #66736b;
  --grid: #e1e7e2; --border: #d2dbd5;
  --up: #0a6a41; --down: #b8372e; --mend: #2f7f5a; --hl: #ffeaa6;
  --lead: #e6f6ec; --lead-on: #d3efdd; --lead-track: rgba(10,106,65,0.16); --on-up: #ffffff;
  --pot: #e7effb; --pot-on: #d5e3f8; --rise: #1d5cb8; --on-rise: #ffffff;
  --track: #e4eae5; --fill: #a3b0a8;
  /* text: Avenir Next where it exists; figures: a DIN face, the lettering of scoreboards */
  --ui: "Avenir Next", "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
  --fig: "DIN Alternate", "Bahnschrift", "Avenir Next", "Segoe UI", system-ui, -apple-system, sans-serif;
}
:root:lang(zh-Hant) {
  --ui: "Avenir Next", "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, "PingFang HK", "PingFang TC", "Microsoft JhengHei", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --page: #0f1512; --surface: #171f1b; --band: #1f2924;
    --ink: #edf2ee; --ink2: #b6c1ba; --muted: #8b978f;
    --grid: #27312b; --border: #323e37;
    --up: #56c593; --down: #f08276; --mend: #8fd3b0; --hl: #4d4215;
    --lead: #183428; --lead-on: #1e4333; --lead-track: rgba(86,197,147,0.22); --on-up: #0f1512;
    --pot: #18283f; --pot-on: #1f3452; --rise: #82b4f6; --on-rise: #0f1512;
    --track: #2a352f; --fill: #617067;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--page); color: var(--ink);
  font: 14px/1.5 var(--ui);
}
.wrap { max-width: 1560px; margin: 0 auto; padding: 28px 20px 40px; }
.top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }
.top .seg { flex: none; margin-top: 4px; }
h1 { font-size: 27px; line-height: 1.15; font-weight: 600; letter-spacing: -0.01em; margin: 0; }
.sub { color: var(--ink2); margin: 8px 0 0; font-size: 15px; }
.sub .asof { color: var(--muted); }

.seg { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; background: var(--surface); }
.seg button {
  font: inherit; font-size: 12.5px; color: var(--ink2); background: none; border: 0;
  padding: 4px 11px; cursor: pointer; border-left: 1px solid var(--border);
}
.seg button:first-child { border-left: 0; }
.seg button:hover { background: var(--band); }
.seg button[aria-pressed="true"] { background: var(--ink); color: var(--surface); font-weight: 600; }
button:focus-visible, summary:focus-visible { outline: 2px solid var(--up); outline-offset: -2px; }

/* "how to read this page": the definitions and formulas, closed until asked for */
.guide { margin: 10px 0 18px; }
.guide summary { display: inline-block; cursor: pointer; color: var(--up); font-weight: 600; font-size: 13.5px;
  padding: 3px 0; list-style: none; border-radius: 4px; }
.guide summary::-webkit-details-marker { display: none; }
.guide summary::before { content: "+"; display: inline-block; width: 1em; font-family: var(--fig); }
.guide[open] summary::before { content: "\2212"; }
.guide summary:hover { text-decoration: underline; text-underline-offset: 3px; }
.guide .gbox { margin-top: 8px; padding: 18px 20px 14px; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.guide dl { margin: 0; columns: 300px 3; column-gap: 40px; }
.guide dl > div { break-inside: avoid; padding-bottom: 16px; }
.guide dt { font-weight: 600; margin-bottom: 3px; }
.guide dd { margin: 0; color: var(--ink2); font-size: 13.5px; }
.guide dd.f { font-variant-numeric: tabular-nums; color: var(--ink); }
.guide dd b { font-weight: 650; margin-right: 6px; }
.guide .built { margin: 16px 0 0; padding-top: 10px; border-top: 1px solid var(--grid); color: var(--muted); font-size: 12.5px; }

/* two tables side by side, each scrolling inside its own card */
.grid { display: grid; grid-template-columns: minmax(0, 6fr) minmax(0, 4fr); gap: 20px; align-items: start; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  position: sticky; top: 16px; max-height: calc(100vh - 32px); overflow: auto; }
.chead { position: sticky; top: 0; z-index: 1; background: var(--surface); border-bottom: 1px solid var(--border); }
.ctitle { display: flex; justify-content: space-between; align-items: center; gap: 8px 12px; flex-wrap: wrap; min-height: 46px; padding: 16px 18px 0; }
.card h2 { font-size: 17px; line-height: 1.25; font-weight: 600; margin: 0; }
.cnote { margin: 4px 0 0; padding: 0 18px; color: var(--ink2); font-size: 13px; }
@media (max-width: 1020px) {
  .grid { grid-template-columns: minmax(0, 1fr); }
  .card { position: static; max-height: none; }
}
.up { color: var(--up); } .down { color: var(--down); } .flat { color: var(--muted); } .mend { color: var(--mend); }
.rise { color: var(--rise); }

/* table rows; header cells sit on the same grid as the rows of their table */
.pt { grid-template-columns: 28px minmax(0, 1fr) 128px 68px 70px 70px; column-gap: 12px; }
.rt { grid-template-columns: 28px 38px minmax(0, 1fr) 34px 58px 92px; column-gap: 10px; }
.thead { display: grid; align-items: end; padding: 12px 18px 7px; font-size: 11.5px; line-height: 1.3; color: var(--muted);
  white-space: pre-line; text-align: right; }
.thead .l { text-align: left; }
.row { display: grid; align-items: baseline; padding: 7px 18px; border-bottom: 1px solid var(--grid); }
.row:hover { background: var(--band); }
/* 领先中 (inside the top band on both windows today): a light green fill on the row
   (green, not the grey-green of the .split bands) and the state as a solid pill; no
   edge bar (user) — before .row.sel, so a selected row keeps its own colour */
.row.lead { background: var(--lead); }
.row.lead:hover { background: var(--lead-on); }
.row.lead .state { justify-self: end; padding: 1px 8px; border-radius: 999px; background: var(--up); color: var(--on-up); font-weight: 700; }
/* 有潜力 (not leading; 3M rank inside the band after a POT_MIN-place climb, or outside
   both bands after a climb of more than POT_FAR places): the same treatment in a
   blue of its own, so the two states read apart at a glance */
.row.pot { background: var(--pot); }
.row.pot:hover { background: var(--pot-on); }
.row.pot .state { justify-self: end; padding: 1px 8px; border-radius: 999px; background: var(--rise); color: var(--on-rise); font-weight: 700; }
/* 持续走强 rows are buttons: a click selects the ETF in the 当日排名 table */
button.row { width: 100%; text-align: left; font: inherit; color: inherit; background: none;
  border: 0; border-bottom: 1px solid var(--grid); cursor: pointer; }
.row.sel { background: var(--hl); box-shadow: inset 3px 0 0 var(--ink); }
.row .rk { color: var(--muted); font-family: var(--fig); font-variant-numeric: tabular-nums; text-align: right; }
.row .who { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row .tk { font-weight: 650; letter-spacing: 0.01em; }
.row .nm { color: var(--ink2); margin-left: 7px; }
/* weighting tag ([etf_rs.weighting]): right after the ticker, so a long name never cuts it off */
.row .wt { position: relative; top: -1px; margin-left: 6px; padding: 0 5px; border-radius: 4px;
  border: 1px solid color-mix(in srgb, currentColor 38%, transparent);
  color: var(--muted); font-size: 10.5px; font-weight: 500; letter-spacing: 0; white-space: nowrap; }
/* the ranking table's ETF cell is narrow: with the tag in it a long name wraps instead of being cut */
.row.rt .who { white-space: normal; }
.row .num, .row .state { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; font-size: 13px; }
.row .big { font-family: var(--fig); font-size: 16px; line-height: 1.2; font-weight: 700; }
.row .state { font-size: 12px; font-weight: 650; }
/* 天数 cell: the count, and a bar of the same count out of the whole span */
.row .days { display: flex; align-items: baseline; justify-content: flex-end; gap: 10px; }
.row .days .big { min-width: 22px; }
.meter { flex: 1; align-self: center; height: 5px; border-radius: 3px; background: var(--track); overflow: hidden; }
.meter i { display: block; height: 100%; border-radius: 3px; background: var(--fill); }
.row.lead .meter i { background: var(--up); }
.row.lead .meter { background: var(--lead-track); }
.row.lead .rk { color: var(--ink2); }
.row.pot .rk { color: var(--ink2); }
.row.sel .meter { background: rgba(0,0,0,0.12); }
.row .hd { grid-column: 3 / -1; color: var(--muted); font-size: 12px; margin-top: 2px; }
.row .st { grid-column: 3 / -1; color: var(--ink); font-size: 13.5px; margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--down); font-variant-numeric: tabular-nums; }
.row.rest .tk { font-weight: 500; }
.split { padding: 6px 18px; font-size: 12px; color: var(--ink2); background: var(--band); border-bottom: 1px solid var(--grid); }

/* phones: the name goes under the ticker, the bar goes, and the three-window
   ranks of the ranking table drop to a line of their own */
@media (max-width: 600px) {
  .wrap { padding: 18px 12px 28px; }
  h1 { font-size: 20px; }
  .ctitle { padding: 14px 12px 0; } .cnote { padding: 0 12px; }
  .thead { padding: 10px 12px 6px; } .row { padding: 8px 12px; } .split { padding: 6px 12px; }
  .pt { grid-template-columns: 20px minmax(0, 1fr) 26px 54px 40px 64px; column-gap: 7px; }
  .rt { grid-template-columns: 20px 30px minmax(0, 1fr) 30px 54px; column-gap: 7px; }
  .row .who { white-space: normal; }
  .row .nm { display: block; margin-left: 0; font-size: 12px; line-height: 1.3; }
  .meter { display: none; }
  .thead.rt span:nth-child(6) { display: none; }
  .row .wr { grid-column: 3 / -1; text-align: left; color: var(--ink2); font-size: 12px; margin-top: 2px; }
  .row .wr::before { content: attr(data-label) " "; color: var(--muted); }
}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <h1 id="title">ETF Relative Strength</h1>
    <span class="seg" id="lang"></span>
  </div>
  <p class="sub"><span id="sub"></span><span class="asof" id="asof"></span></p>
  <details class="guide">
    <summary id="guide-sum"></summary>
    <div class="gbox">
      <dl id="guide-body"></dl>
      <p class="built" id="built"></p>
    </div>
  </details>
  <div class="grid">
    <section class="card">
      <div class="chead">
        <div class="ctitle"><h2 id="persist-title"></h2></div>
        <p class="cnote" id="persist-note"></p>
        <div class="thead pt" id="persist-head"></div>
      </div>
      <div id="persist-rows"></div>
    </section>
    <section class="card">
      <div class="chead">
        <div class="ctitle"><h2 id="rank-title"></h2><span class="seg" id="win"></span></div>
        <p class="cnote" id="rank-note"></p>
        <div class="thead rt" id="rank-head"></div>
      </div>
      <div id="rank-rows"></div>
    </section>
  </div>
</div>
<script id="etf-rs-data" type="application/json">__ETF_RS_DATA__</script>
<script>
(function () {
  'use strict';
  const D = JSON.parse(document.getElementById('etf-rs-data').textContent);
  const S = D.series, dates = D.dates, n = dates.length, N = S.length, last = n - 1;
  const TOP = Math.min(D.top_n, N);
  const WINS = [['3 个月 RS', '3m'], ['6 个月 RS', '6m'], ['12 个月 RS', '12m']];
  const RS_LINE = 90;

  // rank of every series on every day (1 = strongest) per window; ties keep
  // payload order, which is today's 3M ranking order.
  function rankTable(key) {
    const R = S.map(() => new Array(n).fill(null));
    for (let i = 0; i < n; i++) {
      const order = [];
      for (let k = 0; k < N; k++) if (S[k][key][i] != null) order.push(k);
      order.sort((a, b) => (S[b][key][i] - S[a][key][i]) || (a - b));
      order.forEach((k, j) => { R[k][i] = j + 1; });
    }
    return R;
  }
  const ranks3 = rankTable('s'), ranks6 = rankTable('s6'), ranks12 = rankTable('s12');
  // RS windows: score key, percentile key, rank table, label.
  const WIN = {
    '3m': { sk: 's', pk: 'p', ranks: ranks3, label: '3 个月' },
    '6m': { sk: 's6', pk: 'p6', ranks: ranks6, label: '6 个月' },
    '12m': { sk: 's12', pk: 'p12', ranks: ranks12, label: '12 个月' },
  };

  const store = {
    get(key, dflt) {
      try { const v = localStorage.getItem('etfrs.' + key); return v == null ? dflt : JSON.parse(v); }
      catch (e) { return dflt; }
    },
    set(key, v) { try { localStorage.setItem('etfrs.' + key, JSON.stringify(v)); } catch (e) { /* private mode */ } },
  };
  // which window the 当日排名 table ranks on; sel = the series picked by
  // clicking a 持续走强 row (index into S, null = none)
  // ---------- language: English (default) / 简体 / 繁體 ----------
  // The page is written in Simplified Chinese: every UI string below is its
  // own message key, and MSG holds its English and Traditional forms ({x} =
  // a value t() fills in). A key or form missing from MSG shows as written.
  const LANGS = [['EN', 'en'], ['简体', 'zh'], ['繁體', 'hant']];
  const HTML_LANG = { en: 'en', zh: 'zh-Hans', hant: 'zh-Hant' };
  const MSG = {
    'ETF 相对强度': { en: 'ETF Relative Strength', hant: 'ETF 相對強度' },
    'ETF 相对强度：持续走强 / 当日排名': { en: 'ETF Relative Strength: Persistent Leaders / Daily Ranking', hant: 'ETF 相對強度：持續走強 / 當日排名' },
    '看哪些 ETF 跑赢 {bench}，哪些一直领先。': {
      en: 'See which ETFs are beating {bench}, and which have stayed ahead.',
      hant: '看哪些 ETF 跑贏 {bench}，哪些一直領先。',
    },
    '数据截至 {date} 美股收盘，共 {N} 只 ETF。': {
      en: 'Data as of the {date} US close, {N} ETFs.',
      hant: '數據截至 {date} 美股收市，共 {N} 隻 ETF。',
    },
    '怎么看这个页面': { en: 'How to read this page', hant: '怎麼看這個頁面' },
    'RS 评分': { en: 'RS score', hant: 'RS 評分' },
    '0–99 分，99 最强。把这 {N} 只 ETF 按超额涨幅排队得出，只在这份名单内比较，不是全市场排名。': {
      en: '0 to 99, with 99 the strongest. It ranks these {N} ETFs by excess return, within this list only, not against the whole market.',
      hant: '0–99 分，99 最強。把這 {N} 隻 ETF 按超額漲幅排隊得出，只在這份名單內比較，不是全市場排名。',
    },
    'ETF 的加权涨幅减去 {bench} 的加权涨幅。正数就是跑赢 {bench}。': {
      en: 'The ETF’s weighted return minus that of {bench}. Above zero means it beat {bench}.',
      hant: 'ETF 的加權漲幅減去 {bench} 的加權漲幅。正數就是跑贏 {bench}。',
    },
    '三个周期': { en: 'Three windows', hant: '三個週期' },
    '3 个月看短期，6 个月看中期，12 个月看长期。越近的涨幅权重越大：': {
      en: '3 months for the short term, 6 for the medium term, 12 for the long term. Recent gains count more:',
      hant: '3 個月看短期，6 個月看中期，12 個月看長期。越近的漲幅權重越大：',
    },
    'R21 是近 21 个交易日的涨幅，其余类推。': {
      en: 'R21 is the return over the last 21 trading days, and so on.',
      hant: 'R21 是近 21 個交易日的漲幅，其餘類推。',
    },
    '今天 3 个月和 6 个月名次都在前 {top}。': {
      en: 'In the top {top} today on both 3-month and 6-month RS.',
      hant: '今天 3 個月和 6 個月名次都在前 {top}。',
    },
    '未领先，3 个月名次已进前 {top} 且近 {turn} 日上升至少 {pot} 位；或 3 个月和 6 个月名次都在前 {top} 之外，但 3 个月名次近 {turn} 日上升超过 {far} 位。': {
      en: 'Not leading; 3-month rank in the top {top} after climbing {pot} or more places in {turn} sessions, or outside the top {top} on both 3-month and 6-month RS but up more than {far} places in {turn} sessions.',
      hant: '未領先，3 個月名次已進前 {top} 且近 {turn} 日上升至少 {pot} 位；或 3 個月和 6 個月名次都在前 {top} 之外，但 3 個月名次近 {turn} 日上升超過 {far} 位。',
    },
    '未领先，3 个月名次近 {turn} 日上升至少 {min} 位。': {
      en: 'Not leading; 3-month rank up {min} or more places in {turn} sessions.',
      hant: '未領先，3 個月名次近 {turn} 日上升至少 {min} 位。',
    },
    '未领先，3 个月名次近 {turn} 日下降至少 {min} 位。': {
      en: 'Not leading; 3-month rank down {min} or more places in {turn} sessions.',
      hant: '未領先，3 個月名次近 {turn} 日下降至少 {min} 位。',
    },
    '未领先，3 个月名次近 {turn} 日变化不到 {min} 位。': {
      en: 'Not leading; 3-month rank moved less than {min} places in {turn} sessions.',
      hant: '未領先，3 個月名次近 {turn} 日變化不到 {min} 位。',
    },
    '3M强': { en: 'Strongest holdings (3M)', hant: '3M強' },
    '加权方式': { en: 'Weighting', hant: '加權方式' },
    '等权': { en: 'Equal wt', hant: '等權' },
    '市值加权': { en: 'Cap wt', hant: '市值加權' },
    '规则加权': { en: 'Rules', hant: '規則加權' },
    '主动管理': { en: 'Active', hant: '主動管理' },
    '单一资产': { en: 'Single asset', hant: '單一資產' },
    '每只成分股权重大致相同，反映板块里多数股票的表现。': {
      en: 'Every holding has about the same weight; it shows how most stocks in the group are doing.',
      hant: '每隻成分股權重大致相同，反映板塊內多數股票的表現。',
    },
    '市值越大权重越高，多数带单只上限；走势主要由龙头股决定。': {
      en: 'Bigger companies weigh more, most with a per-stock cap; the largest names drive it.',
      hant: '市值越大權重越高，多數帶單隻上限；走勢主要由龍頭股決定。',
    },
    '按指数自己的规则定权重，例如排名、固定档位或业务纯度；既非等权也非市值。': {
      en: 'Weights follow the index’s own rules, such as rank, fixed tiers or business purity; neither equal nor by size.',
      hant: '按指數自己的規則定權重，例如排名、固定檔位或業務純度；既非等權也非市值。',
    },
    '没有固定指数，权重由基金经理决定。': {
      en: 'No fixed index; the manager sets the weights.',
      hant: '沒有固定指數，權重由基金經理決定。',
    },
    '只持有一种资产，例如比特币。': {
      en: 'Holds a single asset, such as bitcoin.',
      hant: '只持有一種資產，例如比特幣。',
    },
    '每只 ETF 的主要美股持仓里，近 3 个月最强的几只，从强到弱。': {
      en: 'The strongest of each ETF’s main US-listed holdings over 3 months, strongest first.',
      hant: '每隻 ETF 的主要美股持倉裏，近 3 個月最強的幾隻，從強到弱。',
    },
    '历史回算 {n} 个交易日。页面生成于 {gen}。': {
      en: 'History covers {n} trading days. Page built {gen}.',
      hant: '歷史回算 {n} 個交易日。頁面生成於 {gen}。',
    },
    '持续走强': { en: 'Persistent leaders', hant: '持續走強' },
    '近 {span} 个交易日里，3 个月和 6 个月名次都在前 {top} 的天数。点一行，可在当日排名里找到它。': {
      en: 'Days out of the last {span} sessions in the top {top} on both 3-month and 6-month RS. Click a row to find it in the daily ranking.',
      hant: '近 {span} 個交易日內，3 個月和 6 個月名次都在前 {top} 的天數。點一行，可在當日排名內找到它。',
    },
    '当日排名': { en: 'Daily ranking', hant: '當日排名' },
    '按 {win} RS 从强到弱。RS 是名单内的 0–99 分；超额是比 {bench} 多涨的幅度。': {
      en: 'Strongest first by {win} RS. RS is a 0–99 score within this list; excess is the return above {bench}.',
      hant: '按 {win} RS 從強到弱。RS 是名單內的 0–99 分；超額是比 {bench} 多漲的幅度。',
    },
    '第 {n} 名之后': { en: 'Rank {n} and below', hant: '第 {n} 名之後' },
    '近 {span} 个交易日没有一天同时进前 {top}': { en: 'No day in the top {top} on both in the last {span} sessions', hant: '近 {span} 個交易日沒有一天同時進前 {top}' },
    'RS {n} 以下': { en: 'RS below {n}' },
    '在当日排名里找到 {etf}': { en: 'Find {etf} in the daily ranking', hant: '在當日排名內找到 {etf}' },
    '3 个月 RS': { en: '3M RS', hant: '3 個月 RS' },
    '6 个月 RS': { en: '6M RS', hant: '6 個月 RS' },
    '12 个月 RS': { en: '12M RS', hant: '12 個月 RS' },
    '3 个月': { en: '3-month', hant: '3 個月' },
    '6 个月': { en: '6-month', hant: '6 個月' },
    '12 个月': { en: '12-month', hant: '12 個月' },
    '排名': { en: '#' },
    '天数': { en: 'Days', hant: '天數' },
    '今天名次\n3M / 6M': { en: 'Rank today\n3M / 6M' },
    '近 {n} 日升降\n3M 名次': { en: '{n}-day move\n3M rank' },
    '状态': { en: 'Status', hant: '狀態' },
    '较前日': { en: '1-day\nmove', hant: '較前日' },
    '超额': { en: 'Excess', hant: '超額' },
    '名次\n3M / 6M / 12M': { en: 'Rank\n3M / 6M / 12M' },
    '名次 3M / 6M / 12M': { en: 'Rank 3M / 6M / 12M' },
    '领先中': { en: 'Leading', hant: '領先中' },
    '有潜力': { en: 'Emerging', hant: '有潛力' },
    '回升中': { en: 'Rising' },
    '回落中': { en: 'Fading' },
    '走平': { en: 'Flat' },
    '新': { en: 'new' },
  };
  const state = {
    win: Object.keys(WIN).includes(store.get('win', '3m')) ? store.get('win', '3m') : '3m',
    lang: LANGS.some(([, value]) => value === store.get('lang', 'en')) ? store.get('lang', 'en') : 'en',
    sel: null,
  };
  function t(key, vars) {
    const m = MSG[key];
    const s = state.lang === 'zh' ? key : (m && m[state.lang]) || key;
    return vars ? s.replace(/\{(\w+)\}/g, (all, name) => name in vars ? vars[name] : all) : s;
  }
  // an ETF's name / holdings in the page language (payload tr block: English
  // from config, Traditional from OpenCC); Simplified when it carries none
  const TR = D.tr || {};
  const loc = (k, field) => {
    const o = (TR[state.lang] || {})[S[k].t];
    return (o && o[field]) || S[k][field];
  };
  // the "3M强: A > B > C" line is tickers plus two fixed bits of Chinese
  const strongLine = s => s.replace('3M强', t('3M强')).replace('(前十大)', state.lang === 'en' ? '(top 10 holdings only)' : '(前十大)');

  const $ = id => document.getElementById(id);
  function h(tag, cls, text, parent) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  const show = r => r == null ? '–' : r;
  const fmtScore = v => v == null ? '–' : (v > 0 ? '+' : '') + v.toFixed(1) + '%';
  const fmtDiff = v => v == null ? '–' : v > 0 ? '▲' + v : v < 0 ? '▼' + (-v) : '=';
  const signCls = v => v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
  // column headers: [label, left-aligned?]
  function header(host, cols) {
    host.replaceChildren();
    cols.forEach(([label, left]) => h('span', left ? 'l' : '', label, host));
  }

  // 持续走强: days of the last PERSIST_DAYS on which a series ranked inside the top
  // PERSIST_TOP on BOTH the 3M and the 6M window. Always these two windows — the
  // RS window control of the other table does not change it.
  const PERSIST_DAYS = 63, PERSIST_TOP = 10, TURN_DAYS = 10, TURN_MIN = 3, POT_MIN = 15, POT_FAR = 20;
  const inBand = r => r != null && r <= PERSIST_TOP;
  const pSpan = Math.min(PERSIST_DAYS, n);
  const persist = S.map((_, k) => {
    let c = 0;
    for (let i = n - pSpan; i < n; i++) if (inBand(ranks3[k][i]) && inBand(ranks6[k][i])) c++;
    return c;
  });
  // 3M rank change over the last TURN_DAYS sessions (positive = moved up)
  const turnOf = k => {
    const a = ranks3[k][Math.max(0, n - 1 - TURN_DAYS)], b = ranks3[k][n - 1];
    return (a == null || b == null) ? null : a - b;
  };
  // where a persistent name stands today: still inside the band on both windows,
  // or out of it and climbing / sliding on the 3M window (a move under TURN_MIN
  // places either way is noise: 走平). 有潜力 comes before the "never had a day
  // inside both bands" return: a name that climbed POT_MIN places into the 3M band
  // has usually not had such a day yet (its 6M rank lags). Second way in: still
  // outside BOTH bands today, but the 3M rank is up more than POT_FAR places
  // (strict) — the climb is big enough to flag before it reaches the top
  function persistState(k) {
    if (inBand(ranks3[k][n - 1]) && inBand(ranks6[k][n - 1])) return ['领先中', 'up'];
    const turn = turnOf(k);
    if (inBand(ranks3[k][n - 1]) && turn >= POT_MIN) return ['有潜力', 'rise'];
    if (!inBand(ranks3[k][n - 1]) && !inBand(ranks6[k][n - 1]) && turn > POT_FAR) return ['有潜力', 'rise'];
    if (!persist[k]) return ['', 'flat'];
    return turn >= TURN_MIN ? ['回升中', 'mend'] : turn <= -TURN_MIN ? ['回落中', 'down'] : ['走平', 'flat'];
  }
  // most days first; ties by today's 3M + 6M rank
  const rankSum = k => (ranks3[k][n - 1] == null ? 999 : ranks3[k][n - 1]) + (ranks6[k][n - 1] == null ? 999 : ranks6[k][n - 1]);
  const byPersist = (a, b) => (persist[b] - persist[a]) || (rankSum(a) - rankSum(b)) || (a - b);

  // ---------- selection: a 持续走强 row picks its ETF in the 当日排名 table ----------
  // Bring a row to the middle of its card's visible part (below the sticky
  // header). The cards scroll on their own on a wide screen; stacked on a
  // narrow one they do not, and the page scrolls instead.
  function reveal(row) {
    const card = row.closest('.card');
    if (card.scrollHeight > card.clientHeight + 1) {
      const head = card.querySelector('.chead').offsetHeight;
      const top = row.offsetTop - head - (card.clientHeight - head - row.offsetHeight) / 2;
      card.scrollTop = Math.max(0, top);   // a jump, not a glide: the far end of the table is ~4000px away
    } else row.scrollIntoView({ block: 'center' });
  }
  // Mark the selected series in both tables; scroll = also bring its 当日排名
  // row into view. The selection is a series, not a row: whatever window the
  // rank table shows, the same ETF stays picked.
  function markSelected(scroll) {
    document.querySelectorAll('.row.sel').forEach(r => r.classList.remove('sel'));
    $('persist-rows').querySelectorAll('.row').forEach(r => r.setAttribute('aria-pressed', String(Number(r.dataset.k) === state.sel)));
    if (state.sel == null) return;
    const pick = host => host.querySelector('.row[data-k="' + state.sel + '"]');
    const left = pick($('persist-rows')), right = pick($('rank-rows'));
    if (left) left.classList.add('sel');
    if (right) { right.classList.add('sel'); if (scroll) reveal(right); }
  }
  function select(k) {
    state.sel = k;
    markSelected(true);
  }

  // weighting tag after the ticker in both tables; the word is a MSG key (no entry → nothing drawn)
  function weightTag(k, who) { if (S[k].w) h('span', 'wt', t(S[k].w), who); }

  // ---------- 持续走强 table: 排名 | ETF | 天数 | 今天名次 3M / 6M | 近 10 日 3M | 状态 ----------
  function renderPersist() {
    const rowsEl = $('persist-rows');
    rowsEl.replaceChildren();
    $('persist-title').textContent = t('持续走强');
    $('persist-note').textContent = t('近 {span} 个交易日里，3 个月和 6 个月名次都在前 {top} 的天数。点一行，可在当日排名里找到它。',
      { span: pSpan, top: PERSIST_TOP });
    let never = false;
    S.map((_, k) => k).sort(byPersist).forEach((k, pos) => {
      if (pos === TOP && N > TOP && persist[k]) h('div', 'split', t('第 {n} 名之后', { n: TOP + 1 }), rowsEl);
      if (!never && !persist[k]) { never = true; h('div', 'split', t('近 {span} 个交易日没有一天同时进前 {top}', { span: pSpan, top: PERSIST_TOP }), rowsEl); }
      const row = h('button', 'row pt' + (pos < TOP && persist[k] > 0 ? '' : ' rest'), null, rowsEl);
      row.type = 'button';
      row.dataset.k = k;
      row.title = t('在当日排名里找到 {etf}', { etf: S[k].t + (S[k].name ? ' ' + loc(k, 'name') : '') });
      row.addEventListener('click', () => select(k));
      h('span', 'rk', persist[k] ? pos + 1 : '–', row);
      const who = h('span', 'who', null, row);
      h('span', 'tk', S[k].t, who);
      weightTag(k, who);
      if (S[k].name) h('span', 'nm', loc(k, 'name'), who);
      // the count, and a bar of it out of the whole span (decoration: the number says it)
      const days = h('span', 'days', null, row);
      const meter = h('span', 'meter', null, days);
      meter.setAttribute('aria-hidden', 'true');
      h('i', '', null, meter).style.width = (pSpan ? persist[k] / pSpan * 100 : 0) + '%';
      h('span', 'num big', persist[k], days);
      h('span', 'num', show(ranks3[k][last]) + ' / ' + show(ranks6[k][last]), row);
      const turn = turnOf(k);   // not "t": that is the translate function here
      h('span', 'num ' + signCls(turn), fmtDiff(turn), row);
      const [word, wcls] = persistState(k);
      if (word === '领先中') row.classList.add('lead');
      if (word === '有潜力') row.classList.add('pot');
      h('span', 'state ' + wcls, t(word), row);
    });
  }

  // ---------- 当日排名 table: 排名 | 较前日 | ETF | RS | 超额 | 名次 3M / 6M / 12M ----------
  // day-over-day move of the active window's rank
  function delta(k, RR) {
    const cur = RR[k][last], prev = last > 0 ? RR[k][last - 1] : null;
    if (cur == null || last === 0) return ['', 'flat'];
    if (prev == null) return [t('新'), 'flat'];
    if (prev === cur) return ['–', 'flat'];
    return prev > cur ? ['▲' + (prev - cur), 'up'] : ['▼' + (cur - prev), 'down'];
  }
  function renderRank() {
    const rowsEl = $('rank-rows');
    rowsEl.replaceChildren();
    const W = WIN[state.win], RR = W.ranks;
    $('win').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.value === state.win)));
    $('rank-title').textContent = t('当日排名');
    $('rank-note').textContent = t('按 {win} RS 从强到弱。RS 是名单内的 0–99 分；超额是比 {bench} 多涨的幅度。',
      { win: t(W.label), bench: D.benchmark });
    const byRank = (a, b) => (RR[a][last] == null) - (RR[b][last] == null) || (RR[a][last] - RR[b][last]) || (a - b);
    let below = false;
    S.map((_, k) => k).sort(byRank).forEach((k, pos) => {
      if (!below && pos > 0 && !(S[k][W.pk][last] >= RS_LINE)) { below = true; h('div', 'split', t('RS {n} 以下', { n: RS_LINE }), rowsEl); }
      if (pos === TOP && N > TOP) h('div', 'split', t('第 {n} 名之后', { n: TOP + 1 }), rowsEl);
      const row = h('div', 'row rt' + (RR[k][last] != null && RR[k][last] <= TOP ? '' : ' rest'), null, rowsEl);
      row.dataset.k = k;
      h('span', 'rk', show(RR[k][last]), row);
      const [txt, cls] = delta(k, RR);
      h('span', 'num ' + cls, txt, row);
      const who = h('span', 'who', null, row);
      h('span', 'tk', S[k].t, who);
      weightTag(k, who);
      if (S[k].name) h('span', 'nm', loc(k, 'name'), who);
      h('span', 'num big', show(S[k][W.pk][last]), row);
      h('span', 'num', fmtScore(S[k][W.sk][last]), row);
      // .wr: on a phone this cell drops to its own line and carries its header as a label
      h('span', 'num wr', Object.values(WIN).map(w => show(w.ranks[k][last])).join(' / '), row)
        .dataset.label = t('名次 3M / 6M / 12M');
      if (S[k].holdings) h('span', 'hd', loc(k, 'holdings'), row);
      // per-ETF strongest US constituents on the 3M ladder (etf_holdings_rs), same text as the .txt
      if (S[k].strong) h('span', 'st', strongLine(S[k].strong), row);
    });
    markSelected(true);
  }

  // ---------- boot ----------
  // everything outside the two tables' rows that carries text: redone on a
  // language switch
  const F3 = '0.4·R21 + 0.3·R42 + 0.3·R63', F6 = '0.4·R42 + 0.3·R84 + 0.3·R126',
    F12 = '0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252';
  // "how to read this page" (closed until opened): one entry per term, each
  // line either plain text, a formula ({f}) or a state word with its meaning
  function renderGuide() {
    const host = $('guide-body');
    host.replaceChildren();
    const entry = (term, lines) => {
      const box = h('div', '', null, host);
      h('dt', '', term, box);
      lines.forEach(line => {
        if (typeof line === 'string') h('dd', '', line, box);
        else if (line.f) h('dd', 'f', line.f, box);
        else { const dd = h('dd', '', null, box); h('b', line.cls, line.word, dd); dd.append(line.text); }
      });
    };
    const band = { top: PERSIST_TOP, turn: TURN_DAYS, min: TURN_MIN, pot: POT_MIN, far: POT_FAR };
    $('guide-sum').textContent = t('怎么看这个页面');
    entry(t('RS 评分'), [t('0–99 分，99 最强。把这 {N} 只 ETF 按超额涨幅排队得出，只在这份名单内比较，不是全市场排名。', { N: N })]);
    entry(t('超额'), [t('ETF 的加权涨幅减去 {bench} 的加权涨幅。正数就是跑赢 {bench}。', { bench: D.benchmark })]);
    entry(t('三个周期'), [t('3 个月看短期，6 个月看中期，12 个月看长期。越近的涨幅权重越大：'),
      { f: '3M = ' + F3 }, { f: '6M = ' + F6 }, { f: '12M = ' + F12 }, t('R21 是近 21 个交易日的涨幅，其余类推。')]);
    entry(t('状态'), [
      { word: t('领先中'), cls: 'up', text: t('今天 3 个月和 6 个月名次都在前 {top}。', band) },
      { word: t('有潜力'), cls: 'rise', text: t('未领先，3 个月名次已进前 {top} 且近 {turn} 日上升至少 {pot} 位；或 3 个月和 6 个月名次都在前 {top} 之外，但 3 个月名次近 {turn} 日上升超过 {far} 位。', band) },
      { word: t('回升中'), cls: 'mend', text: t('未领先，3 个月名次近 {turn} 日上升至少 {min} 位。', band) },
      { word: t('回落中'), cls: 'down', text: t('未领先，3 个月名次近 {turn} 日下降至少 {min} 位。', band) },
      { word: t('走平'), cls: 'flat', text: t('未领先，3 个月名次近 {turn} 日变化不到 {min} 位。', band) }]);
    entry(t('3M强'), [t('每只 ETF 的主要美股持仓里，近 3 个月最强的几只，从强到弱。')]);
    // only when the page carries weighting tags ([etf_rs].show_weighting)
    if (S.some(s => s.w)) entry(t('加权方式'), [
      { word: t('等权'), cls: '', text: t('每只成分股权重大致相同，反映板块里多数股票的表现。') },
      { word: t('市值加权'), cls: '', text: t('市值越大权重越高，多数带单只上限；走势主要由龙头股决定。') },
      { word: t('规则加权'), cls: '', text: t('按指数自己的规则定权重，例如排名、固定档位或业务纯度；既非等权也非市值。') },
      { word: t('主动管理'), cls: '', text: t('没有固定指数，权重由基金经理决定。') },
      { word: t('单一资产'), cls: '', text: t('只持有一种资产，例如比特币。') }]);
    $('built').textContent = t('历史回算 {n} 个交易日。页面生成于 {gen}。', { n: n, gen: D.generated });
  }
  function renderChrome() {
    document.documentElement.lang = HTML_LANG[state.lang];
    document.title = t('ETF 相对强度：持续走强 / 当日排名');
    $('title').textContent = t('ETF 相对强度');
    $('sub').textContent = t('看哪些 ETF 跑赢 {bench}，哪些一直领先。', { bench: D.benchmark });
    // second sentence of the intro: English needs the space between sentences, Chinese does not
    $('asof').textContent = (state.lang === 'en' ? ' ' : '') + t('数据截至 {date} 美股收盘，共 {N} 只 ETF。', { date: dates[last], N: N });
    renderGuide();
    header($('persist-head'), [[t('排名')], ['ETF', true], [t('天数')], [t('今天名次\n3M / 6M')], [t('近 {n} 日升降\n3M 名次', { n: TURN_DAYS })], [t('状态')]]);
    header($('rank-head'), [[t('排名')], [t('较前日')], ['ETF', true], ['RS'], [t('超额')], [t('名次\n3M / 6M / 12M')]]);
    $('lang').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.value === state.lang)));
    $('win').querySelectorAll('button').forEach(b => { b.textContent = t(b.dataset.label); });
  }
  function renderAll() { renderChrome(); renderPersist(); renderRank(); }
  LANGS.forEach(([label, value]) => {
    const b = h('button', '', label, $('lang'));
    b.type = 'button';
    b.dataset.value = value;
    b.lang = HTML_LANG[value];
    b.addEventListener('click', () => { state.lang = value; store.set('lang', value); renderAll(); });
  });
  WINS.forEach(([label, value]) => {
    const b = h('button', '', null, $('win'));
    b.type = 'button';
    b.dataset.label = label;
    b.dataset.value = value;
    b.addEventListener('click', () => { state.win = value; store.set('win', value); renderRank(); });
  });
  renderAll();
})();
</script>
</body>
</html>
"""
