# CLAUDE.md

Thresholds and group configs live in `config.toml`. This file covers only the
non-obvious invariants that are easy to break. The incidents and decisions
behind them are in `docs/decisions.md`; a `→ decisions <date>` reference
points there — read it before changing the rule it is attached to.

Current floors (long-side, IPO and morning-gap):
**US** price ≥ $10 (Finviz `sh_price_o10`; $20 until 2026-12-25, →
decisions 2026-12-25) and 20-day avg volume ≥ 500K
(`sh_avgvol_o500`, `[settings]` / `[morning_gap]` `min_avg_volume`);
**HK** price ≥ HK$50 and avg volume ≥ 1M (`[hk_settings]` /
`[hk_morning_gap]`). The code-side fallbacks for unset `min_price` /
`min_avg_volume` match these values (history → decisions 2026-10-02).
**Shorts have their own floors** and share only the US 500K avg volume:
US price ≥ $5 (`sh_price_o5`) and cap ≥ $50M (`cap_microover`) — $5 is
intended, not $10; HK Shorts have no price floor, cap ≥ HK$50M and avg
volume ≥ 1M (`[hk_shorts]`).
**US short setups** (Wedge Drop Setup / Wedge Drop / EMA Crossback, `[us_short_setups]`) have the
long-side floors plus their own dollar-volume basis: price > $10, cap ≥ $300M,
ADR% ≥ 4.0, avg volume ≥ 500K, 20-day mean of close × volume ≥ $50M (as the
ETF leaders master; every other scan uses latest close × avg volume).

## Commands

```bash
uv sync
uv run main.py --mode us-eod         # US EOD (Longs/Leaders/Shorts/RS/IPO) — 10:00 HKT
uv run main.py --mode hk-eod         # HK EOD (Shorts + Longs/Leaders/RS)   — 20:00 HKT
uv run main.py --mode morning-gap    # US intraday gap scan; clean-exits outside ET window
uv run main.py --mode hk-morning-gap # HK intraday gap scan (post-open only)
uv run main.py --mode report --market {us,hk}  # CANSLIM report (HTML) from today's .txt files; only US is scheduled
uv run main.py --mode etf-rs         # ETF 3M ranking (no dated file: write_txt = false), holdings line, leaders watchlist + prune, trend page (also at the end of us-eod)
uv run main.py --mode rs-line-audit --market {us,hk,both} --dry-run  # audit the master; without --dry-run it prompts to prune
uv run pytest tests/ -v             # `uv run python -m pytest` works too
```

## Invariants (don't break these)

- **Dated files only**, no "latest" copy. `write_watchlist` skips empty lists
  (no 0-byte artifacts) and deliberately does NOT delete an existing file — a
  manual EOD rerun dedups today's names to 0 and must not wipe the earlier
  run's output. The log is the record of a 0-result scan. Morning-gap files
  are per-scan (`_gap_scan_stem`: `MorningGapPre20`/`MorningGap5`/
  `HKMorningGap10`), one snapshot per offset, absent when that scan found
  nothing. The two undated exceptions are the ETF trend page and the ETF
  leaders master (see the ETF section).
- **Webull mirror is newline-separated** (its file upload truncates comma lists);
  TV `.txt` stays comma-separated.
- **Dedup, layered:** (1) within Longs, earlier `config.toml` entry wins; (2) Longs
  union deduped against Leaders (`Longs > Leaders`); (3) cross-day master
  `output/state/eod_seen_{US,HK,IPO,HKIPO}.txt` (`_dedup_seen`) — daily output = within-day
  survivors minus master, survivors append. Markets independent; IPO/HKIPO have
  own masters. **RS and Shorts are excluded from all dedup** (re-detect by design).
  Reset masters only by deleting the file. **US and HK master line order = 3M RS,
  strongest first** (`_sort_seen_by_rs_3m`, re-sorted every us-eod / hk-eod
  after the last `_dedup_seen`; no-score tickers last; no table → order left
  as is). US ranks by `raw_score`; the HK cloud table has percentiles only,
  so HK ties stay alphabetical, and HK entries are mapped `HKEX:522` →
  `HK.00522` for the lookup. IPO/HKIPO masters stay alphabetical.
  Order is cosmetic — `_load_seen` reads a set; `_persist_seen` still writes
  alphabetically mid-run and the pruners preserve order. Master / seen-set
  writes go through `_atomic_write_lines` (temp file + `os.replace`; the ETF
  leaders master likewise) so a watchdog SIGTERM never leaves a truncated
  master. **US Longs + Repeat files are written right after the Longs loop**,
  before the Leaders / Shorts / RS screens — a later Finviz outage that runs
  into the watchdog must not cost them (→ decisions 2026-11-12).
