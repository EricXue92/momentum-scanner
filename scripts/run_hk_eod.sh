#!/usr/bin/env bash
# Wrapper for the HK EOD launchd job (20:00 HKT, Mon-Fri). Mirrors run_eod.sh
# but writes its own log file (launchd_HK.log) and runs --mode hk-eod so the
# US pipeline is skipped. HK market closes at 16:00 HKT; the 20:00 slot leaves
# 4 hours for k-line data to finalize.
set -euo pipefail

LOG=/Users/xue/momentum-scanner/output/launchd_HK.log
mkdir -p "$(dirname "$LOG")"

if [[ -f "$LOG" && "$(date -r "$LOG" +%Y-%m-%d)" != "$(date +%Y-%m-%d)" ]]; then
    : > "$LOG"
fi

exec >> "$LOG" 2>&1

# Sleep assertion for the life of this wrapper (see scripts/lib/hold_awake.sh).
# shellcheck source=lib/hold_awake.sh
source /Users/xue/momentum-scanner/scripts/lib/hold_awake.sh
hold_awake

# Load secrets from the project's .env (gitignored) — kept for parity with
# run_eod.sh even though HK no longer runs the report step. Launchd does NOT
# inherit the user's interactive shell environment.
ENV_FILE=/Users/xue/momentum-scanner/.env
if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$ENV_FILE"
    set +a
fi

# Route the scan through the local proxy when it is listening (launchd
# inherits no proxy variables; see scripts/lib/proxy_env.sh, 2026-12-29).
# shellcheck source=lib/proxy_env.sh
source /Users/xue/momentum-scanner/scripts/lib/proxy_env.sh
use_local_proxy

UV=/Users/xue/.local/bin/uv
PROJECT=/Users/xue/momentum-scanner

# Hard wall-clock cap — HK pulls ~2,400 tickers from yfinance + Futu snapshots,
# any of which can hang on a half-closed socket (see run_eod.sh comment). HK
# legitimately takes longer than US so the default ceiling is higher. The
# process-group kill, the `[ERROR] [watchdog]` log line and the ntfy push on
# a kill live in scripts/lib/eod_watchdog.sh (sets EOD_STATUS).
EOD_TIMEOUT=${EOD_TIMEOUT:-2700}
# shellcheck source=lib/eod_watchdog.sh
source /Users/xue/momentum-scanner/scripts/lib/eod_watchdog.sh
run_with_watchdog hk-eod "$EOD_TIMEOUT" "$UV" run --directory "$PROJECT" main.py --mode hk-eod

# No CANSLIM report for HK (US-only since 2026-09-09; run
# `main.py --mode report --market hk` by hand if one is ever needed).

# Daily strongest-RS snapshot (output/hk_rs_<date>.txt): the rs-line audit in
# report-only mode. --dry-run is load-bearing — it skips the y/N prompt AND
# guarantees the scheduled run never prunes eod_seen_HK.txt (pruning stays a
# manual, operator-triggered action). Soft side-effect like the report.
set +e
"$UV" run --directory "$PROJECT" main.py --mode rs-line-audit --market hk --dry-run
set -e

exit $EOD_STATUS
