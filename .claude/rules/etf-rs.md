---
paths:
  - "etf_*.py"
  - "scripts/build_etf_rs_page.py"
  - ".github/workflows/etf_rs_page.yml"
  - "tests/test_etf_*.py"
  - "tests/test_build_etf_rs_page.py"
---

# ETF RS ranking (3M file, holdings line, leaders watchlist, RS tables page + Pages)

Loaded only when working with the files above (moved out of the root
`CLAUDE.md` on 2026-11-02 to keep it out of unrelated sessions). The root
file keeps the cross-cutting pieces: the undated-file exceptions under
"Dated files only" and the cleanup rule. Incident history: `docs/decisions.md`.


- **The dated ranking file is OFF** (`[etf_rs].write_txt = false`, user
  decision, → decisions 2026-12-17; the code-side fallback for an unset key is
  on). A run then writes the RS tables page and the leaders files only: the
  leaders step gets the same ranking text from memory (`format_ranking` →
  `run_leaders(ranking_text=)`), the log's Δ column shows `-` (leftover
  snapshots are not "the previous day"; the page has 较前日), and
  `run_etf_rs` returns the page's path. The next bullet describes the file
  when it is on.
- **3M ranking file** (`etf_rs.py`, `[etf_rs]`): the fixed `[etf_rs.tickers]`
  table (ticker = 中文名, 68 entries) is scored **locally** with the same 3M
  algorithm (`compute_us_rs_3m_table`, vs `benchmark` SPY; one yfinance
  batch, no cloud step) and written to `output/TV/US/<date>_ETF_rs_3m.txt`
  as **one `N. TICKER 🟢↑N - 中文名 | 前十大持仓` per line, strongest at the
  top** — human-readable, NOT a TradingView import (the only non-comma
  `.txt` in `TV/US/`). Percentile is **within the
  ETF set**, not the stock universe. The **rank-change marker** after the
  ticker (`🟢↑N` / `🔴↓N` / `=` / `新`, `rank_delta_marker`) compares
  against the latest `*_ETF_rs_3m.txt` (or legacy `*_ETF_rs.txt`,
  `_LEGACY_STEMS`) in the same folder dated strictly **before** today
  (`read_previous_ranks`; ticker = first whitespace token after the `N.`
  prefix of each line, indented lines skipped) — a same-day rerun keeps
  comparing to the prior day, and with no earlier snapshot the marker is
  omitted altogether. No extra state file; the 5-day `TV/US` retention IS
  the lookback window. Holdings come from the **static** `[etf_rs.holdings]`
  table (hand-transcribed, dated in its comment; no API refresh; missing
  entry → segment omitted). Tickers with an **identical 中文名** collapse to
  the strongest one (`collapse_same_name`; no duplicates today, rule kept;
  the log lists what was hidden). **Non-ETF rows** (`[etf_rs.yf_symbols]`,
  display ticker → Yahoo symbol, 7-day klines cut to SPY's trading days by
  `align_to_benchmark_days` because the 3M score counts rows): mechanism
  kept, table empty (→ decisions 2026-10-14); a crypto name must differ from
  IBIT's "比特币" (would collapse). Ranking snapshot only: same-day rerun
  overwrites, no `eod_seen` dedup, no Webull mirror, no Futu/TV sync; the
  report ignores it (unknown group stem). Soft side-step at the end of
  us-eod / eod (also `--mode etf-rs`); `TV/US` 5-day rule.
- **No 1M anywhere.** The 1M weekly ladder — `<date>_ETF_rs_1m.txt`, the
  `1M强:` line, the leaders' 1M source file and 1M entry gate, the trend
  page's 1M window, the cloud `rs_percentile_1m` column, `WEIGHTS_1M_BARS` —
  was retired on 2026-11-24 (user decision, → decisions 2026-11-24); do not
  bring any of it back piecemeal. The `.txt`, the holdings line and the
  leaders step are **3M only**; the RS tables page adds a **6M** and a
  **12M** window (below). Leftover `_1m` files
  age out with the `TV/US` 5-day rule and are never read (stems are matched
  exactly). The bar-based scoring API stays as the generic mechanism:
  `us_rs_3m._score_from_kline_bars` takes `(bars, weight)` pairs,
  `compute_us_rs_3m_table(weights_bars=)` selects a ladder, and the
  month-based `_score_from_kline` / `WEIGHTS_3M` API is a thin front
  (`BARS_PER_MONTH` = 21). Ladders in use: 3M everywhere, plus
  `etf_rs_chart.WEIGHTS_6M_BARS` and `WEIGHTS_12M_BARS` on the RS tables page.
