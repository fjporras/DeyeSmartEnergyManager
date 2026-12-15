"""Read-only interpretation of the Deye time-of-use (TOU) charge programs.

The inverter exposes 6 daily programs, each with a start time and a
charging source (``Disabled`` / ``Grid`` / ``Generator`` / ``Both``).
Program *i* governs the window from its start time until the next
program's start time (wrapping past midnight).

Two halves live here:

- **Read side** (diagnostics): ``program_windows`` / ``source_at`` /
  ``grid_charge_allowed_hours`` interpret the table as configured.
- **Write side** (executor): ``plan_to_programs`` maps the hourly energy
  plan onto the 6 TOU programs so on-grid discharge follows the TOU
  table (see docs/DESIGN_ONGRID_DISCHARGE_TOU.md).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .model import ACTION_CHARGE_GRID, ACTION_DISCHARGE

# Charging-source values that permit energy from the grid.
_GRID_SOURCES = frozenset({"grid", "both"})

# --- TOU table write surface (nodo-común model, design doc §4) ----------
# ``program_soc`` is the discharge FLOOR in a discharge window and the
# charge CEILING in a charge window — the writer must know the planned
# direction before setting it.
TOU_NUM_PROGRAMS = 6
TOU_BLOCK_SOC_PCT = 99.0            # floor that blocks discharge
TOU_DEFAULT_POWER_W = 15000.0       # plant's current program power
TOU_BLOCK_VOLTAGE_V = 49.0          # plant's current program voltage
TOU_DISCHARGE_VOLTAGE_V = 47.5      # aligned with configured low_voltage
TOU_BLOCK_CHARGING = "Disabled"     # never grid-charge outside windows
TOU_CHARGE_CHARGING = "Grid"        # grid source for charge windows
TOU_DISCHARGE_CHARGING = "Disabled"  # no accidental grid charge at peak


def program_windows(
    program_states: list[str | None],
    program_times: list[str | None],
) -> list[tuple[int, str]]:
    """Merge the 6 TOU programs into (start_minute, source) windows.

    ``program_times`` are "HH:MM[:SS]" strings; invalid/missing entries
    are dropped. Windows are sorted by start minute and de-duplicated
    (last program wins on ties, matching sequential overwrite).
    """
    windows: dict[int, str] = {}
    for state, hhmm in zip(program_states, program_times):
        if state is None or hhmm is None:
            continue
        try:
            hh, mm = (int(p) for p in hhmm.split(":")[:2])
        except (ValueError, AttributeError):
            continue
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            windows[hh * 60 + mm] = state.strip().lower()
    return sorted(windows.items())


def source_at(windows: list[tuple[int, str]], minute_of_day: int) -> str | None:
    """Charging source governing ``minute_of_day`` (0-1439).

    Windows wrap past midnight: minutes before the first program start
    belong to the last program of the day.
    """
    if not windows:
        return None
    source = windows[-1][1]  # wrap-around: last program covers the dawn
    for start, src in windows:
        if start <= minute_of_day:
            source = src
        else:
            break
    return source


def active_program_index(
    program_times: list[str | None], minute_of_day: int
) -> int | None:
    """0-based index of the program governing ``minute_of_day``.

    Programs wrap past midnight: minutes before the first program start
    belong to the last program of the day (same rule as ``source_at``).
    """
    starts: list[tuple[int, int]] = []
    for i, hhmm in enumerate(program_times):
        if hhmm is None:
            continue
        try:
            hh, mm = (int(p) for p in hhmm.split(":")[:2])
        except (ValueError, AttributeError):
            continue
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            starts.append((hh * 60 + mm, i))
    if not starts:
        return None
    eligible = [s for s in starts if s[0] <= minute_of_day]
    if eligible:
        return max(eligible)[1]
    return max(starts)[1]


def grid_charge_allowed_hours(
    windows: list[tuple[int, str]],
    first_hour: datetime,
    horizon: int,
) -> list[bool]:
    """Per-slot flag: is grid charging permitted by the TOU program?"""
    out: list[bool] = []
    for i in range(horizon):
        dt = first_hour + timedelta(hours=i)
        minute = dt.hour * 60 + dt.minute
        src = source_at(windows, minute)
        out.append(src in _GRID_SOURCES if src is not None else True)
    return out


# ---------------------------------------------------------------------------
# Write side: plan -> 6 TOU programs
# ---------------------------------------------------------------------------

# TOU-effective action classes (design doc §4 mapping table).
_CLS_DISCHARGE = "discharge"   # low SOC floor -> battery serves the node
_CLS_CHARGE = "charge"         # SOC ceiling -> grid charging window
_CLS_BLOCK = "block"           # SOC floor 99 % -> discharge blocked


def _slot_cls(action: str) -> str:
    if action == ACTION_DISCHARGE:
        return _CLS_DISCHARGE
    if action == ACTION_CHARGE_GRID:
        return _CLS_CHARGE
    return _CLS_BLOCK


def _run_params(run_cls: str, reserve_pct: float) -> dict:
    """Base field values for a TOU class (before per-run overrides)."""
    if run_cls == _CLS_DISCHARGE:
        return {
            "soc": float(reserve_pct),
            "power": TOU_DEFAULT_POWER_W,
            "charging": TOU_DISCHARGE_CHARGING,
            "voltage": TOU_DISCHARGE_VOLTAGE_V,
        }
    if run_cls == _CLS_CHARGE:
        return {
            "soc": 100.0,
            "power": TOU_DEFAULT_POWER_W,
            "charging": TOU_CHARGE_CHARGING,
            "voltage": TOU_BLOCK_VOLTAGE_V,
        }
    return {
        "soc": TOU_BLOCK_SOC_PCT,
        "power": TOU_DEFAULT_POWER_W,
        "charging": TOU_BLOCK_CHARGING,
        "voltage": TOU_BLOCK_VOLTAGE_V,
    }


def _merge_runs(runs: list[dict]) -> list[dict]:
    """Shrink the run list to TOU_NUM_PROGRAMS by deleting the shortest
    windows — their span is absorbed by the previous run's class."""
    runs = list(runs)
    while len(runs) > TOU_NUM_PROGRAMS:
        n = len(runs)
        # Cyclic durations: run i lasts until run i+1 starts; the last
        # wraps to the first.
        durations = [
            (runs[(i + 1) % n]["start"] - runs[i]["start"]) % 1440 or 1440
            for i in range(n)
        ]
        shortest = min(range(n), key=lambda i: durations[i])
        del runs[shortest]
    return runs


