"""Bounded executor: plan action -> inverter entities (control modes).

Writable surface (all gated by mode + ``enable_control``):
  * ``battery_grid_charging`` switch — grants/denies grid-charge
    permission; the inverter's own logic decides power and timing.
  * Zero-export guard — keeps ``work_mode`` at ``Zero Export To CT``,
    ``export_surplus`` off and ``zero_export_power`` at 20 W, so the
    export configuration — ``auto_export`` enforces ``Export First`` +
    ``export_surplus`` on + ``energy_pattern`` ``Battery First``
    (surplus PV may be sold to the grid, but the battery takes it
    first); every other executor mode enforces zero-export
    (``Zero Export To CT`` + ``export_surplus`` off + 20 W margin).
  * ``pv_curtail`` guard — proportional Fronius curtailment through the
    SunSpec ``AC power limit`` number (WMaxLimPct) exposed by the core
    ``fronius`` integration once Modbus TCP is enabled on the
    Datamanager. A bounded P-controller on the external CT keeps
    ``grid_power_w`` at ~+20 W import, so the AC-coupled inverter never
    produces more than load + battery can absorb — the on-grid
    proportional curtailment the GEN relay cannot do. ``auto_export``
    restores 100 %.
  * ``gen_cutoff`` guard — the Deye-side autonomous backstop for PV
    curtailment: arms ``microinverter_export_cut_off`` and the GEN
    input SOC thresholds (``smartload_off``/``smartload_on``, which in
    ``Microinverter`` io_mode act as "Micro Inv Input OFF/ON") so the
    inverter itself opens the GEN relay when the battery is full.
    ``auto_export`` releases the cut-off so surplus may be sold.
  * ``charge_current`` guard — converts the current ``charge_grid``
    slot's ``battery_power_w`` into amps at the live battery voltage
    and writes ``battery_grid_charging_current``, so a ~50 W reserve
    top-up charges at ~1 A instead of the fixed 28 A the switch alone
    would apply. A DSEM-owned value is restored to the default when
    the slot is no longer ``charge_grid``.
  * ``tou_discharge`` guard — writes the plan onto the 6 TOU programs:
    a low ``program_soc`` floor in ``discharge`` windows lets the
    battery serve the common node (house + EV) with meter ≈ 0, a 99 %
    floor blocks it elsewhere, ``charge_grid`` windows get a SOC
    ceiling + ``Grid`` source. Discharge no longer opens the relay
    (nodo-común model, docs/DESIGN_ONGRID_DISCHARGE_TOU.md).
  * ``off_grid`` guard — re-profiled to protector role: engages only
    on grid-quality faults, keeps the SOC latch for residual/manual
    islands and the safety floor. Writes additionally require the same
    demand for OFFGRID_WRITE_PERSIST_EVALS consecutive evaluations
    (anti-flap hysteresis), bypassed by protective OFF writes.

Safety gates (all must pass before any service call):
  * mode in CONTROL_MODES and ``enable_control`` option on
  * plan available with a current slot (switch writes only)
  * snapshot complete (no missing/stale required entities, switch only)
  * 5-minute grace period after integration start
  * >= CONTROL_MIN_INTERVAL_S between writes (anti-flapping)
  * write is verified by reading the state back; 3 consecutive failures
    open a 30-minute backoff and raise a persistent notification
  * inverter protections (``*_protection_*``, SOC shutdown/low,
    voltages, TOU programs) are NEVER written
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ENABLE_CONTROL,
    CONF_GRID_CHARGE_CURRENT_ENTITY,
    CONF_GRID_CHARGE_SWITCH_ENTITY,
    CONF_PVPC_AUTOMATION_ENTITY,
    CONF_GRID_FAULT_ENTITY,
    CONF_PV_LIMIT_NUMBER_ENTITY,
    CONF_PV_RATED_W,
    CONF_BACKUP_RESERVE_PCT,
    CONF_EV_DISCHARGE_MAX_W,
    CONF_RESERVE_SOC_PCT,
    CONF_SOC_MAX_PCT,
    CONTROL_MODES,
    DEFAULT_BATT_NOMINAL_V,
    DEFAULT_EV_DISCHARGE_MAX_W,
    DEFAULT_GRID_CHARGE_CURRENT_A,
    DEFAULT_GRID_CHARGE_SWITCH_ENTITY,
    DEFAULT_PV_RATED_W,
    DEFAULT_PVPC_AUTOMATION_ENTITY,
    DEFAULT_BACKUP_RESERVE_PCT,
    DEFAULT_RESERVE_SOC_PCT,
    DEFAULT_SOC_MAX_PCT,
    MODE_AUTO_EXPORT,
    MODE_BACKUP,
    MODE_ECONOMIC,
    DOMAIN,
)
from .model import (
    ACTION_CHARGE_GRID,
    EnergySnapshot,
)
from .tou import (
    TOU_NUM_PROGRAMS,
    active_program_index,
    plan_to_programs,
)

_LOGGER = logging.getLogger(__name__)

CONTROL_MIN_INTERVAL_S = 600       # anti-flapping between writes
CONTROL_VERIFY_TIMEOUT_S = 8.0     # read-back verification window
CONTROL_BACKOFF_S = 1800           # pause control after repeated failures
CONTROL_STARTUP_GRACE_S = 300      # no writes right after boot
_UNAVAIL = ("unavailable", "unknown", "none", "")

# Export-mode guard targets: ``auto_export`` allows surplus PV to be
# sold to the grid (verified live 2026-11-20 after the service-entrance
# rewiring removed the voltage regulator that distorted the CT reading
# and made zero-export regulate a false setpoint).
EXPORT_WORK_MODE = "Export First"

# Energy-pattern guard target (verified live 2026-11-22): with
# ``energy_pattern`` at ``Load First`` this inverter skips the battery
# for GEN-port PV surplus entirely — PV serves load then exports while
# the battery stays idle even in ``charge_pv`` slots. ``Battery First``
# routes the surplus into the battery first (observed: battery −4.7 kW
# charging, grid exchange ~0 W), so it is enforced in ``auto_export``.
EXPORT_ENERGY_PATTERN = "Battery First"

# Zero-export guard targets (verified live 2026-11-15): the inverter
# must not export — there is no physical export path, so surplus PV
# beyond battery capacity is curtailed by the inverter itself.
ZERO_EXPORT_WORK_MODE = "Zero Export To CT"
ZERO_EXPORT_MARGIN_W = 20.0

# Off-grid guard (verified live 2026-11-16): on this inverter ``off_grid``
# is the ONLY switch that lets the battery discharge to serve the house
# load — with it OFF the battery stays idle and the grid pays everything.
# The same switch also BLOCKS grid charging, so it must be OFF whenever
# the plan calls for ``charge_grid``. Mapping: ON only for discharge
# slots, OFF for everything else.
OFFGRID_MIN_SOC_PCT = 12.0  # never force discharge below physical floor

# Battery floor that fires in EVERY mode, including non-executor ones
# (manual/shadow/control disabled): with no guard running, an island
# left ON drains the battery to the inverter shutdown SOC and cuts the
# whole Load bus — nothing releases the island in manual (verified
# live 12-12: island kept discharging past the 35 % reserve while in
# manual). Sits above shutdown SOC so the house takes grid power
# before the reserve is gone.
MANUAL_SAFETY_SOC_PCT = 20.0

# Persistence hysteresis (added after the 2026-11-22/23 limit cycle):
# recomputing the plan every 60 s lets the slot-0 action flap
# ``discharge`` <-> ``charge_grid``/``import`` while the SOC sits at
# the reserve boundary — the guard then wrote ON/OFF every ~600 s and
# the battery discharged ~2 kW to the house only to buy the same
# energy back from the grid minutes later (~1.2-1.5 kWh/h of pure
# churn, 70+ relay commutations in one night). A write now requires
# the same demand for ``OFFGRID_WRITE_PERSIST_EVALS`` consecutive
# evaluations (~N min at the 60 s cadence); a pending OFF at/below
# the SOC floor bypasses it together with the write rate limit.
OFFGRID_WRITE_PERSIST_EVALS = 8

# TOU table writer (nodo-común model): the desired table must stay
# stable for ``TOU_WRITE_PERSIST_EVALS`` consecutive evaluations before
# it is written — a single plan tick never rewrites the table — and
# each evaluation writes at most ``TOU_MAX_WRITES_PER_EVAL`` deviating
# fields (full-table convergence in ~4 evals at the 15-min cadence).
TOU_WRITE_PERSIST_EVALS = 4
TOU_MAX_WRITES_PER_EVAL = 8

# EV charger state strings that mean "session running" (tuya_local).
_EV_SESSION_STATES = ("charging", "charge", "cargando")

# Grid-fault hold: the neutral-incident sensor can only measure the
# unbalance while the house is grid-connected — the moment the guard
# islands the house the Smart Meter sees the inverter's own balanced
# output and the sensor clears within seconds. Releasing control as
# soon as it clears produces a self-probing limit cycle (seen live
# 2026-12-01: ~100 island/grid commutations in one night, ~1 min on
# the faulty grid + ~9 min islanded each cycle). The forced ON is
# therefore held until the fault entity has read OFF continuously
# for GRID_FAULT_CLEAR_HOLD_S; each reconnect then acts as a probe
# that re-detects a persistent fault within ~1 min.
GRID_FAULT_CLEAR_HOLD_S = 1200

# PV curtail controller (Fronius ``AC power limit`` number, SunSpec
# WMaxLimPct). Bounded P-controller on the external CT — the
# authoritative grid-exchange point. Exporting lowers the cap,
# importing beyond the deadband raises it back to 100 %. The cap is a
# percentage of nominal AC power (``pv_rated_w``), not a feed-in limit,
# so it must never go below what the house+battery can absorb — the
# feedback on the CT keeps that invariant without modelling the BMS
# charge taper.
PV_CURTAIL_TARGET_W = 20.0      # import bias, same as zero_export margin
PV_CURTAIL_DEADBAND_W = 150.0   # CT noise / steady-state deadband
PV_CURTAIL_GAIN = 1.2           # W->% conversion gain
PV_CURTAIL_MAX_STEP_PCT = 25.0  # bounded adjustment per evaluation
PV_CURTAIL_MIN_PCT = 0.0        # <10 % may force the Fronius to standby
PV_CURTAIL_MIN_INTERVAL_S = 55  # at most one write per coordinator cycle

# GEN-port autonomous cutoff (the Deye-side Plan B backstop): with
# ``microinverter_export_cut_off`` armed, the inverter disconnects the
# GEN input — and the AC-coupled inverter stops with it — once battery
# SOC reaches the "Micro Inv Input OFF" threshold. ``smartload_off`` /
# ``smartload_on`` double as those OFF/ON SOC thresholds while
# ``io_mode`` is ``Microinverter``; ON sits this many points below OFF
# for reconnection hysteresis.
GEN_CUTOFF_SOC_HYST_PCT = 10.0

# Live 2026-12-04: the armed switch opened the GEN relay TWICE —
# ~10:02 on a transient at SOC 57 %, ~13:24 right after SOC-armed
# arming at 95 %. Both times the relay never reclosed on its own and
# the Fronius powered down (killing the Datamanager + every fronius
# entity, blinding pv_curtail) until the GEN port was cycled by hand.
# The mechanism is therefore a MANUAL emergency kill only: the guard
# keeps it permanently disarmed and the proportional SunSpec cap
# (pv_curtail) is the sole automated curtailment path.

# Charge-current controller (Deye ``Battery Grid Charging Current``
# number). The switch write only opens the tap — the inverter then
# charges at this fixed current, so the ~50 W "reserve top-up"
# charge_grid slots physically pulled ~1.4 kW at the default 28 A
# (live 2026-12-01, 20:00 slot at 0.37 €/kWh). While the current slot
# is ``charge_grid`` the guard writes the slot's ``battery_power_w``
# converted to amps (÷ live battery voltage); outside it, a DSEM-owned
# value is restored to ``DEFAULT_GRID_CHARGE_CURRENT_A`` so manual or
# other-path charging is unaffected.
GCC_MIN_A = 1.0                 # floor: below ~1 A the charge is a trickle
GCC_DEADBAND_A = 2.0            # ignore sub-2 A target drift between evals
GCC_MIN_INTERVAL_S = 55         # at most one write per coordinator cycle
GCC_IMPORT_MARGIN_W = 500.0     # headroom kept under grid_max_import


async def async_apply_control(
    hass: HomeAssistant,
    entry,
    coordinator,
    snapshot: EnergySnapshot,
) -> str | None:
    """Apply the current plan slot to the grid-charging switch.

    Returns a short status string for ``plan_meta['control']``, or
    ``None`` when control is not active. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _apply(hass, entry, coordinator, snapshot)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM control error: %s", err)
        return "control_error"


