"""main._us_ipo_kept — the US IPO pool (drops ∪ Futu listings ∪ Finviz
IPO-date screen) through the ladder. No network, no OpenD: every source is
replaced."""

import tomllib
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import main
import us_rs_3m
from finviz_screener import FinvizFilterError
from futu_sync import IpoListing

_REAL_RUN_SCREENER = main.run_screener      # the `world` fixture replaces it

SETTINGS = {
    "min_market_cap": 300_000_000,
    "min_price": 20.0,
    "min_avg_volume": 500_000,
    "min_dollar_volume": 100_000_000,
    "min_adr_percent": 4.0,
    "ipo_min_perf_4w": 20.0,
    "min_rs_percentile_3m": 90,
}
CFG = {
    "futu": {"enabled": True},
    "us_ipo": {
        "enabled": True,
        "max_listing_age_days": 365,
        "exchanges": ["US_NASDAQ", "US_NYSE", "US_AMEX"],
        "filters": ["ind_stocksonly", "ipodate_prevyear"],
    },
}
S = date(2026, 11, 19)
BAR = {"open": 111.50, "high": 115.10, "low": 92.72, "close": 97.17,
       "volume": 857_312_300.0}


def _kline(n=5, close=50.0):
    """A listing that clears every floor: $50, 5M shares, ±5% range."""
    return pd.DataFrame({
        "time_key": pd.date_range(end="2026-11-18", periods=n, freq="B"),
        "open": [close] * n, "high": [close * 1.05] * n, "low": [close * 0.95] * n,
        "close": [close] * n, "volume": [5_000_000.0] * n,
    })


class _World:
    """What the outside would answer; the test sets fields, `patched` wires them."""

    def __init__(self):
        self.listings: dict | None = {}
        self.finviz: list[str] = []
        self.finviz_caps: dict[str, float] = {}
        self.futu_caps: dict | None = {}
        self.klines: dict[str, pd.DataFrame] = {}
        self.finviz_error: Exception | None = None
        self.fetch_error: Exception | None = None
        self.fetched: list[str] | None = None
        self.calls: list[str] = []


@pytest.fixture
def world(monkeypatch):
    w = _World()

    def discover(*a, **kw):
        w.calls.append("discover")
        return w.listings

    def screener(filters, signal=None, capture_caps=None):
        w.calls.append("screener")
        if w.finviz_error:
            raise w.finviz_error
        if capture_caps is not None:
            capture_caps.update(w.finviz_caps)
        return list(w.finviz)

    def caps(tickers, market, host="127.0.0.1", port=11111):
        if w.futu_caps is None:
            return None
        return {t: w.futu_caps[t] for t in tickers if t in w.futu_caps}

    def fetch(tickers, **kw):
        w.fetched = list(tickers)
        if w.fetch_error:
            raise w.fetch_error
        return {t: w.klines[t].copy() for t in tickers if t in w.klines}

    monkeypatch.setattr(main, "discover_us_recent_listings", discover)
    monkeypatch.setattr(main, "run_screener", screener)
    monkeypatch.setattr(main, "get_market_caps_futu", caps)
    monkeypatch.setattr(us_rs_3m, "fetch_us_klines_yf", fetch)
    monkeypatch.setattr(us_rs_3m, "_fetch_spy_kline", lambda **kw: None)
    return w


def _run(world, drops=(), finviz_caps=None, rs_table=None, config=CFG,
         today_et=S, market_open=False, session=S, **kw):
    return main._us_ipo_kept(
        config, SETTINGS, set(drops), {} if finviz_caps is None else finviz_caps,
        rs_table, None, today_et=today_et, market_open=market_open, session=session,
        **kw,
    )


def test_first_day_listing_kept_from_snapshot_bar(world):
    world.listings = {"ANT": IpoListing(S, 3.5e11, BAR)}      # Yahoo has no bar yet
    assert _run(world) == ["ANT"]


