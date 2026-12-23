"""港股 Morning Gap 扫描时点: 开盘后 +1 / +2 / +5 / +10 / +15 / +20 / +30
(2026-12-23, 此前是 +10…+60 每 10 分钟)。

时点写在三处, 必须一起改: `[hk_morning_gap].scan_offsets`、launchd plist、
`schedule_morning_gap_wakes.HK_GAP_SLOTS` (每个时点前 1 分钟的 pmset 唤醒)。
"""

import plistlib
import sys
import tomllib
from pathlib import Path

import pytest

import main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

HK = [1, 2, 5, 10, 15, 20, 30]
HK_OPEN_MIN = 9 * 60 + 30


def _hk_cfg():
    with open(ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)["hk_morning_gap"]


def test_shipped_config_scans_at_the_seven_offsets():
    assert _hk_cfg()["scan_offsets"] == HK


def test_plist_fires_every_configured_offset_mon_to_fri():
    slots = plistlib.loads(
        (ROOT / "scripts" / "com.xue.finviz-to-tv.hk-morning-gap.plist").read_bytes()
    )["StartCalendarInterval"]
    fired = {(s["Weekday"], s["Hour"] * 60 + s["Minute"]) for s in slots}
    want = {(wd, HK_OPEN_MIN + off) for wd in range(1, 6) for off in HK}
    assert fired == want and len(slots) == 35


def test_wake_slots_match_the_offsets():
    from schedule_morning_gap_wakes import HK_GAP_SLOTS

    want = [f"{(HK_OPEN_MIN + o) // 60:02d}:{(HK_OPEN_MIN + o) % 60:02d}" for o in HK]
    assert HK_GAP_SLOTS == want


@pytest.mark.parametrize("minutes, expected", [
    (1.05, 1),    # 窗口预检, 刚启动
    (1.42, 1),    # 20s 网络等待之后
    (1.99, 1),
    (2.42, 2),
    (3.50, 2),    # +2 晚了 90s 仍算 +2
    (5.42, 5),
    (15.4, 15),
    (30.4, 30),
    (25.4, None),  # 港股没有 +25
    (40.4, None),  # +40 / +50 / +60 已取消
    (0.2, 1),      # 手动早跑一点: 取最近的时点
])
def test_a_run_is_matched_to_its_slot(minutes, expected):
    tol = _hk_cfg()["offset_tolerance_minutes"]
    assert main._match_scan_offset(minutes, HK, tol) == expected


def test_plus_1_asks_for_a_sliver_of_an_average_hk_day():
    pace = _hk_cfg()["cumulative_volume_pace"]
    assert main._cumulative_volume_ratio(pace, 1, 330) == pytest.approx(2 / 330)
    assert main._cumulative_volume_ratio(pace, 30, 330) == pytest.approx(60 / 330)