async def _apply(hass, entry, coordinator, snapshot) -> str | None:
    if coordinator.mode not in CONTROL_MODES:
        return None
    if not entry.options.get(CONF_ENABLE_CONTROL, False):
        return "control_disabled_option"
    now = dt_util.now()
    backoff = getattr(coordinator, "_control_backoff_until", None)
    if backoff and now < backoff:
        return "control_backoff"
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "control_startup_grace"
    plan = coordinator.plan
    if plan is None or plan.current_slot is None:
        return "control_no_plan"
    if snapshot.missing_entities or snapshot.stale_entities:
        return "control_unsafe_data"

    entity_id = entry.options.get(
        CONF_GRID_CHARGE_SWITCH_ENTITY, DEFAULT_GRID_CHARGE_SWITCH_ENTITY
    )
    state = hass.states.get(entity_id)
    if state is None or state.state.lower() in _UNAVAIL:
        return "control_switch_unavailable"

    want_on = plan.current_slot.action == ACTION_CHARGE_GRID
    want = "on" if want_on else "off"
    if state.state == want:
        coordinator._control_failures = 0
        return f"control_ok:{want}"

    last_write = getattr(coordinator, "_control_last_write", None)
    if last_write and (now - last_write).total_seconds() < CONTROL_MIN_INTERVAL_S:
        return "control_rate_limited"

    ok = await _write_and_verify(hass, entity_id, want)
    coordinator._control_last_write = now
    if ok:
        coordinator._control_failures = 0
        _notify_once(hass, entry, entity_id)
        _LOGGER.info(
            "DSEM control: %s -> %s (plan action %s)",
            entity_id, want, plan.current_slot.action,
        )
        return f"control_written:{want}"
    failures = getattr(coordinator, "_control_failures", 0) + 1
    coordinator._control_failures = failures
    if failures >= 3:
        coordinator._control_backoff_until = now + timedelta(
            seconds=CONTROL_BACKOFF_S
        )
        _LOGGER.error(
            "DSEM control: %d consecutive write failures on %s — backoff %ds",
            failures, entity_id, CONTROL_BACKOFF_S,
        )
        hass.async_create_task(
            hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "DSEM — control en backoff",
                    "message": (
                        f"{failures} fallos consecutivos escribiendo "
                        f"{entity_id}. Control pausado {CONTROL_BACKOFF_S // 60} min."
                    ),
                    "notification_id": f"dsem_control_backoff_{entry.entry_id}",
                },
            )
        )
        return "control_write_failed_backoff"
    return "control_write_failed"


def _conflict_marker_key(entry_id: str) -> str:
    return f"{DOMAIN}_conflict_prev_{entry_id}"


# --- Snapshot persistence ---------------------------------------------------
# hass.data is runtime-only: a restart after the first executor
# activation silently drops the user-TOU-table snapshot and the
# automation/owned-state markers, leaving the restore a no-op (seen
# live 15-12: deploying a new version before leaving `manual` kept the
# DSEM table and the PVPC automation dead). These helpers write-through
# the entry-scoped keys to a disk-backed Store.


