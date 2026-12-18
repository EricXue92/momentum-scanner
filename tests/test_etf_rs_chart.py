"""Tests for etf_rs_chart — per-day RS score history + the RS tables page.

yfinance is never hit: klines are synthetic, the fetch layer is monkeypatched.
"""

import json
import math
import random
import re
from datetime import date

import pandas as pd

import etf_rs
import etf_holdings_rs
import pytest


@pytest.fixture(autouse=True)
def _no_holdings_rs_network(monkeypatch):
    """run_etf_rs now runs the holdings 3M step, whose default path goes
    online; stub it to "nothing" unless a test installs its own fake."""
    monkeypatch.setattr(etf_holdings_rs, "compute_extras", lambda *a, **k: {})
    import etf_rs_leaders
    monkeypatch.setattr(etf_rs_leaders, "_fetch_daily_bars", lambda tickers: None)
    monkeypatch.setattr(etf_rs_leaders, "_fetch_rs_3m_table", lambda output_dir, today: None)
import etf_rs_chart

_END = "2026-09-11"


def _walk(seed: int, n: int = 120, end: str = _END) -> pd.DataFrame:
    """Seeded random walk so every day has a distinct score."""
    rng = random.Random(seed)
    closes, px = [], 100.0
    for _ in range(n):
        px *= 1 + rng.uniform(-0.03, 0.03)
        closes.append(px)
    return pd.DataFrame({
        "time_key": pd.bdate_range(end=end, periods=n),
        "close": closes,
    })


def _klines() -> dict[str, pd.DataFrame]:
    return {"AAA": _walk(1), "BBB": _walk(2), "CCC": _walk(3), "SPY": _walk(9)}


def _truncate(klines: dict[str, pd.DataFrame], day: pd.Timestamp) -> dict[str, pd.DataFrame]:
    return {t: df[df["time_key"] <= day] for t, df in klines.items()}


# --- score_history (pure logic) ---


def test_history_last_day_matches_todays_ranking():
    klines = _klines()
    hist = etf_rs_chart.score_history(klines, ["AAA", "BBB", "CCC"], "SPY")
    table = etf_rs.rank_etfs(klines, ["AAA", "BBB", "CCC"], "SPY")
    assert hist.index[-1] == pd.Timestamp(_END)
    for t in ["AAA", "BBB", "CCC"]:
        assert math.isclose(hist[t].iloc[-1], table.loc[t, "raw_score"], abs_tol=1e-12)


def test_history_every_day_equals_ranking_on_klines_truncated_to_that_day():
    klines = _klines()
    hist = etf_rs_chart.score_history(klines, ["AAA", "BBB", "CCC"], "SPY")
    for day in (hist.index[0], hist.index[20], hist.index[-2]):
        table = etf_rs.rank_etfs(_truncate(klines, day), ["AAA", "BBB", "CCC"], "SPY")
        for t in ["AAA", "BBB", "CCC"]:
            assert math.isclose(hist.loc[day, t], table.loc[t, "raw_score"], abs_tol=1e-12)


def test_history_starts_on_the_first_day_the_benchmark_is_scorable():
    hist = etf_rs_chart.score_history(_klines(), ["AAA"], "SPY")
    # 120 bars, the 3M score needs 64 → 57 scorable days
    assert len(hist) == 57
    assert hist.index[0] == pd.bdate_range(end=_END, periods=120)[63]


def test_short_history_ticker_is_nan_until_its_64th_bar():
    klines = _klines()
    klines["NEW"] = _walk(4, n=80)
    hist = etf_rs_chart.score_history(klines, ["AAA", "NEW"], "SPY")
    assert hist["NEW"].notna().sum() == 17  # 80 - 63
    assert hist["NEW"].iloc[:-17].isna().all()
    assert hist["AAA"].notna().all()


def test_never_scorable_or_unfetched_ticker_is_left_out():
    klines = _klines()
    klines["TINY"] = _walk(5, n=40)
    hist = etf_rs_chart.score_history(klines, ["AAA", "TINY", "GONE"], "SPY")
    assert list(hist.columns) == ["AAA"]


def test_ticker_missing_a_day_carries_its_last_bar_like_the_daily_run():
    klines = _klines()
    gap_day = klines["AAA"]["time_key"].iloc[-5]
    klines["AAA"] = klines["AAA"][klines["AAA"]["time_key"] != gap_day].reset_index(drop=True)
    hist = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY")
    table = etf_rs.rank_etfs(_truncate(klines, gap_day), ["AAA", "BBB"], "SPY")
    assert math.isclose(hist.loc[gap_day, "AAA"], table.loc["AAA", "raw_score"], abs_tol=1e-12)


def test_missing_benchmark_falls_back_to_absolute_scores():
    klines = _klines()
    del klines["SPY"]
    hist = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY")
    table = etf_rs.rank_etfs(klines, ["AAA", "BBB"], "SPY")
    assert len(hist) == 57
    assert math.isclose(hist["AAA"].iloc[-1], table.loc["AAA", "raw_score"], abs_tol=1e-12)


def test_percentile_history_matches_the_daily_table_on_every_day():
    klines = _klines()
    klines["DDD"], klines["EEE"] = _walk(5), _walk(6)
    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    hist = etf_rs_chart.score_history(klines, tickers, "SPY")
    pct = etf_rs_chart.percentile_history(hist)
    for day in (hist.index[0], hist.index[30], hist.index[-1]):
        table = etf_rs.rank_etfs(_truncate(klines, day), tickers, "SPY")
        assert {t: pct.loc[day, t] for t in tickers} == table["rs_percentile"].to_dict()


def test_percentile_history_ranks_only_the_tickers_scored_that_day():
    klines = _klines()
    klines["NEW"] = _walk(4, n=80)
    hist = etf_rs_chart.score_history(klines, ["AAA", "BBB", "NEW"], "SPY")
    pct = etf_rs_chart.percentile_history(hist)
    first = pct.iloc[0]
    assert pd.isna(first["NEW"])
    assert sorted([first["AAA"], first["BBB"]]) == [50, 99]  # 2 scored: 1/2 and 2/2 of 99
    assert sorted(pct.iloc[-1].tolist()) == [33, 66, 99]


