"""Unit tests for TOU program window interpretation."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from dsem.tou import (
    TOU_NUM_PROGRAMS,
    active_program_index,
    grid_charge_allowed_hours,
    plan_to_programs,
    program_windows,
    source_at,
)

# Mirrors the live inverter: programs at 01/05/09/13/17/21,
# Disabled in the morning, Grid in the afternoon/night.
STATES = ["Disabled"] * 3 + ["Grid"] * 3
TIMES = ["01:00", "05:00", "09:00", "13:00", "17:00", "21:00"]


def test_program_windows_sorted():
    windows = program_windows(STATES, TIMES)
    assert windows == [
        (60, "disabled"), (300, "disabled"), (540, "disabled"),
        (780, "grid"), (1020, "grid"), (1260, "grid"),
    ]


def test_source_at_wraps_midnight():
    windows = program_windows(STATES, TIMES)
    assert source_at(windows, 0) == "grid"       # 00:xx -> program 6
    assert source_at(windows, 60) == "disabled"  # 01:00 -> program 1
    assert source_at(windows, 720) == "disabled"  # 12:00 -> program 3
    assert source_at(windows, 800) == "grid"     # 13:20 -> program 4
    assert source_at(windows, 1380) == "grid"    # 23:00 -> program 6


def test_grid_charge_allowed_hours():
    windows = program_windows(STATES, TIMES)
    first = datetime(2026, 11, 12, 10, 0)
    allowed = grid_charge_allowed_hours(windows, first, 24)
    # 10:00-12:59 blocked (program 3), 13:00+ allowed (program 4).
    assert allowed[0] is False   # 10:00
    assert allowed[2] is False   # 12:00
    assert allowed[3] is True    # 13:00
    assert allowed[10] is True   # 20:00
    # Next day 00:00-00:59 still program 6 -> allowed; 01:00 blocked.
    assert allowed[14] is True   # next-day 00:00
    assert allowed[15] is False  # next-day 01:00


def test_both_counts_as_grid_source():
    windows = program_windows(["Both"] * 6, TIMES)
    assert source_at(windows, 120) == "both"
    allowed = grid_charge_allowed_hours(
        windows, datetime(2026, 11, 12, 3, 0), 2
    )
    assert all(allowed)


def test_active_program_index_wraps():
    # 00:30 -> program 6 (index 5, started 21:00); 12:00 -> program 3
    # (index 2, started 09:00); 23:00 -> program 6.
    assert active_program_index(TIMES, 30) == 5
    assert active_program_index(TIMES, 720) == 2
    assert active_program_index(TIMES, 1380) == 5
    assert active_program_index([None] * 6, 100) is None


def test_invalid_entries_dropped():
    windows = program_windows(
        ["Grid", None, "bogus_state", "Disabled"],
        ["25:99", "09:00", "13:00", None],
    )
    assert windows == [(780, "bogus_state")]
    assert source_at(windows, 800) == "bogus_state"
    # Unknown source is not a grid source -> blocked.
    allowed = grid_charge_allowed_hours(
        windows, datetime(2026, 11, 12, 13, 30), 1
    )
    assert allowed == [False]


# ---------------------------------------------------------------------------
# plan_to_programs — write side (nodo-común model)
# ---------------------------------------------------------------------------

T0 = datetime(2026, 10, 18, 0, 0)


def _plan(actions, batt_w=2000.0, soc_end=50.0):
    return SimpleNamespace(slots=[
        SimpleNamespace(
            start=T0 + timedelta(hours=i), action=a,
            battery_power_w=batt_w, soc_end_pct=soc_end,
        )
        for i, a in enumerate(actions)
    ])


def test_plan_to_programs_discharge_maps_floor():
    programs = plan_to_programs(_plan(["discharge"] * 24), 35.0)
    assert len(programs) == TOU_NUM_PROGRAMS
    for p in programs:
        assert p["soc"] == 35.0            # discharge floor = reserve
        assert p["charging"] == "Disabled"  # no grid charge at peak
        assert p["voltage"] == 47.5        # aligned with low_voltage
        assert p["power"] == 2000.0        # plan's discharge power


def test_plan_to_programs_block_maps_high_floor():
    programs = plan_to_programs(_plan(["import"] * 24), 35.0)
    for p in programs:
        assert p["soc"] == 99.0            # discharge blocked
        assert p["charging"] == "Disabled"
        assert p["voltage"] == 49.0
        assert p["power"] == 15000.0


def test_plan_to_programs_charge_maps_ceiling_and_grid():
    # 4 charge hours then block: the charge run's ceiling is its
    # FINAL soc target (55 %), the rest stay blocked.
    actions = ["charge_grid"] * 4 + ["import"] * 20
    programs = plan_to_programs(
        _plan(actions, soc_end=55.0), 35.0
    )
    assert len(programs) == TOU_NUM_PROGRAMS
    charge = [p for p in programs if p["charging"] == "Grid"]
    block = [p for p in programs if p["soc"] == 99.0]
    assert charge and all(p["soc"] == 55.0 for p in charge)
    assert block


def test_plan_to_programs_merges_many_transitions():
    # Alternating classes every hour -> 24 runs merged down to 6.
    actions = ["discharge", "import"] * 12
    programs = plan_to_programs(_plan(actions), 35.0)
    assert len(programs) == TOU_NUM_PROGRAMS
    times = [p["time"] for p in programs]
    assert len(set(times)) == TOU_NUM_PROGRAMS  # distinct boundaries


def test_plan_to_programs_pads_few_transitions():
    # A single long run is split into 6 same-class windows.
    programs = plan_to_programs(_plan(["discharge"] * 24), 35.0)
    assert len(programs) == TOU_NUM_PROGRAMS
    starts = [p["time"] for p in programs]
    assert starts == sorted(starts)
    assert len(set(starts)) == TOU_NUM_PROGRAMS


def test_plan_to_programs_backup_elevates_discharge_floor():
    # Elevated reserve (backup mode) flows straight into the floor.
    programs = plan_to_programs(_plan(["discharge"] * 24), 80.0)
    assert all(p["soc"] == 80.0 for p in programs)


def test_plan_to_programs_empty_plan_blocks_day():
    plan = SimpleNamespace(slots=[])
    programs = plan_to_programs(plan, 35.0)
    assert len(programs) == TOU_NUM_PROGRAMS
    assert all(p["soc"] == 99.0 for p in programs)
