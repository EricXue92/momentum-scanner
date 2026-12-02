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

* **持续走强** (persistence): the number of the last 126 trading days on which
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
    Simplified Chinese."""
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
                               names_en=names_en, terms_en=terms_en),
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
  --page: #f9f9f7; --surface: #fcfcfb; --band: #f3f2ee;
  --ink: #0b0b0b; --ink2: #52514e; --muted: #898781;
  --grid: #e1e0d9; --border: rgba(11,11,11,0.10);
  --up: #006300; --down: #c22f2f; --mend: #8fae7c; --hl: #fdf1bf;
  --lead: rgba(0,99,0,0.055); --lead-on: rgba(0,99,0,0.13);
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --page: #0d0d0d; --surface: #1a1a19; --band: #141413;
    --ink: #ffffff; --ink2: #c3c2b7; --muted: #898781;
    --grid: #2c2c2a; --border: rgba(255,255,255,0.10);
    --up: #0ca30c; --down: #e66767; --mend: #5f7d52; --hl: #3d3610;
    --lead: rgba(12,163,12,0.09); --lead-on: rgba(12,163,12,0.22);
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--page); color: var(--ink);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", "PingFang SC", sans-serif;
}
.wrap { max-width: 1560px; margin: 0 auto; padding: 20px 16px 32px; }
.top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.top .seg { flex: none; }
h1 { font-size: 20px; font-weight: 650; margin: 0; }
.sub { color: var(--ink2); margin: 2px 0 14px; font-size: 13px; }
.seg { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; background: var(--surface); }
.seg button {
  font: inherit; font-size: 12px; color: var(--ink2); background: none; border: 0;
  padding: 3px 9px; cursor: pointer; border-left: 1px solid var(--border);
}
.seg button:first-child { border-left: 0; }
.seg button:hover { background: var(--band); }
.seg button[aria-pressed="true"] { background: var(--ink); color: var(--surface); font-weight: 600; }
button:focus-visible { outline: 2px solid var(--ink2); outline-offset: -2px; }

/* two tables side by side, each scrolling inside its own card */
.grid { display: grid; grid-template-columns: minmax(0, 6fr) minmax(0, 4fr); gap: 16px; align-items: start; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  position: sticky; top: 16px; max-height: calc(100vh - 32px); overflow: auto; }
.chead { position: sticky; top: 0; z-index: 1; background: var(--surface); border-bottom: 1px solid var(--grid); }
.card h2 { font-size: 13px; font-weight: 600; margin: 0; padding: 12px 14px 8px; color: var(--ink2);
  display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
@media (max-width: 1020px) {
  .grid { grid-template-columns: minmax(0, 1fr); }
  .card { position: static; max-height: none; }
}
.up { color: var(--up); } .down { color: var(--down); } .flat { color: var(--muted); } .mend { color: var(--mend); }

/* table rows; header cells sit on the same grid as the rows of their table */
.pt { grid-template-columns: 30px minmax(0, 1fr) 40px 70px 60px 64px; column-gap: 10px; }
.rt { grid-template-columns: 30px 40px minmax(0, 1fr) 34px 60px 96px; column-gap: 10px; }
.thead { display: grid; align-items: end; padding: 0 14px 6px; font-size: 11px; line-height: 1.25; color: var(--muted);
  white-space: pre-line; text-align: right; }
.thead .l { text-align: left; }
.row { display: grid; align-items: baseline; padding: 7px 14px; border-bottom: 1px solid var(--grid); }
.row:hover { background: var(--band); }
/* 领先中 (inside the top band on both windows today): a light green wash on the
   row and the state as a pill — before .row.sel, so a selected row keeps its own colour */
.row.lead { background: var(--lead); }
.row.lead:hover { background: var(--lead-on); }
.row.lead .state { justify-self: end; padding: 0 7px; border-radius: 999px; background: var(--lead-on); }
/* 持续走强 rows are buttons: a click selects the ETF in the 当日排名 table */
button.row { width: 100%; text-align: left; font: inherit; color: inherit; background: none;
  border: 0; border-bottom: 1px solid var(--grid); cursor: pointer; }
.row.sel { background: var(--hl); box-shadow: inset 3px 0 0 var(--ink); }
.row .rk { color: var(--muted); font-variant-numeric: tabular-nums; text-align: right; }
.row .who { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row .tk { font-weight: 650; }
.row .nm { color: var(--ink2); margin-left: 6px; }
.row .num, .row .state { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; font-size: 12.5px; }
.row .big { font-size: 14px; font-weight: 650; }
.row .state { font-size: 12px; font-weight: 650; }
.row .hd { grid-column: 3 / -1; color: var(--muted); font-size: 12px; margin-top: 1px; }
.row .st { grid-column: 3 / -1; color: var(--ink); font-size: 13.5px; margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--down); font-variant-numeric: tabular-nums; }
.row.rest .tk { font-weight: 500; }
.split { padding: 6px 14px; font-size: 11.5px; color: var(--muted); background: var(--band); border-bottom: 1px solid var(--grid); }
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <h1 id="title">ETF Relative Strength: Persistent Leaders &amp; Daily Ranking</h1>
    <span class="seg" id="lang"></span>
  </div>
  <p class="sub" id="sub"></p>
  <div class="grid">
    <section class="card">
      <div class="chead">
        <h2 id="persist-title"></h2>
        <div class="thead pt" id="persist-head"></div>
      </div>
      <div id="persist-rows"></div>
    </section>
    <section class="card">
      <div class="chead">
        <h2><span id="rank-title"></span><span class="seg" id="win"></span></h2>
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
    'ETF 相对强度:持续走强与当日排名': { en: 'ETF Relative Strength: Persistent Leaders & Daily Ranking', hant: 'ETF 相對強度:持續走強與當日排名' },
    'ETF 相对强度:持续走强 / 当日排名': { en: 'ETF Relative Strength: Persistent Leaders / Daily Ranking', hant: 'ETF 相對強度:持續走強 / 當日排名' },
    '数据截至 {date} 美股收盘 · 相对 {bench} · {N} 只 ETF · {n} 个交易日 · RS 评分为名单内百分位(非全市场)· 3 个月 RS = {f3},6 个月 RS = {f6}(看中期趋势),12 个月 RS = {f12}(看长期趋势)· 生成于 {gen}': {
      en: 'Data as of the {date} US close · vs {bench} · {N} ETFs · {n} trading days · RS score = percentile within this list (not the whole market) · 3-month RS = {f3}, 6-month RS = {f6} (medium-term trend), 12-month RS = {f12} (long-term trend) · generated {gen}',
      hant: '數據截至 {date} 美股收市 · 相對 {bench} · {N} 隻 ETF · {n} 個交易日 · RS 評分為名單內百分位(非全市場)· 3 個月 RS = {f3},6 個月 RS = {f6}(看中期趨勢),12 個月 RS = {f12}(看長期趨勢)· 生成於 {gen}',
    },
    '持续走强 · {date}(近 {span} 个交易日里,3 个月和 6 个月 RS 名次同时在前 {top} 的天数;{turn} 日 ▲▼ = 3 个月名次近 {turn} 日变化)': {
      en: 'Persistent leaders · {date} (days out of the last {span} sessions with both the 3-month and the 6-month RS rank in the top {top}; {turn}d ▲▼ = change in the 3-month rank over the last {turn} sessions)',
      hant: '持續走強 · {date}(近 {span} 個交易日內,3 個月和 6 個月 RS 名次同時在前 {top} 的天數;{turn} 日 ▲▼ = 3 個月名次近 {turn} 日變化)',
    },
    '{win} RS 当日排名 · {date}(RS = 名单内 0–99 百分位;超额 = 相对 {bench})': {
      en: '{win} RS ranking · {date} (RS = 0–99 percentile within the list; excess = return vs {bench})',
      hant: '{win} RS 當日排名 · {date}(RS = 名單內 0–99 百分位;超額 = 相對 {bench})',
    },
    '第 {n} 名之后': { en: 'Rank {n} and below', hant: '第 {n} 名之後' },
    '近 {span} 个交易日从未同时进入前 {top}': { en: 'Never in the top {top} on both windows in the last {span} sessions', hant: '近 {span} 個交易日從未同時進入前 {top}' },
    'RS {n} 以下': { en: 'RS below {n}' },
    '{etf} · 点击在右侧表格中定位': { en: '{etf} · click to find it in the ranking table', hant: '{etf} · 點擊在右側表格中定位' },
    '3 个月 RS': { en: '3M RS', hant: '3 個月 RS' },
    '6 个月 RS': { en: '6M RS', hant: '6 個月 RS' },
    '12 个月 RS': { en: '12M RS', hant: '12 個月 RS' },
    '3 个月': { en: '3-month', hant: '3 個月' },
    '6 个月': { en: '6-month', hant: '6 個月' },
    '12 个月': { en: '12-month', hant: '12 個月' },
    '排名': { en: '#' },
    '天数': { en: 'Days', hant: '天數' },
    '今天名次\n3M / 6M': { en: 'Rank today\n3M / 6M' },
    '近 {n} 日\n3M': { en: '{n}d chg\n3M' },
    '状态': { en: 'Status', hant: '狀態' },
    '较前日': { en: 'Chg', hant: '較前日' },
    '超额': { en: 'Excess', hant: '超額' },
    '名次\n3M / 6M / 12M': { en: 'Rank\n3M / 6M / 12M' },
    '领先中': { en: 'Leading', hant: '領先中' },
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
  const strongLine = s => state.lang === 'en' ? s.replace('3M强', '3M strongest').replace('(前十大)', '(top 10 holdings only)')
    : state.lang === 'hant' ? s.replace('3M强', '3M強') : s;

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
  const PERSIST_DAYS = 126, PERSIST_TOP = 10, TURN_DAYS = 10, TURN_MIN = 3;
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
  // places either way is noise: 走平)
  function persistState(k) {
    if (inBand(ranks3[k][n - 1]) && inBand(ranks6[k][n - 1])) return ['领先中', 'up'];
    if (!persist[k]) return ['', 'flat'];
    const t = turnOf(k);
    return t >= TURN_MIN ? ['回升中', 'mend'] : t <= -TURN_MIN ? ['回落中', 'down'] : ['走平', 'flat'];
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

  // ---------- 持续走强 table: 排名 | ETF | 天数 | 今天名次 3M / 6M | 近 10 日 3M | 状态 ----------
  function renderPersist() {
    const rowsEl = $('persist-rows');
    rowsEl.replaceChildren();
    $('persist-title').textContent = t('持续走强 · {date}(近 {span} 个交易日里,3 个月和 6 个月 RS 名次同时在前 {top} 的天数;{turn} 日 ▲▼ = 3 个月名次近 {turn} 日变化)',
      { date: dates[last], span: pSpan, top: PERSIST_TOP, turn: TURN_DAYS });
    let never = false;
    S.map((_, k) => k).sort(byPersist).forEach((k, pos) => {
      if (pos === TOP && N > TOP && persist[k]) h('div', 'split', t('第 {n} 名之后', { n: TOP + 1 }), rowsEl);
      if (!never && !persist[k]) { never = true; h('div', 'split', t('近 {span} 个交易日从未同时进入前 {top}', { span: pSpan, top: PERSIST_TOP }), rowsEl); }
      const row = h('button', 'row pt' + (pos < TOP && persist[k] > 0 ? '' : ' rest'), null, rowsEl);
      row.type = 'button';
      row.dataset.k = k;
      row.title = t('{etf} · 点击在右侧表格中定位', { etf: S[k].t + (S[k].name ? ' ' + loc(k, 'name') : '') });
      row.addEventListener('click', () => select(k));
      h('span', 'rk', persist[k] ? pos + 1 : '–', row);
      const who = h('span', 'who', null, row);
      h('span', 'tk', S[k].t, who);
      if (S[k].name) h('span', 'nm', loc(k, 'name'), who);
      h('span', 'num big', persist[k], row);
      h('span', 'num', show(ranks3[k][last]) + ' / ' + show(ranks6[k][last]), row);
      const turn = turnOf(k);   // not "t": that is the translate function here
      h('span', 'num ' + signCls(turn), fmtDiff(turn), row);
      const [word, wcls] = persistState(k);
      if (word === '领先中') row.classList.add('lead');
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
    $('rank-title').textContent = t('{win} RS 当日排名 · {date}(RS = 名单内 0–99 百分位;超额 = 相对 {bench})',
      { win: t(W.label), date: dates[last], bench: D.benchmark });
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
      if (S[k].name) h('span', 'nm', loc(k, 'name'), who);
      h('span', 'num big', show(S[k][W.pk][last]), row);
      h('span', 'num', fmtScore(S[k][W.sk][last]), row);
      h('span', 'num', Object.values(WIN).map(w => show(w.ranks[k][last])).join(' / '), row);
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
  function renderChrome() {
    document.documentElement.lang = HTML_LANG[state.lang];
    document.title = t('ETF 相对强度:持续走强 / 当日排名');
    $('title').textContent = t('ETF 相对强度:持续走强与当日排名');
    $('sub').textContent = t('数据截至 {date} 美股收盘 · 相对 {bench} · {N} 只 ETF · {n} 个交易日 · RS 评分为名单内百分位(非全市场)· 3 个月 RS = {f3},6 个月 RS = {f6}(看中期趋势),12 个月 RS = {f12}(看长期趋势)· 生成于 {gen}',
      { date: dates[last], bench: D.benchmark, N: N, n: n, f3: F3, f6: F6, f12: F12, gen: D.generated });
    header($('persist-head'), [[t('排名')], ['ETF', true], [t('天数')], [t('今天名次\n3M / 6M')], [t('近 {n} 日\n3M', { n: TURN_DAYS })], [t('状态')]]);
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
