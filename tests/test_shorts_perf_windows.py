"""Shorts performance windows are exactly 10 / 15 / 20 trading days.

The filter used to read `closes.iloc[-N]` with N = 10 / 15 / 22, which is the
close 9 / 14 / 21 sessions back: the 2- and 3-week windows were one session
short and the 4-week one a session long (US `filter_shorts` and HK
`filter_hk_shorts` alike). Each series below is flat except for ONE lower
close, so exactly one look-back distance sees a gain above the threshold.
"""
import pandas as pd
import pytest

import hk_eod
import main

_N_ROWS = 60
# Sessions back of the single low close -> does a large cap (+50% needed) pass?
_CASES = [
    (9, False),    # the old 2-week window
    (10, True),
    (14, False),   # the old 3-week window
    (15, True),
    (20, True),
    (21, False),   # the old 4-week window
]


def _grid(dip_sessions_back: int | None) -> pd.DataFrame:
    """60 daily bars: 101 throughout, three rising closes into a last close
    of 150 (+48.5% vs 101, short of +50%), and — when asked — one close of
    95 exactly `dip_sessions_back` sessions before the last (+57.9%)."""
    closes = [101.0] * _N_ROWS
    closes[-3:] = [110.0, 120.0, 150.0]
    if dip_sessions_back is not None:
        closes[-1 - dip_sessions_back] = 95.0
    idx = pd.date_range(end="2026-09-24", periods=_N_ROWS, freq="B")
    return pd.DataFrame({
        "Open": closes, "High": [c * 1.05 for c in closes],
        "Low": [c * 0.95 for c in closes], "Close": closes,
        "Volume": [2_000_000] * _N_ROWS,
    }, index=idx)


class _FakeScreener:
    def __init__(self, **kwargs):
        self.data = [
            {"No.": "1", "Ticker": "BIGC", "Market Cap": "12.5B"},   # +50% tier
            {"No.": "2", "Ticker": "FLAT", "Market Cap": "12.5B"},
        ]


@pytest.mark.parametrize("sessions_back, passes", _CASES)
def test_us_shorts_perf_window_is_10_15_20_sessions(monkeypatch, sessions_back, passes):
    frame = pd.concat({"BIGC": _grid(sessions_back), "FLAT": _grid(None)}, axis=1)
    monkeypatch.setattr(main, "Screener", _FakeScreener)
    monkeypatch.setattr(main, "_yf_download_with_retry", lambda *a, **k: frame)

    total, tickers = main.filter_shorts(
        ["ind_stocksonly"], None,
        perf_large_cap=50, perf_mid_cap=200, perf_small_cap=300,
        min_dollar_volume=0, min_consecutive_up_days=0,
    )

    assert total == 2
    assert tickers == (["BIGC"] if passes else [])


@pytest.mark.parametrize("sessions_back, passes", _CASES)
def test_hk_shorts_perf_window_is_10_15_20_sessions(monkeypatch, sessions_back, passes):
    frame = pd.concat(
        {"0001.HK": _grid(sessions_back), "0002.HK": _grid(None)}, axis=1
    )
    monkeypatch.setattr(hk_eod, "fetch_hkex_equities", lambda: ["0001", "0002"])
    monkeypatch.setattr(main, "_yf_download_with_retry", lambda *a, **k: frame)
    monkeypatch.setattr(main, "_retry_sparse_in_batch", lambda *a, **k: False)
    monkeypatch.setattr(main, "_get_market_cap", lambda t, **k: 20_000_000_000.0)
    monkeypatch.setattr(hk_eod.time, "sleep", lambda s: None)

    cfg = {"min_avg_volume": 1_000_000, "min_market_cap": 50_000_000,
           "min_dollar_volume": 50_000_000, "min_consecutive_up_days": 3,
           "min_adr_percent": 4.0, "adr_days": 20,
           "large_cap_threshold": 10_000_000_000, "mid_cap_threshold": 2_000_000_000}
    universe, tv = hk_eod.filter_hk_shorts(cfg, futu_cfg=None, rs_table_3m=None)

    assert universe == 2
    assert tv == (["HKEX:1"] if passes else [])
