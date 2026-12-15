"""Unit tests for the ``off_grid`` guard persistence hysteresis."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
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


def test_write_requires_stable_demand():
    hass, entry, coord, snap = _env(switch="off", action="discharge")
    for n in range(1, P):
        status = _run(hass, entry, coord, snap)
        assert status == f"og_pending:on:{n}", status
        assert hass.services.calls == []
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"
    marker = f"{DOMAIN}_offgrid_owned_{entry.entry_id}"
    assert hass.data[DOMAIN][marker] is True


def test_plan_flap_never_writes():
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    entry, coord = _Entry(), _Coordinator("discharge")
    snap = _snap()
    for _ in range(3 * P):
        coord.plan = SimpleNamespace(
            current_slot=SimpleNamespace(action="import")
        )
        assert _run(hass, entry, coord, snap) == "og_pending:off:1"
        coord.plan = SimpleNamespace(
            current_slot=SimpleNamespace(action="discharge")
        )
        assert _run(hass, entry, coord, snap) == "og_ok:on"
    assert hass.services.calls == []


def test_flap_in_off_state_never_writes():
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    entry, coord = _Entry(), _Coordinator("import")
    snap = _snap()
    for _ in range(3 * P):
        coord.plan = SimpleNamespace(
            current_slot=SimpleNamespace(action="discharge")
        )
        assert _run(hass, entry, coord, snap) == "og_pending:on:1"
        coord.plan = SimpleNamespace(
            current_slot=SimpleNamespace(action="import")
        )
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


def test_low_soc_blocks_want_on():
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", soc=10.0
    )
    assert _run(hass, entry, coord, snap) == "og_low_soc"
    assert hass.services.calls == []


def test_grid_down_blocks_want_on():
    hass, entry, coord, snap = _env(
        switch="off", action="discharge", voltage="100"
    )
    assert _run(hass, entry, coord, snap) == "og_grid_down"
    assert hass.services.calls == []


def test_persisted_demand_still_rate_limited():
    hass, entry, coord, snap = _env(switch="off", action="discharge")
    coord._offgrid_last_write = control.dt_util.now()
    for _ in range(P):
        _run(hass, entry, coord, snap)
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


def _backup_entry(reserve=80.0):
    entry = _Entry()
    if reserve is not None:
        entry.options["backup_reserve_pct"] = reserve
    return entry


def test_backup_floor_blocks_island_below_reserve():
    # Backup keeps an elevated outage reserve: SOC 60 < 80 means the
    # island never engages even when the plan asks for discharge.
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="backup")
    assert (
        _run(hass, _backup_entry(), coord, _snap(soc=60.0))
        == "og_backup_floor"
    )
    assert hass.services.calls == []


def test_backup_floor_releases_island_below_reserve():
    # An island already ON below the backup floor is a protection
    # release: the OFF write bypasses hysteresis and the rate limit.
    hass = _Hass({SWITCH: "on", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="backup")
    coord._offgrid_last_write = control.dt_util.now()
    assert (
        _run(hass, _backup_entry(), coord, _snap(soc=60.0))
        == "og_written:off"
    )
    assert hass.states.map[SWITCH] == "off"


def test_backup_floor_allows_island_above_reserve():
    # Above the reserve the island works normally (margin optimization).
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="backup")
    entry = _backup_entry()
    for n in range(1, P):
        _run(hass, entry, coord, _snap(soc=85.0))
    assert _run(hass, entry, coord, _snap(soc=85.0)) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"


def test_backup_floor_default_is_80():
    # Without the option the default backup reserve is 80 %.
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="backup")
    assert (
        _run(hass, _backup_entry(None), coord, _snap(soc=79.0))
        == "og_backup_floor"
    )
    assert hass.services.calls == []


def test_backup_floor_does_not_apply_in_auto():
    # The elevated floor is exclusive to ``backup``: at SOC 60 `auto`
    # islands normally (regular floor is 35 %).
    hass = _Hass({SWITCH: "off", VOLTAGE: "230"})
    coord = _Coordinator("discharge", mode="auto")
    for n in range(1, P):
        _run(hass, _backup_entry(), coord, _snap(soc=60.0))
    assert _run(hass, _backup_entry(), coord, _snap(soc=60.0)) == (
        "og_written:on"
    )
    assert hass.states.map[SWITCH] == "on"


def test_state_match_resets_pending():
    hass, entry, coord, snap = _env(switch="off", action="discharge")
    for _ in range(3):
        _run(hass, entry, coord, snap)
    hass.states.map[SWITCH] = "on"  # external write mid-persistence
    assert _run(hass, entry, coord, snap) == "og_ok:on"
    assert coord._offgrid_pending_count == 0


def test_soc_latch_holds_off_until_soc_recovers():
    # No restart-SOC entity: the latch falls back to the 50 %
    # default release. Reaching the reserve floor arms it even
    # without a plan flip, and only the SOC recovery releases it.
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
    # SOC recovered past the default release: island may return.
    coord._offgrid_last_write = None
    snap = _snap(soc=60.0, ev_state="sleep")
    for _ in range(P - 1):
        assert _run(hass, entry, coord, snap).startswith("og_pending:on")
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"


def test_soc_latch_arms_on_plan_flip_without_ev():
    # Overnight-cycling scenario: no EV at all, islanded at SOC
    # below restart SOC and the plan leaves discharge — the latch
    # pins OFF until the battery recovers instead of bouncing
    # back to island minutes later.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=41.0, restart="50"
    )
    snap = _snap(soc=41.0)
    assert _run(hass, entry, coord, snap) == "og_ok:on"
    # Plan flips to a charge slot while on island: bypass write + arm.
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="charge_grid")
    )
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"
    # Plan flips back to discharge below restart SOC: latched,
    # no 23-minute ON/OFF limit cycle.
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="discharge")
    )
    snap = _snap(soc=43.0)
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.states.map[SWITCH] == "off"
    # SOC reaches restart SOC: latch clears, normal hysteresis.
    coord._offgrid_last_write = None
    snap = _snap(soc=50.0)
    for _ in range(P - 1):
        assert _run(hass, entry, coord, snap).startswith("og_pending:on")
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"


def test_soc_latch_arms_on_plan_flip_and_releases_at_restart_soc():
    # Islanded + EV charging at 40 %, above the 35 % reserve floor:
    # the plan flipping out of discharge arms the latch even though
    # the hard floor was never reached.
    hass, entry, coord, snap = _env(
        switch="on", action="discharge", soc=40.0, restart="50"
    )
    entry.options[CONF_RESERVE_SOC_PCT] = 35.0
    snap = _snap(soc=40.0, ev_state="charging")
    assert _run(hass, entry, coord, snap) == "og_ok:on"
    # Plan flips to a charge slot while on island: bypass write + arm.
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="charge_grid")
    )
    assert _run(hass, entry, coord, snap) == "og_written:off"
    assert hass.states.map[SWITCH] == "off"
    # The plan flips back while SOC stays below restart SOC: latched.
    coord.plan = SimpleNamespace(
        current_slot=SimpleNamespace(action="discharge")
    )
    snap = _snap(soc=44.0, ev_state="charging")
    for _ in range(2 * P):
        assert _run(hass, entry, coord, snap) == "og_soc_hold"
    assert hass.states.map[SWITCH] == "off"
    # SOC recovers to the inverter's restart SOC: the latch clears
    # even though the session is still running.
    coord._offgrid_last_write = None
    snap = _snap(soc=50.0, ev_state="charging")
    for _ in range(P - 1):
        assert _run(hass, entry, coord, snap).startswith("og_pending:on")
    assert _run(hass, entry, coord, snap) == "og_written:on"
    assert hass.states.map[SWITCH] == "on"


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