def _pad_runs(runs: list[dict]) -> list[dict]:
    """Grow the run list to TOU_NUM_PROGRAMS by splitting the longest
    window at its midpoint — a boundary inside a same-class run is a
    no-op."""
    runs = list(runs)
    while len(runs) < TOU_NUM_PROGRAMS:
        n = len(runs)
        durations = [
            (runs[(i + 1) % n]["start"] - runs[i]["start"]) % 1440 or 1440
            for i in range(n)
        ]
        longest = max(range(n), key=lambda i: durations[i])
        if durations[longest] < 2:
            break  # degenerate: nothing splittable
        mid = (runs[longest]["start"] + durations[longest] // 2) % 1440
        runs.insert(longest + 1, {**runs[longest], "start": mid})
    return runs


def plan_to_programs(plan, reserve_pct: float) -> list[dict]:
    """Map the energy plan onto the 6 TOU programs.

    Returns exactly ``TOU_NUM_PROGRAMS`` dicts sorted by start time::

        {"time": "HH:MM", "soc": %, "power": W,
         "charging": "Grid"/"Disabled", "voltage": V}

    Contiguous plan runs of the same TOU class share a window; over six
    runs the shortest are absorbed, under six the longest are split.
    The table is daily-cyclic, so slots past the first ~24 h are folded
    back onto the same minutes-of-day.
    """
    runs: list[dict] = []
    seen: set[int] = set()
    for slot in plan.slots:
        minute = slot.start.hour * 60 + slot.start.minute
        if minute in seen:
            continue  # the day table can only hold one boundary per minute
        seen.add(minute)
        run_cls = _slot_cls(slot.action)
        if runs and runs[-1]["cls"] == run_cls:
            last = runs[-1]
            if run_cls == _CLS_CHARGE:
                # The ceiling is the run's FINAL soc target.
                last["fields"]["soc"] = float(
                    min(100.0, max(0.0, slot.soc_end_pct))
                )
            elif run_cls == _CLS_DISCHARGE and slot.battery_power_w:
                last["fields"]["power"] = min(
                    TOU_DEFAULT_POWER_W,
                    max(last["fields"]["power"], abs(slot.battery_power_w)),
                )
            continue
        fields = _run_params(run_cls, reserve_pct)
        if run_cls == _CLS_CHARGE:
            fields["soc"] = float(min(100.0, max(0.0, slot.soc_end_pct)))
        elif run_cls == _CLS_DISCHARGE and slot.battery_power_w:
            fields["power"] = min(
                TOU_DEFAULT_POWER_W, abs(slot.battery_power_w)
            )
        runs.append({"start": minute, "cls": run_cls, "fields": fields})

    if not runs:
        # No plan: a fully blocked day.
        runs = [
            {"start": 0, "cls": _CLS_BLOCK, "fields": _run_params(_CLS_BLOCK, reserve_pct)}
        ]

    runs = _pad_runs(_merge_runs(runs))
    runs.sort(key=lambda r: r["start"])
    return [
        {
            "time": f"{r['start'] // 60:02d}:{r['start'] % 60:02d}",
            **r["fields"],
        }
        for r in runs
    ]