def test_max_days_keeps_the_most_recent_rows():
    hist = etf_rs_chart.score_history(_klines(), ["AAA"], "SPY", max_days=10)
    assert len(hist) == 10 and hist.index[-1] == pd.Timestamp(_END)


def test_nothing_scorable_returns_empty_frame():
    assert etf_rs_chart.score_history({}, ["AAA"], "SPY").empty
    assert etf_rs_chart.score_history({"AAA": _walk(1, n=30)}, ["AAA"], "SPY").empty


def test_tz_aware_time_keys_are_accepted():
    klines = _klines()
    for df in klines.values():
        df["time_key"] = df["time_key"].dt.tz_localize("America/New_York")
    hist = etf_rs_chart.score_history(klines, ["AAA"], "SPY")
    assert hist.index[-1] == pd.Timestamp(_END) and hist.index.tz is None


# --- render / write ---


def _payload(html: str) -> dict:
    m = re.search(r'<script id="etf-rs-data" type="application/json">(.*?)</script>', html, re.S)
    assert m, "data block missing"
    return json.loads(m.group(1))


def test_render_embeds_series_in_given_order_with_names_holdings_and_percent_scores():
    hist = etf_rs_chart.score_history(_klines(), ["BBB", "AAA"], "SPY")
    html = etf_rs_chart.render_html(
        hist, {"AAA": "甲", "BBB": "乙"}, {"AAA": "X、Y"}, "SPY", date(2026, 9, 12),
    )
    data = _payload(html)
    assert data["generated"] == "2026-09-12"
    assert data["benchmark"] == "SPY"
    assert data["dates"][-1] == _END and len(data["dates"]) == 57
    assert [s["t"] for s in data["series"]] == ["BBB", "AAA"]
    assert data["series"][1] == {
        "t": "AAA", "name": "甲", "holdings": "X、Y",
        "s": [round(v * 100, 2) for v in hist["AAA"]],
        "p": [int(v) for v in etf_rs_chart.percentile_history(hist)["AAA"]],
        "s6": [None] * len(hist), "p6": [None] * len(hist),    # no 6M history given
        "s12": [None] * len(hist), "p12": [None] * len(hist),  # no 12M history given
        "strong": "",  # no extras given
        "w": "",       # no weighting given
    }
    assert data["series"][0]["holdings"] == ""


def test_render_embeds_the_strongest_holdings_line_per_series():
    hist = etf_rs_chart.score_history(_klines(), ["BBB", "AAA"], "SPY")
    html = etf_rs_chart.render_html(
        hist, {}, {}, "SPY", date(2026, 9, 12),
        extras={"AAA": "3M强: X > Y > Z", "ZZZ": "3M强: ignored"},
    )
    data = _payload(html)
    assert [s["strong"] for s in data["series"]] == ["", "3M强: X > Y > Z"]
    # the ranking list renders it under the holdings of each row, set off
    # from the holdings by a rule above it
    assert "S[k].strong" in html
    rule = re.search(r"\.row \.st \{([^}]*)\}", html).group(1)
    assert "border-top: 1px solid var(--down)" in rule   # red rule
    assert "font-size: 13.5px" in rule                    # larger than the 12px holdings
    assert "margin-top: 8px" in rule and "padding-top: 6px" in rule


def test_render_writes_unscored_days_as_null():
    klines = _klines()
    klines["NEW"] = _walk(4, n=80)
    hist = etf_rs_chart.score_history(klines, ["AAA", "NEW"], "SPY")
    data = _payload(etf_rs_chart.render_html(hist, {}, {}, "SPY", date(2026, 9, 12)))
    new = data["series"][1]
    assert new["s"][0] is None and new["s"][-1] is not None
    assert new["p"][0] is None and new["p"][-1] in (50, 99)


def test_render_cannot_be_broken_out_of_by_config_text():
    hist = etf_rs_chart.score_history(_klines(), ["AAA"], "SPY")
    html = etf_rs_chart.render_html(
        hist, {"AAA": "</script><script>alert(1)</script>"}, {}, "SPY", date(2026, 9, 12),
    )
    assert "</script><script>alert(1)" not in html
    assert _payload(html)["series"][0]["name"] == "</script><script>alert(1)</script>"


def test_write_trend_chart_overwrites_one_undated_file(tmp_path):
    klines = _klines()
    out = etf_rs_chart.write_trend_chart(
        klines, ["AAA", "BBB"], "SPY", {"AAA": "甲"}, {}, tmp_path, date(2026, 9, 12),
    )
    assert out == tmp_path / "Reports" / "ETF" / "etf_rs_trend.html"
    again = etf_rs_chart.write_trend_chart(
        klines, ["AAA"], "SPY", {}, {}, tmp_path, date(2026, 9, 13),
    )
    assert again == out and [p.name for p in out.parent.iterdir()] == ["etf_rs_trend.html"]
    assert [s["t"] for s in _payload(out.read_text())["series"]] == ["AAA"]


def test_write_trend_chart_passes_extras_through(tmp_path):
    out = etf_rs_chart.write_trend_chart(
        _klines(), ["AAA", "BBB"], "SPY", {}, {}, tmp_path, date(2026, 9, 12),
        extras={"BBB": "3M强: Q (前十大)"},
    )
    data = _payload(out.read_text())
    assert {s["t"]: s["strong"] for s in data["series"]} == {"AAA": "", "BBB": "3M强: Q (前十大)"}


def test_write_trend_chart_without_history_writes_nothing(tmp_path):
    out = etf_rs_chart.write_trend_chart({}, ["AAA"], "SPY", {}, {}, tmp_path, date(2026, 9, 12))
    assert out is None and not (tmp_path / "Reports").exists()


# --- run_etf_rs wiring (soft step) ---


