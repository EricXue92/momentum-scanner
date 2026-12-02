"""Tests for scripts/lib/eod_watchdog.sh (`run_with_watchdog`).

Regression: 2026-11-26 the 20:00 hk-eod hung on a half-dead OpenD (port
open, InitConnect timing out) and the wrapper's watchdog killed it at
2700s. The only trace was one `[ERROR] [watchdog]` line in
launchd_HK.log, which the next day's run truncated — a day with no HK
output and no push. A watchdog kill now sends a high-priority ntfy.

The helper is exercised for real via subprocess with a fake `curl`
(EOD_WATCHDOG_CURL), so the shell logic under test is the shipped one.
Output goes to a log file, like the real wrappers (`exec >> "$LOG"`).
"""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts" / "lib" / "eod_watchdog.sh"

_FAKE_CURL = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FAKE_CURL_CALLS"
exit "${FAKE_CURL_EXIT:-0}"
"""

_HARNESS = r"""
set -euo pipefail
exec >> "$HARNESS_LOG" 2>&1
source "$HARNESS_LIB"
mode="$1"; timeout="$2"; shift 2
run_with_watchdog "$mode" "$timeout" "$@"
echo "STATUS=$EOD_STATUS"
case $- in *e*) echo "ERREXIT=on" ;; *) echo "ERREXIT=off" ;; esac
"""


@pytest.fixture
def harness(tmp_path: Path):
    curl = tmp_path / "curl"
    curl.write_text(_FAKE_CURL)
    curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
    curl_calls = tmp_path / "curl_calls.txt"
    log = tmp_path / "wrapper.log"

    def run(mode: str, timeout: int, cmd: list[str], *, topic: str | None = "test-topic",
            curl_exit: int = 0, grace: int = 1):
        env = {k: v for k, v in os.environ.items() if k != "NTFY_TOPIC"}
        env.update(
            HARNESS_LOG=str(log),
            HARNESS_LIB=str(LIB),
            EOD_WATCHDOG_CURL=str(curl),
            EOD_WATCHDOG_KILL_GRACE=str(grace),
            FAKE_CURL_CALLS=str(curl_calls),
            FAKE_CURL_EXIT=str(curl_exit),
        )
        if topic is not None:
            env["NTFY_TOPIC"] = topic
        started = time.monotonic()
        proc = subprocess.run(
            ["/bin/bash", "-c", _HARNESS, "harness", mode, str(timeout), *cmd],
            env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
        elapsed = time.monotonic() - started
        calls = curl_calls.read_text().splitlines() if curl_calls.exists() else []
        return proc, log.read_text(), calls, elapsed

    return run


def test_timeout_kills_the_job_and_pushes_ntfy(harness) -> None:
    proc, log, calls, elapsed = harness("hk-eod", 1, ["/bin/bash", "-c", "sleep 30"])

    assert proc.returncode == 0
    assert elapsed < 15, "the hung job was not killed"
    assert "[ERROR] [watchdog] hk-eod exceeded EOD_TIMEOUT=1s" in log
    assert "STATUS=143" in log  # 128 + SIGTERM
    assert len(calls) == 1
    assert "https://ntfy.sh/test-topic" in calls[0]
    assert "Title: hk-eod killed by watchdog" in calls[0]
    assert "Priority: high" in calls[0]
    assert "[watchdog] pushed" in log


def test_normal_exit_passes_status_through_and_stays_silent(harness) -> None:
    proc, log, calls, elapsed = harness("us-eod", 30, ["/bin/bash", "-c", "exit 3"])

    assert proc.returncode == 0
    assert elapsed < 10, "the wrapper waited on the watchdog timer"
    assert "STATUS=3" in log
    assert "[watchdog]" not in log
    assert calls == []


def test_sigterm_ignoring_job_is_sigkilled_after_the_grace(harness) -> None:
    proc, log, calls, elapsed = harness(
        "hk-eod", 1, ["/bin/bash", "-c", "trap '' TERM; sleep 30"], grace=1
    )

    assert elapsed < 15
    assert "STATUS=137" in log  # 128 + SIGKILL
    assert len(calls) == 1


def test_missing_topic_logs_instead_of_pushing(harness) -> None:
    proc, log, calls, _ = harness("hk-eod", 1, ["/bin/bash", "-c", "sleep 30"], topic=None)

    assert proc.returncode == 0
    assert "STATUS=143" in log
    assert calls == []
    assert "NTFY_TOPIC not set" in log


def test_failed_push_is_logged_and_does_not_break_the_wrapper(harness) -> None:
    proc, log, calls, _ = harness("hk-eod", 1, ["/bin/bash", "-c", "sleep 30"], curl_exit=22)

    assert proc.returncode == 0
    assert "STATUS=143" in log
    assert len(calls) == 1
    assert "[WARNING] [watchdog] ntfy push failed" in log


def test_errexit_is_restored_for_the_rest_of_the_wrapper(harness) -> None:
    _, log, _, _ = harness("us-eod", 30, ["/bin/bash", "-c", "exit 1"])

    assert "STATUS=1" in log
    assert "ERREXIT=on" in log


@pytest.mark.parametrize(
    ("script", "mode"),
    [("run_eod.sh", "us-eod"), ("run_hk_eod.sh", "hk-eod")],
)
def test_eod_wrappers_run_through_the_watchdog_helper(script: str, mode: str) -> None:
    text = (ROOT / "scripts" / script).read_text()

    assert "scripts/lib/eod_watchdog.sh" in text
    assert f'run_with_watchdog {mode} "$EOD_TIMEOUT"' in text
    assert f"main.py --mode {mode}" in text
    assert "exit $EOD_STATUS" in text
