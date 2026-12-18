"""Sensors for Deye Smart Energy Manager."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DsemConfigEntry
from .const import DOMAIN, MANUFACTURER, NAME, VERSION
from .coordinator import DsemCoordinator
from .model import EnergySnapshot

# Slot reason codes -> Spanish label for the plan table (explainability).
# Internal codes stay English in plan_log/debug; only the exposed "why"
# attribute is translated.
_REASON_ES = {
    "balanced": "equilibrio FV/consumo",
    "pv_surplus": "carga con excedente solar",
    "pv_surplus_battery_full": "excedente solar (batería llena)",
    "soc_target_precharge": "precarga para objetivo SOC",
    "soc_target_forced_charge": "carga forzada para objetivo SOC",
    "soc_reserve_charge": "carga para reserva SOC",
    "cheap_hour_precharge": "precarga en hora barata",
    "hold_for_expensive": "guardar batería para horas caras",
    "auto_discharge": "descarga automática",
    "mid_price_import": "importar (precio medio)",
}


@dataclass(frozen=True, kw_only=True)
class DsemSensorDescription(SensorEntityDescription):
    """Sensor description with a snapshot value function."""

    value_fn: Callable[[EnergySnapshot, DsemCoordinator], float | str | None]
    attributes_fn: Callable[[EnergySnapshot, DsemCoordinator], dict] | None = None


def _status(snapshot: EnergySnapshot) -> str:
    if snapshot.missing_entities:
        return "degraded"
    return "ok"


def _status_attrs(
    snapshot: EnergySnapshot, coordinator: DsemCoordinator
) -> dict:
    return {
        "missing_entities": list(snapshot.missing_entities),
        "stale_entities": list(snapshot.stale_entities),
        "mode": coordinator.mode,
        "control_enabled": coordinator.control_enabled,
        "timestamp": snapshot.timestamp.isoformat(),
    }


def _plan_attrs(
    snapshot: EnergySnapshot, coordinator: DsemCoordinator
) -> dict:
    """Plan summary + compact slot list (explainability surface)."""
    plan = coordinator.plan
    if plan is None:
        return {"plan_available": False}
    return {
        "plan_available": True,
        "generated_at": plan.generated_at.isoformat(),
        "horizon_hours": plan.horizon_hours,
        "expected_cost_eur": plan.expected_cost_eur,
        "baseline_cost_eur": plan.baseline_cost_eur,
        "expected_savings_eur": plan.expected_savings_eur,
        "warnings": list(plan.warnings),
        **coordinator.plan_meta,
        "slots": [
            {
                "t": slot.start.isoformat(),
                "action": slot.action,
                "batt_w": slot.battery_power_w,
                "grid_w": slot.grid_power_w,
                "soc_end": slot.soc_end_pct,
                "eur_kwh": slot.import_price_eur_kwh,
                "why": _REASON_ES.get(slot.reason, slot.reason),
            }
            for slot in plan.slots[:48]
        ],
    }


def _export_price_attrs(
    snapshot: EnergySnapshot, coordinator: DsemCoordinator
) -> dict:
    """Export price source + resolved hourly values for the plan."""
    plan = coordinator.plan
    attrs = {
        "source": "influxdb" if coordinator.export_prices else "fija",
        "fixed_fallback_eur_kwh": coordinator.export_price_fallback,
    }
    if plan is not None:
        attrs["hourly"] = {
            slot.start.isoformat(): coordinator.export_price_at(i)
            for i, slot in enumerate(plan.slots[:24])
        }
    return attrs


SENSORS: tuple[DsemSensorDescription, ...] = (
    DsemSensorDescription(
        key="optimization_status",
        translation_key="optimization_status",
        icon="mdi:brain",
        value_fn=lambda s, c: _status(s),
        attributes_fn=_status_attrs,
    ),
    DsemSensorDescription(
        key="current_strategy",
        translation_key="current_strategy",
        icon="mdi:strategy",
        value_fn=lambda s, c: c.mode,
    ),
    DsemSensorDescription(
        key="plan_next_action",
        translation_key="plan_next_action",
        icon="mdi:calendar-clock",
        value_fn=lambda s, c: (
            c.plan.current_slot.action
            if c.plan and c.plan.current_slot
            else None
        ),
        attributes_fn=_plan_attrs,
    ),
    DsemSensorDescription(
        key="grid_power",
        translation_key="grid_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda s, c: s.grid_power_w,
    ),
    DsemSensorDescription(
        key="pv_power",
        translation_key="pv_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda s, c: s.pv_power_w,
    ),
    DsemSensorDescription(
        key="battery_power",
        translation_key="battery_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda s, c: s.battery_power_w,
    ),
    DsemSensorDescription(
        key="battery_soc",
        translation_key="battery_soc",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda s, c: s.battery_soc_pct,
    ),
    DsemSensorDescription(
        key="shadow_report",
        translation_key="shadow_report",
        icon="mdi:file-compare",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR",
        value_fn=lambda s, c: (
            c.shadow_report.get("delta_cost_eur") if c.shadow_report else None
        ),
        attributes_fn=lambda s, c: (
            dict(c.shadow_report) if c.shadow_report else {"status": "none"}
        ),
    ),
    DsemSensorDescription(
        key="export_price",
        translation_key="export_price",
        icon="mdi:transmission-tower-export",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="EUR/kWh",
        value_fn=lambda s, c: round(c.export_price_at(0), 5),
        attributes_fn=_export_price_attrs,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsemConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DSEM sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        DsemSensor(coordinator, entry, description) for description in SENSORS
    )


class DsemSensor(CoordinatorEntity[DsemCoordinator], SensorEntity):
    """A DSEM snapshot-backed sensor."""

    _attr_has_entity_name = True
    entity_description: DsemSensorDescription

    def __init__(
        self,
        coordinator: DsemCoordinator,
        entry: DsemConfigEntry,
        description: DsemSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=NAME,
            manufacturer=MANUFACTURER,
            model=NAME,
            sw_version=VERSION,
        )

    @property
    def native_value(self) -> float | str | None:
        """Return the normalized value from the latest snapshot."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(
            self.coordinator.data, self.coordinator
        )

    @property
    def extra_state_attributes(self) -> dict | None:
        """Return structured attributes when defined."""
        if (
            self.entity_description.attributes_fn is None
            or self.coordinator.data is None
        ):
            return None
        return self.entity_description.attributes_fn(
            self.coordinator.data, self.coordinator
        )