def _cfg():
    return {
        "enabled": True,
        "tickers": {"AAA": "甲", "BBB": "乙", "CCC": "丙"},
        "holdings": {"AAA": "X、Y"},
        "benchmark": "SPY",
    }


def test_run_writes_chart_in_ranking_order(tmp_path, monkeypatch):
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda *a, **k: _klines())
    out = etf_rs.run_etf_rs(_cfg(), tmp_path, date(2026, 9, 12))
    ranked = [line.split()[1] for line in out.read_text().splitlines()]
    chart = tmp_path / "Reports" / "ETF" / "etf_rs_trend.html"
    assert [s["t"] for s in _payload(chart.read_text())["series"]] == ranked


def test_run_passes_the_holdings_line_to_the_chart(tmp_path, monkeypatch):
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda *a, **k: _klines())
    monkeypatch.setattr(etf_holdings_rs, "compute_extras",
                        lambda *a, **k: {"AAA": "3M强: X > Y"})
    etf_rs.run_etf_rs(_cfg(), tmp_path, date(2026, 9, 12))
    chart = tmp_path / "Reports" / "ETF" / "etf_rs_trend.html"
    strong = {s["t"]: s["strong"] for s in _payload(chart.read_text())["series"]}
    assert strong["AAA"] == "3M强: X > Y" and strong["BBB"] == ""


def test_run_chart_failure_does_not_lose_the_ranking(tmp_path, monkeypatch):
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda *a, **k: _klines())

    def boom(*a, **k):
        raise RuntimeError("render exploded")

    monkeypatch.setattr(etf_rs_chart, "write_trend_chart", boom)
    out = etf_rs.run_etf_rs(_cfg(), tmp_path, date(2026, 9, 12))
    assert out is not None and out.exists()


# --- 12M window alongside 3M (replaced the 1M weekly ladder 2026-11-24) ---


def test_12m_ladder_is_the_ibd_quarter_ladder_in_bars():
    assert etf_rs_chart.WEIGHTS_12M_BARS == [(63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2)]


def test_history_12m_is_scorable_from_bar_253_and_matches_the_ranking_arithmetic():
    klines = {"AAA": _walk(1, n=300), "SPY": _walk(9, n=300)}
    h12 = etf_rs_chart.score_history(klines, ["AAA"], "SPY", weights_bars=etf_rs_chart.WEIGHTS_12M_BARS)
    h3 = etf_rs_chart.score_history(klines, ["AAA"], "SPY")
    assert len(h12) == 300 - 252 and len(h3) == 300 - 63
    day = h12.index[-1]
    expected = etf_rs.rank_etfs(_truncate(klines, day), ["AAA"], "SPY",
                                weights_bars=etf_rs_chart.WEIGHTS_12M_BARS).loc["AAA", "raw_score"]
    assert math.isclose(h12.loc[day, "AAA"], expected)


def test_render_embeds_12m_series_aligned_to_the_3m_calendar():
    klines = {"AAA": _walk(1, n=300), "BBB": _walk(2, n=300), "SPY": _walk(9, n=300)}
    h3 = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY")
    h12 = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY",
                                     weights_bars=etf_rs_chart.WEIGHTS_12M_BARS)
    data = _payload(etf_rs_chart.render_html(h3, {}, {}, "SPY", date(2026, 9, 12), history_12m=h12))
    aaa = data["series"][0]
    assert len(aaa["s12"]) == len(data["dates"]) == len(h3)
    assert aaa["s12"][0] is None                      # 3M calendar starts 189 days before 12M does
    assert aaa["s12"][-1] == round(float(h12["AAA"].iloc[-1]) * 100, 2)
    assert aaa["p12"][-1] == int(etf_rs_chart.percentile_history(h12)["AAA"].iloc[-1])


def test_write_trend_chart_starts_where_12m_does_and_keeps_3m_only_tickers(tmp_path):
    klines = {"AAA": _walk(1, n=300), "BBB": _walk(2, n=300), "SPY": _walk(9, n=300)}
    klines["NEW"] = _walk(4, n=150)   # 150 bars: 3M scorable, 12M not
    out = etf_rs_chart.write_trend_chart(
        klines, ["AAA", "BBB", "NEW"], "SPY", {}, {}, tmp_path, date(2026, 9, 12))
    data = _payload(out.read_text())
    assert [s["t"] for s in data["series"]] == ["AAA", "BBB", "NEW"]
    assert len(data["dates"]) == 300 - 252            # both windows cover the same span
    aaa, new = data["series"][0], data["series"][2]
    assert None not in aaa["s"] and None not in aaa["s12"]
    assert new["s"][-1] is not None and all(v is None for v in new["s12"])


def test_write_trend_chart_without_a_year_of_history_falls_back_to_the_3m_calendar(tmp_path):
    out = etf_rs_chart.write_trend_chart(
        _klines(), ["AAA", "BBB"], "SPY", {}, {}, tmp_path, date(2026, 9, 12))
    data = _payload(out.read_text())
    assert len(data["dates"]) == 120 - 63
    assert all(v is None for s in data["series"] for v in s["s12"])


def test_page_has_a_12m_window_and_nothing_left_of_the_1m_one():
    html = etf_rs_chart.render_html(
        etf_rs_chart.score_history(_klines(), ["AAA", "BBB"], "SPY"), {}, {}, "SPY", date(2026, 9, 12))
    for series in _payload(html)["series"]:
        assert set(series) == {"t", "name", "holdings", "strong", "w", "s", "p", "s6", "p6", "s12", "p12"}
    for there in ("['12 个月 RS', '12m']", "0.4·R63 + 0.2·R126 + 0.2·R189 + 0.2·R252"):
        assert there in html, there
    for gone in ("1 个月", "1M", "'1m'", "ranks1[", ".s1[", ".p1[", "R5 "):
        assert gone not in html.replace("12 个月", "").replace("12M", ""), gone


# --- 6M window between 3M and 12M (2026-12-01) ---