def _storage(hass, entry):
    """Disk-backed snapshot store (one per config entry)."""
    from homeassistant.helpers.storage import Store

    return Store(hass, 1, f"{DOMAIN}_{entry.entry_id}_snapshots")


async def _ensure_persisted(hass, entry) -> None:
    """Reload disk-saved snapshots into the runtime store, once."""
    store = hass.data.setdefault(DOMAIN, {})
    flag = f"{DOMAIN}_persist_loaded_{entry.entry_id}"
    if store.get(flag):
        return
    store[flag] = True
    try:
        data = await _storage(hass, entry).async_load()
    except Exception:  # noqa: BLE001 — persistence must never break control
        data = None
    if isinstance(data, dict):
        for key, value in data.items():
            store.setdefault(key, value)


def _save_persisted(hass, entry) -> None:
    """Write-through the entry-scoped snapshot keys to disk."""
    try:
        store = hass.data.get(DOMAIN, {})
        skip = f"{DOMAIN}_persist_loaded_{entry.entry_id}"
        doc = {
            key: value
            for key, value in store.items()
            if isinstance(key, str)
            and key.endswith(entry.entry_id)
            and key != skip
        }
        hass.async_create_task(_storage(hass, entry).async_save(doc))
    except Exception:  # noqa: BLE001 — best-effort persistence
        pass


async def async_manage_conflicting_automation(
    hass: HomeAssistant, entry, coordinator
) -> str | None:
    """Suspend/restore the legacy PVPC automation that shares the switch.

    While an executor mode with ``enable_control`` is active, the PVPC
    automation (which also writes ``battery_grid_charging``) is turned
    off so both controllers don't fight over the same resource. When
    DSEM leaves executor modes, the automation is restored to the state
    it had before DSEM suspended it. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _manage_conflict(hass, entry, coordinator)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - must never break updates
        _LOGGER.warning("DSEM conflict-manager error: %s", err)
        return None


async def _manage_conflict(hass, entry, coordinator) -> str | None:
    active = (
        coordinator.mode in CONTROL_MODES
        and entry.options.get(CONF_ENABLE_CONTROL, False)
    )
    entity_id = entry.options.get(
        CONF_PVPC_AUTOMATION_ENTITY, DEFAULT_PVPC_AUTOMATION_ENTITY
    )
    state = hass.states.get(entity_id)
    if state is None:
        return None
    marker = _conflict_marker_key(entry.entry_id)
    store = hass.data.setdefault(DOMAIN, {})
    prev = store.get(marker)

    if active:
        if state.state != "on":
            # Already off (manually or by us); keep any stored prev state.
            return None
        if prev is None:
            store[marker] = "on"
            _LOGGER.info(
                "DSEM: suspending conflicting automation %s "
                "(executor mode %s)", entity_id, coordinator.mode,
            )
        else:
            _LOGGER.debug(
                "DSEM: re-suspending %s (still in executor mode)", entity_id
            )
        await hass.services.async_call(
            "automation", "turn_off", {"entity_id": entity_id}
        )
        _notify_conflict(hass, entry, entity_id, suspended=True)
        return "conflict_suspended"

    if prev is not None:
        del store[marker]
        service = "turn_on" if prev == "on" else "turn_off"
        await hass.services.async_call(
            "automation", service, {"entity_id": entity_id}
        )
        _LOGGER.info(
            "DSEM: restored conflicting automation %s to '%s'",
            entity_id, prev,
        )
        _notify_conflict(hass, entry, entity_id, suspended=False)
        return "conflict_restored"
    return None


def _notify_conflict(
    hass: HomeAssistant, entry, entity_id: str, *, suspended: bool
) -> None:
    """One-shot persistent notification about the automation handover."""
    key = f"{DOMAIN}_conflict_notified_{'suspend' if suspended else 'restore'}_{entry.entry_id}_{entity_id}"
    store = hass.data.setdefault(DOMAIN, {})
    if store.get(key):
        return
    store[key] = True
    title = (
        "DSEM — automatización PVPC en pausa"
        if suspended
        else "DSEM — automatización PVPC restaurada"
    )
    message = (
        f"{entity_id} se ha desactivado porque DSEM controla "
        "battery_grid_charging en modo ejecutor. Se restaurará al "
        "volver a shadow/manual/safe."
        if suspended
        else f"{entity_id} vuelve a su estado anterior tras salir "
        "del modo ejecutor de DSEM."
    )
    hass.async_create_task(
        hass.services.async_call(
            "persistent_notification",
            "create",
            {
                "title": title,
                "message": message,
                "notification_id": f"dsem_conflict_{entry.entry_id}",
            },
        )
    )


async def async_apply_zero_export_guard(
    hass: HomeAssistant, entry, coordinator
) -> str | None:
    """Keep the inverter's export configuration aligned with the mode.

    Executor modes other than ``auto_export`` enforce zero-export:
    ``work_mode`` (``Zero Export To CT``), ``export_surplus`` (off) and
    ``zero_export_power`` (20 W margin). ``auto_export`` flips the goal
    to ``Export First`` + ``export_surplus`` on so surplus PV can be
    sold to the grid. Writes whichever deviates, one entity per call,
    under the same safety gates as the grid-charge switch. Returns a
    short status for ``plan_meta['zero_export']``; ``None`` when
    inactive. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _zero_export_guard(hass, entry, coordinator)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM zero-export guard error: %s", err)
        return "ze_error"


async def _zero_export_guard(hass, entry, coordinator) -> str | None:
    if coordinator.mode not in CONTROL_MODES:
        return None
    if not entry.options.get(CONF_ENABLE_CONTROL, False):
        return None
    now = dt_util.now()
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "ze_startup_grace"
    backoff = getattr(coordinator, "_control_backoff_until", None)
    if backoff and now < backoff:
        return "ze_backoff"
    prefix = coordinator._entity_prefix()
    if not prefix:
        return "ze_no_prefix"

    # ``auto_export``/``economic`` flip the guard's goal: enforce the
    # export-permit configuration instead of the zero-export one.
    # ``zero_export_power`` is irrelevant in export mode and left
    # untouched.
    if coordinator.mode in (MODE_AUTO_EXPORT, MODE_ECONOMIC):
        targets = (
            (
                f"select.{prefix}_work_mode",
                EXPORT_WORK_MODE,
                "select", "select_option",
                {"option": EXPORT_WORK_MODE},
            ),
            (
                f"switch.{prefix}_export_surplus",
                "on",
                "switch", "turn_on",
                {},
            ),
            (
                f"select.{prefix}_energy_pattern",
                EXPORT_ENERGY_PATTERN,
                "select", "select_option",
                {"option": EXPORT_ENERGY_PATTERN},
            ),
        )
    else:
        targets = (
            (
                f"select.{prefix}_work_mode",
                ZERO_EXPORT_WORK_MODE,
                "select", "select_option",
                {"option": ZERO_EXPORT_WORK_MODE},
            ),
            (
                f"switch.{prefix}_export_surplus",
                "off",
                "switch", "turn_off",
                {},
            ),
            (
                f"number.{prefix}_zero_export_power",
                ZERO_EXPORT_MARGIN_W,
                "number", "set_value",
                {"value": ZERO_EXPORT_MARGIN_W},
            ),
        )
    saw_unavailable = False
    for entity_id, want, domain, service, extra in targets:
        state = hass.states.get(entity_id)
        if state is None or state.state.lower() in _UNAVAIL:
            saw_unavailable = True
            continue
        if _state_matches(state.state, want):
            continue
        # First mismatch wins; one write per cycle (min-dwell shared
        # with the grid-charge switch via _control_last_write).
        last_write = getattr(coordinator, "_control_last_write", None)
        if last_write and (now - last_write).total_seconds() \
                < CONTROL_MIN_INTERVAL_S:
            return "ze_rate_limited"
        ok = await _write_entity_and_verify(
            hass, entity_id, domain, service,
            {"entity_id": entity_id, **extra}, want,
        )
        coordinator._control_last_write = now
        if ok:
            _LOGGER.info(
                "DSEM zero-export: %s -> %s", entity_id, want
            )
            return f"ze_written:{entity_id}"
        return "ze_write_failed"
    if saw_unavailable:
        return "ze_unavailable"
    return "ze_ok"


