"""ntfy.sh push notifications. Single side-effect: HTTP POST.

Failures are swallowed and logged. Never raises — same contract as futu_sync.
"""

import logging
import os
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_TIMEOUT_SEC = 5.0


_DOTENV_PATH = Path(__file__).resolve().parent / ".env"
_dotenv_topic: str | None | bool = False  # False = not looked up yet


def _topic_from_dotenv() -> str | None:
    """`NTFY_TOPIC` from the project's gitignored `.env`, read once. The
    morning-gap wrappers do not source `.env`, so the process environment
    alone is not enough."""
    global _dotenv_topic
    if _dotenv_topic is False:
        found = None
        try:
            for raw in _DOTENV_PATH.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith("export "):
                    line = line[len("export "):]
                if line.startswith("NTFY_TOPIC="):
                    found = line.partition("=")[2].strip().strip('"').strip("'") or None
        except OSError:
            found = None
        _dotenv_topic = found
    return _dotenv_topic or None


def _topic(notify_cfg: dict) -> str | None:
    """The ntfy topic. The repository is public and a topic name is the only
    secret ntfy.sh has, so the real one lives outside git: `NTFY_TOPIC` in
    the environment or in `.env`. A non-empty `[notify].ntfy_topic` still
    wins (tests, or a deliberately local config)."""
    return (
        notify_cfg.get("ntfy_topic")
        or os.environ.get("NTFY_TOPIC")
        or _topic_from_dotenv()
    )


def _format_body(tickers: list[str], max_in_body: int, total: int) -> str:
    shown = tickers[:max_in_body]
    extra = len(tickers) - len(shown)
    parts = [", ".join(shown)]
    if extra > 0:
        parts.append(f"(+{extra} more)")
    parts.append(f" · total: {total}")
    return " ".join(parts)


def _ntfy_post(server: str, topic: str, title: str, body: str, priority: str) -> bool:
    """POST one message. Returns True when ntfy accepted it, False otherwise."""
    url = f"{server}/{topic}"
    req = Request(
        url,
        data=body.encode("utf-8"),
        headers={"Title": title, "Priority": priority},
        method="POST",
    )
    try:
        with urlopen(req, timeout=_TIMEOUT_SEC) as resp:
            logger.info(f"[Notify] pushed: {title} (HTTP {resp.status})")
            return True
    except (URLError, TimeoutError, OSError) as e:
        logger.warning(f"[Notify] ntfy POST failed: {e}")
    except Exception as e:
        logger.warning(f"[Notify] unexpected error: {e}")
    return False


def notify_morning_gap(
    new_tickers: list[str],
    offset_min: int,
    total: int,
    config: dict,
    promoted: list[str] | None = None,
    market: str = "US",
    all_tickers: list[str] | None = None,
) -> bool:
    """Push ntfy alert(s) for a morning-gap scan.

    Args:
        new_tickers: brand-new tickers this scan (not seen in any earlier
            scan of the same phase, and — for post-open — not in pre-market
            seen either). Decides *whether* the regular alert fires and the
            "N new" count in its title.
        offset_min: minutes from market open. Negative = pre-market.
        total: total ticker count for this scan (including repeats).
        config: full parsed config.toml dict. Reads [notify] section.
        promoted: tickers that appeared in pre-market and are now first-confirmed
            post-open (post-open volume gate just crossed). Fires a separate
            high-priority alert. Always empty for pre-market scans and for
            HK (HK has no pre phase).
        market: "US" or "HK" — controls the title prefix only.
        all_tickers: the full scan list. When given, the regular alert body
            lists every ticker (not just the delta), so a "2 new / total 33"
            scan still shows all 33 names. Falls back to new_tickers if None.

    Returns False only when a POST was attempted and failed — the caller
    then leaves the seen set alone so the next scan pushes again. Nothing to
    send / notifications disabled / no topic → True (nothing was lost).
    """
    promoted = promoted or []
    if not new_tickers and not promoted:
        return True

    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return True

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing in [notify] config")
        return True

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    max_in_body = int(notify_cfg.get("max_tickers_in_body", 10))
    sign = "" if offset_min < 0 else "+"
    prefix = "HK Morning Gap" if market == "HK" else "Morning Gap"

    ok = True
    if new_tickers:
        title = f"{prefix} {sign}{offset_min}min | {len(new_tickers)} new"
        body_tickers = all_tickers if all_tickers is not None else new_tickers
        body = _format_body(body_tickers, max_in_body, total)
        ok = _ntfy_post(server, topic, title, body, priority="default") and ok

    if promoted:
        title = f"{prefix} {sign}{offset_min}min | {len(promoted)} PROMOTED"
        body = (
            _format_body(promoted, max_in_body, total)
            + " · pre-market gap confirmed by RTH volume"
        )
        ok = _ntfy_post(server, topic, title, body, priority="high") and ok
    return ok