def test_6m_ladder_is_the_3m_weights_on_two_month_steps():
    assert etf_rs_chart.WEIGHTS_6M == [(2, 0.4), (4, 0.3), (6, 0.3)]
    assert etf_rs_chart.WEIGHTS_6M_BARS == [(42, 0.4), (84, 0.3), (126, 0.3)]


def test_history_6m_is_scorable_from_bar_127_and_matches_the_ranking_arithmetic():
    klines = {"AAA": _walk(1, n=300), "SPY": _walk(9, n=300)}
    h6 = etf_rs_chart.score_history(klines, ["AAA"], "SPY", weights_bars=etf_rs_chart.WEIGHTS_6M_BARS)
    assert len(h6) == 300 - 126
    day = h6.index[-1]
    expected = etf_rs.rank_etfs(_truncate(klines, day), ["AAA"], "SPY",
                                weights_bars=etf_rs_chart.WEIGHTS_6M_BARS).loc["AAA", "raw_score"]
    assert math.isclose(h6.loc[day, "AAA"], expected)
    # hand check on the last day: 0.4·R42 + 0.3·R84 + 0.3·R126, minus SPY's
    def score(df):
        c = df["close"].to_numpy()
        return 0.4 * (c[-1] / c[-43] - 1) + 0.3 * (c[-1] / c[-85] - 1) + 0.3 * (c[-1] / c[-127] - 1)
    assert math.isclose(h6.loc[day, "AAA"], score(klines["AAA"]) - score(klines["SPY"]))


def test_render_embeds_6m_series_aligned_to_the_3m_calendar():
    klines = {"AAA": _walk(1, n=300), "BBB": _walk(2, n=300), "SPY": _walk(9, n=300)}
    h3 = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY")
    h6 = etf_rs_chart.score_history(klines, ["AAA", "BBB"], "SPY",
                                    weights_bars=etf_rs_chart.WEIGHTS_6M_BARS)
    data = _payload(etf_rs_chart.render_html(h3, {}, {}, "SPY", date(2026, 9, 12), history_6m=h6))
    aaa = data["series"][0]
    assert len(aaa["s6"]) == len(data["dates"]) == len(h3)
    assert aaa["s6"][0] is None                       # 3M calendar starts 63 days before 6M does
    assert aaa["s6"][-1] == round(float(h6["AAA"].iloc[-1]) * 100, 2)
    assert aaa["p6"][-1] == int(etf_rs_chart.percentile_history(h6)["AAA"].iloc[-1])
    assert all(v is None for v in aaa["s12"])         # 12M not passed: untouched by the 6M one


def test_write_trend_chart_fills_6m_on_the_page_calendar(tmp_path):
    klines = {"AAA": _walk(1, n=300), "BBB": _walk(2, n=300), "SPY": _walk(9, n=300)}
    klines["MID"] = _walk(4, n=150)   # 150 bars: 6M scorable on its last 24 days, 12M never
    klines["NEW"] = _walk(5, n=100)   # 100 bars: 3M only
    out = etf_rs_chart.write_trend_chart(
        klines, ["AAA", "BBB", "MID", "NEW"], "SPY", {}, {}, tmp_path, date(2026, 9, 12))
    data = _payload(out.read_text())
    assert len(data["dates"]) == 300 - 252            # the page still starts where 12M does
    aaa, _, mid, new = data["series"]
    assert None not in aaa["s6"] and None not in aaa["p6"]
    assert [v is not None for v in mid["s6"]] == [False] * 24 + [True] * 24
    assert all(v is None for v in mid["s12"])
    assert new["s"][-1] is not None and all(v is None for v in new["s6"])
    h6 = etf_rs_chart.score_history(klines, ["AAA", "BBB", "MID", "NEW"], "SPY",
                                    weights_bars=etf_rs_chart.WEIGHTS_6M_BARS)
    assert aaa["s6"][-1] == round(float(h6["AAA"].iloc[-1]) * 100, 2)
    assert aaa["p6"][-1] == int(etf_rs_chart.percentile_history(h6)["AAA"].iloc[-1])


def test_write_trend_chart_on_the_3m_fallback_calendar_still_carries_6m(tmp_path):
    # 200 bars: no 12M at all → whole 3M calendar; 6M fills its last 74 days
    klines = {"AAA": _walk(1, n=200), "BBB": _walk(2, n=200), "SPY": _walk(9, n=200)}
    out = etf_rs_chart.write_trend_chart(klines, ["AAA", "BBB"], "SPY", {}, {}, tmp_path, date(2026, 9, 12))
    data = _payload(out.read_text())
    assert len(data["dates"]) == 200 - 63
    aaa = data["series"][0]
    assert [v is not None for v in aaa["s6"]] == [False] * 63 + [True] * 74
    assert all(v is None for v in aaa["s12"])


def test_page_has_a_6m_window():
    html = etf_rs_chart._TEMPLATE
    for there in ("['6 个月 RS', '6m']", "0.4·R42 + 0.3·R84 + 0.3·R126", "rankTable('s6')"):
        assert there in html, there
    # a saved window is validated against the window table, so '6m' survives a reload
    assert "Object.keys(WIN).includes(store.get('win', '3m'))" in html


# --- the page: two tables, no chart (2026-12-01) ---


def test_page_is_two_tables_side_by_side_and_the_chart_is_gone():
    html = etf_rs_chart._TEMPLATE
    for there in ('id="persist-rows"', 'id="rank-rows"', "renderPersist();", "renderRank();"):
        assert there in html, there
    # no line chart, and none of the controls that only served it
    for gone in ("<svg", "createElementNS", "RANGES", "MODES", "SORTS", "PAIRS", "togglePin", "pins",
                 "名次差", "图表显示跨度", "纵轴画什么", "清除选中", "裁剪极端值", 'id="chart"', 'id="tip"'):
        assert gone not in html, gone
    # the one control left picks the window of the 当日排名 table, and is remembered
    assert "Object.keys(WIN).includes(store.get('win', '3m')) ? store.get('win', '3m') : '3m'" in html
    assert "b.addEventListener('click', () => { state.win = value; store.set('win', value); renderRank(); });" in html


