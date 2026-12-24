"""futu_sync.discover_us_recent_listings — the Futu leg of the US IPO pool."""

import sys
import types
from datetime import date

import pandas as pd

import futu_sync
from futu_sync import IpoListing, discover_us_recent_listings

TODAY = date(2026, 11, 20)
EXCH = ["US_NASDAQ", "US_NYSE", "US_AMEX"]


def _basic(code, exch, delisting, listing_date):
    return {"code": code, "exchange_type": exch, "delisting": delisting,
            "listing_date": listing_date}


def _snap(code, last=50.0, cap=5e9, open_=49.0, high=52.0, low=48.0, volume=2_000_000):
    return {"code": code, "last_price": last, "total_market_val": cap,
            "open_price": open_, "high_price": high, "low_price": low, "volume": volume}


BASIC = [
    _basic("US.ANT", "US_NASDAQ", False, "2026-11-19"),
    _basic("US.OLD", "US_NYSE", False, "2025-11-19"),     # 366 days back
    _basic("US.EDGE", "US_NYSE", False, "2025-11-20"),    # exactly 365
    _basic("US.FUT", "US_NYSE", False, "2026-11-25"),     # not listed yet
    _basic("US.NTZ", "US_NYSE", False, "1970-01-01"),
    _basic("US.BAD", "US_NYSE", False, ""),
    _basic("US.GONE", "US_NYSE", True, "2026-10-01"),
    _basic("US.PINK", "US_PINK", False, "2026-10-01"),
    _basic("US.KACQ.U", "US_NYSE", False, "2026-11-10"),  # unit: Yahoo symbol differs
    _basic("US.CHEAP", "US_NYSE", False, "2026-10-01"),
    _basic("US.TINY", "US_NYSE", False, "2026-10-01"),
    _basic("US.NOCAP", "US_NYSE", False, "2026-10-01"),
    _basic("US.IDLE", "US_NYSE", False, "2026-11-19"),
]

SNAP = [
    _snap("US.ANT", last=97.17, cap=3.5e11, open_=111.50, high=115.10, low=92.72,
          volume=857_312_300),
    _snap("US.OLD"), _snap("US.EDGE"), _snap("US.FUT"), _snap("US.NTZ"),
    _snap("US.BAD"), _snap("US.GONE"), _snap("US.PINK"), _snap("US.KACQ.U"),
    _snap("US.CHEAP", last=12.0),
    _snap("US.TINY", cap=1e8),
    _snap("US.NOCAP", cap=0),
    # listed, not traded yet: Futu reports "N/A" strings and zero volume
    _snap("US.IDLE", last=25.0, open_="N/A", high="N/A", low="N/A", volume=0),
]


class _Ctx:
    def __init__(self, snapshot_ok=True, snapshot_failures=0):
        self.snapshot_ok = snapshot_ok
        self.snapshot_failures = snapshot_failures   # fail the first N calls
        self.snapshot_calls = 0
        self.requested: list[str] = []
        self.closed = False

    def get_stock_basicinfo(self, **kwargs):
        return 0, pd.DataFrame(BASIC)

    def get_market_snapshot(self, codes):
        self.snapshot_calls += 1
        self.requested.extend(codes)
        if not self.snapshot_ok or self.snapshot_calls <= self.snapshot_failures:
            return -1, "snapshot unavailable"
        snap = pd.DataFrame(SNAP)
        return 0, snap[snap["code"].isin(codes)]

    def close(self):
        self.closed = True


def _install(monkeypatch, ctx, reachable=True):
    fake = types.SimpleNamespace(
        OpenQuoteContext=lambda host, port: ctx,
        RET_OK=0,
        Market=types.SimpleNamespace(US="US", HK="HK"),
        SecurityType=types.SimpleNamespace(STOCK="STOCK"),
    )
    monkeypatch.setitem(sys.modules, "futu", fake)
    monkeypatch.setattr(futu_sync, "_opend_reachable", lambda h, p, **kw: reachable)
    monkeypatch.setattr(futu_sync, "_SNAPSHOT_RETRY_DELAY_SEC", 0.0)
    sleeps: list[float] = []
    monkeypatch.setattr(futu_sync.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def test_recent_listings_selection(monkeypatch):
    ctx = _Ctx()
    _install(monkeypatch, ctx)
    out = discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY)
    assert sorted(out) == ["ANT", "EDGE", "IDLE", "NOCAP"]
    ant = out["ANT"]
    assert isinstance(ant, IpoListing)
    assert ant.listing_date == date(2026, 11, 19) and ant.market_cap == 3.5e11
    assert ant.session_bar == {"open": 111.50, "high": 115.10, "low": 92.72,
                               "close": 97.17, "volume": 857_312_300.0}
    assert out["NOCAP"].market_cap is None      # unknown cap: left for the Finviz cap
    assert out["IDLE"].session_bar is None      # has not traded: no bar, no crash
    assert ctx.closed


def test_recent_listings_snapshot_only_for_date_matches(monkeypatch):
    ctx = _Ctx()
    _install(monkeypatch, ctx)
    discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY)
    assert sorted(ctx.requested) == [
        "US.ANT", "US.CHEAP", "US.EDGE", "US.IDLE", "US.NOCAP", "US.TINY",
    ]


def test_recent_listings_none_when_opend_down(monkeypatch):
    ctx = _Ctx()
    _install(monkeypatch, ctx, reachable=False)
    assert discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY) is None
    assert ctx.requested == []


def test_recent_listings_none_when_snapshot_fails(monkeypatch):
    ctx = _Ctx(snapshot_ok=False)
    _install(monkeypatch, ctx)
    assert discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY) is None
    assert ctx.snapshot_calls == 2      # one retry, then give up
    assert ctx.closed


def test_recent_listings_snapshot_failure_is_retried_once(monkeypatch):
    # One transient snapshot error must not cost the whole Futu leg: it is
    # the only leg that carries a first-day listing.
    ctx = _Ctx(snapshot_failures=1)
    sleeps = _install(monkeypatch, ctx)
    out = discover_us_recent_listings(365, 300_000_000, 20.0, EXCH, TODAY)
    assert sorted(out) == ["ANT", "EDGE", "IDLE", "NOCAP"]
    assert ctx.snapshot_calls == 2
    assert sleeps == [futu_sync._SNAPSHOT_RETRY_DELAY_SEC]
    assert ctx.closed