def notify_morning_catalyst_ready(
    *,
    report_path: Path,
    offset_min: int,
    n_tickers: int,
    config: dict,
) -> None:
    """Push the second-stage ntfy when the catalyst report is written.

    Independent from `notify_morning_gap` — that one fires immediately
    with the ticker list; this one fires a few minutes later with the
    report link. Same ntfy topic, different title.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for catalyst report")
        return

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    sign = "" if offset_min < 0 else "+"
    title = f"Catalyst Report Ready ({sign}{offset_min}min, {n_tickers} tickers)"
    body = str(report_path)
    _ntfy_post(server, topic, title, body, priority="default")


def notify_scan_skipped(mode: str, reason: str, config: dict) -> None:
    """Push a high-priority ntfy alert when a scheduled scan is skipped.

    Used by the net-ready gate: a morning-gap run that clean-exits because
    the network never came up loses its scan window silently (observed
    2026-08-27 — Clash DNS flap killed all three pre-market scans with no
    trace outside the log). Best-effort: if the network is still down the
    POST fails and is swallowed by `_ntfy_post`, preserving the clean-exit
    contract.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for scan-skipped alert")
        return

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    title = f"SKIPPED: {mode} scan"
    _ntfy_post(server, topic, title, reason, priority="high")


def notify_opend_down(
    mode: str, host: str, port: int, config: dict, output_dir: Path, today: str
) -> None:
    """Push a high-priority ntfy alert when Futu OpenD is unreachable.

    Every Futu consumer soft-fails, so a dead OpenD only leaves WARNINGs in
    the log while scans come back empty (2026-09-28: OpenD died in the
    afternoon; HK EOD, all 9 US morning-gap scans and the next day's runs
    went by silently). Fires **once per day** across all modes — the marker
    `state/opend_down_alerted_<today>.txt` is written only after a
    successful POST, so a failed push is retried by the next scan.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for OpenD-down alert")
        return

    marker = output_dir / "state" / f"opend_down_alerted_{today}.txt"
    try:
        if marker.exists():
            return
    except OSError:
        pass

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    title = "OpenD DOWN: Futu scans are failing"
    body = (
        f"{mode}: OpenD not reachable at {host}:{port}. "
        "Morning-gap scans / HK data / Futu sync are skipped until it is "
        "started and logged in."
    )
    if not _ntfy_post(server, topic, title, body, priority="high"):
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{mode}\n")
    except OSError as e:
        logger.warning(f"[Notify] could not write {marker.name}: {e}")


def notify_tv_sync_failed(
    list_name: str, reason: str | None, config: dict, output_dir: Path, today: str,
    market: str = "US",
) -> None:
    """Push a high-priority ntfy alert when a TradingView list sync failed.

    TV sync is soft-fail and rides an unofficial API on a browser cookie: an
    expired cookie would otherwise leave the list stale behind a WARNING in
    the launchd log while the morning-gap pushes keep arriving. Fires **once
    per day and market** — the marker `state/tv_sync_failed_alerted_<today>.txt`
    (US; `..._alerted_HK_<today>.txt` for the HK scans) is written only after
    a successful POST, so a failed push is retried by the next scan. The HK
    morning and the US evening share an HKT date: with one marker a transient
    failure at 09:31 would swallow the alert for a cookie that expired by
    21:30.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for TV-sync alert")
        return

    scope = "HK_" if market == "HK" else ""
    marker = output_dir / "state" / f"tv_sync_failed_alerted_{scope}{today}.txt"
    try:
        if marker.exists():
            return
    except OSError:
        pass

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    # The title is an HTTP header: a list named with an emoji (🔥GappersToday)
    # would make the POST raise UnicodeEncodeError and the alert never leave.
    ascii_name = list_name.encode("ascii", "ignore").decode().strip() or "list"
    title = f"TV sync FAILED: {ascii_name} not updated"
    body = (
        f"{list_name} ({market} morning-gap): {reason or 'unknown error'}. "
        "The scan itself ran — "
        "only the TradingView list is behind. If the cookie expired, update "
        "~/.config/momentum-scanner/tv_cookie.json."
    )
    if not _ntfy_post(server, topic, title, body, priority="high"):
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{list_name}\n")
    except OSError as e:
        logger.warning(f"[Notify] could not write {marker.name}: {e}")


