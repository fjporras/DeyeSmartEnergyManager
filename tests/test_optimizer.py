"""Unit tests for the heuristic hourly planner."""
from __future__ import annotations

from datetime import datetime, timedelta

from dsem import model
from dsem.optimizer import (
    STRATEGY_SOLAR,
    BatteryParams,
    PlannerInput,
    optimize,
)

T0 = datetime(2026, 10, 18, 0, 0)

BAT = BatteryParams(
    usable_kwh=30.0,
    soc_pct=50.0,
    soc_min_pct=20.0,
    soc_max_pct=95.0,
    reserve_pct=35.0,
    max_charge_w=5300.0,
    max_discharge_w=6300.0,
    charge_efficiency=0.95,
    discharge_efficiency=0.95,
    degradation_eur_kwh=0.02,
)


def _inp(prices, pv, load, bat=BAT):
    n = len(prices)
    return PlannerInput(
        first_hour=T0,
        import_prices=tuple(prices),
        export_price_eur_kwh=0.14,
        pv_kw=tuple(pv),
        load_kw=tuple(load),
        battery=bat,
    )


def _arbitrage_prices(n=24):
    # Cheap 02-05 (0.05), mid 0.15, expensive 19-22 (0.30).
    return [
        0.05 if 2 <= h <= 5 else 0.30 if 19 <= h <= 22 else 0.15
        for h in range(n)
    ]


def test_arbitrage_charges_cheap_and_discharges_expensive():
    prices = _arbitrage_prices()
    plan = optimize(_inp(prices, [0.0] * 24, [2.0] * 24))
    grid_charged = [
        s.start.hour for s in plan.slots
        if s.action == model.ACTION_CHARGE_GRID
    ]
    # Grid charging only happens while the price is below the expensive
    # block (cheap precharge, mid-price top-ups and reserve guard).
    assert grid_charged and all(prices[h] < 0.30 for h in grid_charged)
    # The battery autonomously serves every deficit hour; during the
    # expensive block it covers the load entirely (no grid import).
    expensive = [s for s in plan.slots if 19 <= s.start.hour <= 22]
    assert expensive and all(
        s.grid_power_w < 1.0 and s.battery_power_w > 0
        for s in expensive
    )
    assert plan.expected_cost_eur < plan.baseline_cost_eur
    assert plan.expected_savings_eur > 0


def test_cheap_deficit_holds_battery_for_expensive_hours():
    # Cheap hour now, expensive deficit ahead, no PV: the plan must
    # grid-serve the cheap deficit (import) instead of draining the
    # battery into it — the stored kWh is worth more tonight.
    prices = _arbitrage_prices()  # cheap 02-05, expensive 19-22
    plan = optimize(_inp(prices, [0.0] * 24, [2.0] * 24))
    cheap = [s for s in plan.slots if 2 <= s.start.hour <= 5]
    assert cheap and all(
        s.action == model.ACTION_IMPORT or s.action == model.ACTION_CHARGE_GRID
        for s in cheap
    )
    held = [s for s in cheap if s.reason == "hold_for_expensive"]
    assert held and all(
        s.battery_power_w == 0 and s.grid_power_w > 0 for s in held
    )


def test_soc_bounds_and_reserve_respected():
    prices = _arbitrage_prices()
    plan = optimize(_inp(prices, [0.0] * 24, [5.0] * 24))
    for slot in plan.slots:
        assert 35.0 - 0.2 <= slot.soc_end_pct <= 95.0 + 0.2
        assert abs(slot.battery_power_w) <= 6300.0 + 1


def test_pv_surplus_charges_battery_first():
    pv = [8.0 if 10 <= h <= 15 else 0.0 for h in range(24)]
    plan = optimize(_inp([0.15] * 24, pv, [2.0] * 24))
    midday = [s for s in plan.slots if 10 <= s.start.hour <= 15]
    assert any(s.action == model.ACTION_CHARGE_PV for s in midday)
    # Surplus beyond charge limit / capacity is exported (grid < 0).
    assert any(s.grid_power_w < 0 for s in midday)


def test_pv_surplus_covers_expensive_deficit_no_precharge():
    """PV forecast covering the expensive deficit must credit
    cheap-hour precharge — otherwise the battery fills overnight and
    the midday PV surplus is exported instead of stored."""
    prices = _arbitrage_prices()
    pv = [8.0 if 10 <= h <= 15 else 0.0 for h in range(24)]
    plan_pv = optimize(_inp(prices, pv, [2.0] * 24))
    plan_nopv = optimize(_inp(prices, [0.0] * 24, [2.0] * 24))
    assert any(
        s.reason == "cheap_hour_precharge" for s in plan_nopv.slots
    )
    assert not any(
        s.reason == "cheap_hour_precharge" for s in plan_pv.slots
    )
    # PV hours still charge the battery.
    assert any(
        s.action == model.ACTION_CHARGE_PV
        for s in plan_pv.slots
        if 10 <= s.start.hour <= 15
    )