def _pv_limit_entity(hass: HomeAssistant, entry) -> str | None:
    """Resolve the Fronius AC power-limit number entity.

    The explicit option wins; otherwise autodetect the ``number``
    entity on the ``fronius`` platform — on a non-hybrid Symo the only
    one is the SunSpec ``AC power limit`` (WMaxLimPct). ``None`` when
    no candidate exists (Modbus TCP not yet enabled on the
    Datamanager).
    """
    configured = entry.options.get(CONF_PV_LIMIT_NUMBER_ENTITY)
    if configured:
        return configured
    candidates = [
        state.entity_id
        for state in hass.states.async_all("number")
        if "fronius" in state.entity_id
    ]
    if len(candidates) == 1:
        return candidates[0]
    for entity_id in candidates:
        if "power_limit" in entity_id or "potencia" in entity_id:
            return entity_id
    return candidates[0] if candidates else None


def _pv_enable_entity(hass: HomeAssistant) -> str | None:
    """Resolve the companion ``AC power limiting`` switch (WMaxLim_Ena).

    The Symo resets the enable bit to 0 every night when the inverter
    powers down — the % cap is inert without it, so the guard re-arms
    it each cycle. On a non-hybrid Symo the only ``switch`` on the
    ``fronius`` platform is this one.
    """
    candidates = [
        state.entity_id
        for state in hass.states.async_all("switch")
        if "fronius" in state.entity_id
    ]
    for entity_id in candidates:
        if "limit" in entity_id:
            return entity_id
    return candidates[0] if len(candidates) == 1 else None


async def async_apply_pv_curtail_guard(
    hass: HomeAssistant,
    entry,
    coordinator,
    snapshot: EnergySnapshot,
) -> str | None:
    """Proportional zero-export for the Fronius on the GEN port.

    Active in every executor mode except ``auto_export`` (where surplus
    sale is allowed). A bounded P-controller moves the SunSpec
    ``AC power limit`` so the AC-coupled inverter produces at most what
    load + battery can absorb: ``grid_power_w`` (external CTs,
    +import/−export) is held at ~+20 W. The companion ``AC power
    limiting`` switch (WMaxLim_Ena) is re-armed each cycle because the
    inverter resets it on nightly shutdown. Degrades to ``pc_*``
    status codes; a DSEM-owned cap is restored to 100 % and the
    enable switch off whenever control is not active. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _pv_curtail_guard(hass, entry, coordinator, snapshot)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM pv-curtail guard error: %s", err)
        return "pc_error"


async def _pv_curtail_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    active = (
        coordinator.mode in CONTROL_MODES
        and coordinator.mode not in (MODE_AUTO_EXPORT, MODE_ECONOMIC)
        and entry.options.get(CONF_ENABLE_CONTROL, False)
    )
    entity_id = _pv_limit_entity(hass, entry)
    marker = f"{DOMAIN}_pvcurtail_owned_{entry.entry_id}"
    store = hass.data.setdefault(DOMAIN, {})

    if not active:
        if entity_id and store.pop(marker, False):
            state = hass.states.get(entity_id)
            if state is not None and state.state.lower() not in _UNAVAIL:
                try:
                    if float(state.state) < 99.5:
                        ok = await _write_entity_and_verify(
                            hass, entity_id, "number", "set_value",
                            {"entity_id": entity_id, "value": 100}, 100,
                        )
                        _LOGGER.info(
                            "DSEM pv-curtail: restored %s to 100 %% (ok=%s)",
                            entity_id, ok,
                        )
                except (TypeError, ValueError):
                    pass
            enable_id = _pv_enable_entity(hass)
            if enable_id:
                ena = hass.states.get(enable_id)
                if ena is not None and ena.state.lower() == "on":
                    await _write_entity_and_verify(
                        hass, enable_id, "switch", "turn_off",
                        {"entity_id": enable_id}, "off",
                    )
        return None

    if entity_id is None:
        return "pc_no_entity"
    now = dt_util.now()
    backoff = getattr(coordinator, "_pv_backoff_until", None)
    if backoff and now < backoff:
        return "pc_backoff"
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "pc_startup_grace"
    state = hass.states.get(entity_id)
    if state is None or state.state.lower() in _UNAVAIL:
        return "pc_unavailable"
    grid_w = snapshot.grid_power_w
    if grid_w is None:
        return "pc_no_signal"
    try:
        current = float(state.state)
    except (TypeError, ValueError):
        return "pc_bad_state"

    # The inverter resets WMaxLim_Ena to 0 on every nightly shutdown —
    # without it the % cap is inert (live 2026-12-03: 0 % cap yet
    # 4,9 kW and −2,7 kW export). Re-arm each cycle; idempotent.
    enable_id = _pv_enable_entity(hass)
    if enable_id:
        ena = hass.states.get(enable_id)
        if ena is not None and ena.state.lower() == "off":
            ok = await _write_entity_and_verify(
                hass, enable_id, "switch", "turn_on",
                {"entity_id": enable_id}, "on",
            )
            _LOGGER.info(
                "DSEM pv-curtail: re-armed %s (ok=%s)", enable_id, ok
            )
            if ok:
                store[marker] = True

    error = grid_w - PV_CURTAIL_TARGET_W
    if abs(error) <= PV_CURTAIL_DEADBAND_W:
        return f"pc_ok:{current:.0f}"
    rated = float(
        entry.options.get(CONF_PV_RATED_W, DEFAULT_PV_RATED_W)
    )
    if rated <= 0:
        return "pc_bad_rated"
    step = error / rated * 100.0 * PV_CURTAIL_GAIN
    step = max(-PV_CURTAIL_MAX_STEP_PCT, min(PV_CURTAIL_MAX_STEP_PCT, step))
    want = round(
        max(PV_CURTAIL_MIN_PCT, min(100.0, current + step))
    )
    if want == round(current):
        return f"pc_ok:{current:.0f}"

    last_write = getattr(coordinator, "_pv_last_write", None)
    if last_write and (now - last_write).total_seconds() \
            < PV_CURTAIL_MIN_INTERVAL_S:
        return "pc_rate_limited"

    ok = await _write_entity_and_verify(
        hass, entity_id, "number", "set_value",
        {"entity_id": entity_id, "value": want}, want,
    )
    coordinator._pv_last_write = now
    if ok:
        store[marker] = True
        coordinator._pv_failures = 0
        _LOGGER.info(
            "DSEM pv-curtail: %s -> %s%% (grid %+d W)",
            entity_id, want, int(grid_w),
        )
        return f"pc_written:{want}"
    failures = getattr(coordinator, "_pv_failures", 0) + 1
    coordinator._pv_failures = failures
    if failures >= 3:
        coordinator._pv_backoff_until = now + timedelta(
            seconds=CONTROL_BACKOFF_S
        )
        _LOGGER.error(
            "DSEM pv-curtail: %d consecutive write failures on %s",
            failures, entity_id,
        )
        return "pc_write_failed_backoff"
    return "pc_write_failed"


async def async_apply_gen_cutoff_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    """Keep the GEN-port export cut-off permanently disarmed.

    Two live strandings on 2026-12-04 proved the armed
    ``microinverter_export_cut_off`` unusable for automation: it opens
    the GEN relay on whatever internal condition fires and NEVER
    recloses on its own — Fronius powered down, Datamanager dead, all
    fronius entities gone until a manual GEN-port cycle. The guard
    therefore always writes the switch OFF (it is now a manual
    emergency kill only; recovery = disarm + toggle
    ``switch.<prefix>_microinverter``) while still enforcing the
    ``smartload_off``/``smartload_on`` SOC thresholds. Proportional
    curtailment is exclusively the ``pv_curtail`` SunSpec path.
    Degrades to ``gc_*`` status codes; never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _gen_cutoff_guard(hass, entry, coordinator, snapshot)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM gen-cutoff guard error: %s", err)
        return "gc_error"


