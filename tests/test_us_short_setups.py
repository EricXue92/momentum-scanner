"""us_short_setups — Wedge Drop / EMA Crossback (Downside) short candidates.

The fixture is real daily data (SNDK / INTC / PLTR, 2026-04-01 → 2026-10-30),
so each threshold is tested by nudging it just past the value a known example
actually has.
"""

from __future__ import annotations

import tomllib
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import us_short_setups
from us_short_setups import (
    COLUMNS,
    CROSSBACK,
    WEDGE,
    WEDGE_SETUP,
    SetupParams,
    compute_short_setups,
    is_enabled,
    params_from_config,
    parse_csv,
    render_csv,
)

ROOT = Path(__file__).resolve().parents[1]
P = SetupParams()
_BARS = pd.read_csv(ROOT / "tests/fixtures/short_setups_ohlcv.csv", parse_dates=["time_key"])


def _klines(until: str) -> dict[str, pd.DataFrame]:
    """Same shape as `us_rs_3m.fetch_us_klines_yf(include_ohlcv=True)`."""
    bars = _BARS[_BARS.time_key <= until]
    return {t: g.drop(columns="ticker").reset_index(drop=True) for t, g in bars.groupby("ticker")}


def _hits(until: str, **override) -> set[tuple[str, str]]:
    t = compute_short_setups(_klines(until), date.fromisoformat(until), SetupParams(**override))
    return set(zip(t.ticker, t.setup))


# --- rules -------------------------------------------------------------------


@pytest.mark.parametrize("day,hit", [
    ("2026-10-06", ("SNDK", WEDGE)),
    ("2026-10-06", ("INTC", WEDGE)),
    ("2026-10-30", ("PLTR", WEDGE)),
    ("2026-10-28", ("INTC", CROSSBACK)),
])
def test_known_examples(day, hit):
    assert hit in _hits(day)


def test_second_day_below_is_not_a_new_wedge_drop():
    assert ("SNDK", WEDGE) not in _hits("2026-10-07")


@pytest.mark.parametrize("day,ticker", [("2026-08-24", "SNDK"), ("2026-09-02", "PLTR")])
def test_break_without_lower_high_is_not_a_wedge_drop(day, ticker):
    """Both pass every other rule (ADR and extension included); the recent
    top is inside the prior 5 bars."""
    assert (ticker, WEDGE) not in _hits(day)


@pytest.mark.parametrize("eve,break_day,ticker", [
    ("2026-10-05", "2026-10-06", "SNDK"),
    ("2026-10-29", "2026-10-30", "PLTR"),
])
def test_wedge_drop_is_listed_as_a_setup_the_day_before_and_moves_on_the_break(eve, break_day, ticker):
    assert (ticker, WEDGE_SETUP) in _hits(eve) and (ticker, WEDGE) not in _hits(eve)
    assert (ticker, WEDGE_SETUP) not in _hits(break_day) and (ticker, WEDGE) in _hits(break_day)


@pytest.mark.parametrize("day", [
    "2026-09-28",  # near EMA20, but the top is inside the last 5 bars
    "2026-10-07",  # already below both EMAs since the day before
])
def test_setup_needs_a_lower_high_and_no_break_yet(day):
    assert ("SNDK", WEDGE_SETUP) not in _hits(day)


def test_setup_distance_and_extension_limits_decide():
    """INTC 10-05 closes 0.48 ATR above EMA20; PLTR 10-29 had extended 10.89%."""
    assert ("INTC", WEDGE_SETUP) not in _hits("2026-10-05")  # the 0.25 default (user, 2026-12-16)
    assert ("INTC", WEDGE_SETUP) in _hits("2026-10-05", setup_max_pos_atr=0.49)
    assert ("INTC", WEDGE_SETUP) not in _hits("2026-10-05", setup_max_pos_atr=0.47)
    assert ("PLTR", WEDGE_SETUP) in _hits("2026-10-29", extension_min_pct=10.8)
    assert ("PLTR", WEDGE_SETUP) not in _hits("2026-10-29", extension_min_pct=11.0)