def test_persistence_table_counts_days_inside_both_top_bands_over_63_days():
    html = etf_rs_chart._TEMPLATE
    assert ("const PERSIST_DAYS = 63, PERSIST_TOP = 10, TURN_DAYS = 10, TURN_MIN = 3, "
            "POT_MIN = 15, POT_FAR = 20;") in html
    # a day counts only when BOTH the 3M and the 6M rank are inside the band —
    # fixed rank tables, so the other table's window control cannot change it
    assert "if (inBand(ranks3[k][i]) && inBand(ranks6[k][i])) c++;" in html
    assert "const inBand = r => r != null && r <= PERSIST_TOP;" in html
    persist_fn = html[html.index("function renderPersist()"):html.index("function delta(")]
    assert "state.win" not in persist_fn and "WIN[" not in persist_fn


def test_persistence_table_has_six_columns_and_no_holdings_lines():
    html = etf_rs_chart._TEMPLATE
    # 排名 | ETF | 天数 | 今天名次 3M / 6M | 近 10 日升降 3M 名次 | 状态 — header cells share the rows'
    # grid (.pt); "名次" is spelled out: both cells hold ranks, not RS scores
    assert ("header($('persist-head'), [[t('排名')], ['ETF', true], [t('天数')], [t('今天名次\\n3M / 6M')], "
            "[t('近 {n} 日升降\\n3M 名次', { n: TURN_DAYS })], [t('状态')]]);") in html
    assert '<div class="thead pt" id="persist-head"></div>' in html and "'row pt'" in html
    persist_fn = html[html.index("function renderPersist()"):html.index("function delta(")]
    assert "holdings" not in persist_fn and "strong" not in persist_fn


def test_persistence_rows_say_where_the_name_stands_today():
    # still inside the band on both windows → 领先中; out of it → 回升中 / 回落中
    # when the 3M rank moved at least TURN_MIN places over the last TURN_DAYS
    # sessions, else 走平; a name that never had a day inside the band carries no tag
    html = etf_rs_chart._TEMPLATE
    assert "if (inBand(ranks3[k][n - 1]) && inBand(ranks6[k][n - 1])) return ['领先中', 'up'];" in html
    assert "if (!persist[k]) return ['', 'flat'];" in html
    assert "return turn >= TURN_MIN ? ['回升中', 'mend'] : turn <= -TURN_MIN ? ['回落中', 'down'] : ['走平', 'flat'];" in html


def test_a_fast_climber_into_the_3m_top_band_is_tagged_as_potential():
    # 有潜力 (user, 2026-12-07): not 领先中, today's 3M rank inside the band and the
    # 3M rank up at least POT_MIN places over TURN_DAYS. Judged BEFORE the
    # "never had a day inside both bands" return — SHLD (3M 9 / 6M 22, ▲20, 0
    # days) is exactly that case and used to carry no state at all
    html = etf_rs_chart._TEMPLATE
    state_fn = html[html.index("function persistState(k)"):html.index("const rankSum")]
    lead = "if (inBand(ranks3[k][n - 1]) && inBand(ranks6[k][n - 1])) return ['领先中', 'up'];"
    pot = "if (inBand(ranks3[k][n - 1]) && turn >= POT_MIN) return ['有潜力', 'rise'];"
    never = "if (!persist[k]) return ['', 'flat'];"
    assert state_fn.index(lead) < state_fn.index(pot) < state_fn.index(never)


def test_a_big_climber_still_outside_both_top_bands_is_tagged_as_potential():
    # second way into 有潜力 (user, 2026-12-18, DRAM / FOTO): today's 3M AND 6M rank
    # both outside the band, 3M rank up MORE than POT_FAR places over TURN_DAYS
    # (strict: "超过 20"). Also before the never-in-band return — these names have
    # 0 days — and before 回升中, which a name with earlier days would otherwise get
    html = etf_rs_chart._TEMPLATE
    state_fn = html[html.index("function persistState(k)"):html.index("const rankSum")]
    pot = "if (inBand(ranks3[k][n - 1]) && turn >= POT_MIN) return ['有潜力', 'rise'];"
    far = ("if (!inBand(ranks3[k][n - 1]) && !inBand(ranks6[k][n - 1]) && turn > POT_FAR) "
           "return ['有潜力', 'rise'];")
    never = "if (!persist[k]) return ['', 'flat'];"
    assert state_fn.index(pot) < state_fn.index(far) < state_fn.index(never)


def test_potential_rows_stand_out_like_leading_rows_in_their_own_colour():
    # same treatment as 领先中 (row fill + solid pill), a blue of its own so the two
    # states read apart at a glance; before .row.sel, so the selection colour wins
    html = etf_rs_chart._TEMPLATE
    assert "if (word === '有潜力') row.classList.add('pot');" in html
    assert ".row.pot { background: var(--pot); }" in html
    assert ".row.pot:hover { background: var(--pot-on); }" in html
    assert html.index(".row.pot {") < html.index(".row.sel {")
    pot_state = html[html.index(".row.pot .state {"):].split("}")[0]
    assert "background: var(--rise)" in pot_state and "color: var(--on-rise)" in pot_state
    assert "border-radius: 999px" in pot_state
    for var in ("--pot:", "--pot-on:", "--rise:", "--on-rise:"):   # light + dark
        assert html.count(var) == 2, var
    assert ".rise { color: var(--rise); }" in html   # the word in the guide
    assert ".row.pot { box-shadow" not in html
    rank_fn = html[html.index("function renderRank()"):html.index("// ---------- boot")]
    assert "'pot'" not in rank_fn