def notify_on_battery(
    mode: str, percent: int | None, config: dict, output_dir: Path, today: str
) -> None:
    """Push a high-priority ntfy warning when a run starts on a low battery.

    Battery alone is fine: with the lid open a scheduled wake is a full wake
    and caffeinate holds the scan (→ decisions 2026-11-19), so the caller
    only gets here below `main._LOW_BATTERY_PERCENT`. What it warns about is
    the charge running out — or the lid being closed, which on battery stops
    every scheduled scan (see `notify_scan_stalled`). Fires **once per day**
    across all modes — marker `state/on_battery_alerted_<today>.txt`, written
    only after a successful POST so a failed push is retried by the next run.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for low-battery alert")
        return

    marker = output_dir / "state" / f"on_battery_alerted_{today}.txt"
    try:
        if marker.exists():
            return
    except OSError:
        pass

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    title = "Scanner battery low: plug in the Mac"
    pct = f"{percent}%" if percent is not None else "unknown %"
    body = (
        f"{mode}: Mac is on battery ({pct}). Scans keep running on battery "
        "only while the lid is open and the charge lasts - a closed lid or an "
        "empty battery stops them."
    )
    if not _ntfy_post(server, topic, title, body, priority="high"):
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{mode}\n")
    except OSError as e:
        logger.warning(f"[Notify] could not write {marker.name}: {e}")


def notify_scan_stalled(mode: str, minutes: int, status, config: dict) -> None:
    """Push an ntfy note when a run was frozen by system sleep.

    2026-11-19: on battery with the lid closed a scheduled wake is only a
    5-19s DarkWake that ignores the caffeinate assertion; hk-eod was launched
    inside one at 20:05 and resumed at 20:23 when the lid opened. The run
    carries on afterwards, so this is default priority and says how late it
    is. Per run — no once-per-day marker: each frozen run is its own fact.
    `status` is the current `power.PowerStatus` (None = unknown); the Mac may
    have been plugged in since.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for scan-stalled alert")
        return

    if status is None:
        power = "power source unknown"
    else:
        pct = f" ({status.percent}%)" if status.percent is not None else ""
        power = ("on battery" if status.on_battery else "on AC power") + pct

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    title = f"Scan delayed {minutes} min: Mac was asleep"
    body = (
        f"{mode}: this run was frozen {minutes} min by system sleep and is "
        "continuing now. On battery a closed lid sleeps the Mac and no "
        "scheduled scan runs until the lid is opened or the Mac is plugged "
        f"in. Now {power}."
    )
    _ntfy_post(server, topic, title, body, priority="default")


def notify_finviz_broken(
    mode: str, detail: str, config: dict, output_dir: Path, today: str
) -> None:
    """Push a high-priority ntfy alert when the Finviz scraper looks broken.

    `run_screener` reads Finviz's NoResults as a valid empty list, so a
    broken scraper looks exactly like a quiet market (2026-10-20: the
    Finviz redesign emptied all US EOD lists; 2026-07-23 the finviz 2.0.0
    row shift did the same), and the redesigned page silently ignores a
    filter code it does not know. `detail` says which (see
    `main._alert_if_finviz_broken`). Fires **once per day** — marker
    `state/finviz_broken_alerted_<today>.txt`, written only after a
    successful POST so a failed push is retried by a rerun.
    """
    notify_cfg = config.get("notify") or {}
    if not notify_cfg.get("enabled", False):
        return

    topic = _topic(notify_cfg)
    if not topic:
        logger.warning("[Notify] ntfy_topic missing for Finviz-broken alert")
        return

    marker = output_dir / "state" / f"finviz_broken_alerted_{today}.txt"
    try:
        if marker.exists():
            return
    except OSError:
        pass

    server = notify_cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
    title = "Finviz scraper broken? US EOD lists affected"
    body = f"{mode}: {detail}"
    if not _ntfy_post(server, topic, title, body, priority="high"):
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{mode}\n")
    except OSError as e:
        logger.warning(f"[Notify] could not write {marker.name}: {e}")
