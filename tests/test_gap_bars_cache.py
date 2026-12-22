"""Per-day cache of the morning-gap daily bars (2026-12-18).

Every morning-gap gate that reads daily bars — dollar volume, ADR%, SMA50 /
SMA200, the 20-day average volume — is built from COMPLETED sessions only, so
its inputs are fixed before the open. Each scan used to download them again
from Yahoo (~9s, throttle-prone) for whatever Futu had just discovered. The
cache keeps a ticker's completed bars for the rest of the day; a later scan
downloads only the names it has not seen.
"""

import pickle
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import gap_bars_cache
import main
from cleanup import cleanup_old_outputs
from futu_sync import GapQuote

TODAY = date(2026, 12, 18)
FIELDS = ["Open", "High", "Low", "Close", "Volume"]


def _bars(close: float = 100.0, volume: float = 2_000_000.0, *, bars: int = 260,
          end: str = "2026-12-17", today_row: bool = False) -> pd.DataFrame:
    """One ticker's flat daily frame: completed sessions up to ``end``, plus
    today's partial bar when ``today_row``."""
    idx = pd.bdate_range(end=end, periods=bars)
    df = pd.DataFrame({"Open": close, "High": close * 1.05, "Low": close * 0.95,
                       "Close": close, "Volume": volume}, index=idx)
    if today_row:
        df.loc[pd.Timestamp(TODAY)] = [close, close, close, close, 12_345.0]
    return df


def _batch(frames: dict[str, pd.DataFrame], asked: list[str] | None = None) -> pd.DataFrame:
    """The runtime shape of ``_yf_download_with_retry``: flat when ONE ticker
    was asked for, otherwise a (ticker, field) MultiIndex in which a ticker
    Yahoo has nothing for is all-NaN columns."""
    asked = list(frames) if asked is None else asked
    if len(asked) == 1:
        return frames[asked[0]]
    index = sorted(set().union(*(f.index for f in frames.values())))
    empty = pd.DataFrame(np.nan, index=index, columns=FIELDS)
    return pd.concat({t: frames[t].reindex(index) if t in frames else empty for t in asked}, axis=1)


class _Yahoo:
    """Fake download: serves ``frames``, records what was asked for."""

    def __init__(self, frames: dict[str, pd.DataFrame]):
        self.frames = frames
        self.calls: list[list[str]] = []

    def __call__(self, tickers):
        self.calls.append(list(tickers))
        hit = {t: self.frames[t] for t in tickers if t in self.frames}
        return _batch(hit, list(tickers)) if hit else None


def _path(tmp_path: Path) -> Path:
    return gap_bars_cache.cache_path(tmp_path, "US", TODAY)


# --- off ---


def test_without_a_cache_path_the_download_is_returned_untouched(tmp_path):
    yahoo = _Yahoo({"AAA": _bars()})
    out = gap_bars_cache.daily_bars(["AAA"], None, TODAY, yahoo)
    assert out is yahoo.frames["AAA"] and yahoo.calls == [["AAA"]]
    assert not any(tmp_path.iterdir())


# --- hit / miss ---


def test_second_scan_reads_the_cache_and_downloads_nothing(tmp_path):
    yahoo = _Yahoo({"AAA": _bars(100), "BBB": _bars(50)})
    first = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    second = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    assert yahoo.calls == [["AAA", "BBB"]]
    pd.testing.assert_frame_equal(first, second)
    assert float(second["BBB"]["Close"].iloc[-1]) == 50.0


def test_later_scan_downloads_only_the_names_it_has_not_seen(tmp_path):
    yahoo = _Yahoo({"AAA": _bars(), "BBB": _bars(), "CCC": _bars(30)})
    gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    out = gap_bars_cache.daily_bars(["BBB", "CCC"], _path(tmp_path), TODAY, yahoo)
    assert yahoo.calls == [["AAA", "BBB"], ["CCC"]]
    assert list(out.columns.get_level_values(0).unique()) == ["BBB", "CCC"]
    assert float(out["CCC"]["Close"].iloc[-1]) == 30.0


def test_one_new_name_arrives_as_a_flat_frame_and_is_still_cached(tmp_path):
    yahoo = _Yahoo({"AAA": _bars(), "BBB": _bars(7)})
    gap_bars_cache.daily_bars(["AAA"], _path(tmp_path), TODAY, yahoo)       # flat
    out = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)  # flat again
    assert yahoo.calls == [["AAA"], ["BBB"]]
    assert isinstance(out.columns, pd.MultiIndex)
    assert float(out["BBB"]["Close"].iloc[-1]) == 7.0
    gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    assert len(yahoo.calls) == 2


def test_a_new_day_starts_from_an_empty_cache(tmp_path):
    yahoo = _Yahoo({"AAA": _bars()})
    gap_bars_cache.daily_bars(["AAA"], _path(tmp_path), TODAY, yahoo)
    nxt = date(2026, 12, 21)
    gap_bars_cache.daily_bars(["AAA"], gap_bars_cache.cache_path(tmp_path, "US", nxt), nxt, yahoo)
    assert len(yahoo.calls) == 2
    assert gap_bars_cache.cache_path(tmp_path, "HK", TODAY) != _path(tmp_path)


