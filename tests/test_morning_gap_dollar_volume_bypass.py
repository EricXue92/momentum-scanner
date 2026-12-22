"""Big-gap dollar-volume bypass for US morning-gap: gap >=
dollar_volume_bypass_gap_percent relaxes the dollar-volume floor from
min_dollar_volume to dollar_volume_bypass_min.

Fixtures mirror MBX 2026-12-09: prior close 48.99 x 20d avg volume 568,570 =
$27.9M, under the $50M floor at every one of the day's nine scans, while the
stock opened +39.8% and closed +64% on 7.76M shares (EOD TheSetup caught it
only because the gap day itself lifted both price and average volume). The
intraday dollar volume is a property of the bars BEFORE the gap, so a thinly
traded name's breakout day can never move it — same reasoning as the ADR%
and pre-market-volume bypasses.
"""

import pandas as pd

import main
from futu_sync import GapQuote
from main import _filter_dollar_volume_from_data

TODAY = pd.Timestamp("2026-12-09").date()

MBX_CLOSE = 48.99
MBX_AVG_VOL = 568_570.0


def _frame(tickers: dict[str, tuple[float, float]], bars: int = 260) -> pd.DataFrame:
    """yfinance batch shape (MultiIndex ticker/field), `{ticker: (close,
    volume)}` held constant. Range 6% (ADR% passes). The last row is dated
    TODAY so `_trim_today` drops it, exactly as during a live scan."""
    idx = pd.date_range(end="2026-12-09", periods=bars, freq="B")
    cols = pd.MultiIndex.from_product(
        [list(tickers), ["Open", "High", "Low", "Close", "Volume"]]
    )
    df = pd.DataFrame(index=idx, columns=cols, dtype=float)
    for t, (close, vol) in tickers.items():
        df[(t, "Open")] = close
        df[(t, "High")] = close * 1.03
        df[(t, "Low")] = close * 0.97
        df[(t, "Close")] = close
        df[(t, "Volume")] = vol
    return df


def _dv(data, ticker, **kwargs):
    return _filter_dollar_volume_from_data(
        [ticker], data, 50_000_000, True, TODAY, **kwargs
    )


def test_big_gap_relaxes_dollar_volume_floor_mbx_shape():
    """$27.9M < $50M, but gap 39.8% >= 10% → judged against the $20M floor."""
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL)})
    assert _dv(
        data, "MBX", gaps={"MBX": 39.8},
        bypass_gap_pct=10.0, bypass_min=20_000_000,
    ) == ["MBX"]


def test_bypass_floor_still_enforced():
    """gap 40% but $9.8M < the relaxed $20M floor → still dropped."""
    data = _frame({"THIN": (MBX_CLOSE, 200_000.0)})
    assert _dv(
        data, "THIN", gaps={"THIN": 40.0},
        bypass_gap_pct=10.0, bypass_min=20_000_000,
    ) == []


def test_gap_below_bypass_threshold_keeps_base_floor():
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL)})
    assert _dv(
        data, "MBX", gaps={"MBX": 6.0},
        bypass_gap_pct=10.0, bypass_min=20_000_000,
    ) == []


def test_no_bypass_args_reproduces_old_behavior():
    """EOD / HK call sites pass no gap args and must be unaffected."""
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL), "BIG": (100.0, 2_000_000.0)})
    assert _dv(data, "MBX") == []
    assert _dv(data, "BIG") == ["BIG"]


def test_bypass_disabled_when_threshold_zero_or_none():
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL)})
    for pct in (0, None):
        assert _dv(
            data, "MBX", gaps={"MBX": 39.8},
            bypass_gap_pct=pct, bypass_min=20_000_000,
        ) == [], f"bypass_gap_pct={pct!r} must not relax the floor"


def test_ticker_missing_from_gaps_takes_strict_path():
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL)})
    assert _dv(
        data, "MBX", gaps={}, bypass_gap_pct=10.0, bypass_min=20_000_000,
    ) == []


def test_bypass_min_zero_waives_the_gate():
    """Same convention as the ADR% / pre-volume knobs: relaxed value 0 =
    a big enough gap is exempt entirely."""
    data = _frame({"THIN": (MBX_CLOSE, 200_000.0)})
    assert _dv(
        data, "THIN", gaps={"THIN": 40.0}, bypass_gap_pct=10.0, bypass_min=0,
    ) == ["THIN"]


def test_relaxed_keep_is_logged_with_the_numbers(caplog):
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL)})
    with caplog.at_level("INFO"):
        _dv(
            data, "MBX", gaps={"MBX": 39.8},
            bypass_gap_pct=10.0, bypass_min=20_000_000,
        )
    line = next(r.getMessage() for r in caplog.records if "MBX" in r.getMessage())
    assert "$27,854,244" in line  # 48.99 x 568,570
    assert "39.8%" in line
    assert "keeping" in line


def _run_us_gap(monkeypatch, cfg_extra: dict, offset: int = -20):
    """Drive run_morning_gap with MBX (thin, +39.8%) and BIG (liquid, +6%)."""
    data = _frame({"MBX": (MBX_CLOSE, MBX_AVG_VOL), "BIG": (100.0, 2_000_000.0)})
    quotes = {
        "MBX": GapQuote(price=68.5, gap=39.8, pre_volume=400_000.0),
        "BIG": GapQuote(price=106.0, gap=6.0, pre_volume=400_000.0),
    }
    monkeypatch.setattr(main, "_yf_download_with_retry", lambda *a, **k: data)
    monkeypatch.setattr(main, "_get_et_scan_offset", lambda *a, **k: offset)
    monkeypatch.setattr(main, "discover_morning_gap_candidates", lambda **k: quotes)
    cfg = {
        "scan_offsets": [offset],
        "min_dollar_volume": 50_000_000,
        "min_adr_percent": 4.0,
        "min_avg_volume": 500_000,
        "min_pre_volume_ratio": 0.05,
        **cfg_extra,
    }
    return main.run_morning_gap(cfg, futu_cfg={"enabled": True})


def test_run_morning_gap_wires_the_bypass(monkeypatch):
    _, kept = _run_us_gap(monkeypatch, {
        "dollar_volume_bypass_gap_percent": 10.0,
        "dollar_volume_bypass_min": 20_000_000,
    })
    assert kept == ["MBX", "BIG"]


def test_run_morning_gap_without_the_keys_keeps_the_old_floor(monkeypatch):
    _, kept = _run_us_gap(monkeypatch, {})
    assert kept == ["BIG"]


def test_config_exposes_dollar_volume_bypass_knobs():
    """[morning_gap] ships the knobs with the agreed values (user,
    2026-12-10: "放宽到20M"), so a revert is a config edit. HK morning-gap
    does not carry them."""
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    cfg = tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))
    s = cfg["morning_gap"]
    assert s["min_dollar_volume"] == 100_000_000
    assert s["dollar_volume_bypass_gap_percent"] == 10.0
    assert s["dollar_volume_bypass_min"] == 20_000_000
    hk = cfg["hk_morning_gap"]
    assert "dollar_volume_bypass_gap_percent" not in hk
    assert "dollar_volume_bypass_min" not in hk
