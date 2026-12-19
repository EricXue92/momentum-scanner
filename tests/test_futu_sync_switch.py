"""[futu].sync_watchlists: 只关"把扫描结果写进牛牛自选分组", 不关 Futu 数据源。

[futu].enabled 同时管着行情/市值/盘前发现等数据获取, 不能拿它来关同步。"""

import main


def _cfg(**futu_extra):
    return {
        "futu": {
            "enabled": True,
            "groups": {"longs_high_volume": "HighVolume"},
            "append_only_groups": ["HighVolume"],
            **futu_extra,
        }
    }


def _capture_sync(monkeypatch):
    calls = []

    def fake_sync(tickers, group_name, market, **kwargs):
        calls.append((list(tickers), group_name, market))
        return True

    monkeypatch.setattr(main, "sync_to_futu", fake_sync)
    return calls


def test_sync_watchlists_false_skips_the_group_write(monkeypatch):
    calls = _capture_sync(monkeypatch)
    main._futu_sync(_cfg(sync_watchlists=False), "longs_high_volume", ["AAPL"], "US")
    assert calls == []


def test_sync_watchlists_unset_still_syncs(monkeypatch):
    """Key absent = the old behavior: a config without the key keeps syncing."""
    calls = _capture_sync(monkeypatch)
    main._futu_sync(_cfg(), "longs_high_volume", ["AAPL"], "US")
    assert calls == [(["AAPL"], "HighVolume", "US")]


def test_sync_watchlists_true_syncs(monkeypatch):
    calls = _capture_sync(monkeypatch)
    main._futu_sync(_cfg(sync_watchlists=True), "longs_high_volume", ["AAPL"], "US")
    assert calls == [(["AAPL"], "HighVolume", "US")]
