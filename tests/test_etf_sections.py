"""ETF sections: GappersToday 里的票按所属 ETF 分 section (多只 ETF 时归 3M 最强的那只)。"""

import json
from datetime import date

import etf_holdings_rs
import etf_sections

_TODAY = date(2026, 12, 30)


def _cache(tmp_path, day, data):
    """写一份 etf_holdings_<day>.json (stockanalysis 来源)。"""
    etf_holdings_rs.save_cache(
        tmp_path, day,
        {etf: etf_holdings_rs.Constituents(list(syms), "stockanalysis", list(us))
         for etf, (syms, us) in data.items()},
    )


_SECTIONS = [
    {"etf": "BUG", "name": "网络安全", "symbols": ["OKTA", "CRWD", "NET"]},
    {"etf": "WCLD", "name": "云软件 (SaaS)", "symbols": ["OKTA", "FROG"]},
    {"etf": "XBI", "name": "生物科技", "symbols": ["MRNA", "TWST"]},
]


# --- build_layout: 分组规则 ---

def test_a_stock_in_several_etfs_goes_under_the_strongest_one():
    """OKTA 同时在 BUG 和 WCLD: sections 按 3M 强度排好, 归第一只 (BUG)。"""
    got = etf_sections.build_layout(["OKTA", "FROG"], _SECTIONS)
    assert got == ["###BUG 网络安全", "OKTA", "###WCLD 云软件 (SaaS)", "FROG"]


def test_sections_follow_etf_strength_and_tickers_are_alphabetical_inside():
    got = etf_sections.build_layout(["TWST", "MRNA", "NET", "CRWD"], _SECTIONS)
    assert got == ["###BUG 网络安全", "CRWD", "NET", "###XBI 生物科技", "MRNA", "TWST"]


def test_names_in_no_etf_go_to_other_at_the_end():
    got = etf_sections.build_layout(["YOU", "OKTA", "ARQQ"], _SECTIONS)
    assert got == ["###BUG 网络安全", "OKTA", "###OTHER", "ARQQ", "YOU"]


def test_no_match_at_all_is_a_flat_sorted_list_without_headers():
    """港股时段 (HKEX:522) 或没有一只归得上: 不要只剩一个 OTHER 标题。"""
    assert etf_sections.build_layout(["HKEX:522", "HKEX:9988"], _SECTIONS) == [
        "HKEX:522", "HKEX:9988"]
    assert etf_sections.build_layout(["YOU", "ARQQ"], []) == ["ARQQ", "YOU"]


def test_class_share_spelling_matches_either_way():
    """扫描给 BRK-B, stockanalysis 给 BRK.B; 写进列表的仍是扫描的原样。"""
    sections = [{"etf": "XLF", "name": "金融", "symbols": ["BRK.B", "JPM"]}]
    assert etf_sections.build_layout(["BRK-B"], sections) == ["###XLF 金融", "BRK-B"]


def test_section_label_has_no_comma():
    """TV 导出 .txt 用逗号分隔: 标题里的逗号会把它切成两段。"""
    assert etf_sections.section_label("FOTO", "光子学 (光通信与激光, 2026-10-12 加入)") == (
        "FOTO 光子学 (光通信与激光 2026-10-12 加入)")
    assert etf_sections.section_label("BUG", "") == "BUG"


# --- write_state / load_state: us-eod 写, morning-gap 读 ---

def test_state_keeps_etf_strength_order_and_us_symbols_only(tmp_path):
    _cache(tmp_path, _TODAY, {
        "XBI": (["MRNA", "TWST"], ["MRNA", "TWST"]),
        "BUG": (["OKTA", "TYO:4704", "CRWD"], ["OKTA", "CRWD"]),   # 海外代码不进
    })
    path = etf_sections.write_state(
        tmp_path, _TODAY, ["BUG", "XBI"], {"BUG": "网络安全", "XBI": "生物科技"})
    assert path == tmp_path / "state" / "etf_sections.json"
    raw = json.loads(path.read_text())
    assert raw["as_of"] == "2026-12-30"
    assert raw["sections"] == [
        {"etf": "BUG", "name": "网络安全", "symbols": ["OKTA", "CRWD"]},
        {"etf": "XBI", "name": "生物科技", "symbols": ["MRNA", "TWST"]},
    ]
    assert etf_sections.load_state(tmp_path, _TODAY) == raw["sections"]


def test_state_walks_back_to_an_earlier_cache_per_etf(tmp_path):
    """今天 stockanalysis 没抓到 XBI: 用几天内最近的一份。"""
    _cache(tmp_path, date(2026, 12, 28), {"XBI": (["MRNA"], ["MRNA"]),
                                          "BUG": (["OLD"], ["OLD"])})
    _cache(tmp_path, _TODAY, {"BUG": (["OKTA"], ["OKTA"])})
    etf_sections.write_state(tmp_path, _TODAY, ["XBI", "BUG"], {})
    assert etf_sections.load_state(tmp_path, _TODAY) == [
        {"etf": "XBI", "name": "", "symbols": ["MRNA"]},
        {"etf": "BUG", "name": "", "symbols": ["OKTA"]},     # 今天的优先
    ]


def test_legacy_cache_without_us_marker_falls_back_to_the_symbol_regex(tmp_path):
    etf_holdings_rs.save_cache(tmp_path, _TODAY, {
        "BUG": etf_holdings_rs.Constituents(["OKTA", "TYO:4704", "FGXXX"], "stockanalysis")})
    etf_sections.write_state(tmp_path, _TODAY, ["BUG"], {})
    assert etf_sections.load_state(tmp_path, _TODAY)[0]["symbols"] == ["OKTA"]


def test_no_constituents_leaves_the_previous_state_alone(tmp_path):
    """成分股一只都没有 (缓存被清 / 云端构建): 不要用空文件盖掉昨天的。"""
    _cache(tmp_path, _TODAY, {"BUG": (["OKTA"], ["OKTA"])})
    etf_sections.write_state(tmp_path, _TODAY, ["BUG"], {})
    later = date(2027, 1, 20)                       # 缓存早已超出回溯窗口
    assert etf_sections.write_state(tmp_path, later, ["BUG"], {}) is None
    assert json.loads(etf_sections.state_path(tmp_path).read_text())["as_of"] == "2026-12-30"


def test_load_state_missing_stale_or_corrupt_is_none(tmp_path):
    assert etf_sections.load_state(tmp_path, _TODAY) is None
    _cache(tmp_path, _TODAY, {"BUG": (["OKTA"], ["OKTA"])})
    etf_sections.write_state(tmp_path, _TODAY, ["BUG"], {})
    assert etf_sections.load_state(tmp_path, date(2027, 1, 6)) is not None   # 7 天
    assert etf_sections.load_state(tmp_path, date(2027, 1, 7)) is None       # 8 天: 过期
    etf_sections.state_path(tmp_path).write_text("{not json")
    assert etf_sections.load_state(tmp_path, _TODAY) is None


# --- layout_for: main 调的入口 ---

def test_layout_for_reads_the_state_and_never_raises(tmp_path):
    assert etf_sections.layout_for(["MU", "AMD"], tmp_path, _TODAY) == ["AMD", "MU"]
    _cache(tmp_path, _TODAY, {"BUG": (["OKTA"], ["OKTA"])})
    etf_sections.write_state(tmp_path, _TODAY, ["BUG"], {"BUG": "网络安全"})
    assert etf_sections.layout_for(["YOU", "OKTA"], tmp_path, _TODAY) == [
        "###BUG 网络安全", "OKTA", "###OTHER", "YOU"]