def test_guide_explains_the_potential_state():
    html = etf_rs_chart._TEMPLATE
    guide_fn = html[html.index("function renderGuide()"):html.index("function renderChrome()")]
    assert ("const band = { top: PERSIST_TOP, turn: TURN_DAYS, min: TURN_MIN, pot: POT_MIN, "
            "far: POT_FAR };") in guide_fn
    # both ways in, one entry
    assert ("{ word: t('有潜力'), cls: 'rise', text: "
            "t('未领先，3 个月名次已进前 {top} 且近 {turn} 日上升至少 {pot} 位；"
            "或 3 个月和 6 个月名次都在前 {top} 之外，但 3 个月名次近 {turn} 日上升超过 {far} 位。', band) }") in guide_fn
    # listed right after 领先中: it outranks 回升中
    assert guide_fn.index("t('领先中')") < guide_fn.index("t('有潜力')") < guide_fn.index("t('回升中')")


def test_leading_rows_stand_out_in_the_persistence_table():
    # 领先中 rows get a light green fill and their state as a solid pill (user,
    # 2026-12-02; made stronger 2026-12-04) — no edge bar, the user took it out; the
    # rules sit before .row.sel, so the selection colour still wins on a picked row
    html = etf_rs_chart._TEMPLATE
    assert "if (word === '领先中') row.classList.add('lead');" in html
    assert ".row.lead { background: var(--lead); }" in html
    assert ".row.lead .state {" in html
    assert html.index(".row.lead {") < html.index(".row.sel {")
    assert html.count("--lead:") == 2 and html.count("--lead-on:") == 2   # light + dark
    assert ".row.lead { box-shadow" not in html   # the left bar belongs to the selected row only
    lead_state = html[html.index(".row.lead .state {"):].split("}")[0]
    assert "background: var(--up)" in lead_state and "color: var(--on-up)" in lead_state
    assert html.count("--on-up:") == 2 and html.count("--lead-track:") == 2
    # only the persistence table carries states: the ranking table has no such rows
    rank_fn = html[html.index("function renderRank()"):html.index("// ---------- boot")]
    assert "'lead'" not in rank_fn


def test_rank_table_shows_all_three_window_ranks_and_keeps_the_detail_lines():
    html = etf_rs_chart._TEMPLATE
    # 排名 | 较前日 | ETF | RS | 超额 | 名次 3M / 6M / 12M
    assert ("header($('rank-head'), [[t('排名')], [t('较前日')], ['ETF', true], ['RS'], [t('超额')], "
            "[t('名次\\n3M / 6M / 12M')]]);") in html
    rank_fn = html[html.index("function renderRank()"):html.index("// ---------- boot")]
    assert "Object.values(WIN).map(w => show(w.ranks[k][last])).join(' / ')" in rank_fn
    assert "S[k].holdings" in rank_fn and "S[k].strong" in rank_fn


def test_clicking_a_persistence_row_selects_that_etf_in_the_rank_table():
    html = etf_rs_chart._TEMPLATE
    # left rows are buttons; a click stores the series and brings its row in the
    # right table into view, highlighted
    assert "const row = h('button', 'row pt'" in html
    assert "row.addEventListener('click', () => select(k));" in html
    select_fn = html[html.index("function select(k)"):html.index("// ---------- 持续走强 table")]
    assert "state.sel = k;" in select_fn and "markSelected(true);" in select_fn
    # the selection is by series, not by window: re-rendering the rank table on
    # a window switch keeps the highlight and scrolls to the row's new place
    rank_fn = html[html.index("function renderRank()"):html.index("// ---------- boot")]
    assert rank_fn.rstrip().endswith("markSelected(true);\n  }")
    assert ".row.sel {" in html


def test_run_charts_exactly_the_ranked_tickers(tmp_path, monkeypatch):
    klines = _klines()
    klines["NEW"] = _walk(4, n=40)   # below the 3M ladder's 64 bars: no line on either window
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda *a, **k: klines)
    cfg = _cfg(); cfg["tickers"]["NEW"] = "新"
    out = etf_rs.run_etf_rs(cfg, tmp_path, date(2026, 9, 12))
    ranked = [line.split()[1] for line in out.read_text().splitlines()]
    assert "NEW" not in ranked
    chart = tmp_path / "Reports" / "ETF" / "etf_rs_trend.html"
    assert [s["t"] for s in _payload(chart.read_text())["series"]] == ranked


# --- plain-words redesign (2026-12-03) ---


def test_page_opens_with_one_plain_line_and_keeps_the_formulas_in_a_closed_guide():
    html = etf_rs_chart._TEMPLATE
    # the intro is two short sentences; the date still reads "数据截至 <date> 美股收盘"
    assert "t('看哪些 ETF 跑赢 {bench}，哪些一直领先。', { bench: D.benchmark })" in html
    assert "t('数据截至 {date} 美股收盘，共 {N} 只 ETF。', { date: dates[last], N: N })" in html
    # definitions, formulas and the five states sit in a <details> that starts closed
    assert '<details class="guide">' in html and "<details class=\"guide\" open" not in html
    guide_fn = html[html.index("function renderGuide()"):html.index("function renderChrome()")]
    for there in ("'3M = ' + F3", "'6M = ' + F6", "'12M = ' + F12", "t('领先中')", "t('回升中')",
                  "t('回落中')", "t('走平')", "D.generated"):
        assert there in guide_fn, there
    # and it follows the language switch: renderChrome redraws it
    chrome_fn = html[html.index("function renderChrome()"):html.index("function renderAll()")]
    assert "renderGuide();" in chrome_fn
    # the card heads are a short title plus one sentence, not a parenthesised paragraph
    assert "$('persist-title').textContent = t('持续走强');" in html
    assert "$('rank-title').textContent = t('当日排名');" in html
    assert 'id="persist-note"' in html and 'id="rank-note"' in html


def test_days_cell_carries_a_bar_of_the_count_over_the_span():
    html = etf_rs_chart._TEMPLATE
    persist_fn = html[html.index("function renderPersist()"):html.index("function delta(")]
    # inside the 天数 cell (still six columns), hidden from screen readers: the number says it
    assert "const days = h('span', 'days', null, row);" in persist_fn
    assert "meter.setAttribute('aria-hidden', 'true');" in persist_fn
    assert "(pSpan ? persist[k] / pSpan * 100 : 0) + '%'" in persist_fn
    assert "h('span', 'num big', persist[k], days);" in persist_fn
    assert ".row.lead .meter i { background: var(--up); }" in html


