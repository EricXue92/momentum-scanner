#!/usr/bin/env bash
# Sourced by the EOD launchd wrappers (run_eod.sh / run_hk_eod.sh).
#
#   run_with_watchdog <mode> <timeout-sec> <command...>
#
# Runs the command under a hard wall-clock cap and leaves its exit status in
# EOD_STATUS (143 = SIGTERM from the watchdog, 137 = SIGKILL after the grace).
# macOS ships no `timeout`, so `set -m` puts the backgrounded job in its own
# process group; when the cap passes, the watchdog logs one
# `[ERROR] [watchdog]` line and sends SIGTERM (escalating to SIGKILL after
# EOD_WATCHDOG_KILL_GRACE, 15s) to the whole group, so uv's python grandchild
# dies with its parent instead of leaking.
#
# A kill also pushes a high-priority ntfy. 2026-11-26: hk-eod hung on a
# half-dead OpenD and was killed at 2700s; the log line was the only trace
# and the next day's run truncated it — a day with no output and no alert.
# The push is sent from the wrapper after the job is reaped (not from the
# watchdog subshell, which the wrapper kills), and is soft: no topic or a
# failed POST only logs. NTFY_TOPIC comes from the environment — the
# wrappers source .env before calling this; the topic is never in git.
#
# EOD_WATCHDOG_* overrides exist for the test suite (fake curl, short grace).

_eod_watchdog_ts() { date '+%Y-%m-%d %H:%M:%S'; }

_eod_watchdog_alert() {
    local mode="$1" timeout="$2"
    local curl="${EOD_WATCHDOG_CURL:-/usr/bin/curl}"
    local topic="${NTFY_TOPIC:-}"
    local title="$mode killed by watchdog"
    local body="$mode ran past its $((timeout / 60)) min cap (EOD_TIMEOUT=${timeout}s) and was terminated — today's lists may be missing or partial. Check the launchd log today: the next day's run truncates it."
    if [[ -z "$topic" ]]; then
        echo "$(_eod_watchdog_ts) [WARNING] [watchdog] NTFY_TOPIC not set (.env) — alert not sent: $title"
        return 0
    fi
    if "$curl" -fsS -m 10 --retry 2 \
        -H "Title: $title" \
        -H "Priority: high" \
        -d "$body" \
        "https://ntfy.sh/$topic" >/dev/null 2>&1; then
        echo "$(_eod_watchdog_ts) [INFO] [watchdog] pushed: $title"
    else
        echo "$(_eod_watchdog_ts) [WARNING] [watchdog] ntfy push failed: $title"
    fi
    return 0
}

run_with_watchdog() {
    local mode="$1" timeout="$2"
    shift 2
    local grace="${EOD_WATCHDOG_KILL_GRACE:-15}"
    local errexit=0
    [[ $- == *e* ]] && errexit=1
    # Empty = the watchdog did not fire; it writes a byte when it does.
    local flag
    flag=$(mktemp "${TMPDIR:-/tmp}/eod_watchdog.XXXXXX")

    set +e
    set -m
    "$@" &
    local pid=$!
    set +m
    ( sleep "$timeout" \
        && echo "$(_eod_watchdog_ts) [ERROR] [watchdog] $mode exceeded EOD_TIMEOUT=${timeout}s — sending SIGTERM to process group $pid" \
        && echo fired > "$flag" \
        && kill -TERM "-$pid" 2>/dev/null \
        && sleep "$grace" && kill -KILL "-$pid" 2>/dev/null ) &
    local watchdog=$!
    wait "$pid"
    EOD_STATUS=$?
    kill "$watchdog" 2>/dev/null
    wait "$watchdog" 2>/dev/null

    if [[ -s "$flag" ]]; then
        _eod_watchdog_alert "$mode" "$timeout"
    fi
    rm -f "$flag"
    if (( errexit )); then
        set -e
    fi
    return 0
}