def test_setup_base_includes_today_and_the_wedge_drops_does_not():
    def tight(day, setup):
        t = compute_short_setups(_klines(day), date.fromisoformat(day), P)
        return t[(t.ticker == "PLTR") & (t.setup == setup)].tight_atr.iloc[0]
    assert tight("2026-10-29", WEDGE_SETUP) == pytest.approx(0.28, abs=0.01)
    assert tight("2026-10-30", WEDGE) == pytest.approx(0.28, abs=0.01)  # the same five closes


# Every numeric crossback limit out of the way, so only the EMA state decides.
_WIDE = dict(
    crossback_min_pos_atr=-9, crossback_max_pos_atr=9, crossback_max_ema_gap_atr=9,
    crossback_min_drop_pct=0, crossback_max_retrace_pct=999, crossback_max_rel_volume=99,
)


def test_crossback_needs_ema10_below_ema20():
    assert ("SNDK", CROSSBACK) not in _hits("2026-08-28", **_WIDE)


def test_crossback_needs_a_falling_ema20():
    assert ("INTC", CROSSBACK) not in _hits("2026-08-11")


def test_crossback_needs_a_wedge_drop_that_passed_the_floors():
    """SNDK's ADR% was 4.84 on its 10-06 Wedge Drop and is above 4.9 now."""
    assert ("SNDK", CROSSBACK) in _hits("2026-10-28", min_adr_percent=4.8)
    assert ("SNDK", CROSSBACK) not in _hits("2026-10-28", min_adr_percent=4.9)
    t = compute_short_setups(_klines("2026-10-28"), date(2026, 10, 28), P)
    assert t.set_index("ticker").loc["SNDK", "adr_pct"] > 4.9


# Actual values. SNDK 10-06: extension 14.985, ADR 4.84. INTC 10-28: pos -0.460, EMA gap
# 0.806, drop 33.577, 4 bars since the low, 25.4% retraced, rel. volume 0.857,
# last Wedge Drop 14 sessions earlier.
@pytest.mark.parametrize("day,hit,ok,bad", [
    ("2026-10-06", ("SNDK", WEDGE), {"extension_min_pct": 14.9}, {"extension_min_pct": 15.1}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_adr_percent": 4.8}, {"min_adr_percent": 4.9}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_price": 207}, {"min_price": 208}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_avg_volume": 69e6}, {"min_avg_volume": 70e6}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_dollar_volume": 14.8e9}, {"min_dollar_volume": 15.0e9}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_pos_atr": -0.47}, {"crossback_min_pos_atr": -0.45}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_pos_atr": -0.45}, {"crossback_max_pos_atr": -0.47}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_ema_gap_atr": 0.82}, {"crossback_max_ema_gap_atr": 0.79}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_drop_pct": 33}, {"crossback_min_drop_pct": 34}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_min_days_since_low": 4}, {"crossback_min_days_since_low": 5}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_retrace_pct": 26}, {"crossback_max_retrace_pct": 25}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_max_rel_volume": 0.87}, {"crossback_max_rel_volume": 0.85}),
    ("2026-10-28", ("INTC", CROSSBACK), {"crossback_wedge_lookback": 14}, {"crossback_wedge_lookback": 13}),
])
def test_each_threshold_decides(day, hit, ok, bad):
    assert hit in _hits(day, **ok)
    assert hit not in _hits(day, **bad)


def test_price_floor_is_strict():
    close = float(_klines("2026-10-06")["SNDK"]["close"].iloc[-1])
    assert ("SNDK", WEDGE) not in _hits("2026-10-06", min_price=close)


def test_adr_is_the_projects_definition():
    """(High - Low) / Close, as `main._filter_adr_percent` — High / Low - 1
    reads higher, so the same 4.0 floor would be looser here."""
    bars = _klines("2026-10-06")["SNDK"].tail(20)
    expected = ((bars.high - bars.low) / bars.close).mean() * 100
    t = compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P)
    assert t.set_index("ticker").loc["SNDK", "adr_pct"] == pytest.approx(expected, abs=0.01)