async def _gen_cutoff_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    if not entry.options.get(CONF_ENABLE_CONTROL, False):
        return None
    if coordinator.mode not in CONTROL_MODES:
        return None
    now = dt_util.now()
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "gc_startup_grace"
    backoff = getattr(coordinator, "_control_backoff_until", None)
    if backoff and now < backoff:
        return "gc_backoff"
    prefix = coordinator._entity_prefix()
    if not prefix:
        return "gc_no_prefix"

    cutoff_switch = f"switch.{prefix}_microinverter_export_cut_off"
    if coordinator.mode in (MODE_AUTO_EXPORT, MODE_ECONOMIC):
        # Selling GEN surplus needs the input unrestricted.
        targets = (
            (cutoff_switch, "off", "switch", "turn_off", {}),
        )
    else:
        soc_off = float(
            entry.options.get(CONF_SOC_MAX_PCT, DEFAULT_SOC_MAX_PCT)
        )
        soc_on = max(0.0, soc_off - GEN_CUTOFF_SOC_HYST_PCT)
        targets = (
            (cutoff_switch, "off", "switch", "turn_off", {}),
            (
                f"number.{prefix}_smartload_off",
                soc_off,
                "number", "set_value",
                {"value": soc_off},
            ),
            (
                f"number.{prefix}_smartload_on",
                soc_on,
                "number", "set_value",
                {"value": soc_on},
            ),
        )
    saw_unavailable = False
    for entity_id, want, domain, service, extra in targets:
        state = hass.states.get(entity_id)
        if state is None or state.state.lower() in _UNAVAIL:
            saw_unavailable = True
            continue
        if _state_matches(state.state, want):
            continue
        last_write = getattr(coordinator, "_control_last_write", None)
        if last_write and (now - last_write).total_seconds() \
                < CONTROL_MIN_INTERVAL_S:
            return "gc_rate_limited"
        ok = await _write_entity_and_verify(
            hass, entity_id, domain, service,
            {"entity_id": entity_id, **extra}, want,
        )
        coordinator._control_last_write = now
        if ok:
            _LOGGER.info(
                "DSEM gen-cutoff: %s -> %s", entity_id, want
            )
            return f"gc_written:{entity_id}"
        return "gc_write_failed"
    if saw_unavailable:
        return "gc_unavailable"
    return "gc_ok"


def _gcc_entity(hass: HomeAssistant, entry, coordinator) -> str | None:
    """Resolve the battery grid-charging-current number entity.

    The explicit option wins; otherwise derive it from the inverter
    entity prefix (``number.<prefix>_battery_grid_charging_current``).
    """
    configured = entry.options.get(CONF_GRID_CHARGE_CURRENT_ENTITY)
    if configured:
        return configured
    prefix = coordinator._entity_prefix()
    return f"number.{prefix}_battery_grid_charging_current" if prefix else None


async def async_apply_charge_current_guard(
    hass: HomeAssistant,
    entry,
    coordinator,
    snapshot: EnergySnapshot,
) -> str | None:
    """Write the plan's charge power into the Deye charge current.

    Active in executor modes while the current slot is ``charge_grid``:
    the slot's ``battery_power_w`` is converted to amps at the live
    battery voltage and written to ``battery_grid_charging_current``,
    so reserve top-ups cost watts, not the fixed 28 A rate. The write
    is capped by live import headroom (``grid_max_import_power``
    minus non-battery load minus 500 W margin — the standalone
    ``deye_limitar_carga_de_bateria_a_grid_max_import`` automation is
    absorbed and should stay gated off while an executor mode owns a
    ``charge_grid`` slot). Outside ``charge_grid`` a DSEM-owned value
    is restored to ``DEFAULT_GRID_CHARGE_CURRENT_A``. Degrades to
    ``cc_*`` status codes. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _charge_current_guard(
            hass, entry, coordinator, snapshot
        )
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM charge-current guard error: %s", err)
        return "cc_error"


async def _charge_current_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    active = (
        coordinator.mode in CONTROL_MODES
        and entry.options.get(CONF_ENABLE_CONTROL, False)
    )
    entity_id = _gcc_entity(hass, entry, coordinator)
    marker = f"{DOMAIN}_gcc_owned_{entry.entry_id}"
    store = hass.data.setdefault(DOMAIN, {})
    plan = coordinator.plan
    slot = plan.current_slot if plan else None
    charging = slot is not None and slot.action == ACTION_CHARGE_GRID

    if not active or not charging:
        # Leaving executor modes or leaving a charge slot: hand the
        # number back at the default only when DSEM wrote it.
        if entity_id and store.pop(marker, False):
            state = hass.states.get(entity_id)
            if state is not None and state.state.lower() not in _UNAVAIL:
                try:
                    if abs(
                        float(state.state) - DEFAULT_GRID_CHARGE_CURRENT_A
                    ) > 0.51:
                        ok = await _write_entity_and_verify(
                            hass, entity_id, "number", "set_value",
                            {
                                "entity_id": entity_id,
                                "value": DEFAULT_GRID_CHARGE_CURRENT_A,
                            },
                            DEFAULT_GRID_CHARGE_CURRENT_A,
                        )
                        _LOGGER.info(
                            "DSEM charge-current: restored %s to %.0f A"
                            " (ok=%s)",
                            entity_id, DEFAULT_GRID_CHARGE_CURRENT_A, ok,
                        )
                except (TypeError, ValueError):
                    pass
        return None

    if entity_id is None:
        return "cc_no_entity"
    now = dt_util.now()
    backoff = getattr(coordinator, "_cc_backoff_until", None)
    if backoff and now < backoff:
        return "cc_backoff"
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "cc_startup_grace"
    state = hass.states.get(entity_id)
    if state is None or state.state.lower() in _UNAVAIL:
        return "cc_unavailable"
    if snapshot.missing_entities or snapshot.stale_entities:
        return "cc_unsafe_data"
    batt_w = slot.battery_power_w
    if batt_w is None or batt_w >= 0:
        return "cc_no_charge_target"

    prefix = coordinator._entity_prefix()
    volts = DEFAULT_BATT_NOMINAL_V
    if prefix:
        voltage = hass.states.get(f"sensor.{prefix}_battery_voltage")
        if voltage is not None and voltage.state.lower() not in _UNAVAIL:
            try:
                measured = float(voltage.state)
                if measured > 0:
                    volts = measured
            except (TypeError, ValueError):
                pass

    try:
        entity_max = float(state.attributes.get("max", 350.0))
    except (TypeError, ValueError):
        entity_max = 350.0
    want = abs(batt_w) / volts

    # Absorbed import limiter: cap the write so grid import stays
    # under the inverter's own grid_max_import setting minus margin
    # (same formula the standalone YAML automation used:
    # non-battery load = grid import - battery draw). If any input
    # is unreadable we fail open to the plan value — the inverter's
    # internal import limit still applies.
    if prefix:
        limit_state = hass.states.get(
            f"number.{prefix}_grid_max_import_power"
        )
        if (
            limit_state is not None
            and limit_state.state.lower() not in _UNAVAIL
            and snapshot.grid_power_w is not None
            and snapshot.battery_power_w is not None
        ):
            try:
                limit_w = float(limit_state.state)
                no_bat_w = (
                    max(snapshot.grid_power_w, 0.0)
                    - max(-snapshot.battery_power_w, 0.0)
                )
                headroom_a = max(
                    0.0,
                    (limit_w - no_bat_w - GCC_IMPORT_MARGIN_W) / volts,
                )
                want = min(want, headroom_a)
            except (TypeError, ValueError):
                pass

    want = round(max(0.0, min(entity_max, want)))
    if want < GCC_MIN_A:
        # Headroom (or a near-zero plan target) below the trickle
        # floor: writing ~0 pauses charging rather than pulsing.
        want = 0
    try:
        current = float(state.state)
    except (TypeError, ValueError):
        return "cc_bad_state"
    if abs(want - current) <= GCC_DEADBAND_A:
        return f"cc_ok:{current:.0f}"

    last_write = getattr(coordinator, "_cc_last_write", None)
    if last_write and (now - last_write).total_seconds() \
            < GCC_MIN_INTERVAL_S:
        return "cc_rate_limited"

    ok = await _write_entity_and_verify(
        hass, entity_id, "number", "set_value",
        {"entity_id": entity_id, "value": want}, want,
    )
    coordinator._cc_last_write = now
    if ok:
        store[marker] = True
        coordinator._cc_failures = 0
        _LOGGER.info(
            "DSEM charge-current: %s -> %s A (plan %.0f W @ %.1f V)",
            entity_id, want, batt_w, volts,
        )
        return f"cc_written:{want}"
    failures = getattr(coordinator, "_cc_failures", 0) + 1
    coordinator._cc_failures = failures
    if failures >= 3:
        coordinator._cc_backoff_until = now + timedelta(
            seconds=CONTROL_BACKOFF_S
        )
        _LOGGER.error(
            "DSEM charge-current: %d consecutive write failures on %s",
            failures, entity_id,
        )
        return "cc_write_failed_backoff"
    return "cc_write_failed"


async def async_apply_tou_discharge_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    """Write the energy plan onto the 6 TOU programs (nodo-común model).

    With the grid present the Deye's TOU table governs battery discharge:
    a low ``program_soc`` floor lets the battery serve the common node
    (house + EV, meter ≈ 0 via Zero Export To CT); a 99 % floor blocks
    it. This guard replaces the relay/island as the discharge executor
    (docs/DESIGN_ONGRID_DISCHARGE_TOU.md).

    Behaviour:
      * computes the desired 6-program table from the plan
        (``plan_to_programs``); ``backup`` mode raises the discharge
        floor to ``backup_reserve_pct``.
      * the desired table must persist ``TOU_WRITE_PERSIST_EVALS``
        evaluations before any write (anti-flap); each evaluation writes
        at most ``TOU_MAX_WRITES_PER_EVAL`` deviating fields.
      * the user's previous table is snapshotted on first activation and
        restored when leaving executor modes (same rollback mechanism
        as the PVPC-conflict manager).
      * same safety gates: executor mode + enable_control, complete
        snapshot, startup grace, backoff after write failures.

    Returns a short status for ``plan_meta['tou_discharge']``; ``None``
    when inactive. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _tou_discharge_guard(
            hass, entry, coordinator, snapshot
        )
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM tou-discharge error: %s", err)
        return None


