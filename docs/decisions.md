# Decisions and incidents log

The "why" behind the rules in `CLAUDE.md`. Each entry: what happened, what
rule it produced, where that rule lives. `CLAUDE.md` references entries by
date (`→ decisions YYYY-MM-DD`). Newest at the bottom; add an entry whenever
a rule is added or changed because of something that happened.

## Standing decisions (undated)

- **Same-name collapse in the ETF ranking.** GDXU / NUGT were the same
  instrument under two tickers; the 中文名 is the same-instrument key and
  only the strongest shows. NUGT is gone (see 2026-09-23) and no duplicate
  names remain, the rule stays. — `collapse_same_name`, ETF section.
- **Finviz 1000-row cap.** Pages past `r=1000` 403 without Elite and the
  library swallows it; `run_screener` re-queries `order="-ticker"` for the
  tail (≤ 2000 rows covered). — Scheduling section.
- **`_opend_reachable` TCP probe.** Without it the Futu SDK retries forever
  on `ECONNREFUSED`. — Futu section.
- **Futu snapshot quirks.** `get_market_snapshot` has no `change_rate`
  (derive from last / prev_close); `suspension` is the string `"N/A"`, not a
  bool (use `delisting`). — Futu section.
- **pmset keyword.** `wakepoweron` stopped parsing on macOS 26+; use
  `wakeorpoweron`. — Scheduling section.
- **US morning-gap log.** The plist used to write `launchd_morning_gap.log`
  via `StandardOutPath` and it grew unbounded; the plist now runs
  `run_morning_gap.sh`, which rotates daily like the other wrappers.
- **Rank-change marker glyphs.** `🟢↑N` / `🔴↓N`: a colored dot is the only
  way to tint an arrow in plain text. — ETF section.
- **ETF trend page pulls `1y` klines** although the ranking needs 64 bars:
  the page's history is recomputed from the run's klines because the dated
  `.txt` files hold no scores and age out in 5 days.
- **`ETF_rs_new` stem** for the leaders watchlist's daily additions: the
  requested `<date>_etf_rs.txt` differs from the legacy `_ETF_rs` ranking
  stem only by case, and macOS file systems are case-insensitive.
- **12M table timing.** `Fred6725/rs-log` publishes ~01:30–04:00Z while
  us-eod fetches ~02:00Z; that gap is why the freshness wait exists (see
  2026-10-27).

## Dated entries

### 2026-06-16 — GH Actions cron skipped the US 3M RS run
Today's 3M CSV was missing because the scheduled cron never fired (GH cron is
also routinely hours late). → Launchd dispatches both RS workflows itself via
`gh workflow run` 75 min before EOD (`us-rs-3m-trigger` Tue–Sat 08:45,
`hk-rs-trigger` Mon–Fri 18:45, `scripts/trigger_rs_workflow.sh`); GH cron kept
as backup; the workflow's commit step is idempotent so a double fire is
harmless. — Scheduling.

