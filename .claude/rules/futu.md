---
paths:
  - "futu_sync.py"
  - "main.py"
  - "hk_eod.py"
  - "net_ready.py"
  - "notify.py"
  - "tv_sync.py"
  - "tests/test_notify_opend_down.py"
---

# Futu sync

Loaded only when working with the files above (moved out of the root
`CLAUDE.md` on 2026-11-04). Incident history: `docs/decisions.md`.

**Currently OFF** (`[futu].sync_watchlists = false`, → decisions 2026-12-19):
`_futu_sync` returns before any group write, every market and mode. The switch
is its own key on purpose — `[futu].enabled` also gates Futu *data* paths
(market caps, US listing dates for the IPO pool, the US post-open volume
snapshot — morning-gap discovery does not read it), and `[futu.groups]` must stay mapped
because the Longs `.txt` file stems are read from it. Key unset = sync on.

Soft side-effect — logs a warning on failure, never raises. No-op when disabled /
unmapped / empty tickers (an empty `.txt` must not wipe the existing group).
Diff-based (one DEL + one ADD max). Append-only groups skip DEL and accumulate.
Ticker format: US `AAPL`→`US.AAPL`, HK `522`→`HK.00522` (5-digit). The 18 custom
groups must be created by hand in the client (API can't create groups).

**Gotchas (do not regress):**

- TCP probe `_opend_reachable` (1.5s) before `OpenQuoteContext` — without it the
  SDK retries forever on `ECONNREFUSED`. **Do not remove.**
- **OpenD-down ntfy** (`main._alert_if_opend_down` → `notify.notify_opend_down`):
  every Futu consumer soft-fails, so a dead OpenD would otherwise leave only
  WARNINGs while scans come back empty (→ decisions 2026-09-28). One probe
  at the top of us-eod / hk-eod and of each **in-window** morning-gap scan
  (out-of-window fires stay silent); high-priority push **once per HKT day**
  across all modes (`state/opend_down_alerted_<date>.txt`, written only after
  a successful POST so a failed push retries on the next scan; 2-day cleanup).
  Alert only — it never changes the run.
- `get_market_snapshot` has no `change_rate` — derive from `(last_price -
prev_close_price) / prev_close_price`. `pre_/after_change_rate` do exist.
- `suspension` is a string (`"N/A"`), not bool — use bool `delisting` instead.
- `request_trading_days` answers RET_OK with an **empty list** for dates it
  has no calendar for (every 2027 date on 2026-12-25) — the same answer a
  one-day query gives for a holiday. `market_open_on_futu` therefore asks
  for `day … day + 14` and returns `None` (unknown) unless a trading day
  on or after `day` is listed; the morning-gap holiday guard scans on
  `None` (→ decisions 2026-12-25).
- `discover_us_recent_listings` (US IPO pool, → decisions 2026-12-24) reads
  `listing_date` from `get_stock_basicinfo` — a `YYYY-MM-DD` string, and
  `1970-01-01` for names Futu has no date for (the age window drops them).
  It skips codes with a `.` after `US.` (units, share classes: Yahoo spells
  them differently) and returns `None` on any failure; the IPO step then
  runs on the Finviz leg alone. A failed snapshot batch is retried once
  first (as `get_market_caps_futu`): losing the leg to one transient error
  would push a first-day listing to the next day.
- HK long-side data fetch hard-depends on OpenD (Futu _sync_ being soft-fail does
  not make the _fetch_ soft).
  Market caps are the partial exception (→ decisions 2026-11-12):
  `get_market_caps_futu` retries a failed snapshot batch once, and on the
  cloud-metrics path `hk_eod._yf_caps_fallback` asks yfinance for the names
  at the price / dollar-volume floors; no caps at all → an ERROR saying
  every Longs group and the IPO list will be empty.

## TradingView sync (`tv_sync.py`)

On for **one list only** since 2026-12-19 (→ decisions 2026-12-19):
`[tv_sync].only_lists = ["🔥GappersToday"]` is an allowlist checked in
`_tv_sync` — keep it. `[tv_sync.lists]` still maps `Leaders`, `IPO` and the
rest (a test needs every Longs key mapped), and the user's TradingView
account has hand-kept lists with those very names; without the allowlist
`enabled = true` would append scan output to them.

- `🔥GappersToday` = US morning-gap (pre-market + post-open) **and, since
  2026-12-23, HK morning-gap** (→ decisions 2026-12-23). It is **not** in
  `append_only_lists`: each market's path syncs `_morning_gap_day_tickers`
  (union of that market's scan files of the day — `<date>_MorningGap*.txt`,
  or `<date>_HKMorningGap*.txt` with `hk=True` — plus the current scan), so
  the list is one market's whole session and **the two markets replace each
  other**: the HK morning's first hit drops last night's US names, the US
  evening's first hit drops the morning's HK names; a session with no hits
  leaves the list alone. Do not merge the two unions — "latest session
  only" is the user's choice. Passing the single scan instead would drop
  the pre-market names at +1.
- **ETF sections** (`[tv_sync].etf_section_lists = ["🔥GappersToday"]`, →
  decisions 2026-12-30): a TV section is a `###NAME` entry in the list's
  symbols array, so a sectioned list is an **ordered** write —
  `_tv_sync(…, output_dir)` builds the layout (`_tv_etf_layout` →
  `etf_sections.layout_for`) and `sync_to_tv(layout=)` compares it with the
  list as it reads now (headers verbatim, symbols bare) and, when they
  differ, sends the whole array in one `POST …/replace/?unsafe=true`.
  Unchanged → no request. A refused replace falls through to the
  unordered diff: it may cost the sections, never the names, and is not a
  sync failure. Only the morning-gap path passes `output_dir`; HK sessions
  get the flat sorted layout (which also clears the US headers), and a
  layout exception means the old unordered sync. Append-only lists ignore
  a layout. Rules of the grouping itself: `.claude/rules/etf-rs.md`.
- `sync_to_tv` diffs on the **bare** symbol (`_bare`): TV stores
  `NASDAQ:MU`, the scanner sends `MU`. A plain set diff makes a replacing
  sync empty and refill the list every scan.
- `run_morning_gap.sh` loads no `.env`, so the scheduled path can only
  authenticate from `~/.config/momentum-scanner/tv_cookie.json`.
- **The sync runs after the ntfy push, never before it**
  (`_tv_sync_morning_gap`, both markets): the push is the time-critical one
  and must not wait on TV's API. It runs on every in-window scan, fresh
  names or not, so the next scan repairs a sync that failed. The failure
  alert is once per day **and market** (`tv_sync_failed_alerted_<date>.txt`
  US, `..._alerted_HK_<date>.txt` HK): the HK morning and the US evening
  share an HKT date, and one marker would let a morning blip swallow the
  evening's expired-cookie alert.
- **A failed sync is retried once (3s), then alerts**: `notify_tv_sync_failed`,
  high priority, once per day (`state/tv_sync_failed_alerted_<date>.txt`,
  written after a successful POST, 2-day cleanup), reason from
  `tv_sync.last_failure`. Soft-fail alone left an expired cookie as a WARNING
  in a log nobody watches. **An expired cookie is not a 401** — TV answers
  the list index with 200 and no lists; `sync_to_tv` reports that as a
  cookie problem, not as "list missing".
- **`tv_sync.last_failure` leaves the machine** (it is the ntfy body), so
  it is static text only: every `_fail` whose message carries exception or
  response text passes a separate `public=` (class name / status code).
  httpx quotes the offending header in its errors and that header is the
  cookie — which is also why `_clean_cookie` strips the values and rejects
  inner whitespace / control characters, and why the log goes through
  `_redact`. A new failure branch must follow the same rule.
- TV stores whatever it is sent, unvalidated (a nonsense symbol returns 200
  and sits in the list), so an ADD never fails for one bad ticker.

