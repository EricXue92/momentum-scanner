"""+1 / +2 minute post-open scans (added 2026-12-18).

Two slots one minute apart cannot be told apart by "nearest offset": a scan
launched at +1:00 reads the clock after the 20s network settle, at about
+1:25, and a few seconds of launch delay put it nearer to +2. A scan belongs
to the latest slot at or before the clock; nearest-slot matching stays only
for a run that starts a little early.
"""

import plistlib
import sys
import tomllib
from pathlib import Path

import pytest

import main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

US = [-20, -10, -5, 1, 2, 5, 10, 15, 20, 25, 30]


@pytest.mark.parametrize("minutes, expected", [
    (1.05, 1),    # the pre-check, right at launch
    (1.42, 1),    # after the 20s settle
    (1.60, 1),    # launched 10s late: nearest would say +2
    (1.99, 1),
    (2.05, 2),
    (2.42, 2),
    (3.50, 2),    # a +2 scan delayed by 90s is still the +2 scan
    (5.42, 5),
    (-19.6, -20),
    (-4.6, -5),
    (30.4, 30),
])
def test_a_scan_belongs_to_the_latest_slot_at_or_before_the_clock(minutes, expected):
    assert main._match_scan_offset(minutes, US, 2) == expected


@pytest.mark.parametrize("minutes, expected", [
    (8.5, 10),     # started 90s early: nearest slot, as before
    (-21.0, -20),
    (7.6, None),   # 2.6 past +5 and 2.4 before +10: outside both
    (32.5, None),
    (-23.0, None),
])
def test_early_starts_and_gaps_match_as_before(minutes, expected):
    assert main._match_scan_offset(minutes, US, 2) == expected


def test_the_five_minute_grid_is_unchanged():
    old = [-20, -10, -5, 5, 10, 15, 20, 25, 30]

    def nearest(m):
        best = min(old, key=lambda o: abs(o - m))
        return best if abs(best - m) <= 2 else None

    for tenth in range(-240, 340):
        m = tenth / 10
        assert main._match_scan_offset(m, old, 2) == nearest(m), m


def test_shipped_config_scans_at_plus_1_and_plus_2():
    with open(ROOT / "config.toml", "rb") as f:
        assert tomllib.load(f)["morning_gap"]["scan_offsets"] == US


def test_plist_fires_every_configured_offset_in_both_dst_mappings():
    slots = plistlib.loads(
        (ROOT / "scripts" / "com.xue.finviz-to-tv.morning-gap.plist").read_bytes()
    )["StartCalendarInterval"]
    fired = {(s["Weekday"], s["Hour"] * 60 + s["Minute"]) for s in slots}
    want = {(wd, open_min + off)
            for wd in range(1, 6) for open_min in (21 * 60 + 30, 22 * 60 + 30) for off in US}
    assert fired == want and len(slots) == 110


def test_plus_1_and_plus_2_ask_for_a_sliver_of_an_average_day():
    assert main._cumulative_volume_ratio(2.0, 1, 390) == pytest.approx(2 / 390)
    assert main._cumulative_volume_ratio(2.0, 2, 390) == pytest.approx(4 / 390)