- **SMA50 prune + EMA20 first-break list (US master)** run at the top of
  every us-eod, before the master is loaded (`main._run_us_master_lists`,
  one shared 6mo fetch, each step independently soft). Details live in
  `.claude/rules/master-lists.md` (path-scoped to `sma50_prune.py` /
  `ema20_break.py`). The parts that must hold everywhere: the prune backs
  the master up as `.bak.<stamp>` first; missing, short-history and
  **stale series are KEPT** (the confirmed-delisting rule is the one
  removal for missing data); EMA20 never touches the master.
- **EOD Repeat (US):** tickers the master would drop that still fired an
  _event_ Longs group today are collected by `_collect_repeats` **before**
  the first `_dedup_seen` (which mutates `us_seen`) and written to
  `<date>_Repeat.txt`. It reads each group's tickers from **before** the
  within-Longs priority dedup: `new_high_52w` ranks 3rd and is not a repeat
  key, so the exclusive sets would hide an old name that re-fired while at
  a 52-week high (→ decisions 2026-12-19). Read-only w.r.t. the master — no write-back, and each
  group's own `.txt` keeps its "new names only" meaning. Config `[eod_repeat]`
  (`keys` = the 5 event groups incl. `the_setup`; `new_high_52w`/Leaders deliberately excluded as
  persistent states). Futu/TV mappings ship commented out (groups must be
  hand-created), so sync is a no-op until you enable them.
- **Cleanup** (`cleanup_old_outputs`) is driven by an explicit regex rule table
  (`_RETENTION_RULES`, not globs) and soft-fails; **never touches** the
  `eod_seen_*.txt` masters, `ntfy_last_seen.txt`, `edgar_cache/`, logs, or
  any undated file. The pruners' `eod_seen_<MKT>.txt.bak.<stamp>` backups
  age out after 2 days.
- **HK data-day rule:** only the 20:00 HKT slot uses today's close; earlier runs
  trim today's incomplete bar (and skip the conditional HSI-trigger RS group).
  Weekends map to the previous Friday (`hk_effective_data_day`): Friday's close
  is settled, so weekend reruns fetch Friday's cloud metrics/RS CSVs at full
  coverage, don't trim, and don't skip the HSI-trigger group. Weekday holidays
  have no calendar — they 404 into the yfinance fallback as before.