def test_pv_headroom_limits_grid_precharge():
    """With PV surplus expected later the same day, cheap-hour grid
    charging must leave battery headroom for it — otherwise paid energy
    fills the battery at solar noon and the free PV is exported.
    Disabling the feature restores fill-to-cap behaviour."""
    # Cheap 00-05, expensive 19-23 (EV peak the PV cannot cover).
    prices = [
        0.05 if h <= 5 else 0.30 if 19 <= h <= 23 else 0.15
        for h in range(24)
    ]
    pv = [8.0 if 10 <= h <= 15 else 0.0 for h in range(24)]
    load = [7.0 if 19 <= h <= 23 else 2.0 for h in range(24)]
    base = _inp(prices, pv, load).__dict__
    plan_on = optimize(
        PlannerInput(**{**base, "pv_headroom_enabled": True})
    )
    plan_off = optimize(
        PlannerInput(**{**base, "pv_headroom_enabled": False})
    )

    def grid_kwh_before_pv(plan):
        return sum(
            -s.battery_power_w / 1000.0
            for s in plan.slots[:10]
            if s.action == model.ACTION_CHARGE_GRID
        )

    assert grid_kwh_before_pv(plan_on) < grid_kwh_before_pv(plan_off)
    # PV-surplus charging itself is never capped by the headroom.
    assert any(
        s.action == model.ACTION_CHARGE_PV
        for s in plan_on.slots
        if 10 <= s.start.hour <= 15
    )


def test_pv_headroom_ignores_next_day_pv():
    """PV forecast for TOMORROW must not constrain today's charging —
    the battery drains overnight anyway, freeing the room. The headroom
    cap only looks at PV surplus later the SAME calendar day."""
    # 30 h horizon: slots 0-23 = Oct 18, slots 24-29 = Oct 19.
    prices = [0.05 if h % 24 <= 5 else 0.15 for h in range(30)]
    pv = [0.0] * 26 + [8.0] * 4  # Oct 19 02:00-05:00 only
    load = [2.0] * 30
    base = _inp(prices, pv, load).__dict__
    plan_on = optimize(
        PlannerInput(**{**base, "pv_headroom_enabled": True})
    )
    plan_off = optimize(
        PlannerInput(**{**base, "pv_headroom_enabled": False})
    )
    # Every Oct-18 slot has zero same-day PV tail -> identical plans.
    assert [
        (s.action, s.battery_power_w, s.soc_end_pct)
        for s in plan_on.slots[:24]
    ] == [
        (s.action, s.battery_power_w, s.soc_end_pct)
        for s in plan_off.slots[:24]
    ]


def test_flat_prices_no_arbitrage():
    """Flat prices: no economic cycling — the battery only holds the
    reserve floor via autonomous discharge + epsilon grid cover."""
    plan = optimize(_inp([0.15] * 24, [0.0] * 24, [2.0] * 24))
    assert not any(
        s.reason in (
            "cheap_hour_precharge",
            "soc_target_precharge",
            "soc_target_forced_charge",
        )
        for s in plan.slots
    )
    # Reserve floor is never breached.
    assert all(s.soc_end_pct >= 35.0 - 0.2 for s in plan.slots)


def test_missing_prices_disable_arbitrage():
    plan = optimize(
        _inp([None] * 24, [0.0] * 24, [2.0] * 24)
    )
    assert "no_price_data" in plan.warnings
    # Without prices there is no economic charging — only the reserve
    # guard may flip deficit coverage to the grid.
    assert all(
        s.reason == "soc_reserve_charge"
        for s in plan.slots
        if s.action == model.ACTION_CHARGE_GRID
    )
    assert all(s.soc_end_pct >= 35.0 - 0.2 for s in plan.slots)


def test_reserve_blocks_discharge_when_soc_low():
    bat = BatteryParams(
        **{**BAT.__dict__, "soc_pct": 36.0}  # just above reserve 35
    )
    plan = optimize(_inp(_arbitrage_prices(), [0.0] * 24, [2.0] * 24,
                         bat=bat))
    for slot in plan.slots:
        if slot.action == model.ACTION_DISCHARGE:
            assert slot.soc_end_pct >= 35.0 - 0.2