- **Per-ETF strongest-holdings line** (`etf_holdings_rs.py`,
  `[etf_rs.holdings_rs]`): under every ETF row one
  3-space-indented continuation line `   3M强: A > B > C > D > E`
  (`etf_holdings_rs.EXTRA_PREFIX`, read back by the leaders step) — the
  ETF's **US-listed** constituents ranked by the same 3M ladder vs SPY
  (`_score_from_kline`, within the ETF only, no percentile), top `top_n`
  (5), fewer when fewer score, no line when none. The ladder needs 64 bars:
  the constituent batch asks for `6mo` (`3mo` is ~63, one short), and a
  constituent listed for less than that takes no part. Constituent source
  chain per ETF, first hit wins: today's cache → stockanalysis `/etf/<slug>/holdings/` (SSR table;
  **free tier = top 25 by weight**) → earlier cache ≤ `cache_max_age_days`
  (7) → yfinance `funds_data.top_holdings` (line gets ` (前十大)`) → nothing.
  Cache `output/state/etf_holdings_<YYYY_MM_DD>.json` holds stockanalysis
  results only (foreign codes included; filtered at ranking) plus the
  page's own US marker (`us`: rows whose Symbol cell links to
  `/stocks/<sym>/`; a regex cannot tell cash / futures pseudo-symbols from
  real tickers — → decisions 2026-10-31), 8-day cleanup rule; a same-day
  rerun reads it and never goes online. Ranking pool = `us` when known,
  else (yfinance fallback, pre-`us` cache) the `is_us_symbol` regex, which
  also drops 5-letter symbols ending in X (mutual / money-market funds).
  `BRK.B` is requested as `BRK-B`, displayed as `BRK.B`. Live fetch: HTTP
  404 = no page (DXYZ, IBIT), 3 consecutive transient failures = no more
  live requests that run (`_MAX_CONSECUTIVE_FAILURES`); one ETF's exception
  never costs the others or the cache write. Computed in `run_etf_rs`
  **before** the file is written (soft: failure → file without the
  line). Full holdings later = add an issuer source function in front of
  the stockanalysis step. Spec:
  `docs/superpowers/specs/2026-10-31-etf-holdings-1m-rs-design.md`.
