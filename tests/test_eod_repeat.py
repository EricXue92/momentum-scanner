"""EOD Repeat: 已在跨日 master 里、今天又命中事件类 Longs 子组的老票。"""

from main import _repeat_hits


def test_all_new_tickers_yield_no_repeats():
    assert _repeat_hits("[Repeat/gap_up]", ["AAA", "BBB"], {"ZZZ"}) == []


def test_all_seen_tickers_are_all_repeats():
    seen = {"AAA", "BBB"}
    assert _repeat_hits("[Repeat/gap_up]", ["AAA", "BBB"], seen) == ["AAA", "BBB"]


def test_mixed_returns_only_the_seen_subset_in_input_order():
    seen = {"BBB", "DDD"}
    assert _repeat_hits(
        "[Repeat/high_volume]", ["AAA", "BBB", "CCC", "DDD"], seen
    ) == ["BBB", "DDD"]


def test_does_not_mutate_the_master_set():
    seen = {"BBB"}
    _repeat_hits("[Repeat/earnings_gap]", ["AAA", "BBB"], seen)
    assert seen == {"BBB"}


def test_empty_candidate_list_is_empty():
    assert _repeat_hits("[Repeat/top_gainers]", [], {"AAA"}) == []


def test_config_repeat_keys_all_match_a_real_longs_group():
    """A typo'd key would silently collect nothing — catch it here."""
    import tomllib
    from pathlib import Path

    cfg = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "config.toml").read_text("utf-8")
    )
    longs_keys = {g["key"] for g in cfg["longs"]}
    assert set(cfg["eod_repeat"]["keys"]) <= longs_keys


# --- _collect_repeats: Repeat 取自组内优先级去重之前的名单 ---

_EVENT_KEYS = {"the_setup", "earnings_gap", "high_volume", "gap_up", "top_gainers"}


def test_old_name_at_52w_high_that_also_fired_an_event_group_is_a_repeat():
    """new_high_52w 排在 high_volume 前面, 组内去重后 OLD 只留在 new_high_52w
    (不是 Repeat key) —— 但它今天确实命中了 high_volume, 必须进 Repeat。"""
    import main

    per_strategy = [
        ("the_setup", "The Setup", set()),
        ("earnings_gap", "Earnings Gap", set()),
        ("new_high_52w", "52W New High", {"OLD", "NEWHIGH"}),
        ("high_volume", "Relative Volume Surge", {"OLD", "FRESH"}),
    ]
    seen = {"OLD"}
    assert main._collect_repeats(per_strategy, _EVENT_KEYS, seen) == {"OLD"}


def test_old_name_only_at_52w_high_is_not_a_repeat():
    """持续状态组不是 Repeat key: 只停在新高、没命中事件组的老票不进 Repeat。"""
    import main

    per_strategy = [
        ("new_high_52w", "52W New High", {"STAYER"}),
        ("gap_up", "Gap Up", {"OTHER"}),
    ]
    assert main._collect_repeats(per_strategy, _EVENT_KEYS, {"STAYER"}) == set()


def test_new_name_firing_two_event_groups_is_not_a_repeat():
    """今天才第一次出现的票不在 master 里, 命中几个事件组都不算 Repeat;
    收集过程也不能改 master。"""
    import main

    per_strategy = [
        ("the_setup", "The Setup", {"FRESH"}),
        ("high_volume", "Relative Volume Surge", {"FRESH"}),
    ]
    seen = {"OLD"}
    assert main._collect_repeats(per_strategy, _EVENT_KEYS, seen) == set()
    assert seen == {"OLD"}


def test_no_repeat_keys_collects_nothing():
    import main

    per_strategy = [("high_volume", "Relative Volume Surge", {"OLD"})]
    assert main._collect_repeats(per_strategy, set(), {"OLD"}) == set()
