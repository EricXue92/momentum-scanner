**English** | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)

# Daily Stock Screener Pipeline

A scheduled momentum scanner for US and HK stocks. Every day it screens long and short candidates following the William O'Neil / Oliver Kell / Kristjan Kullamägi playbook, ranks a fixed ETF list by 3-month relative strength, and exports watchlists for TradingView, Webull, and Futu (moomoo).

## Table of Contents

- [Overview](#overview)
- [Quick Start](#quick-start)
- [US Screeners](#us-screeners)
  - [Shared Gates](#shared-gates) · [RS Gates by Group](#rs-gates-by-group) · [Longs](#longs) · [Leaders](#leaders) · [Conditional RS](#conditional-rs) · [US Shorts](#us-shorts) · [US IPO](#us-ipo) · [EOD Repeat](#eod-repeat) · [ETF Strength Ranking](#etf-strength-ranking) · [US Morning Gap](#us-morning-gap)
- [HK Screeners](#hk-screeners)
  - [HK Baseline](#hk-baseline) · [HK Long-Side Groups](#hk-long-side-groups) · [HK Shorts](#hk-shorts) · [HK IPO](#hk-ipo) · [HK Morning Gap](#hk-morning-gap)
- [RS Data](#rs-data)
  - [Cloud RS Tables](#cloud-rs-tables) · [RS-Line Annotation](#rs-line-annotation) · [RS-Line Audit and Daily Top 10](#rs-line-audit-and-daily-top-10)
- [Dedup and Pruning](#dedup-and-pruning)
- [Output](#output)
- [Sync and Notifications](#sync-and-notifications)
  - [Futu Sync](#futu-sync) · [TradingView Sync](#tradingview-sync) · [TradingView Indicator](#tradingview-indicator) · [ntfy Notifications](#ntfy-notifications)
- [LLM Reports](#llm-reports)
  - [CANSLIM Report](#canslim-report) · [Pre-Market Catalyst Report](#pre-market-catalyst-report)
- [Automation](#automation)
- [Configuration](#configuration)
- [Dependencies](#dependencies)
- [References](#references)

## Overview

**What runs each day (all times HKT):**

| Run            | Schedule                         | Produces                                                                                            |
| -------------- | -------------------------------- | --------------------------------------------------------------------------------------------------- |
| US EOD         | Tue–Sat 10:00                    | Longs (6 groups), Leaders, conditional RS, Shorts, IPO, Repeat, **ETF strength ranking**, RS top-10 |
| HK EOD         | Mon–Fri 20:00                    | EarningsGap / HighVolume / GapUp / Leaders / conditional RS, Shorts, IPO, RS top-10                 |
| US Morning Gap | 9 scans around the 09:30 ET open | pre-market gappers (−20/−10/−5 min) and volume-confirmed post-open gappers (+5…+30 min), ntfy push  |
| HK Morning Gap | 6 scans after the 09:30 HKT open | post-open gappers (+10…+60 min), ntfy push                                                          |

**Data sources:**

| Source                   | Used for                                                                                                                                         |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Finviz                   | US screener discovery (all scans add `ind_stocksonly`, so no ETFs/ETNs)                                                                          |
| yfinance                 | daily bars — dollar volume, ADR%, Rel Vol, SMA, performance; HK k-lines + HSI history; the ETF ranking                                           |
| Futu OpenD               | morning-gap snapshots (US + HK), exact market caps, HSI day change, watchlist-group sync                                                         |
| GitHub Actions → `data/` | RS percentile tables (US 12M+3M, HK 12M+3M) and the HK metrics frame — computed in the cloud because yfinance throttles home IPs; local only fetches |
| nasdaqtrader.com         | US RS universe (`nasdaqtraded.txt`, filtered to common equity by security name)                                                                  |
| HKEX stock list          | HK main-board universe (~2,400 names)                                                                                                            |

Results are written as dated `.txt` watchlists (TradingView comma-separated, Webull newline-separated) and auto-synced to Futu groups; TradingView list sync is optional. LLM research reports are available on demand ([daily generation is off](#llm-reports)).

## Quick Start

```bash
uv sync                                              # install
uv run main.py --mode us-eod                         # US EOD (Longs/Leaders/RS/Shorts/IPO/Repeat + ETF ranking)
uv run main.py --mode hk-eod                         # HK EOD (long side + Shorts + IPO)
uv run main.py --mode morning-gap                    # US gap scan (clean-exits outside its ET window)
uv run main.py --mode hk-morning-gap                 # HK gap scan (post-open only)
uv run main.py --mode etf-rs                         # rerun the ETF strength ranking alone
uv run main.py --mode rs-line-audit --market both    # score the master by RS-line trend; prompts before pruning
uv run main.py --mode report --market us             # CANSLIM report for today's US names (manual; needs API keys)
uv run pytest tests/ -v                              # tests
```

`--mode eod` still runs US + HK together, but the schedule uses the per-market modes — at 10:00 HKT the HK daily bar is incomplete.

## US Screeners

### Shared Gates

Applied after Finviz discovery, on yfinance daily bars. Thresholds live in `[settings]`.

| Gate          | Threshold                                                        | Applies to                                   |
| ------------- | ---------------------------------------------------------------- | -------------------------------------------- |
| Dollar Volume | price × 20-day avg volume ≥ $50M (Shorts: ≥ $20M)                | Longs, Leaders, RS, Shorts, IPO, Morning Gap |
| ADR%          | mean(`(High − Low) / Close`) × 100 over 20 completed bars ≥ 4.0% | same                                         |

ADR% (Kristjan Kullamägi-style) measures how much a stock moves _now_; it replaced the old Finviz `beta > 1.5` filter, which penalised in-play mid/large caps. The floor is 4.0% in every scan — US and HK, EOD and Morning Gap (unified 2026-12-07; Morning Gap and HK used to sit at 3.0%). Two things sit at 3.5%: the big-gap bypass below, and the ETF leaders watchlist's own floor.

**Big-gap bypass (TheSetup / EarningsGap only):** when the day's opening gap is ≥ 10%, the ADR% floor relaxes to 3.5% (3.0% before 2026-12-07) — a low-volatility large cap's earnings gap (CRM 2026-08-27: gap +11.9%, ADR% 3.74) would otherwise never surface. TheSetup itself requires a gap ≥ 10%, so its effective ADR% floor is 3.5%. Per-group keys `adr_bypass_gap_percent` / `adr_bypass_min_percent` in `[[longs]]`; remove them to disable.

### RS Gates by Group

Doctrine: **event groups check long-term strength (12M ≥ 90); everything else checks recent strength (3M ≥ 90).** One independent knob per group; `0` disables a layer.

| Group                                                             | 12M gate                                | 3M gate                         |
| ----------------------------------------------------------------- | --------------------------------------- | ------------------------------- |
| Longs: EarningsGap / HighVolume / GapUp / NewHigh52W / TopGainers | `min_rs_percentile_longs` = **90**      | —                               |
| Longs: TheSetup                                                   | off (per-group `min_rs_percentile = 0`) | —                               |
| Leaders                                                           | `min_rs_percentile` = 0 (off)           | `min_rs_percentile_3m` = **90** |
| Conditional RS                                                    | `min_rs_percentile_rs` = 0 (off)        | **90**                          |
| US Shorts                                                         | `min_rs_percentile_shorts` = 0 (off)    | **90**                          |
| US IPO (≥ 64 days of history)                                     | —                                       | **90**                          |
| US IPO (< 64 days of history)                                     | —                                       | no RS — 4-week gain > 20%       |
| Morning Gap, ETF ranking                                          | —                                       | —                               |

- Tickers **missing** from an RS table are kept, not dropped.
- A failed table fetch walks back ≤ 3 days of cache, then passes through ungated with a warning — never a hard failure.
- `min_rs_percentile_rs` / `_shorts` inherit the Longs value when **unset**; keep them explicitly `0` to stay off.

### Longs

Oliver Kell's momentum/breakout setups. Six mutually exclusive groups — the earlier group wins, so a ticker lands in at most one Longs file per day. All share: Small Cap+, Avg Vol ≥ 500K, above SMA50 & SMA200, plus the shared gates.

| Priority | Group         | Additional filters                                                                                                |
| -------- | ------------- | ----------------------------------------------------------------------------------------------------------------- |
| 0        | `TheSetup`    | Price > $20, Gap Up 10%+, Rel Vol ≥ 2× 20-day avg (yfinance). **No RS gate** — the heavy-volume gap is the signal |
| 1        | `EarningsGap` | Price > $20, Earnings today or yesterday after the close (two screens, unioned), Rel Vol > 1.5, Gap Up 5%+        |
| 2        | `HighVolume`  | Price > $20, Day Up, Rel Vol ≥ 3× 20-day avg (yfinance)                                                           |
| 3        | `GapUp`       | Price > $20, Gap Up 3%+                                                                                           |
| 4        | `NewHigh52W`  | Price > $20, New 52-week High                                                                                     |
| 5        | `TopGainers`  | Price > $20, Finviz signal Top Gainers                                                                            |

### Leaders

Long-term trend leaders: Small Cap+, Avg Vol ≥ 500K, Price > $20, above SMA50 & SMA200, shared gates, RS 3M ≥ 90. Five performance windows merged into one `Leaders.txt`:

| 4 weeks | 13 weeks | 26 weeks | YTD     | 52 weeks |
| ------- | -------- | -------- | ------- | -------- |
| ≥ +30%  | ≥ +50%   | ≥ +100%  | ≥ +100% | ≥ +100%  |

The 52-week window was +150% until Finviz's 2026-10-20 redesign: that value is no longer a preset (the code was silently ignored and returned the whole market), so it now uses the nearest preset, +100%. HK Leaders compute the window locally and keep +150%.

### Conditional RS

Stocks holding up in a weak tape. **Runs only when SPY and QQQ are both down ≥ 1.0% on the day.** Filters: Small Cap+, Avg Vol ≥ 500K, Price > $20, Day Up, above SMA50 & SMA200, shared gates, RS 3M ≥ 90.

### US Shorts

Kristjan Kullamägi's parabolic blow-off setup: strong names that have run too far, too fast. Re-detected daily (excluded from all dedup) and written to `<date>_Shorts.txt`.

Shorts keep their **own floors**, lower than the long side's: price > $5 (not $20), cap > $50M (not $300M), dollar volume ≥ $20M (not $50M). Only the 500K average volume and the 4.0% ADR% are shared.

1. **Finviz** (`[shorts].filters`): stocks only, price 20%+ above SMA20, above SMA50, Avg Vol > 500K, price > $5, Cap > $50M.
2. **RS:** 3M ≥ 90 (the 12M tier is off; tickers missing from the table are kept).
3. **yfinance daily bars + market cap**, in order:

| Filter              | Threshold                                                                                                |
| ------------------- | -------------------------------------------------------------------------------------------------------- |
| Performance         | up over any of the last 2, 3 or 4 weeks: **50%+** (cap ≥ $10B) / **200%+** ($2B–$10B) / **300%+** (< $2B) |
| Dollar Volume       | price × 20-day avg volume ≥ **$20M** (`[shorts].min_dollar_volume`)                                      |
| ADR%                | ≥ 4.0% over 20 bars (inherits `[settings].min_adr_percent`)                                              |
| Consecutive up days | ≥ 3 higher closes in a row                                                                               |

While the US market is open, today's incomplete bar is left out of all four. Market cap comes from the Futu snapshot (exact value; Finviz strings like `"1.23B"` mis-bucket names near the tier boundaries), falling back to Finviz. Config: `[shorts]`.

### US IPO

An auto-collected sidecar: candidates that passed a Longs/Leaders/RS Finviz screen but were dropped by yfinance for short history. Gates switch on as history accumulates, so a 30-day-old listing can surface while a 200-day-old one must pass nearly the full baseline. The HK IPO ladder is identical apart from thresholds:

| Gate                       | US                | HK                 | Active when |
| -------------------------- | ----------------- | ------------------ | ----------- |
| History                    | ≥ 20 trading days | ≥ 20 trading days  | always      |
| Market cap                 | ≥ $300M           | ≥ HK$300M          | always      |
| Price                      | ≥ $20             | ≥ HK$50            | always      |
| Avg volume / Dollar volume | ≥ 500K / ≥ $50M   | ≥ 1M / ≥ HK$100M   | ≥ 20 days   |
| ADR%                       | ≥ 4.0%            | ≥ 4.0%             | ≥ 20 days   |
| Above SMA50                | ✓                 | ✓                  | ≥ 50 days   |
| 4-week gain                | > 20%             | > 20%              | < 64 days   |
| RS 3M                      | ≥ 90 (vs SPY)     | ≥ 90 (vs HSI)      | ≥ 64 days   |
| Above SMA200               | ✓                 | ✓                  | ≥ 200 days  |

- **Direction gate below 64 days:** a listing that young has no 3M RS yet, so its 4-week gain must be strictly above 20% (`ipo_min_perf_4w`, in `[settings]` for US and `[hk_settings]` for HK; remove the key to disable). At exactly 20 days the 4-week gain can't be computed, so the name is not emitted that day.
- US new issues aren't in the RS universe, so their 3M score is computed locally and ranked into the cloud table's `raw_score` distribution.
- A ticker found in the 12M RS table has ≥ 12 months of history and can't be an IPO — it is removed from the bucket (transient yfinance gap).
- Own master `eod_seen_IPO.txt`, so a graduated name still enters its proper group later. Output: `<date>_IPO.txt`, Futu group `IPO`.

### EOD Repeat

Names already in the cross-day master that **re-fire an event group today** (TheSetup / EarningsGap / HighVolume / GapUp / TopGainers) are collected in `<date>_Repeat.txt` for re-review. NewHigh52W and Leaders are excluded — they are persistent states that would re-fire daily. Read-only with respect to the master; each group's own file keeps its "new names only" meaning. Futu/TV mappings ship commented out (create a `Repeat` group by hand first). Config: `[eod_repeat]`.

### ETF Strength Ranking

A daily sector / theme rotation view: a fixed list of 64 ETFs (US sectors and themes) ranked by strength relative to SPY, over three windows at once — 3, 6 and 12 months. The result is a web page, rebuilt after every US close:

**<https://ericxue92.github.io/momentum-scanner/>**

The list is read for sector strength, not traded, so each row is picked for **purity of exposure** — fund size and volume are not criteria.

#### The page: two tables

The page answers two questions: which ETFs have stayed ahead, and which are strongest today. The examples below are from the 2026-12-10 close.

**Persistent leaders** (left) counts the days, out of the last 63 sessions (~3 months), on which an ETF ranked inside the top 10 on **both** the 3M and the 6M window; most days first. It keeps a long-time leader in view through a short dip that today's ranking has already dropped. This table always uses 3M and 6M — the window switch of the other table does not change it.

|   # | ETF                            | Days | Rank today 3M / 6M | 10-day move (3M rank) | Status   |
| --: | ------------------------------ | ---: | :----------------: | :-------------------: | -------- |
|   1 | **BUG** Cybersecurity          |   52 |       1 / 1        |          ▲11          | Leading  |
|   2 | **WCLD** Cloud Software (SaaS) |   42 |       12 / 4       |          ▲15          | Rising   |
|   3 | **XLV** Health Care            |   40 |       5 / 3        |           =           | Leading  |
|   7 | **IBIT** Bitcoin               |   29 |      63 / 59       |          ▼12          | Fading   |
|   – | **SHLD** Defense Tech          |    0 |       3 / 20       |          ▲26          | Emerging |

The status comes from today's ranks and the 3M rank's change over the last 10 sessions — the first row of this table that applies:

| Status       | Rule                                                                             | On the page      |
| ------------ | -------------------------------------------------------------------------------- | ---------------- |
| **Leading**  | in the top 10 today on both 3M and 6M                                            | row filled green |
| **Emerging** | not leading, but 3M rank in the top 10 after climbing ≥ 15 places in 10 sessions | row filled blue  |
| **Rising**   | not leading; 3M rank up ≥ 3 places in 10 sessions                                | —                |
| **Fading**   | not leading; 3M rank down ≥ 3 places in 10 sessions                              | —                |
| **Flat**     | not leading; 3M rank moved less than 3 places in 10 sessions                     | —                |

- The day count is also drawn as a thin bar (full = 63 days); on equal days, the lower sum of today's 3M and 6M ranks comes first.
- ETFs with no day inside both top 10s in the last 63 sessions sit unranked at the end of the table, and only Emerging is shown there — a name that has just climbed into the 3M top 10 usually has 0 days, because its 6M rank lags (SHLD above).
- Clicking a row jumps to that ETF in the daily ranking and highlights it.

**Daily ranking** (right) is sorted by RS on the window picked in its header — `3M RS` (default), `6M RS` or `12M RS`, remembered in the browser.

|   # | 1-day move | ETF                            |  RS | Excess | Rank 3M / 6M / 12M |
| --: | :--------: | ------------------------------ | --: | -----: | :----------------: |
|   1 |     –      | **BUG** Cybersecurity          |  99 | +29.4% |     1 / 1 / 1      |
|   2 |     –      | **IBB** Biotech (cap-weighted) |  97 | +12.6% |     2 / 2 / 3      |
|   3 |     ▲1     | **SHLD** Defense Tech          |  96 | +12.2% |    3 / 20 / 26     |

- **RS** is a 0–99 score, 99 the strongest: it ranks the ETFs of the list by excess return, within this list only, not against the whole market — so only six or seven ETFs ever sit at RS ≥ 90.
- **Excess** = the ETF's weighted return minus SPY's; above zero means it beat SPY.
- **Rank 3M / 6M / 12M** puts the three windows side by side, which shows whether a name is strong only in the short term or across all three (SHLD above: 3rd on 3M, around 20th on 6M and 12M).
- Under every ETF come two more lines: its top-10 holdings, and `Strongest holdings (3M):` — the strongest of its main US-listed holdings over 3 months, strongest first (the `3M强:` line of the ranking file; see Local files below).
- Two dividers split the table: "RS below 90" and "Rank 21 and below".

The rest of the page:

- **How to read this page:** a panel under the title, closed by default, with the RS and excess definitions, the three formulas, the rule behind each status, the number of sessions in the history and the build date.
- **Data date:** the intro line reads "Data as of the `<date>` US close, N ETFs".
- **Language:** an `EN | 简体 | 繁體` switch at the top right, English by default, remembered in the browser. English ETF names come from `[etf_rs.names_en]`; English holdings are derived from the one `[etf_rs.holdings]` table through the `[etf_rs.terms_en]` glossary; Traditional Chinese is converted with OpenCC (`s2hk`). Page only — the `.txt` files stay in Simplified Chinese.
- **Weighting tag (currently off):** `[etf_rs.weighting]` classifies every ETF; the page draws it as a small tag after the ticker only when `[etf_rs].show_weighting = true` (default `false`).

#### How the three windows are scored

The three windows share one method and differ only in how far back they look: recent gains count more, the weighted return is computed for the ETF and for SPY, their difference is the excess, and the excess ranks the list and gives the RS. `R21` is the return over the last 21 trading days, and so on.

| Window           | Weighted return                            | Minimum bars | Used by                                                        |
| ---------------- | ------------------------------------------ | -----------: | -------------------------------------------------------------- |
| 3M (short term)  | `0.4·R21 + 0.3·R42 + 0.3·R63`              |           64 | the page, the ranking file, the `3M强:` line, the leaders list |
| 6M (medium term) | `0.4·R42 + 0.3·R84 + 0.3·R126`             |          127 | the page only                                                  |
| 12M (long term)  | `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252` |          253 | the page only                                                  |

- 3M is the same formula as the stocks' 3M RS, and 12M uses the quarter weights of the stocks' 12M table. 6M and 12M exist on the page only — no file or gate uses them.
- An ETF without enough daily bars has no rank on that window. Under 64 bars it stays out of the ranking (the run logs it): SMRZ, listed 2026-10-14, joins around mid-January 2027, which is why the page currently shows 63. An ETF listed for less than a year has no 12M rank.
- **History is recomputed:** every run fetches 2 years of daily bars and rescores each past trading day from the same klines (the page keeps ~250 sessions; no state file), and both tables are computed in the page from that history. Past days use today's ticker list and adjusted closes, so a past day can sit a place or two off that day's `.txt`.
- **Same name = same instrument:** tickers with an identical name collapse to the strongest one (e.g. the former GDXU / NUGT pair; the current table has no duplicate names, the rule stays in place); the log lists what was hidden.

#### When it updates

- **Online:** a GitHub Actions workflow (`etf_rs_page.yml`) rebuilds the page in the cloud after each US close and deploys it to GitHub Pages, independent of the local machine — the same chain as locally, `3M强:` line included. When a rebuild produces no page, the previous one stays live.
- **Locally:** a soft step at the end of every `us-eod` run (a failure never affects EOD); rerun alone with `--mode etf-rs`. ETF scores are computed locally from yfinance daily bars, with no cloud step; the run writes the local copy of the page and the files below.

#### Local files

| File                                    | What it is                                                                                                                                     |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `output/Reports/ETF/etf_rs_trend.html`  | the local copy of the page: one self-contained file, overwritten every run (the name is historical — the line chart was removed on 2026-12-01) |
| `output/TV/US/<date>_ETF_rs_3m.txt`     | the 3M ranking as human-readable text                                                                                                          |
| `output/TV/US/ETF_rs_leaders.txt`       | the cumulative leaders watchlist, a TradingView import                                                                                         |
| `output/TV/US/<date>_ETF_rs_new.txt`    | names the leaders list gained that day (absent when nothing is new)                                                                            |
| `output/TV/US/<date>_ETF_rs_pruned.txt` | names the leaders list dropped that day (absent when nothing was pruned)                                                                       |

**The ranking file** has one ETF per line, **strongest first**, as `N. TICKER rank-change - name | top-10 holdings` (`N.` = rank), followed by an indented `3M强:` line:

```
1. XLP = - 必需消费 | WMT、COST、PG、KO、PM、TGT、MO、CL、PEP、MDLZ
   3M强: DLTR > WMT > COST > TGT > PG
2. XLV 🟢↑3 - 医疗保健 | LLY、JNJ、ABBV、MRK、UNH、TMO、AMGN、GILD、ABT、PFE
   3M强: REGN > MRNA > CAH > GILD > MCK
3. IBIT 🔴↓1 - 比特币 | 不适用: 主要资产为比特币
```

- **Rank change:** the marker after the ticker compares with the most recent earlier day's file: `🟢↑N` up N places, `🔴↓N` down N, `=` unchanged, `新` new to the list. A same-day rerun still compares with the previous day; with no earlier file (first run, or a gap longer than the 5-day retention) the marker is omitted.
- **Human-readable, not a TradingView import** — it is the only non-comma `.txt` in `TV/US/`. The full scored table (rank / score / percentile) goes to the EOD log.
- **Ranking snapshot only:** a same-day rerun overwrites; no dedup, no Webull mirror, no Futu/TV sync.

**The `3M强:` line** (shared by the page and the ranking file) lists the ETF's **US-listed** constituents ranked by the same 3M formula vs SPY, within the ETF, top `top_n` (5), written `3M强: A > B > C > D > E`.

- Fewer than 5 are listed when fewer score, and there is no line when none does; a constituent with fewer than 64 daily bars has no 3M score and takes no part. ETFs without stock holdings (IBIT) have no line.
- Constituents come from stockanalysis.com's holdings page (free tier = top 25 by weight), cached per day under `output/state/`, with yfinance's top-10 as fallback (line marked ` (前十大)`).
- Config `[etf_rs.holdings_rs]`; soft — a failure writes the files without the line.

**The leaders watchlist** merges the `3M强:` lines of the top `top_etfs` (10) ETFs, in rank order, into `ETF_rs_leaders.txt` — undated, comma-separated, cumulative, never aged out (delete it to reset). Names it did not have yet are also written to `<date>_ETF_rs_new.txt` (a same-day rerun grows the master but keeps the first run's file).

- **Entry gates (new names only):** a new name must close strictly above SMA50 and SMA200 (`entry_above_sma`) and have a market-wide 3M RS percentile ≥ 90 in the cloud US 3M table (`entry_min_rs_percentile_3m`; a ticker missing from the table is not judged). These never remove a name already on the list.
- **Floors (at entry and for the existing list):** latest close ≥ $20, 20-day average dollar volume (close × volume) ≥ $50M, and 20-day ADR% ≥ 3.5 (fewer than 20 bars is not judged). A candidate under any is not added that day; an existing name under any is pruned.
- **Prune (every run, after the day's additions):** a name whose close has sat below SMA50 for ≥ 2 consecutive sessions **and** whose latest close is below the low of the first session under the line is removed and recorded in `<date>_ETF_rs_pruned.txt` (comma-separated; a same-day rerun merges into it). A close back above the line restarts the count; missing / short / stale data keeps the name. A pruned name returns the next day it is in a top ETF's top 5 again and clears the entry gates and floors.
- **Deduped against the EOD master:** a name in `eod_seen_US.txt` is not added, and a listed name leaves the day it appears there (logged only, not written to the pruned file).
- Config `[etf_rs.leaders]` (`top_etfs`, `prune`, `sma_period`, `min_price`, `min_dollar_volume`, `min_adr_percent`, `entry_above_sma`, `entry_min_rs_percentile_3m`); no ntfy.

#### Maintaining the list

A new ETF needs one line in each of four tables:

| Table                | What goes in                                                                             |
| -------------------- | ---------------------------------------------------------------------------------------- |
| `[etf_rs.tickers]`   | `TICKER = "name"` — the Chinese name used by the `.txt` and the page's Chinese views     |
| `[etf_rs.holdings]`  | static, hand-maintained top-10 holdings; no API refresh; missing entry → segment omitted |
| `[etf_rs.names_en]`  | the page's English name                                                                  |
| `[etf_rs.weighting]` | the weighting scheme, one of `等权` / `市值加权` / `规则加权` / `主动管理` / `单一资产`  |

A new Chinese fragment in a holdings line also needs a `[etf_rs.terms_en]` entry. A test reads the real `config.toml` and fails on a missing `names_en`, `weighting` or `terms_en` line.

### US Morning Gap

Nine scans per day: **pre-market** at −20/−10/−5 min → `MorningGapPre{20,10,5}.txt`; **post-open** at +5…+30 min → `MorningGap{5..30}.txt`. Each scan writes its own snapshot; a scan that finds nothing writes no file. No RS gate.

**Phase 1 — Futu snapshot discovery** (NASDAQ / NYSE / AMEX common stocks):

| Filter            | Threshold                                      |
| ----------------- | ---------------------------------------------- |
| Market cap, price | ≥ $300M, ≥ $20                                 |
| Gap (pre-market)  | `pre_change_rate` ≥ 5%, with pre-market trades |
| Gap (post-open)   | `(last_price − prev_close) / prev_close` ≥ 5%  |

**Phase 2 — yfinance + Futu volume:**

| Filter               | Threshold                                                                                         | Pre | Post |
| -------------------- | ------------------------------------------------------------------------------------------------- | --- | ---- |
| 20-day avg volume    | ≥ 500K shares/day                                                                                 | ✓   | ✓    |
| Pre-market volume    | Futu `pre_volume` ≥ 5% × 20-day avg volume (2% when gap ≥ 10%) — drops thin-tape gaps             | ✓   | —    |
| Dollar Volume        | ≥ $50M                                                                                            | ✓   | ✓    |
| ADR%                 | ≥ 4.0% (same as EOD); ≥ 3.5% when gap ≥ 10%                                                       | ✓   | ✓    |
| SMA50 / SMA200 trend | **live price** above both; gap ≥ 10% waives SMA50 only — SMA200 is never waived                   | ✓   | ✓    |
| Intraday volume      | cumulative volume since 09:30 ET ≥ 20-day avg daily volume (the institutional-buying signature)   | —   | ✓    |

The averages always come from completed daily bars; only the comparison uses the live price. A recent IPO with 50–199 completed bars has no SMA200 yet: it is gated on SMA50 alone, which the gap waiver then cannot lift; under 50 bars it is dropped. All knobs are in `[morning_gap]` (`min_pre_volume_ratio`, `pre_volume_bypass_*`, `min_adr_percent`, `sma_use_live_price`, `sma_bypass_gap_percent`, `adr_bypass_*`, `dollar_volume_bypass_*`) and affect morning-gap only. The `adr_bypass_*` pair relaxes the ADR% floor to 3.5% when the gap is ≥ 10%; the `dollar_volume_bypass_*` pair relaxes the dollar-volume floor from $50M to $20M at the same gap. Requires FutuOpenD with US Lv1 quotes — there is no Finviz fallback.

## HK Screeners

Same methodology as the US, thresholds in HKD, universe = HKEX main board. Output uses TradingView's `HKEX:NNN` format with leading zeros stripped.

### HK Baseline

Shared by all five long-side groups (`[hk_settings]`):

| Gate                 | Threshold                                           | Notes                                        |
| -------------------- | --------------------------------------------------- | -------------------------------------------- |
| Market cap           | ≥ HK$300M                                           | from the Futu snapshot                       |
| Avg volume           | ≥ 1M shares/day (20-day)                            |                                              |
| Dollar Volume        | ≥ HK$100M (20-day)                                  |                                              |
| ADR%                 | ≥ 4.0%                                              | same as the US (3.0% before 2026-12-07)      |
| Price                | ≥ HK$50                                             |                                              |
| Above SMA50 & SMA200 | both                                                |                                              |
| RS (vs HSI)          | event groups **12M ≥ 90**; Leaders / RS **3M ≥ 90** | mirrors the US split                         |

### HK Long-Side Groups

Priority-ordered; each ticker enters at most one file per day.

| Priority | Group          | Additional gates                                                                 |
| -------- | -------------- | -------------------------------------------------------------------------------- |
| 1        | HK EarningsGap | gap ≥ 3% + Rel Vol ≥ 3 (pattern proxy — HK has no earnings calendar)             |
| 2        | HK HighVolume  | Rel Vol ≥ 3                                                                      |
| 3        | HK GapUp       | gap ≥ 3%                                                                         |
| 4        | HK Leaders     | any of 4W +30% / 13W +50% / 26W +100% / YTD +100% / 52W +150%                    |
| 5        | HK RS          | green close; **runs only when HSI is down ≥ 1.0% on the day** (`hsi_rs_trigger`) |

- **Data:** the metrics frame and RS tables are fetched from the cloud (`data/hk_metrics/`, `data/hk_rs/`); a cloud miss falls back to a local yfinance fetch.
- **Data-day rule:** only the 20:00 slot uses today's close; earlier runs trim today's incomplete bar and skip the HSI-triggered RS group. Weekend reruns map to the previous Friday.
- **OpenD:** market caps and the HSI trigger come from Futu. A failed snapshot batch is retried once; if caps are still unavailable (OpenD offline), the names that clear the price and dollar-volume floors get their cap from yfinance instead (slower, ≤ 400 names). Without caps from either source the cap gate filters everything out and the log says so explicitly. A high-priority ntfy alert is pushed when OpenD is down (once per day).

### HK Shorts

Same shape as US Shorts, in HKD: RS 3M ≥ 90 (vs HSI, universe pre-filter), cap ≥ HK$50M, avg vol ≥ 1M shares/day, dollar volume ≥ HK$50M, ADR% ≥ 4.0%, performance 50% / 200% / 300% by cap tier (≥ HK$10B / HK$2B–10B / HK$50M–2B), ≥ 3 consecutive up days. Config: `[hk_shorts]`.

### HK IPO

Main-board tickers with fewer than 253 daily closes (not enough for a 12M RS). Same history-tiered ladder as the US — see the [US IPO](#us-ipo) table. A ≥ 64-day name missing from the cloud 3M table is dropped. Own master `eod_seen_HKIPO.txt`; output `<date>_IPO.txt`, Futu group `HKIPO`.

### HK Morning Gap

Post-open only (Futu has no HK pre-market data): 6 scans at +10…+60 min after the 09:30 HKT open → `HKMorningGap{10..60}.txt`. Gap ≥ 5%, baseline as `[hk_settings]` (ADR% ≥ 4.0%; ≥ 3.5% when gap ≥ 10%, the same big-gap bypass as the US), same live-price trend gate and SMA50 waiver as the US; the cumulative-volume gate uses the Futu snapshot's day volume. Config: `[hk_morning_gap]`.

## RS Data

### Cloud RS Tables

| Table  | Formula                                                 | Benchmark | Published to                                                                           |
| ------ | ------------------------------------------------------- | --------- | -------------------------------------------------------------------------------------- |
| US 12M | `0.4·P3 + 0.2·P6 + 0.2·P9 + 0.2·P12`                    | SPY       | `data/us_rs_12m/<date>.csv` (GitHub Actions, same job as 3M)                           |
| US 3M  | `0.4·R21 + 0.3·R42 + 0.3·R63`, universe ≈ 5,800 tickers | SPY       | `data/us_rs_3m/<date>.csv` (GitHub Actions)                                            |
| HK     | both formulas, ranked within the HK main board          | HSI       | `data/hk_rs/<date>.csv` (GitHub Actions)                                               |

The local pipeline only fetches these CSVs (cached in `output/state/`, walking back ≤ 3 days on a miss). Because GitHub's own cron is unreliable, launchd dispatches the workflows ahead of each EOD — see [Automation](#automation).

**US 12M table.** Computed by the same cloud job as the 3M table from one ~18-month download (`us_rs_12m.py`; until 2026-11-14 it came from Fred6725/rs-log, whose formula it keeps). The file is named by its *run* date and carries a `Session` column with the trading day its closes belong to. The job publishes nothing — neither table — unless SPY's latest bar is the last completed session and at most 10% of the universe still lacks that bar after one re-fetch; `us-eod` then walks back to the previous file. Locally, a table whose `Session` is behind the latest completed session is re-fetched every 5 minutes for up to 120 minutes, after which the run gates on the stale table with a WARNING (a manual rerun later picks up the fresh one). Only the Longs event groups use the 12M table, so a stale day shifts names near the RS 90 line and nothing else.

### RS-Line Annotation

The cloud CSVs also carry `rs_below_ma` / `rs_days_below_ma` / `rs_frac_below_ma`: the TraderLion-style **RS line** (price ÷ benchmark) compared with its own EMA21. The EOD log annotates long-side survivors whose RS line sits persistently below its MA. **Log only** — no effect on `.txt` output or dedup. Config: `[rs_line]`.

### RS-Line Audit and Daily Top 10

`uv run main.py --mode rs-line-audit [--market us|hk|both] [--dry-run|--yes]` scores every ticker in the cross-day master by RS-line trend and writes a report plus `_drop` / `_keep_ranked` sidecars to `output/rs-audit/`.

- **Pruning is manual:** the command prompts y/N before removing the drops from `eod_seen_{US,HK}.txt` (backed up first as `.bak.<stamp>`), so pruned names can re-qualify. `--yes` skips the prompt; `--dry-run` never touches the master.
- **Daily top 10:** each EOD wrapper chains a `--dry-run` audit as a soft step and writes the strongest `[rs_line].top_n` (10) names to `output/TV/US/rs_us_<date>.txt` (TradingView-importable) and `output/hk_rs_<date>.txt`. Skipped when empty; a same-day rerun overwrites.

## Dedup and Pruning

1. **Within Longs** — the earlier group wins (`TheSetup > EarningsGap > HighVolume > GapUp > NewHigh52W > TopGainers`).
2. **Across groups** — Longs win over Leaders (HK: `EarningsGap > HighVolume > GapUp > Leaders > RS` within the day).
3. **Cross-day master** — `output/state/eod_seen_{US,HK,IPO,HKIPO}.txt`. A ticker is emitted once, on first appearance; later runs output only _new_ names. Markets are independent. Delete the file to reset.

**Never checked against the master** (re-detection is the point): Shorts, conditional RS, Morning Gap, and the ranking snapshots (ETF, RS top-10).

Two pruners can shrink the US master so weakened names may re-qualify later; both back it up first:

- **SMA50 auto-prune** — at the top of every `us-eod`: a close below SMA50 for 2 consecutive completed days **and** a latest close below the prior close (still declining; a rebound under the line is kept) → removed. Soft-fail: a yfinance outage skips the prune; missing, short-history and stale (halted) tickers are kept. The one exception is a confirmed delisting — no new daily bar for ≥ 10 sessions (`delisted_after_sessions`), re-checked with a separate download — which is removed and only logged. The day's removed names are written to `output/TV/US/<date>_SMA50Pruned.txt` (comma-separated; no file when nothing was pruned; a same-day rerun merges into it). Config: `[sma50_prune]`.
- **RS-line audit** — manual, see [above](#rs-line-audit-and-daily-top-10).

**EMA20 first-break list (US, read-only):** right before the SMA50 prune, every `us-eod` also lists the master names that closed below EMA20 for the first time today (latest close < EMA20, prior close ≥ prior EMA20) in `output/TV/US/<date>_EMA20Break.txt` (comma-separated; no file when empty; a same-day rerun overwrites; only the newest 3 files are kept). It never changes the master. Config: `[ema20_break]`.

**Master line order (US and HK):** `eod_seen_US.txt` and `eod_seen_HK.txt` are re-sorted by **3M RS, strongest first**, on every `us-eod` / `hk-eod` (after the last group writes to the master), so the top of the file is the strongest of the names already surfaced. Tickers without a 3M score go last, alphabetically. US ranks by the raw 3M score; the HK cloud table publishes percentiles only, so HK names with the same percentile stay in alphabetical order. Order is cosmetic — dedup reads the file as a set, and the pruners preserve line order. If the 3M table is unavailable the file is left as is. The IPO / HKIPO masters stay alphabetical.

Old names that re-fire an event group are surfaced separately in [EOD Repeat](#eod-repeat).

## Output

```
output/
├── TV/                        # comma-separated, for TradingView "Import list..."
│   ├── US/<date>_{TheSetup,EarningsGap,HighVolume,GapUp,NewHigh52W,TopGainers,Leaders,RS,Shorts,IPO,Repeat}.txt
│   ├── US/<date>_{MorningGapPre{20,10,5},MorningGap{5..30}}.txt
│   ├── US/<date>_ETF_rs_3m.txt   # ETF strength ranking — human-readable, NOT an import list
│   ├── US/ETF_rs_leaders.txt     # cumulative leaders watchlist (undated master, comma-sep); <date>_ETF_rs_new.txt / <date>_ETF_rs_pruned.txt = the day's additions / removals
│   ├── US/<date>_SMA50Pruned.txt   # names the SMA50 auto-prune removed from the master today
│   ├── US/<date>_EMA20Break.txt    # master names that closed below EMA20 for the first time today
│   ├── US/rs_us_<date>.txt    # daily strongest-RS top 10 (US)
│   └── HK/<date>_{EarningsGap,HighVolume,GapUp,Leaders,RS,Shorts,IPO,HKMorningGap{10..60}}.txt
├── Webull/{US,HK}/<date>_*.txt   # newline-separated mirror, for Webull "Upload as File"
├── hk_rs_<date>.txt           # daily strongest-RS top 10 (HK)
├── rs-audit/                  # rs-line audit report + _drop / _keep_ranked sidecars
├── Reports/                   # HTML: PostMarket/<date>_us.html, PreMarket/<date>_us_premarket.html (manual runs); ETF/etf_rs_trend.html (every us-eod)
├── state/                     # eod_seen_* masters, RS / metrics caches, morning-gap daily seen, EDGAR cache
└── launchd_*.log              # per-slot logs
```

- **Dated files only** — no "latest" copy. An empty result writes **no file**, and a rerun never deletes an earlier file; the log is the record of a 0-result scan.
- **Ticker format** — US: `NASDAQ:AAPL` / `NYSE:WMT` / `AMEX:GLD`. HK: `HKEX:NNN` **without leading zeros** (`HKEX:700`, `HKEX:9988`) — TradingView silently rejects `HKEX:0700`.
- **Webull** must be newline-separated; its upload silently truncates comma lists.
- **Importing** — TradingView: Watchlist → "Import list..." → a file from `output/TV/`. Webull: Watchlist → "Upload as File" → the matching file from `output/Webull/`.
- **Retention** (auto-cleanup, soft-fail): TV / Webull 5 days (EMA20Break lists: newest 3 files) · rs-audit 5 days · RS top-10 snapshots 4 days · Reports 7 days (the ETF trend page is overwritten in place, never aged out; the undated `ETF_rs_leaders.txt` master is never aged out either) · state caches 2–8 days. Masters (`eod_seen_*`), `ntfy_last_seen.txt`, `edgar_cache/` and logs are never touched.

## Sync and Notifications

### Futu Sync

Fires after every watchlist write (`[futu]`). Soft-fail: a failure logs a warning and never blocks `.txt` output; an empty result never wipes a group.

1. Start [FutuOpenD](https://openapi.futunn.com/futu-api-doc/intro/intro.html) and log in (default `127.0.0.1:11111`).
2. Create the 18 custom groups by hand in the Futu client (the API cannot create groups):
   - US: `TheSetup`, `EarningsGap`, `HighVolume`, `GapUp`, `NewHigh52W`, `TopGainers`, `Leaders`, `Shorts`, `RS`, `IPO`
   - HK: `HKShorts`, `HKEarningsGap`, `HKHighVolume`, `HKGapUp`, `HKLeaders`, `HKRS`, `HKIPO`, `HKMorningGap`

All groups are append-only — clear them in the client when full (Futu limits: 500/group, 2,000 for active traders). US morning-gap names sync into `EarningsGap`.

### TradingView Sync

Optional, **off by default** (`[tv_sync]`). Uses TradingView's unofficial REST API with your `sessionid` cookie: env `TV_SESSIONID` / `TV_SESSIONID_SIGN`, or `~/.config/momentum-scanner/tv_cookie.json`. Create the 19 lists by hand first (exact, case-sensitive names: the 18 Futu names plus a separate `MorningGap`); unmatched names are skipped with a warning. Same soft-fail contract as Futu.

### TradingView Indicator

The companion chart indicator used when working through the imported watchlists lives in [`docs/tradingview/adaptive_ma_pack_alerts.md`](docs/tradingview/adaptive_ma_pack_alerts.md) (Pine Script v6, overlay). Paste the code block into TradingView's Pine Editor and add it to the chart.

- **Adaptive MA pack** — EMA 5 / 10 / 20 and SMA 50 / 200 follow the chart's timeframe (daily, weekly or monthly); 15m / 30m / 65m charts also draw a true 65-minute EMA 20.
- **Close-confirmed alerts** (30m / 65m charts) — bar close reclaims the Daily EMA20, previous-day low, previous-week low or previous-day high from below (wick-break-and-recover included); at most one alert per level per day.
- **Live alerts** (any intraday chart) — price crosses up through the previous-day low / previous-week low / previous-day high / prior day's Daily EMA20 without waiting for the bar to close.
- **Level lines** — previous-day low / high and previous-week low extended to the right with price labels; optional "gap-down day only" filter for every alert.
- **RVOL(t)** — cumulative volume since the open ÷ the average cumulative volume at the same minute over the past 20 days, shown in the bottom-right corner.

One "Any alert() function call" alert covers all eight conditions; the file's table lists the per-condition frequency if you prefer separate alerts. The file itself is written in Chinese.

### ntfy Notifications

Enable `[notify]`, put the topic in `.env` as `NTFY_TOPIC=<long random string>` and subscribe to it in the [ntfy](https://ntfy.sh) app; a launchd subscriber bridges the same topic to macOS Notification Center.

> **The topic is not in git.** This repository is public and a topic name is the only secret ntfy.sh has — anyone who knows it can read the alerts or push fake ones. `config.toml` ships `ntfy_topic = ""`; the Python side resolves a non-empty config value, then the `NTFY_TOPIC` environment variable, then `.env`, and the two shell scripts (`trigger_rs_workflow.sh`, `run_ntfy_subscriber.sh`) read the same `.env` line. After changing the topic, restart the subscriber: `launchctl kickstart -k gui/$(id -u)/com.xue.finviz-to-tv.ntfy-subscriber`.

| Notification          | Sent when                                                                                           |
| --------------------- | --------------------------------------------------------------------------------------------------- |
| New gappers           | a morning-gap scan finds names not seen in an earlier same-phase scan that day (a name counts as seen only once its push went out, so a failed push is repeated by the next scan) |
| **PROMOTED** (high)   | a pre-market gapper first passes the post-open cumulative-volume gate                               |
| **SKIPPED** (high)    | a scheduled scan exits because the network never came up                                            |
| RS workflow failure   | a launchd RS-workflow trigger fails, or the cloud run it dispatched fails / is cancelled            |
| **OpenD down** (high) | Futu OpenD is unreachable at the start of an EOD run or an in-window morning-gap scan; once per day |
| **Battery low** (high) | a scheduled run starts on battery below 20% (a plain battery run with the lid open is fine and silent); once per day |
| Scan delayed          | a run was frozen ≥ 3 min by system sleep — on battery a closed lid stops every scheduled scan until it is opened |
| **Finviz broken** (high) | a US EOD run's Finviz screens all return 0 rows or a filter code is rejected; once per day       |
| Catalyst Report Ready | the pre-market catalyst report is written (only when that report is enabled)                        |

## LLM Reports

> **Daily LLM generation has been off since 2026-09-17.** The report step in `run_eod.sh` is commented out and `[morning_gap_catalyst].enabled = false`. The code is kept for manual runs.

### CANSLIM Report

`uv run main.py --mode report --market us [--date YYYY-MM-DD]` reads the day's long-side `.txt` files (Shorts and Morning Gap excluded), takes up to 30 names by group priority, and writes a self-contained `output/Reports/PostMarket/<date>_us.html`. `--market hk` also works.

- **Structured fields:** SEC EDGAR companyfacts first, yfinance fallback — market cap, EPS / revenue with YoY trajectories, PE, ROE, institutional holding, earnings date, RS percentile.
- **Evidence prefetch** (`[report.evidence]`): yfinance news / analyst consensus / earnings calendar plus recent EDGAR filings are fetched per ticker for **one no-tool LLM call**; web search is offered only when that evidence is thin.
- **Language:** data fields in English, qualitative analysis in Simplified Chinese.
- **Soft-fail:** missing keys skip the report; `.txt` output is never affected.

| Backend (`[report] backend`) | Web search          | Default model                                      | Keys (`.env`)                                                                 |
| ---------------------------- | ------------------- | -------------------------------------------------- | ----------------------------------------------------------------------------- |
| `deepseek` (shipped default) | Tavily              | `deepseek-v4-pro`                                  | `DEEPSEEK_API_KEY` + `TAVILY_API_KEY`                                         |
| `anthropic`                  | native `web_search` | `claude-sonnet-4-6`                                | `ANTHROPIC_API_KEY`                                                           |
| `kimi` / `glm` / `minimax`   | Tavily              | `kimi-k2-turbo-preview` / `glm-4.6` / `MiniMax-M2` | `MOONSHOT_API_KEY` / `ZHIPUAI_API_KEY` / `MINIMAX_API_KEY` + `TAVILY_API_KEY` |

All backends go through the Anthropic SDK (non-Anthropic vendors via their Anthropic-compatible endpoints). Copy `.env.example` to `.env` for the keys.

### Pre-Market Catalyst Report

When enabled (`[morning_gap_catalyst]`), a pre-market scan that finds fresh US gappers spawns a **detached subprocess** — it never blocks the scan — that always uses DeepSeek + Tavily and reads only the scan's JSON snapshot. Output: `output/Reports/PreMarket/<date>_us_premarket.html`, re-rendered across the −20/−10/−5 scans, followed by a "Catalyst Report Ready" ntfy push.

## Automation

macOS launchd + pmset; all times HKT. Plists live in `~/Library/LaunchAgents/` (source copies in `scripts/`).

| Slot            | Trigger                               | Runs                            | Plist (`com.xue.finviz-to-tv.*`) |
| --------------- | ------------------------------------- | ------------------------------- | -------------------------------- |
| US EOD          | Tue–Sat 10:00                         | `scripts/run_eod.sh`            | `plist`                          |
| HK EOD          | Mon–Fri 20:00                         | `scripts/run_hk_eod.sh`         | `hk-eod.plist`                   |
| US Morning Gap  | 90 entries/week (9 offsets × EDT/EST) | `--mode morning-gap`            | `morning-gap.plist`              |
| HK Morning Gap  | Mon–Fri × 6 offsets (09:40–10:30)     | `--mode hk-morning-gap`         | `hk-morning-gap.plist`           |
| US RS trigger   | Tue–Sat 08:45                         | `gh workflow run`               | `us-rs-3m-trigger.plist`         |
| HK RS trigger   | Mon–Fri 18:45                         | `gh workflow run`               | `hk-rs-trigger.plist`            |
| ntfy subscriber | resident (KeepAlive)                  | ntfy → Notification Center      | `ntfy-subscriber.plist`          |
| Wake reschedule | Sundays 18:00 (root LaunchDaemon)     | `schedule_morning_gap_wakes.py` | `schedule-wakes.plist`           |

- Each EOD wrapper runs the EOD scan (watchdog: 150 min US — it must outlast the 120-minute 12M freshness wait plus a full run — / 45 min HK; a watchdog kill logs an `[ERROR] [watchdog]` line and pushes a high-priority ntfy), then the `--dry-run` rs-line audit as a soft step; the exit code reflects only the EOD scan.
- Morning-gap runs **self-validate their time window and clean-exit outside it**, so extra or missed wakes are harmless.
- Before a run starts, a network gate waits (≤ 300 s) for the hosts that mode actually uses: morning-gap probes Yahoo only, `hk-eod` GitHub raw + Yahoo, `us-eod` adds finviz.com — a Finviz blip no longer costs the HK run or a gap-scan window.
- The RS triggers dispatch the cloud workflows ahead of each EOD (US 08:45, HK 18:45) because GitHub's scheduled cron can be hours late or skipped; the workflow commit is idempotent, so a double-fire is harmless. A failed run pushes an ntfy alert and the EOD falls back to the previous day's table.
- 10:00 lands after the US close (EDT and EST) and after the 08:45 cloud job that publishes both US RS tables (about 10 minutes — see [Cloud RS Tables](#cloud-rs-tables)). 20:00 leaves 4 hours after the HK close for data to settle.

```bash
sudo pmset repeat wakeorpoweron TWRFS 09:59:00       # wake for the US slot ("wakeorpoweron" on macOS 26+)
launchctl load ~/Library/LaunchAgents/com.xue.finviz-to-tv.plist
launchctl load ~/Library/LaunchAgents/com.xue.finviz-to-tv.hk-eod.plist
launchctl load ~/Library/LaunchAgents/com.xue.finviz-to-tv.morning-gap.plist
sudo uv run scripts/schedule_morning_gap_wakes.py    # one-shot morning-gap wakes (first install; the LaunchDaemon re-runs it weekly)
```

## Configuration

All filters, thresholds, group mappings and the ETF list live in [`config.toml`](config.toml); API keys and the ntfy topic (`NTFY_TOPIC`) go in `.env` (gitignored; see `.env.example`). Architecture notes and invariants: [`CLAUDE.md`](CLAUDE.md).

## Dependencies

Python ≥ 3.12 — [finviz](https://github.com/mariostoev/finviz), [yfinance](https://github.com/ranaroussi/yfinance), [futu-api](https://pypi.org/project/futu-api/), [curl-cffi](https://pypi.org/project/curl-cffi/), [openpyxl](https://openpyxl.readthedocs.io/), [anthropic](https://pypi.org/project/anthropic/) (reports), [httpx](https://www.python-httpx.org/) (Tavily + TV sync), [markdown](https://pypi.org/project/Markdown/). Dev: pytest + pytest-asyncio.

## References

Only the key resources are listed here — this is not exhaustive; plenty of other material informed the methodology.

**Books:**

- _How to Make Money in Stocks_ — William O'Neil (the source of CANSLIM and the IBD RS system)
- _Victory in Stock Trading: Strategy and Tactics of the 2020 U.S. Investing Champion_ — Oliver Kell
- _Trade Like a Stock Market Wizard_ — Mark Minervini
- _Think & Trade Like a Champion_ — Mark Minervini
- _A Complete Guide to Volume Price Analysis_ — Anna Coulling
- _The Power of Japanese Candlestick Charts_ — Fred K.H. Tam
- _The Trader's Handbook: Winning Habits and Routines of Successful Traders_ — Richard Moglen, Nick Schmidt, et al.
- _Market Wizards: The Next Generation: The World's Top Young Traders Reveal How They Beat the Market_ — Jack D. Schwager, George F. Coyle

**Sites & channels:**

- [Qullamaggie](https://qullamaggie.com/)
- [TraderLion](https://traderlion.com/)
- [Stockbee](https://stockbee.biz/)
- [Investor's Business Daily](https://www.youtube.com/@investorsbusinessdaily) (YouTuber)
- [Real Simple Ariel](https://www.youtube.com/@RealSimpleAriel) (YouTuber)
- [TheOneLanceB](https://www.youtube.com/@TheOneLanceB) (YouTuber)
- [TA Plot](https://www.youtube.com/@TAPlot) (YouTuber)
- [SMB Capital](https://www.youtube.com/@smbcapital) (YouTuber)
- [Qullamaggie](https://www.youtube.com/@Qullamaggie) (YouTuber)

**YouTube videos:**

- [The Simple Trading Setup That Made Lance Breitstein Millions](https://youtu.be/R215f4fj7V8) (TraderLion)
- [Trading Super-performance. Trade Like Market Wizard David Ryan](https://youtu.be/ZK5cnVQ2V3Q) (TraderLion)
- [How Hedge Fund Managers Trade Pullbacks — Exclusive with Charles Harris](https://youtu.be/ivL6E6Lc6gM) (TraderLion)
- [The Wedge Pop Trading Setup of Trading Champion Oliver Kell](https://youtu.be/m8F3KkBDtC0) (TraderLion)
- [The 10 Principles of Trading with Investing Champion Oliver Kell](https://youtu.be/ElocJ-b_NTs) (TraderLion)
- [How to Find and Trade the Next Tesla — Swing Trading Strategy](https://youtu.be/eu8onWJ5y34) (TraderLion)
- [The $1,000,000 Simple Trading System That Took 13 Years to Build](https://youtu.be/iu2gdI1cO88) (TraderLion)
- [The Wedge Pop Swing Trading Setup — How a Trading Champion Enters a Position](https://youtu.be/fYxSQvuwOQc) (TraderLion)
- [Low Risk Stock Setups + PDF File](https://youtu.be/R5ScKXy1ytg) (TA Plot)
- [How To Pyramid Into Stocks (21 Stock Setup Examples + PDF File)](https://youtu.be/11h6iSQkzuA) (TA Plot)
- [Sitting Tight for the Right Low Risk Entry](https://youtu.be/Mt3iZ_Orv0g) (TA Plot)
- [How Do You Know It's Time to Get In a Stock? Analyzing Recent Trades.](https://youtu.be/hfwQUpEflEg) (TA Plot)
- [Why 20% Pullbacks Build the Next Monster Run | Oliver Kell](https://youtu.be/XXZ0fLwydXU) (TraderLionClip)
- [Trading Lessons from 60+ Years in the Market | Exclusive with Stan Weinstein](https://youtu.be/PRRNI5SrUWY) (TraderLion)

**Podcast:**

- [Stock Market Today With IBD](https://podcasts.apple.com/us/podcast/stock-market-today-with-ibd/id1685322096)
