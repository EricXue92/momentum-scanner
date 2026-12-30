"""Sync watchlists to TradingView via unofficial REST API.

Auth uses the sessionid + sessionid_sign cookies from a logged-in browser
session. Cookies are read from env (``TV_SESSIONID``, ``TV_SESSIONID_SIGN``)
first, then ``~/.config/momentum-scanner/tv_cookie.json`` (chmod 600). The
endpoints under ``/api/v1/symbols_list/custom/`` are not officially documented
— behavior may change without notice; all failures are soft (log + return
False), same contract as ``futu_sync``.

The .txt watchlist files remain the primary artifact. The user must
pre-create the target lists on TradingView with the exact names mapped in
``[tv_sync.lists]``; a missing name logs a warning and skips that list.

TradingView accepts bare US tickers (``AAPL``) and ``HKEX:NNNN`` for HK in
the symbols payload — same formats this project's .txt files use — so no
ticker conversion is needed.

A list's **sections** are ``###NAME`` entries inside that same symbols
array, so a sectioned list is an *ordered* write: ``sync_to_tv(layout=)``
sends the whole array to ``/replace/`` instead of diffing a set.
"""

import json
import logging
import os
from pathlib import Path
from typing import Literal

import httpx

logger = logging.getLogger(__name__)

BASE = "https://www.tradingview.com"
COOKIE_FILE = Path.home() / ".config" / "momentum-scanner" / "tv_cookie.json"
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Per-process caches. Populated lazily on first sync_to_tv call so the EOD
# run does one GET /custom/ even when syncing 10+ lists in sequence.
_cookies: dict[str, str] | None = None
_list_cache: dict[str, int] | None = None
_disabled_reason: str | None = None  # remember a fatal once to silence repeat warnings

# Why the most recent sync_to_tv call returned False (None after a success).
# Read by the caller's ntfy alert: every failure here is soft, so without it
# an expired cookie is only a WARNING in a log nobody is watching.
# It leaves the machine (ntfy.sh), so it holds static text only — a status
# code, an exception class name — never exception or response text: httpx
# quotes the offending header in its errors, and that header is the cookie.
last_failure: str | None = None


def _redact(text: str) -> str:
    """`text` with the loaded cookie values blanked, for the local log."""
    for secret in (_cookies or {}).values():
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


def _fail(detail: str, public: str | None = None) -> bool:
    """Log `detail` (cookie values redacted) and keep the reason for the
    alert in `last_failure`. Pass `public` whenever `detail` carries
    exception or response text; without it `detail` must be static.
    Always returns False."""
    global last_failure
    last_failure = (public if public is not None else detail).strip()
    logger.warning(_redact(detail))
    return False