def test_full_battery_exports_surplus():
    bat = BatteryParams(**{**BAT.__dict__, "soc_pct": 95.0})
    pv = [6.0 if 10 <= h <= 13 else 0.0 for h in range(24)]
    # Zero load: no deficit hours, so the full battery is never drained
    # and the midday surplus must be exported.
    plan = optimize(_inp([0.15] * 24, pv, [0.0] * 24, bat=bat))
    midday = [s for s in plan.slots if 10 <= s.start.hour <= 13]
    assert all(s.grid_power_w < 0 for s in midday)


def test_autonomous_discharge_down_to_physical_floor():
    """With reserve below the physical cutoff, the battery drains to
    ``auto_floor_pct`` and the grid covers the rest — prices ignored."""
    bat = BatteryParams(
        **{**BAT.__dict__, "soc_pct": 20.0, "reserve_pct": 10.0}
    )
    # 8 kW load exceeds max discharge (6.3 kW): battery drains to the
    # 15% floor, then plain imports cover the remainder.
    plan = optimize(_inp([0.15] * 24, [0.0] * 24, [8.0] * 24, bat=bat))
    floor_pct = 100.0 * bat.usable_kwh * bat.auto_floor_pct / 100.0 \
        / bat.usable_kwh
    assert all(s.soc_end_pct >= floor_pct - 0.2 for s in plan.slots)
    assert any(
        s.action == model.ACTION_IMPORT and s.battery_power_w == 0
        for s in plan.slots
    )


def test_reserve_guard_forces_charge_at_any_price():
    """When autonomous discharge would breach the reserve, the plan
    grid-charges even at mid prices (``soc_reserve_charge``)."""
    plan = optimize(_inp([0.15] * 24, [0.0] * 24, [2.0] * 24))
    guarded = [
        s for s in plan.slots if s.reason == "soc_reserve_charge"
    ]
    assert guarded
    assert all(s.action == model.ACTION_CHARGE_GRID for s in guarded)


def test_soc_reserve_risk_warns_when_infeasible():
    """Reserve above what charge capacity can sustain -> warning."""
    bat = BatteryParams(**{**BAT.__dict__, "reserve_pct": 80.0})
    plan = optimize(_inp([0.15] * 24, [0.0] * 24, [8.0] * 24, bat=bat))
    assert "soc_reserve_risk" in plan.warnings


def test_invalid_battery_params_warn():
    bat = BatteryParams(**{**BAT.__dict__, "soc_min_pct": 96.0})
    plan = optimize(_inp([0.15] * 24, [0.0] * 24, [1.0] * 24, bat=bat))
    assert "invalid_soc_range" in plan.warnings


def test_hourly_export_prices_applied():
    """Hourly export series (InfluxDB vertido) overrides the flat price."""
    bat = BatteryParams(**{**BAT.__dict__, "soc_pct": 95.0})
    pv = [6.0 if h == 12 else 0.0 for h in range(24)]
    inp = PlannerInput(
        first_hour=T0,
        import_prices=tuple([0.15] * 24),
        export_price_eur_kwh=0.14,
        pv_kw=tuple(pv),
        load_kw=tuple([1.0] * 24),
        battery=bat,
        export_prices=tuple(
            0.05 if h == 12 else 0.14 for h in range(24)
        ),
    )
    plan = optimize(PlannerInput(
        **{**inp.__dict__, "load_kw": tuple([0.0] * 24)}
    ))
    slot12 = plan.slots[12]
    assert slot12.grid_power_w < 0  # exporting
    # 6 kW exported at the hourly vertido price 0.05 — not the flat
    # 0.14 fallback (which would give -0.84).
    assert abs(plan.expected_cost_eur - (-6.0 * 0.05)) < 0.01


def _target_input(target_idx, soc_target, prices=None, pv=None, load=None):
    inp = _inp(
        prices or _arbitrage_prices(),
        pv if pv is not None else [0.0] * 24,
        load if load is not None else [2.0] * 24,
    )
    return PlannerInput(
        **{**inp.__dict__, "soc_target_pct": soc_target,
           "target_idx": target_idx}
    )


def test_soc_target_reached_via_cheap_precharge():
    """80% by hour 8: cheap/mid hours before it must pre-charge."""
    plan = optimize(_target_input(8, 80.0))
    slot8 = plan.slots[8]
    assert slot8.soc_end_pct >= 79.5
    assert "soc_target_not_reached" not in plan.warnings
    # Some grid charging happened before the target hour.
    assert any(
        s.action == model.ACTION_CHARGE_GRID and s.start.hour < 8
        for s in plan.slots
    )


