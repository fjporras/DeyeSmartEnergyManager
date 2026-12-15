"""Unit tests for the ``off_grid`` guard persistence hysteresis."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from dsem import control
from dsem.const import (
    CONF_ENABLE_CONTROL,
    CONF_GRID_FAULT_ENTITY,
    CONF_RESERVE_SOC_PCT,
    CONF_SOC_MAX_PCT,
    DOMAIN,
)
from dsem.model import EnergySnapshot

P = control.OFFGRID_WRITE_PERSIST_EVALS
PREFIX = "deye_sun"
SWITCH = f"switch.{PREFIX}_off_grid"
VOLTAGE = f"sensor.{PREFIX}_grid_l1_voltage"
RESTART = f"number.{PREFIX}_battery_restart_soc"


class _State:
    def __init__(self, state, entity_id=""):
        self.state = state
        self.entity_id = entity_id
        self.attributes = {}


class _States:
    def __init__(self, mapping):
        self.map = dict(mapping)

    def get(self, entity_id):
        value = self.map.get(entity_id)
        return None if value is None else _State(value, entity_id)

    def async_all(self, domain=None):
        return [
            _State(v, k)
            for k, v in self.map.items()
            if domain is None or k.startswith(f"{domain}.")
        ]


class _Services:
    def __init__(self, states):
        self._states = states
        self.calls = []

    async def async_call(self, domain, service, params, blocking=False):
        self.calls.append((domain, service, params))
        if domain == "switch":
            self._states.map[params["entity_id"]] = (
                "on" if service == "turn_on" else "off"
            )
        elif domain == "number" and service == "set_value":
            self._states.map[params["entity_id"]] = str(params["value"])
        elif domain == "time" and service == "set_value":
            self._states.map[params["entity_id"]] = str(params["time"])
        elif domain == "select" and service == "select_option":
            self._states.map[params["entity_id"]] = params["option"]


class _Hass:
    def __init__(self, states):
        self.data = {}
        self.states = _States(states)
        self.services = _Services(self.states)


class _Entry:
    def __init__(self, enable=True):
        self.entry_id = "test"
        self.options = {CONF_ENABLE_CONTROL: enable}


class _Coordinator:
    def __init__(self, action, mode="auto"):
        self.mode = mode
        self.conf = {}
        self.plan = SimpleNamespace(
            current_slot=SimpleNamespace(action=action)
        )

    def _entity_prefix(self):
        return PREFIX

    def _conf(self, key):
        return self.conf.get(key)


def _snap(soc=50.0, ev_state=None):
    return EnergySnapshot(
        timestamp=datetime.now(timezone.utc),
        battery_soc_pct=soc,
        ev_state=ev_state,
    )


def _run(hass, entry, coord, snapshot):
    return asyncio.run(
        control._offgrid_guard(hass, entry, coord, snapshot)
    )


def _env(
    switch="off",
    action="discharge",
    voltage="230",
    soc=50.0,
    restart=None,
):
    states = {SWITCH: switch, VOLTAGE: voltage}
    if restart is not None:
        states[RESTART] = restart
    hass = _Hass(states)
    return hass, _Entry(), _Coordinator(action), _snap(soc)


def test_island_release_requires_stable_demand():
    # Nodo-común model: the plan never asks for the island — a manual
    # island above the restart SOC is released only after the demand
    # persists for OFFGRID_WRITE_PERSIST_EVALS evaluations.
    hass, entry, coord, snap = _env(switch="on", action="discharge")
    for n in range(1, P):
        status = _run(hass, entry, coord, snap)
        assert status == f"og_pending:off:{n}", status
        assert hass.services.calls == []
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"


def test_off_state_is_quiet():
    # With no island and no fault the guard is inert — the plan's
    # discharge slots no longer want the relay (TOU handles them).
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    entry, coord = _Entry(), _Coordinator("discharge")
    snap = _snap()
    for _ in range(3 * P):
        assert _run(hass, entry, coord, snap) == "og_ok:off"
    assert hass.services.calls == []


def test_low_soc_off_bypasses_hysteresis_and_rate_limit():
    hass, entry, coord, snap = _env(
        switch="on", action="import", soc=10.0
    )
    # A recent write would normally rate-limit — the SOC-floor OFF is
    # a protection write and must go through immediately.
    coord._offgrid_last_write = control.dt_util.now()
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"


def test_low_soc_reports_floor_status():
    # Below the physical floor the guard reports og_low_soc even with
    # nothing to write — the battery must not be drained further.
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", soc=10.0
    )
    assert _run(hass, entry, coord, snap) == "og_low_soc"
    assert hass.services.calls == []


def test_grid_down_blocks_fault_island_on():
    # A grid-quality fault wants the island, but with the grid
    # genuinely dead the island logic owns the switch — no write.
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", voltage="100"
    )
    fault = "binary_sensor.test_neutral_fault"
    coord.conf = {CONF_GRID_FAULT_ENTITY: fault}
    hass.states.map[fault] = "on"
    assert _run(hass, entry, coord, snap) == "og_grid_down"
    assert hass.services.calls == []


def test_persisted_demand_still_rate_limited():
    hass, entry, coord, snap = _env(switch="on", action="discharge")
    coord._offgrid_last_write = control.dt_util.now()
    for n in range(1, P):
        assert _run(hass, entry, coord, snap) == f"og_pending:off:{n}"
    assert _run(hass, entry, coord, snap) == "og_rate_limited"
    assert hass.services.calls == []


def test_leaving_executor_restores_owned_on():
    hass = _Hass({SWITCH: "on"})
    entry = _Entry()
    coord = _Coordinator("discharge", mode="shadow")
    hass.data[DOMAIN] = {
        f"{DOMAIN}_offgrid_owned_{entry.entry_id}": True
    }
    assert _run(hass, entry, coord, _snap()) is None
    assert hass.states.map[SWITCH] == "off"


def test_manual_safety_releases_island_below_floor():
    # Manual mode: no guard runs, but the battery floor still fires —
    # an island left on drains to the inverter shutdown SOC and cuts
    # the whole Load bus. The release must go through regardless.
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    entry = _Entry()
    coord = _Coordinator("discharge", mode="manual")
    assert (
        _run(hass, entry, coord, _snap(soc=19.0)) == "og_safety_release"
    )
    assert hass.states.map[SWITCH] == "off"


def test_manual_safety_fires_in_other_inactive_modes():
    # The floor is a protection, not plan logic: it must also hold
    # when control is disabled or the mode is shadow — any path where
    # no guard would release the island otherwise.
    for mode in ("manual", "shadow"):
        hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
        entry = _Entry()
        coord = _Coordinator("discharge", mode=mode)
        assert (
            _run(hass, entry, coord, _snap(soc=15.0))
            == "og_safety_release"
        )
        assert hass.states.map[SWITCH] == "off"
    entry = _Entry(enable=False)
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="manual")
    assert _run(hass, entry, coord, _snap(soc=15.0)) == "og_safety_release"
    assert hass.states.map[SWITCH] == "off"


def test_manual_safety_ignores_island_above_floor():
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    entry = _Entry()
    coord = _Coordinator("discharge", mode="manual")
    assert _run(hass, entry, coord, _snap(soc=50.0)) is None
    assert hass.states.map[SWITCH] == "on"
    assert hass.services.calls == []


def test_manual_safety_needs_soc_data():
    # Missing SOC telemetry must not trigger writes.
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    entry = _Entry()
    coord = _Coordinator("discharge", mode="manual")
    assert _run(hass, entry, coord, _snap(soc=None)) is None
    assert hass.states.map[SWITCH] == "on"
    assert hass.services.calls == []


def test_state_match_resets_pending():
    hass, entry, coord, snap = _env(switch="on", action="discharge")
    for _ in range(3):
        _run(hass, entry, coord, snap)
    hass.states.map[SWITCH] = "off"  # external write mid-persistence
    assert _run(hass, entry, coord, snap) == "og_ok:off"
    assert coord._offgrid_pending_count == 0


def test_soc_latch_holds_off_until_soc_recovers():
    # No restart-SOC entity: the latch falls back to the 50 %
    # default release. A residual island below the reserve floor
    # arms it; only the SOC recovery releases it — and under the
    # nodo-común model the island never comes back on its own.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=40.0
    )
    entry.options[CONF_RESERVE_SOC_PCT] = 40.0
    snap = _snap(soc=40.0, ev_state="charging")
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"
    # The latch holds OFF while the SOC stays below the release
    # threshold — even if the session ends.
    snap = _snap(soc=45.0, ev_state="sleep")
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.states.map[SWITCH] == "off"
    # SOC recovered past the default release: the latch clears and
    # the switch simply stays off (the plan never asks for island).
    coord._offgrid_last_write = None
    snap = _snap(soc=60.0, ev_state="sleep")
    assert _run(hass, entry, coord, snap) == "og_ok:off"
    assert hass.states.map[SWITCH] == "off"


def test_soc_latch_blocks_island_below_restart_soc():
    # Overnight-cycling scenario: a residual island at SOC below
    # restart SOC is pinned OFF until the battery recovers instead
    # of bouncing back minutes later.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=41.0, restart="50"
    )
    snap = _snap(soc=41.0)
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"
    # Below restart SOC: latched, no limit cycle.
    snap = _snap(soc=43.0)
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.states.map[SWITCH] == "off"
    # SOC reaches restart SOC: latch clears; switch stays off.
    coord._offgrid_last_write = None
    snap = _snap(soc=50.0)
    assert _run(hass, entry, coord, snap) == "og_ok:off"
    assert hass.states.map[SWITCH] == "off"


def test_soc_latch_arms_and_releases_at_restart_soc():
    # Islanded + EV charging at 40 %, above the 35 % reserve floor:
    # the island gets released by the latch path even though the
    # hard floor was never reached.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=40.0, restart="50"
    )
    entry.options[CONF_RESERVE_SOC_PCT] = 35.0
    snap = _snap(soc=40.0, ev_state="charging")
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"
    # While SOC stays below restart SOC: latched.
    snap = _snap(soc=44.0, ev_state="charging")
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.states.map[SWITCH] == "off"
    # SOC recovers to the inverter's restart SOC: the latch clears
    # even though the session is still running.
    coord._offgrid_last_write = None
    snap = _snap(soc=50.0, ev_state="charging")
    assert _run(hass, entry, coord, snap) == "og_ok:off"
    assert hass.states.map[SWITCH] == "off"


def test_soc_latch_does_not_arm_above_restart_soc():
    # Plan flips out of discharge during a charge while the SOC is
    # already at/above restart SOC: released wins, normal hysteresis.
    hass, entry, coord, snap = _env(
        switch="on", action="charge_grid", soc=52.0, restart="50"
    )
    entry.options[CONF_RESERVE_SOC_PCT] = 35.0
    snap = _snap(soc=52.0, ev_state="charging")
    for n in range(1, P):
        assert _run(hass, entry, coord, snap) == f"og_pending:off:{n}"
    assert _run(hass, entry, coord, snap) == "og_written:off"


def test_soc_latch_blocks_island_when_already_below_floor():
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", soc=30.0, restart="50"
    )
    entry.options[CONF_RESERVE_SOC_PCT] = 40.0
    snap = _snap(soc=30.0, ev_state="charging")
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.services.calls == []


def test_grid_fault_forces_island_bypassing_hysteresis():
    # Neutral incident while on grid and the plan importing: the
    # fault override writes ON immediately, no 8-eval persistence.
    hass, entry, coord, snap = _env(
        switch="off", action="charge_grid", soc=60.0
    )
    fault = "binary_sensor.test_neutral_fault"
    coord.conf = {CONF_GRID_FAULT_ENTITY: fault}
    hass.states.map[fault] = "on"
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"
    # While the fault persists and the switch is on: held status.
    assert _run(hass, entry, coord, snap) == "og_grid_fault_hold"
    # Fault clears: the island is still held while the clear timer
    # runs — the sensor goes dark the moment we island, so a clear
    # reading alone does not prove the grid recovered.
    hass.states.map[fault] = "off"
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_grid_fault_clearing"
    assert hass.states.map[SWITCH] == "on"
    # Hold elapsed without re-detection: normal plan hysteresis
    # resumes the exit path.
    coord._grid_fault_clear_since = (
        control.dt_util.now()
        - control.timedelta(seconds=control.GRID_FAULT_CLEAR_HOLD_S + 1)
    )
    coord._offgrid_last_write = None
    for _ in range(P - 1):
        assert _run(hass, entry, coord, snap).startswith("og_pending:off")
    assert _run(hass, entry, coord, snap) == "og_written:off"


def test_grid_fault_redetection_extends_hold():
    # Fault clears then re-detects before the clear hold expires —
    # the persistent-fault probe cycle seen live: the hold restarts
    # and the island never drops in between.
    hass, entry, coord, snap = _env(
        switch="on", action="charge_grid", soc=60.0
    )
    fault = "binary_sensor.test_neutral_fault"
    coord.conf = {CONF_GRID_FAULT_ENTITY: fault}
    hass.states.map[fault] = "on"
    assert _run(hass, entry, coord, snap) == "og_grid_fault_hold"
    hass.states.map[fault] = "off"
    assert _run(hass, entry, coord, snap) == "og_grid_fault_clearing"
    # Re-detected mid-hold: the clear timer resets, island held.
    hass.states.map[fault] = "on"
    assert _run(hass, entry, coord, snap) == "og_grid_fault_hold"
    assert coord._grid_fault_clear_since is None
    hass.states.map[fault] = "off"
    assert _run(hass, entry, coord, snap) == "og_grid_fault_clearing"
    assert hass.states.map[SWITCH] == "on"
    assert hass.services.calls == []


def test_grid_fault_overrides_soc_latch():
    # SOC latch armed below restart SOC, then a neutral fault: the
    # island override wins — load safety beats battery economics.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=41.0, restart="50"
    )
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="charge_grid")
    )
    assert _run(hass, entry, coord, snap) == "og_written:off"
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="discharge")
    )
    assert _run(hass, entry, coord, snap) == "og_soc_hold"
    # Fault appears: forced back to island despite the latch.
    fault = "binary_sensor.test_neutral_fault"
    coord.conf = {CONF_GRID_FAULT_ENTITY: fault}
    hass.states.map[fault] = "on"
    coord._offgrid_last_write = None
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"


def test_grid_fault_blocked_by_hard_soc_floor():
    # Even under a neutral fault, never force island at the hard
    # SOC minimum — battery protection outranks the override.
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", soc=10.0
    )
    fault = "binary_sensor.test_neutral_fault"
    coord.conf = {CONF_GRID_FAULT_ENTITY: fault}
    hass.states.map[fault] = "on"
    assert _run(hass, entry, coord, snap) == "og_low_soc"
    assert hass.states.map[SWITCH] == "off"


# ---------------------------------------------------------------------------
# pv_curtail guard (Fronius AC power limit via SunSpec WMaxLimPct)
# ---------------------------------------------------------------------------

PV_NUMBER = "number.froniussymo_8_2_3_m_1_ac_power_limit"


def _pv_env(
    limit="100",
    grid_w=0.0,
    mode="auto",
    configured=True,
):
    states = {PV_NUMBER: limit}
    hass = _Hass(states)
    entry = _Entry()
    if configured:
        entry.options["pv_limit_number_entity"] = PV_NUMBER
    coord = _Coordinator("import", mode=mode)
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc), grid_power_w=grid_w
    )
    return hass, entry, coord, snap


def _pv_run(hass, entry, coord, snap):
    return asyncio.run(
        control._pv_curtail_guard(hass, entry, coord, snap)
    )


def test_pv_curtail_lowers_cap_when_exporting():
    # External CT sees ~2 kW export: error ≈ −2020 W → step −29 %,
    # clipped to −25 → cap 100 → 75.
    hass, entry, coord, snap = _pv_env(grid_w=-2000.0)
    assert _pv_run(hass, entry, coord, snap) == "pc_written:75"
    assert hass.states.map[PV_NUMBER] == "75"
    marker = f"{DOMAIN}_pvcurtail_owned_{entry.entry_id}"
    assert hass.data[DOMAIN][marker] is True


def test_pv_curtail_raises_cap_when_importing():
    # Capped at 30 with ~1 kW import: the Fronius is starved while
    # PV could serve more — raise by ~14 %.
    hass, entry, coord, snap = _pv_env(limit="30", grid_w=1000.0)
    assert _pv_run(hass, entry, coord, snap) == "pc_written:44"
    assert hass.states.map[PV_NUMBER] == "44"


def test_pv_curtail_deadband_holds():
    # |grid − 20 W| inside the 150 W deadband → no write.
    hass, entry, coord, snap = _pv_env(limit="60", grid_w=120.0)
    assert _pv_run(hass, entry, coord, snap) == "pc_ok:60"
    assert hass.services.calls == []


def test_pv_curtail_clamps_to_zero_on_big_export():
    # Export beyond what one 25 % step covers: consecutive cycles
    # ratchet down to the floor — full curtail when nothing can
    # absorb the surplus.
    hass, entry, coord, snap = _pv_env(limit="40", grid_w=-6000.0)
    assert _pv_run(hass, entry, coord, snap) == "pc_written:15"
    coord._pv_last_write = None
    assert _pv_run(hass, entry, coord, snap) == "pc_written:0"
    assert hass.states.map[PV_NUMBER] == "0"


def test_pv_curtail_rate_limited_between_writes():
    hass, entry, coord, snap = _pv_env(grid_w=-2000.0)
    assert _pv_run(hass, entry, coord, snap) == "pc_written:75"
    hass.states.map[PV_NUMBER] = "50"  # external change mid-cycle
    assert _pv_run(hass, entry, coord, snap) == "pc_rate_limited"


def test_pv_curtail_restores_100_when_control_inactive():
    # Leaving executor modes (or auto_export/economic, which sell the
    # surplus) restores a DSEM-owned cap so PV is never left throttled
    # without supervision.
    for mode in ("shadow", "auto_export", "economic"):
        hass, entry, coord, snap = _pv_env(limit="35", mode=mode)
        hass.data[DOMAIN] = {
            f"{DOMAIN}_pvcurtail_owned_{entry.entry_id}": True
        }
        assert _pv_run(hass, entry, coord, snap) is None
        assert hass.states.map[PV_NUMBER] == "100"


def test_pv_curtail_no_entity_without_fronius_number():
    # Modbus TCP not yet enabled: no number on the fronius platform
    # and no configured entity → clean status, no writes.
    hass = _Hass({})
    entry = _Entry()
    coord = _Coordinator("import")
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc), grid_power_w=-2000.0
    )
    assert _pv_run(hass, entry, coord, snap) == "pc_no_entity"


def test_pv_curtail_no_signal_when_ct_missing():
    hass, entry, coord, snap = _pv_env()
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc), grid_power_w=None
    )
    assert _pv_run(hass, entry, coord, snap) == "pc_no_signal"
    assert hass.services.calls == []


PV_ENABLE = (
    "switch.cuarto_instalaciones_froniussymo_8_2_3_m_1_"
    "limitacion_de_potencia_de_ca"
)


def test_pv_curtail_rearms_enable_switch_after_nightly_reset():
    # Live 2026-12-03: the Symo resets WMaxLim_Ena on night shutdown —
    # the guard sat at a 0 % cap while 2.7 kW exported because the
    # enable bit was inert. Re-arm it every cycle, even when the
    # number itself needs no write.
    hass, entry, coord, snap = _pv_env(limit="0", grid_w=-2700.0)
    hass.states.map[PV_ENABLE] = "off"
    assert _pv_run(hass, entry, coord, snap) == "pc_ok:0"
    assert hass.states.map[PV_ENABLE] == "on"
    marker = f"{DOMAIN}_pvcurtail_owned_{entry.entry_id}"
    assert hass.data[DOMAIN][marker] is True


def test_pv_curtail_restore_also_disables_enable_switch():
    hass, entry, coord, snap = _pv_env(limit="35", mode="shadow")
    hass.states.map[PV_ENABLE] = "on"
    hass.data[DOMAIN] = {
        f"{DOMAIN}_pvcurtail_owned_{entry.entry_id}": True
    }
    assert _pv_run(hass, entry, coord, snap) is None
    assert hass.states.map[PV_NUMBER] == "100"
    assert hass.states.map[PV_ENABLE] == "off"


# ---------------------------------------------------------------------------
# charge_current guard (plan charge power -> inverter amps)
# ---------------------------------------------------------------------------

CC_NUMBER = f"number.{PREFIX}_battery_grid_charging_current"
CC_VOLTAGE = f"sensor.{PREFIX}_battery_voltage"
CC_GRID_MAX = f"number.{PREFIX}_grid_max_import_power"


def _cc_env(
    current="28",
    batt_w=-50.0,
    action="charge_grid",
    mode="auto",
    voltage="53.6",
    configured=False,
    grid_max=None,
    grid_w=None,
    snap_batt_w=None,
):
    states = {CC_NUMBER: current, CC_VOLTAGE: voltage}
    if grid_max is not None:
        states[CC_GRID_MAX] = grid_max
    hass = _Hass(states)
    entry = _Entry()
    if configured:
        entry.options["grid_charge_current_entity"] = CC_NUMBER
    coord = _Coordinator(action, mode=mode)
    coord.plan.current_slot.battery_power_w = batt_w
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc),
        battery_soc_pct=50.0,
        grid_power_w=grid_w,
        battery_power_w=snap_batt_w,
    )
    return hass, entry, coord, snap


def _cc_run(hass, entry, coord, snap):
    return asyncio.run(
        control._charge_current_guard(hass, entry, coord, snap)
    )


def test_charge_current_writes_amps_for_reserve_topup():
    # The 2026-12-01 scenario: a -50 W reserve slot opened the switch
    # and the inverter charged at the fixed 28 A (~1.4 kW). The guard
    # converts -50 W / 53.6 V -> ~1 A before the switch opens.
    hass, entry, coord, snap = _cc_env()
    assert _cc_run(hass, entry, coord, snap) == "cc_written:1"
    assert hass.states.map[CC_NUMBER] == "1"
    marker = f"{DOMAIN}_gcc_owned_{entry.entry_id}"
    assert hass.data[DOMAIN][marker] is True


def test_charge_current_scales_with_slot_power():
    # A genuine arbitrage slot (-3 kW) lands well above the floor.
    hass, entry, coord, snap = _cc_env(batt_w=-3000.0)
    assert _cc_run(hass, entry, coord, snap) == "cc_written:56"
    assert hass.states.map[CC_NUMBER] == "56"


def test_charge_current_deadband_holds():
    hass, entry, coord, snap = _cc_env(current="27", batt_w=-1400.0)
    # 1400 / 53.6 = 26.1 -> want 26, |26 - 27| = 1 < deadband
    assert _cc_run(hass, entry, coord, snap) == "cc_ok:27"
    assert hass.services.calls == []


def test_charge_current_rate_limited_between_writes():
    hass, entry, coord, snap = _cc_env(batt_w=-3000.0)
    assert _cc_run(hass, entry, coord, snap) == "cc_written:56"
    hass.states.map[CC_NUMBER] = "28"  # external change mid-cycle
    assert _cc_run(hass, entry, coord, snap) == "cc_rate_limited"


def test_charge_current_restores_default_leaving_slot():
    # Slot flips to discharge with a DSEM-owned 1 A write active:
    # the guard hands the number back at the 28 A default.
    hass, entry, coord, snap = _cc_env(current="1", action="discharge")
    hass.data[DOMAIN] = {
        f"{DOMAIN}_gcc_owned_{entry.entry_id}": True
    }
    assert _cc_run(hass, entry, coord, snap) is None
    assert float(hass.states.map[CC_NUMBER]) == 28.0


def test_charge_current_restores_default_leaving_mode():
    hass, entry, coord, snap = _cc_env(current="5", mode="shadow")
    hass.data[DOMAIN] = {
        f"{DOMAIN}_gcc_owned_{entry.entry_id}": True
    }
    assert _cc_run(hass, entry, coord, snap) is None
    assert float(hass.states.map[CC_NUMBER]) == 28.0


def test_charge_current_no_write_without_marker_outside_slot():
    # Not charge_grid and DSEM never wrote: hands off entirely.
    hass, entry, coord, snap = _cc_env(action="discharge")
    assert _cc_run(hass, entry, coord, snap) is None
    assert hass.services.calls == []


def test_charge_current_no_target_when_slot_not_charging():
    hass, entry, coord, snap = _cc_env(batt_w=200.0)
    assert _cc_run(hass, entry, coord, snap) == "cc_no_charge_target"
    assert hass.services.calls == []


def test_charge_current_no_entity_without_prefix():
    hass = _Hass({})
    entry = _Entry()
    coord = _Coordinator("charge_grid")
    coord.plan.current_slot.battery_power_w = -1000.0
    coord._entity_prefix = lambda: None
    assert _cc_run(hass, entry, coord, _snap()) == "cc_no_entity"


def test_charge_current_unsafe_data_blocks_write():
    hass, entry, coord, snap = _cc_env(batt_w=-3000.0)
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc),
        missing_entities=("sensor.x",),
    )
    assert _cc_run(hass, entry, coord, snap) == "cc_unsafe_data"
    assert hass.services.calls == []


def test_charge_current_clamps_to_entity_max():
    # Plans can ask more than the BMS ceiling: the entity's own max
    # attribute wins (mock states expose no attributes -> 350 A).
    hass, entry, coord, snap = _cc_env(batt_w=-50000.0)
    assert _cc_run(hass, entry, coord, snap) == "cc_written:350"


def test_charge_current_capped_by_import_headroom():
    # Plan wants -3 kW (56 A) but non-battery load is already
    # 8.5 - 1.5 = 7 kW under a 9 kW import limit with 500 W margin:
    # headroom = (9000 - 7000 - 500) / 53.6 = 28 A. Absorbs the
    # standalone YAML limiter so only one writer owns the number.
    hass, entry, coord, snap = _cc_env(
        current="40",
        batt_w=-3000.0,
        grid_max="9000",
        grid_w=8500.0,
        snap_batt_w=-1500.0,
    )
    assert _cc_run(hass, entry, coord, snap) == "cc_written:28"
    assert hass.states.map[CC_NUMBER] == "28"


def test_charge_current_pauses_when_no_headroom():
    # Non-battery load alone exceeds limit + margin: headroom 0
    # -> write 0 A (pause) instead of a trickle the house can't
    # afford under the import cap.
    hass, entry, coord, snap = _cc_env(
        batt_w=-3000.0,
        grid_max="9000",
        grid_w=9600.0,
        snap_batt_w=-100.0,
    )
    assert _cc_run(hass, entry, coord, snap) == "cc_written:0"
    assert float(hass.states.map[CC_NUMBER]) == 0.0


def test_charge_current_fails_open_without_limiter_entities():
    # No grid_max_import entity readable: the guard keeps the plan
    # value — the inverter's internal import limit still applies.
    hass, entry, coord, snap = _cc_env(batt_w=-3000.0)
    assert _cc_run(hass, entry, coord, snap) == "cc_written:56"


# ---------------------------------------------------------------------------
# gen_cutoff guard (Deye-side autonomous GEN relay cutoff, Plan B)
# ---------------------------------------------------------------------------

GC_SWITCH = f"switch.{PREFIX}_microinverter_export_cut_off"
GC_SOC_OFF = f"number.{PREFIX}_smartload_off"
GC_SOC_ON = f"number.{PREFIX}_smartload_on"


def _gc_env(
    cutoff="off",
    soc_off="95",
    soc_on="85",
    mode="auto",
    batt_soc=99.0,
):
    states = {}
    if cutoff is not None:
        states[GC_SWITCH] = cutoff
    if soc_off is not None:
        states[GC_SOC_OFF] = soc_off
    if soc_on is not None:
        states[GC_SOC_ON] = soc_on
    hass = _Hass(states)
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc), battery_soc_pct=batt_soc
    )
    return hass, _Entry(), _Coordinator("import", mode=mode), snap


def _gc_run(hass, entry, coord, snap):
    return asyncio.run(
        control._gen_cutoff_guard(hass, entry, coord, snap)
    )


def test_gen_cutoff_always_disarms_switch():
    # Live 2026-12-04: the armed cut-off opened the GEN relay twice
    # (SOC 57 transient, then SOC 95 right after arming) and never
    # reclosed — it is a manual emergency kill only. Any SOC, any
    # executor mode: the guard keeps the switch off.
    for batt_soc in (57.0, 89.0, 95.0, 99.0):
        hass, entry, coord, snap = _gc_env(
            cutoff="on", batt_soc=batt_soc
        )
        assert _gc_run(hass, entry, coord, snap) == (
            f"gc_written:{GC_SWITCH}"
        )
        assert hass.states.map[GC_SWITCH] == "off"


def test_gen_cutoff_enforces_soc_thresholds():
    # The smartload OFF/ON params (Micro Inv Input SOC window) are
    # still maintained — they govern reconnect if the switch is ever
    # used manually.
    hass, entry, coord, snap = _gc_env(soc_off="100", soc_on="90")
    assert _gc_run(hass, entry, coord, snap) == f"gc_written:{GC_SOC_OFF}"
    assert float(hass.states.map[GC_SOC_OFF]) == 95.0
    coord._control_last_write = None
    assert _gc_run(hass, entry, coord, snap) == f"gc_written:{GC_SOC_ON}"
    assert float(hass.states.map[GC_SOC_ON]) == 85.0
    coord._control_last_write = None
    assert _gc_run(hass, entry, coord, snap) == "gc_ok"


def test_gen_cutoff_respects_soc_max_option():
    hass, entry, coord, snap = _gc_env(soc_off="100", soc_on="100")
    entry.options[CONF_SOC_MAX_PCT] = 90.0
    assert _gc_run(hass, entry, coord, snap) == f"gc_written:{GC_SOC_OFF}"
    assert float(hass.states.map[GC_SOC_OFF]) == 90.0
    coord._control_last_write = None
    assert _gc_run(hass, entry, coord, snap) == f"gc_written:{GC_SOC_ON}"
    assert float(hass.states.map[GC_SOC_ON]) == 80.0


def test_gen_cutoff_auto_export_also_disarms():
    # The switch stays off in every mode; the SOC numbers are simply
    # not part of the auto_export target set (inert while off).
    for mode in ("auto_export", "economic"):
        hass, entry, coord, snap = _gc_env(cutoff="on", mode=mode)
        assert _gc_run(hass, entry, coord, snap) == f"gc_written:{GC_SWITCH}"
        assert hass.states.map[GC_SWITCH] == "off"
        assert hass.states.map[GC_SOC_OFF] == "95"
        assert hass.states.map[GC_SOC_ON] == "85"
        coord._control_last_write = None
        assert _gc_run(hass, entry, coord, snap) == "gc_ok"


def test_gen_cutoff_inactive_in_non_executor_mode():
    hass, entry, coord, snap = _gc_env(mode="shadow")
    assert _gc_run(hass, entry, coord, snap) is None
    assert hass.services.calls == []


def test_gen_cutoff_unavailable_entities():
    hass, entry, coord, snap = _gc_env(
        cutoff=None, soc_off=None, soc_on=None
    )
    assert _gc_run(hass, entry, coord, snap) == "gc_unavailable"
    assert hass.services.calls == []


def test_gen_cutoff_disabled_control_never_writes():
    hass, entry, coord, snap = _gc_env()
    entry.options[CONF_ENABLE_CONTROL] = False
    assert _gc_run(hass, entry, coord, snap) is None
    assert hass.services.calls == []


# ---------------------------------------------------------------------------
# tou_discharge guard — the plan written onto the 6 TOU programs
# ---------------------------------------------------------------------------

TP = control.TOU_WRITE_PERSIST_EVALS
TOU_BASE_TIMES = ["01:00", "05:00", "09:00", "13:00", "17:00", "21:00"]


def _tou_states(soc="99", power="15000", voltage="49", charging="Disabled"):
    states = {}
    for i, t in enumerate(TOU_BASE_TIMES, start=1):
        states[f"time.{PREFIX}_program_{i}_time"] = t
        states[f"number.{PREFIX}_program_{i}_soc"] = soc
        states[f"number.{PREFIX}_program_{i}_power"] = power
        states[f"number.{PREFIX}_program_{i}_voltage"] = voltage
        states[f"select.{PREFIX}_program_{i}_charging"] = charging
    return states


def _tou_plan(actions, batt_w=2000.0, soc_end=50.0):
    first = datetime(2026, 10, 18, 0, 0)
    return SimpleNamespace(slots=[
        SimpleNamespace(
            start=first + timedelta(hours=i), action=a,
            battery_power_w=batt_w, soc_end_pct=soc_end,
        )
        for i, a in enumerate(actions)
    ])


def _tou_env(actions, mode="auto", states=None):
    hass = _Hass(_tou_states() if states is None else states)
    coord = _Coordinator(actions[0] if actions else "import", mode=mode)
    coord.plan = _tou_plan(actions)
    return hass, _Entry(), coord, _snap()


def _tou_run(hass, entry, coord, snapshot):
    return asyncio.run(
        control._tou_discharge_guard(hass, entry, coord, snapshot)
    )


def _tou_converge(hass, entry, coord, snap, limit=40):
    status = None
    for _ in range(limit):
        status = _tou_run(hass, entry, coord, snap)
        if status in ("tou_ok", "tou_ok_unavail"):
            break
    return status


def test_tou_guard_inactive_outside_executor_modes():
    hass, entry, coord, snap = _tou_env(["discharge"] * 24, mode="manual")
    assert _tou_run(hass, entry, coord, snap) is None
    assert hass.services.calls == []


def test_tou_guard_disabled_control_never_writes():
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    entry.options[CONF_ENABLE_CONTROL] = False
    assert _tou_run(hass, entry, coord, snap) is None
    assert hass.services.calls == []


def test_tou_guard_no_tou_entities():
    hass = _Hass({SWITCH: "off"})
    coord = _Coordinator("discharge")
    coord.plan = _tou_plan(["discharge"] * 24)
    assert _tou_run(hass, _Entry(), coord, _snap()) == "tou_no_entities"


def test_tou_guard_requires_persistent_deviation():
    # Anti-flap: the desired table must be stable for TP evaluations
    # before the first field is written.
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    for n in range(1, TP):
        assert _tou_run(hass, entry, coord, snap) == f"tou_pending:{n}"
        assert hass.services.calls == []
    status = _tou_run(hass, entry, coord, snap)
    assert status.startswith("tou_written:")
    assert len(hass.services.calls) <= control.TOU_MAX_WRITES_PER_EVAL


def test_tou_guard_writes_discharge_floor():
    # A discharge-only day: every program drops to the reserve floor,
    # grid charging disabled, voltage aligned with the low_SOC floor.
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    for i in range(1, 7):
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{i}_soc"]
        ) == 35.0
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{i}_voltage"]
        ) == 47.5
        assert hass.states.map[
            f"select.{PREFIX}_program_{i}_charging"
        ] == "Disabled"


def test_tou_guard_charge_window_enables_grid():
    # charge_grid slots become Grid-enabled programs with a ceiling.
    actions = ["charge_grid"] * 4 + ["import"] * 20
    hass, entry, coord, snap = _tou_env(actions)
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    charge = [
        i for i in range(1, 7)
        if hass.states.map[f"select.{PREFIX}_program_{i}_charging"]
        == "Grid"
    ]
    assert charge
    assert all(
        float(hass.states.map[f"number.{PREFIX}_program_{i}_soc"]) == 50.0
        for i in charge
    )


def test_tou_guard_backup_elevates_floor():
    # backup mode raises every discharge window's floor to the
    # backup reserve (default 80 %).
    hass, entry, coord, snap = _tou_env(["discharge"] * 24, mode="backup")
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    for i in range(1, 7):
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{i}_soc"]
        ) == 80.0


def test_tou_guard_restores_previous_table():
    # Leaving executor modes restores the user's snapshot table.
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    coord.mode = "manual"
    status = _tou_run(hass, entry, coord, snap)
    assert status.startswith("tou_restored:")
    for i in range(1, 7):
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{i}_soc"]
        ) == 99.0
        assert hass.states.map[
            f"select.{PREFIX}_program_{i}_charging"
        ] == "Disabled"


def test_tou_guard_unsafe_data_blocks_writes():
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    snap = EnergySnapshot(
        timestamp=datetime.now(timezone.utc),
        battery_soc_pct=50.0,
        missing_entities=("sensor.x",),
    )
    assert _tou_run(hass, entry, coord, snap) == "tou_unsafe_data"
    assert hass.services.calls == []


def test_tou_guard_ev_session_patches_active_window():
    # While an EV session runs, the TOU window governing NOW becomes a
    # discharge window floored at the reserve and capped at the EV cap
    # — the "arrive ~16:00, feed the car PV+battery" pattern.
    hass, entry, coord, snap = _tou_env(["import"] * 24)
    snap = _snap(soc=50.0, ev_state="charging")
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    patched = [
        i for i in range(1, 7)
        if float(
            hass.states.map[f"number.{PREFIX}_program_{i}_soc"]
        ) == 35.0
    ]
    assert len(patched) == 1
    i = patched[0]
    assert float(
        hass.states.map[f"number.{PREFIX}_program_{i}_power"]
    ) == 5000.0
    assert float(
        hass.states.map[f"number.{PREFIX}_program_{i}_voltage"]
    ) == 47.5
    for j in range(1, 7):
        if j == i:
            continue
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{j}_soc"]
        ) == 99.0


def test_tou_guard_ev_session_widens_discharge_cap():
    # On an already-discharging window the cap widens to the EV cap
    # (plan cap 2000 -> 5000) without touching the floor.
    hass, entry, coord, snap = _tou_env(["discharge"] * 24)
    snap = _snap(soc=50.0, ev_state="charging")
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    caps = [
        float(hass.states.map[f"number.{PREFIX}_program_{i}_power"])
        for i in range(1, 7)
    ]
    assert caps.count(5000.0) == 1   # only the governing window
    assert caps.count(2000.0) == 5


def test_tou_guard_ev_session_idle_no_override():
    # No active session -> pure plan table, nothing patched.
    hass, entry, coord, snap = _tou_env(["import"] * 24)
    snap = _snap(soc=50.0, ev_state="sleep")
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    for i in range(1, 7):
        assert float(
            hass.states.map[f"number.{PREFIX}_program_{i}_soc"]
        ) == 99.0


def test_tou_guard_ev_session_respects_backup_floor():
    # In backup mode the EV override never digs below the elevated
    # reserve — the outage floor wins over the session.
    hass, entry, coord, snap = _tou_env(
        ["import"] * 24, mode="backup"
    )
    snap = _snap(soc=50.0, ev_state="charging")
    assert _tou_converge(hass, entry, coord, snap) == "tou_ok"
    socs = [
        float(hass.states.map[f"number.{PREFIX}_program_{i}_soc"])
        for i in range(1, 7)
    ]
    assert socs.count(80.0) == 1     # patched window floors at backup
    assert socs.count(99.0) == 5


# ---------------------------------------------------------------------------
# Residual EV-session detector (model.ev_residual_step)
# ---------------------------------------------------------------------------


def test_ev_residual_latches_after_persistence():
    # Sustained residual above the threshold needs EV_DETECT_EVALS
    # consecutive samples to mark the session.
    from dsem.model import EV_DETECT_EVALS, ev_residual_step
    on = off = 0
    session = False
    for _ in range(EV_DETECT_EVALS - 1):
        on, off, session = ev_residual_step(on, off, session, 5000.0, 1500.0)
        assert session is False
    on, off, session = ev_residual_step(on, off, session, 5000.0, 1500.0)
    assert session is True and on == EV_DETECT_EVALS


def test_ev_residual_releases_below_half_threshold():
    # Once latched, the session holds until the residual stays under
    # detect_w/2 for EV_DETECT_EVALS evaluations.
    from dsem.model import EV_DETECT_EVALS, ev_residual_step
    on, off, session = 0, 0, False
    for _ in range(EV_DETECT_EVALS):
        on, off, session = ev_residual_step(on, off, session, 5000.0, 1500.0)
    assert session is True
    for _ in range(EV_DETECT_EVALS - 1):
        on, off, session = ev_residual_step(on, off, session, 200.0, 1500.0)
        assert session is True
    on, off, session = ev_residual_step(on, off, session, 200.0, 1500.0)
    assert session is False


def test_ev_residual_deadband_resets_counters():
    # A dip into the dead band (half-threshold..threshold) resets the
    # ON counter — flicker cannot accumulate into a session.
    from dsem.model import EV_DETECT_EVALS, ev_residual_step
    on = off = 0
    session = False
    for _ in range(EV_DETECT_EVALS - 1):
        on, off, session = ev_residual_step(on, off, session, 5000.0, 1500.0)
    on, off, session = ev_residual_step(on, off, session, 1000.0, 1500.0)
    assert on == 0 and session is False


def test_ev_residual_unavailable_holds_state():
    # Missing meter data neither latches nor releases — the last known
    # session state survives telemetry gaps.
    from dsem.model import EV_DETECT_EVALS, ev_residual_step
    on, off, session = 0, 0, False
    for _ in range(EV_DETECT_EVALS):
        on, off, session = ev_residual_step(on, off, session, 5000.0, 1500.0)
    on, off, session = ev_residual_step(on, off, session, None, 1500.0)
    assert session is True