# --- only completed sessions are kept ---


def test_todays_partial_bar_is_never_stored_or_served(tmp_path):
    yahoo = _Yahoo({"AAA": _bars(today_row=True), "BBB": _bars(today_row=True)})
    out = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    assert out.index.max() == pd.Timestamp("2026-12-17")
    again = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    assert again.index.max() == pd.Timestamp("2026-12-17")


def test_a_last_bar_with_no_close_is_used_now_but_downloaded_again(tmp_path):
    # Yahoo sometimes publishes the latest daily row with a NaN Close
    # (→ decisions 2026-09-22); freezing that for the day would be wrong.
    broken = _bars()
    broken.loc[broken.index[-1], "Close"] = np.nan
    yahoo = _Yahoo({"AAA": _bars(), "BAD": broken})
    out = gap_bars_cache.daily_bars(["AAA", "BAD"], _path(tmp_path), TODAY, yahoo)
    assert "BAD" in out.columns.get_level_values(0)
    yahoo.frames["BAD"] = _bars(55)
    out = gap_bars_cache.daily_bars(["AAA", "BAD"], _path(tmp_path), TODAY, yahoo)
    assert yahoo.calls == [["AAA", "BAD"], ["BAD"]]
    assert float(out["BAD"]["Close"].iloc[-1]) == 55.0


def test_a_series_a_session_behind_its_peers_is_not_cached(tmp_path):
    yahoo = _Yahoo({"AAA": _bars(), "LAG": _bars(end="2026-12-16")})
    gap_bars_cache.daily_bars(["AAA", "LAG"], _path(tmp_path), TODAY, yahoo)
    gap_bars_cache.daily_bars(["AAA", "LAG"], _path(tmp_path), TODAY, yahoo)
    assert yahoo.calls == [["AAA", "LAG"], ["LAG"]]


# --- failures ---


def test_a_name_yahoo_has_nothing_for_comes_back_as_empty_columns(tmp_path):
    # Runtime shape: a failed ticker of a batch is all-NaN columns, and every
    # filter drops it with its own "insufficient data" line.
    yahoo = _Yahoo({"AAA": _bars()})
    out = gap_bars_cache.daily_bars(["AAA", "NOPE"], _path(tmp_path), TODAY, yahoo)
    assert out["NOPE"]["Close"].dropna().empty
    gap_bars_cache.daily_bars(["AAA", "NOPE"], _path(tmp_path), TODAY, yahoo)
    assert yahoo.calls == [["AAA", "NOPE"], ["NOPE"]]      # asked again, AAA is not


def test_failed_download_still_serves_the_cached_names(tmp_path):
    yahoo = _Yahoo({"AAA": _bars()})
    gap_bars_cache.daily_bars(["AAA"], _path(tmp_path), TODAY, yahoo)
    out = gap_bars_cache.daily_bars(["AAA", "NEW"], _path(tmp_path), TODAY, lambda t: None)
    assert float(out["AAA"]["Close"].iloc[-1]) == 100.0
    assert out["NEW"]["Close"].dropna().empty


def test_failed_download_with_nothing_cached_is_none(tmp_path):
    assert gap_bars_cache.daily_bars(["AAA"], _path(tmp_path), TODAY, lambda t: None) is None
    assert not _path(tmp_path).exists()


@pytest.mark.parametrize("junk", [
    b"not a pickle at all",               # truncated / foreign file
    pickle.dumps(["AAA", "BBB"]),         # loads, but is not a ticker -> frame dict
    pickle.dumps({"AAA": "yesterday"}),   # a dict whose values are not frames
])
def test_unreadable_cache_file_is_ignored_and_replaced(tmp_path, junk):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(junk)
    yahoo = _Yahoo({"AAA": _bars(), "BBB": _bars()})
    out = gap_bars_cache.daily_bars(["AAA", "BBB"], path, TODAY, yahoo)
    assert out is not None and yahoo.calls == [["AAA", "BBB"]]
    gap_bars_cache.daily_bars(["AAA", "BBB"], path, TODAY, yahoo)
    assert len(yahoo.calls) == 1


def test_a_cache_write_failure_does_not_cost_the_scan(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(gap_bars_cache, "_write", boom)
    out = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY,
                                    _Yahoo({"AAA": _bars(), "BBB": _bars()}))
    assert out is not None


# --- the gates read the same numbers from a cached frame ---


