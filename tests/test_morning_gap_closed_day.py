"""Morning-gap exits on a day its market is closed.

2026-12-25: HKEX was closed, the hk-morning-gap slots fired anyway, and the
Futu snapshot still carried the 12-24 session — a 12-24 gapper (HKEX:2723)
was written, pushed to ntfy and synced to TradingView as "1 new". The US
scans have the same shape on an NYSE holiday.

US asks the local NYSE calendar; HK asks Futu's trading calendar. Futu
answers RET_OK with an empty list for dates it has no calendar for (all of
2027, seen on 2026-12-25), so "today is absent" only counts as closed when
the same answer holds a later trading day.
"""

import sys
import types
from datetime import date

import pytest

import futu_sync
import main


# --- futu_sync.market_open_on_futu ---


class _Ctx:
    def __init__(self, ret=0, data=None, raises=False):
        self.ret, self.data, self.raises = ret, data, raises
        self.calls: list[dict] = []
        self.closed = False

    def request_trading_days(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises:
            raise RuntimeError("boom")
        return self.ret, self.data

    def close(self):
        self.closed = True


def _install(monkeypatch, ctx, reachable=True):
    fake = types.SimpleNamespace(
        OpenQuoteContext=lambda host, port: ctx,
        RET_OK=0,
        TradeDateMarket=types.SimpleNamespace(US="US_CAL", HK="HK_CAL"),
    )
    monkeypatch.setitem(sys.modules, "futu", fake)
    monkeypatch.setattr(futu_sync, "_opend_reachable", lambda h, p, **kw: reachable)


def _days(*iso):
    return [{"time": d, "trade_date_type": "WHOLE"} for d in iso]


def test_futu_trading_day_is_open(monkeypatch):
    ctx = _Ctx(data=[{"time": "2026-12-24", "trade_date_type": "MORNING"},
                     *_days("2026-12-28", "2026-12-29")])
    _install(monkeypatch, ctx)
    assert futu_sync.market_open_on_futu("HK", date(2026, 12, 24)) is True
    assert ctx.calls == [
        {"market": "HK_CAL", "start": "2026-12-24", "end": "2027-01-07"}
    ]
    assert ctx.closed


def test_futu_holiday_is_closed_when_later_days_are_listed(monkeypatch):
    # The live answer for 2026-12-25: nothing for the day, 12-28…12-31 after it.
    ctx = _Ctx(data=_days("2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"))
    _install(monkeypatch, ctx)
    assert futu_sync.market_open_on_futu("HK", date(2026, 12, 25)) is False
    assert ctx.closed


def test_futu_empty_calendar_is_unknown_not_closed(monkeypatch):
    # The live answer for any 2027 date on 2026-12-25: RET_OK, []. Reading
    # that as "closed" would switch every scan off in the new year.
    _install(monkeypatch, _Ctx(data=[]))
    assert futu_sync.market_open_on_futu("HK", date(2027, 1, 4)) is None


def test_futu_us_market_uses_the_us_calendar(monkeypatch):
    ctx = _Ctx(data=_days("2026-12-28"))
    _install(monkeypatch, ctx)
    assert futu_sync.market_open_on_futu("US", date(2026, 12, 28)) is True
    assert ctx.calls[0]["market"] == "US_CAL"


@pytest.mark.parametrize(
    "ctx, reachable",
    [
        (_Ctx(ret=-1, data="calendar unavailable"), True),
        (_Ctx(raises=True), True),
        (_Ctx(data=None), True),
        (_Ctx(data=_days("2026-12-28")), False),
    ],
    ids=["ret-error", "raises", "no-data", "opend-down"],
)
def test_futu_failures_are_unknown(monkeypatch, ctx, reachable):
    _install(monkeypatch, ctx, reachable=reachable)
    assert futu_sync.market_open_on_futu("HK", date(2026, 12, 25)) is None
    if not reachable:
        assert ctx.calls == []  # never opens a context on a closed port


# --- main._morning_gap_market_open ---


_US = {"morning_gap": {"name": "US"}}
_HK = {"hk_morning_gap": {"name": "HK"}, "futu": {"host": "h", "port": 1}}


@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2026, 12, 24), True),    # half day: the open still happens
        (date(2026, 12, 25), False),   # Christmas
        (date(2027, 1, 1), False),     # New Year's Day
        (date(2027, 1, 4), True),
        (date(2026, 4, 3), False),     # Good Friday
    ],
)
def test_us_uses_the_nyse_calendar(day, expected):
    assert main._morning_gap_market_open("morning-gap", _US, day=day) is expected


