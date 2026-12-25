"""Post-open cumulative-volume gate, scaled to how long the session has run.

Until 2026-12-18 every post-open scan asked for the full 20-day average
daily volume, whether it ran 5 or 30 minutes after the open. MPWR
(2026-12-17, +4.5% gap, closed the day on 1.46x its average) had traded
3.3% of its average at +5 and 9.8% at +30 and was cut six times. The gate
is now ``avg × pace × minutes since the open / session minutes``.
"""

import logging
import sys
import tomllib
import types
from pathlib import Path

import pandas as pd
import pytest

import futu_sync
import main
from futu_sync import GapQuote
from tests.test_single_survivor_frame import _batch_frame

_CONFIG = Path(__file__).resolve().parents[1] / "config.toml"


# --- the ratio ---


def test_ratio_scales_with_the_minutes_since_the_open():
    assert main._cumulative_volume_ratio(2.0, 5, 390) == pytest.approx(2 * 5 / 390)
    assert main._cumulative_volume_ratio(2.0, 30, 390) == pytest.approx(2 * 30 / 390)
    assert main._cumulative_volume_ratio(2.0, 10, 330) == pytest.approx(2 * 10 / 330)


def test_ratio_never_asks_for_more_than_a_full_average_day():
    assert main._cumulative_volume_ratio(2.0, 300, 390) == 1.0


def test_unset_pace_keeps_the_old_full_day_rule_and_zero_turns_the_gate_off():
    assert main._cumulative_volume_ratio(None, 5, 390) == 1.0
    assert main._cumulative_volume_ratio(0, 5, 390) == 0.0


# --- Futu path ---


def _fake_futu(monkeypatch, volumes: dict[str, float]):
    snap = pd.DataFrame([{"code": c, "volume": v} for c, v in volumes.items()])

    class Ctx:
        def get_market_snapshot(self, codes):
            return 0, snap[snap["code"].isin(codes)]

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "futu", types.SimpleNamespace(
        OpenQuoteContext=lambda host, port: Ctx(), RET_OK=0))
    monkeypatch.setattr(futu_sync, "_opend_reachable", lambda h, p, **kw: True)


def test_futu_gate_keeps_mpwr_at_plus_5_with_the_2x_pace(monkeypatch):
    _fake_futu(monkeypatch, {"US.MPWR": 28_047, "US.SLOW": 10_000})
    avg = {"MPWR": 846_415.0, "SLOW": 846_415.0}
    ratio = main._cumulative_volume_ratio(2.0, 5, 390)   # 2.56% → need 21,703
    assert futu_sync.intraday_cumulative_volume_futu(
        ["MPWR", "SLOW"], avg, min_ratio=ratio) == ["MPWR"]


def test_futu_gate_default_is_still_the_full_average(monkeypatch):
    _fake_futu(monkeypatch, {"US.MPWR": 28_047, "US.MRNA": 9_000_000})
    avg = {"MPWR": 846_415.0, "MRNA": 8_659_685.0}
    assert futu_sync.intraday_cumulative_volume_futu(["MPWR", "MRNA"], avg) == ["MRNA"]


def test_futu_gate_log_names_the_volume_it_needed(monkeypatch, caplog):
    _fake_futu(monkeypatch, {"US.SLOW": 10_000})
    with caplog.at_level(logging.INFO, logger="futu_sync"):
        futu_sync.intraday_cumulative_volume_futu(
            ["SLOW"], {"SLOW": 1_000_000.0}, min_ratio=0.05)
    assert "SLOW: cumulative 10,000 < 5.0% x 20d avg 1,000,000 (need 50,000), dropping" in caplog.text


# --- yfinance 1m fallback (US) ---