- **Morning-gap trend gate uses the live price:** `_filter_sma_trend` compares
  the pre-market print (US negative offsets) or `last_price` (US positive
  offsets, all HK) against SMA50/SMA200 — **not** the previous close. The
  averages themselves still come from `_trim_today`-trimmed completed bars;
  only the comparison basis moved (`sma_use_live_price = false` restores the
  old basis). `sma_bypass_gap_percent` (`[morning_gap]` US /
  `[hk_morning_gap]` HK) waives **SMA50 only** for big gappers — SMA200 is
  never waived. **Recent IPOs** (< 200 completed bars, ≥ 50) skip SMA200 and
  gate on SMA50 alone, which then can NOT be waived by the gap bypass (it is
  the only floor); < 50 bars → dropped (→ decisions 2026-10-21).
  **Every scan's ADR% floor is 4.0** (→ decisions 2026-12-07): `[settings]`,
  `[morning_gap]`, `[hk_settings]` (HK Longs / IPO / morning-gap),
  `[hk_shorts]`, and the code-side fallbacks for an unset key. The ETF
  leaders master is 4.0 too since 2026-12-19 (`[etf_rs.leaders]`, also its
  retention floor; → decisions 2026-12-19). **The one exception is
  the big-gap ADR% bypass**: gap ≥
  `adr_bypass_gap_percent` → floor drops from `min_adr_percent` to
  `adr_bypass_min_percent` (10% → 3.5; 3.0 before 2026-12-07). It is on in
  four places: US and HK morning-gap (`[morning_gap]`, `[hk_morning_gap]`
  — HK since 2026-12-07) and, at EOD, US Longs
  `the_setup` + `earnings_gap` only (per-group `[[longs]]` keys; gap =
  latest completed daily bar's Open vs prior Close, `_daily_gaps`; →
  decisions 2026-08-27). `the_setup` requires gap ≥ 10%, so its effective
  floor is 3.5. Every other EOD ADR% call (other Longs groups, Leaders, RS,
  Shorts) has no bypass path at all. **Big-gap dollar-volume bypass** (US
  morning-gap only, every offset): gap ≥ `dollar_volume_bypass_gap_percent`
  (10) → the floor drops from `min_dollar_volume` ($100M) to
  `dollar_volume_bypass_min` ($20M); same shape as the ADR% knob
  (gap_percent 0 / keys unset = off, min 0 = waived).
  `_filter_dollar_volume_from_data` takes the gap args from
  `run_morning_gap` alone — EOD and HK call sites pass none (→ decisions
  2026-12-10). **Pre-market volume
  gate** (US negative offsets only, `_filter_pre_market_volume`,
  `[morning_gap].min_pre_volume_ratio` = 0.05, 0 = off): Futu `pre_volume`
  (carried on `GapQuote.pre_volume`) must be ≥ ratio × 20d avg volume (→
  decisions 2026-09-11). Runs after the 20d avg-volume gate on the same
  yfinance frame; a quote without `pre_volume` is kept. Big-gap bypass
  `pre_volume_bypass_gap_percent` = 10 / `pre_volume_bypass_ratio` = 0.02
  (same shape as the ADR% knob; gap_percent 0 = off, ratio 0 = waived; →
  decisions 2026-10-23). Consequence, and it is intended: the gate drifts
  intraday, but each scan writes its own per-offset `.txt` (not cumulative,
  and morning-gap never touches `eod_seen_*`), so drift only affects the
  one-time ntfy/catalyst gate (`morning_gap_seen_{pre,post}_<date>.txt`),
  not what's written. That seen file is written **after** the ntfy push and
  only when it went out (`_morning_gap_classify(persist=False)` →
  `notify_morning_gap` → `_morning_gap_mark_seen`): a failed POST leaves the
  names fresh for the next scan, and the catalyst spawn waits with it. Spec:
  `docs/superpowers/specs/2026-08-13-morning-gap-live-price-trend-gate-design.md`.
  **Discovery gap floor is 3%** (→ decisions 2026-12-25) at all three places (US pre-market
  `min_gap_percent_pre`, US post-open `min_gap_percent`, HK post-open
  `[hk_morning_gap].min_gap_percent`; code-side fallback 3.0). **Post-open
  cumulative-volume gate is paced, not a full day** (→ decisions 2026-12-18):
  Futu RTH `volume` ≥ 20d avg × `_cumulative_volume_ratio` = `cumulative_volume_pace`
  (2.0, both markets) × offset ÷ session minutes (US 390, HK 330; capped at
  1.0) — 2.6% at US +5, 15.4% at +30. Key unset = the old 100% rule, 0 = off.
  The US yfinance 1m fallback takes the same ratio. "Post-open" (盘后 in
  `config.toml`) means after the opening bell, never after-hours.
  **US post-open scans start at +1 / +2 min** (`scan_offsets`, → decisions
  2026-12-18), so a run is matched to the **latest slot at or before the
  clock** (`_match_scan_offset`), not the nearest one — the clock is read
  ~25s after the fire, and nearest would hand a late +1 scan to +2. Adding
  or removing an offset means editing three things together: `scan_offsets`,
  the plist (repo copy **and** the installed one, then reload) and
  `US_GAP_SLOTS` in `schedule_morning_gap_wakes.py` (tests check all three).
  **HK scans at +1 / +2 / +5 / +10 / +15 / +20 / +30** since 2026-12-23
  (`[hk_morning_gap].scan_offsets`, 09:31–10:00 HKT; → decisions 2026-12-23)
  under the same three-places rule (`HK_GAP_SLOTS`, the hk-morning-gap plist).
  **Daily bars are cached per day** (`gap_bars_cache.py`, both markets,
  `cache_daily_bars = true`; → decisions 2026-12-18): every daily-bar gate
  reads completed sessions only, so a ticker is downloaded from Yahoo once a
  day into `state/gap_daily_bars_{US,HK}_<date>.pkl` and later scans fetch
  only unseen names. Must hold: **nothing live is cached** (price / volume
  stay Futu, every scan); today's partial bar is never stored; a ticker whose
  last completed bar lacks Close / Volume or lags its peers is used but **not**
  cached (re-downloaded next scan); the frame keeps the batch shape — a
  (ticker, field) MultiIndex with all-NaN columns for a name without bars.
  `run_morning_gap` / `run_hk_morning_gap` cache only when given `cache_dir`
  (tests pass none, so they never write under `output/`).