# --- table -------------------------------------------------------------------


def test_rows_sorted_by_extension_and_carry_the_notes():
    t = compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P)
    assert list(t.columns) == COLUMNS
    assert list(t.ticker) == ["INTC", "SNDK"]  # 20.1 > 15.0
    assert t.set_index("ticker").loc["SNDK", "tight_atr"] == pytest.approx(0.90, abs=0.01)


def test_crossback_carries_its_wedge_drops_extension():
    t = compute_short_setups(_klines("2026-10-28"), date(2026, 10, 28), P)
    row = t[(t.ticker == "INTC") & (t.setup == CROSSBACK)].iloc[0]
    assert row.extension_pct == pytest.approx(20.14, abs=0.02)  # not that day's own 7.15


def test_crossback_extension_comes_from_the_latest_of_several_wedge_drops():
    t = compute_short_setups(_klines("2026-08-11"), date(2026, 8, 11), SetupParams(**_WIDE))
    row = t[(t.ticker == "SNDK") & (t.setup == CROSSBACK)].iloc[0]
    assert row.extension_pct == pytest.approx(16.21, abs=0.02)  # the earlier one: 25.52


@pytest.mark.parametrize("day,noted", [("2026-08-27", True), ("2026-10-06", False)])
def test_sma50_and_gap_down_notes(day, noted):
    row = compute_short_setups(_klines(day), date.fromisoformat(day), P).set_index("ticker").loc["SNDK"]
    assert bool(row.sma50_down) is noted and bool(row.gap_down) is noted


def test_halted_ticker_is_skipped():
    """SNDK's last bar is a genuine Wedge Drop, but not this session's."""
    k = _klines("2026-10-07")
    k["SNDK"] = _klines("2026-10-06")["SNDK"]
    assert "SNDK" not in set(compute_short_setups(k, date(2026, 10, 7), P).ticker)


def test_repeated_last_bar_does_not_hide_the_break():
    """Yahoo sometimes returns the latest day twice; "yesterday" would then
    already be below the EMAs."""
    k = {t: pd.concat([b, b.tail(1)], ignore_index=True) for t, b in _klines("2026-10-06").items()}
    assert set(compute_short_setups(k, date(2026, 10, 6), P).ticker) == {"SNDK", "INTC"}


def _close_only(b: pd.DataFrame) -> pd.DataFrame:
    return b[["time_key", "close"]]


def _last_volume_missing(b: pd.DataFrame) -> pd.DataFrame:
    b = b.copy()
    b.loc[b.index[-1], "volume"] = float("nan")
    return b


@pytest.mark.parametrize("damage", [_close_only, _last_volume_missing])
def test_mostly_unusable_universe_raises_instead_of_looking_quiet(damage):
    """Two real Wedge Drops that day: an empty table would read as "no hits"."""
    k = {t: damage(b) for t, b in _klines("2026-10-06").items()}
    with pytest.raises(RuntimeError, match="0/3"):
        compute_short_setups(k, date(2026, 10, 6), P)


def test_unusable_klines_do_not_cost_the_others():
    k = _klines("2026-10-06")
    k["CLOSEONLY"] = k["SNDK"][["time_key", "close"]]
    k["SHORT"] = k["SNDK"].tail(89)
    k["NONE"] = None
    k["OK"] = k["PLTR"]
    gap = k["INTC"].copy()
    gap.loc[gap.index[50], "high"] = float("nan")
    k["INTC"] = gap
    assert set(compute_short_setups(k, date(2026, 10, 6), P).ticker) == {"SNDK", "INTC"}


def test_a_ticker_that_raises_is_warned_about_and_costs_only_itself(monkeypatch, caplog):
    real = us_short_setups._ticker_rows
    monkeypatch.setattr(
        us_short_setups, "_ticker_rows", lambda t, *a: 1 / 0 if t == "PLTR" else real(t, *a)
    )
    assert set(compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P).ticker) == {"SNDK", "INTC"}
    assert "1 ticker(s) failed" in caplog.text and "ZeroDivisionError" in caplog.text


