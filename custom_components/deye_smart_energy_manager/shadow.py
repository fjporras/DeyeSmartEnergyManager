"""Shadow counterfactual: what MODE_AUTO would have done, logged per hour.

While the installation runs in a non-executor mode (``manual`` / ``safe`` /
``shadow``) the coordinator still recomputes the exact plan ``auto`` would
produce (same strategy, same inputs). Each coordinator tick joins that
prediction with the real telemetry and accumulates it into an hourly
record appended to ``config/deye_smart_energy_manager/shadow_hourly.jsonl``
— compact enough to keep months of history (~1 KB/hour). ``report.py``
turns the series into the weekly/monthly comparative reports
(realidad en manual vs lo que habría sido en Auto sin vertido).

Scope note (stated in every report): the counterfactual is "what auto
would do from the *same real state* each hour" — the plan re-optimizes
hourly against the real SOC, so it answers the hourly decision faithfully
but does not replay a virtual battery trajectory over days.
"""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_GRID_FAULT_ENTITY,
    CONF_PV_RATED_W,
    CONTROL_MODES,
    DEFAULT_BATT_NOMINAL_V,
    DEFAULT_PV_RATED_W,
    DOMAIN,
)
from .control import (
    DEFAULT_GRID_CHARGE_CURRENT_A,
    GCC_IMPORT_MARGIN_W,
    PV_CURTAIL_DEADBAND_W,
    PV_CURTAIL_GAIN,
    PV_CURTAIL_MAX_STEP_PCT,
    PV_CURTAIL_MIN_PCT,
    PV_CURTAIL_TARGET_W,
    _pv_limit_entity,
)
from .model import ACTION_CHARGE_GRID, EnergySnapshot

_LOGGER = logging.getLogger(__name__)

SHADOW_HOURLY_FILE = "shadow_hourly.jsonl"
# ~1.5 MB caps ~4+ years of hourly lines; rotation keeps the previous file.
SHADOW_HOURLY_MAX_BYTES = 1_500_000

_UNAVAIL = ("unavailable", "unknown", "none", "")


def _state(hass: HomeAssistant, entity_id: str | None) -> str | None:
    """Raw state string, or None when missing/unavailable."""
    if not entity_id:
        return None
    state = hass.states.get(entity_id)
    if state is None or state.state.lower() in _UNAVAIL:
        return None
    return state.state


