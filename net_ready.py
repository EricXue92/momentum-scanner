"""Wait for outbound network (DNS + TCP) before starting a pipeline.

Fixes the cold-wake race: launchd fires at the scheduled second, but Wi-Fi /
DNS resolver are not yet up, so every fetcher NXDOMAINs and the pipeline
silently writes 0-byte .txt files. Mirrors `futu_sync._opend_reachable` but
also exercises DNS (the OpenD probe is loopback-only).

When the environment sets an HTTP(S) proxy for a host (the launchd wrappers
export one, `scripts/lib/proxy_env.sh`), the probe goes through it: the
fetchers will, so a direct probe would test a route nobody uses — and on a
network where the direct route to Yahoo is dead it would cost the scan.
"""

from __future__ import annotations

import base64
import logging
import socket
import ssl
import time
import urllib.request
from typing import Callable
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)


# A proxied probe is two round trips further than a direct one (CONNECT, then
# a TLS handshake with the far end), so it gets a longer timeout.
_PROXY_PROBE_TIMEOUT = 8.0


def _env_proxy(host: str) -> tuple[str, int, str | None] | None:
    """The HTTP proxy the environment sets for an https request to `host`,
    as (proxy host, proxy port, Proxy-Authorization value or None).

    None when no proxy is set, `host` is covered by NO_PROXY, or the proxy
    is not an HTTP one (socks: no CONNECT to speak) — the probe then goes
    direct. Environment only, on purpose: `urllib.request.getproxies()` also
    reads the macOS system proxy, which yfinance / httpx do not follow.
    """
    proxies = urllib.request.getproxies_environment()
    url = proxies.get("https") or proxies.get("all")
    if not url or urllib.request.proxy_bypass_environment(host, proxies):
        return None
    try:
        parts = urlsplit(url if "://" in url else f"http://{url}")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    auth = None
    if parts.username:
        cred = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
        auth = "Basic " + base64.b64encode(cred.encode()).decode("ascii")
    return parts.hostname, port, auth


def _reachable_via_proxy(
    proxy: tuple[str, int, str | None], host: str, port: int, timeout: float
) -> bool:
    """True if the proxy opens a tunnel to host:port and the far end answers.

    A 200 to CONNECT is not enough: Clash-style proxies answer it before
    they dial out. On 443 the probe therefore also runs a TLS handshake
    through the tunnel (certificate not verified — this is a reachability
    check and sends no data); a dead upstream fails or times out there.
    """
    proxy_host, proxy_port, auth = proxy
    request = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
    if auth:
        request += f"Proxy-Authorization: {auth}\r\n"
    request += "\r\n"
    try:
        with socket.create_connection((proxy_host, proxy_port), timeout=timeout) as sock:
            sock.sendall(request.encode("ascii"))
            reply = b""
            while b"\r\n\r\n" not in reply and len(reply) < 8192:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                reply += chunk
            status = reply.split(b"\r\n", 1)[0].split()
            if len(status) < 2 or status[1] != b"200":
                return False
            if port != 443:
                return True
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with ctx.wrap_socket(sock, server_hostname=host):
                return True
    except (OSError, ValueError):
        return False


def _host_reachable(host: str, port: int = 443, timeout: float = 3.0) -> bool:
    """True if DNS resolves AND a TCP connect to host:port succeeds — or,
    when the environment sets an HTTP proxy for `host`, if the host answers
    through that proxy (`_reachable_via_proxy`)."""
    proxy = _env_proxy(host)
    if proxy is not None:
        return _reachable_via_proxy(
            proxy, host, port, max(timeout, _PROXY_PROBE_TIMEOUT)
        )
    try:
        socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_network(
    hosts: list[str],
    *,
    max_wait_seconds: float = 300.0,
    initial_delay: float = 5.0,
    max_delay: float = 30.0,
    settle_seconds: float = 0.0,
    port: int = 443,
    probe: Callable[[str, int], bool] = _host_reachable,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> bool:
    """Block until every host is DNS+TCP reachable, or `max_wait_seconds` elapses.

    Returns True on success, False on timeout. Caller decides whether a timeout
    is fatal (EOD modes) or a clean-exit (morning-gap modes — see CLAUDE.md).

    A first successful TCP handshake on a cold-wake Wi-Fi link does not mean the
    link is stable: yfinance batch downloads issued in the next minute can still
    come back empty. `settle_seconds` sleeps AFTER every host is reachable,
    before returning, to let the freshly-established route stabilize.
    """
    if probe is _host_reachable:
        via = next((p for p in map(_env_proxy, hosts) if p is not None), None)
        if via is not None:
            logger.info(f"[net-ready] Probing through proxy {via[0]}:{via[1]}")
    deadline = monotonic() + max_wait_seconds
    delay = initial_delay
    attempt = 0
    while True:
        attempt += 1
        unreachable = [h for h in hosts if not probe(h, port)]
        if not unreachable:
            if attempt > 1:
                logger.info(
                    f"[net-ready] Network up after {attempt} attempts "
                    f"({len(hosts)} host(s) reachable)"
                )
            if settle_seconds > 0:
                logger.info(
                    f"[net-ready] Settling {settle_seconds:.0f}s before starting"
                )
                sleep(settle_seconds)
            return True
        remaining = deadline - monotonic()
        if remaining <= 0:
            logger.error(
                f"[net-ready] Network not ready after {max_wait_seconds:.0f}s; "
                f"still unreachable: {unreachable}"
            )
            return False
        sleep_for = min(delay, remaining)
        if attempt == 1:
            logger.warning(
                f"[net-ready] Waiting for network (unreachable: {unreachable}); "
                f"polling up to {max_wait_seconds:.0f}s before aborting"
            )
        sleep(sleep_for)
        delay = min(delay * 1.5, max_delay)
