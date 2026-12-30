**English** | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)

# Daily Stock Screener Pipeline

A scheduled momentum scanner for US and HK stocks. Every day it screens long and short candidates following the William O'Neil / Oliver Kell / Kristjan Kullamägi playbook, ranks a fixed ETF list by relative strength, and exports watchlists for TradingView, Webull, and Futu (moomoo).

## Table of Contents

- [Overview](#overview)
- [Quick Start](#quick-start)
- [US Screeners](#us-screeners)
  - [Shared Gates](#shared-gates) · [RS Gates by Group](#rs-gates-by-group) · [Longs](#longs) · [Leaders](#leaders) · [Conditional RS](#conditional-rs) · [US Shorts](#us-shorts) · [US Wedge Drop & EMA Crossback](#us-wedge-drop--ema-crossback) · [US IPO](#us-ipo) · [EOD Repeat](#eod-repeat) · [ETF Strength Ranking](#etf-strength-ranking) · [US Morning Gap](#us-morning-gap)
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
| US EOD         | Tue–Sat 10:00                    | Longs (6 groups), Leaders, conditional RS, Shorts, Wedge Drop / EMA Crossback, IPO, Repeat, **ETF strength ranking**, RS top-10 |
| HK EOD         | Mon–Fri 20:00                    | EarningsGap / HighVolume / GapUp / Leaders / conditional RS, Shorts, IPO, RS top-10                 |
| US Morning Gap | 11 scans around the 09:30 ET open | pre-market gappers (−20/−10/−5 min) and volume-confirmed post-open gappers (+1/+2 min, then +5…+30 min), ntfy push |
| HK Morning Gap | 7 scans after the 09:30 HKT open | post-open gappers (+1…+30 min), ntfy push                                                           |

**Data sources:**

| Source                   | Used for                                                                                                                                         |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Finviz                   | US screener discovery (all scans add `ind_stocksonly`, so no ETFs/ETNs)                                                                          |
| yfinance                 | daily bars — dollar volume, ADR%, Rel Vol, SMA, performance; HK k-lines + HSI history; the ETF ranking                                           |
| Futu OpenD               | morning-gap snapshots (US + HK), exact market caps, US listing dates (IPO list), HSI day change, watchlist-group sync                                                         |
| GitHub Actions → `data/` | RS percentile tables (US and HK, 12M + 3M), the HK metrics frame and the Wedge Drop / EMA Crossback table — computed in the cloud because yfinance throttles home IPs; the local run downloads them |
| nasdaqtrader.com         | US RS universe (`nasdaqtraded.txt`, filtered to common equity by security name)                                                                  |
| HKEX stock list          | HK main-board universe (~2,400 names)                                                                                                            |
| stockanalysis.com        | ETF constituents for the `Strongest holdings` line (fallback: yfinance top 10)                                                                   |

Results are written as dated `.txt` watchlists (TradingView comma-separated, Webull newline-separated). Futu group sync and TradingView list sync are optional (Futu sync is currently off). LLM research reports are available on demand ([daily generation is off](#llm-reports)).

## Quick Start

```bash
uv sync                                              # install
uv run main.py --mode us-eod                         # US EOD (Longs/Leaders/RS/Shorts/Wedge Drop/EMA Crossback/IPO/Repeat + ETF ranking)
uv run main.py --mode hk-eod                         # HK EOD (long side + Shorts + IPO)
uv run main.py --mode morning-gap                    # US gap scan (clean-exits outside its ET window)
uv run main.py --mode hk-morning-gap                 # HK gap scan (post-open only)
uv run main.py --mode etf-rs                         # rerun the ETF strength ranking alone
uv run main.py --mode rs-line-audit --market both    # score the master by RS-line trend; prompts before pruning
uv run main.py --mode report --market us             # CANSLIM report for the latest US names (manual; needs API keys)
uv run pytest tests/ -v                              # tests
```

`--mode eod` still runs US + HK together, but the schedule uses the per-market modes — at 10:00 HKT the HK daily bar is incomplete.

## US Screeners

### Shared Gates

Two gates computed from yfinance daily bars. `[settings]` holds the defaults; Shorts, Morning Gap and the Wedge Drop lists set their own values (see their sections).

| Gate          | Threshold                                                        | Applies to                                   |
| ------------- | ---------------------------------------------------------------- | -------------------------------------------- |
| Dollar Volume | price × 20-day avg volume ≥ $100M (Shorts: ≥ $20M)               | Longs, Leaders, RS, Shorts, IPO, Morning Gap |
| ADR%          | mean(`(High − Low) / Close`) × 100 over 20 completed bars ≥ 4.0% | same                                         |

ADR% (Kristjan Kullamägi-style) measures how much a stock moves _now_. The floor is 4.0% everywhere — US and HK, EOD and Morning Gap, and the ETF leaders watchlist. The one exception is the 3.5% big-gap bypass (below, and in both Morning Gap scans).

**Big-gap bypass (EOD: TheSetup / EarningsGap only):** when the day's opening gap is ≥ 10%, the ADR% floor relaxes to 3.5%, so a low-volatility large cap's earnings gap can still surface. TheSetup itself requires a gap ≥ 10%, so its effective floor is always 3.5%. Per-group keys in `[[longs]]`: `adr_bypass_gap_percent` / `adr_bypass_min_percent`; remove them to disable.

### RS Gates by Group

Doctrine: **event groups check long-term strength (12M ≥ 85); Leaders, conditional RS, Shorts and IPO check recent strength (3M ≥ 90).** Each 12M tier has its own key; the 3M tier is one shared key. `0` disables a tier.

| Group                                                             | 12M gate                                | 3M gate                         |
| ----------------------------------------------------------------- | --------------------------------------- | ------------------------------- |
| Longs: EarningsGap / HighVolume / GapUp / NewHigh52W / TopGainers | `min_rs_percentile_longs` = **85**      | —                               |
| Longs: TheSetup                                                   | off (per-group `min_rs_percentile = 0`) | —                               |
| Leaders                                                           | `min_rs_percentile` = 0 (off)           | `min_rs_percentile_3m` = **90** |
| Conditional RS                                                    | `min_rs_percentile_rs` = 0 (off)        | **90**                          |
| US Shorts                                                         | `min_rs_percentile_shorts` = 0 (off)    | **90**                          |
| US IPO (≥ 64 days of history)                                     | —                                       | **90**                          |
| US IPO (21–63 days; younger: floors only)                         | —                                       | no RS — 4-week gain > 20%       |
| Wedge Drop / EMA Crossback, Morning Gap, ETF ranking              | —                                       | —                               |

- Tickers **missing** from an RS table are kept, not dropped.
- A failed table fetch walks back ≤ 3 days, then passes through ungated with a warning — never a hard failure.
- `min_rs_percentile_rs` / `_shorts` inherit the Longs value when **unset**; keep them explicitly `0` to stay off.

### Longs

Oliver Kell's momentum/breakout setups. Six mutually exclusive groups — the earlier group wins, so a ticker lands in at most one Longs file per day. All share: Small Cap+, Price > $10, Avg Vol ≥ 500K, above SMA50 & SMA200, plus the shared gates.

| Priority | Group         | Additional filters                                                                                                |
| -------- | ------------- | ----------------------------------------------------------------------------------------------------------------- |
| 0        | `TheSetup`    | Gap Up 10%+, Rel Vol ≥ 2× 20-day avg (yfinance). **No RS gate** — the heavy-volume gap is the signal |
| 1        | `EarningsGap` | Earnings today or yesterday after the close (two screens, unioned), Rel Vol > 1.5, Gap Up 5%+        |
| 2        | `NewHigh52W`  | New 52-week High                                                                                     |
| 3        | `HighVolume`  | Day Up, Rel Vol ≥ 3× 20-day avg (yfinance)                                                           |
| 4        | `GapUp`       | Gap Up 3%+                                                                                           |
| 5        | `TopGainers`  | Finviz signal Top Gainers                                                                            |

### Leaders

Long-term trend leaders: Small Cap+, Avg Vol ≥ 500K, Price > $10, above SMA50 & SMA200, shared gates, RS 3M ≥ 90. Five performance windows merged into one `Leaders.txt`:

| 4 weeks | 13 weeks | 26 weeks | YTD     | 52 weeks |
| ------- | -------- | -------- | ------- | -------- |
| ≥ +30%  | ≥ +50%   | ≥ +100%  | ≥ +100% | ≥ +100%  |

The 52-week window is +100% because Finviz has no +150% preset. HK Leaders compute the windows locally and use +150%.

### Conditional RS

Stocks holding up in a weak tape. **Runs only when SPY and QQQ are both down ≥ 1.0% on the day.** Filters: Small Cap+, Avg Vol ≥ 500K, Price > $10, Day Up, above SMA50 & SMA200, shared gates, RS 3M ≥ 90.

### US Shorts

Kristjan Kullamägi's parabolic blow-off setup: strong names that have run too far, too fast. Re-detected daily (excluded from all dedup) and written to `<date>_Shorts.txt`.

Shorts have their **own floors**, lower than the long side's: price > $5, cap > $50M, dollar volume ≥ $20M. Average volume (500K) and ADR% (4.0%) are the same.

1. **Finviz** (`[shorts].filters`): price 20%+ above SMA20, above SMA50, plus the price, cap and average-volume floors above.
2. **RS:** 3M ≥ 90 (the 12M tier is off; tickers missing from the table are kept).
3. **yfinance daily bars + market cap**, in order:

| Filter              | Threshold                                                                                                |
| ------------------- | -------------------------------------------------------------------------------------------------------- |
| Performance         | up over any of the last 10, 15 or 20 trading days (2, 3 or 4 weeks): **50%+** (cap ≥ $10B) / **200%+** ($2B–$10B) / **300%+** (< $2B) |
| Dollar Volume       | price × 20-day avg volume ≥ **$20M** (`[shorts].min_dollar_volume`)                                      |
| ADR%                | ≥ 4.0% over 20 bars (inherits `[settings].min_adr_percent`)                                              |
| Consecutive up days | ≥ 3 higher closes in a row                                                                               |

While the US market is open, today's incomplete bar is left out of all four. Market cap comes from the Futu snapshot (exact value; Finviz strings like `"1.23B"` mis-bucket names near the tier boundaries), falling back to Finviz. Config: `[shorts]`.

### US Wedge Drop & EMA Crossback

Three consecutive stages of Oliver Kell's down cycle, as **lists for chart review, not entry signals**. Re-detected daily (excluded from all dedup), most extended name first.

- **Wedge Drop Setup** → `<date>_WedgeDropSetup.txt`. One step before the break: extended with a lower high like a Wedge Drop (next bullet; here the 5 sessions include today), but not yet below both EMAs, and at most 0.25 ATR above EMA20 (`setup_max_pos_atr`; raise it for a longer, more complete list). In the backtest about 40% broke the next day and 75% within five, so use it to set alerts.
- **Wedge Drop** → `<date>_WedgeDrop.txt`. The close stood ≥ 10% above EMA20 within the last 20 sessions; the high of the prior 5 sessions is below the high of the 20 before them (lower high); today's close is below both EMA10 and EMA20, and yesterday's was not.
- **EMA Crossback** → `<date>_EMACrossback.txt`. A Wedge Drop within the last 30 sessions; EMA10 < EMA20 with EMA20 falling, at most 1 ATR apart; the close within −0.5 … +0.2 ATR of EMA20; a drop of ≥ 15% inside 40 sessions, then ≥ 3 sessions of rally that retraced ≤ 50% on volume below the 50-day average. Listed when price reaches the EMAs, without waiting for a rejection there.

A name can go through the stages more than once: in the backtest about half of the Setup names had already broken down and bounced within the prior 30 sessions (they broke again as often as fresh ones), and about one in ten was in EMACrossback on the same day.

Floors: price > $10, cap ≥ $300M, Avg Vol ≥ 500K, ADR% ≥ 4.0%, 20-day mean of close × volume ≥ $50M. No RS gate. A name needs at least 90 daily bars.

Computed by the US RS cloud job and published to `data/us_short_setups/`; `us-eod` writes the lists only when the file is for the latest completed session. Backtest and caveats: `docs/decisions.md`, 2026-12-16. Config: `[us_short_setups]` — the thresholds are read by the cloud job, so a change takes effect once pushed; `enabled` and `min_market_cap` apply locally (cap from Futu; a name with no cap on record is kept).

### US IPO

US names listed within the last year, emitted the first day they pass the ladder below — as early as the listing day. Floors are judged on the bars a listing has so far; the trend and strength gates switch on as history accumulates. HK uses the same gates on its own pool, with a 20-day minimum (see [HK IPO](#hk-ipo)).

Candidates are the union of three sources:

- **Futu listing dates** — every NASDAQ / NYSE / AMEX stock listed within 365 days. Futu carries a listing from its first day, so this is the source that makes first-day entry work; it needs OpenD.
- **A Finviz IPO-date screen** (`ipodate_prevyear`) — keeps the list from going blank when OpenD is down.
- **Long-side candidates yfinance could not evaluate** (too few bars, or a data gap).

A candidate whose last daily bar is more than one session old is dropped before the ladder: it stopped trading (acquired, delisted) and its last bars would otherwise read as a first-day listing.

| Gate                       | US               | HK               | Active when (US)               | Active when (HK) |
| -------------------------- | ---------------- | ---------------- | ------------------------------ | ---------------- |
| History                    | —                | ≥ 20 trading days | —                              | always           |
| Market cap                 | ≥ $300M          | ≥ HK$300M        | always                         | always           |
| Price                      | ≥ $10            | ≥ HK$50          | always                         | always           |
| Avg volume / Dollar volume | ≥ 500K / ≥ $100M | ≥ 1M / ≥ HK$100M | from day 1, on the bars so far | ≥ 20 days        |
| ADR%                       | ≥ 4.0%           | ≥ 4.0%           | from day 1, on the bars so far | ≥ 20 days        |
| 4-week gain                | > 20%            | > 20%            | 21–63 days                     | < 64 days        |
| Above SMA50                | ✓                | ✓                | ≥ 50 days                      | ≥ 50 days        |
| RS 3M                      | ≥ 90 (vs SPY)    | ≥ 90 (vs HSI)    | ≥ 64 days                      | ≥ 64 days        |
| Above SMA200               | ✓                | ✓                | ≥ 200 days                     | ≥ 200 days       |

- **First 20 days (US):** only the floors apply. There is no 4-week gain yet and the listing's direction is not judged — a first day that closes below its open still qualifies. If Yahoo has not published the first day's bar when `us-eod` runs, the bar comes from the Futu snapshot.
- **Direction gate:** a listing too young for a 3M RS (US: 21–63 days; HK: under 64) must have a 4-week gain strictly above 20% (`ipo_min_perf_4w`, in `[settings]` for US and `[hk_settings]` for HK; remove the key to disable). In HK a 20-day listing has no 4-week gain yet and is not emitted that day.
- **Emitted once:** own master `eod_seen_IPO.txt`. The later gates therefore only matter for a listing that did not clear the floors in its first 20 days. The regular groups are unaffected — a new listing that passes a Longs screen still enters its group.
- A US candidate's 3M score is computed locally from its own k-lines and ranked into the cloud table's `raw_score` distribution.
- A long-side drop found in the 12M RS table (≥ 120 daily bars) is not a new issue and is left out (transient yfinance gap).
- Config: `[us_ipo]` for the candidate pool, `[settings]` for the thresholds. Output: `<date>_IPO.txt`, Futu group `IPO`.

### EOD Repeat

Names already in the cross-day master that **re-fire an event group today** (TheSetup / EarningsGap / HighVolume / GapUp / TopGainers) are collected in `<date>_Repeat.txt` for re-review. NewHigh52W and Leaders are excluded — they are persistent states that would re-fire daily. Read-only with respect to the master; each group's own file keeps its "new names only" meaning. Futu/TV mappings ship commented out (create a `Repeat` group by hand first). Config: `[eod_repeat]`.

### ETF Strength Ranking

A daily sector / theme rotation view: a fixed list of 68 ETFs (US sectors and themes) ranked by strength relative to SPY, over three windows at once — 3, 6 and 12 months. The result is a web page, rebuilt after every US close:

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
| **Emerging** | not leading, but 3M rank in the top 10 after climbing ≥ 15 places in 10 sessions — or still outside the top 10 on both 3M and 6M, with the 3M rank up more than 20 places in 10 sessions | row filled blue  |
| **Rising**   | not leading; 3M rank up ≥ 3 places in 10 sessions                                | —                |
| **Fading**   | not leading; 3M rank down ≥ 3 places in 10 sessions                              | —                |
| **Flat**     | not leading; 3M rank moved less than 3 places in 10 sessions                     | —                |

- The day count is also drawn as a thin bar (full = 63 days); on equal days, the lower sum of today's 3M and 6M ranks comes first.
- ETFs with no day inside both top 10s in the last 63 sessions sit unranked at the end of the table, and only Emerging is shown there — a fresh climber usually has 0 days because its 6M rank lags (SHLD above).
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
- Under each ETF come up to two more lines: its top-10 holdings, and `Strongest holdings (3M):` — the strongest of its main US-listed holdings over 3 months, strongest first (`3M强:` / `3M強:` in the Chinese views). A line with nothing to show is left out.
- Two dividers split the table: "RS below 90" and "Rank 21 and below".

The rest of the page:

- **How to read this page:** a panel under the title, closed by default, with the RS and excess definitions, the three formulas, the rule behind each status, the number of sessions in the history and the build date.
- **Data date:** the intro line reads "Data as of the `<date>` US close, N ETFs".
- **Language:** an `EN | 简体 | 繁體` switch at the top right, English by default, remembered in the browser. English ETF names come from `[etf_rs.names_en]`; English holdings are derived from the one `[etf_rs.holdings]` table through the `[etf_rs.terms_en]` glossary; Traditional Chinese is converted with OpenCC (`s2hk`).
- **Weighting tag (currently off):** `[etf_rs.weighting]` classifies every ETF; the page draws it as a small tag after the ticker only when `[etf_rs].show_weighting = true` (default `false`).

#### How the three windows are scored

The three windows share one method and differ only in how far back they look: recent gains count more, the weighted return is computed for the ETF and for SPY, their difference is the excess, and the excess ranks the list and gives the RS. `R21` is the return over the last 21 trading days, and so on.

| Window           | Weighted return                            | Minimum bars | Used by                                                        |
| ---------------- | ------------------------------------------ | -----------: | -------------------------------------------------------------- |
| 3M (short term)  | `0.4·R21 + 0.3·R42 + 0.3·R63`              |           64 | the page, the `3M强:` line, the leaders list                   |
| 6M (medium term) | `0.4·R42 + 0.3·R84 + 0.3·R126`             |          127 | the page only                                                  |
| 12M (long term)  | `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252` |          253 | the page only                                                  |

- 3M is the same formula as the stocks' 3M RS, and 12M uses the quarter weights of the stocks' 12M table. 6M and 12M exist on the page only — no file or gate uses them.
- An ETF without enough daily bars has no rank on that window. Under 64 bars (a fund listed less than about three months) it stays out of the ranking entirely and the run logs it, so the page can show fewer ETFs than the list has.
- **History is recomputed:** every run fetches 2 years of daily bars and rescores each past trading day from the same klines (the page keeps ~250 sessions; no state file), and both tables are computed in the page from that history. Past days use today's ticker list and adjusted closes, so a past day can sit a place or two off what the page showed that day.
- **Same name = same instrument:** tickers with an identical name collapse to the strongest one (no such pair in the current list); the log lists what was hidden.

#### When it updates

- **Online:** a GitHub Actions workflow (`etf_rs_page.yml`) builds the page in the cloud, with the same code as the local run, and deploys it to GitHub Pages. It runs after the US RS cloud job, again at the end of `run_eod.sh`, and on a backup cron. When a build produces no page, the previous one stays live.
- **Locally:** a soft step at the end of every `us-eod` run (a failure never affects EOD); rerun alone with `--mode etf-rs`. It writes the local copy of the page and updates the leaders watchlist, which is rewritten only when its names change (paths under [Output](#output)). The dated 3M ranking text file is off since 2026-12-17 — the page shows the same ranking; `[etf_rs].write_txt = true` brings it back.

#### Maintaining the list

A new ETF needs one line in each of four tables:

| Table                | What goes in                                                                             |
| -------------------- | ---------------------------------------------------------------------------------------- |
| `[etf_rs.tickers]`   | `TICKER = "name"` — the Chinese name used by the page's Chinese views (and the ranking file) |
| `[etf_rs.holdings]`  | static, hand-maintained top-10 holdings; no API refresh; missing entry → segment omitted |
| `[etf_rs.names_en]`  | the page's English name                                                                  |
| `[etf_rs.weighting]` | the weighting scheme, one of `等权` / `市值加权` / `规则加权` / `主动管理` / `单一资产`  |

A new Chinese fragment in a holdings line also needs a `[etf_rs.terms_en]` entry. A test reads the real `config.toml` and fails on a missing `names_en`, `weighting` or `terms_en` line.

### US Morning Gap

Eleven scans per day: **pre-market** at −20/−10/−5 min → `MorningGapPre{20,10,5}.txt`; **post-open** at +1/+2 min and +5…+30 min → `MorningGap{1,2,5..30}.txt`. Each scan writes its own snapshot; a scan that finds nothing writes no file. No RS gate.

**Phase 1 — Futu snapshot discovery** (NASDAQ / NYSE / AMEX common stocks):

| Filter            | Threshold                                      |
| ----------------- | ---------------------------------------------- |
| Market cap, price | ≥ $300M, ≥ $10                                 |
| Gap (pre-market)  | `pre_change_rate` ≥ 3%, with pre-market trades |
| Gap (post-open)   | `(last_price − prev_close) / prev_close` ≥ 3%  |

**Phase 2 — yfinance + Futu volume:**

| Filter               | Threshold                                                                                         | Pre | Post |
| -------------------- | ------------------------------------------------------------------------------------------------- | --- | ---- |
| 20-day avg volume    | ≥ 500K shares/day                                                                                 | ✓   | ✓    |
| Pre-market volume    | Futu `pre_volume` ≥ 5% × 20-day avg volume (2% when gap ≥ 10%) — drops thin-tape gaps             | ✓   | —    |
| Dollar Volume        | ≥ $100M; ≥ $20M when gap ≥ 10%                                                                    | ✓   | ✓    |
| ADR%                 | ≥ 4.0% (same as EOD); ≥ 3.5% when gap ≥ 10%                                                       | ✓   | ✓    |
| SMA50 / SMA200 trend | **live price** above both; gap ≥ 10% waives SMA50 only — SMA200 is never waived                   | ✓   | ✓    |
| Intraday volume      | cumulative volume since 09:30 ET ≥ 20-day avg daily volume × minutes since the open ÷ 390 × 2 (`cumulative_volume_pace`): 0.5% at +1 min, 2.6% at +5, 15.4% at +30 | —   | ✓    |

- The averages always come from completed daily bars; only the comparison uses the live price.
- **Daily bars are downloaded once a day per ticker** (`output/state/gap_daily_bars_{US,HK}_<date>.pkl`): everything built from them is fixed before the open, so a scan asks Yahoo only for names no earlier scan of the day has seen. Live price and volume come from Futu on every scan and are never cached. `cache_daily_bars = false` turns the cache off.
- A recent IPO with 50–199 completed bars has no SMA200 yet, so it is gated on SMA50 alone and the gap waiver does not apply; under 50 bars it is dropped.
- Requires FutuOpenD with US Lv1 quotes — there is no Finviz fallback.
- Config: `[morning_gap]` — it affects the US morning-gap scans only (`adr_days` is inherited from `[settings]`).

## HK Screeners

Same methodology as the US, thresholds in HKD, universe = HKEX main board. Output uses TradingView's `HKEX:NNN` format with leading zeros stripped.

### HK Baseline

Shared by all five long-side groups (`[hk_settings]`):

| Gate                 | Threshold                                           | Notes                                        |
| -------------------- | --------------------------------------------------- | -------------------------------------------- |
| Market cap           | ≥ HK$300M                                           | from the Futu snapshot                       |
| Avg volume           | ≥ 1M shares/day (20-day)                            |                                              |
| Dollar Volume        | ≥ HK$100M (20-day)                                  |                                              |
| ADR%                 | ≥ 4.0%                                              | same as the US                               |
| Price                | ≥ HK$50                                             |                                              |
| Above SMA50 & SMA200 | both                                                |                                              |
| RS (vs HSI)          | event groups **12M ≥ 85**; Leaders / RS **3M ≥ 90** | mirrors the US split                         |

### HK Long-Side Groups

Priority-ordered: each ticker enters at most one of groups 1–4 per day. HK RS is exempt from dedup — re-listing a strong name on a weak day is the point.

| Priority | Group          | Additional gates                                                                 |
| -------- | -------------- | -------------------------------------------------------------------------------- |
| 1        | HK EarningsGap | day change ≥ 3% + Rel Vol ≥ 3 (pattern proxy — HK has no earnings calendar)      |
| 2        | HK HighVolume  | Rel Vol ≥ 3                                                                      |
| 3        | HK GapUp       | day change ≥ 3%                                                                  |
| 4        | HK Leaders     | any of 4W +30% / 13W +50% / 26W +100% / YTD +100% / 52W +150%                    |
| 5        | HK RS          | green close; **runs only when HSI is down ≥ 1.0% on the day** (`hsi_rs_trigger`) |

- **Day change** is the close against the prior close (`min_gap_percent`), not the opening gap.
- **Data:** the metrics frame and RS tables are fetched from the cloud (`data/hk_metrics/`, `data/hk_rs/`). A missing metrics frame falls back to a local yfinance fetch; a missing RS table (after walking back ≤ 3 days) leaves the RS gates open.
- **Data-day rule:** the cloud frame (published around 19:00 HKT) always carries the settled close. A run that falls back to the local fetch before 20:00 trims today's incomplete bar and skips the HSI-triggered RS group. Weekend reruns map to the previous Friday.
- **OpenD:** market caps and the HSI trigger come from Futu. With OpenD offline, HK RS does not run, and names that clear the price and dollar-volume floors get their cap from yfinance instead — slower, skipped when more than 400 names qualify, and only when the metrics frame came from the cloud. With no caps at all, every long-side group and the IPO list come out empty, and the log says so.

### HK Shorts

Same shape as US Shorts, in HKD: RS 3M ≥ 90 (vs HSI), price 20%+ above SMA20 and above SMA50, cap ≥ HK$50M, avg vol ≥ 1M shares/day, dollar volume ≥ HK$50M, ADR% ≥ 4.0%, performance 50% / 200% / 300% by cap tier (≥ HK$10B / HK$2B–10B / HK$50M–2B), ≥ 3 consecutive up days. No price floor. Config: `[hk_shorts]`.

### HK IPO

Main-board tickers with fewer than 253 daily closes (not enough for a 12M RS). Gates and thresholds are the HK columns of the [US IPO](#us-ipo) table. A ≥ 64-day name missing from the cloud 3M table is dropped. Own master `eod_seen_HKIPO.txt`; output `<date>_IPO.txt`, Futu group `HKIPO`.

### HK Morning Gap

Post-open only (Futu has no HK pre-market data): 7 scans at +1 / +2 / +5 / +10 / +15 / +20 / +30 min after the 09:30 HKT open → `HKMorningGap{1..30}.txt`; the names also go to the TradingView `🔥GappersToday` list (see TradingView sync). Gap ≥ 3%, with the same floors as the HK baseline for cap, price, volume, dollar volume and ADR%. The live-price trend gate, the SMA50 waiver, the 3.5% ADR% bypass and the cumulative-volume gate work as in the US (the volume gate scaled to the 330-minute HK session); there is no dollar-volume bypass, and if Futu's volume snapshot fails the list is written without the volume gate. Config: `[hk_morning_gap]`.

## RS Data

### Cloud RS Tables

| Table  | Formula                                                 | Benchmark | Published to                                                                           |
| ------ | ------------------------------------------------------- | --------- | -------------------------------------------------------------------------------------- |
| US 12M | `0.4·P3 + 0.2·P6 + 0.2·P9 + 0.2·P12`                    | SPY       | `data/us_rs_12m/<date>.csv` (GitHub Actions, same job as 3M)                           |
| US 3M  | `0.4·R21 + 0.3·R42 + 0.3·R63`, universe ≈ 5,800 tickers | SPY       | `data/us_rs_3m/<date>.csv` (GitHub Actions)                                            |
| HK     | both formulas, ranked within the HK main board          | HSI       | `data/hk_rs/<date>.csv` (GitHub Actions)                                               |

The local pipeline only fetches these CSVs (cached in `output/state/`, walking back ≤ 3 days on a miss). Because GitHub's own cron is unreliable, launchd dispatches the workflows ahead of each EOD — see [Automation](#automation).

**US 12M table:**

- **Source:** computed in the same cloud job as the 3M table, from one ~18-month download (`us_rs_12m.py`, formula from Fred6725/rs-log). The file is named by its _run_ date; the `Session` column holds the trading day its closes belong to.
- **Publish rule:** neither US table is published unless SPY's latest bar is the last completed session and at most 10% of the downloaded tickers still lack that bar after one re-fetch. `us-eod` then uses the previous file.
- **Freshness wait:** if the table's `Session` is behind the last completed session, `us-eod` re-fetches every 5 minutes for up to 120 minutes, then gates on the stale table with a WARNING. A later manual rerun picks up the fresh one.
- **Impact:** only the Longs event groups gate on 12M, so a stale 12M table only shifts names near the RS 85 line. On a day with no publish the 3M table is a session old as well, and there is no wait for it: Leaders, conditional RS, Shorts and IPO are gated on the previous session's ranks.

### RS-Line Annotation

The US 3M and HK CSVs also carry `rs_below_ma` / `rs_days_below_ma` / `rs_frac_below_ma`: the TraderLion-style **RS line** (price ÷ benchmark) compared with its own EMA21. The EOD log annotates long-side survivors whose RS line is below that average. **Log only** — no effect on `.txt` output or dedup. Config: `[rs_line]`.

### RS-Line Audit and Daily Top 10

`uv run main.py --mode rs-line-audit [--market us|hk|both] [--dry-run|--yes]` scores every ticker in the cross-day master by the 5-session change of its RS line's EMA21 and writes a report plus `_drop` / `_keep_ranked` sidecars to `output/rs-audit/`.

- **Pruning is manual:** a name is a drop when that change is below −0.5% and its 5-day gain is under 1× ADR% (`[rs_line]`: `tolerance`, `adr_mult`). The command prompts y/N before removing the drops from `eod_seen_{US,HK}.txt` (backed up first as `.bak.<stamp>`), so pruned names can re-qualify. `--yes` skips the prompt; `--dry-run` never touches the master.
- **Daily top 10:** each EOD wrapper chains a `--dry-run` audit as a soft step and writes the `[rs_line].top_n` (10) names whose RS line is rising fastest to `output/TV/US/rs_us_<date>.txt` (TradingView-importable) and `output/hk_rs_<date>.txt`. Not written when empty, or when fewer than half of the master's names have k-lines; a same-day rerun overwrites.

## Dedup and Pruning

1. **Within Longs** — the earlier group wins (`TheSetup > EarningsGap > NewHigh52W > HighVolume > GapUp > TopGainers`).
2. **Across groups** — Longs win over Leaders (HK: `EarningsGap > HighVolume > GapUp > Leaders`).
3. **Cross-day master** — `output/state/eod_seen_{US,HK,IPO,HKIPO}.txt`. A ticker is emitted once, on first appearance; later runs output only _new_ names. Markets are independent. Delete the file to reset.

**Exempt from all dedup** (re-detection is the point): Shorts, Wedge Drop / EMA Crossback, conditional RS, Morning Gap, and the ranking snapshots (ETF, RS top-10).

Two pruners remove weakened names from the master so they can re-qualify later; both back it up first:

- **SMA50 auto-prune (US)** — at the top of every `us-eod`. Config: `[sma50_prune]`.
  - Removed: closes below SMA50 on the last 2 completed days **and** the latest close below the prior one. A rebound under the line is kept.
  - Kept: tickers with missing, short or stale (halted) data; a yfinance outage skips the prune. The one exception is a confirmed delisting — no new bar for ≥ 10 sessions, confirmed by a second download — which is removed and only logged.
  - Output: the day's removed names go to `output/TV/US/<date>_SMA50Pruned.txt`; a same-day rerun merges into it.
- **RS-line audit (US and HK)** — manual, see [above](#rs-line-audit-and-daily-top-10).

**EMA20 first-break list (US, read-only):** right before the SMA50 prune, `us-eod` lists the master names that closed below EMA20 for the first time today (the prior close was still at or above it) in `output/TV/US/<date>_EMA20Break.txt`. A same-day rerun overwrites it; only the newest 3 files are kept. It never changes the master. Config: `[ema20_break]`.

**Master line order:** every `us-eod` / `hk-eod` re-sorts `eod_seen_US.txt` / `eod_seen_HK.txt` by **3M RS, strongest first**; names without a score go last. The order is cosmetic — dedup reads the file as a set. Without a 3M table there is no re-sort, and a run that added names leaves the file alphabetical. The IPO / HKIPO masters stay alphabetical.

US names already in the master that re-fire an event group are surfaced separately in [EOD Repeat](#eod-repeat).

## Output

```
output/
├── TV/                        # comma-separated, for TradingView "Import list..."
│   ├── US/<date>_{TheSetup,EarningsGap,HighVolume,GapUp,NewHigh52W,TopGainers,Leaders,RS,Shorts,WedgeDropSetup,WedgeDrop,EMACrossback,IPO,Repeat}.txt
│   ├── US/<date>_{MorningGapPre{20,10,5},MorningGap{1,2,5..30}}.txt
│   ├── US/<date>_ETF_rs_3m.txt   # ETF strength ranking — human-readable, NOT an import list; off by default ([etf_rs].write_txt)
│   ├── US/ETF_rs_leaders.txt     # cumulative leaders watchlist (undated master, comma-sep); <date>_ETF_rs_new.txt / <date>_ETF_rs_pruned.txt = the day's additions / removals
│   ├── US/<date>_SMA50Pruned.txt   # names the SMA50 auto-prune removed from the master today
│   ├── US/<date>_EMA20Break.txt    # master names that closed below EMA20 for the first time today
│   ├── US/rs_us_<date>.txt    # daily strongest-RS top 10 (US)
│   └── HK/<date>_{EarningsGap,HighVolume,GapUp,Leaders,RS,Shorts,IPO,HKMorningGap{1..30}}.txt
├── Webull/{US,HK}/<date>_*.txt   # newline-separated mirror, for Webull "Upload as File"
├── hk_rs_<date>.txt           # daily strongest-RS top 10 (HK)
├── rs-audit/                  # rs-line audit report + _drop / _keep_ranked sidecars
├── Reports/                   # HTML: ETF/etf_rs_trend.html (every us-eod); PostMarket/<date>_us.html (manual runs); PreMarket/<date>_us_premarket.html (only while the catalyst report is enabled)
├── state/                     # eod_seen_* masters, RS / metrics caches, morning-gap daily seen + daily-bar cache, EDGAR cache
└── launchd_*.log              # per-slot logs
```

- **Dated files only** — no "latest" copy. A scan with no results writes **no file**, and a rerun never deletes an earlier file; that day's log is the record of a 0-result scan.
- **Ticker format** — US: bare tickers, no exchange prefix (`AAPL`, `WMT`). HK: `HKEX:NNN` **without leading zeros** (`HKEX:700`, `HKEX:9988`) — TradingView silently rejects `HKEX:0700`.
- **Webull** must be newline-separated; its upload silently truncates comma lists. Only the scan watchlists are mirrored — the ETF, SMA50Pruned, EMA20Break and RS top-10 files are not.
- **Importing** — TradingView: Watchlist → "Import list..." → a file from `output/TV/`. Webull: Watchlist → "Upload as File" → the matching file from `output/Webull/`.
- **Retention** (auto-cleanup, soft-fail): TV / Webull and rs-audit 5 days (EMA20Break: also at most the newest 3 files) · RS top-10 snapshots 4 days · Reports 7 days · state caches 2–8 days. Never removed: the masters (`eod_seen_*`, `ETF_rs_leaders.txt`), the ETF page (overwritten in place), `ntfy_last_seen.txt`, `edgar_cache/` and logs (each wrapper empties its own log on the first run of a new day).

## Sync and Notifications

### Futu Sync

**Currently off** (`[futu].sync_watchlists = false`): scans no longer add names to the Futu groups, and what is already in them is left alone. Set it to `true` to turn it back on — do not use `enabled = false` for this, which also turns off Futu data the scans use (market caps, US listing dates, the US post-open volume snapshot).

When on, it fires each time a list mapped in `[futu.groups]` is written. Soft-fail: a failure logs a warning and never blocks `.txt` output; an empty result never wipes a group.

1. Start [FutuOpenD](https://openapi.futunn.com/futu-api-doc/intro/intro.html) and log in (default `127.0.0.1:11111`).
2. Create the 18 custom groups by hand in the Futu client (the API cannot create groups):
   - US: `TheSetup`, `EarningsGap`, `HighVolume`, `GapUp`, `NewHigh52W`, `TopGainers`, `Leaders`, `Shorts`, `RS`, `IPO`
   - HK: `HKShorts`, `HKEarningsGap`, `HKHighVolume`, `HKGapUp`, `HKLeaders`, `HKRS`, `HKIPO`, `HKMorningGap`
   - Optional: `Repeat`, `WedgeDropSetup`, `WedgeDrop`, `EMACrossback` — create them, then uncomment their lines in `[futu.groups]`

The 18 groups are append-only — clear them in the client when full (Futu limits: 500/group, 2,000 for active traders); the optional four are replaced with each run's names. US morning-gap names sync into `EarningsGap`.

### TradingView Sync

Uses TradingView's unofficial REST API with your `sessionid` cookie: env `TV_SESSIONID` / `TV_SESSIONID_SIGN`, or `~/.config/momentum-scanner/tv_cookie.json`. The scheduled morning-gap jobs do not read `.env`, so for them the cookie has to be in `tv_cookie.json`. Same soft-fail contract as Futu. Config: `[tv_sync]`.

**Currently on for one list only:** `only_lists = ["🔥GappersToday"]` is an allowlist, and every other name mapped in `[tv_sync.lists]` is skipped — an account that keeps its own `Leaders` / `IPO` lists would otherwise get scan output written into them. To sync another list, create it by hand in TradingView (exact, case-sensitive name) and add it to `only_lists` (empty = sync every mapped list); a list that does not exist is skipped with a warning.

`🔥GappersToday` holds the Morning Gap names of the latest session, US or HK:

- **Replacing sync:** each scan syncs the union of that market's scans of the day (US pre-market and post-open; HK post-open).
- **The two markets replace each other:** the first HK scan of the morning that finds something drops last night's US names, and the first US scan of the evening that finds something drops the morning's HK names. A session with no hits leaves the list as it was.
- **Grouped by ETF (US sessions):** the list is written in sections, one per ETF of the ETF RS list — `BUG 网络安全`, then the names under it — in order of the ETFs' 3M strength. A stock held by several ETFs goes under the strongest one; a stock in no ETF's top 25 holdings goes under `OTHER` at the end. HK sessions stay a plain list. The stock → ETF table (`output/state/etf_sections.json`) is rewritten by every US EOD run; `etf_section_lists = []` turns the grouping off.
- **Hand-added symbols do not stay:** the next sync removes them.
- **Failures:** the sync runs right after the ntfy push; a failed sync is retried once, and if it still fails a high-priority ntfy says so (once a day per market) — typically an expired cookie. When only the removal of old names fails, it is just logged and the next scan tries again.

### TradingView Indicator

The companion chart indicator used when working through the imported watchlists lives in [`docs/tradingview/adaptive_ma_pack_alerts.md`](docs/tradingview/adaptive_ma_pack_alerts.md) (Pine Script v6, overlay). Paste the code block into TradingView's Pine Editor and add it to the chart.

- **Adaptive MA pack** — EMA 5 / 10 / 20 and SMA 50 / 200 follow the chart's timeframe (daily, weekly or monthly), and intraday charts show the daily values; 15m / 30m / 65m charts also draw a true 65-minute EMA 20.
- **Close-confirmed alerts** (30m / 65m charts) — bar close reclaims the Daily EMA20, previous-day low, previous-week low or previous-day high from below (wick-break-and-recover included); at most one alert per level per day.
- **Live alerts** (any intraday chart) — price crosses up through the previous-day low / previous-week low / previous-day high / prior day's Daily EMA20 without waiting for the bar to close; by default at most 3 alerts per level per day.
- **Level lines** — previous-day low / high and previous-week low extended to the right with price labels; optional "gap-down day only" filter for every alert.
- **RVOL(t)** — cumulative volume since the open ÷ the average cumulative volume at the same minute over the past 20 days, shown in the bottom-right corner.

One "Any alert() function call" alert covers all eight conditions; the file's table lists the per-condition frequency if you prefer separate alerts. The file itself is written in Chinese.

### ntfy Notifications

Enable `[notify]`, put the topic in `.env` as `NTFY_TOPIC=<long random string>` and subscribe to it in the [ntfy](https://ntfy.sh) app; a launchd subscriber bridges the same topic to macOS Notification Center.

> **Never commit the topic.** This repository is public, and anyone who knows the topic name can read the alerts or push fake ones. Keep `ntfy_topic = ""` in `config.toml`: a value there is used by the Python alerts only, while the subscriber and the shell alerts read `.env`, so the two would split. After changing the topic, restart the subscriber: `launchctl kickstart -k gui/$(id -u)/com.xue.finviz-to-tv.ntfy-subscriber`.

| Notification          | Sent when                                                                                           |
| --------------------- | --------------------------------------------------------------------------------------------------- |
| New gappers           | a morning-gap scan finds names not seen in an earlier scan that day (if a push fails, the next scan repeats it) |
| **PROMOTED** (high)   | a pre-market gapper first passes the post-open cumulative-volume gate                               |
| **SKIPPED** (high)    | a morning-gap scan exits because the network never came up                                          |
| **EOD killed** (high) | the watchdog stops an EOD run that exceeded its time limit                                          |
| **RS workflow failure** (high) | a launchd RS trigger cannot dispatch the cloud workflow, or the run fails / is cancelled — it is re-dispatched, and a second push reports the outcome. Normal priority when the outcome can't be confirmed or a retry succeeded |
| **OpenD down** (high) | Futu OpenD is unreachable at the start of an EOD run or an in-window morning-gap scan; once per day |
| **Battery low** (high) | a scheduled run starts on battery below 20% (a plain battery run with the lid open is fine and silent); once per day |
| Scan delayed          | a run was frozen ≥ 3 min by system sleep (checked once, early in the run) — on battery a closed lid stops every scheduled scan until it is opened or the Mac is plugged in |
| **Finviz broken** (high) | a US EOD run's Finviz screens all return 0 rows or a filter code is rejected; once per day       |
| **TV sync failed** (high) | the `🔥GappersToday` sync still fails after one retry; once per day per market                      |
| Catalyst Report Ready | the pre-market catalyst report is written (only when that report is enabled)                        |

## LLM Reports

> **Daily LLM generation has been off since 2026-09-17.** The report step in `run_eod.sh` is commented out and `[morning_gap_catalyst].enabled = false`. The CANSLIM report can still be run by hand; the catalyst report needs its switch back on.

### CANSLIM Report

`uv run main.py --mode report --market us [--date YYYY-MM-DD]` reads one day's long-side `.txt` files (without `--date`: the latest day that has any; Shorts, Repeat and Morning Gap excluded), takes up to 30 names by group priority, and writes a self-contained `output/Reports/PostMarket/<date>_us.html`. `--market hk` also works.

- **Structured fields:** EPS / revenue with YoY trajectories from SEC EDGAR companyfacts (yfinance fallback); market cap, ROE, institutional holding and earnings date from yfinance; RS percentile from the local RS table.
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

macOS launchd + pmset; all times HKT. Plists are in `scripts/`; they install to `~/Library/LaunchAgents/`, except `schedule-wakes`, which goes to `/Library/LaunchDaemons/`.

| Slot            | Trigger                               | Runs                            | Plist (`com.xue.finviz-to-tv.*`) |
| --------------- | ------------------------------------- | ------------------------------- | -------------------------------- |
| US EOD          | Tue–Sat 10:00                         | `scripts/run_eod.sh`            | `plist`                          |
| HK EOD          | Mon–Fri 20:00                         | `scripts/run_hk_eod.sh`         | `hk-eod.plist`                   |
| US Morning Gap  | 110 entries/week (11 offsets × EDT/EST) | `scripts/run_morning_gap.sh`    | `morning-gap.plist`              |
| HK Morning Gap  | Mon–Fri × 7 offsets (09:31–10:00)     | `scripts/run_hk_morning_gap.sh` | `hk-morning-gap.plist`           |
| US RS trigger   | Tue–Sat 08:45                         | `gh workflow run`               | `us-rs-3m-trigger.plist`         |
| HK RS trigger   | Mon–Fri 18:45                         | `gh workflow run`               | `hk-rs-trigger.plist`            |
| ntfy subscriber | resident (KeepAlive)                  | ntfy → Notification Center      | `ntfy-subscriber.plist`          |
| Wake reschedule | Sundays 18:00 and at boot (root)      | `schedule_morning_gap_wakes.py` | `schedule-wakes.plist`           |

- Each EOD wrapper runs the scan under a watchdog (150 min US, which covers the 120-minute 12M freshness wait plus a full run; 45 min HK), then the `--dry-run` rs-line audit as a soft step. The US wrapper also triggers the ETF page rebuild. The exit code reflects only the EOD scan.
- Morning-gap runs **self-validate their time window and clean-exit outside it**, so extra or missed wakes are harmless. They also exit on a day the market is closed (`skip_closed_days`): the US asks the built-in NYSE calendar, HK asks Futu's trading calendar. When the calendar cannot answer, the scan runs. Half days are scanned; unscheduled closures are not detected.
- Before a run starts, a network gate waits (≤ 300 s) for the hosts that mode uses: morning-gap probes Yahoo, `hk-eod` GitHub raw + Yahoo, `us-eod` adds finviz.com.
- **Proxy:** launchd jobs inherit no proxy variables, so the scan and RS-trigger wrappers set them themselves (`scripts/lib/proxy_env.sh`) when the local proxy is listening — default `http://127.0.0.1:7897`; set `SCANNER_PROXY` in `.env` to another address, or to empty to turn it off. With the proxy closed the run goes direct and logs one warning. The network gate probes through the same proxy. The ntfy subscriber is not proxied.
- The RS triggers dispatch the cloud workflows ahead of each EOD because GitHub's own cron can be hours late or skipped; a double run is harmless. A failed run is re-dispatched (US up to 5 times, HK 3, 15 minutes apart) and pushes an ntfy alert; if no fresh table arrives, the EOD gates on the previous one.
- 10:00 is after the US close (EDT and EST) and after the 08:45 cloud job (about 10 minutes). 20:00 leaves 4 hours after the HK close for data to settle.

**Install** — the plists and wrapper scripts hard-code `/Users/xue/momentum-scanner`, `uv` at `/Users/xue/.local/bin/uv`, and Homebrew's `gh` and `ntfy` under `/opt/homebrew/bin`; on another machine change those paths first, and for a fork also the repo name `EricXue92/momentum-scanner` in `trigger_rs_workflow.sh`, `run_eod.sh` and the `data/` download URLs (`rs_rating.py`, `us_rs_3m.py`, `hk_rs.py`, `hk_metrics.py`, `us_short_setups.py`). `gh` must be logged in (the RS triggers and the ETF page rebuild use it).

```bash
# user agents: the EOD, morning-gap, RS-trigger and ntfy jobs
for p in scripts/com.xue.finviz-to-tv*.plist; do
  case "$p" in *schedule-wakes*) continue ;; esac
  cp "$p" ~/Library/LaunchAgents/
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/"$(basename "$p")"
done

# root daemon: queues the wakes for every job except US EOD, now and every Sunday
D=/Library/LaunchDaemons/com.xue.finviz-to-tv.schedule-wakes.plist
sudo cp scripts/com.xue.finviz-to-tv.schedule-wakes.plist "$D"
sudo chown root:wheel "$D"
sudo launchctl bootstrap system "$D"

# wake for US EOD
sudo pmset repeat wakeorpoweron TWRFS 09:59:00
```

## Configuration

All filters, thresholds, group mappings and the ETF list live in [`config.toml`](config.toml); API keys and the ntfy topic (`NTFY_TOPIC`) go in `.env` (gitignored; see `.env.example`). Architecture notes and invariants: [`CLAUDE.md`](CLAUDE.md).

## Dependencies

Python ≥ 3.12 — [finviz](https://github.com/mariostoev/finviz), [yfinance](https://github.com/ranaroussi/yfinance), [futu-api](https://pypi.org/project/futu-api/), [curl-cffi](https://pypi.org/project/curl-cffi/), [openpyxl](https://openpyxl.readthedocs.io/), [anthropic](https://pypi.org/project/anthropic/) (reports), [httpx](https://www.python-httpx.org/) (Tavily + TV sync), [markdown](https://pypi.org/project/Markdown/) (reports), [opencc](https://pypi.org/project/opencc-python-reimplemented/) (Traditional Chinese on the ETF page). Dev: pytest + pytest-asyncio.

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
