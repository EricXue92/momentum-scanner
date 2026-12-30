"""TradingView GappersToday: 美股 Morning Gap 当天累计的票, 新的一天自动换掉前一天的。"""

import main
import tv_sync


# --- _tv_sync: [tv_sync].only_lists 白名单 ---

def _tv_cfg(**extra):
    return {
        "tv_sync": {
            "enabled": True,
            "lists": {"morning_gap": "GappersToday", "leaders": "Leaders"},
            "append_only_lists": ["Leaders"],
            **extra,
        }
    }


def _capture_tv(monkeypatch):
    calls = []

    def fake_sync(tickers, list_name, market, append_only=False):
        calls.append((list(tickers), list_name, append_only))
        return True

    monkeypatch.setattr(main, "sync_to_tv", fake_sync)
    return calls


def test_only_lists_blocks_every_other_mapped_list(monkeypatch):
    """用户在 TV 上有手工维护的同名列表 (Leaders / IPO): 白名单之外的一律不碰。"""
    calls = _capture_tv(monkeypatch)
    cfg = _tv_cfg(only_lists=["GappersToday"])
    main._tv_sync(cfg, "leaders", ["AAPL"], "US")
    assert calls == []


def test_only_lists_lets_the_listed_one_through_as_a_replacing_sync(monkeypatch):
    calls = _capture_tv(monkeypatch)
    cfg = _tv_cfg(only_lists=["GappersToday"])
    main._tv_sync(cfg, "morning_gap", ["AMD", "MU"], "US")
    assert calls == [(["AMD", "MU"], "GappersToday", False)]


def test_only_lists_unset_syncs_every_mapped_list(monkeypatch):
    calls = _capture_tv(monkeypatch)
    main._tv_sync(_tv_cfg(), "leaders", ["AAPL"], "US")
    assert calls == [(["AAPL"], "Leaders", True)]


# --- _morning_gap_day_tickers: 当天各次扫描的并集 ---

def test_day_tickers_union_todays_scans_and_the_current_one(tmp_path):
    (tmp_path / "2026_12_21_MorningGapPre20.txt").write_text("AMD,MU\n")
    (tmp_path / "2026_12_21_MorningGap5.txt").write_text("MU\nNVDA\n")  # newline fmt
    got = main._morning_gap_day_tickers(tmp_path, "2026_12_21", ["TSLA"])
    assert got == ["AMD", "MU", "NVDA", "TSLA"]


def test_day_tickers_ignore_other_days_and_other_scans(tmp_path):
    (tmp_path / "2026_12_18_MorningGap5.txt").write_text("OLD\n")       # 前一天
    (tmp_path / "2026_12_21_GapUp.txt").write_text("EODNAME\n")        # EOD 组
    (tmp_path / "2026_12_21_HKMorningGap10.txt").write_text("HKEX:5\n")  # 港股
    got = main._morning_gap_day_tickers(tmp_path, "2026_12_21", ["MU"])
    assert got == ["MU"]


def test_day_tickers_empty_when_nothing_was_found_today(tmp_path):
    (tmp_path / "2026_12_18_MorningGap5.txt").write_text("OLD\n")
    assert main._morning_gap_day_tickers(tmp_path, "2026_12_21", []) == []


# --- tv_sync.sync_to_tv: 按裸代码比对 (TV 存的是 NASDAQ:MU, 我们给的是 MU) ---

class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = ""

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, symbols):
        self.symbols = symbols
        self.posts = []
        self.status = {}          # op -> HTTP status (default 200)
        self.headers = {}
        self.cookies = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        if url.endswith("/custom/"):
            return _Resp([{"name": "GappersToday", "id": 7}])
        return _Resp({"symbols": list(self.symbols)})

    def post(self, url, json=None, params=None):
        op = url.rstrip("/").rsplit("/", 1)[-1]
        self.posts.append((op, list(json)))
        return _Resp({}, self.status.get(op, 200))


def _fake_tv(monkeypatch, symbols):
    client = _FakeClient(symbols)
    monkeypatch.setattr(tv_sync, "_cookies", {"sessionid": "x", "sessionid_sign": "y"})
    monkeypatch.setattr(tv_sync, "_list_cache", None)
    monkeypatch.setattr(tv_sync, "_client", lambda cookies: client)
    return client


