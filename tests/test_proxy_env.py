"""Tests for scripts/lib/proxy_env.sh (`use_local_proxy`).

Regression: 2026-12-28/29 every scheduled scan returned 0 tickers. launchd
jobs inherit no proxy variables, and on that network the direct route got
403 from Yahoo and timed out on TradingView, while the same requests through
the local proxy worked (the proxy client's TUN mode had been covering the
scheduled path until then). The wrappers now export the proxy themselves —
but only when it is listening, so a closed proxy client leaves the old
direct behaviour instead of failing every job.

The helper is run for real via subprocess, like tests/test_eod_watchdog.py.
"""
from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts" / "lib" / "proxy_env.sh"

_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
_HARNESS = r"""
set -euo pipefail
source "$HARNESS_LIB"
use_local_proxy
for v in HTTP_PROXY HTTPS_PROXY http_proxy https_proxy NO_PROXY no_proxy; do
    echo "$v=${!v-<unset>}"
done
"""


def _run(tmp_path: Path, *, proxy: str | None, env_file_text: str | None = None):
    """Run the helper; `proxy=None` leaves SCANNER_PROXY out of the environment."""
    drop = set(_PROXY_VARS) | {"NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "SCANNER_PROXY"}
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env_file = tmp_path / "dotenv"
    if env_file_text is not None:
        env_file.write_text(env_file_text)
    env.update(HARNESS_LIB=str(LIB), SCANNER_PROXY_ENV_FILE=str(env_file))
    if proxy is not None:
        env["SCANNER_PROXY"] = proxy
    proc = subprocess.run(
        ["/bin/bash", "-c", _HARNESS], env=env, capture_output=True, text=True, timeout=20
    )
    assert proc.returncode == 0, proc.stderr
    values = dict(
        line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line and "[" not in line
    )
    return values, proc.stdout


@pytest.fixture
def listening_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@pytest.fixture
def closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


def test_listening_proxy_is_exported_in_both_cases(tmp_path, listening_port) -> None:
    url = f"http://127.0.0.1:{listening_port}"
    values, out = _run(tmp_path, proxy=url)
    for name in _PROXY_VARS:  # curl reads the lower-case names, Go tools the upper
        assert values[name] == url
    # Loopback stays direct (OpenD, anything local).
    assert values["NO_PROXY"] == values["no_proxy"] == "localhost,127.0.0.1,::1"
    assert "[proxy]" not in out  # silent on success: most fires are no-ops


def test_closed_proxy_leaves_the_run_direct_and_says_so(tmp_path, closed_port) -> None:
    values, out = _run(tmp_path, proxy=f"http://127.0.0.1:{closed_port}")
    assert all(values[name] == "<unset>" for name in _PROXY_VARS)
    assert f"[WARNING] [proxy] 127.0.0.1:{closed_port} is not listening" in out


def test_empty_value_turns_the_feature_off(tmp_path) -> None:
    values, out = _run(tmp_path, proxy="")
    assert all(values[name] == "<unset>" for name in _PROXY_VARS)
    assert "[proxy]" not in out


def test_value_comes_from_dotenv_when_the_environment_has_none(
    tmp_path, listening_port
) -> None:
    # The morning-gap wrappers load no .env, so the helper reads the one key.
    url = f"http://127.0.0.1:{listening_port}"
    values, _ = _run(tmp_path, proxy=None, env_file_text=f'OTHER=1\nSCANNER_PROXY="{url}"\n')
    assert values["HTTPS_PROXY"] == url


def test_empty_dotenv_value_turns_the_feature_off(tmp_path) -> None:
    values, out = _run(tmp_path, proxy=None, env_file_text="SCANNER_PROXY=\n")
    assert all(values[name] == "<unset>" for name in _PROXY_VARS)
    assert "[proxy]" not in out


def test_credentials_never_reach_the_log(tmp_path, closed_port) -> None:
    _, out = _run(tmp_path, proxy=f"http://user:hunter2@127.0.0.1:{closed_port}")
    assert "hunter2" not in out and "user" not in out
    assert f"127.0.0.1:{closed_port} is not listening" in out


def test_value_without_a_port_is_refused(tmp_path) -> None:
    values, out = _run(tmp_path, proxy="http://127.0.0.1")
    assert values["HTTPS_PROXY"] == "<unset>"
    assert "has no host:port" in out


@pytest.mark.parametrize(
    "script",
    [
        "run_eod.sh",
        "run_hk_eod.sh",
        "run_morning_gap.sh",
        "run_hk_morning_gap.sh",
        "trigger_rs_workflow.sh",
    ],
)
def test_every_network_wrapper_sets_the_proxy_before_its_job(script: str) -> None:
    """A wrapper that skips the helper runs direct — the 2026-12-28 failure.
    The call must also come after the log redirect (its warning belongs in
    the log) and before the job it wraps."""
    text = (ROOT / "scripts" / script).read_text()
    assert "lib/proxy_env.sh" in text
    call = text.index("\nuse_local_proxy\n")
    assert text.index('exec >> "$LOG" 2>&1') < call
    job = "dispatch_and_watch() {" if script.startswith("trigger") else '"$UV" run'
    assert call < text.index(job)