def test_us_never_asks_futu(monkeypatch):
    monkeypatch.setattr(
        futu_sync, "market_open_on_futu",
        lambda *a, **k: pytest.fail("US must use the local calendar"),
    )
    assert main._morning_gap_market_open(
        "morning-gap", _US, day=date(2026, 12, 28)
    ) is True


def test_us_calendar_error_is_unknown(monkeypatch):
    import us_rs_12m

    def boom(d):
        raise RuntimeError("calendar broke")

    monkeypatch.setattr(us_rs_12m, "is_trading_day", boom)
    assert main._morning_gap_market_open(
        "morning-gap", _US, day=date(2026, 12, 25)
    ) is None


@pytest.mark.parametrize("answer", [True, False, None])
def test_hk_passes_futus_answer_through(monkeypatch, answer):
    seen = []

    def fake(market, day, host, port):
        seen.append((market, day, host, port))
        return answer

    monkeypatch.setattr(futu_sync, "market_open_on_futu", fake)
    day = date(2026, 12, 25)
    assert main._morning_gap_market_open("hk-morning-gap", _HK, day=day) is answer
    assert seen == [("HK", day, "h", 1)]


def test_hk_futu_raising_is_unknown(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("sdk broke")

    monkeypatch.setattr(futu_sync, "market_open_on_futu", boom)
    assert main._morning_gap_market_open(
        "hk-morning-gap", _HK, day=date(2026, 12, 25)
    ) is None


@pytest.mark.parametrize("mode, section", [
    ("morning-gap", "morning_gap"), ("hk-morning-gap", "hk_morning_gap"),
])
def test_switch_off_treats_every_day_as_open(monkeypatch, mode, section):
    monkeypatch.setattr(
        futu_sync, "market_open_on_futu",
        lambda *a, **k: pytest.fail("switched off: no calendar lookup"),
    )
    cfg = {section: {"skip_closed_days": False}}
    assert main._morning_gap_market_open(mode, cfg, day=date(2026, 12, 25)) is True


def test_missing_section_defers_to_the_run_path():
    # The run path reports "No [morning_gap] config section found".
    assert main._morning_gap_market_open("morning-gap", {}, day=date(2026, 12, 25)) is True


# --- main._morning_gap_closed_today: the exit decision ---


def test_closed_day_exits_and_says_so(monkeypatch, caplog):
    monkeypatch.setattr(main, "_morning_gap_market_open", lambda m, c: False)
    with caplog.at_level("INFO"):
        assert main._morning_gap_closed_today("hk-morning-gap", _HK) is True
    assert "[HK Morning Gap] Market closed today, exiting" in caplog.text


@pytest.mark.parametrize("answer", [True, None])
def test_open_or_unknown_day_scans(monkeypatch, caplog, answer):
    monkeypatch.setattr(main, "_morning_gap_market_open", lambda m, c: answer)
    with caplog.at_level("INFO"):
        assert main._morning_gap_closed_today("morning-gap", _US) is False
    assert "closed" not in caplog.text


def test_shipped_config_has_the_switch_on_in_both_markets():
    import tomllib
    from pathlib import Path

    with open(Path(main.__file__).resolve().parent / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["morning_gap"]["skip_closed_days"] is True
    assert cfg["hk_morning_gap"]["skip_closed_days"] is True