def test_snapshot_bar_not_used_while_market_open(world):
    # Listed on the last completed session (listing_date == session), no Yahoo
    # bar, us-eod run by hand the next morning during market hours: only the
    # market_open guard keeps today's intraday snapshot from being stamped as
    # yesterday's bar. (A session mismatch would return [] on its own.)
    world.listings = {"ANT": IpoListing(S, 3.5e11, BAR)}
    assert _run(world, today_et=date(2026, 11, 20), market_open=True, session=S) == []


def test_open_session_bar_is_trimmed(world):
    # One completed bar that fails the price floor, then today's partial bar
    # that would pass: judged on the completed one.
    df = _kline(n=2)
    df["time_key"] = [pd.Timestamp("2026-11-18"), pd.Timestamp("2026-11-19")]
    df.loc[0, ["open", "high", "low", "close"]] = [10.0, 10.5, 9.5, 10.0]
    world.listings = {"NEW": IpoListing(date(2026, 11, 18), 5e9, None)}
    world.klines = {"NEW": df}
    assert _run(world, market_open=True, session=date(2026, 11, 18)) == []
    assert _run(world, market_open=False) == ["NEW"]


def _kline_ending(day, n=1):
    df = _kline(n=n)
    df["time_key"] = pd.date_range(end=day, periods=n, freq="B")
    return df


def test_name_that_stopped_trading_is_not_an_ipo(world):
    # 2026-12-25, IRDM: acquired, last trade 6 sessions back, still on the
    # Finviz Leaders screens. Yahoo kept one bar → "insufficient data" →
    # `ipo_drops`; it was out of the RS table, and the one old bar cleared
    # every floor of a ladder that has no minimum history.
    world.klines = {"IRDM": _kline_ending("2026-11-11")}
    world.futu_caps = {"IRDM": 5e9}
    assert _run(world, drops={"IRDM"}) == []


def test_one_session_of_yahoo_lag_is_not_stale(world):
    # Yahoo can lack the latest session's bar for hours after the close (→
    # decisions 2026-12-24): a series ending one session back is still live.
    world.finviz = ["LAG", "GONE"]
    world.finviz_caps = {"LAG": 5e9, "GONE": 5e9}
    world.klines = {"LAG": _kline_ending("2026-11-18"), "GONE": _kline_ending("2026-11-17")}
    assert _run(world) == ["LAG"]


def test_stale_cutoff_skips_the_weekend(world):
    world.finviz = ["FRI", "THU"]
    world.finviz_caps = {"FRI": 5e9, "THU": 5e9}
    world.klines = {"FRI": _kline_ending("2026-11-20"), "THU": _kline_ending("2026-11-19")}
    assert _run(world, today_et=date(2026, 11, 23), session=date(2026, 11, 23)) == ["FRI"]


def test_no_session_means_no_stale_check(world):
    # The NYSE calendar raised in us-eod: the step still runs, unchecked.
    world.finviz = ["OLD"]
    world.finviz_caps = {"OLD": 5e9}
    world.klines = {"OLD": _kline_ending("2026-11-11")}
    assert _run(world, session=None) == ["OLD"]


def test_three_sources_are_unioned(world):
    world.listings = {"BBB": IpoListing(date(2026, 11, 2), 5e9, None)}
    world.finviz = ["CCC"]
    world.finviz_caps = {"CCC": 5e9}
    world.futu_caps = {"AAA": 5e9}
    world.klines = {t: _kline() for t in ("AAA", "BBB", "CCC")}
    assert _run(world, drops={"AAA"}) == ["AAA", "BBB", "CCC"]
    assert world.fetched == ["AAA", "BBB", "CCC"]


def test_futu_cap_overrides_finviz_cap(world):
    world.finviz = ["X"]
    world.finviz_caps = {"X": 1e8}        # below the floor
    world.futu_caps = {"X": 5e9}
    world.klines = {"X": _kline()}
    assert _run(world) == ["X"]


def test_finviz_cap_used_when_futu_has_none(world):
    world.finviz = ["X"]
    world.finviz_caps = {"X": 5e9}
    world.futu_caps = None                # OpenD down
    world.klines = {"X": _kline()}
    assert _run(world) == ["X"]


