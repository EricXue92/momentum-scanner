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


def test_break_without_lower_high_is_not_a_wedge_drop():
    assert ("PLTR", WEDGE) not in _hits("2026-10-16")  # the top is inside the prior 5 bars


# Actual values. SNDK 10-06: extension 14.985. INTC 10-28: pos -0.460, EMA gap
# 0.806, drop 33.577, 4 bars since the low, 25.4% retraced, rel. volume 0.857,
# last Wedge Drop 14 sessions earlier.
@pytest.mark.parametrize("day,hit,ok,bad", [
    ("2026-10-06", ("SNDK", WEDGE), {"extension_min_pct": 14.9}, {"extension_min_pct": 15.1}),
    ("2026-10-06", ("SNDK", WEDGE), {"min_adr_percent": 4.9}, {"min_adr_percent": 5.1}),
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


def test_halted_ticker_is_skipped():
    """Its last bar is a genuine Wedge Drop, but not this session's."""
    assert compute_short_setups(_klines("2026-10-06"), date(2026, 10, 7), P).empty


def test_unusable_klines_do_not_cost_the_others():
    k = _klines("2026-10-06")
    k["CLOSEONLY"] = k["SNDK"][["time_key", "close"]]
    k["SHORT"] = k["SNDK"].tail(89)
    k["NONE"] = None
    gap = k["INTC"].copy()
    gap.loc[gap.index[50], "high"] = float("nan")
    k["INTC"] = gap
    assert set(compute_short_setups(k, date(2026, 10, 6), P).ticker) == {"SNDK", "INTC"}


def test_tickers_that_raise_are_counted_in_a_warning(monkeypatch, caplog):
    """An empty table caused by a bug must not look like a quiet day."""
    monkeypatch.setattr(us_short_setups, "_ticker_rows", lambda *a: 1 / 0)
    assert compute_short_setups(_klines("2026-10-06"), date(2026, 10, 6), P).empty
    assert "3 ticker(s) failed" in caplog.text and "ZeroDivisionError" in caplog.text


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


# --- config ------------------------------------------------------------------


def test_config_section_matches_the_defaults():
    cfg = tomllib.loads((ROOT / "config.toml").read_text())
    assert is_enabled(cfg) and params_from_config(cfg) == P
    assert not is_enabled({})