def test_replacing_sync_removes_only_stale_names_and_adds_only_new_ones(monkeypatch):
    """昨天的 OLD 删掉, 今天新出的 AMD 加上, 已经在列表里的 MU 不动 ——
    不是每次扫描都把整个列表清空重加。"""
    client = _fake_tv(monkeypatch, ["NASDAQ:MU", "NYSE:OLD"])
    assert tv_sync.sync_to_tv(["AMD", "MU"], "GappersToday", "US") is True
    assert client.posts == [("remove", ["NYSE:OLD"]), ("append", ["AMD"])]


def test_replacing_sync_with_nothing_to_change_posts_nothing(monkeypatch):
    client = _fake_tv(monkeypatch, ["NASDAQ:MU", "NASDAQ:AMD"])
    assert tv_sync.sync_to_tv(["AMD", "MU"], "GappersToday", "US") is True
    assert client.posts == []


# --- 同步失败: 重试一次, 仍失败则 ntfy 告警 (每天一次) ---

from datetime import date
from pathlib import Path
from unittest.mock import patch

from cleanup import cleanup_old_outputs
from notify import notify_tv_sync_failed

_NOTIFY_CFG = {"notify": {"enabled": True, "ntfy_topic": "t"}}
_TODAY = "2026_12_21"


def _gap_cfg():
    return {
        **_NOTIFY_CFG,
        "tv_sync": {
            "enabled": True,
            "only_lists": ["GappersToday"],
            "lists": {"morning_gap": "GappersToday", "morning_gap_pre": "GappersToday"},
            "append_only_lists": [],
        },
    }


def _scripted_sync(monkeypatch, results):
    """sync_to_tv 依次返回 results 里的值; 记录每次收到的票。"""
    calls = []
    outcomes = list(results)

    def fake_sync(tickers, list_name, market, append_only=False):
        calls.append(list(tickers))
        return outcomes.pop(0)

    monkeypatch.setattr(main, "sync_to_tv", fake_sync)
    monkeypatch.setattr(main, "_TV_SYNC_RETRY_DELAY_SEC", 0)
    return calls


def test_tv_sync_reports_whether_the_write_happened(monkeypatch):
    _scripted_sync(monkeypatch, [True, False])
    cfg = _gap_cfg()
    assert main._tv_sync(cfg, "morning_gap", ["MU"], "US") is True
    assert main._tv_sync(cfg, "morning_gap", ["MU"], "US") is False
    assert main._tv_sync(cfg, "leaders", ["MU"], "US") is None       # 没映射 / 白名单外
    assert main._tv_sync(cfg, "morning_gap", [], "US") is None       # 空列表


def test_morning_gap_tv_sync_sends_the_days_union(monkeypatch, tmp_path):
    (tmp_path / f"{_TODAY}_MorningGapPre20.txt").write_text("AMD,MU\n")
    calls = _scripted_sync(monkeypatch, [True])
    with patch("main.notify_tv_sync_failed") as alert:
        main._tv_sync_morning_gap(
            _gap_cfg(), "morning_gap", tmp_path, _TODAY, ["NVDA"], tmp_path
        )
    assert calls == [["AMD", "MU", "NVDA"]]
    alert.assert_not_called()


def test_morning_gap_tv_sync_retries_once_and_stays_quiet_when_the_retry_works(
    monkeypatch, tmp_path
):
    calls = _scripted_sync(monkeypatch, [False, True])
    with patch("main.notify_tv_sync_failed") as alert:
        main._tv_sync_morning_gap(
            _gap_cfg(), "morning_gap", tmp_path, _TODAY, ["MU"], tmp_path
        )
    assert calls == [["MU"], ["MU"]]
    alert.assert_not_called()