def test_rs_table_guard_applies_to_drops_only(world):
    world.listings = {"LST": IpoListing(date(2026, 6, 1), 5e9, None)}
    world.klines = {"LST": _kline(), "OLD": _kline()}
    world.futu_caps = {"OLD": 5e9}
    rs_table = {"OLD": 95, "LST": 95}
    assert _run(world, drops={"OLD"}, rs_table=rs_table) == ["LST"]
    assert world.fetched == ["LST"]


def test_other_sources_failing_is_soft(world):
    world.listings = None                              # OpenD unreachable
    world.finviz_error = RuntimeError("finviz down")
    world.futu_caps = {"AAA": 5e9}
    world.klines = {"AAA": _kline()}
    assert _run(world, drops={"AAA"}) == ["AAA"]


def _finviz_check(world, monkeypatch, tmp_path, inner):
    """Run the step with the real `run_screener` (so the tally counts) over
    `inner` as the Finviz edge, and the real broken-Finviz check as the
    callback us-eod passes. Returns the detail strings that were pushed."""
    pushed: list[str] = []
    monkeypatch.setattr(main, "run_screener", _REAL_RUN_SCREENER)
    monkeypatch.setattr(main, "_run_screener", inner)
    monkeypatch.setattr(
        main, "notify_finviz_broken",
        lambda mode, detail, config, output_dir, today: pushed.append(detail),
    )
    _run(world, finviz_check=lambda: main._alert_if_finviz_broken(
        "us-eod", CFG, tmp_path, "2026_11_19"))
    return pushed


def test_unknown_ipo_filter_code_is_alerted(world, monkeypatch, tmp_path):
    # The IPO-date screen runs after us-eod's own broken-Finviz check: a code
    # Finviz stops recognising must not be a WARNING only, since this leg is
    # the fallback for an OpenD outage.
    main._finviz_tally.reset()

    def rejected(filters, signal=None, capture_caps=None):
        raise FinvizFilterError(["ipodate_prevyear"])

    pushed = _finviz_check(world, monkeypatch, tmp_path, rejected)
    assert len(pushed) == 1 and "ipodate_prevyear" in pushed[0]


def test_ipo_finviz_check_ignores_earlier_screens(world, monkeypatch, tmp_path):
    # What the run's own check has already reported (13 empty screens, an
    # unknown code in another group) is not reported a second time.
    main._finviz_tally.reset()
    main._finviz_tally.screens = 13
    main._finviz_tally.unknown_filters = {"ta_perf_52w150o"}

    pushed = _finviz_check(
        world, monkeypatch, tmp_path,
        lambda filters, signal=None, capture_caps=None: ["ANT"],
    )
    assert pushed == []


def test_pool_off_without_section(world):
    world.futu_caps = {"AAA": 5e9}
    world.klines = {"AAA": _kline()}
    assert _run(world, drops={"AAA"}, config={"futu": {"enabled": True}}) == ["AAA"]
    assert world.calls == []


def test_futu_leg_skipped_when_futu_disabled(world):
    world.finviz = ["CCC"]
    world.finviz_caps = {"CCC": 5e9}
    world.klines = {"CCC": _kline()}
    cfg = {**CFG, "futu": {"enabled": False}}
    assert _run(world, config=cfg) == ["CCC"]
    assert world.calls == ["screener"]


def test_no_candidates_fetches_nothing(world):
    assert _run(world) == []
    assert world.fetched is None


def test_whole_step_is_soft(world):
    world.finviz = ["CCC"]
    world.fetch_error = RuntimeError("yahoo down")
    assert _run(world) == []


def test_real_config_us_ipo_section():
    cfg = tomllib.loads(Path("config.toml").read_text(encoding="utf-8"))
    ipo = cfg["us_ipo"]
    assert ipo["enabled"] is True and ipo["max_listing_age_days"] == 365
    assert "ipodate_prevyear" in ipo["filters"] and "ind_stocksonly" in ipo["filters"]
    assert ipo["exchanges"] == cfg["morning_gap"]["exchanges"]