def test_yfinance_fallback_applies_the_same_ratio():
    et_today = pd.Timestamp.now(tz="America/New_York").normalize()
    idx = pd.date_range(et_today + pd.Timedelta(hours=9, minutes=30), periods=10, freq="min")
    data = pd.DataFrame({"Volume": [1_000.0] * 10}, index=idx)   # flat: one ticker
    avg = {"AAA": 100_000.0}
    # 5 one-minute bars of 1,000 = 5,000 shares by +5 (the +5 bar excluded).
    assert main._filter_intraday_cumulative_volume(["AAA"], data, avg, 5) == []
    assert main._filter_intraday_cumulative_volume(["AAA"], data, {"AAA": 5_000.0}, 5) == ["AAA"]
    assert main._filter_intraday_cumulative_volume(["AAA"], data, avg, 5, min_ratio=0.04) == ["AAA"]
    assert main._filter_intraday_cumulative_volume(["AAA"], data, avg, 5, min_ratio=0.06) == []


# --- wiring ---


def _run(monkeypatch, *, hk: bool, cfg_extra: dict):
    tickers = ["AAA.HK", "BBB.HK"] if hk else ["AAA", "BBB"]
    quotes = {t: GapQuote(price=110.0, gap=10.0) for t in tickers}
    seen: dict = {}

    def gate(tickers_, avg, **kw):
        seen.update(kw)
        return list(tickers_)

    def discover(**kw):
        seen["min_gap_pct"] = kw["min_gap_pct"]
        return quotes

    monkeypatch.setattr(main, "_yf_download_with_retry", lambda *a, **k: _batch_frame(tickers))
    monkeypatch.setattr(main, "intraday_cumulative_volume_futu", gate)
    cfg = {"scan_offsets": [10], "min_dollar_volume": 100_000_000,
           "min_adr_percent": 4.0, "min_avg_volume": 1_000_000, **cfg_extra}
    if hk:
        monkeypatch.setattr(main, "_get_hkt_scan_offset", lambda *a, **k: 10)
        monkeypatch.setattr(main, "discover_hk_morning_gap_candidates", discover)
        main.run_hk_morning_gap(cfg, futu_cfg={"enabled": True})
    else:
        monkeypatch.setattr(main, "_get_et_scan_offset", lambda *a, **k: 10)
        monkeypatch.setattr(main, "discover_morning_gap_candidates", discover)
        main.run_morning_gap(cfg, futu_cfg={"enabled": True})
    return seen


def test_us_scan_hands_the_gate_its_ratio_on_a_390_minute_session(monkeypatch):
    seen = _run(monkeypatch, hk=False, cfg_extra={"cumulative_volume_pace": 2.0})
    assert seen["min_ratio"] == pytest.approx(2 * 10 / 390)


def test_hk_scan_hands_the_gate_its_ratio_on_a_330_minute_session(monkeypatch):
    seen = _run(monkeypatch, hk=True, cfg_extra={"cumulative_volume_pace": 2.0})
    assert seen["min_ratio"] == pytest.approx(2 * 10 / 330)


@pytest.mark.parametrize("hk", [False, True])
def test_scan_without_the_key_keeps_the_full_day_rule(monkeypatch, hk):
    assert _run(monkeypatch, hk=hk, cfg_extra={})["min_ratio"] == 1.0


@pytest.mark.parametrize("hk", [False, True])
def test_gap_fallback_for_an_unset_key_is_3_percent(monkeypatch, hk):
    assert _run(monkeypatch, hk=hk, cfg_extra={})["min_gap_pct"] == 3.0


# --- shipped config ---


def test_shipped_config_has_the_2x_pace_and_the_3_percent_gap_in_both_markets():
    with open(_CONFIG, "rb") as f:
        cfg = tomllib.load(f)
    us, hk = cfg["morning_gap"], cfg["hk_morning_gap"]
    assert us["cumulative_volume_pace"] == 2.0 and hk["cumulative_volume_pace"] == 2.0
    assert us["min_gap_percent"] == 3.0 and us["min_gap_percent_pre"] == 3.0
    assert hk["min_gap_percent"] == 3.0