def test_morning_gap_tv_sync_alerts_when_both_attempts_fail(monkeypatch, tmp_path):
    calls = _scripted_sync(monkeypatch, [False, False])
    monkeypatch.setattr(tv_sync, "last_failure", "list index returned 403")
    with patch("main.notify_tv_sync_failed") as alert:
        main._tv_sync_morning_gap(
            _gap_cfg(), "morning_gap", tmp_path, _TODAY, ["MU"], tmp_path
        )
    assert len(calls) == 2
    assert alert.call_count == 1
    list_name, reason = alert.call_args.args[:2]
    assert list_name == "GappersToday"
    assert "403" in reason


def test_morning_gap_tv_sync_never_raises(monkeypatch, tmp_path):
    """同步是附带动作: 它炸了也不能让扫描进程以失败退出。"""
    def boom(*a, **k):
        raise RuntimeError("tv exploded")

    monkeypatch.setattr(main, "sync_to_tv", boom)
    main._tv_sync_morning_gap(
        _gap_cfg(), "morning_gap", tmp_path, _TODAY, ["MU"], tmp_path
    )


def test_expired_cookie_is_recorded_as_the_failure_reason(monkeypatch):
    client = _fake_tv(monkeypatch, [])
    client.get = lambda url: _Resp([], status_code=403)
    assert tv_sync.sync_to_tv(["MU"], "GappersToday", "US") is False
    assert "403" in tv_sync.last_failure


def test_a_successful_sync_clears_the_previous_failure_reason(monkeypatch):
    _fake_tv(monkeypatch, ["NASDAQ:MU"])
    monkeypatch.setattr(tv_sync, "last_failure", "stale reason")
    assert tv_sync.sync_to_tv(["MU"], "GappersToday", "US") is True
    assert tv_sync.last_failure is None


def test_alert_is_high_priority_and_names_list_and_reason(tmp_path: Path):
    with patch("notify._ntfy_post", return_value=True) as post:
        notify_tv_sync_failed(
            "GappersToday", "list index returned 403", _NOTIFY_CFG, tmp_path, _TODAY
        )
    _server, _topic, title, body = post.call_args.args
    assert "GappersToday" in title
    assert "403" in body
    assert post.call_args.kwargs["priority"] == "high"
    title.encode("ascii")  # goes into an HTTP header


def test_alert_fires_once_per_day(tmp_path: Path):
    with patch("notify._ntfy_post", return_value=True) as post:
        for _ in range(3):  # 11 scans against a dead cookie → one banner
            notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
        notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, "2026_12_22")
    assert post.call_count == 2


def test_failed_alert_post_is_retried_by_the_next_scan(tmp_path: Path):
    with patch("notify._ntfy_post", return_value=False):
        notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
    with patch("notify._ntfy_post", return_value=True) as post:
        notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
    assert post.call_count == 1