def test_phone_layout_keeps_the_ticker_readable():
    # at 390px the old fixed columns left the ETF cell ~5px ("B."): on a phone
    # the name goes under the ticker, the bar goes, and the three-window ranks
    # of the ranking table drop to a labelled line of their own
    html = etf_rs_chart._TEMPLATE
    phone = html[html.index("@media (max-width: 600px) {"):html.index("</style>")]
    for there in (".row .nm { display: block;", ".meter { display: none; }",
                  ".thead.rt span:nth-child(6) { display: none; }", ".row .wr { grid-column: 3 / -1;",
                  "content: attr(data-label)"):
        assert there in phone, there
    assert ".dataset.label = t('名次 3M / 6M / 12M');" in html


def test_chinese_ui_text_uses_full_width_punctuation():
    msg = _msg_keys(etf_rs_chart._TEMPLATE)
    assert len(msg) > 40
    bad = [k for k in msg if re.search(r"[\u3400-\u9fff}][,;:][\u3400-\u9fff0-9A-Za-z{]", k)]
    assert not bad, bad


# --- language switch: English (default) / 简体 / 繁體 (2026-12-02) ---


def _msg_keys(html: str) -> dict[str, str]:
    """``{message key: its MSG entry}`` parsed from the template's MSG table."""
    block = html[html.index("const MSG = {"):html.index("const state = {")]
    return dict(re.findall(r"^    '((?:[^'\\]|\\.)*)': (\{.*?\n?.*?\}),?$", block, re.M | re.S))


def test_page_has_a_language_switch_defaulting_to_english():
    html = etf_rs_chart._TEMPLATE
    # top right of the header row, three choices, English first
    assert '<span class="seg" id="lang"></span>' in html
    assert ".top { display: flex; justify-content: space-between;" in html
    assert "const LANGS = [['EN', 'en'], ['简体', 'zh'], ['繁體', 'hant']];" in html
    # English unless a valid choice was saved; a click saves it and redraws everything
    assert ("lang: LANGS.some(([, value]) => value === store.get('lang', 'en')) "
            "? store.get('lang', 'en') : 'en',") in html
    assert ("b.addEventListener('click', () => { state.lang = value; store.set('lang', value); "
            "renderAll(); });") in html
    assert "function renderAll() { renderChrome(); renderPersist(); renderRank(); }" in html
    # the static shell is English too, so the default view never flashes Chinese
    assert '<html lang="en">' in html
    assert "<title>ETF Relative Strength" in html and '<h1 id="title">ETF Relative Strength' in html


def test_every_ui_string_has_an_english_form():
    html = etf_rs_chart._TEMPLATE
    msg = _msg_keys(html)
    script = html[html.index("const state = {"):]
    used = set(re.findall(r"\bt\('((?:[^'\\]|\\.)*)'", script))
    # strings that reach t() through a variable: window labels and row states
    used |= {"3 个月 RS", "6 个月 RS", "12 个月 RS", "3 个月", "6 个月", "12 个月",
             "领先中", "有潜力", "回升中", "回落中", "走平"}
    used |= WEIGHTING_WORDS   # the weighting tag: t(S[k].w)
    assert len(used) > 20
    missing = sorted(k for k in used if "en: '" not in msg.get(k, ""))
    assert not missing, missing


def test_translations_carry_english_and_traditional_only_where_they_differ():
    tr = etf_rs_chart.translations(
        ["AAA", "BBB", "CCC"],
        {"AAA": "半导体", "BBB": "ARK", "CCC": "软件"},
        {"AAA": "NVDA、005930(三星电子)、BAE系统(英) (近似等权, 各约 5%)", "BBB": "TSLA"},
        names_en={"AAA": "Semiconductors"},
        terms_en={"三星电子": "Samsung Electronics", "三星": "WRONG", "BAE系统": "BAE Systems",
                  "(英)": "(UK)", "近似等权, 各约": "near equal weight, each about"},
    )
    assert tr["en"]["AAA"] == {
        "name": "Semiconductors",
        "holdings": "NVDA, 005930 (Samsung Electronics), BAE Systems (UK) (near equal weight, each about 5%)",
    }
    assert tr["hant"]["AAA"] == {
        "name": "半導體",
        "holdings": "NVDA、005930(三星電子)、BAE系統(英) (近似等權, 各約 5%)",
    }
    # nothing to translate → no entry; a missing English name → no "name", the page shows 软件
    assert "BBB" not in tr["en"] and "BBB" not in tr["hant"]
    assert "CCC" not in tr["en"] and tr["hant"]["CCC"] == {"name": "軟件"}


def test_traditional_conversion_is_phrase_aware_and_soft(monkeypatch):
    assert etf_rs_chart.to_hant("斗山、发那科、台湾") == "斗山、發那科、台灣"
    assert etf_rs_chart.to_hant("NVDA") == "NVDA" and etf_rs_chart.to_hant("") == ""
    # no converter (library missing) → Simplified passes through, the page still renders
    monkeypatch.setattr(etf_rs_chart, "_hant", False)
    assert etf_rs_chart.to_hant("软件") == "软件"
    hist = etf_rs_chart.score_history(_klines(), ["AAA"], "SPY")
    data = _payload(etf_rs_chart.render_html(hist, {"AAA": "软件"}, {}, "SPY", date(2026, 9, 12)))
    assert data["tr"] == {"en": {}, "hant": {}}


def test_render_embeds_the_translations_and_the_page_reads_them():
    hist = etf_rs_chart.score_history(_klines(), ["BBB", "AAA"], "SPY")
    html = etf_rs_chart.render_html(
        hist, {"AAA": "软件"}, {"AAA": "X、Y"}, "SPY", date(2026, 9, 12),
        names_en={"AAA": "Software"}, terms_en={},
    )
    data = _payload(html)
    assert data["tr"] == {
        "en": {"AAA": {"name": "Software", "holdings": "X, Y"}},
        "hant": {"AAA": {"name": "軟件"}},
    }
    assert data["series"][1]["name"] == "软件" and data["series"][1]["holdings"] == "X、Y"
    # names and holdings go through loc(); the 3M强 line through strongLine()
    for there in ("h('span', 'nm', loc(k, 'name'), who);", "h('span', 'hd', loc(k, 'holdings'), row);",
                  "h('span', 'st', strongLine(S[k].strong), row);",
                  "return (o && o[field]) || S[k][field];"):
        assert there in html, there