### 2026-08-27 — CRM earnings gap missed by every EOD group
CRM gapped +11.9% on earnings at ADR% 3.74; no EOD Longs group could emit it
under the 4.0 ADR% floor. → EOD ADR% bypass for US Longs `the_setup` +
`earnings_gap` only (`adr_bypass_gap_percent` 10% → `adr_bypass_min_percent`
3.0; gap = latest completed bar's Open vs prior Close, `_daily_gaps`). Every
other EOD ADR% call untouched. — Invariants / morning-gap bullet.

### 2026-09-11 — ACVA: a one-hit screener day lost its only candidate
yfinance 1.x returns a (ticker, field) MultiIndex even for ONE ticker; the
`single` branches indexed `data["Close"]` flat and logged "failed to process
..., dropping". → `_flatten_single_ticker_frame` at every download site. —
yfinance section.

### 2026-09-11 — NVT / WIX: 5% pre-market prints on a few hundred shares
Both passed the pre-market gap gate and opened +1.7% / −0.1%. → Pre-market
volume gate: Futu `pre_volume` ≥ `min_pre_volume_ratio` (0.05) × 20d avg
volume, US negative offsets only. — Invariants / morning-gap bullet.

### 2026-09-12 → 09-29 — flat frames broke every single-ticker k-line fetch
`fetch_hsi_kline_yf` indexed `data["^HSI"]` and KeyError'd on every run
09-12 → 09-25: HK rs-line audit scored 0/37 and the cloud HK RS shipped
without `rs_below_ma`. Found 09-29: `us_rs_3m.fetch_us_klines_yf` had the
same bug on the one-ticker SPY benchmark fetch (`_fetch_spy_kline`, also any
trailing batch of one) → no benchmark since 09-12, US audit 0/118 (no
`rs_us_<date>.txt`), cloud US 3M CSVs with absolute scores and no `rs_*_ma`
columns (percentile order unaffected — the benchmark is a constant offset).
`hk_eod.fetch_hk_klines_yf` had it latently. → All three accept both shapes;
**test fakes must mimic the runtime shape** (the MultiIndex-only fake is why
the single-ticker test stayed green). — yfinance section.

### 2026-09-17 — daily LLM report generation switched off
Post-market CANSLIM step commented out in `run_eod.sh`; pre-market catalyst
`[morning_gap_catalyst].enabled = false`. Code paths kept for manual use. —
`report/CLAUDE.md`.

### 2026-09-22 — Yahoo published the latest daily row with NaN Close
All tickers, for hours after the close. A plain `dropna` evaluated the SMA50
prune one day stale and CF (two closes under SMA50, still falling) was kept.
→ `fill_missing_last_close`: fill such a row from one batch of that day's 1h
bars, warn, fall back to the stale day only when intraday has nothing. The
rest of us-eod still `dropna`s and runs a day stale on such days. —
Invariants / SMA50 prune.

### 2026-09-23 — ETF list trimmed
NUGT and 12 global-market ETFs dropped; no duplicate 中文名 remain (same-name
collapse rule kept). — ETF section.

### 2026-09-28 — OpenD was down and nothing said so
HK EOD, all 9 US morning-gap scans and the next day's runs came back empty
with only WARNINGs; KOD's pre-market gap was never scanned. → OpenD-down ntfy
(`main._alert_if_opend_down`): one probe at the top of us-eod / hk-eod and of
each in-window morning-gap scan, high-priority push once per HKT day
(`state/opend_down_alerted_<date>.txt`). Alert only. — Futu section.

### 2026-09-29 — HKEX:625 emitted 21 days after listing at 4w −35%
An IPO below 64 rows has no RS, so nothing gated it. → Direction gate on both
IPO ladders: `perf_4w > ipo_min_perf_4w` (strict), 0.0 at first, **20.0 since
2026-10-02**; NaN `perf_4w` (exactly 20 rows) is dropped, not kept. — RS
gating.

### 2026-10-02 / 10-03 / 10-10 — thresholds and floors
RS tiers 95 from 10-02, back to 90 on 10-10 (both markets, 12M and 3M).
Floors 10-03: price ≥ $20 / HK$50 (from $10 / HK$20), 20-day avg volume ≥ 1M
in both markets (from 500K). 10-10: every US list back to ≥ 500K (Finviz
`sh_avgvol_o500`, `[settings]` / `[morning_gap]` `min_avg_volume`); HK stays
at 1M. Output before those dates was produced under the other values. —
Header.

### 2026-10 — lone survivors inside a MultiIndex batch
Morning-gap downloads `daily_data` once for the whole discovery list, so a
lone survivor of a later gate is still inside a MultiIndex batch; the
`len(tickers) == 1` heuristic KeyError'd and dropped PENG / DUOL / IONQ and
2162.HK. → Filters decide flat-vs-batch by the frame's shape
(`_is_flat_frame`). — yfinance section.

### 2026-10-14 — non-ETF rows removed from the ETF list
BTCUSD / ETHUSD removed together with QQQ IWM RSP USO GLD SLV EWJ EWY.
`[etf_rs.yf_symbols]` (display ticker → Yahoo symbol, 7-day klines cut to
SPY's trading days) stays as a mechanism with an empty table. — ETF section.

### 2026-10-15 — missed trigger slot ran later with no network
Launchd ran the missed 08:45 `us-rs-3m-trigger` at the next wake, offline, and
us-eod got a stale 3M table. → A pmset wake 1 min before every trigger slot
(08:44 Tue–Sat / 18:44 Mon–Fri, seeded weekly by
`schedule_morning_gap_wakes.py`) and the trigger script retries the dispatch
for ~5 min. — Scheduling.

### 2026-10-15 — ETF 1M companion file
`<date>_ETF_rs_1m.txt` on the 1M weekly ladder; the 3M stem became `ETF_rs_3m`
(legacy `ETF_rs` still read for rank markers, `_LEGACY_STEMS`); 3M + 1M on one
trend page. — ETF section.

### 2026-10-16 — hk-eod ran only when the lid was opened
→ 19:59 wake for hk-eod, and the same 1-min-lead wake for every other launchd
slot (one per US / HK morning-gap slot; `pmset sleep 1` re-sleeps an idle Mac
within a minute and caffeinate only holds during a scan).
`tests/test_schedule_wakes.py` fails when a slot has no wake. — Scheduling.

### 2026-10-17 — us-eod on battery, lid closed (12%)
`pmset -g` had `sleep 1`: the run idle-slept 3 min in and only advanced inside
5–15s DarkWake windows with no Wi-Fi / DNS — 55 min, yfinance empty, Futu
网络中断, the conditional RS group (SPY −1.1% / QQQ −2.5%) lost to
NameResolutionError; the 08:45 trigger ran at a 09:01 DarkWake and slept 2s
after dispatching. → Every scheduled job holds `caffeinate -i -s` (`-i` works
on battery, `-s` is AC-only; a lid-close still sleeps the Mac); EOD /
in-window morning-gap runs probe `pmset -g batt` and ntfy once per HKT day;
the conditional RS group retries network errors (`_retry_on_network_error`);
the trigger script polls `gh run view` for ~20 min and reports "unconfirmed"
instead of a false "failed (conclusion=unknown)". — Scheduling.

### 2026-10-17 — three more from the same throttled morning
- 10:53 a throttled batch left 78/91 master names without data and the daily
  RS top-10 was cut from 13 names → snapshot not written when k-line coverage
  < 50% (`MIN_SNAPSHOT_COVERAGE`); such names reported as `no data fetched`
  (KEPT). — RS gating.
- 43 Leaders names incl. ABBV / CRM were recorded in `ipo_drops` from one
  throttled batch → `_download_daily_batch`: empty-after-retry or
  still-throttled after one 30s cooldown = *degraded*, the group's drops are
  not recorded. — yfinance section.
- QRVO / FBRX were judged by the SMA50 prune on weeks-old closes (the union
  index let a plain `dropna` through) → `drop_stale_series`: a series whose
  last valid close is > 1 session behind the batch is excluded from both
  master checks with a WARNING; delistings (stale ≥ `delisted_after_sessions`
  AND a 6mo recheck shows no newer bar) are the one removal for missing data.
  — Invariants / SMA50 prune.

### 2026-10-20 — Finviz redesign emptied every US list, silently
The screener moved to `/screener/stocks` with rows as SSR JSON; finviz 2.0.0
parsed nothing → NoResults → empty lists. → `finviz_screener.Screener`
replaces `main.Screener` (same surface; 20 rows/page, `r=` paging to the 1000
cap). The new site silently ignores unknown filter codes (`ta_perf_52w150o`
returned the whole market) → `FinvizFilterError`; Leaders 52W is now the
preset `+100%` (`ta_perf` has no custom range). `FinvizLayoutError` when a
page has no rows block. Guard: `_alert_if_finviz_broken` ntfys once per day
when ≥ 5 screens all returned 0 rows or any code was rejected. — Scheduling.

### 2026-10-21 — SPCX dropped twice
90 completed bars → "insufficient daily bars for SMA200" at the morning-gap
trend gate → recent IPOs (< 200 bars, ≥ 50) gate on SMA50 alone, which the
gap bypass can NOT waive; < 50 bars dropped. Then +8% pre-market at ADR% 3.97
→ `[morning_gap].min_adr_percent = 3.0` (was inherited 4.0), which makes the
US morning-gap ADR% bypass a no-op today; EOD stays at 4.0. — Invariants /
morning-gap bullet.

### 2026-10-22 — ETF ranking ran on 10-20 data, all markers `=`
Same NaN-Close day as 2026-09-22, now in the ETF step. →
`us_rs_3m.fetch_us_klines_yf(fill_last_close=True)` for the ETF ranking
(default off; cloud RS jobs unchanged). — ETF section.

### 2026-10-23 — RNG / ELAN and the pre-market volume gate
RNG gapped +12% on earnings with 33k pre-market shares = 2.2% of its 1.49M
average and was dropped at all three pre-market scans. → Big-gap bypass
`pre_volume_bypass_gap_percent` = 10 / `pre_volume_bypass_ratio` = 0.02
(ELAN's 204 shares still fail at 2%). — Invariants / morning-gap bullet.

### 2026-10-23 — Pages page stayed on 10-22 while the local `.txt` was 10-23
The 08:45 trigger slot woke on battery without a network: 10/10 dispatch
attempts failed, and GH cron is unreliable. → `gh workflow run
etf_rs_page.yml` at the end of `run_eod.sh` (soft) is the reliable daily
tick: a finished us-eod proves the network is up. — ETF section.

### 2026-10-27 / 10-28 — stale 12M table and the watchdog
rs-log publishes ~01:30–04:00Z, us-eod fetches ~02:00Z: in 2026-10 the
previous session's table arrived on 14/19 days (CART 10-27 gated at 90 on
10-23 data; the 10-26 table said 94). → `rs_rating._wait_for_fresh_table`:
the CSV's `Price` column is matched against raw yfinance closes of 5 mega caps
(`table_data_session`); behind the latest completed session → re-fetch every
5 min for ≤ 60 min, then gate on the stale table with a WARNING and don't
cache it. On 10-28 the `run_eod.sh` watchdog at 1800s SIGTERMed the run
mid-poll (rs-log published 10:42 HKT) with nothing in the python log →
`EOD_TIMEOUT` 5400s, an `[ERROR] [watchdog]` log line, and the rule that
`_STALE_MAX_WAIT_SEC` and `EOD_TIMEOUT` change together. — RS gating.

### 2026-11-12 — the cloud 3M job must not wait for a fresh 12M table
`compute_us_rs_3m_cloud.py` calls `fetch_rs_table` only for the ticker
universe, but inherited the 60-min freshness poll: the 08:45 HKT dispatches
on 11-11 and 11-12 polled 55 min, then hit the job's `timeout-minutes: 60`
at k-line batch 30/60 (`conclusion=cancelled`), and us-eod fell back to the
previous day's 3M CSV. → `fetch_rs_table(wait_for_fresh=False)` in the cloud
script (default True: local us-eod unchanged). — RS gating.

### 2026-11-12 — whole-code review: hardening batch
Same day, a read-through of the whole pipeline for the same failure shape.
Fixed (each with a test unless noted):
- **Cloud SPY failure published an absolute `raw_score`** while `us_ipo`
  subtracts its own SPY score before ranking against that column → the
  cloud script now exits 1 (local walks back to a coherent table).
- **Network gate probed finviz.com for every mode**: a Finviz blip cost
  hk-eod its run and morning-gap its window → `_network_gate_hosts`.
- **HK k-line batches had no throttle cooldown** (US has slept 30s after a
  failed / throttled batch since 2026-05-21) → same rule in
  `fetch_hk_klines_yf`.
- **Morning-gap wrote the seen set before the ntfy push**, so a failed POST
  was never repeated → seen is written after a successful push; the
  catalyst spawn waits with it (no double analysis).
- **US Longs / Repeat files were written after Leaders, Shorts and RS** →
  moved right after the Longs loop (nothing later feeds back; no dedicated
  test, the existing us-eod tests cover the outputs).
- **Masters were rewritten in place** (`_persist_seen`,
  `_sort_seen_by_rs_3m`, `_write_seen_set`, the ETF leaders master) → temp
  file + `os.replace`.
- Small: `run_hk_eod.sh` watchdog now logs `[ERROR] [watchdog]` like the US
  one (no test); `min_price` code fallbacks 10 → 20 (morning-gap, IPO);
  a Saturday 3M walk-back is a WARNING (the Tue-Sat dispatch has published
  Saturday files since 2026-06-16, so it means the trigger failed);
  `run_hk_eod` no longer raises `KeyError: 'n_rows'` on an empty frame.
The three items first left open were done the same day:
- **ntfy topic in a public repo** (config.toml + two scripts): anyone could
  read the alerts or push fakes. → rotated; the topic now lives only in
  `.env` (`NTFY_TOPIC`), resolved by `notify._topic` (non-empty config >
  env > `.env`) and read from `.env` by `trigger_rs_workflow.sh` /
  `run_ntfy_subscriber.sh`. `config.toml` ships `ntfy_topic = ""` (a test
  pins it); `tests/conftest.py` keeps the suite off the real topic. The old
  name stays in git history and old docs — it is dead, not secret.
- **`BRK.B` in the ETF leaders master** was sent to Yahoo unconverted → no
  bars → passed every gate, never pruned. → `_fetch_daily_bars` requests
  `to_yf_symbol(t)` and keys the result by the display form. The cloud RS
  table has no class shares at all, so the 1M RS entry gate still does not
  judge them (missing → kept, as designed).
- **HK Longs market caps**: one failed Futu snapshot batch returned `None`,
  `or {}` made every cap NaN, and all Longs groups + the IPO list came back
  empty with no specific log line. → one retry per batch
  (`get_market_caps_futu`); on the cloud-metrics path a yfinance fallback
  for the names at the price / dollar-volume floors (`_yf_caps_fallback`,
  ≤ 400 names); otherwise an ERROR that says the lists will be empty.

### 2026-11-14 — US 12M RS computed here, not taken from Fred6725/rs-log
rs-log had become the least reliable input: it published later every month
(→ 2026-11-07), 7 of its last 45 publications were a session behind, on 09-18
about half the universe was on the new close and half on the old, and on
11-14 its table still held the 11-10 close. → the 3M cloud job now downloads
~18 months once and publishes `data/us_rs_12m/<date>.csv` too
(`us_rs_12m.py`); `rs_rating.py` reads that. Formula unchanged
(0.4/0.2/0.2/0.2 over 63/126/189/252 sessions, `(1+stock)/(1+SPY)×100`,
`qcut(100)`, drop < 120 bars and RS ≥ 590): on 290 sampled tickers cut to
upstream's 11-10 session the RS values are identical to 2 dp.
Upstream traps avoided: (1) `yf.download(end=date.today())` is exclusive →
a relative `period="18mo"`; (2) Yahoo sometimes lacks the latest bar → SPY
must end on `expected_session()` (small NYSE holiday calendar; 3 retries × 5
min), stale tickers are re-fetched once, > 10% still stale → nothing is
published, and the CSV carries a `Session` column that replaces the local
Price-matching check; (3) tail-position alignment → every stock is reindexed
onto SPY's dates (gaps carry the previous close; a name > 5 sessions behind
is not ranked). Universe: nasdaqtrader `nasdaqtraded.txt`, non-ETF, alpha-only
symbols, then a **security-name filter** instead of upstream's "sector and
industry both missing" rule (user decision): that rule needs a Yahoo `.info`
call per ticker and, measured on the 11-14 list, was not what it claimed — it
kept ~360 SPAC units / preferreds and dropped real stocks (FISV, LION). The
name filter leaves ~5900 of 6929; percentiles therefore differ slightly from
upstream's. The 3M table moved to the same universe and is still scored on
the last 6 months. Not done: BRK.B-style class shares stay out (upstream's
alpha-only rule; kept-as-missing by the gate). — RS gating.

### 2026-11-14 — us-eod back to 10:00 HKT
The 12:00 slot (→ 2026-11-07) existed only to wait for rs-log. Both US RS
tables now come from our own job, dispatched at 08:45 and done in ~10 min
(first full run: 9 min, 3/5906 tickers without the session bar), so the
slot went back to 10:00 (user decision) and the pmset repeat wake to 09:59
Tue-Sat. The 60-min freshness wait and `EOD_TIMEOUT` are unchanged: they now
cover a late or failed cloud job. Same change: `etf_rs_page.yml` listens for
the RS workflow **by name** and the rename in the 12M commit had cut that
trigger — fixed, with a comment on both sides. — Scheduling section.

### 2026-11-17 — Yahoo's NaN Close blinded both RS freshness guards
Yahoo served the 11-16 daily row with NaN Close for hours (same shape as
2026-09-22). 09:02 the cloud job saw SPY "behind", retried 15 min, failed
and published nothing; the trigger alerted and exited. 10:00 us-eod logged
`Table is current (session 2026-11-13)` and gated Longs (12M) and Leaders /
RS / Shorts (3M) on Friday's tables without a warning: the freshness check
took "latest completed session" from the same Yahoo closes. → (1) the
reference is the NYSE calendar (`us_rs_12m.expected_session`), so the table
is fresh iff its `Session` is what the cloud job would publish now; the
yfinance reference fetch is gone. (2) `trigger_rs_workflow.sh` re-dispatches
a failed run (15 min apart, sized to end inside the wait). (3) Same day,
user decision: the wait went from 60 to **120 min** (`EOD_TIMEOUT` 5400 →
9000s, US re-runs 3 → 5; HK stays at 3 — hk-eod does not wait). Yahoo had
its closes back at ~10:33 HKT; replayed against the 60-min wait the fresh
table would have landed ~10:48 with the deadline at 11:00 — too thin. The
schedule itself stays at 10:00: a normal day is not delayed, a bad day
waits. Consequence, accepted: when Yahoo stays broken past the window,
us-eod now waits the full 120 min and then gates on the stale table with a
WARNING — two hours later, but visible and not cached. Not done: filling the missing
Close from intraday bars in the cloud job (~5900 tickers), which is what
would actually produce a table on such a day. Also seen: the GH-side cron
(01:00 UTC) has been firing at ~07:45 UTC, so it re-publishes after us-eod
and is no backstop for it. — RS gating / scheduling rules.

### 2026-11-19 — "running on battery" push fired on healthy runs
The 10-17 push fired on every battery run, but `pmset -g log` for 11-12 …
11-19 shows battery alone is harmless: battery + lid closed → 22/22
scheduled wakes were 5–19s DarkWakes (hk-eod was launched inside the 20:05
one, its `caffeinate` assertion was created and ignored, and it resumed at
20:23 when the lid opened); battery + lid open → a full wake and the scan
runs (2 of 3; the third was a 0s DarkWake). So the 11-12 push
(hk-morning-gap, 80%, lid open) asked for a charger that run did not need,
and in the closed-lid case the push can only go out once the lid is open
again. → `main._alert_if_on_battery` pushes on two things only (user
decision): battery < 20% (`_LOW_BATTERY_PERCENT`, once per HKT day, high),
or the run was frozen ≥ 3 min by system sleep (`_STALL_ALERT_SEC`; per run,
default priority, "Scan delayed N min"). The freeze is measured as the
growth of `CLOCK_MONOTONIC_RAW − CLOCK_UPTIME_RAW` since process start
(`power.asleep_seconds`), not against the launchd slot: no slot table, and a
manual rerun on battery is not "late". Known gaps, accepted: a job that
launchd only starts at lid-open (no DarkWake in between, ≤ ~17 min late) is
not reported; a freeze after the check (lid closed mid-run) is not reported
either. Not done: `sudo pmset -b disablesleep 1`, the only way to run with
the lid closed on battery (the Mac then never sleeps in a bag). —
Scheduling rules.

### 2026-10-31 — per-ETF strongest-holdings line
`etf_holdings_rs.py`: stockanalysis free tier gives the top 25 holdings
("Showing 25 of 78 holdings"), accepted as the source with yfinance top-10 as
fallback; the page's `/stocks/` link is the US marker because cash / futures
pseudo-symbols (`KRW`, `IXPZ6`) pass a regex while `HKD` / `USD` are real
tickers. AGPXX (a money-market fund in BWET's collateral) ranked first in
BWET's line → 5-letter symbols ending in X excluded. BWET itself was removed
from the list the same day (futures ETF, no stock constituents). Spec:
`docs/superpowers/specs/2026-10-31-etf-holdings-1m-rs-design.md`. — ETF
section.

### 2026-11-01 — leaders watchlist, its prune, and the page line
The trend page's side list shows the `1M强:` line, so the cloud Pages build
runs the full chain (stockanalysis reachable from GH IPs, ~3 min, timeout 25
min). `etf_rs_leaders.py`: cumulative TradingView master of the 1M top-10
ETFs' strongest constituents, pruned on an SMA50 **first-break-low** rule
(latest close below the low of the first session under the line after ≥ 2
sessions below) — deliberately not `sma50_prune`'s prior-close rule. Same
day: **price ≥ $20 and 20-day average dollar volume ≥ $100M** as entry and
retention floors for the master (user request; a sub-$20 or thin name is not
tradable on this list even when it tops an ETF's 1M line). One bar download
per run serves the entry gate and the prune. — ETF section.

### 2026-11-03 — leaders master: ADR% ≥ 2.5 floor
Third entry and retention floor next to price and dollar volume (user
request): 20-session mean of (High − Low) / Close ≥ 2.5%. Fewer than 20 usable
bars is not judged and the name is kept — this module's pass-through
convention, not the strict drop of `main._filter_adr_percent`. Existing names
are cut too (user decision). 2.5 rather than a first try of 3.0: on the day's
master 3.0 removed 50 of 61 names. — ETF section.

### 2026-11-04 — leaders master: SMA50 / SMA200 / 1M RS entry gates
New names must close strictly above SMA50 and SMA200 and rank ≥ 90 on a 1M RS
percentile (user request; on the day, 3 of the 5 new names sat under SMA200).
**Entry only, with one manual clean of the existing master** (user decision):
as a daily retention rule the SMA50 check would remove a name on its first
close under the line and void the first-break rule, and a 1M percentile would
turn the cumulative list into a daily snapshot. The percentile is **market-wide**
(`rs_percentile_1m`, a new column in `data/us_rs_3m/`, scored in the cloud on the
same klines), matching what RS ≥ 90 means everywhere else; a percentile within
the candidates or within one ETF would only restate "top few of the pool". The
bar batch went from 6mo to 1y for SMA200. — ETF section.

### 2026-11-05 — leaders master: ADR% floor raised to 3.5
`min_adr_percent` 2.5 → 3.5 (user request). Still entry and retention, still
inclusive. 3.5 rather than a first try of 4.0: on the day's master of 17, 4.0
would keep only GKOS and CVNA; 3.5 also keeps CMG and DLTR and removes the other
13. — ETF section.

### 2026-11-05 — leaders master deduped against the EOD master
`ETF_rs_leaders.txt` and `<date>_ETF_rs_new.txt` no longer repeat names in
`eod_seen_US.txt` (user request; GKOS was on both that day). The EOD master wins
in both directions: not added, and removed from the leaders master if it shows
up later. Removals stay out of `_ETF_rs_pruned.txt`, which records names that got
weak, and a duplicate has not. — ETF section.

### 2026-11-07 — us-eod moved from 10:00 to 12:00 HKT
Fred6725/rs-log has published the 12M table later and later: ~08:00 HKT in
August, ~09:30 in September, 10:00–11:20 in October, and 11:17 / 12:08 / 11:47 /
11:45 on 11-03 … 11-06. us-eod at 10:00 gives up its 60-min freshness wait at
~11:00, so the November runs most likely gated on the previous session's 12M table
(confirmed for 11-07; older logs are rotated away). The slot moved to 12:00 (user decision); the
60-min wait and `EOD_TIMEOUT` are unchanged, so the run still finishes by ~13:00
on a late-table day. The pmset repeat wake moved to 11:59 Tue-Sat. The
us-rs-3m trigger stays at 08:45: the 3M table is scored on yfinance closes, so
an early run is correct and is published well before 12:00. — Scheduling section.

### 2026-11-24 — ETF 1M ladder retired, 3M is the only window
User decision: the 1M strength ranking is no longer wanted, and the per-ETF
constituent line must rank on 3M too. Everything on the 1M weekly ladder went
in one change: `<date>_ETF_rs_1m.txt` is no longer written; the holdings line
is `3M强:` on the 3M ladder (`WEIGHTS_3M`, 64 bars — the constituent batch
moved from `3mo` to `6mo`, since `3mo` is ~63 bars); the leaders watchlist
reads the top `top_etfs` rows of the 3M file and its entry gate is the
market-wide **3M** percentile (`entry_min_rs_percentile_3m` 90, the cloud
table's `rs_percentile`; was `entry_min_rs_percentile_1m` / `rs_percentile_1m`);
the cloud job stopped publishing `rs_percentile_1m`; `WEIGHTS_1M_BARS` is
gone (the bar-ladder API stays). On the trend page (second request, same
day) the 1M window became a **12M** window: `etf_rs_chart.WEIGHTS_12M_BARS`
= `0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252` (the quarter weights of
`us_rs_12m`), scored like the 3M ladder and needing 253 bars — stricter than
the cloud 12M table, which measures a short history from its first bar; the
rank-diff view is now 12M rank − 3M rank (3M ahead = gaining), and the ETF
kline fetch went from `1y` to `2y` so ~250 days carry both windows. Supersedes 2026-10-15 "ETF 1M companion file" and the
1M parts of 2026-10-31 / 2026-11-04. Consequences: a constituent listed for
less than 64 sessions cannot appear in a `3M强:` line or enter the leaders
master through it; the leaders master itself was not reset (names added under
the 1M rule stay until the floors / first-break prune remove them). — ETF
section.

### 2026-11-26 — EarningsGap missed every after-close reporter; TheSetup 3× → 2×
Started from "why was GEN never scanned" (reported 10-28 after the close,
gapped +10.5% on 10-29). `earnings_gap` screened on `earningsdate_today`,
which only matches a company reporting *today*; one that reported yesterday
after the close — whose gap is today as well — is `earningsdate_yesterdayafter`
on Finviz. Probed at 22:38 ET on 11-25: `today` = 8 names (DE, LI, …),
`yesterdayafter` = 12 (DELL, HPQ, WDAY, ADSK, NTNX, …), no overlap; an
`earningsdate_a|b` OR inside one filter is silently ignored (the screen came
back unfiltered, 3355 rows). So the group had only ever seen pre-open
reporters. Fix: a `[[longs]]` group may carry `filters_any` — one screen per
code (`filters` + that code), results unioned (`main._longs_group_screen`); a
failed alternative costs only its own tickers. `earnings_gap` now runs
`earningsdate_today` + `earningsdate_yesterdayafter`; `today` was kept rather
than narrowed to `todaybefore` so a row without a before/after marker is not
lost. Same day's check with the full filter set: old screen 0, new one HPQ.
Not verified: what `yesterdayafter` means on a Monday session (a Friday
after-close reporter may be missed), and Finviz's day rollover — the screens
must run before midnight ET, which the 10:00 HKT slot plus the 120-min
freshness wait only just holds in summer (22:00 EDT + 2h).
Same request (user decision): `the_setup` `min_relative_volume` 3 → 2.
Neither change would have caught GEN itself: its gap-day volume was 1.40× the
20-day average (1.36× the 3-month one, below `sh_relvol_o1.5`) and its 12M
RS was under 90. — `config.toml` `[[longs]]`, Finviz rule file.

### 2026-11-26 — 3M RS weights 0.5 / 0.3 / 0.2 → 0.4 / 0.3 / 0.3
User decision: `RS_3M = 0.4·R21 + 0.3·R42 + 0.3·R63` (was
`0.5·R21 + 0.3·R42 + 0.2·R63`) — less weight on the last month, more on the
full quarter. Lookbacks, the 64-row minimum, benchmarks and every threshold
(3M ≥ 90) are unchanged; only the two constants moved
(`us_rs_3m.WEIGHTS_3M`, `hk_rs.WEIGHTS_3M`, a test keeps them equal).
Everything on the 3M ladder follows: the US and HK cloud tables, the US IPO
ladder's local score, the ETF ranking file, the `3M强:` holdings line, the
leaders entry gate and the trend page's 3M window (history is recomputed
from klines, so the whole 3M line moves at once). The cloud jobs run the
repo's code, so the published tables switch on the first run after the push;
`data/us_rs_3m/` / `data/hk_rs/` files up to 2026-11-26 are on the old
weights and were not regenerated. Until that first new table, a US IPO's
locally computed score (new weights) is ranked against an old-weight
`raw_score` distribution — a one-run mismatch, accepted. The first ETF
`.txt` after the change shows rank-change markers that mix the formula
change with real movement. — RS gating, ETF section.

### 2026-11-28 — hk-eod killed by the watchdog, nobody told
2026-11-26 20:00 hk-eod never finished: OpenD had crashed that afternoon
and was left half-dead (port open, so `_opend_reachable` and the OpenD-down
alert both passed; the Futu SDK logged 47 `init connect fail: Abnormal event
timeout` from 20:01 to 20:22). The wrapper's watchdog killed the run at
2700s. No HK file for the day, no push, and the only trace — the
`[ERROR] [watchdog]` line — was truncated by the next day's run; the cause
was pieced together two days later from `pmset -g log` and the SDK's own
log (`~/.com.futunn.FutuOpenD/Log/py_<date>.log`). Where the run sat between
20:22 and the kill is unknown. → A watchdog kill pushes a high-priority
ntfy. The kill logic moved out of the two wrappers into
`scripts/lib/eod_watchdog.sh` (`run_with_watchdog`, behaviour unchanged);
the push is sent by the wrapper after the job is reaped and is soft (no
topic / failed POST only logs). **Not fixed:** the hang itself —
`OpenQuoteContext` has no handshake timeout, so a half-dead OpenD still
costs the whole run; only the silence is gone. — RS gating (watchdog),
Scheduling.

### 2026-12-01 — ETF trend page: 6M RS window
User decision: a 6-month window on the trend page, between 3M and 12M —
`RS_6M = 0.4·R42 + 0.3·R84 + 0.3·R126` (the 3M weights 0.4 / 0.3 / 0.3 on
two-month steps; `etf_rs_chart.WEIGHTS_6M` / `WEIGHTS_6M_BARS`, 127 bars
minimum), scored like the other two: weighted return minus SPY's, percentile
within the ETF set. **Page-only**, as asked: the ranking `.txt`, the `3M强:`
line, the leaders watchlist and the stock-universe cloud tables are
untouched — no 6M file, gate or column exists. No extra download (the `2y`
klines already cover it); the page still starts on the first 12M-scorable
day, so all three windows span the same ~250 days. Second request, same
day: 6M also joins the two controls first left alone. The rank-diff view
compares a **pair picked on the page** — 3M vs 6M, 3M vs 12M (default, the
old behaviour) or 6M vs 12M — as long-window rank − short-window rank; 走强
needs the short window ahead **and** a positive excess on the short window,
else 止跌 (the pair selector, three pairs rather than one fixed new one, is
my reading of "add 6M to the diff view"). The span control gets 近 6 月
(126) back, one span per RS window; this lifts the 2026-11-24 "no 6M span"
for 6M only — 1M and "all" stay retired. The side list's per-row rank line
was shortened to `名次 3M n · 6M n · 12M n · <diff of the picked pair>` to
keep three windows on one line. The 6M weights are their own constant: a
later change to `WEIGHTS_3M` does not move them. — ETF section.

### 2026-12-01 — ETF trend page: 持续走强 (persistence) list
The user watches 3M and 6M strength and wants the ETFs that have been strong
*for a while*, and named cybersecurity as a theme the page was missing. CIBR
on the live page that day: 6M rank 1-3 and 3M rank 3-5 from September to
early November, a sharp drop mid-November (3M rank 31), then +6.5% in 10
sessions (best of the 55, SPY −2.8%) — but still only 3M 16 / 6M 12 "today",
so outside RS ≥ 90, outside the 3M top 10, and its constituents outside the
leaders watchlist. Every view on the page ranked on today's snapshot. Three
summaries were tried on that data: today's 3M + 6M rank sum put CIBR 13th
(led by the defensives that had just rotated in); days of the last 63 with
both ranks in the top 10 put it 6th; the same over 126 days put it 2nd. →
The side list gets a third sort, 持续走强 = days of the last 126 sessions with
the 3M and 6M rank both ≤ 10 (user picked 126). Because a day count lags —
software (IGV) was 5th while sitting at 3M 27 / 6M 24 — each row carries
today's two ranks, the 3M rank's 10-session change and a state: 领先中 (still
inside the band on both), else 回升中 / 回落中 when that change is at least 3
places, else 走平 (the 3-place floor is mine: a ±1 move at rank 40 is noise).
Computed in the page from the embedded ranks; constants are in the template,
not in config. **List-only:** the chart's thick lines, the `.txt` and the
leaders watchlist (still today's 3M top 10) are unchanged — feeding
persistent ETFs' constituents into the watchlist was raised and left for a
separate decision. — ETF section.

### 2026-12-01 — ETF page: line chart removed, two tables left
Same day, after seeing the persistence list live (user decisions, in three
messages): the 持续走强 list becomes a compact six-column table — 排名 | ETF |
天数 | 今天 3M / 6M | 近 10 日 3M | 状态 — without the holdings and `3M强:`
lines; the 按名次差 sort goes; then "the line chart on the left can be
deleted — what matters is the 持续走强 table and the 按名次 table". → The page
is two tables side by side: 持续走强 (left) and 当日排名 (right, window picked
by the one control left: 3M / 6M / 12M; each row keeps the holdings and the
`3M强:` line and now shows the rank on all three windows). Removed with the
chart, because they only served it: the span control (so the 6M span added
that morning is gone again), the Y-axis modes, the 名次差 view with its pair
control and per-row ▲▼ (my call — the user named only the sort and the
chart), pinning, the hover tooltip and the outlier clip. Unchanged: the
payload (full history per window — both tables are computed in the page
from it), the scoring, the file name `etf_rs_trend.html`, the module name
`etf_rs_chart` and the config key `chart_top_n` (now only the bold rows and
the split after rank 20). The chart version is the page as of commit
322d772. Follow-ups the same day (user): the two tables are 6:4 (persistence
wider), and clicking a 持续走强 row highlights that ETF in both tables and
jumps the 当日排名 table to it, whichever window that table shows — the
selection is the ETF, so it follows a window switch. — ETF section.

### 2026-12-02 — ETF list: CIBR → BUG
User decision: the cybersecurity row is BUG (Global X Cybersecurity), not
CIBR (First Trust Nasdaq Cybersecurity) — one cybersecurity ETF, not both,
so the list stays at 55. Same 中文名 "网络安全", same slot in
`[etf_rs.tickers]`; `[etf_rs.holdings]` carries BUG's top 10 (yfinance
`top_holdings`, 2026-12-02). BUG is the pure-play basket (OKTA, CRWD, PANW,
QLYS, NTSK, TENB …) — CIBR's CSCO / AVGO weight is gone, so its ranks will
not match the CIBR figures quoted under 2026-12-01. The page's history is
recomputed from klines, so BUG has a full 3M / 6M / 12M history from the
first build; only the `.txt` shows `新` once (no BUG row in the previous
snapshot). The leaders master is not touched: names that came in through
CIBR stay until the floors or the first-break prune remove them. — ETF
section.

### 2026-12-02 — ETF RS page: language switch, English by default
User request: a language button at the top right of the Pages site, English
by default, switchable to 简体 / 繁體 / English. → A three-way switch
(`EN | 简体 | 繁體`), remembered in `localStorage`; the whole page follows
it, data text included. My calls: (1) UI strings stay in the template —
the Simplified text is the message key, `MSG` carries English and
Traditional. (2) English ETF names are a hand-written `[etf_rs.names_en]`
table; English holdings are **derived** from the one Chinese
`[etf_rs.holdings]` table through a fragment glossary `[etf_rs.terms_en]`,
not a second hand-kept table — the holdings are refreshed by hand every
month or two and a parallel English copy would go stale on the default
view. (3) Traditional is converted, not maintained: OpenCC `s2hk` (new
dependency `opencc-python-reimplemented`, pure Python; phrase-aware — 斗山
stays 斗山 where a character table gives 鬥山; Hong Kong forms, since the
reader is in Hong Kong), soft when the library is missing. UI strings in
Traditional are hand-written (美股收市, 隻). A missing translation shows the
Simplified text rather than nothing. The `.txt` outputs are untouched.
Also the same day: the subtitle date now reads "数据截至 <date> 美股收盘" —
it is the US session, one calendar day behind HKT in the morning, and read
as a stale page. And (user): 领先中 rows of the 持续走强 table are set off
"a little" — a light green wash on the row plus the state as a pill, no
bolder than that; the other states keep plain coloured text. — ETF section.

### 2026-12-03 — ETF RS page: 持续走强 counts over 63 sessions, not 126
User decision, after two days with the live page: the persistence table
should count over three months of trading days, not six — `PERSIST_DAYS`
126 → 63. Nothing else moves: a day still counts only when the 3M **and**
the 6M rank are both ≤ 10, ties still break on today's 3M + 6M rank, and
the 近 10 日 change and the states are unchanged. This reverses the window
picked on 2026-12-01; the trade-off recorded there still holds and now
points the other way — a shorter window follows a rotation sooner and
forgets an older run sooner (on the 2026-12-01 data CIBR was 6th over 63
days against 2nd over 126). The maximum in the 天数 column is now 63. —
ETF section.

### 2026-12-03 — ETF RS page: plain-words redesign
User request: make the Pages site better looking, simple and easy to read,
with short, clear text. Nothing about the data, the two tables, their
columns, the 6:4 split, the click-to-find or the language switch changed.
What did: (1) **copy** — the subtitle was one run of nine `·`-joined facts
including three formulas, and each card title a parenthesised paragraph.
Now: title `ETF Relative Strength`, a two-sentence intro, card heads of a
title plus one sentence, and a closed "How to read this page" `<details>`
holding the RS / excess definitions, the formulas, the four states (each
with its rule — they were explained nowhere before) and the build date.
The header `近 10 日 3M` became `近 10 日升降 / 3M 名次`, English `Chg` became
`1-day move`, and the English `3M强` label reads `Strongest holdings (3M)`
(Chinese keeps the `.txt`'s own `3M强`). Chinese strings moved to
full-width punctuation. (2) **look** — cool grey-green paper, white cards,
one green (leading / up) and one red; Avenir Next for text and a DIN face
for the rank, 天数 and RS figures, both system fonts so the page stays one
self-contained file. (3) the 天数 cell draws its count as a thin bar out of
the 63 sessions (my addition: it shows the shape of the persistence column
at a glance; in-cell, not a chart — the 2026-12-01 "no chart" stands).
(4) **phones** — at 390px the fixed grid columns left the ETF cell ~5px
wide, so every ticker read "B." / "A."; the name now sits under the ticker
and the three-window ranks take their own line. Kept on purpose: the red
rule above the `3M强` line and its larger size (2026-10-31), the "a little"
green wash + pill for 领先中 (2026-12-02), English by default. — ETF
section.

### 2026-12-03 — ETF list audited for purity: 10 swapped, 1 removed (55 → 54)
User request, following the CIBR → BUG swap of 2026-12-02: every row should
be a pure play on the theme its name states. All 55 were checked against
their top-25 holdings and weights (stockanalysis holdings pages, 2026-12-03;
the shares below are estimates from those 25 rows, not full-portfolio
figures). **Swapped**, same slot and 中文名 unless noted:
XHB → **ITB** (homebuilders ~30% → ~65%; XHB's top names were SharkNinja,
Allegion, Lowe's, Home Depot); URA → **URNM** (URA carried ~13% Korean
construction / heavy industry plus Itochu, BHP, Sibanye; URNM is uranium
miners plus ~23% physical uranium trusts); IEO → **FCG** (IEO was ~31%
refiners; FCG is ~90% upstream E&P, no refiners, ~8% midstream MLPs — it is
sold as a natural-gas fund, the row keeps 油气勘探开采); QTUM → **WQTM**
(pure-play quantum names ~5% → ~23%; still not pure, the purest US-listed
one); REMX → **REXC** (REMX was ~32% lithium plus molybdenum / tungsten /
titanium; REXC is rare earths only, **ex-China**, so the name became
稀土 (中国以外)); KOID → **HUMN** (equal-weight component suppliers → robot
makers and actuator names); AIQ → **BAI** (AIQ is 92 large-cap tech names
incl. AAPL, NFLX, Tencent; BAI is AI-first but active and overlaps SMH —
no pure AI ETF exists); COPX → **COPP** (COPX was ~30% diversified miners —
BHP, Anglo American, Glencore, Boliden, Zijin; COPP is copper miners plus
~6% physical copper, but ~24% FCX); LIT → **LITP** (RIO alone was ~20% of
LIT, with TSLA and NAURA behind it; LITP is lithium miners only, so the
name became 锂矿 — the battery-chain row is gone); POWR → **POW** (POWR
was ~40% utilities + ~11% gas producers, a blend of XLU and GRID; POW is
mostly electrical equipment, ~17% utilities, global; name
电气化与电力设备). **Removed:** UFO (~37% not space: SIRI, GRMN, TRMB,
CMCSA and the defence primes; NASA already covers space and is purer).
**Accepted costs:** REXC listed 2026-04-15, so it has no 12M rank until
~2027-04 (3M / 6M fine); several of the new rows are small and thinly
traded — LITP ($21M AUM, ~$0.2M a day, a closure risk), POW ($57M, ~$0.8M
a day), REXC ($67M), HUMN ($84M), COPP ($189M), WQTM ($264M). I first
advised keeping LIT and COPX and dropping POWR for that reason; the user
chose purity over size for all three. A fund that closes shows up as a
row with no data — replace it then. **Looked at and left alone:** DTCR,
ICLN, MOO, PAVE, NLR and GRID are not pure either, but every alternative
checked was worse
(SRVR / IDGT also hold towers, NUKZ holds LMT and regulated utilities,
ACES / PBW / QCLN hold TSLA and chip names, VEGI is 31% DE). The static
holdings lines, `names_en` and `terms_en` were updated in the same change
(glossary entries that no line uses any more were dropped). The first run
marks the ten new tickers `新` and shifts everyone else's rank marker
once. — ETF section.

### 2026-12-04 — ETF list: six industry rows and SMRZ added (54 → 61), NASA → ORBX
User request: look for what the list lacks, and re-check purity. A second
pass over all 54 with weighted top-25 holdings (stockanalysis, 2026-12-04)
found no row to swap: BUG is the purest of the four cybersecurity funds
(HACK ~20% AVGO / CSCO / NOC / GD, IHAK ~11% government IT contractors,
WCBR holds NTAP / DDOG / ESTC / FSLY); JETS is ~15% aircraft makers, booking
sites and airports in its top 20 but is the only airline fund; RACK (VanEck
Data Center Supply Chain) is chips, utilities and uranium, worse than DTCR.
**Swapped, same slot and 中文名:** NASA → **ORBX** (Global X Space Tech).
NASA's top 20 carried ~8% chip and optics suppliers (5N Plus, WIN Semi,
LITE, AIXTRON) besides ~24% SpaceX; ORBX is launch, satellites and
satellite operators only. I advised keeping NASA for size ($858M against
ORBX's $34M, listed 2026-04-14); the user chose purity, as on 2026-12-03.
Neither has a 12M rank before ~2027-04. The gap was
elsewhere: the list leaned on tech / AI / resources themes and had no row
for several plain industries that were leading. **Added** (user approved the
six proposed): **XPH** 制药 (equal weight, 61 names; IHE is 47% LLY + JNJ and
overlaps XLV, PPH holds the distributors MCK / COR), **KIE** 保险 (equal
weight), **WCLD** 云软件 (SaaS) (equal weight; about a quarter is security
names that BUG also holds — IGV is the megacap-led software row), **MLPX**
油气中游管道 (FCG is upstream, OIH services; AMLP is MLPs only, TPYP adds gas
utilities), **IHF** 医疗服务与医保 (UNH 21%, CVS 12%, ELV 9%), **BOAT** 航运
(tankers + containers, $107M AUM — the small one of the six). Ranks had they
been in the list that day, 3M / 6M / 12M: XPH 5 / 6 / 6, KIE 11 / 7 / 8,
WCLD 12 / 3 / 4, MLPX 17 / 13 / 8, IHF 20 / 12 / 8, BOAT 24 / 6 / 4 — so
some of them reach the top 10 and their constituents then feed the leaders
master. **Looked at and not added:** water (CGW is the only pure one; PHO /
FIW / PIO hold IDXX, Waters, Agilent), CRAK, XSD, ESPO, IAI, SILJ, HYDR,
ETHA (pure, but weak or overlapping — second tier), AIPO / VOLT / ZAP
(chips + utilities blends), SIL (25% WPM), PEJ, IBUY, SOCL, BATT, DRIV,
SETM, SLX. **Too small yet, same themes worth a later look:** SMRZ (small
modular reactors, $2M), ZDAY (AI cyber defense, $6M), WATS (battery
storage, $0.5M), PEPT (peptides, $3M). BUG's static holdings line was
refreshed the same day (the 2026-12-02 yfinance top 10 lacked NET, AKAM, S,
SAIL). The first run marks the six and ORBX `新`. **Fund size is not a
criterion** (user, same day): the ETFs are a sector-strength gauge, the
user trades the constituents, never the fund — so do not hold a purer fund
back for its AUM or volume. On that basis **SMRZ** 小型模块化核反应堆 (SMR)
(Global X, $2M, listed 2026-10-14) was added after all: OKLO, X-Energy,
NuScale, NANO Nuclear, Terrestrial Energy, partly through swaps — a theme
NLR and URNM do not isolate. It has 35 bars, so `rank_etfs` leaves it out
until the 64th (~2027-01-15); the row appears by itself then. COAL and HYDR
(pure, weak) were offered and not taken; WATS, ZDAY, PHOX and PEPT stay out
on purity or duplication, not size. — ETF section.

### 2026-12-04 — ETF RS page: 领先中 rows marked harder
User, twice the same day: the 领先中 marker should be more obvious, then
"deepen the background or use a striking colour". The 2026-12-02 look (a 6%
green wash, a pale pill) read almost like the grey-green `.split` bands.
Now: a solid light green fill (`--lead` #e6f6ec, dark #183428), the state as
a solid green pill with `--on-up` text, and the days bar's track tinted
(`--lead-track`) so it still shows on the fill. Settled in three rounds the
same day: #c6ebd4 was "too deep", #dcf3e4 still a little, and the 4px green
bar down the left edge that the first round added was not wanted — do not
bring it back. Still the persistence table only; `.row.sel` comes later in
the sheet, so a picked row keeps its yellow and its ink bar. Checked in
a browser at desktop, dark and phone widths. — ETF section.

### 2026-12-04 — ETF list: four names corrected, weighting tag on the page
User request: check every ETF's Chinese name, and mark each ETF as equal
weight or cap-weighted. **Names** — all 61 were read against the fund's
own name and index; four changed: MOO 农业 → **农业综合企业** (VanEck
Agribusiness: seed, fertiliser, machinery, animal health — not farming),
ORBX 太空经济 → **太空科技** (the name was NASA's; the fund is Global X
Space Tech), GRID 电网升级与电气化 → **智能电网基础设施** (the fund's own
name, and no longer a near-twin of POW's 电气化与电力设备), XME 金属采矿 →
**金属与采矿** (S&P Metals & Mining: ~30% is steel makers, which are metals,
not mining). `names_en` follows for ORBX and GRID. Left as they are on
purpose: FCG 油气勘探开采 (the fund is sold as a natural-gas fund, the row
is named for what it holds, → 2026-12-03), WCLD 云软件 (SaaS) (fund name:
Cloud Computing; it holds SaaS only), IBB 生物科技 (市值加权) (the suffix
now repeats the tag, but two rows may not share a name). **Weighting** —
a new `[etf_rs.weighting]` table and a small tag after the ticker in both
tables. Five words, not two, because 15 of the 61 are neither: 等权 7 (XBI,
KRE, XME, XRT, XPH, KIE, WCLD), 市值加权 39 (plain, capped or
purity-tiered "modified" cap weight — the largest names drive all of
them), 规则加权 4 (JETS fixed tiers, FFTY by IBD rank, WQTM by purity
score, FCG), 主动管理 10 (DRAM, DXYZ, BAI, ARKK, ARKG, POW, FOTO, NCLD,
HUMN, SMRZ), 单一资产 1 (IBIT). Sources: each fund's description
(stockanalysis, issuer pages) checked against that day's top-25 weights.
**FCG is the uncertain one**: FactSet's 2017 methodology says modified
market-cap weighted, ETFdb and TradingView list it as equal, First Trust's
page could not be reached, and the weights run 5.1% (COP) to 1.8% (#25) —
far flatter than size — so it sits under 规则加权 until someone reads the
current rulebook. — ETF section.

### 2026-12-04 — ETF RS page: weighting tag switched off
User, an hour after it went live: "do not show 等权 / 市值加权 … for now".
`[etf_rs].show_weighting = false` (the code-side default is off too): the
run passes no weighting, so `w` is empty, `weightTag` draws nothing and the
guide's 加权方式 entry is skipped. Nothing was removed — the
`[etf_rs.weighting]` table, its live-config test, the tag CSS / JS and the
translations stay, so turning it back on is one config line. The four
corrected names stay. — ETF section.

### 2026-12-07 — ETF RS page: 有潜力 state for a fast climber into the 3M top 10
User request, with SHLD as the example (3M rank 9, 6M rank 22, 3M rank up 20
places in 10 sessions): such a name should carry a state "like 有潜力" and be
highlighted the way 领先中 is. It had no state at all — it had never had a day
inside both bands, and `persistState` returned early for those. Rule: not
领先中, today's 3M rank ≤ `PERSIST_TOP` (10) and the `TURN_DAYS` (10) change ≥
`POT_MIN` (15) places up; checked right after 领先中 and before the
never-in-band return, so it outranks 回升中. English "Emerging". Highlight =
the 领先中 treatment (row fill + solid pill) in a blue of its own (`--pot` /
`--rise`): my choice, so the two states read apart at a glance and neither
collides with the yellow selection — the user asked for "the same kind of
highlight", not expressly the same colour. The row keeps its place in the
sort (under the never-in-band split when it has 0 days). On the 2026-12-04
data SHLD is the only one; XPH (▲20) and XBI (▲21) are already 领先中.
Checked in a browser in all three languages. — ETF section.

### 2026-12-18 — ETF RS page: 有潜力 also for a big climber still outside both top 10s
User request, with DRAM and FOTO as the examples: a name whose 3M and 6M
ranks are both outside the top 10 today but whose 3M rank rose more than 20
places in 10 sessions should be marked 有潜力 too. Added as a **second way
in**, next to the 2026-12-07 rule (which stays): `!inBand(3M) && !inBand(6M)
&& turn > POT_FAR` (20, **strict** — the user said "超过 20"; the first rule's
`POT_MIN` stays `>=`). It sits right after the first rule, before the
never-in-band return (these names have 0 days) and before 回升中, so a name
with earlier days in the band (SMHX, 8 days) reads 有潜力, not 回升中. A null
6M rank (under 127 bars) counts as outside the band. Deliberately not
covered, as the user worded it: 3M outside but 6M inside the band — that is
a former leader coming back and stays 回升中. Same blue row / pill, same
place in the sort; the guide's 有潜力 entry now names both ways (one message
key, EN / 繁體 updated). On the 2026-12-17 data: FOTO (19 / 49, ▲32), SMHX
(26 / 37, ▲27), DRAM (35 / 54, ▲22), BAI (25 / 46, ▲21) are new; HUMN
(2 / 23, ▲24) keeps it through the first rule. Checked in a browser in all
three languages. — ETF section.

### 2026-12-07 — ETF list: SMHX, SIL, SLX, IYT added (61 → 65)
User request, the four named outright. **SMHX** 无晶圆厂半导体 (Fabless)
(VanEck Fabless Semiconductor, MarketVector US Listed Fabless Semiconductor
Index, listed 2024-08-27, 22 names): chip designers plus EDA / IP (SNPS +
CDNS ~12%, ARM), no foundry or equipment names; NVDA + AVGO are ~30% and it
shares NVDA / AVGO / AMD / QCOM / MRVL with SMH — the name must stay
different from SMH's 半导体 or the two collapse. **SIL** 白银矿业 (Global X
Silver Miners) and **SLX** 钢铁 (VanEck Steel, MarketVector Global Steel
Index) were both looked at and left out on 2026-12-04; the user asked for
them by name, so they are in, with what that entry held against them still
true: SIL is ~26% WPM (a streamer, gold as much as silver) and carries
royalty names (OR, TFPM) and Korea Zinc; SLX's top 25 is ~29% iron-ore
miners (BHP, RIO twice — the US ADR and the ASX line —, VALE, FMG, MIN)
beside the steel makers. **IYT** 交通运输 (iShares US Transportation, S&P
Transportation Select Industry FMC Capped): rail ~33% (UNP 18%), UBER 13%,
parcel / trucking / logistics, and ~13% airlines that JETS also holds — the
list had no rail / freight row. All four go under 市值加权 (capped /
modified; SMHX's weights are not monotone in size — LSCC 5.9% above QCOM
5.7% — so its index tiers or caps beyond plain cap weight). Holdings lines
from stockanalysis, 2026-12-07; SIL holds the Toronto lines of WPM / PAAS /
OR / AG, written as their same-named US tickers, and since the `3M强:` pool
is the page's US-marked rows only, SIL's line draws from six names (CDE, HL,
SSRM, BVN, HYMC, SSMR) — most under the leaders' $20 floor. Ranks on the
2026-12-04 close, 3M / 6M / 12M of 64 scored: IYT 17 / 22 / 16, SLX 37 / 35
/ 33, SIL 50 / 38 / 52, SMHX 56 / 55 / 35 — none near the top 10, so nothing
feeds the leaders master yet. All four have more than 253 bars (every window
ranks from day one). The first run marks them `新` and shifts the other
rows' markers once. Checked with a full scratch build
(`scripts/build_etf_rs_page.py`): 64 ranked, SMRZ still short of 64 bars, no
"English view shows Chinese" line. — ETF section.

### 2026-12-07 — ETF list: SIL taken out again (65 → 64)
User, right after the four went live: "remove SIL". No reason was given; the
row was live for one cloud build and never reached a local `.txt`. Its
`tickers` / `holdings` / `weighting` / `names_en` lines are gone, and so is
the `(墨西哥)` glossary entry only its holdings line used. SMHX, SLX and IYT
stay. The 2026-12-04 note on SIL (~26% WPM) stands if silver miners come up
again — SILJ was the other fund looked at then. — ETF section.

### 2026-12-07 — every ADR% floor set to 4.0, big-gap bypass floor 3.0 → 3.5
User: "所有的 ADR% 筛选条件都改成 ADR% >= 4.0". The scan floors that sat
lower moved: `[morning_gap].min_adr_percent` 3.0 → 4.0 (undoes 2026-10-21's
SPCX override) and `[hk_settings].min_adr_percent` 3.0 → 4.0 (HK Longs, HK
IPO and HK morning-gap, which inherits it). `[settings]` and `[hk_shorts]`
were already 4.0. Code fallbacks for an unset key follow: HK IPO and HK
morning-gap 3.5 → 4.0.
**The ETF leaders master stays at 3.5** (2026-11-05 stands). The first pass
took `[etf_rs.leaders].min_adr_percent` to 4.0 with the rest (commit
841c92c); it is a retention floor too, and on the 2026-12-04 close 4.0 would
have removed 7 of the 13 held names (BAH, BBIO, BIIB, ELAN, PSN, ROIV, VVV,
all between 3.52 and 3.93). Shown that list, the user took it back the same
day ("美股 ETF 龙头累积名单也退回到 adr% >= 3.5") — before any us-eod ran on
4.0, so the master was never cut.
**The big-gap bypass stays on, with its relaxed floor raised 3.0 → 3.5**
(user, same day, after a first pass that had switched it off: "大 gap 旁路可以
放宽到 3.5, 其他保持 4.0"): `adr_bypass_min_percent = 3.5` at gap ≥ 10% in
`[morning_gap]` and under `[[longs]]` `the_setup` / `earnings_gap` — the three
places it was on before. With the morning-gap base back at 4.0 that bypass
is no longer a no-op. TheSetup's entry is gap ≥ 10%, so its effective floor
is 3.5. Of the cases that produced the bypass, CRM (3.74) and SNOW (3.68)
still pass at a ≥ 10% gap; SPCX (+8% pre-market, 3.97) is dropped again —
under the gap threshold. HK morning-gap never had the bypass on (its base
was 3.0, so a 3.0 relaxed floor was a no-op); with the base at 4.0 the user
asked for it too, later the same day ("港股 Morning Gap 的旁路也打开, 3.5"):
`[hk_morning_gap]` now carries `adr_bypass_gap_percent = 10.0` /
`adr_bypass_min_percent = 3.5`, through the wiring `run_hk_morning_gap`
already had. HK EOD groups have no bypass path. Not touched: `adr_mult` (`[rs_line]`, a reversal
multiple in ADR units, not a floor). — Invariants / morning-gap bullet, ETF
section.

### 2026-12-10 — MBX: a thin name's breakout day never cleared the $50M floor
MBX opened +39.8% on 2026-12-09 and closed +64% on 7.76M shares; none of the
day's nine morning-gap scans (3 pre-market, 6 post-open) emitted it. The
dollar-volume gate is prior close × the 20d average of the bars *before* the
gap: 48.99 × 568,570 = $27.9M < $50M. EOD `the_setup` caught it the next
morning only because the gap day itself lifted both terms (80.38 × 900,180 =
$72.4M). Every other gate passed on replay (ADR%, SMA50/200 on the live
price, 20d avg volume 568K ≥ 500K). The log carried no MBX line at all —
discovery and the dollar-volume filter name no drops — so the verdict was
recomputed from Yahoo bars, not read off the log. → Big-gap dollar-volume
bypass for US morning-gap (user: "放宽到20M"): `[morning_gap]`
`dollar_volume_bypass_gap_percent = 10.0` / `dollar_volume_bypass_min =
20_000_000`, same shape as the ADR% and pre-volume knobs, on at every
offset. A relaxed keep is logged with the figure. Not touched: the $50M base
floor, HK morning-gap, every EOD dollar-volume call. — Invariants /
morning-gap bullet.

### 2026-12-16 — Wedge Drop / EMA Crossback short lists
User wanted a scan for Oliver Kell's short setups: a leader extends, makes a
lower high and breaks EMA10/EMA20 (Wedge Drop), then rallies weakly back to the
declining EMAs (downside EMA Crossback). `[shorts]` finds the opposite state
(parabolic, still above its averages), so this is a separate scan. Calibrated
on the user's examples: SNDK 10-06, INTC 10-06 and PLTR 10-30 (Wedge Drop),
INTC 10-28 (Crossback).

Backtest, 2024-12 → 2026-12, 5,706 currently listed names; 20-day return from
the next open minus the same-day mean of all names passing the floors
(negative = good for a short; 95% interval by week):

- Wedge Drop, extension ≥ 10%: −1.1% (−2.3 … +0.2), n 1,820. Extension ≥ 20%:
  −3.0% (−5.4 … −0.6), n 600. Extension 10–20%: −0.2%. → The list is **sorted
  by extension**; the floor stays at 10 because PLTR (10.9) and SNDK (15.0)
  would miss a 20 floor.
- A tight base (prior 5 closes within 1 ATR) looked decisive on eight
  hand-picked breaks and did nothing on the full sample (−0.2%). → Logged, not
  filtered.
- Crossback after a Wedge Drop: +0.2% (−1.5 … +2.0), n 845 — no edge overall.
  Kept because it is short (median 3 a day) and follows up names already listed.
- With a 1 ATR stop and a 2 ATR target both average about zero. → A
  chart-review list, not an entry signal.

- **Wedge Drop Setup**, added the same day (user: best caught the day *before*
  the break). Same extension and lower high, not yet below both EMAs, close at
  most X ATR above EMA20. **X = 0.25** (user: shorter and more accurate):
  median 6 names a day, 41% break the next day, 75% within five; it holds 51%
  of the next day's Wedge Drops and misses INTC 10-05 (0.48 ATR), which shows
  up on the break instead. 0.5: 11 a day, 34%, holds 77%; 1.0: 20 a day, 24%,
  holds 96%. Adding a tight base, low volume or close < EMA10 to the 0.5 list
  halves it without raising the hit rate. 20-day figure at 0.25: −1.1%
  (−2.3 … +0.1): it is for setting alerts.

Limits: no delisted names, no historical market cap, no costs, 20+ variants
tried.

Choices: computed in the US RS cloud job (user's pick over a local scan: no
extra Yahoo load at home; price: no list when the job is late or fails, and
thresholds need a push). Soft there, after the RS tables. Dollar volume is the
20-day mean of close × volume (user), which is fairer after a sharp drop than
latest close × average volume; 19 of 1,423 names differ. Market cap via Futu
instead of an extra ~1,000-row Finviz screen. No stale fallback locally.
— Floors, Invariants / US short setups.

### 2026-12-17 — daily ETF ranking file switched off
User: `<date>_ETF_rs_3m.txt` need not be generated locally every day, and
`ETF_rs_leaders.txt` should be updated only when it changes. The second was
already so (every write follows an addition or a removal; now pinned by a
test). → `[etf_rs].write_txt = false`. The RS tables page carries the same
ranking, day-on-day change, holdings and `3M强:` line. The leaders step used to
read that file back, so it now gets the same text from memory. A switch rather
than a removal: `true` brings the file back. — ETF section.

### 2026-12-18 — US Longs 12M RS tier 90 → 85
MPWR gapped +5.25% and closed +8% on 2026-12-16 above SMA50 / SMA200 — a
Gap Up candidate — with a 12M RS of 87, so the 90 tier cut it; it reached 91
only a session later, after a further gap. → `[settings].min_rs_percentile_longs
= 85` (user). US Longs (five groups; `the_setup` stays ungated). Later the same day the
user asked for the HK event groups too: `[hk_settings].min_rs_percentile_longs
= 85` (EarningsGap / HighVolume / GapUp, from the 20:00 hk-eod of 12-18). The
3M tiers stay at 90, `min_rs_percentile_rs` / `_shorts` stay explicitly 0, and
the code-side fallback for an unset HK key stays 90. Output before this date
was produced under 90. — RS gating.

### 2026-12-18 — morning-gap: paced cumulative-volume gate, gap floor 5% → 4%
MPWR on 2026-12-17: opened +4.5%, traded up to +11.7%, 1.46x its average
volume on the day, and none of the nine scans emitted it. Pre-market it was
not discovered (gap under 5%; inferred — the log has no MPWR line there and
every other pre-market gate would have passed it). Post-open it was
discovered six times, passed dollar volume, ADR% and the trend gate, and was
cut six times by the cumulative-volume gate, which asked for a full 20-day
average day at every offset: 28,047 of 846,415 shares (3.3%) at +5 min, 83,323
(9.8%) at +30. Of the 11 names that reached that gate at +30, only MRNA
(≥ 100%) passed; KMX had 59%, CBRS 26%, AVGO 18%, the rest 5–13%.

→ (user's picks) `cumulative_volume_pace = 2.0` in `[morning_gap]` and
`[hk_morning_gap]`: the bar is 20d avg × minutes since the open ÷ session
minutes (390 US, 330 HK) × 2 — twice an even spread of an average day. On the
12-17 log that keeps MPWR at +5 and +10 (not later: its volume came after the
open) and MRNA, KMX, CBRS, AVGO at +30. And `min_gap_percent` /
`min_gap_percent_pre` (US) and `[hk_morning_gap].min_gap_percent` 5.0 → 4.0.

Not chosen: a flat ratio (25% still misses MPWR; 10% passes 8 of 11 and misses
it by 0.2 points) and switching the gate off. Limits: one day of evidence —
the morning-gap log is truncated daily; an even spread ignores the opening
volume bulge, so 2x is a mild bar early in the session. Expect longer
post-open lists and more PROMOTED pushes. The EOD gap screens (`ta_gap_u5`
EarningsGap, `ta_gap_u3` GapUp) are untouched. Found on the way: the US
yfinance 1m fallback of this gate (`_filter_intraday_cumulative_volume`) called
`.values` on an ndarray and dropped every ticker as "failed to process" — the
reason the Futu path was preferred in the first place; fixed, with a test
that passes a ticker through it. — Invariants / morning-gap bullet.

### 2026-12-18 — US morning-gap scans at +1 and +2 minutes
User asked for scans 1 and 2 minutes after the open, on top of +5…+30
(`scan_offsets`, 11 a day; the plist 90 → 110 entries; wakes 21:30 / 21:31 /
22:30 / 22:31 HKT). With the paced gate they ask for 0.5% / 1.0% of the 20-day
average. US only.

Two slots a minute apart broke "nearest offset within the tolerance": the run
path reads the clock about 25s after the fire (start-up + the 20s network
settle), i.e. at +1:25, five seconds short of the midpoint — yesterday's log
shows launchd starting scans 4–6s late. → `_match_scan_offset`: the latest
slot at or before the clock when it is at most `offset_tolerance_minutes`
old, nearest only for a run that starts early. Same answers as before on the
5-minute grid (a test sweeps it).

Limits, accepted: the scan is not a 1-minute snapshot — the quotes are read
~25s and the cumulative volume ~40s after the slot, and the bar uses the
nominal minute; the opening auction alone often clears 0.5%, so the +1 gate
is a light one; a +1 scan that runs over a minute (Yahoo retry) costs the +2
fire. — Invariants / morning-gap bullet, Scheduling.

### 2026-12-18 — morning-gap daily bars cached per day
User, on the +1 / +2 scans: the 20-day average volume is fixed before the
open, it should not be worked out again after it. It was not recomputed to a
different number — every daily-bar gate trims today's partial bar — but every
scan downloaded a year of bars from Yahoo again for whatever Futu had just
discovered (~9s of a ~35s scan on the 12-17 log, and the one throttle-prone
step). → `gap_bars_cache.py`: a ticker's completed bars are kept in
`state/gap_daily_bars_{US,HK}_<date>.pkl` for the day; a scan downloads only
names not seen before. Both markets, `cache_daily_bars = true`.

Checked against Yahoo on 12 names: the four gates keep the same names from
the cached and the directly downloaded frame, the 20-day averages are equal
to the share (MPWR 846,415), and a fully cached read takes 0.01s against 3.2s.

Choices: pickle, not CSV — user's rule: whichever reads faster. Measured on
synthetic one-year frames (median read / write, ms): 12 names 0.12 / 0.14
against 5.3 / 7.4, 50 names 0.47 / 0.36 against 19 / 30, 200 names 1.9 / 1.4
against 76 / 117; a 12-17 scan discovered 102-135 names. The first version
was a long-form CSV (readable by eye, nothing executed on load); what was
given up is exactly that. Loading a pickle runs what is in it, which is
acceptable only because this module is the file's one writer and it sits
under the gitignored `output/state` — whoever can write there can edit
`main.py` too. `_read` still rejects anything that is not a ticker → OHLCV
frame dict. A ticker whose last completed bar has no Close / Volume
(Yahoo's NaN-Close rows, 2026-09-22) or is behind its peers is used by that
scan but not cached. Not done: precomputing the whole universe before the
open (thousands of names from a home IP) or publishing the metrics from the
cloud job as HK does — the first scan to meet a name still downloads it, so
a +1 scan is Yahoo-free only for names seen pre-market. Limit: if Yahoo lags
for every name at once, the stale bar is cached for the day (the peers check
cannot see it). — Invariants / morning-gap bullet.

### 2026-12-19 — leaders master: ADR% floor 3.5 → 4.0
User, after asking whether every scan's ADR% is ≥ 4 and being shown the two
things that sat lower (the big-gap bypass and this list): "ETF leaders 改成
大于等于4%". `[etf_rs.leaders].min_adr_percent` 3.5 → 4.0, the code default
with it. Supersedes 2026-11-05 and the 2026-12-07 carve-out. Still entry
and retention, still inclusive, and a name with < 20 usable bars is still
not judged. It is a retention floor, so the next us-eod cuts the held list:
on the 2026-12-18 close (Yahoo, 20-session ADR%) the master of 7 keeps CVNA
(4.43) and ATI (4.12) and loses VVV (3.20), IBP (3.72), BAH (3.79), PSN
(3.50) and BIIB (3.75) — VVV was already under 3.5. A removed name comes
back the day it is in a top ETF's top 5 again and clears the floors and the
entry gates. The big-gap bypass (3.5 at gap ≥ 10%) is now the only ADR%
floor under 4.0. — Invariants / morning-gap bullet, ETF section.

### 2026-12-19 — US Longs priority: NewHigh52W moved from 5th to 3rd
User, after being shown the within-Longs order: "把 new_high_52w 放在第3顺位,
其他的依次向下". `[[longs]]` order in `config.toml` is now TheSetup >
EarningsGap > NewHigh52W > HighVolume > GapUp > TopGainers (was … HighVolume >
GapUp > NewHigh52W > TopGainers). Order only — no filter or threshold moved.
A name that is at a 52-week high and also fires HighVolume or GapUp is now
written to `NewHigh52W.txt`, not to the event group's file.
Repeat had to move with it. It was collected from each group's
*post*-priority set, and `new_high_52w` is not an `[eod_repeat]` key, so a
master name that re-fired HighVolume / GapUp while at a 52-week high would
have stopped reaching `Repeat.txt` (before, only the TopGainers overlap was
lost this way) — and an old name breaking out to a new high on volume is the
re-fire most worth a second look. On the 2026-12-19 run 4 of the 9 HighVolume
+ GapUp candidates were in NewHigh52W as well. User, asked: "好,按这个方案改".
`_collect_repeats` now takes every repeat-key group's *pre*-priority tickers
and checks them against the master once, before the first `_dedup_seen` of
the run (which adds today's new names — a new name firing two event groups
must not read as a repeat). Still read-only for the master; each group's own
`.txt` is unchanged; a master name that only sits at a 52-week high still
stays out. `Repeat.txt` gets somewhat longer. — Invariants / EOD Repeat.

### 2026-12-19 — Futu group sync switched off
User: "现在不需要给futu的list里面 自动添加扫描出来的股票了". New key
`[futu].sync_watchlists = false`; `_futu_sync` returns before any write, so no
scan (US or HK, EOD or morning-gap) adds to a Futu group any more. Names
already in the groups are left alone. A separate key, not `enabled = false`
and not emptying `[futu.groups]`: `enabled` also gates the Futu data paths
(morning-gap discovery, market caps, the short-setups cap check), and the
Longs `.txt` file stems come from the group mapping. Key unset = sync on, so
deleting the line restores the old behavior. TradingView sync, the `.txt` /
Webull files and the OpenD-down alert are untouched — OpenD is still needed
for data. — `.claude/rules/futu.md`.

### 2026-12-19 — TradingView: US morning-gap names into `GappersToday`
User, hours after switching Futu sync off: "把这个 ntfy里的定时通知：Morning
Gap 扫描出来的股票,自动加入到 GappersToday 列表". Asked for scope and
retention, they chose US only and "只保留当天的". `[tv_sync].enabled` is on
again, `morning_gap` / `morning_gap_pre` map to `GappersToday` (was
`MorningGap`), and the list is left out of `append_only_lists`: each US scan
syncs the union of the day's scan files, so the list is the day's gappers and
the previous day's go on the first scan that finds something (no hits → the
list stays as it was). Three things came with it. `only_lists` — the mapping
names `Leaders` and `IPO`, and the user's account has hand-kept lists called
exactly that; enabling TV sync without an allowlist would have appended scan
output to them. `sync_to_tv` now diffs on the bare symbol — TV returns
`NASDAQ:MU`, we send `MU`, and until now every list was append-only so the
mismatch only cost a redundant ADD; with a replacing sync it would empty and
refill the list on each of the 11 scans. And the list itself was created
through the TradingView MCP (id 360562653), since `tv_sync` never creates
lists. The cookie file (`~/.config/momentum-scanner/tv_cookie.json`, 600)
did not exist on this machine — the morning-gap wrapper loads no `.env`, so
it is the scheduled path's only credential — and was added the same day.
Checked live against the 2026-12-18 scans: `+23 -0`, a repeat `+0 -0`, one
name dropped and restored `+0 -1` / `+1 -0`. TV keeps a symbol added bare as
bare (`AKAM`), so in this list both sides of the diff are bare anyway.
User, on the commit: "一定要保证ntfy里的股票能够实时更新过来". A soft-fail
sync on an unofficial API cannot be guaranteed to succeed, so the guarantee
is that a miss is repaired or reported. The sync moved to right after the
ntfy push (it sat before it, where a hanging TV API would have held the push
up to 60s), runs on every in-window scan, retries once after 3s, and a
second failure sends a high-priority ntfy once a day with the reason. Probed
live for this: a logged-out cookie gets a 200 with an empty list index, not
a 401, so that case is worded as a cookie problem; TV stores any symbol it
is sent without validating it, so one odd ticker cannot fail a batch; and
the launchd environment (no proxy variables) reaches TV in 0.4s.
The automated review of that commit then flagged the alert reason: it was
the log line verbatim, exception and response text included, and it goes to
ntfy.sh. httpx quotes a malformed header in its error — the cookie, if it
was pasted with a stray newline inside. `last_failure` is now static text
(exception class name or HTTP status), the local log redacts the cookie
values, and cookie values are stripped and refused when they contain
whitespace or control characters.
— `.claude/rules/futu.md`, TradingView section.

### 2026-12-19 — the list is `🔥GappersToday`, not `GappersToday`
User, after the push: "GappersToday 里目前没有股票". They had renamed their
own `🔥TopToday` list to `🔥GappersToday` (id 211043571) six minutes before the plain
`GappersToday` (id 360562653) was created through the MCP, and were looking
at theirs — empty — while the scans' names went to the duplicate. The
watchlists had been listed before the rename and were not listed again
before creating. `only_lists` and both `morning_gap` mappings now carry the
emoji name, exactly as TradingView returns it. One thing broke on the name:
the alert title is an HTTP header, and a non-latin-1 character makes the
ntfy POST raise — the failure alert would have failed. The title now uses
the name's ASCII part; the body keeps the full name.

### 2026-12-22 — US dollar-volume floor back to $100M
User request ("改回来"): the 2026-11-26 cut to $50M (commit 83f53ce) is
undone at the same three keys — `[settings]` (Longs / Leaders / conditional
RS / IPO), `[morning_gap]` and `[etf_rs.leaders]` `min_dollar_volume` =
100_000_000 — with the code-side fallbacks (`us_ipo`,
`etf_rs_leaders.DEFAULT_MIN_DOLLAR_VOLUME`). Not touched, each has its own
key and its own decision: US Shorts ($20M), `[us_short_setups]` ($50M,
cloud-side), every HK floor. Two consequences: the morning-gap big-gap
bypass now relaxes $100M → $20M (the knobs are unchanged, so the MBX case of
2026-12-10 is still kept), and the leaders floor is also a retention floor —
names on `ETF_rs_leaders.txt` between $50M and $100M are pruned at the next
us-eod. — Invariants / morning-gap bullet, ETF rule.

### 2026-12-22 — ETF list: CHIP, COOL, IAI, BETZ added (64 → 68)
User brought eleven candidates and asked whether they were needed; all were
checked against their top-25 holdings (stockanalysis, 2026-12-22) and ranked
with the list on the 2026-12-21 close. The user took four. **CHIP**
半导体设备与先进封装 (REX AI Chipmaking, VettaFi AI Chipmaking Index, modified
cap weight, listed 2026-09-23): front-end equipment (KLAC, ASML, AMAT, LRCX,
Tokyo Electron, ASM), test (Advantest, TER) and packaging (ASX, BESI, Disco,
AMKR, KLIC) — the equipment row next to SMH / SMHX / DRAM. It had 63 bars
that day, so its 3M rank starts with the 2026-12-22 close. **COOL** AI
散热与电源管理 (VegaShares, active, listed 2026-08-13): thermal names (VRT and
the Taiwan fan / cold-plate makers, held through swaps) plus power chips
(AEIS, MPWR, NVTS, VICR, POWI); POW / GRID are grid-level and DTCR is REITs.
3M only until 2027. **IAI** 券商与证券交易所 (iShares, DJ US Select Investment
Services, cap weight): GS + MS + SCHW ~42%, exchanges, and ~19% ratings /
data names (SPGI, MSCI, MCO, FDS, MORN); all US-listed — the capital-markets
row XLF / KRE / KIE / FINX did not give. **BETZ** 体育博彩与在线博彩 (Roundhill,
active): pure, but EVO / FLUT / DKNG are swap lines without a ticker on the
holdings page, so its `3M强:` pool is only SGHC / SRAD / RSI / GENI. Ranks
among the list as it now stands, 3M / 6M / 12M: IAI 37 / 32 / 37, BETZ 39 /
43 / 50, COOL 61 / – / – — none near the top 10, nothing feeds the leaders
master yet. **Offered and not taken:** ESPO (8 / 3 / 11 in the pool, would
have entered the 3M top 10; ~30% US names), CGW in place of PHO (PHO is about
a third lab-instrument and software names — IDXX, WAT, A, ROP, TRMB, BSY —
as on 2026-12-04), AIFR (the only foundry fund; Samsung + Intel ~37–40%),
HYDR (pure, weak, BE already in ICLN), and CCML / NIKL / FAN (pure enough,
but with no or almost no US-listed constituents, so no `3M强:` line and
nothing to trade). Also asked: rename FCG to 天然气勘探与开采 — advised
against, the row keeps 油气勘探开采: the fund is called Natural Gas, but its top
25 is ~53% oil-weighted E&P against ~21% gas-weighted (EXE, EQT, AR, CNX,
GPOR, NFG, Woodside) and ~10% midstream. Holdings, weighting, `names_en`
and `terms_en` lines added in the same change; the English view was checked
offline (`translations`: no ticker left showing Chinese). A full scratch
page build was started and stopped: Yahoo was rate-limiting the constituent
batches that afternoon. — ETF section.

### 2026-12-23 — HK morning-gap: +1…+30 scans, names into `🔥GappersToday`
User, the morning an HK push (`HKEX:2723`, 09:49) was not on the list and
they had put it there by hand: "港股也按照开盘后 +1, +2, +5, +10, +15, +20, +30
扫描ntfy里的通知股票,加入到列表吧". Two changes. **Scan grid**:
`[hk_morning_gap].scan_offsets` `[10..60 step 10]` → `[1, 2, 5, 10, 15, 20,
30]` (09:31–10:00 HKT; +40 / +50 / +60 are gone, and unlike the US there is
no +25 — the user's list as given), with the plist (30 → 35 entries) and
`HK_GAP_SLOTS`. Nothing else in the scan moved: the matching rule already
handles one-minute slots, and the paced volume gate asks for 0.6% of a
20-day average day at +1 (2.0 × 1 ÷ 330). **TradingView**: `hk_morning_gap`
maps to `🔥GappersToday` (was `HKMorningGap`, outside `only_lists`, i.e.
never synced). Asked whether the morning's HK names should stay next to the
evening's US names, the user chose "互相替换" over a merged HKT day: the list
is the latest session only. That falls out of the replacing sync when each
market sends its own day union (`_morning_gap_day_tickers(hk=True)` reads
`<date>_HKMorningGap*.txt`) — no cross-market state. The HK sync moved from
before the push to after it and through `_tv_sync_morning_gap` (retry once,
then alert), as the US path. The alert marker is now per market: both
sessions fall on one HKT date, and a single marker would let a transient
failure at 09:31 swallow the alert for a cookie that expired by the evening.
The Futu mapping keeps `HKMorningGap` (Futu watchlist sync is off).
— `.claude/rules/futu.md` TradingView section, scheduling rule, Invariants /
morning-gap bullet.

### 2026-12-24 — US IPO list had never fired; first-day entry
Found while checking the README against the code: there was no
`eod_seen_IPO.txt` and no `_IPO.txt` on the machine. Two designs had been
stacked into a contradiction. The 2026-05-02 list took the long-side names
yfinance could not evaluate (under 20 bars, 21 for the Rel Vol groups),
ungated. The ladder added later (mirroring HK) starts with "at least 20
bars", and the 2026-09-29 direction gate needs 21 for a 4-week return. A
name had to have under 20 bars to get in and 20 or more to get through, so
only a transient yfinance gap could reach the list — and the long-side
Finviz screens (event + `ta_sma50_pa` / `ta_sma200_pa`) rarely pass a new
listing anyway (1 of 121 master names, ANT, was outside the RS tables).
User: the IPO names must meet the basic floors (ADR%, price × volume …),
and "比如 ant 第一天肯定是要扫描出来的" — ANT listed 2026-11-19 and was never
on the list. → **Pool**: every US name listed within a year, from three
legs unioned in `main._us_ipo_kept` — Futu listing dates
(`discover_us_recent_listings`), a Finviz `ipodate_prevyear` screen, and
the old `ipo_drops`. Futu is the leg that matters for day one: it had ANT
dated 2026-11-19, while whether Finviz lists a name on its first day could
not be checked (no listing that day), so Finviz is the fallback for an
OpenD outage. **Ladder**: no minimum history; average volume, dollar
volume and ADR% on the bars so far, a NaN metric drops (it used to pass,
harmless while 20 bars were guaranteed); the direction gate starts at 21
rows. **This reverses, for the US only, the 2026-09-29 rule** that a NaN
`perf_4w` is dropped: a first-day listing is emitted on the floors alone
and its direction is not judged (ANT closed its first day below its open
and still qualifies). HK is unchanged. A name is emitted once, so the
later rungs only reach a listing that missed the floors in its first 20
days. **First-day bar**: Yahoo can lack a session's bar for hours after
the close (ANT's 12-23 Close was still NaN at 10:46 HKT), so a name listed
on `expected_session()` with no Yahoo bar at all gets one from the Futu
snapshot; never during market hours, and never for an older name Yahoo
simply does not carry. Unit / share-class codes (`US.KACQ.U`) are skipped
at discovery for the same reason. Live dry run that day: 53 candidates
(Futu 45, Finviz 51), 2 kept (ANT, QNT), no SPACs — the dollar-volume and
ADR% floors remove them. Not changed: the regular groups (a new listing
that passes a Longs screen still enters its group), HK IPO, and Morning
Gap (still drops listings under 50 bars). — RS gating / IPO bullets,
`[us_ipo]`, spec `docs/superpowers/specs/2026-12-24-us-ipo-first-day-design.md`.
Follow-ups from the post-merge review, same day: both were places where
the day-one guarantee or its fallback could fail with a WARNING only.
(1) `discover_us_recent_listings` gave up the whole Futu leg on one failed
snapshot batch; it now retries once, as `get_market_caps_futu` does.
(2) The Finviz IPO-date screen ran after `_alert_if_finviz_broken`, so a
rejected `ipodate_prevyear` was never alerted; `_us_ipo_kept` now resets
the tally before the screen and runs the check again after it. The test
for the market-hours guard also passed without the guard (its session
did not match the listing date); it now uses a matching session.

### 2026-12-25 — US IPO: a name that stopped trading passed as a first-day listing
The first run after the 12-24 change wrote `ANT,IRDM,QNT`. IRDM is Iridium:
acquired by Rocket Lab, last trade 2026-12-16, `SUSPENDED` in Futu. Finviz
still carried it on the Leaders YTD / 52W screens; Yahoo had one bar left
(12-16), so the long side logged "insufficient data" and it went into
`ipo_drops`; the cloud RS table had dropped it by 12-19, so the "in the 12M
table → not an IPO" guard said nothing; and the ladder, with no minimum
history since 12-24, judged the one old bar ($48.46, 12.3M shares, 4.8%
range) exactly as it would a listing's first day. The old 20-bar minimum
had been hiding this path. → **Stale guard**: a candidate whose last bar is
older than the session before `expected_session()` is dropped
(`drops['stale']`, names logged; `us_ipo.stale_cutoff`, every leg). **One
session of slack is deliberate**: Yahoo can lack the latest session's bar
for hours after the close (12-24 entry), us-eod runs inside that window,
and the fetcher drops a NaN-close row — a strict "last bar ==
expected_session" would hold a lagging listing back on every run, not for
one day. The cost is a name whose final session was the one just before:
it needs Finviz stale and Yahoo history already gone on that same day. No
session (calendar raised) → no check. IRDM stays in `eod_seen_IPO.txt`
(harmless; removing it changes nothing now that the guard drops it). Not
changed: Leaders / Longs still see a delisted name Finviz lists — there it
only ever reaches "insufficient data, dropping". — RS gating / US IPO pool.

### 2026-12-25 — morning-gap: discovery gap floor 4% → 3%
User, after reading the list of gates that feed `🔥GappersToday`: "Gap ≥ 4%
… 改成 >=3% 即可". No incident behind it — a preference for a wider net.
→ `min_gap_percent` / `min_gap_percent_pre` (US) and
`[hk_morning_gap].min_gap_percent` 4.0 → 3.0, and the code-side fallback
for an unset key with them (the three stay equal, as on 2026-12-18). Not
changed: every other gate, and the big-gap bypasses — ADR%, SMA50, dollar
volume and pre-market volume still start at a 10% gap. Expect longer lists
and more ntfy pushes; nothing was measured (the morning-gap log is
truncated daily, so there is no record of how many 3–4% names the other
gates would have passed). The EOD gap screens (`ta_gap_u5` EarningsGap,
`ta_gap_u3` GapUp, HK `[[hk_longs]]`) are untouched. — Invariants /
morning-gap bullet.

### 2026-12-25 — morning-gap: exit on a day the market is closed
HKEX was closed on 12-25 and the hk-morning-gap slots fired as on any
weekday. The Futu snapshot still carried the 12-24 session, so the +10 and
+30 scans (the others were frozen by sleep) "discovered" 17 gappers, kept
`HKEX:2723` — the same name as every 12-24 scan — pushed "HK Morning Gap
+10min | 1 new" and replaced the US names in `🔥GappersToday` with it. The
window check knows weekends only; the US scans have the same shape on an
NYSE holiday. User: "给 morning-gap 加上休市日直接退出的判断".

→ `_morning_gap_closed_today` in `main()`, for in-window fires: before the
network gate and once more after it. US asks the local NYSE calendar
(`us_rs_12m.is_trading_day`, the cloud job's own). HK has no local calendar
and asks Futu (`futu_sync.market_open_on_futu` → `request_trading_days`);
morning-gap needs OpenD anyway. Closed = one INFO line and exit 0, no push.
Switch: `skip_closed_days` in `[morning_gap]` / `[hk_morning_gap]` (unset =
on).

**Unknown means scan.** Checked live the same day: Futu lists 12-24 as
`MORNING`, skips 12-25 for both markets — and returns RET_OK with an empty
list for every 2027 date, 01-04 included. Read as "closed", that would have
switched every HK scan off in the new year until Futu loads the calendar.
So the request covers `day … day + 14` and a missing day is closed only
when a later trading day is listed; otherwise, and on any failure (OpenD
down, request error, calendar raising), the scan runs as before. The second
check after the gate exists because OpenD may not be back yet on a cold
wake. Half days count as open — the opening bell is what the scans use.

Limits: unscheduled closures (typhoon, black rain, a US day of mourning)
are in neither calendar; and while Futu has no calendar for a date, an HK
holiday on it is not caught (2027-01-01 if the 2027 calendar is still
missing then). Not changed: hk-eod and us-eod on a holiday (not looked at
here), and the `run_morning_gap` / `run_hk_morning_gap` functions
themselves — the guard sits in `main()`. — Scheduling.

### 2026-12-25 — US price floor $20 → $10, every scan that had it
User: "现在所有筛选的价格是>=20, 现在要全部改成>=10". No incident behind it —
a wider net, back to the value used before 2026-10-03.
→ Finviz `sh_price_o20` → `sh_price_o10` in all 6 `[[longs]]` groups, the 5
`[[leaders]]` windows, `[rs]` and the `[us_ipo]` screen; `min_price` 20 → 10
in `[settings]` (US IPO ladder + Futu listing leg), `[morning_gap]`,
`[etf_rs.leaders]` (entry and retention floor, set on 2026-11-01) and
`[us_short_setups]` (still strict `>`); the code-side fallbacks for an unset
key with them (`main.py` ×2, `us_ipo.py`, `SetupParams`,
`etf_rs_leaders.DEFAULT_MIN_PRICE`).

Not changed: US Shorts ($5, `sh_price_o5`) and HK (HK$50; HK Shorts none) —
neither was at 20. Every other floor (cap, avg volume, dollar volume $100M,
ADR% 4.0, RS tiers) is as before, so a $10–20 name still needs ≥ 5–10M
shares a day to clear the dollar-volume floor.

Open points: the short-setup backtest (2026-12-16) was run on names above
$20; nothing was re-measured for $10–20. `[us_short_setups]` is read
cloud-side, so its new floor applies from the first cloud run after the
push. The masters are untouched: a $10–20 name that fired before today and
was never listed simply enters as new. — Header, `.claude/rules/etf-rs.md`.

### 2026-12-27 — Shorts performance windows: exactly 10 / 15 / 20 sessions
Found during a README accuracy pass: the "2 / 3 / 4-week" performance
filter read `closes.iloc[-N]` with N = 10 / 15 / 22, which is the close
9 / 14 / 21 sessions back — the 2- and 3-week windows one session short, the
4-week one a session long. User: "按照10/15/20个交易日的价格".
→ Both `main.filter_shorts` (US) and `hk_eod.filter_hk_shorts` (HK, same
code shape) now compare the latest close with the close exactly 10, 15 and
20 sessions earlier (`closes.iloc[-(N + 1)]`); the thresholds by cap tier
and the "any window passes" rule are unchanged. The log lines read
"N-session window". Not re-measured: how many names the one-session shift
moves in or out on a normal day. — `tests/test_shorts_perf_windows.py`.

### 2026-12-29 — scheduled jobs set their own proxy; the gate probes through it
User asked whether morning-gap names still reach `🔥GappersToday` after a
TradingView re-login. The cookie was fine (index read: 20 lists, the list
present). The list was empty because nothing had been found: from the
2026-12-28 20:00 hk-eod on, every scheduled run lost Yahoo — all 9 US
morning-gap scans that night and the HK scans the next morning ended in
"Daily yfinance download failed" with 18–31 Futu candidates each, and the
12-29 us-eod ran with empty batches. Reproduced: without proxy variables
(the launchd environment) the egress was CN, Yahoo answered 403 /
`YFRateLimitError` and TradingView timed out; through the local proxy
(127.0.0.1:7897) the same downloads worked. The 12-28 morning HK scan still
had Yahoo data, and on 2026-12-19 the launchd environment reached TV direct
in 0.4s — so something outside the repo had been carrying the scheduled
path (the proxy client's TUN mode, or the network itself; not established
which) and stopped. No alert fired: 0 tickers is not a sync failure, and
the gate's direct TCP probe to Yahoo passed while HTTP was refused.
User chose explicit proxy variables in the wrappers over relying on TUN.
→ `scripts/lib/proxy_env.sh` (`use_local_proxy`), sourced by the five
network wrappers. It exports the proxy only when the port is listening, so
closing the proxy client leaves the old direct run instead of failing every
job — the downside named when the option was offered. `net_ready`'s probe
now follows the environment's proxy (CONNECT + a TLS handshake on 443):
left direct, the gate would test a route the fetchers no longer use and,
on a day the direct TCP connect fails too (12-28 20:00), skip a morning-gap
scan that would have worked. Checked in an `env -i` shell: Yahoo 200,
yfinance rows, TV list index, gate True; out-of-window fires of both
morning-gap wrappers still exit 0.
Not changed: the ntfy subscriber (long-lived, works direct). Not measured:
whether Yahoo throttles the proxy's shared exit IP under a full us-eod, or
how Finviz treats it over time — the 12-29 manual us-eod rerun through the
same proxy is the only full run so far. A proxy that listens but has no
working upstream now fails the gate (EOD proceeds after 300s as before,
morning-gap skips with the "scan skipped" ntfy).
— `tests/test_proxy_env.py`, `tests/test_net_ready.py`, `.claude/rules/scheduling.md`.

### 2026-12-30 — GappersToday grouped into ETF sections
User request: the morning-gap names on the TradingView `🔥GappersToday` list
should sort themselves into sections by the ETF they belong to ("OKTA under
BUG"), the ETFs being the list of the Pages site (`[etf_rs.tickers]`). User
decisions: a stock held by several ETFs goes under **the ETF that is
strongest on 3M that day** (221 of the 838 cached US constituents sit in
more than one — OKTA in BUG / BAI / WCLD, NVDA in eight); offered and not
taken: the ETF where the stock ranks highest by weight (meaningless for
equal-weight funds — OKTA is 2nd in WCLD) and a hand-kept priority table.
My calls: section name `TICKER 中文名`; sections in ETF strength order,
tickers alphabetical inside; names in no ETF under `OTHER` at the end; an
HK session, or a day where nothing matches, stays a flat list (one lone
`OTHER` header says nothing); the membership comes from the constituent
caches the holdings step already keeps — stockanalysis, **top 25 by
weight**, so a gapper outside every top 25 lands in `OTHER` (2 of the 7
names of 2026-12-29: ARQQ, YOU). The ranking and the membership are
written by us-eod into one undated state file
(`output/state/etf_sections.json`) so the scan path adds no network call;
"that day" is therefore the ranking of the last US close, and the file is
ignored once it is more than 7 days old. Consequence of the chosen rule: a
stock's section moves with the ranking (MRNA sat under XLV, not XBI, on the
first run), and a re-ranking rewrites the list even when its names did not
change. Mechanism: a TV section is a `###NAME` entry in the list's symbols
array (read off the user's own lists), so the sync became an ordered write
— one `POST …/replace/?unsafe=true` when the list does not already read
that way, with the old unordered diff as the fallback. Checked against the
live list the same day: 7 names → 6 sections, a second sync changed
nothing. Not measured: how TradingView treats that endpoint over time — it
is as undocumented as the two the sync already used. Off switch:
`[tv_sync].etf_section_lists = []`. — `etf_sections.py`,
`.claude/rules/etf-rs.md`, `.claude/rules/futu.md`.