def _clean_cookie(value: object) -> str | None:
    """A cookie value fit for a request header, or None. Surrounding
    whitespace (a copy-paste newline) is stripped; whitespace or a control
    character inside the value is rejected — sent as a header it makes httpx
    raise an error that quotes the value."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    return value


def _load_cookies() -> dict[str, str] | None:
    global _cookies, _disabled_reason
    if _cookies is not None:
        return _cookies
    sid = _clean_cookie(os.environ.get("TV_SESSIONID"))
    sig = _clean_cookie(os.environ.get("TV_SESSIONID_SIGN"))
    if sid and sig:
        _cookies = {"sessionid": sid, "sessionid_sign": sig}
        return _cookies
    if COOKIE_FILE.exists():
        try:
            data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            # The file holds the cookie: name the error class, not its text.
            _disabled_reason = f"cannot read {COOKIE_FILE} ({type(e).__name__})"
        else:
            if not isinstance(data, dict):
                data = {}
            sid = _clean_cookie(data.get("sessionid"))
            sig = _clean_cookie(data.get("sessionid_sign"))
            if sid and sig:
                _cookies = {"sessionid": sid, "sessionid_sign": sig}
                return _cookies
            _disabled_reason = (
                f"{COOKIE_FILE} has no usable sessionid / sessionid_sign "
                "(missing, empty, or containing whitespace / control characters)"
            )
    else:
        _disabled_reason = (
            f"no TV_SESSIONID env vars and {COOKIE_FILE} does not exist"
        )
    _fail(
        f"  TV sync disabled: {_disabled_reason}",
        # the alert names the file, not the home-directory path
        public=f"TV sync disabled: {_disabled_reason}".replace(
            str(COOKIE_FILE), COOKIE_FILE.name
        ),
    )
    return None


def _client(cookies: dict[str, str]) -> httpx.Client:
    return httpx.Client(
        base_url=BASE,
        cookies=cookies,
        headers={
            "User-Agent": _UA,
            "Referer": f"{BASE}/",
            "Origin": BASE,
            "x-requested-with": "XMLHttpRequest",
        },
        timeout=15.0,
        follow_redirects=False,
    )


def _refresh_list_cache(c: httpx.Client) -> bool:
    """Populate {list_name -> id} from GET /api/v1/symbols_list/custom/.

    Also harvests the CSRF token from the Set-Cookie response and pins it
    on the client as ``X-CSRFToken`` — TV's REST endpoint rejects mutating
    requests (POST/DELETE) without it. Reads are exempt, so a single GET
    serves both as the list-index fetch and the CSRF warm-up.
    """
    global _list_cache
    try:
        r = c.get("/api/v1/symbols_list/custom/")
    except httpx.HTTPError as e:
        return _fail(
            f"  TV sync: cannot fetch list index — {e}",
            public=f"TV sync: cannot fetch list index ({type(e).__name__})",
        )
    if r.status_code != 200:
        return _fail(
            f"  TV sync: list index returned {r.status_code} "
            "(cookie expired? re-extract sessionid)"
        )
    csrf = c.cookies.get("csrftoken")
    if csrf:
        c.headers["X-CSRFToken"] = csrf
    try:
        data = r.json()
    except ValueError:
        return _fail("  TV sync: list index was not JSON (cookie expired?)")
    _list_cache = {
        item["name"]: item["id"]
        for item in data
        if isinstance(item, dict) and "name" in item and "id" in item
    }
    return True


def _bare(symbol: str) -> str:
    """`NASDAQ:MU` → `MU`, `HKEX:522` → `522`; a bare ticker is returned as is."""
    return symbol.rsplit(":", 1)[-1]


SECTION_PREFIX = "###"


def _is_section(entry: str) -> bool:
    return entry.startswith(SECTION_PREFIX)


def _layout_key(entries: list[str]) -> list[str]:
    """A symbols array reduced to what a layout comparison cares about:
    section headers as they are, symbols by their bare ticker."""
    return [e if _is_section(e) else _bare(e) for e in entries]


def _replace_list(c: httpx.Client, list_id: int, list_name: str, layout: list[str]) -> bool:
    """Write ``layout`` as the list's whole content, order and ``###``
    headers included (one POST). False on any failure — the caller then
    falls back to the unordered diff, so a refused replace costs the
    sections, never the names. Not a `_fail`: the sync has not failed yet."""
    try:
        r = c.post(
            f"/api/v1/symbols_list/custom/{list_id}/replace/",
            params={"unsafe": "true"},
            json=layout,
        )
    except httpx.HTTPError as e:
        logger.warning(_redact(f"  TV sync ({list_name}): replace error — {e}"))
        return False
    if r.status_code != 200:
        logger.warning(_redact(
            f"  TV sync ({list_name}): replace failed "
            f"{r.status_code} — {r.text[:200]}"
        ))
        return False
    return True


def sync_to_tv(
    tickers: list[str],
    list_name: str,
    market: Literal["US", "HK"],
    append_only: bool = False,
    layout: list[str] | None = None,
) -> bool:
    """Sync `tickers` into a TradingView custom watchlist `list_name`.

    Computes a diff against the current list contents and applies POST
    ``/append/`` and POST ``/remove/`` for the ADD and DEL ops. With
    ``append_only=True`` the DEL phase is skipped, matching the
    ``futu_sync`` append-only group semantics (used for shared lists
    that multiple scanners contribute to).

    Soft-fail: returns False on missing cookie, cookie expired, list-name
    not found on TV, or any HTTP/network error. Never raises.

    The ``market`` arg is accepted for signature parity with
    ``sync_to_futu`` but unused — TV accepts the .txt's native ticker
    format (bare US, ``HKEX:NNNN`` HK) without conversion.

    ``layout`` (replacing lists only; ignored with ``append_only``) is the
    list as it should read top to bottom: the same tickers in order, with
    ``###NAME`` section headers between them. A list that already reads
    that way is left alone; otherwise the whole array goes out in one
    ``/replace/``. If that is refused, the plain diff below still runs.
    """
    global last_failure
    last_failure = None
    if not tickers:
        return False
    cookies = _load_cookies()
    if cookies is None:
        return False
    _ = market  # signature parity with sync_to_futu

    desired = {t.strip() for t in tickers if t.strip()}
    if not desired:
        return False

    with _client(cookies) as c:
        if _list_cache is None and not _refresh_list_cache(c):
            return False
        assert _list_cache is not None

        list_id = _list_cache.get(list_name)
        if list_id is None:
            # Cache was populated at process start; user may have just
            # created the list — refresh once before giving up.
            if not _refresh_list_cache(c):
                return False
            list_id = _list_cache.get(list_name) if _list_cache else None
        if list_id is None:
            if not _list_cache:
                # An expired / logged-out cookie is not a 401: TV answers the
                # index with 200 and no lists at all (seen 2026-12-19).
                return _fail(
                    f"  TV sync ({list_name}): TradingView returned no lists "
                    "at all — cookie expired or logged out; re-extract "
                    "sessionid / sessionid_sign"
                )
            return _fail(
                f"  TV sync ({list_name}): no matching list on TradingView; "
                "create it manually with that exact name (case-sensitive)"
            )

        try:
            r = c.get(f"/api/v1/symbols_list/custom/{list_id}/")
        except httpx.HTTPError as e:
            return _fail(
                f"  TV sync ({list_name}): cannot read list — {e}",
                public=f"TV sync ({list_name}): cannot read list ({type(e).__name__})",
            )
        if r.status_code != 200:
            return _fail(
                f"  TV sync ({list_name}): GET list returned {r.status_code}"
            )
        current_list = [s for s in (r.json().get("symbols") or []) if isinstance(s, str)]
        current = set(current_list)

        if layout is not None and not append_only:
            if _layout_key(current_list) == _layout_key(layout):
                logger.info(
                    f"  TV sync ({list_name}): unchanged "
                    f"({len(desired)} symbols in list)"
                )
                return True
            if _replace_list(c, list_id, list_name, layout):
                sections = sum(1 for e in layout if _is_section(e))
                logger.info(
                    f"  TV sync ({list_name}): replaced "
                    f"({len(desired)} symbols in {sections} sections)"
                )
                return True
            logger.warning(
                f"  TV sync ({list_name}): falling back to the unordered sync"
            )

        # Compare on the bare symbol: TV stores `NASDAQ:MU`, the scanner
        # sends `MU`. A plain set diff would see every name as both missing
        # and stale — a replacing sync would then empty and refill the list
        # on every scan.
        desired_bare = {_bare(s) for s in desired}
        current_bare = {_bare(s) for s in current}
        to_add = sorted(s for s in desired if _bare(s) not in current_bare)
        to_del = (
            [] if append_only
            else sorted(s for s in current if _bare(s) not in desired_bare)
        )

        if to_del:
            try:
                r = c.post(
                    f"/api/v1/symbols_list/custom/{list_id}/remove/",
                    json=to_del,
                )
                if r.status_code != 200:
                    logger.warning(_redact(
                        f"  TV sync ({list_name}): DEL failed "
                        f"{r.status_code} — {r.text[:200]}"
                    ))
            except httpx.HTTPError as e:
                logger.warning(_redact(f"  TV sync ({list_name}): DEL error — {e}"))
        if to_add:
            try:
                r = c.post(
                    f"/api/v1/symbols_list/custom/{list_id}/append/",
                    json=to_add,
                )
                if r.status_code != 200:
                    return _fail(
                        f"  TV sync ({list_name}): ADD failed "
                        f"{r.status_code} — {r.text[:200]}",
                        public=f"TV sync ({list_name}): ADD failed, HTTP {r.status_code}",
                    )
            except httpx.HTTPError as e:
                return _fail(
                    f"  TV sync ({list_name}): ADD error — {e}",
                    public=f"TV sync ({list_name}): ADD error ({type(e).__name__})",
                )

        final = len(current) + len(to_add) if append_only else len(desired)
        logger.info(
            f"  TV sync ({list_name}): +{len(to_add)} -{len(to_del)} "
            f"({final} symbols in list"
            f"{', append-only' if append_only else ''})"
        )
        return True