- **Leaders watchlist** (`etf_rs_leaders.py`, `[etf_rs.leaders]`): right
  after the 3M ranking is formatted, its first `top_etfs` (10) rows are read
  back (from the **ranking text** — the file when it is on) and the symbols
  of their `3M强:` lines merged in rank order (an ETF without a line
  contributes nothing, no back-fill from rank 11) into
  `output/TV/US/ETF_rs_leaders.txt` — the **master**: undated,
  comma-separated (TradingView import), append-only in order of first
  appearance, **rewritten only when its names change**, never aged out, delete to reset; hand edits with newlines /
  duplicates are read fine. Names the master lacked go to
  `<date>_ETF_rs_new.txt` (comma-sep; absent when nothing new; a same-day
  rerun grows the master but keeps the first run's file; `TV/US` 5-day
  rule; stem rationale → decisions, standing). Soft step; no ntfy / Webull
  / Futu. **Deduped against `state/eod_seen_US.txt`** (read-only, → decisions
  2026-11-05): a candidate it holds is not added; a held name leaves the day
  it appears there, before the download, even when the batch fails — logged
  only, NOT in the pruned file (a duplicate is not a weak name); re-enters
  once the EOD master dropped it. `BRK-B` = `BRK.B` (`_canon`). No file (cloud
  Pages build) → no dedup. An already-written same-day `_new` file is not
  rewritten. **One bar download per run** (`run_leaders`: 6mo
  Close + Low + Volume for master ∪ today's candidates,
  `sma50_prune.drop_stale_series` + `fill_missing_last_close` reused;
  High too, for ADR%; `1y` since the SMA200 gate) serves two gates. **Entry-only
  gates** (`entry_above_sma` [50, 200], `find_below_sma_drops`, latest close
  strictly above each, a period longer than the history not judged;
  `entry_min_rs_percentile_3m` 90, `find_rs_3m_drops`, market-wide percentile
  `rs_percentile` from the cloud US 3M RS table, via `build_3m_table`; no table /
  no column / absent ticker → not judged, WARNING; `[]` / 0 = off): a NEW name
  must clear them. They are **not retention rules** — a held name leaves only
  through the floors or the first-break prune, do not apply them to the master
  (→ decisions 2026-11-04, 2026-11-24). **Floors** (`min_price` 10 (20 until 2026-12-25, → decisions) /
  `min_dollar_volume` 100M = 20-session mean of close × volume,
  `find_floor_drops`; `min_adr_percent` 4.0 (3.5 until 2026-12-19, → decisions) = 20-session mean of
  (High − Low) / Close × 100, `find_adr_drops`; 0 = off): a candidate under a floor is **not added** today (enters the day it
  qualifies; no bars → added, pass-through), and an existing name under a
  floor is removed by the prune. **Master prune** (`prune_master`, right
  AFTER today's names were added, `prune = true` / `sma_period = 50`):
  floors ∪ `find_break_drops` (trailing streak of closes below SMA50 ≥ 2
  sessions AND latest close < the **low of the streak's first day**) →
  removed, written to `<date>_ETF_rs_pruned.txt` (comma-sep, same-day
  rerun merges, 5-day rule). This is NOT `sma50_prune`'s rule (prior
  close) — do not unify them. Streak of 1 / close back above the line
  (streak restarts) / close ≥ first-day low / < 50 bars / no data / stale
  series / NaN first-day low → kept by the SMA rule; no volume series →
  kept by the dollar-volume floor; no high / low series or < 20 usable bars →
  kept by the ADR% floor (unlike the strict `main._filter_adr_percent`). Failed batch → entry gate waived, prune
  skipped. No `.bak`; the pruned file is the record. A pruned name
  re-enters the next day it is in a top ETF's top 5 and clears the floors and
  the entry-only gates.
  Test files that run `run_etf_rs` stub `etf_rs_leaders._fetch_daily_bars`
  (autouse) or the step goes online.
- **ETF sections state** (`etf_sections.py`, → decisions 2026-12-30):
  `run_etf_rs` writes `output/state/etf_sections.json` right before the
  leaders step (soft) — the ranked ETFs, **strongest 3M first** (unscored
  ones after them), each with its US constituents from the
  `etf_holdings_<date>.json` caches (today's, else per ETF the latest ≤ 7
  days back; top 25 by weight, so a stock outside every top 25 has no
  ETF). **Undated, overwritten, atomic**; a run with no constituents at
  all leaves the previous file alone, and no cleanup rule matches it. The
  morning-gap TV sync reads it (`layout_for`, no network; a file older
  than 7 days is ignored) to write `🔥GappersToday` in sections: a stock
  goes under the **first** section that holds it — i.e. the strongest ETF
  (user decision; not the largest weight, not a hand-kept priority) —
  section name `TICKER 中文名` from `[etf_rs.tickers]` (commas dropped: TV's
  export is comma-separated), sections in ETF order, tickers alphabetical
  inside, the unmatched under `OTHER` last; no match at all → a flat list
  with no header. `BRK-B` = `BRK.B` for the lookup, the ticker is written
  as the scan spelled it. The write side lives in `tv_sync` (rules:
  `.claude/rules/futu.md`).
- **RS tables page** (`etf_rs_chart.py`; file and module names are
  historical): the same run writes `output/Reports/ETF/etf_rs_trend.html` —
  **undated, overwritten** (it carries its own history; no
  `_RETENTION_RULES` entry matches it, by design). **Two tables side by
  side, no chart**: the line chart, its span / Y-axis controls, the 名次差
  view with its pair control and sort, and pinning were all removed on
  2026-12-01 (user decision, → decisions) — do not bring any of it back
  piecemeal. History is still **recomputed from the run's klines**
  (`_fetch_klines` pulls `2y` — the 12M ladder needs 253 bars per scored
  day) and embedded in full, because both tables are computed in the page
  from it. Each day's score = `rank_etfs` on klines truncated to that day
  (tests pin this), with today's ticker list + adjusted closes, so a past
  day may sit a place off that day's `.txt`. Percentile is within the ETF
  set (RS ≥ 90 is always ~7 of 68). **Three windows, 3M + 6M + 12M**:
  `write_trend_chart` computes all three histories (`WEIGHTS_12M_BARS`:
  `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252`, the quarter weights of
  `us_rs_12m`, scored like the 3M ladder — weighted return minus SPY's,
  in-set percentile, **253 bars minimum**, no measured-from-first-bar
  shortcut; `WEIGHTS_6M_BARS`: `0.4·R42 + 0.3·R84 + 0.3·R126`, the 3M
  weights on two-month steps, its own constant `WEIGHTS_6M`, **127 bars
  minimum**) and embeds them as `s`/`p` (3M), `s6`/`p6` (6M) and
  `s12`/`p12` (12M) per series. **6M is page-only** (user decision
  2026-12-01): no `.txt`, holdings line, leaders gate or cloud column uses
  it — do not wire it anywhere else without a new decision. The page's
  calendar starts on the first 12M-scorable day (~250 days with `2y`); with
  no 12M history at all it falls back to the whole 3M calendar. An ETF with
  64-252 bars keeps its 3M values with null 12M (null 6M below 127);
  `run_etf_rs` passes the ranked tickers only.
  **持续走强 table** (left; `renderPersist`): days of the last
  `PERSIST_DAYS` (63, ~3 months; was 126 until 2026-12-03, → decisions) on which the 3M **and** the 6M rank were both ≤
  `PERSIST_TOP` (10) — always these two windows, never the window control;
  ties by today's 3M + 6M rank. Six columns, one line per ETF: 排名 | ETF |
  天数 | 今天名次 3M / 6M | 近 10 日升降 3M 名次 | 状态, **no holdings / `3M强:` lines**
  (user decision). The 天数 cell also draws the count as a bar out of the
  span (`.meter`, `aria-hidden`; still one column, not a chart). 近 10 日 = the 3M rank's change over `TURN_DAYS` (10);
  状态 = 领先中 (inside the band on both today), else **有潜力** when today's
  3M rank is inside the band and that change is ≥ `POT_MIN` (15) places up
  (user, 2026-12-07, → decisions; judged **before** the never-in-band
  return — such a climber usually has 0 days, its 6M rank lags) **or** when
  today's 3M and 6M ranks are both outside the band and that change is
  **more than** `POT_FAR` (20) places up (strict; user, 2026-12-18, →
  decisions; same position in the chain, so it outranks 回升中), else
  回升中 / 回落中 when
  that change is ≥ `TURN_MIN` (3) places, else 走平; other never-in-band names sit
  under their own split with no state. **有潜力 rows stand out the same way
  in blue** (row class `pot`: `--pot` fill, `--rise` pill; the row keeps its
  place in the sort, it is not moved up). **领先中 rows stand out** (class
  `lead`: a light green fill on the row — solid `--lead`, green rather than
  the grey-green of the `.split` bands — and the state as a solid pill;
  **no edge bar** (the user took it out); user, 2026-12-02, made stronger
  2026-12-04, → decisions) — the CSS rules sit before `.row.sel`, so a
  selected row keeps the selection colour.
  **Weighting tag — currently OFF** (`[etf_rs].show_weighting = false`;
  the user asked for it and then, the same day, not to show it for now —
  the table stays maintained, the page shows no tag and no guide entry;
  → decisions 2026-12-04). When on (both tables): the
  `[etf_rs.weighting]` table (ticker → 等权 / 市值加权 / 规则加权 / 主动管理 /
  单一资产, **only these five words** — each is a message key of the page
  with its English and Traditional form) travels as `w` per series and is
  drawn by `weightTag` as a small `.wt` tag **right after the ticker**, so a
  long name never cuts it off; in the ranking table the ETF cell wraps
  (`.row.rt .who`) instead of truncating. No word → no tag. The guide
  explains the five. **A new ETF needs a `[etf_rs.weighting]` line** — a
  test reads the live `config.toml` and fails on a missing, unknown or
  stale row. Page only: the `.txt` carries no weighting.
  **当日排名 table** (right; `renderRank`): today's ranking on the window
  picked by the page's one control (`WIN`, saved, validated against its
  keys) — 排名 | 较前日 | ETF | RS | 超额 | 名次 3M / 6M / 12M, then each
  ETF's holdings and its `3M强:` line (embedded verbatim as `strong`,
  `extras=`), with splits at RS 90 and after `chart_top_n` (20; the key name
  is historical — it only sets that split and the bold rows now). The
  constants above live in the template, not in config. **Clicking a
  持续走强 row** (`select` → `markSelected`) highlights that ETF in both
  tables and jumps the 当日排名 card to its row; the selection is the series
  (`state.sel`), so it survives a window switch — `renderRank` ends with
  `markSelected(true)`. Not saved across reloads. Soft inside
  `run_etf_rs`: a render failure never costs the `.txt`.
  **Words on the page are kept short** (2026-12-03 redesign, → decisions):
  the intro is two sentences (`#sub` + `#asof`, the date still as "数据截至
  <date> 美股收盘"), each card head is a title plus one sentence
  (`#persist-note` / `#rank-note`), and the definitions, the three formulas,
  the five states and the build date live in the closed-by-default
  `<details class="guide">` (`renderGuide`, redrawn by `renderChrome`) — a
  new explanation goes there, not back into a title. Chinese UI text uses
  full-width punctuation (，；：; a test checks the keys). Fonts are system
  faces only (`--ui` Avenir Next, `--fig` DIN Alternate / Bahnschrift for
  the rank, 天数 and RS figures): the page stays self-contained, no web
  font. **Phones** (≤ 600px): the name goes under the ticker, the bar is
  hidden and the ranking table's 名次 3M / 6M / 12M cell (`.wr`) drops to
  its own labelled line — the fixed columns used to squeeze the ETF cell
  to "B.".
- **Page language: EN (default) / 简体 / 繁體** (switch at the top right,
  `#lang`, saved as `etfrs.lang`; → decisions 2026-12-02). The script is
  written in Simplified Chinese and **every UI string is its own message
  key**: display text goes through `t('…', {vars})`, and `MSG` holds the
  English and Traditional forms (a key or form missing there shows as
  written; a test checks every `t()` key has an `en`). Do not name a local
  `t` in a function that calls it (that broke `renderPersist` once — the
  string tests cannot see it; check the page in a browser after touching
  the script). Data text travels in the payload's `tr` block
  (`translations`): `{"en" | "hant": {ticker: {name, holdings}}}`, only
  the fields that differ from the Simplified text in `series` — the page
  reads them through `loc(k, field)` and falls back to Simplified. English
  = `[etf_rs.names_en]` (ticker → name) plus the `[etf_rs.terms_en]`
  glossary applied to the **one** `[etf_rs.holdings]` table (`to_english`:
  longest fragment first, `、` → `, `, a space before a glued `(`) — there
  is deliberately no second holdings table to go stale. Traditional =
  OpenCC `s2hk` (`to_hant`, dependency `opencc-python-reimplemented`;
  soft: no library → Simplified). **A new ETF needs a `names_en` line, a
  new Chinese fragment in a holdings line a `terms_en` line** — a test
  reads the live `config.toml` and fails otherwise, and the run logs
  `English view shows Chinese for: […]`. The `3M强:` line is translated in
  the page (`strongLine`). Page only: the `.txt` files stay Chinese.
- **GitHub Pages** (https://ericxue92.github.io/momentum-scanner/):
  `.github/workflows/etf_rs_page.yml` rebuilds the page in the cloud
  (`scripts/build_etf_rs_page.py` → `_site/index.html`, deployed as a Pages
  artifact — **no HTML is committed**) running the same `run_etf_rs` chain,
  holdings line and leaders step included (`holdings_rs=False` is the
  opt-out; cold constituent cache every run, ~3 min extra, job timeout 25
  min; a stockanalysis block from GH IPs degrades to the yfinance top-10
  line, never an empty page). Triggers: `workflow_run` after the
  launchd-dispatched US 3M RS workflow, a backup cron, manual dispatch —
  and, **the reliable daily tick**, a direct `gh workflow run
  etf_rs_page.yml` at the end of `run_eod.sh` (soft; never changes the EOD
  exit status; → decisions 2026-10-23). The build exits 1 when no page was
  produced so an outage keeps yesterday's page live instead of deploying
  nothing. The local copy under `output/Reports/ETF/` is independent of it.