def _tou_write_targets(prefix: str, desired) -> list[tuple]:
    """Flatten the desired table into per-entity write candidates.

    Each tuple: (entity_id, domain, service, params, want).
    """
    out = []
    for i, fields in enumerate(desired, start=1):
        t, soc, power, charging, volt = fields
        out += [
            (f"time.{prefix}_program_{i}_time", "time", "set_value",
             {"time": t}, t),
            (f"number.{prefix}_program_{i}_soc", "number", "set_value",
             {"value": soc}, soc),
            (f"number.{prefix}_program_{i}_power", "number", "set_value",
             {"value": power}, power),
            (f"number.{prefix}_program_{i}_voltage", "number", "set_value",
             {"value": volt}, volt),
            (f"select.{prefix}_program_{i}_charging", "select",
             "select_option", {"option": charging}, charging),
        ]
    return out


def _tou_restore_params(domain: str, service: str, raw: str) -> dict:
    """Rebuild service params from a snapshotted entity state."""
    if service == "select_option":
        return {"option": raw}
    if domain == "time":
        return {"time": raw[:5]}
    return {"value": float(raw)}


async def _tou_discharge_guard(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> str | None:
    active = (
        coordinator.mode in CONTROL_MODES
        and entry.options.get(CONF_ENABLE_CONTROL, False)
    )
    store = hass.data.setdefault(DOMAIN, {})
    prev_key = f"{DOMAIN}_tou_prev_{entry.entry_id}"

    if not active:
        coordinator._tou_pending = None
        coordinator._tou_persist = 0
        prev = store.pop(prev_key, None)
        if prev:
            restored = 0
            for eid, domain, service, raw in prev:
                try:
                    params = _tou_restore_params(domain, service, raw)
                except (TypeError, ValueError):
                    continue
                if await _write_entity_and_verify(
                    hass, eid, domain, service,
                    {"entity_id": eid, **params}, raw,
                ):
                    restored += 1
            _LOGGER.info(
                "DSEM tou: restored %d user program fields", restored
            )
            return f"tou_restored:{restored}"
        return None

    plan = coordinator.plan
    if plan is None or not plan.slots:
        return "tou_no_plan"
    if snapshot.missing_entities or snapshot.stale_entities:
        return "tou_unsafe_data"
    prefix = coordinator._entity_prefix()
    if not prefix:
        return "tou_no_prefix"
    if hass.states.get(f"time.{prefix}_program_1_time") is None:
        return "tou_no_entities"
    now = dt_util.now()
    backoff = getattr(coordinator, "_tou_backoff_until", None)
    if backoff and now < backoff:
        return "tou_backoff"
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "tou_startup_grace"

    # Discharge windows floor at the effective reserve — elevated in
    # ``backup`` mode to the outage reserve.
    reserve = float(
        entry.options.get(CONF_RESERVE_SOC_PCT, DEFAULT_RESERVE_SOC_PCT)
    )
    if coordinator.mode == MODE_BACKUP:
        reserve = max(
            reserve,
            float(
                entry.options.get(
                    CONF_BACKUP_RESERVE_PCT, DEFAULT_BACKUP_RESERVE_PCT
                )
            ),
        )
    # Quantize so hour-to-hour plan jitter (tenths of a watt or SOC
    # point) does not reset the anti-flap persistence counter — seen
    # live 15-12: desired table drifted between evals and the guard
    # could never reach the persist threshold.
    desired = tuple(
        (p["time"], round(p["soc"] * 2) / 2,
         round(p["power"] / 100) * 100,
         p["charging"], round(p["voltage"], 1))
        for p in plan_to_programs(plan, reserve)
    )

    # EV session override: while the charger reports an active session
    # the window governing NOW serves the node from the battery — the
    # "arrive ~16:00, charge PV+battery" pattern. ``Disabled`` windows
    # only: a blocked window becomes a discharge window floored at the
    # reserve and capped at ``ev_discharge_max_w``; an already-
    # discharging window widens its cap to at least that value; Grid/
    # Both charge windows keep their ceiling untouched. When the
    # session ends the desired table reverts to the plan on its own.
    ev_max_w = round(
        float(
            entry.options.get(
                CONF_EV_DISCHARGE_MAX_W, DEFAULT_EV_DISCHARGE_MAX_W
            )
        ) / 100
    ) * 100
    if (
        ev_max_w > 0
        and snapshot.ev_state is not None
        and snapshot.ev_state.lower() in _EV_SESSION_STATES
    ):
        idx = active_program_index(
            [d[0] for d in desired], now.hour * 60 + now.minute
        )
        if idx is not None:
            t, soc, power, charging, volt = desired[idx]
            if charging == "Disabled":
                if soc > reserve:      # blocked -> discharge window
                    patched = (t, reserve, ev_max_w, charging, 47.5)
                else:                  # widen the discharge cap
                    patched = (
                        t, soc, max(power, ev_max_w), charging, volt
                    )
                desired = desired[:idx] + (patched,) + desired[idx + 1:]

    targets = _tou_write_targets(prefix, desired)

    # Live diff: what actually needs writing?
    pending_writes = []
    saw_unavail = False
    for eid, domain, service, params, want in targets:
        st = hass.states.get(eid)
        if st is None or st.state.lower() in _UNAVAIL:
            saw_unavail = True
            continue
        if not _state_matches(st.state, want):
            pending_writes.append((eid, domain, service, params, want))
    if not pending_writes:
        coordinator._tou_pending = None
        coordinator._tou_persist = 0
        return "tou_ok_unavail" if saw_unavail else "tou_ok"

    # Anti-flap: the desired table must be stable for N evaluations.
    pending = getattr(coordinator, "_tou_pending", None)
    count = getattr(coordinator, "_tou_persist", 0)
    count = count + 1 if pending == desired else 1
    coordinator._tou_pending = desired
    coordinator._tou_persist = count
    if count < TOU_WRITE_PERSIST_EVALS:
        return f"tou_pending:{count}"

    # First activation: snapshot the user's table for rollback. Only
    # (entity, domain, service, raw state) is kept — restore params are
    # derived from the saved state at restore time.
    if prev_key not in store:
        store[prev_key] = [
            (eid, domain, service, st.state)
            for eid, domain, service, _params, _want in targets
            if (st := hass.states.get(eid)) is not None
            and st.state.lower() not in _UNAVAIL
        ]

    written = failed = 0
    for eid, domain, service, params, want in \
            pending_writes[:TOU_MAX_WRITES_PER_EVAL]:
        ok = await _write_entity_and_verify(
            hass, eid, domain, service, {"entity_id": eid, **params}, want
        )
        if ok:
            written += 1
        else:
            failed += 1
    coordinator._tou_last_write = now
    if failed:
        failures = getattr(coordinator, "_tou_failures", 0) + 1
        coordinator._tou_failures = failures
        if failures >= 3:
            coordinator._tou_backoff_until = now + timedelta(
                seconds=CONTROL_BACKOFF_S
            )
            _LOGGER.error(
                "DSEM tou: %d consecutive failed write evals — backoff %ds",
                failures, CONTROL_BACKOFF_S,
            )
            return "tou_write_failed_backoff"
        return f"tou_write_failed:{written}/{written + failed}"
    coordinator._tou_failures = 0
    return f"tou_written:{written}"


async def async_apply_offgrid_guard(
    hass: HomeAssistant,
    entry,
    coordinator,
    snapshot: EnergySnapshot,
) -> str | None:
    """Keep ``off_grid`` aligned with the plan's discharge needs.

    ON only while the current slot expects the battery to serve the
    load (``discharge`` action); OFF otherwise because it blocks grid
    charging. A state change is written only after the same demand
    has persisted for ``OFFGRID_WRITE_PERSIST_EVALS`` consecutive
    evaluations, so plan flap around the SOC reserve boundary cannot
    cycle the grid relay. Same safety gates as the other writers,
    plus: never
    writes ON while grid voltage is below 150 V (the outage automation
    owns ``off_grid`` then — note ``binary_sensor.*_grid`` reads off
    whenever exchange is zero, so it is not a presence signal), and
    never forces ON below ``OFFGRID_MIN_SOC_PCT``. On leaving executor
    modes a DSEM-owned ON state is restored to OFF. Never raises.
    """
    try:
        await _ensure_persisted(hass, entry)
        result = await _offgrid_guard(hass, entry, coordinator, snapshot)
        _save_persisted(hass, entry)
        return result
    except Exception as err:  # noqa: BLE001 - control must never break updates
        _LOGGER.warning("DSEM off-grid guard error: %s", err)
        return "og_error"


async def _offgrid_guard(hass, entry, coordinator, snapshot) -> str | None:
    active = (
        coordinator.mode in CONTROL_MODES
        and entry.options.get(CONF_ENABLE_CONTROL, False)
    )
    prefix = coordinator._entity_prefix()
    entity_id = f"switch.{prefix}_off_grid" if prefix else None
    marker = f"{DOMAIN}_offgrid_owned_{entry.entry_id}"
    store = hass.data.setdefault(DOMAIN, {})

    if not active:
        coordinator._offgrid_pending_want = None
        coordinator._offgrid_pending_count = 0
        coordinator._offgrid_soc_latch = False
        coordinator._grid_fault_seen = False
        coordinator._grid_fault_clear_since = None
        # Safety floor — fires in EVERY non-executor mode: an island
        # left ON in manual drains the battery to the inverter
        # shutdown SOC and blacks out the Load bus. Releasing is safe
        # even with the grid genuinely down — the inverter cannot
        # sync to a dead grid anyway, so the write is a no-op there.
        soc = getattr(snapshot, "battery_soc_pct", None)
        if entity_id and soc is not None and soc <= MANUAL_SAFETY_SOC_PCT:
            state = hass.states.get(entity_id)
            if state is not None and state.state == "on":
                try:
                    await hass.services.async_call(
                        "switch", "turn_off", {"entity_id": entity_id}
                    )
                    _LOGGER.warning(
                        "DSEM off-grid: safety release at SOC %.0f%% "
                        "(inactive mode)",
                        soc,
                    )
                    store.pop(marker, None)
                    return "og_safety_release"
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning(
                        "DSEM off-grid safety release failed: %s", err
                    )
        # Restore a DSEM-owned ON state when control is no longer active.
        if entity_id and store.pop(marker, False):
            state = hass.states.get(entity_id)
            if state is not None and state.state == "on":
                try:
                    await hass.services.async_call(
                        "switch", "turn_off", {"entity_id": entity_id}
                    )
                    _LOGGER.info(
                        "DSEM off-grid: restored %s to off", entity_id
                    )
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("DSEM off-grid restore failed: %s", err)
        return None

    now = dt_util.now()
    backoff = getattr(coordinator, "_offgrid_backoff_until", None)
    if backoff and now < backoff:
        return "og_backoff"
    ready_at = getattr(coordinator, "_control_ready_at", None)
    if ready_at and now < ready_at:
        return "og_startup_grace"
    if snapshot.missing_entities or snapshot.stale_entities:
        return "og_unsafe_data"
    if not entity_id:
        return "og_no_entity"

    # Re-profiled role (nodo-común model): discharge no longer goes
    # through the relay — the TOU table governs it (``tou_discharge``
    # guard). ``off_grid`` only engages on a grid-quality fault or a
    # manual island the guard then releases when safe.
    want_on = False
    state = hass.states.get(entity_id)
    if state is None or state.state.lower() in _UNAVAIL:
        return "og_unavailable"

    soc = snapshot.battery_soc_pct
    low_soc = soc is not None and soc <= OFFGRID_MIN_SOC_PCT

    # Island-exit latch: whenever the plan leaves island below the
    # restart SOC the battery used to recover a point or two and the
    # plan flipped straight back ~10 min later, cycling the relay all
    # night (~20 cycles seen live 2026-11-28/29, with and without an
    # EV session). The latch arms on any exit below the threshold —
    # on the hard ``reserve_soc_pct`` floor or on a plan flip out of
    # discharge while islanded — and forces OFF until the SOC
    # recovers to the inverter's own "Battery Restart SOC" (default
    # 50 % when that number entity is missing). Above the release
    # SOC the release check wins, so plan exits at high SOC are free.
    floor_soc = float(
        entry.options.get(CONF_RESERVE_SOC_PCT, DEFAULT_RESERVE_SOC_PCT)
    )
    restart = hass.states.get(f"number.{prefix}_battery_restart_soc")
    try:
        release_soc = float(restart.state)
    except (AttributeError, TypeError, ValueError):
        release_soc = 50.0
    armed = soc is not None and (
        soc <= floor_soc or (state.state == "on" and not want_on)
    )
    released = soc is None or soc >= release_soc
    soc_latch = (
        getattr(coordinator, "_offgrid_soc_latch", False) or armed
    ) and not released
    coordinator._offgrid_soc_latch = soc_latch
    if soc_latch:
        want_on = False

    # Grid-quality fault override: while the neutral-incident sensor
    # is ON the utility neutral is degrading — the star point drifts
    # and unbalances the phase voltages (seen live 30-11: L2 climbed
    # to 245 V while the EVSE earth monitor dropped the CP pilot
    # mid-session). Islanding disconnects the house from the faulty
    # neutral and the inverter generates its own, so loads and the
    # EVSE stay safe. The override beats the SOC latch (load safety
    # over battery economics) but keeps the hard SOC floor and the
    # outage gates below.
    grid_fault = False
    conf = getattr(coordinator, "_conf", None)
    fault_entity = (
        conf(CONF_GRID_FAULT_ENTITY) if callable(conf)
        else entry.options.get(CONF_GRID_FAULT_ENTITY)
    )
    if fault_entity:
        fs = hass.states.get(fault_entity)
        grid_fault = fs is not None and fs.state == "on"
    fault_hold = False
    if grid_fault:
        coordinator._grid_fault_seen = True
        coordinator._grid_fault_clear_since = None
        want_on = True
    elif getattr(coordinator, "_grid_fault_seen", False):
        # Sensor cleared — hold the island until it has stayed clear
        # for GRID_FAULT_CLEAR_HOLD_S (the sensor goes dark the moment
        # we island, so clearing alone proves nothing about the grid).
        clear_since = getattr(coordinator, "_grid_fault_clear_since", None)
        if clear_since is None:
            clear_since = now
            coordinator._grid_fault_clear_since = now
        if (now - clear_since).total_seconds() < GRID_FAULT_CLEAR_HOLD_S:
            fault_hold = True
            want_on = True
        else:
            coordinator._grid_fault_seen = False
            coordinator._grid_fault_clear_since = None

    if want_on:
        # Do not fight the outage automation: if the grid voltage is
        # genuinely absent the island logic owns this switch. NOTE the
        # ``binary_sensor.<prefix>_grid`` flag reads OFF whenever grid
        # exchange is zero (verified live) — it is NOT a grid-presence
        # signal, so voltage is the reliable check.
        voltage = hass.states.get(f"sensor.{prefix}_grid_l1_voltage")
        if voltage is not None and voltage.state not in _UNAVAIL:
            try:
                if float(voltage.state) < 150.0:
                    return "og_grid_down"
            except (TypeError, ValueError):
                pass
        if low_soc:
            return "og_low_soc"

    want = "on" if want_on else "off"
    if state.state == want:
        coordinator._offgrid_pending_want = None
        coordinator._offgrid_pending_count = 0
        if want_on:
            store[marker] = True
        else:
            store.pop(marker, None)
        coordinator._offgrid_failures = 0
        if low_soc:
            return "og_low_soc"
        if soc_latch:
            return "og_soc_hold"
        if grid_fault:
            return "og_grid_fault_hold"
        if fault_hold:
            return "og_grid_fault_clearing"
        return f"og_ok:{want}"

    # Persistence hysteresis: the slot-0 action can flap around the
    # SOC reserve boundary (discharge <-> charge_grid/import), which
    # used to drive a ~10-minute ON/OFF limit cycle — the battery
    # discharged to the house and then bought the same energy back
    # from the grid. A write now requires the same demand for
    # OFFGRID_WRITE_PERSIST_EVALS consecutive evaluations. Bypassed
    # (together with the write rate limit) when the switch is ON and
    # the SOC already sits at the physical floor — that OFF is a
    # battery-protection write and cannot wait. The SOC latch
    # bypasses it for the same reason: the OFF must land before the
    # battery drains the reserve further. A grid-quality fault
    # bypasses it for ON writes too: islanding off a degraded
    # neutral is equally protective.
    bypass = (
        state.state == "on"
        and not want_on
        and (low_soc or soc_latch)
    ) or (
        state.state == "off" and want_on and (grid_fault or fault_hold)
    )
    if bypass:
        coordinator._offgrid_pending_want = None
        coordinator._offgrid_pending_count = 0
    else:
        pending = getattr(coordinator, "_offgrid_pending_want", None)
        count = getattr(coordinator, "_offgrid_pending_count", 0)
        count = count + 1 if pending == want else 1
        coordinator._offgrid_pending_want = want
        coordinator._offgrid_pending_count = count
        if count < OFFGRID_WRITE_PERSIST_EVALS:
            return f"og_pending:{want}:{count}"

        last_write = getattr(coordinator, "_offgrid_last_write", None)
        if last_write and (now - last_write).total_seconds() \
                < CONTROL_MIN_INTERVAL_S:
            return "og_rate_limited"

    ok = await _write_and_verify(hass, entity_id, want)
    coordinator._offgrid_last_write = now
    if ok:
        coordinator._offgrid_failures = 0
        coordinator._offgrid_pending_want = None
        coordinator._offgrid_pending_count = 0
        if want_on:
            store[marker] = True
        else:
            store.pop(marker, None)
        _LOGGER.info("DSEM off-grid: %s -> %s", entity_id, want)
        return f"og_written:{want}"
    failures = getattr(coordinator, "_offgrid_failures", 0) + 1
    coordinator._offgrid_failures = failures
    if failures >= 3:
        coordinator._offgrid_backoff_until = now + timedelta(
            seconds=CONTROL_BACKOFF_S
        )
        _LOGGER.error(
            "DSEM off-grid: %d consecutive write failures on %s",
            failures, entity_id,
        )
        return "og_write_failed_backoff"
    return "og_write_failed"


def _state_matches(actual: str, want) -> bool:
    """Compare a state string to a string or numeric target."""
    if isinstance(want, str):
        a, w = actual.strip().lower(), want.strip().lower()
        if ":" in a and ":" in w:
            # Time fields may report HH:MM:SS while the write is HH:MM.
            return a[:5] == w[:5]
        if a == w:
            return True
        # Numeric targets saved as strings ("99" vs a live "99.0").
        try:
            return abs(float(actual) - float(want)) < 0.51
        except (TypeError, ValueError):
            return False
    try:
        return abs(float(actual) - float(want)) < 0.51
    except (TypeError, ValueError):
        return False


async def _write_entity_and_verify(
    hass: HomeAssistant,
    entity_id: str,
    domain: str,
    service: str,
    params: dict,
    want,
) -> bool:
    """Generic guarded write + read-back verification."""
    deadline = asyncio.get_running_loop().time() + CONTROL_VERIFY_TIMEOUT_S
    try:
        await hass.services.async_call(
            domain, service, params, blocking=True
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("DSEM %s call failed (%s): %s", domain, service, err)
        return False
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(1.0)
        state = hass.states.get(entity_id)
        if state is not None and _state_matches(state.state, want):
            return True
    return False


async def _write_and_verify(hass: HomeAssistant, entity_id: str, want: str) -> bool:
    """Turn the switch and confirm the state actually changed."""
    service = "turn_on" if want == "on" else "turn_off"
    deadline = asyncio.get_running_loop().time() + CONTROL_VERIFY_TIMEOUT_S
    for attempt in range(2):
        try:
            await hass.services.async_call(
                "switch", service, {"entity_id": entity_id}, blocking=True
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("DSEM control call failed (%s): %s", service, err)
            return False
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(1.0)
            state = hass.states.get(entity_id)
            if state is not None and state.state == want:
                return True
        if attempt == 0:
            deadline = asyncio.get_running_loop().time() + 4.0
    return False


def _notify_once(hass: HomeAssistant, entry, entity_id: str) -> None:
    """One-shot persistent notification the first time DSEM writes."""
    marker = f"{DOMAIN}_control_notified_{entry.entry_id}"
    if hass.data.setdefault(DOMAIN, {}).get(marker):
        return
    hass.data[DOMAIN][marker] = True
    hass.async_create_task(
        hass.services.async_call(
            "persistent_notification",
            "create",
            {
                "title": "DSEM — control activo",
                "message": (
                    f"DSEM está controlando {entity_id} según el plan. "
                    "Para devolver el control al inversor, cambia el modo "
                    "a shadow o desactiva enable_control en opciones."
                ),
                "notification_id": f"dsem_control_active_{entry.entry_id}",
            },
        )
    )
