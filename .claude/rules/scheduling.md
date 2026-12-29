---
paths:
  - "scripts/**"
  - "power.py"
  - "net_ready.py"
  - "tests/test_schedule_wakes.py"
  - "tests/test_trigger_rs_workflow.py"
  - "tests/test_net_ready.py"
---

# Scheduling: pmset wakes, caffeinate, RS workflow trigger

Loaded only when working with the files above (moved out of the root
`CLAUDE.md` on 2026-11-04). Incident history: `docs/decisions.md`. The morning-gap
window rule and the caffeinate prohibition stay in the root file.

- pmset wake keyword is **`wakeorpoweron`** on macOS 26+ (`wakepoweron` no longer
  parses). US EOD uses mode `us-eod` not `eod` (HK bar is incomplete at 10:00 HKT).
- **The schedule assumes AC power; every scheduled job holds a `caffeinate
  -i -s` assertion** (`run_eod.sh` / `run_hk_eod.sh` / `trigger_rs_workflow.sh`
  source `scripts/lib/hold_awake.sh` → `caffeinate -i -s -w $$ &`;
  `run_morning_gap.sh` / `run_hk_morning_gap.sh` `exec caffeinate -i -s uv
  run …`; the detached catalyst subprocess prepends its own
  `/usr/bin/caffeinate -i -s`, `main._CAFFEINATE_BIN`). Do not remove. `-i`
  works on battery, `-s` is AC-only; a lid-close by the user still sleeps
  the Mac (→ decisions 2026-10-17). **Battery + lid open is healthy;
  battery + lid closed runs nothing** — the pmset wake is a 5–19s DarkWake
  that ignores the assertion, and a job launched inside one is frozen until
  the lid opens (→ decisions 2026-11-19). Belt-and-suspenders: EOD/in-window
  morning-gap runs call `main._alert_if_on_battery` (`power.py`), which
  pushes only when (a) the run was frozen ≥ 3 min by system sleep since
  process start (`asleep_seconds` delta ≥ `_STALL_ALERT_SEC`; per run,
  default priority, any power source) or (b) it is on battery below
  `_LOW_BATTERY_PERCENT` = 20 (high, once per HKT day,
  `state/on_battery_alerted_<date>.txt`, 2-day cleanup) — a plain battery
  run stays silent, do not bring the blanket push back; the conditional
  RS group retries network errors (`_retry_on_network_error`: wait for
  finviz reachable ≤ 180s, 3 attempts; non-network errors propagate); and
  the trigger script polls `gh run view` status/conclusion for up to ~20 min
  before alerting — `completed`+non-success → "failed", never confirmed →
  "unconfirmed" (default priority, exit 2). A **failed** run is
  re-dispatched 15 min apart, up to 5 times for US / 3 for HK
  (`RERUN_TRIES` / `RERUN_GAP`; → decisions 2026-11-17): one push at the
  first failure, one with the outcome ("recovered", default priority, or
  "failed after N attempts"). The budget is sized so the last re-run still
  ends inside us-eod's 120-min freshness wait / before hk-eod — change the
  US one together with `_STALE_MAX_WAIT_SEC`. An unconfirmed run is never
  re-dispatched.
  `TRIGGER_*` env overrides exist
  only for `tests/test_trigger_rs_workflow.py`. The US morning-gap plist
  runs `run_morning_gap.sh` (log rotated daily like the other wrappers).
- **Proxy for scheduled jobs** (→ decisions 2026-12-29): `run_eod.sh` /
  `run_hk_eod.sh` / `run_morning_gap.sh` / `run_hk_morning_gap.sh` /
  `trigger_rs_workflow.sh` source `scripts/lib/proxy_env.sh` and call
  `use_local_proxy` after the log redirect and before the job
  (`tests/test_proxy_env.py` checks all five). It exports `HTTP(S)_PROXY`
  in both cases plus `NO_PROXY` for loopback, **only when the port accepts
  a connection**; otherwise one `[WARNING] [proxy]` line and the run goes
  direct as before. Value: `SCANNER_PROXY` from the environment, else the
  `SCANNER_PROXY=` line of `.env` (read by the helper — the morning-gap
  wrappers load no `.env`), else `http://127.0.0.1:7897`; empty = off. The
  URL may carry credentials, so only host:port is ever logged. Silent on
  success (most fires are out-of-window no-ops); the gate logs
  `[net-ready] Probing through proxy …` for runs that get that far.
  `net_ready._host_reachable` follows the environment's proxy: CONNECT,
  then on 443 a TLS handshake through the tunnel — Clash answers CONNECT
  with 200 before it dials out, so the 200 alone proves nothing. It reads
  the environment only (`getproxies_environment`), not the macOS system
  proxy, which yfinance / httpx do not follow either. Not proxied: Futu
  OpenD (raw TCP) and the ntfy subscriber (long-lived, works direct).
  A manual run from a shell that already has proxy variables is unchanged.
- **RS workflow self-trigger:** GH Actions' scheduled cron is unreliable
  (delayed hours, sometimes skipped; → decisions 2026-06-16). Launchd
  dispatches the workflow via `gh workflow run` 75 min before EOD:
  `us-rs-3m-trigger` (Tue-Sat 08:45) and `hk-rs-trigger` (Mon-Fri 18:45) →
  `scripts/trigger_rs_workflow.sh`. The GH-side cron is kept as
  belt-and-suspenders; the workflow's commit step is idempotent (`git diff
  --staged --quiet → exit 0`) so a double-fire is harmless. Failures ntfy via
  the morning-gap topic. Each trigger has a pmset wake 1 min before it
  (08:44 Tue-Sat / 18:44 Mon-Fri, seeded weekly by
  `schedule_morning_gap_wakes.py` with the morning-gap wakes) and the script
  retries the dispatch ~5 min (→ decisions 2026-10-15). Every other launchd
  slot gets the same 1-min-lead wake (Mon-Fri): one per US / HK morning-gap
  slot (`US_GAP_SLOTS` / `HK_GAP_SLOTS` — `pmset sleep 1` re-sleeps an idle
  Mac within a minute and caffeinate only holds during a scan, so one wake
  covers one slot; the 20:59 / 21:59 11-min-lead wakes stay) and 19:59 for
  hk-eod (→ decisions 2026-10-16). `tests/test_schedule_wakes.py` reads the
  plists and fails when a slot has no wake — edit the slot lists together
  with the plists. The US +1 / +2 slots (21:31 / 21:32, 22:31 / 22:32 HKT,
  since 2026-12-18) run back to back with one launchd label: a +1 scan that
  takes over a minute costs the +2 fire (launchd does not start a second
  instance), by design no error. HK has the same pair at 09:31 / 09:32
  since 2026-12-23 (slots 09:31 / 09:32 / 09:35 / 09:40 / 09:45 / 09:50 /
  10:00). A changed slot list reaches `pmset` only when the wake script
  runs again (weekly LaunchDaemon, boot, or by hand with sudo); wakes
  already queued for a removed slot fire once and expire.