- **Report** — daily LLM generation is OFF (→ decisions 2026-09-17); wiring
  and evidence-prefetch details live in `report/CLAUDE.md`.
- **Catalyst report (pre-market)** — currently OFF
  (`[morning_gap_catalyst].enabled = false`, 2026-09-17) — is a **detached subprocess** spawned
  from the morning-gap path; it MUST NOT block the morning-gap process.
  Always uses DeepSeek + Tavily regardless of `[report] backend`. Reads
  only the JSON snapshot sidecar — MUST NOT call Futu / yfinance. Output:
  `output/Reports/PreMarket/<date>_us_premarket.html`, re-rendered across the
  pre-market scans (-20/-10/-5) whenever one finds fresh tickers. The
  append-across-scans source is the markdown accumulator
  `output/state/premarket_catalyst_<date>.md` (internal state, 2-day
  cleanup) — do not write `.md` under `Reports/`.

## RS gating

Percentile tables are computed daily on **GitHub Actions** and published as CSVs;
the local pipeline only fetches them. US: `data/us_rs_12m/` (12M, vs SPY) +
`data/us_rs_3m/` (3M), one job, one ~18mo download (→ decisions 2026-11-14). HK: `data/hk_rs/` (12M+3M, vs HSI). Thresholds: the
event groups' 12M tier is **85** in both markets (US Longs `[settings].min_rs_percentile_longs`,
HK `[hk_settings].min_rs_percentile_longs`; → decisions 2026-12-18), 3M tiers 90 in both markets (Leaders / conditional RS / Shorts /
IPO ≥ 64 rows; US `[settings].min_rs_percentile_3m`, HK
`[hk_settings].min_rs_percentile_longs_3m` + `[hk_shorts].min_rs_percentile_3m`;
the code-side fallback when a key is unset is 90; → decisions 2026-10-02);
set 0 to disable a tier. The HK metrics frame is also cloud-published
(`data/hk_metrics/`, same workflow) and fetched locally via
`hk_metrics.build_hk_metrics_cloud`, so discovery runs on the full universe
on the happy path; a cloud miss falls back to the local (throttle-prone)
k-line fetch.

- Event groups gate on 12M only: US Longs 6 组 (per-group `min_rs_percentile`
  override, `_longs_rs_threshold`; `the_setup` = 0 → no RS gate); HK EarningsGap/HighVolume/GapUp
  (per-group wiring in `run_hk_eod`, mirrors US). US Leaders / conditional RS /
  Shorts are structurally 12M+3M double-gated; config.toml sets their 12M keys
  to 0 so they currently gate on 3M only. 12M keys: `min_rs_percentile`
  (Leaders, defaults 0) and `min_rs_percentile_rs` / `_shorts` — the latter two
  default to `min_rs_percentile_longs` when **unset**, so deleting the key
  re-enables the 12M tier at the Longs threshold; keep them explicitly 0 to stay off. Effective
  3M-only likewise for HK Leaders + conditional RS, and HK Shorts
  (`[hk_shorts].min_rs_percentile_3m`, defaults to
  `min_rs_percentile_longs_3m`; applied as a universe pre-filter before the
  yfinance batch in `filter_hk_shorts`). The 12M∩3M double gate is thus
  currently nowhere active (all knobs remain independently tunable).