def test_every_ticker_raising_is_an_error(monkeypatch):
    monkeypatch.setattr(us_short_setups, "_ticker_rows", lambda *a: 1 / 0)
    with pytest.raises(RuntimeError, match="0/3"):
        compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P)


def test_empty_result_keeps_the_columns():
    assert list(compute_short_setups({}, date(2026, 10, 6), P).columns) == COLUMNS


# --- published CSV -----------------------------------------------------------


@pytest.mark.parametrize("klines_day", ["2026-10-06", None])  # hits / zero hits
def test_csv_round_trip_keeps_session_and_rows(klines_day):
    d = date(2026, 10, 6)
    t = compute_short_setups(_klines(klines_day) if klines_day else {}, d, P)
    session, back = parse_csv(render_csv(t, d))
    assert session == d
    assert list(back.columns) == COLUMNS
    assert back.to_dict("records") == t.to_dict("records")


def test_ticker_named_NA_survives_the_round_trip():
    t = pd.DataFrame([["NA", WEDGE, 12.0, 30.0, 5.0, 6e7, 0.8, True, False]], columns=COLUMNS)
    assert list(parse_csv(render_csv(t, date(2026, 10, 6)))[1].ticker) == ["NA"]


@pytest.mark.parametrize("bad", [
    "",
    "<html>404</html>",
    "# session=oops\nticker\n",
    "# session=2026-10-06\n",
    "# session=2026-10-06\nfoo,bar\n1,2\n",
])
def test_parse_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        parse_csv(bad)


# --- local lists (us-eod) ----------------------------------------------------

ROWS = [("INTC", WEDGE, 20.1), ("SNDK", WEDGE, 15.0), ("ABC", CROSSBACK, 31.0), ("XYZ", WEDGE_SETUP, 25.0)]
NONE = {WEDGE_SETUP: [], WEDGE: [], CROSSBACK: []}


def _csv(session: str, rows) -> str:
    table = pd.DataFrame(
        [[t, setup, ext, 100.0, 5.0, 6e7, 0.8, True, False] for t, setup, ext in rows], columns=COLUMNS
    )
    return render_csv(table, date.fromisoformat(session))


@pytest.fixture
def served(monkeypatch):
    """`served({run_date: body | None | Exception})` replaces the HTTP GET;
    an unlisted date is a 404. Futu is unavailable unless a test says so."""
    files: dict = {}

    def get(url: str):
        serve.urls.append(url)
        body = files.get(url.rsplit("/", 1)[1].removesuffix(".csv"))
        if isinstance(body, Exception):
            raise body
        return body

    def serve(new: dict) -> None:
        files.clear()
        files.update(new)

    serve.urls = []
    monkeypatch.setattr(us_short_setups, "_get_text", get)
    monkeypatch.setattr(us_short_setups, "expected_session", lambda: date(2026, 10, 6))
    monkeypatch.setattr(us_short_setups, "get_market_caps_futu", lambda *a, **k: None)
    return serve


def _run(tmp_path: Path, enabled: bool = True, synced: list | None = None) -> dict[str, list[str]]:
    import main

    def sync(config, key, tickers, market):
        if synced is not None:
            synced.append((key, tickers, market))

    return us_short_setups.run_us_short_setups(
        {"us_short_setups": {"enabled": enabled}, "futu": {"enabled": True}},
        tmp_path, date(2026, 10, 7), "comma",
        write_watchlist=main.write_watchlist, write_webull=main._write_webull,
        futu_sync=sync, tv_sync=sync,
    )