def test_soc_target_blocks_discharge_below_trajectory():
    """An expensive hour before the target cannot drain below the floor."""
    # Expensive spike at hour 6, target at hour 8 — floor must hold.
    prices = [0.05 if h in (2, 3, 4) else 0.10 for h in range(24)]
    prices[6] = 0.40
    plan = optimize(_target_input(8, 85.0, prices=prices))
    slot8 = plan.slots[8]
    assert slot8.soc_end_pct >= 84.5
    assert "soc_target_not_reached" not in plan.warnings


def test_soc_target_unreachable_warns():
    """Flat mid prices + tiny window -> target cannot be met: warn."""
    plan = optimize(
        _target_input(1, 95.0, prices=[0.20] * 24)
    )
    assert "soc_target_not_reached" in plan.warnings


def test_soc_target_uses_pv_surplus():
    """PV surplus before the target counts toward it (no grid needed)."""
    pv = [9.0 if 10 <= h <= 15 else 0.0 for h in range(24)]
    plan = optimize(_target_input(16, 90.0, pv=pv))
    assert plan.slots[16].soc_end_pct >= 89.5
    assert "soc_target_not_reached" not in plan.warnings


def test_soc_target_forces_charge_at_mid_prices():
    """When cheap hours cannot cover the target, mid-price hours before
    the deadline must grid-charge the shortfall — cheapest first."""
    # Cheap hours 0-1 and 8-14 keep the global P25 at 0.05, but before
    # the hour-7 deadline only two cheap hours exist; mid-price hours
    # 2-6 must cover the shortfall via forced charging.
    prices = (
        [0.05, 0.05] + [0.20] * 6 + [0.05] * 7 + [0.35] * 9
    )
    plan = optimize(_target_input(7, 90.0, prices=prices))
    assert "soc_target_not_reached" not in plan.warnings
    assert plan.slots[7].soc_end_pct >= 89.5
    mid_charges = [
        s for s in plan.slots[:7]
        if s.action == model.ACTION_CHARGE_GRID and s.start.hour >= 2
    ]
    assert mid_charges
    assert all(s.reason == "soc_target_forced_charge"
               for s in mid_charges)


def test_soc_target_above_soc_max_clamps_and_warns():
    plan = optimize(_target_input(8, 99.0))
    # 99% > soc_max 95% -> clamped, still reachable at 95.
    assert "soc_target_above_soc_max" in plan.warnings
    assert plan.slots[8].soc_end_pct >= 94.5


def _solar_input(prices=None, pv=None, load=None, bat=BAT):
    inp = _inp(
        prices or _arbitrage_prices(),
        pv if pv is not None else [0.0] * 24,
        load if load is not None else [2.0] * 24,
        bat=bat,
    )
    return PlannerInput(
        **{**inp.__dict__, "strategy": STRATEGY_SOLAR}
    )


def test_solar_priority_no_economic_grid_charge():
    """solar_priority never buys energy for economics: no cheap-hour
    precharge — the only grid charge allowed is the reserve guard."""
    plan = optimize(_solar_input())
    charged = [
        s for s in plan.slots if s.action == model.ACTION_CHARGE_GRID
    ]
    assert all(s.reason == "soc_reserve_charge" for s in charged)
    assert not any(
        s.reason in (
            "cheap_hour_precharge",
            "soc_target_precharge",
            "soc_target_forced_charge",
        )
        for s in plan.slots
    )


def test_solar_priority_serves_deficits_battery_first():
    """With SOC above the reserve the battery covers every deficit —
    including cheap hours that ``cost`` strategy would hold for the
    expensive block."""
    prices = _arbitrage_prices()
    plan = optimize(_solar_input(prices))
    # First deficit hours (battery well above the 35% reserve):
    # discharge, never import/hold.
    first = plan.slots[:2]
    assert all(
        s.action == model.ACTION_DISCHARGE and s.grid_power_w < 1.0
        for s in first
    )
    # No cheap-hour hold anywhere in the plan.
    assert not any(s.reason == "hold_for_expensive" for s in plan.slots)


def test_solar_priority_differs_from_cost_strategy():
    """The same input under ``cost`` holds the battery in cheap hours;
    under ``solar`` it discharges — the strategies must diverge."""
    prices = _arbitrage_prices()
    cost_plan = optimize(_inp(prices, [0.0] * 24, [2.0] * 24))
    solar_plan = optimize(_solar_input(prices))
    assert any(
        s.reason == "hold_for_expensive" for s in cost_plan.slots
    )
    assert not any(
        s.reason == "hold_for_expensive" for s in solar_plan.slots
    )
    # Solar mode discharges in hours where cost mode holds/imports.
    cheap = [s for s in solar_plan.slots if 2 <= s.start.hour <= 5]
    assert any(
        s.action == model.ACTION_DISCHARGE for s in cheap
    ) or all(s.action == model.ACTION_CHARGE_GRID for s in cheap)