- Not gated: Morning Gap. IPO: conditional 3M only (≥ 64-day history).
  **An IPO below 64 rows has no RS at all**, so both ladders carry a
  direction gate instead: `perf_4w > ipo_min_perf_4w` (strict;
  `drops['perf_4w']`; key in `[hk_settings]` for HK, `[settings]` for US;
  both 20.0; → decisions 2026-09-29). Key unset = gate off. **The two
  ladders differ below 21 rows** (→ decisions 2026-12-24). HK needs 20 rows
  and **drops** a NaN `perf_4w` (exactly 20 rows; re-evaluated at 21):
  keeping it would let every IPO through ungated on its first eligible
  day. The US ladder has no minimum history: the floors are judged on the
  bars so far (a NaN metric drops), the direction gate starts at 21 rows,
  and a listing can be emitted on its first day — that is the point, do
  not align it back to HK.
- **US IPO pool** (`main._us_ipo_kept`, `[us_ipo]`; → decisions
  2026-12-24): the union of Futu listing dates within 365 days
  (`futu_sync.discover_us_recent_listings` — the leg that has a listing on
  day one; needs OpenD), a Finviz `ipodate_prevyear` screen, and the
  long-side `ipo_drops`. The "in the 12M RS table → not an IPO" guard is
  for `ipo_drops` alone. A first-day bar is built from the Futu snapshot
  only when Yahoo has no bar at all, the listing date is
  `expected_session()` and the US market is closed; during market hours
  today's partial bar is trimmed instead. A candidate whose last bar is
  more than one session behind `expected_session()` is dropped as no
  longer trading (`us_ipo.stale_cutoff`, `drops['stale']`) — one session of
  slack on purpose, Yahoo lags the latest bar (→ decisions 2026-12-25).
  The step is soft — any failure
  returns no names, never an exception.
- **Do NOT make fetch failure hard-fail:** walk back ≤ 3 days of stale cache, then
  pass through (no gate) with a warning. Tickers **missing** from the table are
  KEPT, not dropped.