def test_writes_the_lists_strongest_extension_first(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    synced: list = []
    assert _run(tmp_path, synced=synced) == {
        WEDGE_SETUP: ["XYZ"], WEDGE: ["INTC", "SNDK"], CROSSBACK: ["ABC"],
    }
    us = tmp_path / "TV/US"
    assert (us / "2026_10_07_WedgeDrop.txt").read_text() == "INTC,SNDK\n"
    assert (us / "2026_10_07_WedgeDropSetup.txt").read_text() == "XYZ\n"
    assert (us / "2026_10_07_EMACrossback.txt").read_text() == "ABC\n"
    assert (tmp_path / "Webull/US/2026_10_07_WedgeDrop.txt").read_text() == "INTC\nSNDK\n"
    assert ("us_wedge_drop", ["INTC", "SNDK"], "US") in synced
    assert ("us_ema_crossback", ["ABC"], "US") in synced
    assert ("us_wedge_drop_setup", ["XYZ"], "US") in synced


def test_previous_file_is_used_only_when_its_session_is_current(served, tmp_path):
    served({"2026-10-07": None, "2026-10-06": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == ["INTC", "SNDK"]


def test_stale_session_writes_nothing_and_warns(served, tmp_path, caplog):
    """Yesterday's break is not today's signal: no stale fallback."""
    served({"2026-10-07": _csv("2026-10-05", ROWS)})
    assert _run(tmp_path) == NONE
    assert not list(tmp_path.rglob("*.txt"))
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("2026-10-05" in m and "2026-10-06" in m for m in warned)


@pytest.mark.parametrize("body", ["<html>oops</html>", OSError("down")])
def test_bad_body_or_network_error_is_soft(served, tmp_path, body):
    served({"2026-10-07": body})
    assert _run(tmp_path) == NONE


def test_zero_hit_rerun_keeps_the_earlier_file(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    _run(tmp_path)
    served({"2026-10-07": _csv("2026-10-06", [])})
    _run(tmp_path)
    assert (tmp_path / "TV/US/2026_10_07_WedgeDrop.txt").read_text() == "INTC,SNDK\n"


def test_zero_hits_is_not_reported_as_missing(served, tmp_path, caplog):
    served({"2026-10-07": _csv("2026-10-06", [])})
    assert _run(tmp_path) == NONE
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize("caps,kept", [
    (None, ["INTC", "SNDK"]),  # Futu unavailable
    ({"INTC": 4e11}, ["INTC", "SNDK"]),  # SNDK unknown → kept
    ({"INTC": 4e11, "SNDK": 2.9e8}, ["INTC"]),
    ({"INTC": 4e11, "SNDK": 3.0e8}, ["INTC", "SNDK"]),
])
def test_market_cap_floor_drops_only_known_small_caps(served, tmp_path, monkeypatch, caps, kept):
    monkeypatch.setattr(us_short_setups, "get_market_caps_futu", lambda *a, **k: caps)
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == kept


def test_disabled_does_not_fetch(served, tmp_path):
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path, enabled=False) == NONE
    assert served.urls == []


def test_master_is_neither_read_nor_written(served, tmp_path):
    master = tmp_path / "state/eod_seen_US.txt"
    master.parent.mkdir()
    master.write_text("INTC\n")
    served({"2026-10-07": _csv("2026-10-06", ROWS)})
    assert _run(tmp_path)[WEDGE] == ["INTC", "SNDK"]
    assert master.read_text() == "INTC\n"


def test_main_calls_it_softly_before_the_etf_step():
    src = (ROOT / "main.py").read_text()
    call, etf = src.index("run_us_short_setups("), src.index("# --- ETF 3M RS ranking")
    assert call < etf and "[Short setups] failed" in src[call:etf]


# --- config ------------------------------------------------------------------


def test_config_section_matches_the_defaults():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    assert is_enabled(cfg) and params_from_config(cfg) == P
    assert not is_enabled({})


def test_sync_mappings_ship_commented_out():
    text = (ROOT / "config.toml").read_text()
    cfg = tomllib.loads(text)
    for section in (cfg["futu"]["groups"], cfg["tv_sync"]["lists"]):
        assert not {"us_wedge_drop_setup", "us_wedge_drop", "us_ema_crossback"} & set(section)
    for key in ("us_wedge_drop_setup", "us_wedge_drop ", "us_ema_crossback"):
        assert text.count(f"# {key}") == 2
