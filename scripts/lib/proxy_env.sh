#!/usr/bin/env bash
# Sourced by the launchd wrappers. `use_local_proxy` exports the proxy
# variables for the calling script and its children when the local proxy is
# listening.
#
# launchd jobs inherit nothing from the interactive shell, so a scheduled run
# has no HTTP(S)_PROXY and goes out direct. 2026-12-28/29: on a network where
# the direct route cannot reach Yahoo (403 / YFRateLimitError) or TradingView
# (timeout), every scheduled scan came back with 0 tickers while the same
# download through the local proxy worked. The proxy client's TUN mode had
# been covering the scheduled path until then; this makes it explicit.
#
# The proxy is SCANNER_PROXY: from the environment, else the
# `SCANNER_PROXY=` line of .env (the morning-gap wrappers load no .env, so
# the one key is read here), else the default below. An empty value turns
# the feature off.
#
# Only a listening proxy is exported: with the proxy client closed the run
# goes direct, exactly as before, and one WARNING says so. The probe is a
# plain connect with no timeout — the value is meant to be a local port.
# Nothing is printed on success (most launchd fires are out-of-window
# no-ops); the network gate logs the proxy it probes through
# (`net_ready.wait_for_network`).
#
# Not proxied: Futu OpenD (raw TCP, and NO_PROXY covers loopback anyway).

_PROXY_ENV_DEFAULT="http://127.0.0.1:7897"

use_local_proxy() {
    local env_file="${SCANNER_PROXY_ENV_FILE:-/Users/xue/momentum-scanner/.env}"
    local url
    if [[ -n "${SCANNER_PROXY+set}" ]]; then
        url="$SCANNER_PROXY"
    elif [[ -f "$env_file" ]] && grep -q '^SCANNER_PROXY=' "$env_file" 2>/dev/null; then
        url=$(sed -n 's/^SCANNER_PROXY=//p' "$env_file" | tail -1 | tr -d "\"'")
    else
        url="$_PROXY_ENV_DEFAULT"
    fi
    if [[ -z "$url" ]]; then
        return 0
    fi

    # host:port only — the URL may carry credentials, so it is never logged.
    local hostport="${url#*://}"
    hostport="${hostport##*@}"
    hostport="${hostport%%/*}"
    local host="${hostport%:*}" port="${hostport##*:}"
    local ts
    ts=$(date '+%Y-%m-%d %H:%M:%S')
    if [[ "$host" == "$hostport" || -z "$host" || ! "$port" =~ ^[0-9]+$ ]]; then
        echo "$ts [WARNING] [proxy] SCANNER_PROXY has no host:port — running direct"
        return 0
    fi

    if (exec 3<>"/dev/tcp/$host/$port") 2>/dev/null; then
        export HTTP_PROXY="$url" HTTPS_PROXY="$url"
        export http_proxy="$url" https_proxy="$url"
        export NO_PROXY="localhost,127.0.0.1,::1"
        export no_proxy="$NO_PROXY"
    else
        echo "$ts [WARNING] [proxy] $host:$port is not listening — running direct"
    fi
    return 0
}
