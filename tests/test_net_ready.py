"""Tests for the cold-wake network-readiness gate."""

from __future__ import annotations

import pytest

import net_ready


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_returns_true_immediately_when_all_hosts_reachable() -> None:
    clock = FakeClock()
    sleeps: list[float] = []

    def fake_sleep(s: float) -> None:
        sleeps.append(s)
        clock.sleep(s)

    assert net_ready.wait_for_network(
        ["a.example", "b.example"],
        probe=lambda host, port: True,
        sleep=fake_sleep,
        monotonic=clock.monotonic,
    )
    assert sleeps == []  # no waiting needed


def test_polls_until_reachable() -> None:
    clock = FakeClock()
    attempts = {"n": 0}

    def probe(host: str, port: int) -> bool:
        attempts["n"] += 1
        # First two passes (= 4 probes for 2 hosts) fail; then succeed.
        return attempts["n"] > 4

    assert net_ready.wait_for_network(
        ["a.example", "b.example"],
        max_wait_seconds=60.0,
        initial_delay=1.0,
        probe=probe,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    # 3rd pass succeeded → 2 sleeps consumed; clock should have advanced.
    assert clock.now > 0


def test_returns_false_on_timeout() -> None:
    clock = FakeClock()
    assert not net_ready.wait_for_network(
        ["a.example"],
        max_wait_seconds=10.0,
        initial_delay=1.0,
        max_delay=2.0,
        probe=lambda host, port: False,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    # Should not have slept past the deadline.
    assert clock.now <= 10.0


def test_one_host_unreachable_keeps_waiting() -> None:
    clock = FakeClock()

    def probe(host: str, port: int) -> bool:
        return host == "good.example"  # bad host never resolves

    assert not net_ready.wait_for_network(
        ["good.example", "bad.example"],
        max_wait_seconds=5.0,
        initial_delay=1.0,
        probe=probe,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


# ---------------------------------------------------------------------------
# Probing through the environment's proxy (2026-12-29)
#
# The launchd wrappers export HTTP(S)_PROXY when the local proxy is listening
# (scripts/lib/proxy_env.sh). The fetchers then go through it, so the gate
# must too: on 2026-12-28 the direct TCP probe to Yahoo passed while every
# direct download came back 403 — and on a worse day the direct probe fails
# while the proxied route is fine, which would cost a morning-gap scan.
# ---------------------------------------------------------------------------

import socket
import threading

_PROXY_VARS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)


@pytest.fixture
def no_proxy_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The developer's shell may carry proxy variables; start from none."""
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


class FakeProxy:
    """A one-thread HTTP proxy: records each CONNECT line, answers `reply`,
    then closes — so a TLS handshake through the 'tunnel' always fails."""

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        self.requests: list[str] = []
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(1024)
                    if not chunk:
                        break
                    data += chunk
                self.requests.append(data.decode("ascii", "replace"))
                conn.sendall(self.reply)

    def close(self) -> None:
        self._server.close()


@pytest.fixture
def fake_proxy():
    proxies: list[FakeProxy] = []

    def make(reply: bytes) -> FakeProxy:
        proxy = FakeProxy(reply)
        proxies.append(proxy)
        return proxy

    yield make
    for proxy in proxies:
        proxy.close()


_OK = b"HTTP/1.1 200 Connection established\r\n\r\n"


def test_env_proxy_is_none_without_proxy_variables(no_proxy_env) -> None:
    assert net_ready._env_proxy("query1.finance.yahoo.com") is None


def test_env_proxy_reads_https_proxy(no_proxy_env) -> None:
    no_proxy_env.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
    assert net_ready._env_proxy("query1.finance.yahoo.com") == ("127.0.0.1", 7897, None)


def test_env_proxy_honours_no_proxy(no_proxy_env) -> None:
    no_proxy_env.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
    no_proxy_env.setenv("NO_PROXY", "localhost,127.0.0.1")
    assert net_ready._env_proxy("localhost") is None
    assert net_ready._env_proxy("finviz.com") is not None


def test_env_proxy_ignores_a_socks_proxy(no_proxy_env) -> None:
    # No CONNECT to speak to a socks proxy: the probe stays direct.
    no_proxy_env.setenv("HTTPS_PROXY", "socks5://127.0.0.1:7897")
    assert net_ready._env_proxy("finviz.com") is None


def test_env_proxy_carries_credentials_as_basic_auth(no_proxy_env) -> None:
    no_proxy_env.setenv("HTTPS_PROXY", "http://user:p%40ss@127.0.0.1:7897")
    host, port, auth = net_ready._env_proxy("finviz.com")
    assert (host, port) == ("127.0.0.1", 7897)
    assert auth == "Basic dXNlcjpwQHNz"  # user:p@ss


def test_probe_goes_through_the_proxy_not_direct(no_proxy_env, fake_proxy) -> None:
    # `.invalid` never resolves: a True here can only have come via the proxy.
    proxy = fake_proxy(_OK)
    no_proxy_env.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    assert net_ready._host_reachable("upstream.invalid", port=80, timeout=2.0)
    assert proxy.requests[0].startswith("CONNECT upstream.invalid:80 HTTP/1.1\r\n")


def test_probe_fails_when_the_proxy_refuses_the_tunnel(no_proxy_env, fake_proxy) -> None:
    proxy = fake_proxy(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
    no_proxy_env.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    assert not net_ready._host_reachable("upstream.invalid", port=80, timeout=2.0)


def test_a_200_to_connect_alone_does_not_pass_on_443(no_proxy_env, fake_proxy) -> None:
    # Clash answers CONNECT with 200 before it dials out; the far end is only
    # proven by the TLS handshake, which this proxy (it just closes) fails.
    proxy = fake_proxy(_OK)
    no_proxy_env.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    assert not net_ready._host_reachable("upstream.invalid", port=443, timeout=2.0)
    assert proxy.requests  # the proxy was asked


def test_probe_fails_when_the_proxy_is_not_listening(no_proxy_env) -> None:
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    no_proxy_env.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    assert not net_ready._host_reachable("upstream.invalid", port=80, timeout=2.0)


def test_gate_logs_the_proxy_it_probes_through(
    no_proxy_env, fake_proxy, caplog: pytest.LogCaptureFixture
) -> None:
    proxy = fake_proxy(_OK)
    no_proxy_env.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    with caplog.at_level("INFO", logger="net_ready"):
        assert net_ready.wait_for_network(["upstream.invalid"], port=80)
    assert f"Probing through proxy 127.0.0.1:{proxy.port}" in caplog.text


def test_gate_is_silent_about_proxies_when_none_is_set(
    no_proxy_env, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO", logger="net_ready"):
        net_ready.wait_for_network(["a.example"], probe=lambda host, port: True)
    assert "proxy" not in caplog.text