def _would_write(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> dict:
    """Dry-run the executor's write targets for the current tick.

    Mirrors each guard's decision math without issuing service calls:
      * ``gc`` — battery_grid_charging switch: on in charge_grid slots.
      * ``og`` — off_grid switch: protector role, on only under a
        grid-quality fault (discharge goes through the TOU table).
      * ``cc`` — battery_grid_charging_current in amps for charge_grid
        slots (plan watts ÷ live voltage, import-headroom capped).
      * ``pv`` — Fronius SunSpec % cap the P-controller would command.
    """
    plan = coordinator.plan
    slot = plan.current_slot if plan else None
    charging = slot is not None and slot.action == ACTION_CHARGE_GRID
    prefix = coordinator._entity_prefix()
    out: dict[str, object] = {
        "gc": "on" if charging else "off",
        "og": "off",
        "cc": None,
        "pv": None,
    }

    fault = _state(hass, coordinator._conf(CONF_GRID_FAULT_ENTITY))
    if fault is not None and fault.lower() == "on":
        out["og"] = "on"

    if charging and slot is not None:
        volts = DEFAULT_BATT_NOMINAL_V
        if prefix:
            raw = _state(hass, f"sensor.{prefix}_battery_voltage")
            try:
                v = float(raw) if raw is not None else 0.0
                if v > 0:
                    volts = v
            except (TypeError, ValueError):
                pass
        want = abs(slot.battery_power_w) / volts
        if prefix:
            raw = _state(hass, f"number.{prefix}_grid_max_import_power")
            if (
                raw is not None
                and snapshot.grid_power_w is not None
                and snapshot.battery_power_w is not None
            ):
                try:
                    no_bat_w = (
                        max(snapshot.grid_power_w, 0.0)
                        - max(-snapshot.battery_power_w, 0.0)
                    )
                    want = min(
                        want,
                        max(
                            0.0,
                            (float(raw) - no_bat_w - GCC_IMPORT_MARGIN_W)
                            / volts,
                        ),
                    )
                except (TypeError, ValueError):
                    pass
        out["cc"] = round(max(0.0, want), 1)
    elif slot is not None:
        out["cc"] = DEFAULT_GRID_CHARGE_CURRENT_A

    pv_entity = _pv_limit_entity(hass, entry)
    grid_w = snapshot.grid_power_w
    if pv_entity and grid_w is not None:
        raw = _state(hass, pv_entity)
        try:
            current = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            current = None
        if current is not None:
            error = grid_w - PV_CURTAIL_TARGET_W
            if abs(error) <= PV_CURTAIL_DEADBAND_W:
                out["pv"] = round(current)
            else:
                rated = float(
                    entry.options.get(CONF_PV_RATED_W, DEFAULT_PV_RATED_W)
                )
                step = error / rated * 100.0 * PV_CURTAIL_GAIN
                step = max(
                    -PV_CURTAIL_MAX_STEP_PCT,
                    min(PV_CURTAIL_MAX_STEP_PCT, step),
                )
                out["pv"] = round(
                    max(PV_CURTAIL_MIN_PCT, min(100.0, current + step))
                )
    return out


def _acc_tick(
    acc: dict, coordinator, snapshot: EnergySnapshot, would: dict
) -> None:
    """Fold one tick (one coordinator cycle, ~60 s) into the accumulator."""
    plan = coordinator.plan
    slot = plan.current_slot if plan else None
    now = dt_util.now()
    last = getattr(coordinator, "_shadow_last_ts", None)
    if last is not None and 0 < (now - last).total_seconds() < 300:
        tick_h = (now - last).total_seconds() / 3600.0
    else:
        tick_h = 1.0 / 60.0  # first tick / long gap: nominal 1-min cycle
    coordinator._shadow_last_ts = now
    acc["n"] += 1

    action = slot.action if slot else "no_plan"
    acc["a"][action] = acc["a"].get(action, 0) + 1

    rgw = snapshot.grid_power_w
    if rgw is not None:
        acc["rimp_wh"] += max(0.0, rgw) * tick_h
        acc["rexp_wh"] += max(0.0, -rgw) * tick_h
        acc["rgw_sum"] += rgw
    rbw = snapshot.battery_power_w
    if rbw is not None:
        acc["rchg_wh"] += max(0.0, -rbw) * tick_h
        acc["rdis_wh"] += max(0.0, rbw) * tick_h
    rsoc = snapshot.battery_soc_pct
    if rsoc is not None:
        acc["rsoc_min"] = min(acc["rsoc_min"], rsoc)
        acc["rsoc_max"] = max(acc["rsoc_max"], rsoc)

    if slot is not None:
        pgw = slot.grid_power_w
        acc["pimp_wh"] += max(0.0, pgw) * tick_h
        acc["pexp_wh"] += max(0.0, -pgw) * tick_h
        acc["pchg_wh"] += max(0.0, -slot.battery_power_w) * tick_h
        acc["pdis_wh"] += max(0.0, slot.battery_power_w) * tick_h
        acc["psoc"] = slot.soc_end_pct
        if rgw is not None:
            acc["err_sum"] += abs(rgw - pgw)
            acc["err_n"] += 1
    if slot is not None and slot.import_price_eur_kwh is not None:
        acc["p"] = slot.import_price_eur_kwh
    elif snapshot.price_import_eur_kwh is not None:
        acc["p"] = snapshot.price_import_eur_kwh
    acc["xp"] = coordinator.export_price_at(0)
    acc["w"] = would


def _new_acc(hour_key: str, mode: str) -> dict:
    return {
        "h": hour_key,
        "mode": mode,
        "n": 0,
        "a": {},
        "rimp_wh": 0.0,
        "rexp_wh": 0.0,
        "rchg_wh": 0.0,
        "rdis_wh": 0.0,
        "rgw_sum": 0.0,
        "pimp_wh": 0.0,
        "pexp_wh": 0.0,
        "pchg_wh": 0.0,
        "pdis_wh": 0.0,
        "rsoc_min": 100.0,
        "rsoc_max": 0.0,
        "psoc": None,
        "p": None,
        "xp": None,
        "err_sum": 0.0,
        "err_n": 0,
        "w": {},
    }


def _flush_record(acc: dict) -> dict:
    """Compact the accumulator into the stored hourly JSON record."""
    return {
        "h": acc["h"],
        "mode": acc["mode"],
        "n": acc["n"],
        "a": acc["a"],
        "rimp_wh": round(acc["rimp_wh"], 1),
        "rexp_wh": round(acc["rexp_wh"], 1),
        "rchg_wh": round(acc["rchg_wh"], 1),
        "rdis_wh": round(acc["rdis_wh"], 1),
        "rgw_mean": round(acc["rgw_sum"] / acc["n"], 0) if acc["n"] else None,
        "pimp_wh": round(acc["pimp_wh"], 1),
        "pexp_wh": round(acc["pexp_wh"], 1),
        "pchg_wh": round(acc["pchg_wh"], 1),
        "pdis_wh": round(acc["pdis_wh"], 1),
        "rsoc_min": round(acc["rsoc_min"], 1),
        "rsoc_max": round(acc["rsoc_max"], 1),
        "psoc": acc["psoc"],
        "p": acc["p"],
        "xp": acc["xp"],
        "err_w": (
            round(acc["err_sum"] / acc["err_n"], 0) if acc["err_n"] else None
        ),
        "w": acc["w"],
    }


async def async_shadow_tick(
    hass: HomeAssistant, entry, coordinator, snapshot: EnergySnapshot
) -> None:
    """Accumulate one counterfactual tick; flush the completed hour.

    No-ops in executor modes — there the real writes already happened
    and there is nothing to compare against. Never raises.
    """
    try:
        if coordinator.mode in CONTROL_MODES:
            coordinator._shadow_acc = None
            return
        now = dt_util.now()
        hour_key = now.replace(minute=0, second=0, microsecond=0).isoformat()
        acc = getattr(coordinator, "_shadow_acc", None)
        if acc is not None and acc["h"] != hour_key:
            path = hass.config.path(DOMAIN, SHADOW_HOURLY_FILE)
            record = _flush_record(acc)
            await hass.async_add_executor_job(
                _append_hourly_line, path, record
            )
            acc = None
        if acc is None:
            acc = _new_acc(hour_key, coordinator.mode)
        would = _would_write(hass, entry, coordinator, snapshot)
        _acc_tick(acc, coordinator, snapshot, would)
        coordinator._shadow_acc = acc
    except Exception as err:  # noqa: BLE001 — shadow must never break updates
        _LOGGER.debug("DSEM shadow tick error: %s", err)


def _append_hourly_line(path: str, record: dict) -> None:
    """Append one JSON line, rotating the file beyond the size cap."""
    import json
    import os

    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > SHADOW_HOURLY_MAX_BYTES:
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