def test_solar_priority_honors_reserve_floor():
    """Self-consumption never drains below ``reserve_pct``: once the
    floor binds, the guard flips coverage to the grid."""
    plan = optimize(_solar_input())
    assert all(s.soc_end_pct >= 35.0 - 0.2 for s in plan.slots)
    # No discharge slot ends below the reserve floor — the guard buys
    # grid energy instead (soc_reserve_charge), even at peak prices.
    assert not any(
        s.action == model.ACTION_DISCHARGE and s.soc_end_pct < 35.0
        for s in plan.slots
    )
    assert any(
        s.reason == "soc_reserve_charge" for s in plan.slots
    )


def test_solar_priority_still_stores_pv_surplus():
    """PV handling is unchanged: surplus is stored first, the rest
    exported."""
    pv = [8.0 if 10 <= h <= 15 else 0.0 for h in range(24)]
    plan = optimize(_solar_input(pv=pv))
    midday = [s for s in plan.slots if 10 <= s.start.hour <= 15]
    assert any(s.action == model.ACTION_CHARGE_PV for s in midday)
    assert any(s.grid_power_w < 0 for s in midday)


def test_economic_precharges_for_marginal_deficits():
    """``economic`` arbitrates toward ANY deficit above the round-trip
    floor — not just the top quartile: it precharges for mid-price
    deficits that ``cost`` lets the battery drift into unprepared."""
    # 12 cheap (0.05), 2 marginal (0.12 — above round-trip floor
    # ~0.075 but far below P75), 10 expensive (0.40).
    prices = [0.05] * 12 + [0.12] * 2 + [0.40] * 10
    load = [1.0] * 24
    base = _inp(prices, [0.0] * 24, load).__dict__
    cost_plan = optimize(
        PlannerInput(**{**base, "strategy": "cost"})
    )
    econ_plan = optimize(
        PlannerInput(**{**base, "strategy": "economic"})
    )

    def grid_charge_kwh(plan):
        return sum(
            -s.battery_power_w / 1000.0
            for s in plan.slots
            if s.action == model.ACTION_CHARGE_GRID
        )

    # Economic buys extra energy to cover the marginal-price deficits
    # on top of the expensive block — cost only covers the 0.40 hours.
    assert grid_charge_kwh(econ_plan) > grid_charge_kwh(cost_plan)
    # Both still cap charge at the cheap window (price <= P25).
    cheap_hours = {
        s.start.hour
        for s in econ_plan.slots
        if s.action == model.ACTION_CHARGE_GRID
        and s.reason == "cheap_hour_precharge"
    }
    assert cheap_hours and all(h <= 11 for h in cheap_hours)


def test_backup_reserve_floor_limits_discharge():
    """Elevated reserve (backup mode wiring): only the margin above the
    floor is optimizable — the guard recharges to the floor and no
    discharge slot ends below it."""
    bat = BatteryParams(
        **{**BAT.__dict__, "reserve_pct": 80.0}
    )
    plan = optimize(
        _inp(_arbitrage_prices(), [0.0] * 24, [2.0] * 24, bat=bat)
    )
    # First hour: SOC 50 < floor 80 -> the guard buys grid energy to
    # climb back to the reserve.
    assert plan.slots[0].reason == "soc_reserve_charge"
    # From then on the floor holds and nothing discharges below it.
    assert all(
        s.soc_end_pct >= 80.0 - 0.2 for s in plan.slots[1:]
    )
    assert not any(
        s.action == model.ACTION_DISCHARGE and s.soc_end_pct < 80.0
        for s in plan.slots
    )


def test_economic_default_is_cost_strategy():
    """Without an explicit strategy the plan is identical — the
    default ``cost`` path must not regress."""
    prices = _arbitrage_prices()
    inp = _inp(prices, [0.0] * 24, [2.0] * 24).__dict__
    default = optimize(PlannerInput(**inp))
    explicit = optimize(PlannerInput(**{**inp, "strategy": "cost"}))
    assert [
        (s.action, s.battery_power_w, s.soc_end_pct)
        for s in default.slots
    ] == [
        (s.action, s.battery_power_w, s.soc_end_pct)
        for s in explicit.slots
    ]