- **US 12M table is our own** (`us_rs_12m.py`, formula = Fred6725's
  `rs_ranking.py`, verified equal to 2 dp on the same session). Three
  things differ from upstream on purpose and must stay: stocks are aligned
  to SPY's calendar **by date**, not tail position; the universe is the
  nasdaqtrader list filtered by **security name** (`is_common_equity` — no
  per-ticker Yahoo `.info`); and the cloud job **publishes nothing** (3M
  included) unless SPY's last bar is `expected_session()` and ≤ 10% of the
  universe still lacks that bar after one re-fetch. The download uses a
  relative `period` — never `end=today` (exclusive, drops the day's close).
  The file is named by run date; the `Session` column is the data day.
- **12M table freshness** (`rs_rating._wait_for_fresh_table`): the table's
  `Session` column (`table_data_session`) is compared with the latest US
  session whose close has passed per the **NYSE calendar**
  (`us_rs_12m.expected_session`, the cloud job's own publish criterion) —
  never with Yahoo closes, which can lag together with the cloud job
  (→ decisions 2026-11-17). `_download_csv` serves today's file or walks
  back ≤ 3 days (a 404 is not retried), so a late or failed cloud job shows
  up as an older `Session`. Behind the expected session → re-fetch every
  5 min for ≤ 120 min, then gate on the stale table with a WARNING and do
  **not** cache it as `rs_rating_<today>.csv` (a rerun re-fetches). No
  Session column (a cached rs-log file) or the calendar raising → check
  skipped, old behavior (use + cache).
  **The `run_eod.sh` watchdog (`EOD_TIMEOUT`, 9000s) must stay
  above this 120-min wait plus a full run** (a test enforces wait + 30 min)
  and logs an `[ERROR] [watchdog]` line when it fires; change
  `_STALE_MAX_WAIT_SEC`, `EOD_TIMEOUT` and the trigger's US re-run budget
  together (→ decisions 2026-10-27, 2026-11-17). Both EOD wrappers run the
  scan through `scripts/lib/eod_watchdog.sh` (`run_with_watchdog`), and a
  kill also pushes a high-priority ntfy — the launchd log is truncated by
  the next day's run, so the log line alone is not a record
  (→ decisions 2026-11-28).
- **US short setups** (`us_short_setups.py`; → decisions 2026-12-16): computed
  in the US RS cloud job from the same klines (hence its `include_ohlcv=True`,
  re-fetch included), published to `data/us_short_setups/`, zero-hit days too.
  It runs after both RS tables are written and **must never fail that job**.
  The local step (`run_us_short_setups`, end of us-eod, soft) accepts only a
  file whose `# session=` equals `expected_session()` — **no stale fallback**,
  unlike the RS tables: yesterday's break is not today's signal. Output
  `<date>_{WedgeDropSetup,WedgeDrop,EMACrossback}.txt` (Setup = near EMA20,
  not broken yet; a name moves to WedgeDrop on the break) is ordered by extension
  above EMA20 (the only feature with an edge in the backtest) and, like
  Shorts, excluded from all dedup. Thresholds are read cloud-side: a config
  change needs a push. Market cap is checked locally via Futu; unknown = kept.
- **RS-line trend + `rs-line-audit` + daily strongest-RS snapshot:**
  details in `.claude/rules/rs-line.md` (path-scoped to `rs_line.py` /
  `rs_line_audit.py`). The parts that must hold everywhere: EOD only
  *annotates* (no `.txt` / dedup effect, columns computed cloud-side);
  **pruning the master stays manual** — the audit chained at the end of
  `run_eod.sh` / `run_hk_eod.sh` runs with `--dry-run`, which is
  load-bearing (no prompt, no prune, no backup).
## ETF RS ranking

Rules for `etf_rs.py` / `etf_holdings_rs.py` / `etf_rs_leaders.py` /
`etf_rs_chart.py`, the Pages build and their tests live in
`.claude/rules/etf-rs.md` (path-scoped: it loads when you touch those
files). The step is a soft side-step at the end of us-eod (`--mode etf-rs`
alone); its two undated outputs (`output/Reports/ETF/etf_rs_trend.html`,
`output/TV/US/ETF_rs_leaders.txt`) are the exceptions to "dated files only"
and must never be aged out.

## yfinance frames and batches

Rules for frame shapes, throttled batches and the k-line recovery pass live
in `.claude/rules/yfinance.md` (path-scoped: it loads when you touch a
`.py` file). The part that must hold everywhere: **test fakes must mimic
the runtime shape** (flat frame for ONE ticker) — a MultiIndex-only fake
keeps a broken single-ticker path green.

## Scheduling (launchd, HKT)

- US EOD Tue-Sat 10:00 (→ decisions 2026-11-14); HK EOD Mon-Fri 20:00; morning-gap modes fire many entries
  and **self-validate their window, clean-exiting outside it — do not add a hard
  error path** (missed wakes are silent by design). The window is checked
  once **before** the network gate (`_morning_gap_in_window`) and again in
  the run path after it: an out-of-window fire exits in < 1s instead of
  paying the 20s settle — or, offline, the 300s wait plus a false
  "scan skipped" ntfy. The network gate probes only the hosts the mode uses
  (`_network_gate_hosts`: morning-gap = Yahoo; hk-eod = GitHub raw + Yahoo;
  us-eod adds finviz.com). **A closed market is the same clean exit**
  (`_morning_gap_closed_today`, in-window fires only, before the gate and
  again after it; `skip_closed_days`, → decisions 2026-12-25): US = the
  local NYSE calendar, HK = Futu's trading calendar
  (`futu_sync.market_open_on_futu`). **Unknown means scan** — Futu returns
  RET_OK and an empty list for dates it has no calendar for (next year,
  until it loads), so a missing day counts as closed only when the same
  answer lists a later trading day. Never turn "unknown" into an exit.
- Every scheduled job holds a `caffeinate -i -s` assertion. Do not remove it.
- **Scheduled jobs set their own proxy** (→ decisions 2026-12-29): launchd
  inherits no `HTTP(S)_PROXY`, so the five network wrappers source
  `scripts/lib/proxy_env.sh` (`use_local_proxy`) and export it **only when
  the port is listening** — a closed proxy must leave the run direct, never
  fail it. The network gate probes through the same proxy
  (`net_ready._env_proxy`); a new wrapper that skips the helper runs direct.
- Keep every Finviz Screener call inside `run_screener`.
- **The ntfy topic is not in git** (public repo): `NTFY_TOPIC` in `.env`,
  resolved by `notify._topic` and read by the ntfy shell scripts (the
  subscriber, the RS trigger, and the EOD watchdog via the wrappers' `.env`);
  `config.toml` keeps `ntfy_topic = ""`. Never commit a real topic
  (→ decisions 2026-11-12).

The launchd / pmset wake, Finviz and Futu rules live in
`.claude/rules/{scheduling,finviz,futu}.md` (path-scoped: they load when you
touch the matching files).