def test_cleanup_ages_out_the_alert_marker(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    for d in ("2026_12_21", "2026_12_20", "2026_12_19"):
        (state / f"tv_sync_failed_alerted_{d}.txt").write_text("x")
    cleanup_old_outputs(tmp_path, date(2026, 12, 21))
    assert (state / "tv_sync_failed_alerted_2026_12_21.txt").exists()
    assert not (state / "tv_sync_failed_alerted_2026_12_19.txt").exists()


def test_logged_out_session_is_reported_as_a_cookie_problem(monkeypatch):
    """实测 (2026-12-19): cookie 失效时 TV 不返回 401/403, 而是 200 + 空的列表索引。
    告警里必须说"cookie 过期", 而不是让人去手动建一个本来就存在的列表。"""
    client = _fake_tv(monkeypatch, [])
    client.get = lambda url: _Resp([])
    assert tv_sync.sync_to_tv(["MU"], "GappersToday", "US") is False
    assert "cookie" in tv_sync.last_failure.lower()
    assert "create it manually" not in tv_sync.last_failure


# --- last_failure 会进 ntfy (第三方服务): 只能是静态文本, 不能带异常/响应原文 ---

import httpx
import pytest

_SECRET = "s3cr3tsessionvalue"


def _fake_tv_with_secret(monkeypatch, symbols):
    client = _fake_tv(monkeypatch, symbols)
    monkeypatch.setattr(
        tv_sync, "_cookies", {"sessionid": _SECRET, "sessionid_sign": "v3:" + _SECRET}
    )
    return client


def test_exception_text_never_reaches_the_alert_reason(monkeypatch, caplog):
    """httpx 的报错可能带请求头原文 (cookie 里有非法字符时就是 cookie 本身)。"""
    client = _fake_tv_with_secret(monkeypatch, [])

    def boom(url):
        raise httpx.ConnectError(f"Illegal header value b'sessionid={_SECRET}'")

    client.get = boom
    with caplog.at_level("WARNING"):
        assert tv_sync.sync_to_tv(["MU"], "GappersToday", "US") is False
    assert _SECRET not in tv_sync.last_failure
    assert "ConnectError" in tv_sync.last_failure
    assert _SECRET not in caplog.text          # 本地日志里也打码
    assert "<redacted>" in caplog.text


def test_response_body_never_reaches_the_alert_reason(monkeypatch):
    client = _fake_tv_with_secret(monkeypatch, [])

    def post(url, json=None):
        r = _Resp({}, status_code=500)
        r.text = f"internal error for user xue session {_SECRET}"
        return r

    client.post = post
    assert tv_sync.sync_to_tv(["MU"], "GappersToday", "US") is False
    assert "500" in tv_sync.last_failure
    assert "xue" not in tv_sync.last_failure
    assert _SECRET not in tv_sync.last_failure


def _reset_cookie_state(monkeypatch, tmp_path):
    monkeypatch.setattr(tv_sync, "_cookies", None)
    monkeypatch.setattr(tv_sync, "_disabled_reason", None)
    monkeypatch.setattr(tv_sync, "COOKIE_FILE", tmp_path / "tv_cookie.json")
    monkeypatch.delenv("TV_SESSIONID", raising=False)
    monkeypatch.delenv("TV_SESSIONID_SIGN", raising=False)


def test_cookie_values_are_stripped(monkeypatch, tmp_path):
    """从浏览器复制时带上的首尾空格 / 换行不应该让 cookie 失效。"""
    _reset_cookie_state(monkeypatch, tmp_path)
    (tmp_path / "tv_cookie.json").write_text(
        '{"sessionid": "  abc123\\n", "sessionid_sign": " v3:xyz= "}'
    )
    assert tv_sync._load_cookies() == {"sessionid": "abc123", "sessionid_sign": "v3:xyz="}


@pytest.mark.parametrize("bad", ["abc def", "abc\ndef", "abc\tdef", "abc\x00def"])
def test_cookie_with_inner_whitespace_or_control_chars_is_rejected(
    monkeypatch, tmp_path, bad
):
    """这种值进了请求头会让 httpx 报错, 报错信息里带着 cookie 原文。"""
    _reset_cookie_state(monkeypatch, tmp_path)
    import json as _json
    (tmp_path / "tv_cookie.json").write_text(
        _json.dumps({"sessionid": bad, "sessionid_sign": "v3:ok="})
    )
    assert tv_sync._load_cookies() is None
    assert bad not in tv_sync.last_failure


def test_alert_title_stays_ascii_for_a_list_name_with_an_emoji(tmp_path: Path):
    """用户的列表叫 🔥GappersToday。Title 是 HTTP 头, 非 latin-1 字符会让 POST
    直接抛 UnicodeEncodeError —— 告警恰恰在需要它的时候发不出去。"""
    with patch("notify._ntfy_post", return_value=True) as post:
        notify_tv_sync_failed("🔥GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
    _server, _topic, title, body = post.call_args.args
    title.encode("ascii")
    assert "GappersToday" in title
    assert "🔥GappersToday" in body      # 正文是 UTF-8, 保留全名


# --- 港股 Morning Gap 也进 GappersToday (2026-12-23): 与美股互相替换 ---

def _hk_gap_cfg():
    cfg = _gap_cfg()
    cfg["tv_sync"]["lists"]["hk_morning_gap"] = "GappersToday"
    return cfg


def _scripted_sync_with_market(monkeypatch, results):
    calls = []
    outcomes = list(results)

    def fake_sync(tickers, list_name, market, append_only=False):
        calls.append((list(tickers), list_name, market, append_only))
        return outcomes.pop(0)

    monkeypatch.setattr(main, "sync_to_tv", fake_sync)
    monkeypatch.setattr(main, "_TV_SYNC_RETRY_DELAY_SEC", 0)
    return calls


def test_hk_day_tickers_union_todays_hk_scans(tmp_path):
    (tmp_path / f"{_TODAY}_HKMorningGap1.txt").write_text("HKEX:2723\n")
    (tmp_path / f"{_TODAY}_HKMorningGap10.txt").write_text("HKEX:2723,HKEX:700\n")
    (tmp_path / "2026_12_20_HKMorningGap10.txt").write_text("HKEX:9988\n")  # 前一天
    got = main._morning_gap_day_tickers(tmp_path, _TODAY, ["HKEX:1810"], hk=True)
    assert got == ["HKEX:1810", "HKEX:2723", "HKEX:700"]


def test_each_markets_union_leaves_the_other_market_out(tmp_path):
    """互相替换: 港股同步只带港股当天的票 (替换式同步于是清掉前一晚的美股票),
    美股同步只带美股当天的票 (清掉早上的港股票)。即使两边文件在同一个目录。"""
    (tmp_path / f"{_TODAY}_HKMorningGap5.txt").write_text("HKEX:2723\n")
    (tmp_path / f"{_TODAY}_MorningGapPre20.txt").write_text("AMD,MU\n")
    (tmp_path / f"{_TODAY}_MorningGap5.txt").write_text("NVDA\n")
    assert main._morning_gap_day_tickers(tmp_path, _TODAY, [], hk=True) == ["HKEX:2723"]
    assert main._morning_gap_day_tickers(tmp_path, _TODAY, []) == ["AMD", "MU", "NVDA"]


def test_hk_morning_gap_tv_sync_sends_the_hk_days_union(monkeypatch, tmp_path):
    (tmp_path / f"{_TODAY}_HKMorningGap1.txt").write_text("HKEX:2723\n")
    calls = _scripted_sync_with_market(monkeypatch, [True])
    with patch("main.notify_tv_sync_failed") as alert:
        main._tv_sync_morning_gap(
            _hk_gap_cfg(), "hk_morning_gap", tmp_path, _TODAY, ["HKEX:700"],
            tmp_path, market="HK",
        )
    assert calls == [(["HKEX:2723", "HKEX:700"], "GappersToday", "HK", False)]
    alert.assert_not_called()


def test_hk_scan_with_no_hits_still_repairs_the_list_from_earlier_scans(
    monkeypatch, tmp_path
):
    """+1 扫出票但同步失败, +2 没扫出票: +2 仍把当天的票补进列表。"""
    (tmp_path / f"{_TODAY}_HKMorningGap1.txt").write_text("HKEX:2723\n")
    calls = _scripted_sync_with_market(monkeypatch, [True])
    main._tv_sync_morning_gap(
        _hk_gap_cfg(), "hk_morning_gap", tmp_path, _TODAY, [], tmp_path, market="HK"
    )
    assert calls == [(["HKEX:2723"], "GappersToday", "HK", False)]


def test_hk_morning_gap_tv_sync_alerts_for_its_own_market(monkeypatch, tmp_path):
    calls = _scripted_sync_with_market(monkeypatch, [False, False])
    monkeypatch.setattr(tv_sync, "last_failure", "list index returned 403")
    with patch("main.notify_tv_sync_failed") as alert:
        main._tv_sync_morning_gap(
            _hk_gap_cfg(), "hk_morning_gap", tmp_path, _TODAY, ["HKEX:700"],
            tmp_path, market="HK",
        )
    assert len(calls) == 2
    assert alert.call_count == 1
    assert alert.call_args.kwargs["market"] == "HK"


def test_a_morning_hk_alert_does_not_silence_the_evening_us_one(tmp_path: Path):
    """港股 (早上) 和美股 (晚上) 落在同一个 HKT 日期: 早上一次瞬时失败的告警
    不能把晚上 cookie 真过期的告警吞掉。"""
    with patch("notify._ntfy_post", return_value=True) as post:
        for _ in range(3):
            notify_tv_sync_failed(
                "GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY, market="HK"
            )
        assert post.call_count == 1
        notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
        notify_tv_sync_failed("GappersToday", "x", _NOTIFY_CFG, tmp_path, _TODAY)
    assert post.call_count == 2


def test_cleanup_ages_out_the_hk_alert_marker(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    for d in ("2026_12_21", "2026_12_19"):
        (state / f"tv_sync_failed_alerted_HK_{d}.txt").write_text("x")
    cleanup_old_outputs(tmp_path, date(2026, 12, 21))
    assert (state / "tv_sync_failed_alerted_HK_2026_12_21.txt").exists()
    assert not (state / "tv_sync_failed_alerted_HK_2026_12_19.txt").exists()


def test_shipped_config_sends_hk_morning_gap_to_the_same_replacing_list():
    import tomllib
    with open(Path(main.__file__).parent / "config.toml", "rb") as f:
        tv = tomllib.load(f)["tv_sync"]
    name = tv["lists"]["hk_morning_gap"]
    assert name == tv["lists"]["morning_gap"] == tv["lists"]["morning_gap_pre"]
    assert name in tv["only_lists"]
    assert name not in tv["append_only_lists"]     # 替换式, 不是只增不减


# --- 按 ETF 分 section (2026-12-30): 整表按顺序写入, section 是数组里的 "###名字" ---

_LAYOUT = ["###BUG 网络安全", "OKTA", "###OTHER", "YOU"]


def test_layout_sync_writes_the_whole_ordered_list_in_one_replace(monkeypatch):
    client = _fake_tv(monkeypatch, ["NYSE:OLD", "NASDAQ:OKTA"])
    assert tv_sync.sync_to_tv(["OKTA", "YOU"], "GappersToday", "US", layout=_LAYOUT) is True
    assert client.posts == [("replace", _LAYOUT)]


def test_layout_already_on_the_list_posts_nothing(monkeypatch):
    """TV 存的是 NASDAQ:OKTA, 布局里是 OKTA: 按裸代码比, 不要每次扫描都重写。"""
    client = _fake_tv(
        monkeypatch, ["###BUG 网络安全", "NASDAQ:OKTA", "###OTHER", "NYSE:YOU"])
    assert tv_sync.sync_to_tv(["OKTA", "YOU"], "GappersToday", "US", layout=_LAYOUT) is True
    assert client.posts == []


def test_same_names_in_a_different_order_are_rewritten(monkeypatch):
    """ETF 排名变了 / 之前是平铺的: 名字一样, 分组不一样, 也要重写。"""
    client = _fake_tv(monkeypatch, ["NASDAQ:OKTA", "NYSE:YOU"])
    assert tv_sync.sync_to_tv(["OKTA", "YOU"], "GappersToday", "US", layout=_LAYOUT) is True
    assert client.posts == [("replace", _LAYOUT)]


def test_refused_replace_falls_back_to_the_unordered_sync(monkeypatch):
    """replace 接口不认: 宁可没有 section, 名字不能丢。"""
    client = _fake_tv(monkeypatch, ["NYSE:OLD", "NASDAQ:OKTA"])
    client.status["replace"] = 404
    assert tv_sync.sync_to_tv(["OKTA", "YOU"], "GappersToday", "US", layout=_LAYOUT) is True
    assert client.posts == [
        ("replace", _LAYOUT), ("remove", ["NYSE:OLD"]), ("append", ["YOU"])]
    assert tv_sync.last_failure is None


def test_flat_layout_clears_the_previous_sessions_headers(monkeypatch):
    """港股早上换掉前一晚的美股票: 平铺布局一次写入, 旧的 section 标题一起没了。"""
    client = _fake_tv(monkeypatch, ["###BUG 网络安全", "NASDAQ:OKTA"])
    flat = ["HKEX:522", "HKEX:9988"]
    assert tv_sync.sync_to_tv(flat, "GappersToday", "HK", layout=flat) is True
    assert client.posts == [("replace", flat)]


def test_append_only_list_ignores_a_layout(monkeypatch):
    client = _fake_tv(monkeypatch, ["NASDAQ:OKTA"])
    assert tv_sync.sync_to_tv(
        ["OKTA", "YOU"], "GappersToday", "US", append_only=True, layout=_LAYOUT) is True
    assert client.posts == [("append", ["YOU"])]


def _capture_layout(monkeypatch):
    calls = []

    def fake_sync(tickers, list_name, market, append_only=False, layout=None):
        calls.append((list(tickers), list_name, market, layout))
        return True

    monkeypatch.setattr(main, "sync_to_tv", fake_sync)
    return calls


def _sections_state(tmp_path):
    import etf_holdings_rs
    import etf_sections

    today = date.today()
    etf_holdings_rs.save_cache(tmp_path, today, {
        "BUG": etf_holdings_rs.Constituents(["OKTA"], "stockanalysis", ["OKTA"])})
    etf_sections.write_state(tmp_path, today, ["BUG"], {"BUG": "网络安全"})


def test_tv_sync_lays_a_section_list_out_by_etf(monkeypatch, tmp_path):
    _sections_state(tmp_path)
    calls = _capture_layout(monkeypatch)
    cfg = _tv_cfg(etf_section_lists=["GappersToday"])
    main._tv_sync(cfg, "morning_gap", ["YOU", "OKTA"], "US", tmp_path)
    assert calls == [(["YOU", "OKTA"], "GappersToday", "US", _LAYOUT)]


def test_tv_sync_hk_session_is_flat_even_with_a_state_file(monkeypatch, tmp_path):
    _sections_state(tmp_path)
    calls = _capture_layout(monkeypatch)
    cfg = _tv_cfg(etf_section_lists=["GappersToday"])
    main._tv_sync(cfg, "morning_gap", ["HKEX:9988", "HKEX:522"], "HK", tmp_path)
    assert calls[0][3] == ["HKEX:522", "HKEX:9988"]


def test_tv_sync_without_the_key_or_the_dir_sends_no_layout(monkeypatch, tmp_path):
    """没配 etf_section_lists / EOD 路径不传 output_dir: 和以前一样的无序同步。"""
    _sections_state(tmp_path)
    calls = _capture_tv(monkeypatch)            # 这个假函数不接受 layout=
    main._tv_sync(_tv_cfg(), "morning_gap", ["OKTA"], "US", tmp_path)
    main._tv_sync(_tv_cfg(etf_section_lists=["GappersToday"]), "morning_gap", ["OKTA"], "US")
    main._tv_sync(_tv_cfg(etf_section_lists=["Leaders"]), "leaders", ["OKTA"], "US", tmp_path)
    assert [c[1] for c in calls] == ["GappersToday", "GappersToday", "Leaders"]


def test_tv_sync_sections_failure_still_syncs_the_names(monkeypatch, tmp_path):
    import etf_sections

    def boom(*a, **k):
        raise RuntimeError("bad state")

    monkeypatch.setattr(etf_sections, "layout_for", boom)
    calls = _capture_tv(monkeypatch)
    cfg = _tv_cfg(etf_section_lists=["GappersToday"])
    assert main._tv_sync(cfg, "morning_gap", ["OKTA"], "US", tmp_path) is True
    assert calls == [(["OKTA"], "GappersToday", False)]


def test_morning_gap_path_passes_the_output_dir_so_sections_apply(monkeypatch, tmp_path):
    _sections_state(tmp_path)
    calls = _capture_layout(monkeypatch)
    cfg = _tv_cfg(etf_section_lists=["GappersToday"])
    scan_dir = tmp_path / "TV" / "US"
    scan_dir.mkdir(parents=True)
    main._tv_sync_morning_gap(cfg, "morning_gap", scan_dir, _TODAY, ["OKTA", "YOU"], tmp_path)
    assert calls == [(["OKTA", "YOU"], "GappersToday", "US", _LAYOUT)]


def test_live_config_sections_only_the_gappers_list():
    import tomllib

    with open(Path(main.__file__).with_name("config.toml"), "rb") as f:
        tv = tomllib.load(f)["tv_sync"]
    assert tv["etf_section_lists"] == ["🔥GappersToday"]
    assert not set(tv["etf_section_lists"]) & set(tv["append_only_lists"])