def test_write_trend_chart_passes_the_english_tables_through(tmp_path):
    out = etf_rs_chart.write_trend_chart(
        _klines(), ["AAA", "BBB"], "SPY", {"AAA": "甲"}, {}, tmp_path, date(2026, 9, 12),
        names_en={"AAA": "Alpha"}, terms_en={},
    )
    assert _payload(out.read_text(encoding="utf-8"))["tr"]["en"] == {"AAA": {"name": "Alpha"}}


def test_run_hands_the_config_english_tables_to_the_chart(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda tickers: _klines())
    monkeypatch.setattr(etf_rs_chart, "write_trend_chart",
                        lambda *a, **kw: seen.update(kw))
    cfg = {"tickers": {"AAA": "甲", "BBB": "乙"}, "benchmark": "SPY",
           "names_en": {"aaa": " Alpha ", "BBB": ""}, "terms_en": {"三星电子": "Samsung Electronics"}}
    etf_rs.run_etf_rs(cfg, tmp_path, date(2026, 9, 12), holdings_rs=False)
    assert seen["names_en"] == {"AAA": "Alpha"}
    assert seen["terms_en"] == {"三星电子": "Samsung Electronics"}


#: the five words ``[etf_rs.weighting]`` may use — each is a message key of the page
WEIGHTING_WORDS = {"等权", "市值加权", "规则加权", "主动管理", "单一资产"}


def test_weighting_is_embedded_per_series_and_drawn_after_the_ticker_in_both_tables(tmp_path):
    out = etf_rs_chart.write_trend_chart(
        _klines(), ["AAA", "BBB"], "SPY", {}, {}, tmp_path, date(2026, 9, 12),
        weighting={"AAA": "等权"},
    )
    html = out.read_text(encoding="utf-8")
    assert {s["t"]: s["w"] for s in _payload(html)["series"]} == {"AAA": "等权", "BBB": ""}
    # one helper, called right after the ticker in each table; no word → no tag
    assert "function weightTag(k, who) { if (S[k].w) h('span', 'wt', t(S[k].w), who); }" in html
    for fn, end in (("function renderPersist()", "function delta("), ("function renderRank()", "// ---------- boot")):
        body = html[html.index(fn):html.index(end)]
        assert "h('span', 'tk', S[k].t, who);\n      weightTag(k, who);" in body, fn
    assert ".row .wt {" in html
    # the closed-by-default guide explains the five words — only on a page that carries tags
    guide = html[html.index("function renderGuide()"):html.index("function renderChrome()")]
    assert "if (S.some(s => s.w)) entry(t('加权方式'), [" in guide
    for word in WEIGHTING_WORDS:
        assert f"t('{word}')" in guide, word


def test_run_hands_the_config_weighting_to_the_chart(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(etf_rs, "_fetch_klines", lambda tickers: _klines())
    monkeypatch.setattr(etf_rs_chart, "write_trend_chart", lambda *a, **kw: seen.update(kw))
    cfg = {"tickers": {"AAA": "甲", "BBB": "乙"}, "benchmark": "SPY",
           "weighting": {"aaa": " 等权 ", "BBB": ""}}
    # off unless asked for: the table stays in config, the page shows no tag
    etf_rs.run_etf_rs(cfg, tmp_path, date(2026, 9, 12), holdings_rs=False)
    assert seen["weighting"] is None
    etf_rs.run_etf_rs({**cfg, "show_weighting": True}, tmp_path, date(2026, 9, 12), holdings_rs=False)
    assert seen["weighting"] == {"AAA": "等权"}


def test_live_config_gives_every_etf_one_of_the_five_weighting_words():
    import tomllib
    from pathlib import Path
    with open(Path(__file__).resolve().parents[1] / "config.toml", "rb") as f:
        cfg = tomllib.load(f)["etf_rs"]
    names = etf_rs._normalise(cfg["tickers"])
    weighting = etf_rs._text_table(cfg.get("weighting", {}), upper_keys=True)
    missing = [t for t in names if t not in weighting]
    unknown = {t: w for t, w in weighting.items() if w not in WEIGHTING_WORDS}
    stale = [t for t in weighting if t not in names]
    assert not missing, f"add to [etf_rs.weighting]: {missing}"
    assert not unknown, f"[etf_rs.weighting] takes only {sorted(WEIGHTING_WORDS)}: {unknown}"
    assert not stale, f"[etf_rs.weighting] rows for ETFs no longer listed: {stale}"


def test_live_config_is_fully_translated_for_the_english_view():
    # the default view is English: every configured ETF needs an English name,
    # and every Chinese fragment of the holdings table a glossary entry
    import tomllib
    from pathlib import Path
    with open(Path(__file__).resolve().parents[1] / "config.toml", "rb") as f:
        cfg = tomllib.load(f)["etf_rs"]
    names = etf_rs._normalise(cfg["tickers"])
    tr = etf_rs_chart.translations(
        list(names), names, etf_rs._holdings(cfg["holdings"]),
        etf_rs._text_table(cfg.get("names_en", {}), upper_keys=True),
        etf_rs._text_table(cfg.get("terms_en", {})),
    )["en"]
    cjk = re.compile(r"[\u3400-\u9fff]")
    no_name = [t for t in names if not tr.get(t, {}).get("name")]
    mixed = {t: v["holdings"] for t, v in tr.items() if cjk.search(v.get("holdings", ""))}
    assert not no_name, f"add to [etf_rs.names_en]: {no_name}"
    assert not mixed, f"add the Chinese fragments to [etf_rs.terms_en]: {mixed}"