def test_filters_agree_on_the_fresh_and_the_cached_frame(tmp_path):
    frames = {"AAA": _bars(100, today_row=True), "THIN": _bars(100, 10.0, today_row=True),
              "IPO": _bars(40, bars=120, today_row=True)}
    fresh = _batch(frames)
    gap_bars_cache.daily_bars(list(frames), _path(tmp_path), TODAY, _Yahoo(frames))
    cached = gap_bars_cache.daily_bars(list(frames), _path(tmp_path), TODAY, lambda t: None)
    names = list(frames)
    for data in (fresh, cached):
        assert main._filter_avg_volume(names, data, 1_000_000, 20, TODAY) == ["AAA", "IPO"]
        assert main._filter_adr_percent(names, data, 4.0, 20, TODAY) == names
        assert main._filter_dollar_volume_from_data(
            names, data, 50_000_000, True, TODAY, False) == ["AAA", "IPO"]


# --- wiring ---


def _scan(monkeypatch, tmp_path, *, hk: bool, calls: list):
    tickers = ["AAA.HK", "BBB.HK"] if hk else ["AAA", "BBB"]
    today = pd.Timestamp.now(tz="Asia/Hong_Kong" if hk else "America/New_York").date()
    # Last business day before today. bdate_range(end=<weekend day>, periods=1)
    # is empty, which failed this test every Sunday and Monday.
    end = pd.Timestamp(today) - pd.offsets.BDay(1)
    frames = {t: _bars(end=f"{end:%Y-%m-%d}") for t in tickers}

    def download(names, **kw):
        calls.append(list(names))
        return _batch({t: frames[t] for t in names})

    quotes = {t: GapQuote(price=110.0, gap=10.0) for t in tickers}
    monkeypatch.setattr(main, "_yf_download_with_retry", download)
    monkeypatch.setattr(main, "intraday_cumulative_volume_futu", lambda t, *a, **k: list(t))
    cfg = {"scan_offsets": [10], "min_dollar_volume": 100_000_000,
           "min_adr_percent": 4.0, "min_avg_volume": 1_000_000}
    if hk:
        monkeypatch.setattr(main, "_get_hkt_scan_offset", lambda *a, **k: 10)
        monkeypatch.setattr(main, "discover_hk_morning_gap_candidates", lambda **k: quotes)
        return main.run_hk_morning_gap(cfg, futu_cfg={"enabled": True}, cache_dir=tmp_path)
    monkeypatch.setattr(main, "_get_et_scan_offset", lambda *a, **k: 10)
    monkeypatch.setattr(main, "discover_morning_gap_candidates", lambda **k: quotes)
    return main.run_morning_gap(cfg, futu_cfg={"enabled": True}, cache_dir=tmp_path)


@pytest.mark.parametrize("hk", [False, True])
def test_second_scan_of_the_day_does_not_touch_yahoo(monkeypatch, tmp_path, hk):
    calls: list = []
    first = _scan(monkeypatch, tmp_path, hk=hk, calls=calls)
    second = _scan(monkeypatch, tmp_path, hk=hk, calls=calls)
    assert len(calls) == 1
    assert first == second and len(first[1]) == 2
    assert len(list(tmp_path.glob(f"gap_daily_bars_{'HK' if hk else 'US'}_*.pkl"))) == 1


def test_cache_dir_follows_the_config_switch(tmp_path):
    assert main._gap_cache_dir({}, tmp_path) == tmp_path / "state"
    assert main._gap_cache_dir({"cache_daily_bars": True}, tmp_path) == tmp_path / "state"
    assert main._gap_cache_dir({"cache_daily_bars": False}, tmp_path) is None


def test_shipped_config_has_the_cache_on_in_both_markets():
    import tomllib
    with open(Path(__file__).resolve().parents[1] / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["morning_gap"]["cache_daily_bars"] is True
    assert cfg["hk_morning_gap"]["cache_daily_bars"] is True


# --- retention ---


def test_cleanup_keeps_today_and_yesterday_only(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    for name in ("gap_daily_bars_US_2026_12_18.pkl", "gap_daily_bars_HK_2026_12_17.pkl",
                 "gap_daily_bars_US_2026_12_16.pkl", "gap_daily_bars_HK_2026_12_10.pkl"):
        (state / name).write_bytes(b"x")
    cleanup_old_outputs(tmp_path, TODAY)
    assert sorted(p.name for p in state.iterdir()) == [
        "gap_daily_bars_HK_2026_12_17.pkl", "gap_daily_bars_US_2026_12_18.pkl"]


def test_cached_bars_are_bit_identical_to_the_downloaded_ones(tmp_path):
    odd = _bars(100)
    odd["Close"] = [100 / 3 + i * 0.1 for i in range(len(odd))]      # awkward floats
    odd["Volume"] = odd["Volume"].astype("int64")                    # Yahoo's dtype
    yahoo = _Yahoo({"AAA": odd, "BBB": _bars()})
    first = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, yahoo)
    second = gap_bars_cache.daily_bars(["AAA", "BBB"], _path(tmp_path), TODAY, lambda t: None)
    pd.testing.assert_frame_equal(first, second, check_exact=True)
    assert second["AAA"]["Close"].tolist() == odd["Close"].tolist()
